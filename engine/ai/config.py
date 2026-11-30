"""Centralized AI provider model configuration and validation.

Defines the single source of truth for default provider model identifiers,
environment variable names, validation rules, and startup resolution across
both CLI and HTTP API entry points.
"""

from __future__ import annotations

import os
import re
from typing import Dict, Optional

from pydantic import BaseModel

DEFAULT_PROVIDER_MODELS: Dict[str, str] = {
    "gemini": "gemini-1.5-flash",
    "groq": "llama-3.3-70b-versatile",
    "deepseek": "deepseek-chat",
}

PROVIDER_MODEL_ENV_VARS: Dict[str, str] = {
    "gemini": "GEMINI_MODEL",
    "groq": "GROQ_MODEL",
    "deepseek": "DEEPSEEK_MODEL",
}

_VALID_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")

DEFAULT_PROVIDER_DAILY_TOKEN_BUDGET = 250_000
DEFAULT_GLOBAL_DAILY_TOKEN_BUDGET = 500_000
DEFAULT_PROVIDER_DAILY_REQUEST_LIMIT = 500
DEFAULT_MAX_TOKENS_PER_REQUEST = 1_024
DEFAULT_RESERVATION_TTL_SECONDS = 120

MAX_REASONABLE_DAILY_BUDGET = 100_000_000
MAX_REASONABLE_DAILY_REQUESTS = 1_000_000
MAX_REASONABLE_REQUEST_TOKENS = 1_000_000

PROVIDER_BUDGET_ENV_VARS: Dict[str, str] = {
    "gemini": "GEMINI_DAILY_TOKEN_BUDGET",
    "groq": "GROQ_DAILY_TOKEN_BUDGET",
    "deepseek": "DEEPSEEK_DAILY_TOKEN_BUDGET",
}

PROVIDER_REQUEST_LIMIT_ENV_VARS: Dict[str, str] = {
    "gemini": "GEMINI_MAX_REQUESTS_PER_DAY",
    "groq": "GROQ_MAX_REQUESTS_PER_DAY",
    "deepseek": "DEEPSEEK_MAX_REQUESTS_PER_DAY",
}


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def parse_quota_limit(
    env_var: str,
    default: Optional[int],
    *,
    max_value: int,
    allow_unlimited_flag: Optional[str] = "AI_ALLOW_UNLIMITED_BUDGET",
) -> Optional[int]:
    """Parse a non-negative integer quota limit from environment configuration.

    Missing or empty values resolve to the safe finite ``default``. Explicit
    ``"0"`` enforces zero quota allowed. ``"unlimited"`` is permitted only when
    ``AI_ALLOW_UNLIMITED_BUDGET`` is explicitly enabled.
    """
    raw = os.getenv(env_var)
    if raw is None or not raw.strip():
        return default

    cleaned = raw.strip().lower()
    if cleaned == "unlimited":
        if allow_unlimited_flag and _env_flag(allow_unlimited_flag, False):
            return None
        raise ValueError(
            f"{env_var}='unlimited' requires {allow_unlimited_flag}=true to opt into unlimited quota."
        )

    if not re.fullmatch(r"-?\d+", cleaned):
        raise ValueError(
            f"Invalid {env_var} value {raw!r}: expected non-negative integer or configured default."
        )

    parsed = int(cleaned)
    if parsed < 0:
        raise ValueError(f"Invalid {env_var} value {raw!r}: negative quota values are not allowed.")
    if parsed > max_value:
        raise ValueError(
            f"Invalid {env_var} value {raw!r}: exceeds maximum allowed bound ({max_value})."
        )
    return parsed


