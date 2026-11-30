"""Comprehensive tests for AI response normalization, validation, and provider fallback.

All provider HTTP calls are mocked via injectable ``http_fn`` or fake
``urlopen`` responses; no live external AI API calls are performed here.
"""

from __future__ import annotations

import io
import json
from typing import Any, Dict, List
from urllib.error import HTTPError, URLError

import pytest

from engine.ai import (
    ContentGenerationEngine,
    ContentSchedule,
    ContentType,
    DeepSeekProvider,
    DefaultProviderRouter,
    FailureCategory,
    GeminiProvider,
    GenerationContext,
    GenerationRequest,
    GenerationScheduler,
    GenerationTask,
    GroqProvider,
    InMemoryJobStore,
    LanguageContext,
    ProviderConfig,
    TaskType,
    build_router_from_env,
    normalize_provider_response,
)
from engine.ai.providers.http import ProviderHttpError, parse_json_text, post_json
from engine.models.enums import ExplanationLanguage, Language


def _make_task(
    content_type: str = "story",
    *,
    target_language: Language = Language.PORTUGUESE,
    explanation_language: ExplanationLanguage = ExplanationLanguage.EN,
    cefr_level: str = "B1",
    topic: str = "cafe",
) -> GenerationTask:
    return GenerationTask(
        idempotency_key=f"norm-{content_type}-{target_language.value}-{explanation_language.value}-{cefr_level}",
        task_type=TaskType.GENERATE_CONTENT,
        context=GenerationContext(
            content_type=ContentType(content_type),
            language=LanguageContext(
                target_language=target_language,
                explanation_language=explanation_language,
            ),
            cefr_level=cefr_level,
            topic=topic,
        ),
        schema_name=content_type,
    )


def _gemini_http_response(
    text: str,
    *,
    prompt_tokens: int = 42,
    completion_tokens: int = 88,
    response_id: str = "gem-req-1",
) -> Dict[str, Any]:
    return {
        "responseId": response_id,
        "candidates": [{"content": {"parts": [{"text": text}]}}],
        "usageMetadata": {
            "promptTokenCount": prompt_tokens,
            "candidatesTokenCount": completion_tokens,
        },
    }


def _openai_http_response(
    content: str,
    *,
    prompt_tokens: int = 35,
    completion_tokens: int = 75,
    response_id: str = "oa-req-1",
) -> Dict[str, Any]:
    return {
        "id": response_id,
        "choices": [{"message": {"content": content}}],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
        },
    }


def _valid_story_payload() -> Dict[str, Any]:
    return {
        "narrative": "Ana foi a uma cafeteria em Lisboa pedir um café.",
        "comprehension_questions": [
            {"question": "Onde Ana foi?", "answer": "A uma cafeteria em Lisboa."}
        ],
    }


def _valid_vocabulary_payload(cefr_level: str = "B1") -> Dict[str, Any]:
    return {
        "lemma": "café",
        "part_of_speech": "noun",
        "definition": "Bebida quente preparada com grãos torrados.",
        "translations": {"en": "coffee"},
        "cefr_level": cefr_level,
        "example_sentences": ["Tomamos café pela manhã."],
    }


# --- Individual provider success paths --------------------------------------


