"""Server-side authentication and admin authorization for the Lexilume HTTP API.

Verifies Supabase JWTs (HMAC-SHA256 signature + issuer/audience/expiration claims,
or Supabase Auth GoTrue user verification for asymmetric signing keys) and resolves
administrator privileges exclusively from trusted server-side sources
(``public.user_roles`` via service-role lookup or verified ``app_metadata``).

Never trusts ``X-Admin-Role``, request body fields, or user-editable
``user_metadata``. Fails closed whenever required configuration is absent.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import time
from typing import Any, Callable, Dict, Mapping, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from pydantic import BaseModel, Field

from ..ai.supabase_store import SupabasePersistenceError, SupabaseRestClient

_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_SIGNED_ALGORITHMS = frozenset({"HS256", "ES256", "RS256"})
_PRODUCTION_ENVS = frozenset({"prod", "production"})


class AuthError(Exception):
    """Authentication or authorization failure mapped directly to HTTP status codes."""

    def __init__(self, status_code: int, message: str, code: str = "unauthorized") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.code = code


class AuthenticatedUser(BaseModel):
    """Verified identity resolved from a valid Bearer credential."""

    user_id: str
    email: Optional[str] = None
    role: str = "user"
    is_admin: bool = False
    app_metadata: Dict[str, Any] = Field(default_factory=dict)
    claims: Dict[str, Any] = Field(default_factory=dict)


def current_environment() -> str:
    """Return normalized deployment environment name (defaults to production)."""
    for var in ("LEXILUME_ENV", "ENVIRONMENT", "APP_ENV", "NODE_ENV"):
        val = (os.getenv(var) or "").strip().lower()
        if val:
            return val
    return "production"


def is_production_env() -> bool:
    return current_environment() in _PRODUCTION_ENVS


def parse_allowed_origins(raw: Optional[str]) -> Tuple[str, ...]:
    """Parse comma-separated exact CORS origins, rejecting wildcards."""
    if not raw:
        return ()
    cleaned: list[str] = []
    for item in raw.split(","):
        origin = item.strip().rstrip("/")
        if not origin or origin == "*":
            continue
        if not (origin.startswith("http://") or origin.startswith("https://")):
            continue
        if origin not in cleaned:
            cleaned.append(origin)
    return tuple(cleaned)


def _b64url_decode(segment: str) -> bytes:
    if not segment or not _B64URL_RE.fullmatch(segment):
        raise AuthError(401, "Malformed JWT segment", "invalid_token")
    padded = segment + ("=" * ((4 - (len(segment) % 4)) % 4))
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except (binascii.Error, ValueError) as exc:
        raise AuthError(401, "Invalid base64url JWT encoding", "invalid_token") from exc


def _decode_json_segment(segment: str, label: str) -> Dict[str, Any]:
    raw = _b64url_decode(segment)
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AuthError(401, f"Malformed JWT {label}", "invalid_token") from exc
    if not isinstance(obj, dict):
        raise AuthError(401, f"JWT {label} must be a JSON object", "invalid_token")
    return obj


def parse_bearer_token(headers: Mapping[str, str]) -> str:
    """Extract a Bearer token strictly from the Authorization header."""
    lowered = {str(k).lower(): str(v) for k, v in headers.items()}
    raw_auth = (lowered.get("authorization") or "").strip()
    if not raw_auth:
        raise AuthError(401, "Missing Authorization header", "missing_token")
    parts = raw_auth.split()
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise AuthError(401, "Invalid Authorization Bearer header", "invalid_token")
    return parts[1].strip()


def _is_numeric_claim(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _matches_audience(aud_claim: Any, expected: str) -> bool:
    if isinstance(aud_claim, str):
        return aud_claim == expected
    if isinstance(aud_claim, list):
        return any(isinstance(item, str) and item == expected for item in aud_claim)
    return False


def _default_gotrue_user_lookup(
    supabase_url: str,
    service_role_key: str,
    token: str,
    timeout: float = 10.0,
) -> Dict[str, Any]:
    """Verify a Supabase access token against GoTrue ``/auth/v1/user``."""
    url = f"{supabase_url.rstrip('/')}/auth/v1/user"
    req = Request(
        url,
        headers={
            "apikey": service_role_key.strip(),
            "Authorization": f"Bearer {token}",
            "User-Agent": "Lexilume-AuthVerifier/1.0",
        },
        method="GET",
    )
    try:
        with urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            if not isinstance(payload, dict) or not payload.get("id"):
                raise AuthError(401, "Invalid Supabase user response", "invalid_token")
            return payload
    except HTTPError as exc:
        if exc.code in (400, 401, 403):
            raise AuthError(401, "Supabase rejected access token", "invalid_token") from exc
        raise AuthError(
            503, f"Supabase Auth verification HTTP {exc.code}", "auth_unavailable"
        ) from exc
    except (URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise AuthError(
            503, "Supabase Auth verification unavailable", "auth_unavailable"
        ) from exc


class SupabaseAdminAuthorizer:
    """Authenticates Bearer tokens and enforces server-side admin role checks."""

    def __init__(
        self,
        *,
        jwt_secret: Optional[str] = None,
        expected_issuer: Optional[str] = None,
        expected_audience: str = "authenticated",
        supabase_url: Optional[str] = None,
        service_role_key: Optional[str] = None,
        supabase_client: Optional[SupabaseRestClient] = None,
        role_lookup_fn: Optional[Callable[[str], Optional[str]]] = None,
        gotrue_lookup_fn: Optional[Callable[[str], Dict[str, Any]]] = None,
        admin_token: Optional[str] = None,
        clock: Callable[[], float] = time.time,
        leeway_seconds: int = 0,
    ) -> None:
        self.jwt_secret = (jwt_secret or "").strip() or None
        self.supabase_url = (supabase_url or "").strip().rstrip("/") or None
        self.service_role_key = (service_role_key or "").strip() or None
        raw_issuer = (expected_issuer or "").strip().rstrip("/")
        if not raw_issuer and self.supabase_url:
            raw_issuer = f"{self.supabase_url}/auth/v1"
        self.expected_issuer = raw_issuer or None
        self.expected_audience = (expected_audience or "authenticated").strip()
        self.supabase_client = supabase_client
        self.role_lookup_fn = role_lookup_fn
        self.gotrue_lookup_fn = gotrue_lookup_fn
        self.admin_token = (admin_token or "").strip() or None
        self.clock = clock
        self.leeway_seconds = leeway_seconds

    @classmethod
    def from_env(
        cls,
        *,
        supabase_client: Optional[SupabaseRestClient] = None,
        admin_token: Optional[str] = None,
    ) -> "SupabaseAdminAuthorizer":
        """Build an authorizer from environment configuration (fails closed when incomplete)."""
        supabase_url = (os.getenv("SUPABASE_URL") or "").strip().rstrip("/") or None
        jwt_secret = (os.getenv("SUPABASE_JWT_SECRET") or "").strip() or None
        service_role_key = (os.getenv("SUPABASE_SERVICE_ROLE_KEY") or "").strip() or None
        explicit_issuer = (os.getenv("SUPABASE_JWT_ISSUER") or "").strip().rstrip("/") or None
        expected_audience = (os.getenv("SUPABASE_JWT_AUDIENCE") or "authenticated").strip()
        resolved_admin_token = (
            admin_token if admin_token is not None else os.getenv("ADMIN_API_TOKEN")
        )
        return cls(
            jwt_secret=jwt_secret,
            expected_issuer=explicit_issuer,
            expected_audience=expected_audience,
            supabase_url=supabase_url,
            service_role_key=service_role_key,
            supabase_client=supabase_client,
            admin_token=resolved_admin_token,
        )

    @property
    def _has_gotrue_verifier(self) -> bool:
        return self.gotrue_lookup_fn is not None or (
            self.supabase_url is not None and self.service_role_key is not None
        )

    @property
    def has_jwt_verifier(self) -> bool:
        if self.expected_issuer is None:
            return False
        return self.jwt_secret is not None or self._has_gotrue_verifier

    @property
    def is_configured(self) -> bool:
        return self.has_jwt_verifier or self.admin_token is not None

    def authorize(self, headers: Mapping[str, str]) -> AuthenticatedUser:
        """Verify authentication and require server-side admin privileges."""
        if not self.is_configured:
            raise AuthError(
                401,
                "Admin authentication is not configured",
                "auth_not_configured",
            )

        token = parse_bearer_token(headers)

        # Support explicit automation bearer secrets cleanly using constant-time comparison.
        if self.admin_token is not None and hmac.compare_digest(
            token.encode("utf-8"), self.admin_token.encode("utf-8")
        ):
            return AuthenticatedUser(
                user_id="service-admin",
                role="admin",
                is_admin=True,
            )

        if not self.has_jwt_verifier:
            raise AuthError(401, "Invalid bearer token", "invalid_token")

        user = self._verify_supabase_jwt(token)
        if not self._resolve_is_admin(user):
            raise AuthError(403, "Administrator privileges required", "forbidden")

        return user.model_copy(update={"role": "admin", "is_admin": True})

    def _verify_supabase_jwt(self, token: str) -> AuthenticatedUser:
        segments = token.split(".")
        if len(segments) != 3 or any(not s for s in segments):
            raise AuthError(401, "Invalid JWT format", "invalid_token")

        header_b64, payload_b64, sig_b64 = segments
        header = _decode_json_segment(header_b64, "header")
        claims = _decode_json_segment(payload_b64, "payload")

        alg = header.get("alg")
        if not isinstance(alg, str) or alg.lower() == "none" or alg not in _SIGNED_ALGORITHMS:
            raise AuthError(401, "Unsupported or unsigned JWT algorithm", "invalid_token")

        sig_bytes = _b64url_decode(sig_b64)
        verified_app_metadata: Dict[str, Any] = {}
        verified_email: Optional[str] = (
            claims.get("email") if isinstance(claims.get("email"), str) else None
        )

        # Verify cryptographic signature BEFORE accepting identity claims.
        used_gotrue = False
        if alg == "HS256" and self.jwt_secret is not None:
            signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
            expected_sig = hmac.new(
                self.jwt_secret.encode("utf-8"), signing_input, hashlib.sha256
            ).digest()
            if not hmac.compare_digest(expected_sig, sig_bytes):
                raise AuthError(401, "Invalid JWT signature", "invalid_signature")
        elif self._has_gotrue_verifier:
            used_gotrue = True
        else:
            raise AuthError(401, "No compatible JWT verifier configured", "invalid_token")

        self._validate_claims(claims)
        user_id = str(claims["sub"]).strip()

        if used_gotrue:
            gotrue_user = self._call_gotrue_user(token)
            if str(gotrue_user.get("id") or "").strip() != user_id:
                raise AuthError(401, "Token subject mismatch", "invalid_claims")
            if isinstance(gotrue_user.get("email"), str):
                verified_email = gotrue_user["email"]
            if isinstance(gotrue_user.get("app_metadata"), dict):
                verified_app_metadata = dict(gotrue_user["app_metadata"])

        if not verified_app_metadata and isinstance(claims.get("app_metadata"), dict):
            verified_app_metadata = dict(claims["app_metadata"])

        return AuthenticatedUser(
            user_id=user_id,
            email=verified_email,
            role="user",
            is_admin=False,
            app_metadata=verified_app_metadata,
            claims=claims,
        )

    def _validate_claims(self, claims: Dict[str, Any]) -> None:
        now = self.clock()

        exp = claims.get("exp")
        if not _is_numeric_claim(exp):
            raise AuthError(401, "Token missing expiration claim", "invalid_claims")
        if now >= float(exp) + self.leeway_seconds:
            raise AuthError(401, "Token has expired", "expired_token")

        if "nbf" in claims:
            nbf = claims["nbf"]
            if not _is_numeric_claim(nbf):
                raise AuthError(401, "Invalid nbf claim", "invalid_claims")
            if now + self.leeway_seconds < float(nbf):
                raise AuthError(401, "Token not yet valid", "invalid_claims")

        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub.strip():
            raise AuthError(401, "Token missing subject claim", "invalid_claims")

        iss = claims.get("iss")
        if not self.expected_issuer or not isinstance(iss, str):
            raise AuthError(401, "Invalid token issuer", "invalid_claims")
        if iss.strip().rstrip("/") != self.expected_issuer:
            raise AuthError(401, "Invalid token issuer", "invalid_claims")

        aud = claims.get("aud")
        if not _matches_audience(aud, self.expected_audience):
            raise AuthError(401, "Invalid token audience", "invalid_claims")

    def _call_gotrue_user(self, token: str) -> Dict[str, Any]:
        if self.gotrue_lookup_fn is not None:
            return self.gotrue_lookup_fn(token)
        assert self.supabase_url is not None and self.service_role_key is not None
        return _default_gotrue_user_lookup(
            self.supabase_url, self.service_role_key, token
        )

    def _resolve_is_admin(self, user: AuthenticatedUser) -> bool:
        """Resolve admin privileges authoritatively from DB or trusted app_metadata."""
        if self.role_lookup_fn is not None:
            try:
                resolved = self.role_lookup_fn(user.user_id)
            except AuthError:
                raise
            except Exception as exc:
                raise AuthError(
                    503,
                    "Administrator role lookup unavailable",
                    "role_lookup_unavailable",
                ) from exc
            return resolved == "admin"

        if self.supabase_client is not None:
            try:
                rows = self.supabase_client.select(
                    "user_roles",
                    {"user_id": f"eq.{user.user_id}", "select": "role", "limit": "1"},
                )
            except SupabasePersistenceError as exc:
                raise AuthError(
                    503,
                    "Administrator role lookup unavailable",
                    "role_lookup_unavailable",
                ) from exc
            return bool(rows and rows[0].get("role") == "admin")

        # Only when no DB role store is wired, accept Supabase-managed app_metadata
        # (never user_metadata, top-level DB role 'authenticated', or HTTP headers).
        app_meta = user.app_metadata
        if app_meta.get("role") == "admin":
            return True
        roles = app_meta.get("roles")
        if isinstance(roles, list) and "admin" in roles:
            return True
        return False