def normalize_and_validate_model_name(
    provider_id: str,
    raw_model: Optional[str],
    *,
    default_override: Optional[str] = None,
) -> str:
    """Validate and normalize a provider model identifier.

    Missing, empty, or whitespace-only values safely return the documented
    default model. Non-empty malformed strings raise an actionable ``ValueError``.
    """
    default_model = default_override or DEFAULT_PROVIDER_MODELS.get(provider_id, "")
    env_var = PROVIDER_MODEL_ENV_VARS.get(provider_id, f"{provider_id.upper()}_MODEL")

    if raw_model is None:
        if not default_model:
            raise ValueError(f"No default model configured for provider {provider_id!r}.")
        return default_model

    if not isinstance(raw_model, str):
        raise ValueError(
            f"Invalid {env_var} model configuration: expected string, got {type(raw_model).__name__}."
        )

    trimmed = raw_model.strip()
    if not trimmed:
        if not default_model:
            raise ValueError(f"No default model configured for provider {provider_id!r}.")
        return default_model

    if provider_id == "gemini" and trimmed.startswith("models/"):
        trimmed = trimmed[len("models/") :].strip()
        if not trimmed:
            raise ValueError(
                f"Invalid {env_var} model identifier {raw_model!r}: "
                f"model name cannot be empty after 'models/' prefix (e.g. {default_model!r})."
            )

    if (
        any(ch.isspace() for ch in trimmed)
        or ".." in trimmed
        or trimmed.startswith("/")
        or trimmed.endswith("/")
        or not _VALID_MODEL_NAME_RE.fullmatch(trimmed)
    ):
        raise ValueError(
            f"Invalid {env_var} model identifier {raw_model!r}: must be a valid "
            f"model name without whitespace, '..', or URL control characters "
            f"(e.g. {default_model!r})."
        )

    return trimmed


def resolve_provider_model(
    provider_id: str,
    explicit_model: Optional[str] = None,
    *,
    default_override: Optional[str] = None,
) -> str:
    """Resolve a provider model from an explicit override or environment variable."""
    if explicit_model is not None and explicit_model.strip():
        return normalize_and_validate_model_name(
            provider_id, explicit_model, default_override=default_override
        )
    env_var = PROVIDER_MODEL_ENV_VARS.get(provider_id, "")
    env_val = os.getenv(env_var) if env_var else None
    return normalize_and_validate_model_name(
        provider_id, env_val, default_override=default_override
    )


class ProviderModelConfig(BaseModel):
    """Startup-resolved model configuration shared across CLI and HTTP API."""

    gemini: str = DEFAULT_PROVIDER_MODELS["gemini"]
    groq: str = DEFAULT_PROVIDER_MODELS["groq"]
    deepseek: str = DEFAULT_PROVIDER_MODELS["deepseek"]

    @classmethod
    def from_env(cls) -> "ProviderModelConfig":
        """Load and validate all provider model overrides from environment variables."""
        return cls(
            gemini=resolve_provider_model("gemini"),
            groq=resolve_provider_model("groq"),
            deepseek=resolve_provider_model("deepseek"),
        )

    def model_for(self, provider_id: str) -> str:
        """Return configured model ID for ``provider_id``."""
        mapping = {
            "gemini": self.gemini,
            "groq": self.groq,
            "deepseek": self.deepseek,
        }
        if provider_id in mapping:
            return mapping[provider_id]
        raise ValueError(f"Unsupported provider_id for model lookup: {provider_id!r}")