def test_gemini_structured_json_success():
    payload = _valid_story_payload()
    captured: Dict[str, Any] = {}

    def _http(**kw):
        captured.update(kw)
        return _gemini_http_response(
            json.dumps(payload), prompt_tokens=110, completion_tokens=210, response_id="gem-42"
        )

    router = DefaultProviderRouter()
    router.register(
        GeminiProvider(api_key="gm-secret", http_fn=_http),
        ProviderConfig(provider_id="gemini"),
        "gemini-1.5-flash",
    )

    engine = ContentGenerationEngine(router=router)
    task = _make_task(
        "story",
        target_language=Language.PORTUGUESE,
        explanation_language=ExplanationLanguage.EN,
        cefr_level="B2",
    )
    outcome = engine.generate(task)

    assert outcome.success is True
    assert outcome.used_fallback is False
    assert outcome.attempted_providers == ["gemini"]
    assert outcome.draft is not None
    assert outcome.draft.provider == "gemini"
    assert outcome.draft.model == "gemini-1.5-flash"
    assert outcome.draft.target_language == "pt"
    assert outcome.draft.explanation_language == "en"
    assert outcome.draft.cefr_level == "B2"
    assert outcome.draft.content["narrative"] == payload["narrative"]
    assert captured["payload"]["generationConfig"]["responseMimeType"] == "application/json"
    assert outcome.usage is not None
    assert outcome.usage.provider_id == "gemini"
    assert outcome.usage.model_id == "gemini-1.5-flash"
    assert outcome.usage.prompt_tokens == 110
    assert outcome.usage.completion_tokens == 210
    assert outcome.usage.request_id == "gem-42"
    assert outcome.usage.status == "success"


def test_groq_plain_text_json_success():
    payload = _valid_vocabulary_payload("A2")
    captured: Dict[str, Any] = {}

    def _http(**kw):
        captured.update(kw)
        return _openai_http_response(
            json.dumps(payload), prompt_tokens=64, completion_tokens=128, response_id="groq-99"
        )

    router = DefaultProviderRouter()
    router.register(
        GroqProvider(api_key="gq-secret", http_fn=_http),
        ProviderConfig(provider_id="groq"),
        "llama-3.3-70b-versatile",
    )

    engine = ContentGenerationEngine(router=router)
    task = _make_task(
        "vocabulary",
        target_language=Language.SPANISH,
        explanation_language=ExplanationLanguage.PT,
        cefr_level="A2",
        topic="café",
    )
    outcome = engine.generate(task)

    assert outcome.success is True
    assert outcome.used_fallback is False
    assert outcome.attempted_providers == ["groq"]
    assert outcome.draft is not None
    assert outcome.draft.provider == "groq"
    assert outcome.draft.model == "llama-3.3-70b-versatile"
    assert outcome.draft.target_language == "es"
    assert outcome.draft.explanation_language == "pt"
    assert outcome.draft.cefr_level == "A2"
    assert outcome.draft.content["lemma"] == "café"
    assert captured["payload"]["response_format"] == {"type": "json_object"}
    assert outcome.usage is not None
    assert outcome.usage.provider_id == "groq"
    assert outcome.usage.prompt_tokens == 64
    assert outcome.usage.completion_tokens == 128
    assert outcome.usage.request_id == "groq-99"
    assert outcome.usage.status == "success"


def test_deepseek_plain_text_json_success():
    payload = {
        "grammar_topic": "Pretérito Perfeito",
        "explanation": "Used for completed past actions.",
        "examples": [{"target": "Ontem falei com ele.", "translation": "Yesterday I spoke with him."}],
    }
    captured: Dict[str, Any] = {}

    def _http(**kw):
        captured.update(kw)
        return _openai_http_response(
            json.dumps(payload), prompt_tokens=90, completion_tokens=150, response_id="ds-7"
        )

    router = DefaultProviderRouter()
    router.register(
        DeepSeekProvider(api_key="ds-secret", http_fn=_http),
        ProviderConfig(provider_id="deepseek"),
        "deepseek-chat",
    )

    engine = ContentGenerationEngine(router=router)
    task = _make_task(
        "grammar",
        target_language=Language.PORTUGUESE,
        explanation_language=ExplanationLanguage.ES,
        cefr_level="B1",
        topic="Pretérito",
    )
    outcome = engine.generate(task)

    assert outcome.success is True
    assert outcome.used_fallback is False
    assert outcome.attempted_providers == ["deepseek"]
    assert outcome.draft is not None
    assert outcome.draft.provider == "deepseek"
    assert outcome.draft.model == "deepseek-chat"
    assert outcome.draft.target_language == "pt"
    assert outcome.draft.explanation_language == "es"
    assert outcome.draft.cefr_level == "B1"
    assert outcome.draft.content["grammar_topic"] == "Pretérito Perfeito"
    assert captured["payload"]["response_format"] == {"type": "json_object"}
    assert outcome.usage is not None
    assert outcome.usage.provider_id == "deepseek"
    assert outcome.usage.prompt_tokens == 90
    assert outcome.usage.completion_tokens == 150
    assert outcome.usage.request_id == "ds-7"


