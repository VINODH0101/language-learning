"""
Tests for the HTTP API router (Step 3).
"""

from __future__ import annotations

import json

import pytest

from engine.ai import (
    ContentGenerationEngine,
    ContentSchedule,
    DefaultProviderRouter,
    DiscoveryManager,
    FrequencyListAdapter,
    GenerationScheduler,
    InMemoryJobStore,
    TatoebaDiscoveryAdapter,
    build_default_provider_router,
)
from engine.api import (
    AdminContentService,
    ContentAccessService,
    ContentRecord,
    DiscoveryAccessService,
    HttpApiRouter,
    InMemoryContentRepository,
    build_default_router,
)


def _make_router(admin_token: str = "secret-admin-token") -> HttpApiRouter:
    repo = InMemoryContentRepository(
        items=[
            ContentRecord(
                id="pub-1",
                content_type="story",
                target_language="pt",
                explanation_language="en",
                cefr_level="B1",
                title="Café no Porto",
                summary="Uma manhã no Porto",
                status="published",
                current_version_id="ver-1",
                published_at="2026-01-03T00:00:00Z",
                body={"narrative": "Era uma manhã tranquila."},
                activities=[{"type": "multiple_choice", "instruction": "Answer"}],
            ),
            ContentRecord(
                id="draft-1",
                content_type="story",
                target_language="pt",
                explanation_language="en",
                cefr_level="B1",
                title="Rascunho privado",
                status="draft",
                body={"narrative": "Not published"},
            ),
        ]
    )
    discovery = DiscoveryManager()
    discovery.register(FrequencyListAdapter())
    discovery.register(TatoebaDiscoveryAdapter())

    ai_router = DefaultProviderRouter()
    admin = AdminContentService(
        repository=repo,
        router=ai_router,
        discovery_sources=[FrequencyListAdapter()],
    )
    scheduler = GenerationScheduler(
        ContentGenerationEngine(router=ai_router),
        InMemoryJobStore(),
        sleep_fn=lambda _: None,
    )
    return HttpApiRouter(
        content_service=ContentAccessService(repo),
        discovery_service=DiscoveryAccessService(discovery),
        admin_service=admin,
        scheduler=scheduler,
        admin_token=admin_token,
    )


def test_http_content_endpoints_enforce_published_visibility():
    router = _make_router()

    status, _, body = router.dispatch(
        "GET", "/api/content", query={"contentType": ["story"], "targetLanguage": ["pt"]}
    )
    assert status == 200
    assert body["total"] == 1
    assert body["data"][0]["id"] == "pub-1"
    assert body["data"][0]["contentType"] == "story"

    # Drafts are hidden with 404
    status, _, _ = router.dispatch("GET", "/api/content/draft-1")
    assert status == 404

    # Specific version & activities
    status, _, rec = router.dispatch("GET", "/api/content/pub-1/versions/ver-1")
    assert status == 200
    assert rec["title"] == "Café no Porto"

    status, _, acts = router.dispatch("GET", "/api/content/pub-1/activities")
    assert status == 200
    assert len(acts) == 1

    # Invalid filter -> 400
    status, _, err = router.dispatch("GET", "/api/content", query={"cefrLevel": ["Z9"]})
    assert status == 400
    assert "error" in err


def test_http_discovery_endpoints():
    router = _make_router()

    status, _, cats = router.dispatch("GET", "/api/discovery/categories")
    assert status == 200
    assert "vocabulary" in cats["data"]

    status, _, page = router.dispatch("GET", "/api/discovery/search", query={"targetLanguage": ["pt"]})
    assert status == 200
    assert page["total"] >= 1


def test_http_admin_auth_and_generation_review_publish_flow():
    router = _make_router(admin_token="top-secret")

    # Unauthorized without token
    status, _, _ = router.dispatch("GET", "/api/admin/overview")
    assert status == 401

    auth_headers = {"Authorization": "Bearer top-secret"}

    # Trigger generation for a new schedule
    status, _, report = router.dispatch(
        "POST",
        "/api/admin/generation/run",
        headers=auth_headers,
        body={
            "schedules": [
                ContentSchedule(
                    id="gen-vocab",
                    content_type="vocabulary",
                    target_language="es",
                    explanation_language="en",
                    cefr_level="A2",
                    topic="café",
                ).model_dump()
            ]
        },
    )
    assert status == 200
    assert report["jobs_completed"] == 1

    # Review queue has the generated draft, learner API still does not
    status, _, reviews = router.dispatch("GET", "/api/admin/reviews", headers=auth_headers)
    assert status == 200
    assert len(reviews["data"]) == 1
    review_id = reviews["data"][0]["id"]

    status, _, vocab = router.dispatch(
        "GET", "/api/content/vocabulary", query={"targetLanguage": ["es"]}
    )
    assert status == 200
    assert vocab == []

    # Approve via HTTP -> immediately visible in learner /content/vocabulary
    status, _, approved = router.dispatch(
        "POST", f"/api/admin/reviews/{review_id}/approve", headers=auth_headers
    )
    assert status == 200
    assert approved["status"] == "published"

    status, _, vocab_after = router.dispatch(
        "GET", "/api/content/vocabulary", query={"targetLanguage": ["es"]}
    )
    assert status == 200
    assert len(vocab_after) == 1
    assert vocab_after[0]["title"] == "café"


