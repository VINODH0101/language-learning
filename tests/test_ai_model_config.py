"""Tests for centralized AI provider model configuration and validation."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from pathlib import Path
from typing import Any, Dict

import pytest

from engine.ai import (
    ContentGenerationEngine,
    ContentType,
    DEFAULT_PROVIDER_MODELS,
    DeepSeekProvider,
    GeminiProvider,
    GenerationContext,
    GenerationTask,
    GroqProvider,
    LanguageContext,
    ProviderModelConfig,
    TaskType,
    build_default_provider_router,
    get_capability,
)
from engine.api import ContentRecord, InMemoryContentRepository, build_default_router
from engine.models.enums import ExplanationLanguage, Language
from scripts.run_content_generation import build_router as build_cli_router


def _clear_ai_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "GEMINI_API_KEY",
        "GROQ_API_KEY",
        "DEEPSEEK_API_KEY",
        "GEMINI_MODEL",
        "GROQ_MODEL",
        "DEEPSEEK_MODEL",
        "SUPABASE_URL",
        "SUPABASE_SERVICE_ROLE_KEY",
        "SUPABASE_JWT_SECRET",
        "SUPABASE_JWT_ISSUER",
        "ADMIN_API_TOKEN",
    ):
        monkeypatch.delenv(var, raising=False)


def _story_task() -> GenerationTask:
    return GenerationTask(
        idempotency_key="model-cfg-story",
        task_type=TaskType.GENERATE_CONTENT,
        context=GenerationContext(
            content_type=ContentType.STORY,
            language=LanguageContext(
                target_language=Language.PORTUGUESE,
                explanation_language=ExplanationLanguage.EN,
            ),
            cefr_level="B1",
            topic="mercado",
        ),
        schema_name="story",
    )


def _fake_http_response(body_dict: Dict[str, Any]):
    class _Resp:
        def __init__(self, payload: bytes) -> None:
            self._payload = payload

        def read(self) -> bytes:
            return self._payload

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    return _Resp(json.dumps(body_dict).encode("utf-8"))


# --- 1. Missing env vars use documented defaults ----------------------------


def test_default_model_values_used_when_env_missing(monkeypatch: pytest.MonkeyPatch):
    _clear_ai_env(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "gm-key")
    monkeypatch.setenv("GROQ_API_KEY", "gq-key")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-key")

    cfg = ProviderModelConfig.from_env()
    assert cfg.gemini == DEFAULT_PROVIDER_MODELS["gemini"] == "gemini-1.5-flash"
    assert cfg.groq == DEFAULT_PROVIDER_MODELS["groq"] == "llama-3.3-70b-versatile"
    assert cfg.deepseek == DEFAULT_PROVIDER_MODELS["deepseek"] == "deepseek-chat"

    router = build_default_provider_router()
    assert [(item["provider_id"], item["model_id"]) for item in router.snapshot()] == [
        ("gemini", "gemini-1.5-flash"),
        ("groq", "llama-3.3-70b-versatile"),
        ("deepseek", "deepseek-chat"),
    ]


# --- 2..4: Custom Gemini, Groq, and DeepSeek models respected end-to-end ----


def test_custom_gemini_model_respected_and_enabled(monkeypatch: pytest.MonkeyPatch):
    _clear_ai_env(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "gm-key")
    monkeypatch.setenv("GEMINI_MODEL", "models/gemini-2.0-flash")

    seen_urls: list[str] = []

    def _fake_urlopen(req, timeout=30.0):
        seen_urls.append(req.full_url)
        return _fake_http_response(
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": json.dumps(
                                        {
                                            "narrative": "Fomos ao mercado central cedo.",
                                            "comprehension_questions": [
                                                {"question": "Onde?", "answer": "Ao mercado."}
                                            ],
                                        }
                                    )
                                }
                            ]
                        }
                    }
                ],
                "usageMetadata": {"promptTokenCount": 25, "candidatesTokenCount": 40},
            }
        )

    monkeypatch.setattr("engine.ai.providers.http.urlopen", _fake_urlopen)

    router = build_default_provider_router()
    snap = router.snapshot()
    assert len(snap) == 1
    assert snap[0]["model_id"] == "gemini-2.0-flash"
    assert snap[0]["enabled"] is True

    outcome = ContentGenerationEngine(router=router).generate(_story_task())
    assert outcome.success is True
    assert outcome.used_fallback is False
    assert outcome.draft is not None
    assert outcome.draft.provider == "gemini"
    assert outcome.draft.model == "gemini-2.0-flash"
    assert outcome.usage is not None and outcome.usage.model_id == "gemini-2.0-flash"
    assert seen_urls and "/models/gemini-2.0-flash:generateContent" in seen_urls[0]


def test_custom_groq_model_respected(monkeypatch: pytest.MonkeyPatch):
    _clear_ai_env(monkeypatch)
    monkeypatch.setenv("GROQ_API_KEY", "gq-key")
    monkeypatch.setenv("GROQ_MODEL", "meta-llama/llama-4-scout-17b-16e-instruct")

    seen_payloads: list[dict] = []

    def _fake_urlopen(req, timeout=30.0):
        seen_payloads.append(json.loads(req.data.decode("utf-8")))
        return _fake_http_response(
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "narrative": "Compré frutas frescas en el mercado.",
                                    "comprehension_questions": [
                                        {"question": "¿Qué compré?", "answer": "Frutas."}
                                    ],
                                }
                            )
                        }
                    }
                ],
                "usage": {"prompt_tokens": 18, "completion_tokens": 22},
            }
        )

    monkeypatch.setattr("engine.ai.providers.http.urlopen", _fake_urlopen)

    router = build_default_provider_router()
    outcome = ContentGenerationEngine(router=router).generate(_story_task())
    assert outcome.success is True
    assert outcome.used_fallback is False
    assert outcome.draft is not None
    assert outcome.draft.provider == "groq"
    assert outcome.draft.model == "meta-llama/llama-4-scout-17b-16e-instruct"
    assert seen_payloads[0]["model"] == "meta-llama/llama-4-scout-17b-16e-instruct"


def test_custom_deepseek_model_respected(monkeypatch: pytest.MonkeyPatch):
    _clear_ai_env(monkeypatch)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-key")
    monkeypatch.setenv("DEEPSEEK_MODEL", "deepseek-reasoner")

    seen_payloads: list[dict] = []

    def _fake_urlopen(req, timeout=30.0):
        seen_payloads.append(json.loads(req.data.decode("utf-8")))
        return _fake_http_response(
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "narrative": "No mercado há muitas cores.",
                                    "comprehension_questions": [
                                        {"question": "Onde?", "answer": "No mercado."}
                                    ],
                                }
                            )
                        }
                    }
                ],
                "usage": {"prompt_tokens": 14, "completion_tokens": 30},
            }
        )

    monkeypatch.setattr("engine.ai.providers.http.urlopen", _fake_urlopen)

    router = build_default_provider_router()
    outcome = ContentGenerationEngine(router=router).generate(_story_task())
    assert outcome.success is True
    assert outcome.used_fallback is False
    assert outcome.draft is not None
    assert outcome.draft.provider == "deepseek"
    assert outcome.draft.model == "deepseek-reasoner"
    assert seen_payloads[0]["model"] == "deepseek-reasoner"


# --- 5..7: CLI/HTTP parity, empty values, validation & priority intact ------


def test_cli_and_http_api_share_exact_model_configuration(
    monkeypatch: pytest.MonkeyPatch,
):
    _clear_ai_env(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "gm-secret")
    monkeypatch.setenv("GROQ_API_KEY", "gq-secret")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-secret")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-2.0-flash-lite")
    monkeypatch.setenv("GROQ_MODEL", "llama-3.1-8b-instant")
    monkeypatch.setenv("DEEPSEEK_MODEL", "deepseek-reasoner")

    cli_router = build_cli_router()
    http_router = build_default_router()

    assert http_router.admin_service is not None
    assert http_router.admin_service.router is not None

    cli_pairs = [
        (p["provider_id"], p["model_id"], p["priority"], p["enabled"])
        for p in cli_router.snapshot()
    ]
    http_pairs = [
        (p["provider_id"], p["model_id"], p["priority"], p["enabled"])
        for p in http_router.admin_service.router.snapshot()
    ]
    assert cli_pairs == http_pairs == [
        ("gemini", "gemini-2.0-flash-lite", 10, True),
        ("groq", "llama-3.1-8b-instant", 20, True),
        ("deepseek", "deepseek-reasoner", 30, True),
    ]


def test_empty_and_whitespace_model_values_fall_back_safely(
    monkeypatch: pytest.MonkeyPatch,
):
    _clear_ai_env(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "gm-key")
    monkeypatch.setenv("GROQ_API_KEY", "gq-key")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-key")
    monkeypatch.setenv("GEMINI_MODEL", "")
    monkeypatch.setenv("GROQ_MODEL", "   \t\n ")
    monkeypatch.setenv("DEEPSEEK_MODEL", "   ")

    router = build_default_provider_router()
    assert [(p["provider_id"], p["model_id"], p["enabled"]) for p in router.snapshot()] == [
        ("gemini", "gemini-1.5-flash", True),
        ("groq", "llama-3.3-70b-versatile", True),
        ("deepseek", "deepseek-chat", True),
    ]


@pytest.mark.parametrize(
    ("env_var", "bad_value"),
    [
        ("GEMINI_MODEL", "gemini 2.0 flash"),
        ("GEMINI_MODEL", "models/"),
        ("GROQ_MODEL", "../escape"),
        ("DEEPSEEK_MODEL", "deepseek?key=leak"),
    ],
)
def test_invalid_model_configuration_raises_actionable_error(
    monkeypatch: pytest.MonkeyPatch,
    env_var: str,
    bad_value: str,
):
    _clear_ai_env(monkeypatch)
    monkeypatch.setenv(env_var, bad_value)

    with pytest.raises(ValueError) as exc_info:
        build_default_provider_router()

    msg = str(exc_info.value)
    assert env_var in msg
    assert bad_value in msg


def test_direct_registry_unknown_model_and_public_api_non_exposure(
    monkeypatch: pytest.MonkeyPatch,
):
    assert get_capability("gemini", "unknown-model").enabled is False

    _clear_ai_env(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "gm-secret-no-leak")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-2.0-flash-custom")

    http_router = build_default_router()
    for method, path in (
        ("GET", "/api/health"),
        ("GET", "/api/content"),
        ("GET", "/api/discovery/categories"),
    ):
        status, _, body = http_router.dispatch(method, path)
        assert status == 200
        dumped = json.dumps(body)
        assert "gemini-2.0-flash-custom" not in dumped
        assert "gm-secret-no-leak" not in dumped


def test_daily_workflow_passes_all_provider_model_env_vars():
    workflow = Path(".github/workflows/daily_polyglot.yml").read_text(encoding="utf-8")
    gen_section = workflow.split("python scripts/run_content_generation.py")[0].split(
        "Generate Scheduled AI Content"
    )[1]
    assert "GEMINI_MODEL:" in gen_section
    assert "GROQ_MODEL:" in gen_section
    assert "DEEPSEEK_MODEL:" in gen_section