# --- Markdown fences & shared normalization --------------------------------


@pytest.mark.parametrize(
    "raw_text",
    [
        f"```json\n{json.dumps(_valid_story_payload())}\n```",
        f"```\n{json.dumps(_valid_story_payload())}\n```",
        f"Here is your JSON lesson:\n```json\n{json.dumps(_valid_story_payload())}\n```\nDone.",
    ],
)
def test_markdown_code_fences_normalized_cleanly(raw_text: str):
    router = DefaultProviderRouter()
    router.register(
        GroqProvider(
            api_key="gq-secret",
            http_fn=lambda **kw: _openai_http_response(raw_text),
        ),
        ProviderConfig(provider_id="groq"),
        "llama-3.3-70b-versatile",
    )
    engine = ContentGenerationEngine(router=router)
    outcome = engine.generate(_make_task("story"))
    assert outcome.success is True
    assert outcome.used_fallback is False
    assert outcome.draft is not None
    assert outcome.draft.provider == "groq"
    assert outcome.draft.content["narrative"] == _valid_story_payload()["narrative"]


@pytest.mark.parametrize(
    "bad_text",
    [
        "",
        "   \n\t ",
        "not json at all",
        '{"narrative": "unclosed"',
        '{"narrative": "ok"} trailing garbage',
        "```json\n{bad json}\n```",
        "[1, 2, 3]",
    ],
)
def test_malformed_json_rejected_by_normalization_and_router(bad_text: str):
    normalized = normalize_provider_response(bad_text)
    assert normalized.ok is False
    assert normalized.failure == FailureCategory.INVALID_RESPONSE

    router = DefaultProviderRouter()
    router.register(
        DeepSeekProvider(
            api_key="ds-secret",
            http_fn=lambda **kw: _openai_http_response(bad_text, prompt_tokens=15, completion_tokens=5),
        ),
        ProviderConfig(provider_id="deepseek"),
        "deepseek-chat",
    )
    res, attempted = router.generate_with_fallback(
        _make_task("story"), "prompt", {"type": "object", "required": ["narrative"]}
    )
    assert attempted == ["deepseek"]
    assert res is not None
    assert res.failure == FailureCategory.INVALID_RESPONSE
    assert res.content is None
    assert res.usage is not None
    assert res.usage.status == "failed"
    assert res.usage.failure_category == FailureCategory.INVALID_RESPONSE

    assert parse_json_text("```json\n{broken\n```") is None


def test_missing_required_fields_rejected_as_schema_violation():
    incomplete = json.dumps({"narrative": "Only narrative, no comprehension_questions"})
    router = DefaultProviderRouter()
    router.register(
        GroqProvider(
            api_key="gq-secret",
            http_fn=lambda **kw: _openai_http_response(incomplete, prompt_tokens=20, completion_tokens=10),
        ),
        ProviderConfig(provider_id="groq"),
        "llama-3.3-70b-versatile",
    )
    engine = ContentGenerationEngine(router=router)
    outcome = engine.generate(_make_task("story"))

    assert outcome.success is True
    assert outcome.used_fallback is True
    assert outcome.draft is not None
    assert outcome.draft.provider == "deterministic"
    assert "groq" in outcome.failure_details
    assert outcome.failure_details["groq"].startswith("schema_violation")
    assert outcome.provider_usages[0].status == "failed"
    assert outcome.provider_usages[0].failure_category == FailureCategory.SCHEMA_VIOLATION