class ProviderQuotaConfig(BaseModel):
    """Startup-validated daily token, request, and per-call quota limits."""

    gemini_daily_token_budget: Optional[int] = DEFAULT_PROVIDER_DAILY_TOKEN_BUDGET
    groq_daily_token_budget: Optional[int] = DEFAULT_PROVIDER_DAILY_TOKEN_BUDGET
    deepseek_daily_token_budget: Optional[int] = DEFAULT_PROVIDER_DAILY_TOKEN_BUDGET
    global_daily_token_budget: Optional[int] = DEFAULT_GLOBAL_DAILY_TOKEN_BUDGET
    gemini_max_requests_per_day: Optional[int] = DEFAULT_PROVIDER_DAILY_REQUEST_LIMIT
    groq_max_requests_per_day: Optional[int] = DEFAULT_PROVIDER_DAILY_REQUEST_LIMIT
    deepseek_max_requests_per_day: Optional[int] = DEFAULT_PROVIDER_DAILY_REQUEST_LIMIT
    max_tokens_per_request: int = DEFAULT_MAX_TOKENS_PER_REQUEST
    reservation_ttl_seconds: int = DEFAULT_RESERVATION_TTL_SECONDS
    allow_fallback_on_budget_exhausted: bool = False

    @classmethod
    def from_env(cls) -> "ProviderQuotaConfig":
        """Load and validate all quota limits strictly from environment variables."""
        default_req_limit = parse_quota_limit(
            "AI_MAX_REQUESTS_PER_DAY",
            DEFAULT_PROVIDER_DAILY_REQUEST_LIMIT,
            max_value=MAX_REASONABLE_DAILY_REQUESTS,
        )
        max_req_tokens = parse_quota_limit(
            "AI_MAX_TOKENS_PER_REQUEST",
            DEFAULT_MAX_TOKENS_PER_REQUEST,
            max_value=MAX_REASONABLE_REQUEST_TOKENS,
            allow_unlimited_flag=None,
        )
        if max_req_tokens is None or max_req_tokens < 1:
            raise ValueError(
                "Invalid AI_MAX_TOKENS_PER_REQUEST: must be at least 1 token per request."
            )

        ttl = parse_quota_limit(
            "AI_RESERVATION_TTL_SECONDS",
            DEFAULT_RESERVATION_TTL_SECONDS,
            max_value=86_400,
            allow_unlimited_flag=None,
        )
        if ttl is None or ttl < 1:
            raise ValueError("Invalid AI_RESERVATION_TTL_SECONDS: must be at least 1 second.")

        return cls(
            gemini_daily_token_budget=parse_quota_limit(
                "GEMINI_DAILY_TOKEN_BUDGET",
                DEFAULT_PROVIDER_DAILY_TOKEN_BUDGET,
                max_value=MAX_REASONABLE_DAILY_BUDGET,
            ),
            groq_daily_token_budget=parse_quota_limit(
                "GROQ_DAILY_TOKEN_BUDGET",
                DEFAULT_PROVIDER_DAILY_TOKEN_BUDGET,
                max_value=MAX_REASONABLE_DAILY_BUDGET,
            ),
            deepseek_daily_token_budget=parse_quota_limit(
                "DEEPSEEK_DAILY_TOKEN_BUDGET",
                DEFAULT_PROVIDER_DAILY_TOKEN_BUDGET,
                max_value=MAX_REASONABLE_DAILY_BUDGET,
            ),
            global_daily_token_budget=parse_quota_limit(
                "AI_GLOBAL_DAILY_TOKEN_BUDGET",
                DEFAULT_GLOBAL_DAILY_TOKEN_BUDGET,
                max_value=MAX_REASONABLE_DAILY_BUDGET,
            ),
            gemini_max_requests_per_day=parse_quota_limit(
                "GEMINI_MAX_REQUESTS_PER_DAY",
                default_req_limit,
                max_value=MAX_REASONABLE_DAILY_REQUESTS,
            ),
            groq_max_requests_per_day=parse_quota_limit(
                "GROQ_MAX_REQUESTS_PER_DAY",
                default_req_limit,
                max_value=MAX_REASONABLE_DAILY_REQUESTS,
            ),
            deepseek_max_requests_per_day=parse_quota_limit(
                "DEEPSEEK_MAX_REQUESTS_PER_DAY",
                default_req_limit,
                max_value=MAX_REASONABLE_DAILY_REQUESTS,
            ),
            max_tokens_per_request=max_req_tokens,
            reservation_ttl_seconds=ttl,
            allow_fallback_on_budget_exhausted=_env_flag(
                "AI_ALLOW_FALLBACK_ON_BUDGET_EXHAUSTED", False
            ),
        )

    def token_budget_for(self, provider_id: str) -> Optional[int]:
        mapping: Dict[str, Optional[int]] = {
            "gemini": self.gemini_daily_token_budget,
            "groq": self.groq_daily_token_budget,
            "deepseek": self.deepseek_daily_token_budget,
        }
        if provider_id in mapping:
            return mapping[provider_id]
        return DEFAULT_PROVIDER_DAILY_TOKEN_BUDGET

    def request_limit_for(self, provider_id: str) -> Optional[int]:
        mapping: Dict[str, Optional[int]] = {
            "gemini": self.gemini_max_requests_per_day,
            "groq": self.groq_max_requests_per_day,
            "deepseek": self.deepseek_max_requests_per_day,
        }
        if provider_id in mapping:
            return mapping[provider_id]
        return DEFAULT_PROVIDER_DAILY_REQUEST_LIMIT