# --- Shared provider factory & HTTP API registration -----------------------

_PROVIDER_ENV_VARS = ("GEMINI_API_KEY", "GROQ_API_KEY", "DEEPSEEK_API_KEY")


def _clear_provider_and_supabase_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        *_PROVIDER_ENV_VARS,
        "SUPABASE_URL",
        "SUPABASE_SERVICE_ROLE_KEY",
        "SUPABASE_JWT_SECRET",
        "SUPABASE_JWT_ISSUER",
        "ADMIN_API_TOKEN",
        "CONTENT_API_ALLOWED_ORIGINS",
        "CONTENT_API_CORS_ORIGIN",
    ):
        monkeypatch.delenv(var, raising=False)


def _configure_test_admin_jwt(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    import base64
    import hashlib
    import hmac
    import time

    secret = "http-api-test-jwt-secret"
    issuer = "https://http-api-test.supabase.co/auth/v1"
    monkeypatch.setenv("SUPABASE_JWT_SECRET", secret)
    monkeypatch.setenv("SUPABASE_JWT_ISSUER", issuer)

    def _b64(obj: dict) -> str:
        raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    header = _b64({"alg": "HS256", "typ": "JWT"})
    payload = _b64(
        {
            "sub": "test-admin-user",
            "aud": "authenticated",
            "iss": issuer,
            "exp": int(time.time()) + 300,
            "app_metadata": {"role": "admin"},
        }
    )
    sig = base64.urlsafe_b64encode(
        hmac.new(secret.encode("utf-8"), f"{header}.{payload}".encode("ascii"), hashlib.sha256).digest()
    ).decode("ascii").rstrip("=")
    return {"Authorization": f"Bearer {header}.{payload}.{sig}"}


@pytest.mark.parametrize(
    ("env_var", "expected_id", "expected_model"),
    [
        ("GEMINI_API_KEY", "gemini", "gemini-1.5-flash"),
        ("GROQ_API_KEY", "groq", "llama-3.3-70b-versatile"),
        ("DEEPSEEK_API_KEY", "deepseek", "deepseek-chat"),
    ],
)
def test_shared_factory_registers_individual_provider_from_env(
    monkeypatch: pytest.MonkeyPatch,
    env_var: str,
    expected_id: str,
    expected_model: str,
):
    _clear_provider_and_supabase_env(monkeypatch)
    monkeypatch.setenv(env_var, "test-provider-secret")

    router = build_default_provider_router()
    snap = router.snapshot()
    assert len(snap) == 1
    assert snap[0]["provider_id"] == expected_id
    assert snap[0]["model_id"] == expected_model
    assert snap[0]["enabled"] is True


def test_shared_factory_registers_all_three_providers_in_priority_order(
    monkeypatch: pytest.MonkeyPatch,
):
    _clear_provider_and_supabase_env(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "gm-test-secret")
    monkeypatch.setenv("GROQ_API_KEY", "gq-test-secret")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-test-secret")

    router = build_default_provider_router()
    snap = router.snapshot()
    assert [(item["provider_id"], item["model_id"]) for item in snap] == [
        ("gemini", "gemini-1.5-flash"),
        ("groq", "llama-3.3-70b-versatile"),
        ("deepseek", "deepseek-chat"),
    ]


def test_missing_or_blank_keys_preserve_startup_and_deterministic_fallback(
    monkeypatch: pytest.MonkeyPatch,
):
    _clear_provider_and_supabase_env(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "   ")
    auth_headers = _configure_test_admin_jwt(monkeypatch)

    http_router = build_default_router()
    assert http_router.admin_service is not None
    assert http_router.scheduler is not None
    assert http_router.admin_service.router is http_router.scheduler.engine.router

    status, _, overview = http_router.dispatch("GET", "/api/admin/overview", headers=auth_headers)
    assert status == 200
    assert overview["providers"] == []

    status, _, report = http_router.dispatch(
        "POST",
        "/api/admin/generation/run",
        headers=auth_headers,
        body={
            "schedules": [
                ContentSchedule(
                    id="offline-story",
                    content_type="story",
                    target_language="pt",
                    explanation_language="en",
                    cefr_level="B1",
                    topic="Lisboa",
                ).model_dump()
            ]
        },
    )
    assert status == 200
    assert report["jobs_completed"] == 1

    # Drafts remain queued for review (not auto-published) and use deterministic fallback.
    _, _, reviews = http_router.dispatch("GET", "/api/admin/reviews", headers=auth_headers)
    assert len(reviews["data"]) == 1
    assert reviews["data"][0]["draft"]["provider"] == "deterministic"

    _, _, learner = http_router.dispatch("GET", "/api/content")
    assert learner["total"] == 0


def test_http_api_and_cli_share_consistent_provider_registration(
    monkeypatch: pytest.MonkeyPatch,
):
    from scripts.run_content_generation import build_router as build_cli_router

    _clear_provider_and_supabase_env(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "gm-secret-val")
    monkeypatch.setenv("GROQ_API_KEY", "gq-secret-val")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-secret-val")

    cli_router = build_cli_router()
    auth_headers = _configure_test_admin_jwt(monkeypatch)
    http_router = build_default_router()

    assert http_router.admin_service is not None
    assert http_router.scheduler is not None
    # Single shared provider router across engine, scheduler, and admin service.
    assert http_router.admin_service.router is http_router.scheduler.engine.router

    cli_summary = [
        (p["provider_id"], p["model_id"], p["priority"], p["enabled"])
        for p in cli_router.snapshot()
    ]
    http_summary = [
        (p["provider_id"], p["model_id"], p["priority"], p["enabled"])
        for p in http_router.admin_service.router.snapshot()
    ]
    assert http_summary == cli_summary

    _, _, overview = http_router.dispatch(
        "GET", "/api/admin/overview", headers=auth_headers
    )
    assert [
        (p["provider_id"], p["model_id"]) for p in overview["providers"]
    ] == [
        ("gemini", "gemini-1.5-flash"),
        ("groq", "llama-3.3-70b-versatile"),
        ("deepseek", "deepseek-chat"),
    ]


def test_http_api_uses_shared_factory_and_does_not_expose_credentials(
    monkeypatch: pytest.MonkeyPatch,
):
    secrets = {
        "GEMINI_API_KEY": "gm-ultra-secret-value-123",
        "GROQ_API_KEY": "gq-ultra-secret-value-456",
        "DEEPSEEK_API_KEY": "ds-ultra-secret-value-789",
    }
    _clear_provider_and_supabase_env(monkeypatch)
    for key, val in secrets.items():
        monkeypatch.setenv(key, val)

    # Wire mocked HTTP transport on the registered providers to verify Admin HTTP
    # generation invokes the configured providers cleanly without network calls.
    calls: list[str] = []

    class _FakeResp:
        def __init__(self, body: dict):
            self._raw = json.dumps(body).encode("utf-8")

        def read(self) -> bytes:
            return self._raw

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def _fake_urlopen(req, timeout=30.0):
        calls.append(req.full_url)
        if "generativelanguage.googleapis.com" in req.full_url:
            return _FakeResp(
                {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "text": json.dumps(
                                            {
                                                "narrative": "Uma tarde tranquila no Porto.",
                                                "comprehension_questions": [
                                                    {"question": "Onde?", "answer": "No Porto."}
                                                ],
                                            }
                                        )
                                    }
                                ]
                            }
                        }
                    ],
                    "usageMetadata": {"promptTokenCount": 30, "candidatesTokenCount": 45},
                }
            )
        raise AssertionError(f"Unexpected provider URL: {req.full_url}")

    monkeypatch.setattr("engine.ai.providers.http.urlopen", _fake_urlopen)

    auth_headers = _configure_test_admin_jwt(monkeypatch)
    http_router = build_default_router()

    status, _, overview = http_router.dispatch("GET", "/api/admin/overview", headers=auth_headers)
    assert status == 200

    status, _, report = http_router.dispatch(
        "POST",
        "/api/admin/generation/run",
        headers=auth_headers,
        body={
            "schedules": [
                ContentSchedule(
                    id="http-gemini-story",
                    content_type="story",
                    target_language="pt",
                    explanation_language="en",
                    cefr_level="B1",
                    topic="Porto",
                ).model_dump()
            ]
        },
    )
    assert status == 200
    assert report["jobs_completed"] == 1
    assert len(calls) == 1
    assert "generativelanguage.googleapis.com" in calls[0]

    _, _, reviews = http_router.dispatch("GET", "/api/admin/reviews", headers=auth_headers)
    assert len(reviews["data"]) == 1
    assert reviews["data"][0]["draft"]["provider"] == "gemini"
    assert reviews["data"][0]["draft"]["model"] == "gemini-1.5-flash"

    # Learner endpoints must still keep unapproved generated drafts hidden.
    _, _, learner = http_router.dispatch("GET", "/api/content")
    assert learner["total"] == 0

    # Ensure no API secret ever leaks into admin overview, generation reports, or review payloads.
    serialized = json.dumps(
        {
            "overview": overview,
            "report": report,
            "reviews": reviews,
            "snapshot": http_router.admin_service.router.snapshot(),
        }
    )
    for secret in secrets.values():
        assert secret not in serialized


def test_http_api_build_default_router_invokes_shared_factory_once(
    monkeypatch: pytest.MonkeyPatch,
):
    _clear_provider_and_supabase_env(monkeypatch)
    calls = []
    sentinel_router = DefaultProviderRouter()

    def _factory_spy(*args, **kwargs) -> DefaultProviderRouter:
        calls.append("called")
        return sentinel_router

    monkeypatch.setattr("engine.api.http_server.build_default_provider_router", _factory_spy)
    http_router = build_default_router()

    assert calls == ["called"]
    assert http_router.admin_service is not None
    assert http_router.scheduler is not None
    assert http_router.admin_service.router is sentinel_router
    assert http_router.scheduler.engine.router is sentinel_router