def test_invalid_cefr_metadata_rejected_and_valid_metadata_preserved():
    # 1. Provider payload contains invalid CEFR metadata -> rejected by normalization + router.
    bad_vocab = json.dumps(_valid_vocabulary_payload(cefr_level="Z9"))
    router = DefaultProviderRouter()
    router.register(
        GeminiProvider(
            api_key="gm-secret",
            http_fn=lambda **kw: _gemini_http_response(bad_vocab),
        ),
        ProviderConfig(provider_id="gemini"),
        "gemini-1.5-flash",
    )
    engine = ContentGenerationEngine(router=router)
    outcome = engine.generate(_make_task("vocabulary", cefr_level="B1"))
    assert outcome.used_fallback is True
    assert outcome.draft is not None
    assert outcome.draft.cefr_level == "B1"
    assert "gemini" in outcome.failure_details
    assert outcome.failure_details["gemini"].startswith("schema_violation")

    # 2. Provider tries to inject conflicting meta block -> stripped so authoritative task metadata stays intact.
    spoofed_story = {
        **_valid_story_payload(),
        "meta": {
            "content_type": "story",
            "target_language": "en",
            "explanation_language": "es",
            "cefr_level": "A1",
            "title": "Spoof",
            "summary": "Spoof",
        },
    }
    router2 = DefaultProviderRouter()
    router2.register(
        GroqProvider(
            api_key="gq-secret",
            http_fn=lambda **kw: _openai_http_response(json.dumps(spoofed_story)),
        ),
        ProviderConfig(provider_id="groq"),
        "llama-3.3-70b-versatile",
    )
    outcome2 = ContentGenerationEngine(router=router2).generate(
        _make_task(
            "story",
            target_language=Language.PORTUGUESE,
            explanation_language=ExplanationLanguage.EN,
            cefr_level="C1",
        )
    )
    assert outcome2.success is True
    assert outcome2.used_fallback is False
    assert outcome2.draft is not None
    assert outcome2.draft.target_language == "pt"
    assert outcome2.draft.explanation_language == "en"
    assert outcome2.draft.cefr_level == "C1"

    # 3. Task with invalid CEFR fails hard with SCHEMA_VIOLATION (never falls back to fake valid content).
    invalid_task = _make_task("story", cefr_level="Z9")
    bad_outcome = ContentGenerationEngine(router=router2).generate(invalid_task)
    assert bad_outcome.success is False
    assert bad_outcome.failure == FailureCategory.SCHEMA_VIOLATION
    assert bad_outcome.used_fallback is False


# --- Timeouts, rate limits, fallback chain, and attribution -----------------


def test_provider_timeout_handling(monkeypatch):
    def _timeout_urlopen(req, timeout=30.0):
        raise TimeoutError("timed out")

    monkeypatch.setattr("engine.ai.providers.http.urlopen", _timeout_urlopen)
    with pytest.raises(ProviderHttpError) as exc_info:
        post_json("https://example.invalid/v1/test", payload={"x": 1}, timeout=30.0)
    assert exc_info.value.category == FailureCategory.TIMEOUT

    def _urlerror_timeout(req, timeout=30.0):
        raise URLError(TimeoutError("handshake timed out"))

    monkeypatch.setattr("engine.ai.providers.http.urlopen", _urlerror_timeout)
    with pytest.raises(ProviderHttpError) as exc_info2:
        post_json("https://example.invalid/v1/test", payload={"x": 1}, timeout=30.0)
    assert exc_info2.value.category == FailureCategory.TIMEOUT

    router = DefaultProviderRouter()
    router.register(
        GeminiProvider(
            api_key="gm-secret-token",
            http_fn=lambda **kw: (_ for _ in ()).throw(
                ProviderHttpError(FailureCategory.TIMEOUT, "timeout calling ?key=gm-secret-token")
            ),
        ),
        ProviderConfig(provider_id="gemini"),
        "gemini-1.5-flash",
    )
    res, attempted = router.generate_with_fallback(
        _make_task("story"), "prompt", {"type": "object", "required": ["narrative"]}
    )
    assert attempted == ["gemini"]
    assert res is not None
    assert res.failure == FailureCategory.TIMEOUT
    assert res.error is not None and "gm-secret-token" not in res.error
    assert router.snapshot()[0]["health"] == "cooldown"


