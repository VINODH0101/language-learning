"""Comprehensive test suite for the Multi-Layer AI Content Quality Validation System.

Covers all eight content types across English, Portuguese, and Spanish,
deterministic structural/language/CEFR/content-specific checks, optional bounded
AI-assisted evaluation (mocked), Supabase & review queue persistence, edit +
re-validation workflows, approval guardrails, and backward compatibility.
No live LLM API calls are made.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from engine.ai import (
    AIProvider,
    AIEvaluatorConfig,
    CapabilityRecord,
    ContentDraft,
    ContentGenerationEngine,
    ContentSchedule,
    ContentType,
    ContentValidator,
    DefaultProviderRouter,
    FailureCategory,
    GenerationContext,
    GenerationResult,
    GenerationScheduler,
    GenerationTask,
    InMemoryProviderUsageStore,
    LanguageContext,
    ProviderConfig,
    ProviderQuotaConfig,
    ProviderUsage,
    RouterBackedAIEvaluator,
    SupabaseJobStore,
    SupabaseRestClient,
    TaskType,
    ValidationReport,
    ValidationSeverity,
)
from engine.api import (
    AdminContentService,
    ContentAccessService,
    ContentFilters,
    DiscoveryAccessService,
    HttpApiRouter,
    SupabaseContentRepository,
)
from engine.ai.discovery_manager import DiscoveryManager
from engine.models.enums import ExplanationLanguage, Language
from tests.test_ai_supabase_persistence import FakePostgrestServer


def _meta(
    content_type: str,
    *,
    target_language: str = "pt",
    explanation_language: str = "en",
    cefr_level: str = "B1",
    title: str = "Sample Unit",
    summary: str = "Clear pedagogical learning objective for learners.",
    provenance: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "content_type": content_type,
        "target_language": target_language,
        "explanation_language": explanation_language,
        "cefr_level": cefr_level,
        "title": title,
        "summary": summary,
    }
    if provenance is not None:
        data["provenance"] = provenance
    return data


def _valid_fixtures() -> Dict[str, Dict[str, Any]]:
    return {
        "vocabulary": {
            "meta": _meta(
                "vocabulary",
                target_language="pt",
                explanation_language="en",
                cefr_level="B1",
                title="madrugada",
                summary="Vocabulary unit for 'madrugada' meaning dawn or early morning.",
            ),
            "lemma": "madrugada",
            "part_of_speech": "noun",
            "definition": "The early hours of the morning before sunrise.",
            "translations": {"en": "dawn", "es": "madrugada"},
            "cefr_level": "B1",
            "example_sentences": [
                "Ela saiu de casa na madrugada de domingo para pegar o trem.",
                "Na madrugada silenciosa, apenas a padaria estava aberta.",
            ],
            "synonyms": ["aurora", "amanhecer"],
            "antonyms": ["anoitecer"],
        },
        "grammar": {
            "meta": _meta(
                "grammar",
                target_language="es",
                explanation_language="en",
                cefr_level="B1",
                title="Pretérito Perfecto vs Indefinido",
                summary="Distinguish recent completed actions from distant past events in Spanish.",
            ),
            "grammar_topic": "Contrasting 'pretérito perfecto' with 'indefinido'",
            "explanation": (
                "Use the pretérito perfecto for actions linked to the present time frame, "
                "and use the indefinido for completed actions in a closed past period."
            ),
            "rules": [
                "Choose 'hoy' or 'esta semana' cues with the compound past.",
                "Choose 'ayer' or 'en 2020' cues with the simple preterite.",
            ],
            "examples": [
                {
                    "sentence": "Esta mañana he hablado con mi profesora sobre el proyecto.",
                    "translation": "This morning I have spoken with my teacher about the project.",
                },
                {
                    "sentence": "Ayer hablé con el director en la oficina.",
                    "translation": "Yesterday I spoke with the director in the office.",
                },
            ],
        },
        "story": {
            "meta": _meta(
                "story",
                target_language="pt",
                explanation_language="en",
                cefr_level="B1",
                title="O Café da Esquina",
                summary="Short narrative in Portuguese about a neighborhood bakery at sunrise.",
            ),
            "narrative": (
                "Era uma manhã tranquila em Lisboa quando Helena chegou à padaria da esquina. "
                "Ela pediu um café quente e conversou com o padeiro sobre o tempo. "
                "Antes de sair para o trabalho, prometeu voltar no sábado com seus amigos."
            ),
            "characters": [{"name": "Helena", "role": "protagonist"}],
            "comprehension_questions": [
                {
                    "question": "Where did Helena go in the morning?",
                    "answer": "To the neighborhood bakery.",
                }
            ],
            "answer_key": ["To the neighborhood bakery."],
        },
        "conversation": {
            "meta": _meta(
                "conversation",
                target_language="es",
                explanation_language="en",
                cefr_level="A2",
                title="En la estación de tren",
                summary="Realistic Spanish dialogue asking about train departures at the station.",
            ),
            "scenario": "Buying a train ticket at Madrid Atocha",
            "participants": ["Viajera", "Empleado"],
            "dialogue": [
                {
                    "speaker": "Viajera",
                    "line": "Buenos días, ¿a qué hora sale el próximo tren para Toledo?",
                    "translation": "Good morning, what time does the next train to Toledo leave?",
                },
                {
                    "speaker": "Empleado",
                    "line": "Sale a las diez y cuarto desde el andén número cuatro.",
                    "translation": "It leaves at quarter past ten from platform four.",
                },
                {
                    "speaker": "Viajera",
                    "line": "Muchas gracias, quiero un billete de ida y vuelta, por favor.",
                    "translation": "Thank you very much, I would like a round-trip ticket, please.",
                },
            ],
        },
        "poetry": {
            "meta": _meta(
                "poetry",
                target_language="pt",
                explanation_language="en",
                cefr_level="B2",
                title="Maré Calma",
                summary="Original Portuguese free-verse poem exploring quiet coastal tides.",
                provenance={
                    "source_name": "Lexilume Original Verse Collection",
                    "license_name": "CC-BY-4.0",
                    "attribution": "Lexilume Editorial Poets",
                },
            ),
            "lines": [
                "Na areia fria ficam os passos lentos,",
                "o vento guarda segredos do cais antigo,",
                "e o mar responde sem pressa nem ruído.",
            ],
            "interpretation": (
                "This original free-verse poem uses coastal imagery to reflect patience and memory."
            ),
            "cultural_context": "Atlantic coastal motifs are central across Lusophone poetry.",
            "copyright": "Original work created for Lexilume (CC-BY-4.0).",
        },
        "academic_essay": {
            "meta": _meta(
                "academic_essay",
                target_language="en",
                explanation_language="pt",
                cefr_level="C1",
                title="Multilingual Education Policy",
                summary="Academic essay arguing for early bilingual reading curricula.",
            ),
            "topic": "Benefits of sustained bilingual reading programs in secondary education",
            "introduction": (
                "Modern language curricula increasingly emphasize authentic reading exposure "
                "alongside explicit grammatical instruction."
            ),
            "thesis": (
                "Sustained bilingual reading programs significantly improve academic vocabulary "
                "retention and cross-linguistic analytical skills."
            ),
            "arguments": [
                {
                    "point": (
                        "Repeated contextual encounters allow learners to infer register "
                        "and collocations more accurately than isolated word lists."
                    )
                },
                {
                    "point": (
                        "Structured comparison between two academic registers fosters "
                        "metalinguistic awareness across disciplines."
                    )
                },
            ],
            "evidence": [
                {
                    "source_name": "Journal of Applied Linguistics",
                    "point": "Longitudinal study on extensive reading cohorts.",
                }
            ],
            "conclusion": (
                "Therefore, embedding guided bilingual reading into weekly instruction yields "
                "durable comprehension and analytical gains."
            ),
        },
        "cultural_article": {
            "meta": _meta(
                "cultural_article",
                target_language="es",
                explanation_language="en",
                cefr_level="B2",
                title="La sobremesa en España",
                summary="Cultural article explaining the tradition of sobremesa after shared meals.",
            ),
            "region": "Iberian Peninsula",
            "country": "Spain",
            "topic": "La sobremesa",
            "article_body": (
                "En muchas ciudades y pueblos de España, la sobremesa es el momento tranquilo "
                "después de comer cuando las personas permanecen en la mesa para conversar. "
                "Esta costumbre varía según la región, el día de la semana y el contexto familiar."
            ),
            "cultural_notes": [
                "In many households, conversations after lunch can last well over an hour on weekends."
            ],
            "source_references": [
                {
                    "source_name": "Instituto Cervantes Cultural Notes",
                    "url": "https://cvc.cervantes.es/cultura",
                }
            ],
        },
        "practice": {
            "meta": _meta(
                "practice",
                target_language="pt",
                explanation_language="en",
                cefr_level="A2",
                title="Prepositions of Place",
                summary="Practice choosing accurate Portuguese prepositions of location.",
            ),
            "skill": "grammar",
            "exercise_type": "multiple_choice",
            "instructions": "Choose the option that best completes each Portuguese sentence.",
            "questions": [
                {
                    "prompt": "O livro está ___ mesa da sala.",
                    "options": ["na", "pelo", "entre"],
                    "correct": "na",
                    "explanation": "'na' (em + a) expresses static location on top of the table.",
                }
            ],
            "correct_answers": ["na"],
            "explanations": [
                "'na' (em + a) correctly indicates location on the feminine noun 'mesa'."
            ],
        },
    }


# --- 1. All 8 content types valid fixtures -----------------------------------


@pytest.mark.parametrize(
    "content_type",
    [
        "vocabulary",
        "grammar",
        "story",
        "conversation",
        "poetry",
        "academic_essay",
        "cultural_article",
        "practice",
    ],
)
def test_all_eight_content_types_pass_multi_layer_validation(content_type: str):
    validator = ContentValidator()
    fixtures = _valid_fixtures()
    report = validator.validate(content_type, fixtures[content_type])

    assert report.passed is True
    assert report.errors == []
    assert report.score is not None and report.score >= 85.0
    assert report.validator_version == "2.0.0"
    assert report.content_type == content_type
    assert {"structural", "language", "cefr_pedagogy", "content_specific"} <= set(report.checks.keys())
    assert all(chk.passed for chk in report.checks.values())


# --- 2. Layer A: Structural validation ---------------------------------------


def test_structural_rejects_missing_fields_unexpected_fields_and_bad_urls():
    validator = ContentValidator()

    # Missing meta & wrong root
    bad_root = validator.validate("story", ["not", "an", "object"])
    assert bad_root.passed is False
    assert bad_root.score is not None and bad_root.score <= 45.0

    # Missing required body fields + unexpected field + invalid URL + nonfinite float
    bad_article = {
        "meta": _meta(
            "cultural_article",
            target_language="es",
            explanation_language="en",
            provenance={
                "source_name": "Wiki",
                "license_name": "CC",
                "attribution": "Editor",
                "source_url": "javascript:alert(1)",
            },
        ),
        "article_body": "   ",  # whitespace-only required string
        "source_references": [],  # empty required array
        "unexpected_extra": {"score": float("nan")},
    }
    report = validator.validate("cultural_article", bad_article)
    assert report.passed is False
    rules = {i.rule for i in report.issues}
    assert "structural.empty_required_text" in rules
    assert "structural.empty_required_array" in rules
    assert "structural.unexpected_field" in rules
    assert "structural.invalid_url" in rules
    assert "structural.nonfinite_number" in rules
    assert report.score is not None and report.score <= 45.0


# --- 3. Layer B: Language consistency, mixing & Hindi exclusion --------------


def test_wrong_target_language_rejected_as_hard_failure():
    validator = ContentValidator()
    story = _valid_fixtures()["story"]
    # Request PT story, supply clearly English narrative
    story["narrative"] = (
        "Yesterday morning Elena walked through the quiet streets and bought fresh bread "
        "because she always enjoys talking with her neighbors before work."
    )
    report = validator.validate("story", story)
    assert report.passed is False
    assert any(i.rule == "language.mismatch" and i.location == "narrative" for i in report.issues)


def test_wrong_explanation_language_rejected_and_quoted_examples_allowed():
    validator = ContentValidator()
    grammar = _valid_fixtures()["grammar"]

    # Wrong explanation language (Portuguese explanation when English was requested)
    bad_grammar = {
        **grammar,
        "explanation": (
            "Você usa esse tempo verbal também para ações que começaram ontem e não terminaram "
            "ainda pelo contexto da frase."
        ),
    }
    bad_report = validator.validate("grammar", bad_grammar)
    assert bad_report.passed is False
    assert any(
        i.rule == "language.mismatch" and i.location == "explanation"
        for i in bad_report.issues
    )

    # Explanation in English that quotes Spanish target forms must NOT fail falsely
    quoted_grammar = {
        **grammar,
        "explanation": (
            "Use phrases like 'esta mañana he hablado con mi amigo' when the timeframe is open, "
            "and use 'ayer hablé con ellos' for closed past events."
        ),
    }
    ok_report = validator.validate("grammar", quoted_grammar)
    assert ok_report.passed is True


def test_unexpected_language_mixing_and_hindi_strictly_blocked():
    validator = ContentValidator()
    story = _valid_fixtures()["story"]
    story["narrative"] = (
        "Era uma manhã tranquila em Lisboa quando Helena saiu de casa para trabalhar. "
        "However, the neighbors were already waiting outside their building because the bus never arrived on time."
    )
    mix_report = validator.validate("story", story)
    assert mix_report.passed is False
    assert any(i.rule == "language.unexpected_mixing" for i in mix_report.issues)

    # Hindi code and Devanagari script blocked across all fields
    hindi_vocab = _valid_fixtures()["vocabulary"]
    hindi_vocab["translations"] = {"en": "dawn", "hi": "भोर"}
    hi_report = validator.validate("vocabulary", hindi_vocab)
    assert hi_report.passed is False
    assert any(i.rule == "language.forbidden_hindi" for i in hi_report.issues)


# --- 4. Layer C: CEFR mismatch signals, placeholders, repetition -------------


def test_cefr_mismatch_signals_warnings_and_degenerate_looping_errors():
    validator = ContentValidator()

    # Complex C1-like discourse under A1 -> warning (does not hard-block creative input)
    a1_story = _valid_fixtures()["story"]
    a1_story["meta"]["cefr_level"] = "A1"
    a1_story["meta"]["target_language"] = "en"
    a1_story["narrative"] = (
        "Notwithstanding the overwhelming administrative complexity surrounding municipal infrastructure "
        "modernization, the neighborhood committee nevertheless persisted in implementing comprehensive "
        "architectural restorations throughout the historic quarter, furthermore coordinating meticulously "
        "with preservation specialists."
    )
    a1_report = validator.validate("story", a1_story)
    assert a1_report.passed is True
    assert any(i.rule == "cefr.complexity_above_level" and i.severity == ValidationSeverity.WARNING for i in a1_report.issues)

    # Elementary prose under C1 -> warning
    c1_essay = _valid_fixtures()["academic_essay"]
    c1_essay["meta"]["cefr_level"] = "C1"
    c1_essay["introduction"] = "Cats sleep. Dogs run. Birds fly. Fish swim."
    c1_essay["thesis"] = "Pets are fun."
    c1_essay["arguments"] = [{"point": "Dogs bark."}]
    c1_essay["conclusion"] = "We like pets."
    c1_report = validator.validate("academic_essay", c1_essay)
    assert c1_report.passed is True
    assert any(i.rule == "cefr.complexity_below_level" for i in c1_report.issues)

    # Degenerate 3x repetition -> hard failure; placeholder -> hard failure
    loop_story = _valid_fixtures()["story"]
    loop_story["narrative"] = (
        "Helena caminhou pela rua calma até a padaria. "
        "Helena caminhou pela rua calma até a padaria. "
        "Helena caminhou pela rua calma até a padaria."
    )
    loop_report = validator.validate("story", loop_story)
    assert loop_report.passed is False
    assert any(i.rule == "pedagogy.degenerate_repetition" for i in loop_report.issues)

    todo_story = _valid_fixtures()["story"]
    todo_story["narrative"] = "TODO: insert Portuguese story here."
    todo_report = validator.validate("story", todo_story)
    assert todo_report.passed is False
    assert any(i.rule == "pedagogy.placeholder_content" for i in todo_report.issues)


# --- 5. Layer D: Dedicated rules across all 8 types --------------------------


def test_vocabulary_duplicate_entry_and_antonym_conflict():
    validator = ContentValidator()
    vocab = _valid_fixtures()["vocabulary"]

    dup_report = validator.validate(
        "vocabulary", vocab, context={"existing_lemmas": ["Madrugada"]}
    )
    assert dup_report.passed is False
    assert any(i.rule == "vocabulary.duplicate_entry" for i in dup_report.issues)

    conflict_vocab = {**vocab, "synonyms": ["aurora"], "antonyms": ["aurora", "madrugada"]}
    conflict_report = validator.validate("vocabulary", conflict_vocab)
    assert conflict_report.passed is False
    rules = {i.rule for i in conflict_report.issues}
    assert "vocabulary.synonym_antonym_conflict" in rules
    assert "vocabulary.self_antonym" in rules


def test_grammar_invalid_and_contradictory_examples_caught():
    validator = ContentValidator()
    grammar = _valid_fixtures()["grammar"]
    grammar["examples"] = [
        {"sentence": "*Ayer he hablado mucho.", "is_correct": False},
        {"note": "missing sentence"},
    ]
    report = validator.validate("grammar", grammar)
    assert report.passed is False
    rules = {i.rule for i in report.issues}
    assert "grammar.contradictory_example" in rules
    assert "grammar.missing_example_sentence" in rules


def test_conversation_incoherent_turns_and_undeclared_speaker():
    validator = ContentValidator()
    conv = _valid_fixtures()["conversation"]

    # Single speaker + duplicate consecutive turn
    mono = {
        **conv,
        "participants": ["Viajera"],
        "dialogue": [
            {"speaker": "Viajera", "line": "Buenos días, quiero un billete para Toledo."},
            {"speaker": "Viajera", "line": "Buenos días, quiero un billete para Toledo."},
        ],
    }
    mono_report = validator.validate("conversation", mono)
    assert mono_report.passed is False
    rules = {i.rule for i in mono_report.issues}
    assert "conversation.single_speaker_only" in rules
    assert "conversation.duplicate_consecutive_turn" in rules

    # Undeclared stranger speaker
    stranger = {
        **conv,
        "dialogue": [
            *conv["dialogue"],
            {"speaker": "Desconocido", "line": "¿Dónde está el andén cinco?"},
        ],
    }
    stranger_report = validator.validate("conversation", stranger)
    assert stranger_report.passed is False
    assert any(i.rule == "conversation.undeclared_speaker" for i in stranger_report.issues)


def test_poetry_provenance_enforced_without_rhyme_restrictions():
    validator = ContentValidator()
    poem = _valid_fixtures()["poetry"]

    # Bare "Public domain" without attribution/provenance -> ERROR
    bare_pd = {
        "meta": _meta("poetry", target_language="pt", explanation_language="en"),
        "lines": poem["lines"],
        "interpretation": poem["interpretation"],
        "copyright": "Public domain",
    }
    pd_report = validator.validate("poetry", bare_pd)
    assert pd_report.passed is False
    assert any(i.rule == "poetry.public_domain_missing_provenance" for i in pd_report.issues)

    # "All rights reserved" -> ERROR
    restricted = {**poem, "copyright": "All rights reserved."}
    assert validator.validate("poetry", restricted).passed is False

    # Unrhymed experimental free verse with proper provenance -> passes cleanly
    free_verse = {
        **poem,
        "lines": [
            "Os navios deixam riscos brancos na água escura,",
            "o vento frio traz notícias de longe,",
            "ninguém responde além das gaivotas.",
        ],
    }
    assert validator.validate("poetry", free_verse).passed is True


def test_cultural_article_references_and_generalization_warnings():
    validator = ContentValidator()
    article = _valid_fixtures()["cultural_article"]

    # Missing references -> ERROR
    no_refs = {**article, "source_references": []}
    assert validator.validate("cultural_article", no_refs).passed is False

    # Sweeping generalization + statistical claim without external URL -> WARNING (still passes for review)
    flagged_article = {
        **article,
        "article_body": (
            "En España todos los ciudadanos siempre hacen sobremesa durante tres horas sin excepción. "
            "Según cifras de 1995, el 98% de las familias siguen exactamente esta rutina."
        ),
        "source_references": [{"source_name": "Editorial cultural summary", "url": ""}],
    }
    warn_report = validator.validate("cultural_article", flagged_article)
    assert warn_report.passed is True
    rules = {i.rule for i in warn_report.issues}
    assert "cultural_article.cultural_generalization" in rules
    assert "cultural_article.unverified_factual_claim" in rules


def test_academic_essay_structure_problems():
    validator = ContentValidator()
    essay = _valid_fixtures()["academic_essay"]

    collapsed = {
        **essay,
        "introduction": "Bilingual reading helps all students learn faster.",
        "thesis": "Bilingual reading helps all students learn faster.",
        "conclusion": "Bilingual reading helps all students learn faster.",
    }
    col_report = validator.validate("academic_essay", collapsed)
    assert col_report.passed is False
    assert any(i.rule == "academic_essay.collapsed_sections" for i in col_report.issues)

    bad_ev = {**essay, "evidence": [{"empty": True}]}
    ev_report = validator.validate("academic_essay", bad_ev)
    assert ev_report.passed is False
    assert any(i.rule == "academic_essay.malformed_evidence" for i in ev_report.issues)


def test_practice_exercises_multiple_correct_no_correct_and_contradictions():
    validator = ContentValidator()
    base = _valid_fixtures()["practice"]

    # Multiple correct answers in single-choice
    multi = {
        **base,
        "questions": [
            {
                "prompt": "O livro está ___ mesa.",
                "options": [
                    {"text": "na", "is_correct": True},
                    {"text": "pelo", "is_correct": True},
                    {"text": "entre", "is_correct": False},
                ],
                "correct": ["na", "pelo"],
            }
        ],
    }
    multi_report = validator.validate("practice", multi)
    assert multi_report.passed is False
    assert any(i.rule == "practice.multiple_correct_answers" for i in multi_report.issues)

    # No correct answer
    no_ans = {
        **base,
        "questions": [{"prompt": "O livro está ___ mesa.", "options": ["na", "pelo", "entre"]}],
        "correct_answers": [""],
    }
    no_ans_report = validator.validate("practice", no_ans)
    assert no_ans_report.passed is False
    assert any(i.rule == "practice.no_correct_answer" for i in no_ans_report.issues)

    # Contradictory explanation affirming distractor
    contra = {
        **base,
        "explanations": ["The correct answer is pelo in this context."],
    }
    contra_report = validator.validate("practice", contra)
    assert contra_report.passed is False
    assert any(i.rule == "practice.contradictory_explanation" for i in contra_report.issues)


# --- 6. Warnings vs hard failures & backward compatibility -------------------


def test_warnings_preserve_passed_and_errors_cap_score():
    # Hard error cannot be hidden by high manual score
    blocked = ValidationReport(passed=True, score=98.0, errors=["Critical schema error"])
    assert blocked.passed is False
    assert blocked.score is not None and blocked.score <= 45.0

    # Legacy warnings-only report stays passed
    legacy_warn = ValidationReport(passed=True, warnings=["Short explanation."])
    assert legacy_warn.passed is True
    assert legacy_warn.score is not None and legacy_warn.score > 50.0


# --- 7. Optional bounded Phase 4 AI-assisted evaluator -----------------------


class _MockEvalProvider(AIProvider):
    def __init__(self, response_content: Any, *, sleep_s: float = 0.0, raise_exc: bool = False):
        self._content = response_content
        self._sleep_s = sleep_s
        self._raise_exc = raise_exc
        self.calls = 0

    @property
    def provider_id(self) -> str:
        return "gemini"

    def capability(self, model_id: str) -> CapabilityRecord:
        return CapabilityRecord(
            provider_id="gemini",
            model_id=model_id,
            enabled=True,
            content_types=[c.value for c in ContentType],
            task_types=["validate"],
            priority=1,
        )

    def generate(self, request) -> GenerationResult:
        return self.generate_structured(request, {})

    def generate_structured(self, request, schema) -> GenerationResult:
        self.calls += 1
        if self._sleep_s:
            time.sleep(self._sleep_s)
        if self._raise_exc:
            raise RuntimeError("boom")
        return GenerationResult(
            provider_id="gemini",
            model_id=request.task.context.topic or "gemini-eval-test",
            content=self._content,
            usage=ProviderUsage(
                provider_id="gemini",
                model_id="gemini-eval-test",
                prompt_version="eval-test",
                prompt_tokens=40,
                completion_tokens=60,
                status="success",
            ),
        )

    def health_check(self) -> bool:
        return True

    def get_usage(self, result):
        return result.usage


def test_optional_ai_evaluator_disabled_by_default_and_bounded_when_enabled(monkeypatch):
    monkeypatch.delenv("AI_QUALITY_EVALUATOR_ENABLED", raising=False)
    default_cfg = AIEvaluatorConfig.from_env()
    assert default_cfg.enabled is False

    # Invalid evaluator timeout fails explicitly
    monkeypatch.setenv("AI_EVALUATOR_TIMEOUT_SECONDS", "999")
    with pytest.raises(ValueError):
        AIEvaluatorConfig.from_env()
    monkeypatch.delenv("AI_EVALUATOR_TIMEOUT_SECONDS", raising=False)

    # Enabled evaluator records usage, surfaces subjective warnings, and never overrides hard failures
    usage_store = InMemoryProviderUsageStore()
    quota_cfg = ProviderQuotaConfig(
        gemini_daily_token_budget=5000,
        global_daily_token_budget=10000,
        gemini_max_requests_per_day=100,
        max_tokens_per_request=2048,
    )
    mock_provider = _MockEvalProvider(
        json.dumps(
            {
                "naturalness_score": 8.5,
                "clarity_score": 9.0,
                "cefr_appropriateness_score": 8.0,
                "pedagogical_usefulness_score": 8.8,
                "cultural_sensitivity_notes": ["Clarify regional greeting variations."],
                "factual_uncertainty_flags": [],
                "overall_notes": "Clear and engaging B1 dialogue.",
            }
        )
    )
    evaluator = RouterBackedAIEvaluator(
        config=AIEvaluatorConfig(
            enabled=True,
            provider_id="gemini",
            model_id="gemini-eval-test",
            timeout_seconds=2.0,
            max_retries=1,
            max_tokens=256,
        ),
        provider=mock_provider,
        usage_store=usage_store,
        quota_config=quota_cfg,
    )
    validator = ContentValidator(ai_evaluator=evaluator)

    # Passing draft invokes evaluator once and captures usage & subjective note
    report_ok = validator.validate("story", _valid_fixtures()["story"])
    assert report_ok.passed is True
    assert mock_provider.calls == 1
    assert report_ok.ai_evaluation is not None
    assert report_ok.ai_evaluation.status == "completed"
    assert report_ok.ai_evaluation.naturalness_score == 8.5
    assert any(i.rule == "ai_evaluation.cultural_sensitivity" for i in report_ok.issues)
    summaries = usage_store.load_daily_summary()
    assert summaries["gemini"].confirmed_tokens == 100

    # Deterministic failure skips AI evaluation and never overrides failure
    bad_story = _valid_fixtures()["story"]
    bad_story["narrative"] = ""
    report_fail = validator.validate("story", bad_story)
    assert report_fail.passed is False
    assert mock_provider.calls == 1  # unchanged!
    assert report_fail.ai_evaluation is not None
    assert report_fail.ai_evaluation.status == "skipped_hard_failure"

    # Timeout degrades gracefully without failing deterministic pass
    slow_provider = _MockEvalProvider({}, sleep_s=0.35)
    slow_eval = RouterBackedAIEvaluator(
        config=AIEvaluatorConfig(
            enabled=True,
            provider_id="gemini",
            model_id="gemini-eval-test",
            timeout_seconds=0.1,
            max_retries=0,
            max_tokens=256,
        ),
        provider=slow_provider,
    )
    slow_report = ContentValidator(ai_evaluator=slow_eval).validate(
        "story", _valid_fixtures()["story"]
    )
    assert slow_report.passed is True
    assert slow_report.ai_evaluation is not None
    assert slow_report.ai_evaluation.status == "timeout"

    # Unexpected provider exception degrades safely & reconciles failure without crashing
    err_provider = _MockEvalProvider({}, raise_exc=True)
    err_eval = RouterBackedAIEvaluator(
        config=AIEvaluatorConfig(
            enabled=True,
            provider_id="gemini",
            model_id="gemini-eval-test",
            timeout_seconds=1.0,
            max_retries=0,
            max_tokens=256,
        ),
        provider=err_provider,
        usage_store=usage_store,
        quota_config=quota_cfg,
    )
    err_report = ContentValidator(ai_evaluator=err_eval).validate(
        "story", _valid_fixtures()["story"]
    )
    assert err_report.passed is True
    assert err_report.ai_evaluation is not None
    assert err_report.ai_evaluation.status == "failed"


# --- 8. Persistence, review guardrails & re-validation workflow --------------


def test_validation_persistence_approval_guardrails_and_revalidation_http_flow():
    server = FakePostgrestServer()
    client = SupabaseRestClient("https://example.supabase.co", "service-key", rest_fn=server)
    job_store = SupabaseJobStore(client)
    repo = SupabaseContentRepository(client)
    admin = AdminContentService(repository=repo, router=DefaultProviderRouter())
    learner_api = ContentAccessService(repo)
    scheduler = GenerationScheduler(
        ContentGenerationEngine(),
        job_store,
        max_attempts=1,
        sleep_fn=lambda _: None,
        on_review=admin.submit_draft,
    )
    http_router = HttpApiRouter(
        content_service=learner_api,
        discovery_service=DiscoveryAccessService(DiscoveryManager()),
        admin_service=admin,
        scheduler=scheduler,
        admin_token="val-secret",
    )
    auth = {"Authorization": "Bearer val-secret"}

    # Generate a vocabulary draft (deterministic fallback has missing translations/examples -> warnings, passed=True)
    status, _, gen_report = http_router.dispatch(
        "POST",
        "/api/admin/generation/run",
        headers=auth,
        body={
            "schedules": [
                ContentSchedule(
                    id="val-vocab",
                    content_type="vocabulary",
                    target_language="pt",
                    explanation_language="en",
                    cefr_level="B1",
                    topic="aurora",
                ).model_dump()
            ]
        },
    )
    assert status == 200
    assert gen_report["jobs_completed"] == 1

    # Both content_validation_reports and content_review_items persisted structured validation details
    assert len(server.tables["content_validation_reports"]) >= 2  # job report + review report
    review_row = server.tables["content_review_items"][0]
    assert review_row["validation_passed"] is True
    assert isinstance(review_row["validation_report"], dict)
    assert review_row["validation_report"]["validator_version"] == "2.0.0"
    assert len(review_row["validation_report"]["warnings"]) >= 1
    assert review_row["reason_flagged"]  # warning preserved for admin

    review_id = review_row["id"]

    # Direct submission of a hard-failing draft to submit_draft is rejected
    bad_draft = ContentDraft(
        idempotency_key="bad-draft-1",
        content_type="story",
        target_language="pt",
        explanation_language="en",
        cefr_level="B1",
        title="Bad",
        summary="Bad",
        content={"meta": _meta("story"), "narrative": "", "comprehension_questions": []},
        validation=ValidationReport(passed=False, errors=["narrative empty"]),
        provider="fake",
    )
    with pytest.raises(ValueError):
        admin.submit_draft(bad_draft)

    # Admin edits the pending review item into a broken state (Hindi / empty definition) -> re-validation blocks approval
    status, _, edited_bad = http_router.dispatch(
        "POST",
        f"/api/admin/reviews/{review_id}/revalidate",
        headers=auth,
        body={
            "content": {
                "lemma": "aurora",
                "part_of_speech": "noun",
                "definition": "   ",
            }
        },
    )
    assert status == 200
    assert edited_bad["draft"]["validation"]["passed"] is False
    assert server.tables["content_review_items"][0]["validation_passed"] is False

    # Attempting to approve while failing validation returns 400 and does NOT publish
    approve_status, _, approve_err = http_router.dispatch(
        "POST", f"/api/admin/reviews/{review_id}/approve", headers=auth
    )
    assert approve_status == 400
    assert "validation" in approve_err["error"].lower()
    assert learner_api.list_content(ContentFilters()).total == 0

    # Admin fixes the content and re-validates -> passes and allows approval & publication
    status, _, edited_good = http_router.dispatch(
        "POST",
        f"/api/admin/reviews/{review_id}/revalidate",
        headers=auth,
        body={
            "content": {
                "lemma": "aurora",
                "part_of_speech": "noun",
                "definition": "The first light of morning in the sky.",
                "translations": {"en": "dawn"},
                "example_sentences": ["Vimos a aurora sobre o mar tranquilo."],
            }
        },
    )
    assert status == 200
    assert edited_good["draft"]["validation"]["passed"] is True
    assert server.tables["content_review_items"][0]["validation_passed"] is True

    status, _, approved = http_router.dispatch(
        "POST", f"/api/admin/reviews/{review_id}/approve", headers=auth
    )
    assert status == 200
    assert approved["status"] == "published"
    assert learner_api.list_content(ContentFilters()).total == 1

    # Direct validation check endpoint works for admin
    check_status, _, check_payload = http_router.dispatch(
        "POST",
        "/api/admin/validation/check",
        headers=auth,
        body={"content_type": "poetry", "content": _valid_fixtures()["poetry"]},
    )
    assert check_status == 200
    assert check_payload["passed"] is True


def test_migration_019_and_rollback_sql_integrity():
    root = Path(__file__).resolve().parent.parent
    up_sql = (
        root / "supabase" / "migrations" / "019_validation_reports_and_review_integration.sql"
    ).read_text(encoding="utf-8")
    down_sql = (
        root / "supabase" / "migrations" / "rollback" / "019_rollback.sql"
    ).read_text(encoding="utf-8")

    for required in (
        "ALTER TABLE public.content_validation_reports",
        "review_item_id",
        "validator_version",
        "issues JSONB",
        "checks JSONB",
        "ai_evaluation JSONB",
        "ALTER TABLE public.content_review_items",
        "validation_passed BOOLEAN",
        "validation_report JSONB",
        "ck_content_review_items_approved_must_pass_validation",
    ):
        assert required in up_sql

    assert "DROP CONSTRAINT IF EXISTS ck_content_review_items_approved_must_pass_validation" in down_sql
    assert "DROP COLUMN IF EXISTS validation_report" in down_sql
