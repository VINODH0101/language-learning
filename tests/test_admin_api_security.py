"""Comprehensive security tests for Admin API authentication, authorization, and CORS."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any, Dict, Optional

import pytest

from engine.ai import (
    ContentGenerationEngine,
    DefaultProviderRouter,
    DiscoveryManager,
    FrequencyListAdapter,
    GenerationScheduler,
    InMemoryJobStore,
    SupabaseRestClient,
)
from engine.ai.generation import ContentDraft, ValidationReport
from engine.ai.supabase_store import SupabasePersistenceError
from engine.api import (
    AdminContentService,
    ContentAccessService,
    ContentRecord,
    DiscoveryAccessService,
    HttpApiRouter,
    InMemoryContentRepository,
    SupabaseAdminAuthorizer,
    build_default_router,
)

_TEST_SECRET = "test-super-secret-hs256-signing-key-32bytes"
_TEST_ISSUER = "https://project.supabase.co/auth/v1"
_TEST_AUDIENCE = "authenticated"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _sign_jwt(
    claims: Dict[str, Any],
    *,
    secret: str = _TEST_SECRET,
    header: Optional[Dict[str, Any]] = None,
) -> str:
    hdr = header if header is not None else {"alg": "HS256", "typ": "JWT"}
    hdr_b64 = _b64url(json.dumps(hdr, separators=(",", ":")).encode("utf-8"))
    pay_b64 = _b64url(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{hdr_b64}.{pay_b64}".encode("ascii")
    if str(hdr.get("alg", "")).lower() == "none":
        return f"{hdr_b64}.{pay_b64}."
    sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{hdr_b64}.{pay_b64}.{_b64url(sig)}"


def _base_claims(now: float = 1_700_000_000.0, **overrides: Any) -> Dict[str, Any]:
    claims: Dict[str, Any] = {
        "sub": "user-uuid-123",
        "email": "learner@example.com",
        "role": "authenticated",
        "aud": _TEST_AUDIENCE,
        "iss": _TEST_ISSUER,
        "iat": int(now) - 60,
        "exp": int(now) + 300,
    }
    claims.update(overrides)
    return claims


def _make_secured_router(
    *,
    authorizer: Optional[SupabaseAdminAuthorizer] = None,
    allowed_origins: Optional[tuple[str, ...]] = None,
) -> tuple[HttpApiRouter, AdminContentService]:
    repo = InMemoryContentRepository(
        items=[
            ContentRecord(
                id="pub-item-1",
                content_type="story",
                target_language="pt",
                explanation_language="en",
                cefr_level="B1",
                title="Manhã em Lisboa",
                status="published",
                body={"narrative": "Uma manhã tranquila."},
            ),
            ContentRecord(
                id="draft-hidden-1",
                content_type="story",
                target_language="pt",
                explanation_language="en",
                cefr_level="B1",
                title="Unpublished Draft",
                status="draft",
                body={"narrative": "Hidden draft."},
            ),
        ]
    )
    discovery = DiscoveryManager()
    discovery.register(FrequencyListAdapter())
    ai_router = DefaultProviderRouter()
    admin_service = AdminContentService(repository=repo, router=ai_router)
    admin_service.submit_draft(
        ContentDraft(
            idempotency_key="rev-item-approve",
            content_type="story",
            target_language="pt",
            explanation_language="en",
            cefr_level="B1",
            title="Pending Approve",
            summary="Summary",
            content={
                "meta": {
                    "content_type": "story",
                    "target_language": "pt",
                    "explanation_language": "en",
                    "cefr_level": "B1",
                    "title": "Pending Approve",
                    "summary": "Summary",
                },
                "narrative": "História para aprovar.",
                "comprehension_questions": [{"question": "Q?", "answer": "A."}],
            },
            validation=ValidationReport(passed=True),
            provider="deterministic",
        )
    )
    admin_service.submit_draft(
        ContentDraft(
            idempotency_key="rev-item-reject",
            content_type="story",
            target_language="pt",
            explanation_language="en",
            cefr_level="B1",
            title="Pending Reject",
            summary="Summary",
            content={
                "meta": {
                    "content_type": "story",
                    "target_language": "pt",
                    "explanation_language": "en",
                    "cefr_level": "B1",
                    "title": "Pending Reject",
                    "summary": "Summary",
                },
                "narrative": "História para rejeitar.",
                "comprehension_questions": [{"question": "Q?", "answer": "A."}],
            },
            validation=ValidationReport(passed=True),
            provider="deterministic",
        )
    )
    scheduler = GenerationScheduler(
        ContentGenerationEngine(router=ai_router),
        InMemoryJobStore(),
        sleep_fn=lambda _: None,
    )
    http_router = HttpApiRouter(
        content_service=ContentAccessService(repo),
        discovery_service=DiscoveryAccessService(discovery),
        admin_service=admin_service,
        scheduler=scheduler,
        authorizer=authorizer,
        allowed_origins=allowed_origins,
    )
    return http_router, admin_service


def _jwt_only_authorizer(now: float = 1_700_000_000.0) -> SupabaseAdminAuthorizer:
    return SupabaseAdminAuthorizer(
        jwt_secret=_TEST_SECRET,
        expected_issuer=_TEST_ISSUER,
        expected_audience=_TEST_AUDIENCE,
        clock=lambda: now,
    )


# --- 1..5: Missing, invalid, expired, bad issuer/aud, bad signature ---------


def test_missing_authorization_header_returns_401():
    router, _ = _make_secured_router(authorizer=_jwt_only_authorizer())
    status, _, body = router.dispatch("GET", "/api/admin/overview")
    assert status == 401
    assert body["code"] == "missing_token"


@pytest.mark.parametrize(
    "auth_header",
    [
        "Basic dXNlcjpwYXNz",
        "Bearer ",
        "Bearer not-a-jwt",
        "Bearer a.b",
        "Bearer a.b.c.d",
        "Bearer !!!.@@@.###",
        "Bearer " + _sign_jwt(_base_claims(), header={"alg": "none", "typ": "JWT"}),
        "Bearer " + _sign_jwt(_base_claims(), header={"alg": "RS256", "typ": "JWT"}),
        "Bearer " + _sign_jwt({k: v for k, v in _base_claims().items() if k != "exp"}),
        "Bearer " + _sign_jwt(_base_claims(exp="not-a-number")),
        "Bearer " + _sign_jwt(_base_claims(sub="")),
        "Bearer " + _sign_jwt(_base_claims(nbf=1_700_000_200)),
    ],
)
def test_invalid_jwt_returns_401(auth_header: str):
    router, _ = _make_secured_router(authorizer=_jwt_only_authorizer())
    status, _, _ = router.dispatch(
        "GET", "/api/admin/overview", headers={"Authorization": auth_header}
    )
    assert status == 401


def test_expired_jwt_returns_401():
    now = 1_700_000_000.0
    expired_token = _sign_jwt(_base_claims(now=now, exp=int(now) - 1, app_metadata={"role": "admin"}))
    router, _ = _make_secured_router(authorizer=_jwt_only_authorizer(now=now))
    status, _, body = router.dispatch(
        "GET", "/api/admin/overview", headers={"Authorization": f"Bearer {expired_token}"}
    )
    assert status == 401
    assert body["code"] == "expired_token"


def test_incorrect_issuer_or_audience_returns_401():
    now = 1_700_000_000.0
    router, _ = _make_secured_router(authorizer=_jwt_only_authorizer(now=now))

    bad_issuer = _sign_jwt(
        _base_claims(now=now, iss="https://evil.supabase.co/auth/v1", app_metadata={"role": "admin"})
    )
    s1, _, _ = router.dispatch(
        "GET", "/api/admin/overview", headers={"Authorization": f"Bearer {bad_issuer}"}
    )
    assert s1 == 401

    bad_aud = _sign_jwt(_base_claims(now=now, aud="anon", app_metadata={"role": "admin"}))
    s2, _, _ = router.dispatch(
        "GET", "/api/admin/overview", headers={"Authorization": f"Bearer {bad_aud}"}
    )
    assert s2 == 401


def test_invalid_signature_returns_401():
    now = 1_700_000_000.0
    router, _ = _make_secured_router(authorizer=_jwt_only_authorizer(now=now))

    wrong_secret_jwt = _sign_jwt(
        _base_claims(now=now, app_metadata={"role": "admin"}),
        secret="completely-wrong-signing-key",
    )
    s1, _, body1 = router.dispatch(
        "GET", "/api/admin/overview", headers={"Authorization": f"Bearer {wrong_secret_jwt}"}
    )
    assert s1 == 401
    assert body1["code"] == "invalid_signature"

    # Tamper payload after signing with the real secret.
    valid = _sign_jwt(_base_claims(now=now, app_metadata={"role": "user"}))
    hdr_b64, _, sig_b64 = valid.split(".")
    forged_payload = _b64url(
        json.dumps(_base_claims(now=now, app_metadata={"role": "admin"})).encode("utf-8")
    )
    tampered = f"{hdr_b64}.{forged_payload}.{sig_b64}"
    s2, _, body2 = router.dispatch(
        "GET", "/api/admin/overview", headers={"Authorization": f"Bearer {tampered}"}
    )
    assert s2 == 401
    assert body2["code"] == "invalid_signature"


# --- 6..9: Privilege verification, forged headers, body/user_metadata -------


def test_valid_authenticated_non_admin_user_receives_403_db_and_jwt():
    now = 1_700_000_000.0

    # User even has user-editable user_metadata.role = "admin", which MUST be ignored.
    learner_jwt = _sign_jwt(
        _base_claims(
            now=now,
            sub="learner-uid",
            role="authenticated",
            user_metadata={"role": "admin"},
            app_metadata={},
        )
    )

    # DB returns standard 'user' role in public.user_roles.
    def _rest(**kw):
        assert "user_roles" in kw["url"]
        assert kw["headers"]["Authorization"] == "Bearer service-role-secret"
        return [{"role": "user"}]

    sb_client = SupabaseRestClient("https://project.supabase.co", "service-role-secret", rest_fn=_rest)
    authorizer = SupabaseAdminAuthorizer(
        jwt_secret=_TEST_SECRET,
        expected_issuer=_TEST_ISSUER,
        supabase_client=sb_client,
        clock=lambda: now,
    )
    router, _ = _make_secured_router(authorizer=authorizer)

    status, _, body = router.dispatch(
        "GET", "/api/admin/overview", headers={"Authorization": f"Bearer {learner_jwt}"}
    )
    assert status == 403
    assert body["code"] == "forbidden"

    # Even if JWT had stale app_metadata.role='admin', authoritative DB table revokes it cleanly!
    stale_admin_jwt = _sign_jwt(
        _base_claims(now=now, sub="revoked-uid", app_metadata={"role": "admin"})
    )
    authorizer_empty_db = SupabaseAdminAuthorizer(
        jwt_secret=_TEST_SECRET,
        expected_issuer=_TEST_ISSUER,
        supabase_client=SupabaseRestClient(
            "https://project.supabase.co", "service-role-secret", rest_fn=lambda **kw: []
        ),
        clock=lambda: now,
    )
    router2, _ = _make_secured_router(authorizer=authorizer_empty_db)
    s_revoked, _, _ = router2.dispatch(
        "GET", "/api/admin/overview", headers={"Authorization": f"Bearer {stale_admin_jwt}"}
    )
    assert s_revoked == 403


def test_valid_admin_succeeds_via_db_role_and_gotrue_es256():
    now = 1_700_000_000.0

    # 1. HS256 JWT + public.user_roles DB returning role='admin'
    admin_jwt = _sign_jwt(_base_claims(now=now, sub="admin-uid-1", email="admin@lexilume.app"))

    def _rest(**kw):
        assert "eq.admin-uid-1" in kw["url"]
        return [{"role": "admin"}]

    sb_client = SupabaseRestClient("https://project.supabase.co", "service-role-secret", rest_fn=_rest)
    auth_db = SupabaseAdminAuthorizer(
        jwt_secret=_TEST_SECRET,
        expected_issuer=_TEST_ISSUER,
        supabase_client=sb_client,
        clock=lambda: now,
    )
    router, _ = _make_secured_router(authorizer=auth_db)
    status, _, body = router.dispatch(
        "GET", "/api/admin/overview", headers={"Authorization": f"Bearer {admin_jwt}"}
    )
    assert status == 200
    assert "pending_review" in body

    # 2. Asymmetric ES256 token verified via GoTrue lookup + user_roles DB table
    es256_token = _sign_jwt(
        _base_claims(now=now, sub="es256-admin-uid"),
        header={"alg": "ES256", "typ": "JWT"},
    )
    auth_gotrue = SupabaseAdminAuthorizer(
        expected_issuer=_TEST_ISSUER,
        supabase_client=SupabaseRestClient(
            "https://project.supabase.co",
            "service-role-secret",
            rest_fn=lambda **kw: [{"role": "admin"}],
        ),
        gotrue_lookup_fn=lambda tok: {
            "id": "es256-admin-uid",
            "email": "es256@lexilume.app",
            "app_metadata": {},
        },
        clock=lambda: now,
    )
    router_es, _ = _make_secured_router(authorizer=auth_gotrue)
    s_es, _, _ = router_es.dispatch(
        "GET", "/api/admin/overview", headers={"Authorization": f"Bearer {es256_token}"}
    )
    assert s_es == 200


def test_forged_x_admin_role_and_body_role_manipulation_never_grant_access():
    now = 1_700_000_000.0
    router, _ = _make_secured_router(authorizer=_jwt_only_authorizer(now=now))
    learner_jwt = _sign_jwt(
        _base_claims(now=now, user_metadata={"role": "admin"}, app_metadata={"role": "user"})
    )

    # Unauthenticated with forged X-Admin-Role header & body role
    s_unauth, _, _ = router.dispatch(
        "POST",
        "/api/admin/generation/run",
        headers={"X-Admin-Role": "admin"},
        body={"role": "admin", "is_admin": True},
    )
    assert s_unauth == 401

    # Authenticated non-admin with forged X-Admin-Role header & body role
    s_nonadmin, _, _ = router.dispatch(
        "POST",
        "/api/admin/generation/run",
        headers={"Authorization": f"Bearer {learner_jwt}", "X-Admin-Role": "admin"},
        body={"role": "admin", "is_admin": True},
    )
    assert s_nonadmin == 403


# --- 10..11: All 5 admin endpoints protected & public routes preserved -------


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/admin/overview"),
        ("GET", "/api/admin/reviews"),
        ("POST", "/api/admin/reviews/rev-item-approve/approve"),
        ("POST", "/api/admin/reviews/rev-item-reject/reject"),
        ("POST", "/api/admin/generation/run"),
        ("GET", "/admin/overview"),
    ],
)
def test_all_admin_endpoints_enforce_401_403_and_allow_verified_admin(
    method: str, path: str
):
    now = 1_700_000_000.0
    router, _ = _make_secured_router(authorizer=_jwt_only_authorizer(now=now))

    learner_jwt = _sign_jwt(_base_claims(now=now, app_metadata={"role": "user"}))
    admin_jwt = _sign_jwt(_base_claims(now=now, app_metadata={"role": "admin"}))

    s_unauth, _, _ = router.dispatch(method, path)
    assert s_unauth == 401

    s_forged, _, _ = router.dispatch(method, path, headers={"X-Admin-Role": "admin"})
    assert s_forged == 401

    s_forbidden, _, _ = router.dispatch(
        method, path, headers={"Authorization": f"Bearer {learner_jwt}"}
    )
    assert s_forbidden == 403

    s_ok, _, _ = router.dispatch(
        method, path, headers={"Authorization": f"Bearer {admin_jwt}"}, body={}
    )
    assert s_ok == 200


def test_public_content_and_discovery_routes_remain_accessible():
    router, _ = _make_secured_router(authorizer=_jwt_only_authorizer())

    s_health, _, health = router.dispatch("GET", "/api/health")
    assert s_health == 200
    assert health == {"status": "ok"}

    s_content, _, content_page = router.dispatch("GET", "/api/content")
    assert s_content == 200
    assert content_page["total"] == 1
    assert content_page["data"][0]["id"] == "pub-item-1"

    s_draft, _, _ = router.dispatch("GET", "/api/content/draft-hidden-1")
    assert s_draft == 404

    s_disc, _, cats = router.dispatch("GET", "/api/discovery/categories")
    assert s_disc == 200
    assert "vocabulary" in cats["data"]


# --- 12..13: Fail-closed missing auth config & CORS allowlist ---------------


def test_missing_production_auth_config_fails_closed(monkeypatch: pytest.MonkeyPatch):
    for var in (
        "SUPABASE_URL",
        "SUPABASE_SERVICE_ROLE_KEY",
        "SUPABASE_JWT_SECRET",
        "SUPABASE_JWT_ISSUER",
        "ADMIN_API_TOKEN",
        "CONTENT_API_ALLOWED_ORIGINS",
        "CONTENT_API_CORS_ORIGIN",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("LEXILUME_ENV", "production")

    router = build_default_router()
    s1, _, body1 = router.dispatch(
        "GET", "/api/admin/overview", headers={"X-Admin-Role": "admin"}
    )
    assert s1 == 401
    assert body1["code"] == "auth_not_configured"

    # Also verify DB role-lookup outage fails closed rather than silently succeeding.
    now = 1_700_000_000.0
    admin_jwt = _sign_jwt(_base_claims(now=now, app_metadata={"role": "admin"}))

    def _failing_db(**kw):
        raise SupabasePersistenceError("connection timeout")

    outage_auth = SupabaseAdminAuthorizer(
        jwt_secret=_TEST_SECRET,
        expected_issuer=_TEST_ISSUER,
        supabase_client=SupabaseRestClient("https://project.supabase.co", "key", rest_fn=_failing_db),
        clock=lambda: now,
    )
    outage_router, _ = _make_secured_router(authorizer=outage_auth)
    s_outage, _, _ = outage_router.dispatch(
        "GET", "/api/admin/overview", headers={"Authorization": f"Bearer {admin_jwt}"}
    )
    assert s_outage == 503


def test_cors_allowlist_and_preflight_behavior(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CONTENT_API_ALLOWED_ORIGINS", "https://app.lexilume.com, http://localhost:5173/")
    monkeypatch.delenv("CONTENT_API_CORS_ORIGIN", raising=False)
    router = build_default_router()

    # Allowed origin echoed cleanly on preflight and allows Authorization (never X-Admin-Role).
    s_opt, h_opt, _ = router.dispatch(
        "OPTIONS",
        "/api/admin/overview",
        headers={"Origin": "https://app.lexilume.com"},
    )
    assert s_opt == 204
    assert h_opt.get("Access-Control-Allow-Origin") == "https://app.lexilume.com"
    assert h_opt.get("Vary") == "Origin"
    assert "Authorization" in h_opt["Access-Control-Allow-Headers"]
    assert "X-Admin-Role" not in h_opt["Access-Control-Allow-Headers"]

    # Disallowed origin never gets Access-Control-Allow-Origin or wildcard '*'.
    _, h_evil, _ = router.dispatch(
        "OPTIONS",
        "/api/admin/overview",
        headers={"Origin": "https://evil.example"},
    )
    assert "Access-Control-Allow-Origin" not in h_evil

    # Wildcard '*' env var is ignored cleanly (never emits '*').
    monkeypatch.delenv("CONTENT_API_ALLOWED_ORIGINS", raising=False)
    monkeypatch.setenv("CONTENT_API_CORS_ORIGIN", "*")
    router_wild = build_default_router()
    _, h_wild, _ = router_wild.dispatch(
        "GET",
        "/api/health",
        headers={"Origin": "https://anything.example"},
    )
    assert h_wild.get("Access-Control-Allow-Origin") != "*"
    assert "Access-Control-Allow-Origin" not in h_wild