def test_provider_rate_limiting_handling(monkeypatch):
    def _rate_limit_urlopen(req, timeout=30.0):
        raise HTTPError(
            req.full_url, 429, "Too Many Requests", hdrs={}, fp=io.BytesIO(b"rate limit")
        )

    monkeypatch.setattr("engine.ai.providers.http.urlopen", _rate_limit_urlopen)
    with pytest.raises(ProviderHttpError) as exc_info:
        post_json("https://example.invalid/v1/test", payload={"x": 1})
    assert exc_info.value.category == FailureCategory.RATE_LIMIT


def test_primary_failure_followed_by_secondary_provider_success():
    story = _valid_story_payload()

    def _gemini_timeout(**kw):
        raise ProviderHttpError(FailureCategory.TIMEOUT, "Gemini request timed out")

    def _groq_fenced_story(**kw):
        return _openai_http_response(
            f"```json\n{json.dumps(story)}\n```",
            prompt_tokens=80,
            completion_tokens=160,
            response_id="groq-fallback-1",
        )

    router = DefaultProviderRouter()
    router.register(
        GeminiProvider(api_key="gm-k", http_fn=_gemini_timeout),
        ProviderConfig(provider_id="gemini"),
        "gemini-1.5-flash",
    )
    router.register(
        GroqProvider(api_key="gq-k", http_fn=_groq_fenced_story),
        ProviderConfig(provider_id="groq"),
        "llama-3.3-70b-versatile",
    )
    router.register(
        DeepSeekProvider(
            api_key="ds-k",
            http_fn=lambda **kw: _openai_http_response(json.dumps(story)),
        ),
        ProviderConfig(provider_id="deepseek"),
        "deepseek-chat",
    )

    engine = ContentGenerationEngine(router=router)
    outcome = engine.generate(_make_task("story"))

    assert outcome.success is True
    assert outcome.used_fallback is False
    assert outcome.attempted_providers == ["gemini", "groq"]
    assert outcome.draft is not None
    assert outcome.draft.provider == "groq"
    assert outcome.draft.model == "llama-3.3-70b-versatile"
    assert "gemini" in outcome.failure_details
    assert "timeout" in outcome.failure_details["gemini"]
    assert len(outcome.provider_usages) == 2
    assert outcome.provider_usages[0].provider_id == "gemini"
    assert outcome.provider_usages[0].status == "failed"
    assert outcome.provider_usages[0].failure_category == FailureCategory.TIMEOUT
    assert outcome.provider_usages[1].provider_id == "groq"
    assert outcome.provider_usages[1].status == "success"
    assert outcome.usage is not None
    assert outcome.usage.provider_id == "groq"
    assert outcome.usage.prompt_tokens == 80
    assert outcome.usage.completion_tokens == 160


def test_multi_provider_fallback_reaches_third_provider_and_tracks_usage():
    vocab = _valid_vocabulary_payload("B2")

    router = DefaultProviderRouter()
    router.register(
        GeminiProvider(
            api_key="gm-k",
            http_fn=lambda **kw: _gemini_http_response("{malformed", prompt_tokens=12, completion_tokens=3),
        ),
        ProviderConfig(provider_id="gemini"),
        "gemini-1.5-flash",
    )
    router.register(
        GroqProvider(
            api_key="gq-k",
            http_fn=lambda **kw: (_ for _ in ()).throw(
                ProviderHttpError(FailureCategory.RATE_LIMIT, "HTTP 429 from groq")
            ),
        ),
        ProviderConfig(provider_id="groq"),
        "llama-3.3-70b-versatile",
    )
    router.register(
        DeepSeekProvider(
            api_key="ds-k",
            http_fn=lambda **kw: _openai_http_response(
                json.dumps(vocab), prompt_tokens=55, completion_tokens=95, response_id="ds-win"
            ),
        ),
        ProviderConfig(provider_id="deepseek"),
        "deepseek-chat",
    )

    recorded_usage = []
    scheduler = GenerationScheduler(
        ContentGenerationEngine(router=router),
        InMemoryJobStore(),
        max_attempts=1,
        sleep_fn=lambda _: None,
        on_usage=recorded_usage.append,
    )
    report = scheduler.run(
        [
            ContentSchedule(
                id="multi-fallback-vocab",
                content_type="vocabulary",
                target_language="pt",
                explanation_language="en",
                cefr_level="B2",
                topic="café",
            )
        ]
    )

    assert report.jobs_completed == 1
    assert report.jobs_failed == 0
    assert len(recorded_usage) == 3
    assert [(u.provider_id, u.model_id, u.status, u.failure_category) for u in recorded_usage] == [
        ("gemini", "gemini-1.5-flash", "failed", FailureCategory.INVALID_RESPONSE),
        ("groq", "llama-3.3-70b-versatile", "failed", FailureCategory.RATE_LIMIT),
        ("deepseek", "deepseek-chat", "success", None),
    ]
    assert recorded_usage[2].prompt_tokens == 55
    assert recorded_usage[2].completion_tokens == 95
    assert recorded_usage[2].request_id == "ds-win"


def test_all_providers_failing_activates_deterministic_fallback():
    router = DefaultProviderRouter()
    router.register(
        GeminiProvider(
            api_key="gm-k",
            http_fn=lambda **kw: _gemini_http_response("", prompt_tokens=5, completion_tokens=0),
        ),
        ProviderConfig(provider_id="gemini"),
        "gemini-1.5-flash",
    )
    router.register(
        GroqProvider(
            api_key="gq-k",
            http_fn=lambda **kw: _openai_http_response("{not json", prompt_tokens=7, completion_tokens=2),
        ),
        ProviderConfig(provider_id="groq"),
        "llama-3.3-70b-versatile",
    )
    router.register(
        DeepSeekProvider(
            api_key="ds-k",
            http_fn=lambda **kw: {"choices": []},
        ),
        ProviderConfig(provider_id="deepseek"),
        "deepseek-chat",
    )

    engine = ContentGenerationEngine(router=router)
    outcome = engine.generate(_make_task("story", cefr_level="B1"))

    assert outcome.success is True
    assert outcome.used_fallback is True
    assert outcome.attempted_providers == ["gemini", "groq", "deepseek"]
    assert outcome.draft is not None
    assert outcome.draft.provider == "deterministic"
    assert outcome.draft.model is None
    assert outcome.draft.validation.passed is True
    assert set(outcome.failure_details.keys()) == {"gemini", "groq", "deepseek"}
    assert all(u.status == "failed" for u in outcome.provider_usages)
    assert [u.provider_id for u in outcome.provider_usages] == ["gemini", "groq", "deepseek"]


def test_build_router_from_env_registers_configured_providers(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "gm-env")
    monkeypatch.setenv("GROQ_API_KEY", "gq-env")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-env")

    router = build_router_from_env()
    ids = [item["provider_id"] for item in router.snapshot()]
    assert ids == ["gemini", "groq", "deepseek"]


@pytest.mark.parametrize(
    ("content_type", "payload"),
    [
        (
            "story",
            {
                "narrative": "Um passeio tranquilo pelo parque.",
                "comprehension_questions": [{"question": "Onde?", "answer": "Parque"}],
            },
        ),
        (
            "conversation",
            {
                "scenario": "Na padaria",
                "dialogue": [
                    {"speaker": "Cliente", "line": "Bom dia, quero um pão."},
                    {"speaker": "Atendente", "line": "Com certeza!"},
                ],
            },
        ),
        (
            "poetry",
            {
                "lines": ["O vento sopra suave,", "no jardim da manhã."],
                "interpretation": "Nature and calm.",
                "copyright": "Original work",
            },
        ),
        (
            "grammar",
            {
                "grammar_topic": "Artigos definidos",
                "explanation": "O, A, OS, AS indicate grammatical gender and number.",
                "examples": [{"sentence": "A casa é grande."}],
            },
        ),
        (
            "vocabulary",
            {
                "lemma": "janela",
                "part_of_speech": "substantivo",
                "definition": "Abertura na parede para entrar luz.",
                "cefr_level": "A1",
            },
        ),
        (
            "academic_essay",
            {
                "topic": "Ensino bilíngue",
                "thesis": "A educação bilíngue amplia o repertório cognitivo.",
                "introduction": "Diversos estudos examinam o tema.",
                "arguments": [{"point": "Melhora a flexibilidade mental."}],
                "conclusion": "O investimento escolar gera benefícios duradouros.",
            },
        ),
        (
            "cultural_article",
            {
                "article_body": "A música popular brasileira dialoga com várias tradições.",
                "source_references": [{"source_name": "Editorial", "url": ""}],
            },
        ),
        (
            "practice",
            {
                "skill": "reading",
                "exercise_type": "multiple_choice",
                "instructions": "Select the best option.",
                "questions": [{"prompt": "Hello?", "options": ["Olá", "Adeus"], "correct": "Olá"}],
                "correct_answers": ["Olá"],
            },
        ),
    ],
)
@pytest.mark.parametrize("provider_kind", ["gemini", "groq", "deepseek"])
def test_all_eight_content_types_work_across_all_three_providers(
    provider_kind: str, content_type: str, payload: Dict[str, Any]
):
    router = DefaultProviderRouter()
    if provider_kind == "gemini":
        router.register(
            GeminiProvider(
                api_key="gm-k",
                http_fn=lambda **kw: _gemini_http_response(json.dumps(payload)),
            ),
            ProviderConfig(provider_id="gemini"),
            "gemini-1.5-flash",
        )
    elif provider_kind == "groq":
        router.register(
            GroqProvider(
                api_key="gq-k",
                http_fn=lambda **kw: _openai_http_response(json.dumps(payload)),
            ),
            ProviderConfig(provider_id="groq"),
            "llama-3.3-70b-versatile",
        )
    else:
        router.register(
            DeepSeekProvider(
                api_key="ds-k",
                http_fn=lambda **kw: _openai_http_response(
                    f"```json\n{json.dumps(payload)}\n```"
                ),
            ),
            ProviderConfig(provider_id="deepseek"),
            "deepseek-chat",
        )

    outcome = ContentGenerationEngine(router=router).generate(_make_task(content_type))
    assert outcome.success is True
    assert outcome.used_fallback is False
    assert outcome.draft is not None
    assert outcome.draft.provider == provider_kind
    assert outcome.draft.content_type == content_type
    assert outcome.draft.validation.passed is True


def test_empty_provider_envelopes_classified_as_invalid_response():
    gem = GeminiProvider(api_key="k", http_fn=lambda **kw: {"candidates": []})
    groq = GroqProvider(api_key="k", http_fn=lambda **kw: {"choices": []})
    ds = DeepSeekProvider(api_key="k", http_fn=lambda **kw: {"choices": [{"message": {"content": None}}]})

    req = GenerationRequest(task=_make_task("story"), prompt="hi")
    for prov in (gem, groq, ds):
        res = prov.generate(req)
        assert res.failure == FailureCategory.INVALID_RESPONSE
        assert res.content is None
        assert res.usage is not None
        assert res.usage.status == "failed"


def test_hindi_metadata_rejected_by_normalization():
    bad = normalize_provider_response(
        json.dumps(
            {
                **_valid_story_payload(),
                "meta": {"target_language": "hi", "cefr_level": "B1"},
            }
        )
    )
    assert bad.ok is False
    assert bad.failure == FailureCategory.SCHEMA_VIOLATION

    bad_expected = normalize_provider_response(
        _valid_story_payload(),
        expected_target_language="hi",
        expected_explanation_language="en",
        expected_cefr_level="B1",
    )
    assert bad_expected.ok is False
    assert bad_expected.failure == FailureCategory.SCHEMA_VIOLATION
