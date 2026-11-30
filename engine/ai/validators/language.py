"""Layer B: Deterministic language consistency, script, and mixing checks.

Supports English (``en``), Portuguese (``pt``), and Spanish (``es``) while
rejecting Hindi (``hi`` / Devanagari). Calibrated to avoid false rejections on
short strings, proper nouns, shared cognates, or quoted examples.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

from .models import ValidationCheckResult, ValidationIssue, ValidationSeverity

_SUPPORTED_LANGS = ("en", "pt", "es")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_QUOTED_SPAN_RE = re.compile(r'(["\'\u00ab\u201c`])(?:(?=(\\?))\2.)*?\1')
_TOKEN_RE = re.compile(r"[a-zà-öø-ÿñçãõáéíóúâêôü']+")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")

# Exclusive / high-signal markers per language: {word: weight}
_PT_MARKERS: Dict[str, float] = {
    "não": 2.5,
    "são": 2.4,
    "estão": 2.4,
    "você": 2.5,
    "vocês": 2.5,
    "pelo": 2.0,
    "pela": 2.0,
    "pelos": 2.0,
    "pelas": 2.0,
    "dos": 2.0,
    "das": 2.0,
    "da": 1.4,
    "num": 2.2,
    "numa": 2.2,
    "à": 2.0,
    "às": 2.2,
    "ao": 1.8,
    "aos": 2.2,
    "também": 2.5,
    "então": 2.5,
    "eles": 2.0,
    "elas": 2.0,
    "dele": 2.2,
    "dela": 2.2,
    "nós": 2.2,
    "meu": 2.0,
    "minha": 2.0,
    "seus": 1.8,
    "suas": 1.8,
    "isso": 2.2,
    "isto": 2.2,
    "aquilo": 2.2,
    "muito": 2.0,
    "muita": 2.0,
    "muitos": 2.0,
    "muitas": 2.0,
    "mais": 2.0,
    "já": 2.0,
    "ainda": 2.0,
    "ontem": 2.2,
    "manhã": 2.4,
    "amanhã": 2.5,
    "hoje": 2.2,
    "olá": 2.4,
    "obrigado": 2.4,
    "obrigada": 2.4,
    "fazer": 2.0,
    "foi": 2.0,
    "foram": 2.0,
    "é": 2.2,
    "em": 1.9,
    "um": 1.8,
    "uma": 1.8,
    "uns": 1.9,
    "umas": 1.9,
    "e": 1.6,
    "com": 1.9,
    "sem": 1.5,
    "os": 1.8,
    "tenho": 2.0,
    "tem": 1.8,
    "têm": 2.4,
    "estou": 1.9,
    "português": 2.5,
    "embora": 2.2,
    "através": 2.4,
    "portanto": 2.2,
    "além": 2.2,
    "apenas": 2.0,
    "sobre": 1.0,
    "entre": 1.0,
    "quando": 2.0,
    "onde": 2.0,
    "quem": 2.2,
    "qual": 2.0,
    "trabalho": 2.0,
    "padaria": 2.0,
    "coração": 2.5,
    "cidade": 2.0,
    "rua": 2.0,
}

_ES_MARKERS: Dict[str, float] = {
    "el": 1.8,
    "la": 1.8,
    "los": 2.0,
    "las": 2.0,
    "del": 1.9,
    "al": 1.8,
    "en": 1.9,
    "un": 1.8,
    "una": 1.8,
    "unos": 2.0,
    "unas": 2.0,
    "y": 2.0,
    "con": 1.9,
    "pero": 2.2,
    "muy": 2.2,
    "más": 2.2,
    "también": 2.5,
    "entonces": 2.2,
    "ellos": 2.2,
    "ellas": 2.2,
    "usted": 2.4,
    "ustedes": 2.4,
    "nosotros": 2.2,
    "vosotros": 2.4,
    "mi": 1.4,
    "mis": 1.8,
    "tus": 1.9,
    "esto": 2.0,
    "eso": 2.0,
    "aquello": 2.2,
    "mucho": 2.0,
    "mucha": 2.0,
    "muchos": 2.0,
    "muchas": 2.0,
    "todavía": 2.5,
    "ayer": 2.2,
    "hoy": 2.2,
    "mañana": 2.5,
    "hola": 2.4,
    "gracias": 2.4,
    "hacer": 2.0,
    "fue": 2.0,
    "fueron": 2.2,
    "hay": 2.0,
    "tiene": 2.0,
    "tienen": 2.2,
    "tengo": 2.0,
    "hablar": 2.0,
    "estoy": 1.9,
    "español": 2.5,
    "aunque": 2.2,
    "además": 2.2,
    "mientras": 2.2,
    "siempre": 2.0,
    "nunca": 1.2,
    "cuando": 2.2,
    "donde": 2.0,
    "quien": 2.2,
    "cual": 2.0,
    "hacia": 2.0,
    "hasta": 2.0,
    "sobre": 1.0,
    "entre": 1.0,
    "ciudad": 2.0,
    "calle": 2.2,
    "panadería": 2.4,
    "trabajo": 2.0,
    "corazón": 2.4,
    "es": 1.7,
    "son": 1.6,
}

_EN_MARKERS: Dict[str, float] = {
    "the": 2.2,
    "and": 2.1,
    "of": 2.0,
    "to": 1.9,
    "is": 2.0,
    "are": 2.0,
    "was": 2.1,
    "were": 2.1,
    "been": 2.2,
    "being": 2.2,
    "have": 2.0,
    "has": 2.0,
    "had": 2.0,
    "that": 2.0,
    "this": 2.0,
    "these": 2.1,
    "those": 2.1,
    "with": 2.1,
    "from": 2.0,
    "they": 2.1,
    "their": 2.2,
    "them": 2.1,
    "which": 2.1,
    "would": 2.2,
    "could": 2.2,
    "should": 2.2,
    "there": 2.0,
    "where": 2.1,
    "when": 2.1,
    "what": 2.1,
    "who": 2.0,
    "why": 2.0,
    "how": 2.0,
    "every": 2.1,
    "about": 2.0,
    "because": 2.1,
    "although": 2.2,
    "however": 2.2,
    "nevertheless": 2.3,
    "between": 2.0,
    "through": 2.1,
    "before": 2.0,
    "after": 2.0,
    "you": 2.0,
    "your": 2.1,
    "she": 2.1,
    "he": 1.8,
    "her": 2.0,
    "his": 2.0,
    "our": 2.0,
    "its": 2.0,
    "into": 2.0,
    "not": 1.9,
    "doesn't": 2.5,
    "don't": 2.5,
    "isn't": 2.5,
    "won't": 2.5,
    "can't": 2.5,
    "didn't": 2.5,
    "doesn't": 2.5,
    "hello": 2.0,
    "morning": 2.0,
    "english": 2.2,
    "grammar": 1.8,
    "word": 1.8,
    "words": 1.8,
    "sentence": 1.8,
    "sentences": 1.8,
    "because": 2.1,
    "while": 2.0,
    "during": 2.0,
    "always": 2.0,
    "never": 2.0,
    "sometimes": 2.1,
    "students": 2.0,
    "people": 2.0,
    "reading": 2.0,
    "writing": 2.0,
    "choose": 2.1,
    "option": 2.0,
    "correct": 1.8,
}

# Soft shared cues (help identify PT/ES vs EN without tipping PT vs ES on their own).
_SHARED_ROMANCE_TOKENS = {"de", "que", "por", "para", "como", "esta", "este", "uno"}


class LanguageDetectionProfile(BaseModel):
    detected: Optional[str] = None
    confidence: float = 0.0
    token_count: int = 0
    scores: Dict[str, float] = Field(default_factory=lambda: {"en": 0.0, "pt": 0.0, "es": 0.0})
    hindi_detected: bool = False


def contains_hindi_script(text: str) -> bool:
    return bool(_DEVANAGARI_RE.search(text or ""))


def _strip_quoted_examples(text: str) -> str:
    """Remove quoted snippets so cited target-language examples don't skew explanation checks."""
    cleaned = _QUOTED_SPAN_RE.sub(" ", text)
    return re.sub(r"\s+", " ", cleaned).strip()


def detect_language_profile(text: str) -> LanguageDetectionProfile:
    """Compute language evidence scores for English, Portuguese, and Spanish."""
    if not text or not text.strip():
        return LanguageDetectionProfile()

    if contains_hindi_script(text):
        return LanguageDetectionProfile(hindi_detected=True)

    lowered = text.lower()
    tokens = _TOKEN_RE.findall(lowered)
    if not tokens:
        return LanguageDetectionProfile()

    scores = {"en": 0.0, "pt": 0.0, "es": 0.0}

    # Orthographic & punctuation cues.
    if "¿" in text or "¡" in text:
        scores["es"] += 2.6 * (text.count("¿") + text.count("¡"))
    if "ñ" in lowered:
        scores["es"] += 3.0 * lowered.count("ñ")
    for ch in ("ã", "õ", "ç"):
        if ch in lowered:
            scores["pt"] += 2.4 * lowered.count(ch)
    for ch in ("ê", "ô", "à"):
        if ch in lowered:
            scores["pt"] += 1.6 * lowered.count(ch)

    for tok in tokens:
        if tok in _PT_MARKERS:
            scores["pt"] += _PT_MARKERS[tok]
        if tok in _ES_MARKERS:
            scores["es"] += _ES_MARKERS[tok]
        if tok in _EN_MARKERS:
            scores["en"] += _EN_MARKERS[tok]
        if tok in _SHARED_ROMANCE_TOKENS:
            scores["pt"] += 0.35
            scores["es"] += 0.35

        # Morphological suffix heuristics (mild, non-decisive alone).
        if len(tok) >= 5:
            if tok.endswith(("ção", "ções", "ões", "ães")) or "nh" in tok or "lh" in tok:
                scores["pt"] += 1.5
            elif tok.endswith(("ción", "ciones", "dad", "tad")):
                scores["es"] += 1.4
            elif tok.endswith(("tion", "tions", "ing", "ness", "ly")) and not any(
                c in tok for c in "ãõçñáéíóú"
            ):
                scores["en"] += 1.0
            if "'" in tok and tok.endswith(("'s", "n't", "'re", "'ve", "'ll")):
                scores["en"] += 2.0

    best_lang = max(_SUPPORTED_LANGS, key=lambda l: scores[l])
    sorted_scores = sorted(scores.values(), reverse=True)
    top_score = sorted_scores[0]
    second_score = sorted_scores[1] if len(sorted_scores) > 1 else 0.0

    if top_score < 1.2:
        return LanguageDetectionProfile(
            detected=None, confidence=0.0, token_count=len(tokens), scores=scores
        )

    margin = top_score - second_score
    total = sum(scores.values()) or 1.0
    confidence = min(1.0, (margin / max(top_score, 1.0)) * 0.6 + (top_score / total) * 0.4)

    # Very close PT vs ES tie without distinguishing cues -> inconclusive.
    if margin < 0.8 and top_score < 4.0:
        detected = None
    else:
        detected = best_lang

    return LanguageDetectionProfile(
        detected=detected,
        confidence=round(confidence, 3),
        token_count=len(tokens),
        scores={k: round(v, 2) for k, v in scores.items()},
    )


def _scan_for_hindi(value: Any, path: str, issues: List[ValidationIssue]) -> None:
    if isinstance(value, str):
        if contains_hindi_script(value):
            issues.append(
                ValidationIssue(
                    location=path or "content",
                    severity=ValidationSeverity.ERROR,
                    rule="language.forbidden_hindi",
                    message="Hindi / Devanagari script is strictly excluded from Lexilume.",
                    suggestion="Use only English ('en'), Portuguese ('pt'), or Spanish ('es').",
                    layer="language",
                )
            )
    elif isinstance(value, dict):
        for k, v in value.items():
            key_lower = str(k).strip().lower()
            child = f"{path}.{k}" if path else str(k)
            if k in {"translations", "language", "target_language", "explanation_language"} or (
                isinstance(path, str) and path.endswith("translations") and key_lower == "hi"
            ):
                if key_lower == "hi" or (isinstance(v, str) and v.strip().lower() == "hi"):
                    issues.append(
                        ValidationIssue(
                            location=child,
                            severity=ValidationSeverity.ERROR,
                            rule="language.forbidden_hindi",
                            message="Hindi language code 'hi' is strictly forbidden.",
                            suggestion="Remove 'hi' entries and restrict languages to 'en', 'pt', 'es'.",
                            layer="language",
                        )
                    )
            _scan_for_hindi(v, child, issues)
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            _scan_for_hindi(item, f"{path}[{idx}]", issues)


def _evaluate_field_language(
    *,
    text: str,
    expected_lang: str,
    location: str,
    role_label: str,
    issues: List[ValidationIssue],
    strip_quotes: bool = False,
    allow_langs: Optional[Tuple[str, ...]] = None,
) -> LanguageDetectionProfile:
    """Validate text against expected_lang (or allow_langs), scaling severity by confidence."""
    probe = _strip_quoted_examples(text) if strip_quotes else text
    profile = detect_language_profile(probe)
    if profile.hindi_detected:
        # Already captured by recursive Hindi scan, avoid duplicate issue if same path.
        return profile

    accepted = allow_langs or (expected_lang,)
    if profile.detected is None or profile.detected in accepted:
        return profile

    detected = profile.detected
    expected_score = profile.scores.get(expected_lang, 0.0)
    detected_score = profile.scores.get(detected, 0.0)
    margin = detected_score - expected_score

    # Require substantial length and unambiguous signal before blocking as hard error.
    is_strong_mismatch = (
        profile.token_count >= 7
        and margin >= 3.2
        and detected_score >= 4.0
        and profile.confidence >= 0.45
    )

    if is_strong_mismatch:
        issues.append(
            ValidationIssue(
                location=location,
                severity=ValidationSeverity.ERROR,
                rule="language.mismatch",
                message=(
                    f"{role_label} appears to be written in '{detected}' instead of "
                    f"expected '{expected_lang}' (scores={profile.scores})."
                ),
                suggestion=f"Rewrite or translate {location} into '{expected_lang}'.",
                layer="language",
            )
        )
    elif profile.token_count >= 4 and margin >= 2.0:
        issues.append(
            ValidationIssue(
                location=location,
                severity=ValidationSeverity.WARNING,
                rule="language.possible_mismatch",
                message=(
                    f"Short or ambiguous text in {location} shows '{detected}' cues "
                    f"while expecting '{expected_lang}'."
                ),
                suggestion=f"Verify that {location} matches '{expected_lang}'.",
                layer="language",
            )
        )
    return profile


def _check_language_mixing(
    text: str,
    *,
    expected_lang: str,
    location: str,
    issues: List[ValidationIssue],
) -> None:
    """Detect unexpected language switching across sentences within a single passage."""
    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(text) if s.strip()]
    if len(sentences) < 2:
        return

    foreign_strong: List[str] = []
    foreign_mild: List[str] = []
    for sent in sentences:
        prof = detect_language_profile(sent)
        if prof.detected and prof.detected != expected_lang and prof.token_count >= 6:
            margin = prof.scores.get(prof.detected, 0.0) - prof.scores.get(expected_lang, 0.0)
            if margin >= 3.5 and prof.token_count >= 7:
                foreign_strong.append(prof.detected)
            elif margin >= 2.0:
                foreign_mild.append(prof.detected)

    # Check whether the prose itself mixes expected language with foreign sentence(s).
    if foreign_strong:
        distinct = sorted(set(foreign_strong))
        # Only report mixing separately when not 100% wrong-language (which language.mismatch already reports)
        if len(foreign_strong) < len(sentences):
            issues.append(
                ValidationIssue(
                    location=location,
                    severity=ValidationSeverity.ERROR,
                    rule="language.unexpected_mixing",
                    message=(
                        f"Unexpected language mixing in {location}: contains full sentence(s) in "
                        f"{', '.join(distinct)} inside '{expected_lang}' text."
                    ),
                    suggestion=f"Keep {location} consistently in '{expected_lang}' or move translations to explanation fields.",
                    layer="language",
                )
            )
    elif foreign_mild and len(foreign_mild) < len(sentences):
        issues.append(
            ValidationIssue(
                location=location,
                severity=ValidationSeverity.WARNING,
                rule="language.possible_mixing",
                message=f"Possible code-switching or mixed-language phrasing detected in {location}.",
                suggestion=f"Review {location} to ensure unintended language mixing is absent.",
                layer="language",
            )
        )


def _grammar_example_text(ex: Dict[str, Any]) -> str:
    for key in ("sentence", "target", "example", "text"):
        val = ex.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _grammar_example_translation(ex: Dict[str, Any], exp_lang: str) -> str:
    for key in ("translation", "meaning", exp_lang):
        val = ex.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def validate_language(
    content_type: str,
    content: Dict[str, Any],
) -> Tuple[List[ValidationIssue], ValidationCheckResult]:
    """Run Layer B language consistency validation."""
    issues: List[ValidationIssue] = []
    if not isinstance(content, dict) or not isinstance(content.get("meta"), dict):
        return issues, ValidationCheckResult(
            name="language",
            passed=True,
            summary="Skipped language validation (meta missing).",
        )

    meta = content["meta"]
    target_lang = str(meta.get("target_language") or "")
    exp_lang = str(meta.get("explanation_language") or "")

    _scan_for_hindi(content, "", issues)

    if target_lang not in _SUPPORTED_LANGS or exp_lang not in _SUPPORTED_LANGS:
        error_count = sum(1 for i in issues if i.severity == ValidationSeverity.ERROR)
        return issues, ValidationCheckResult(
            name="language",
            passed=error_count == 0,
            error_count=error_count,
            summary="Language metadata invalid for target/explanation check.",
        )

    if content_type == "story":
        narrative = content.get("narrative")
        if isinstance(narrative, str) and narrative.strip():
            _evaluate_field_language(
                text=narrative,
                expected_lang=target_lang,
                location="narrative",
                role_label="Story narrative",
                issues=issues,
            )
            _check_language_mixing(narrative, expected_lang=target_lang, location="narrative", issues=issues)
        if isinstance(content.get("paragraphs"), list):
            combined = " ".join(
                str(p.get("text", "")).strip()
                for p in content["paragraphs"]
                if isinstance(p, dict) and p.get("text")
            )
            if combined:
                _evaluate_field_language(
                    text=combined,
                    expected_lang=target_lang,
                    location="paragraphs",
                    role_label="Story paragraphs",
                    issues=issues,
                )
        for idx, q in enumerate(content.get("comprehension_questions") or []):
            if isinstance(q, dict):
                q_text = str(q.get("question") or q.get("prompt") or "").strip()
                if q_text:
                    _evaluate_field_language(
                        text=q_text,
                        expected_lang=exp_lang,
                        location=f"comprehension_questions[{idx}]",
                        role_label="Story comprehension question",
                        issues=issues,
                        allow_langs=(exp_lang, target_lang),
                    )

    elif content_type == "conversation":
        turns = content.get("dialogue") or []
        combined_lines = " ".join(
            str(t.get("line", "")).strip()
            for t in turns
            if isinstance(t, dict) and t.get("line")
        )
        if combined_lines:
            _evaluate_field_language(
                text=combined_lines,
                expected_lang=target_lang,
                location="dialogue",
                role_label="Dialogue text",
                issues=issues,
            )
            _check_language_mixing(
                combined_lines, expected_lang=target_lang, location="dialogue", issues=issues
            )
        for idx, turn in enumerate(turns):
            if not isinstance(turn, dict):
                continue
            trans = turn.get("translation")
            if isinstance(trans, str) and trans.strip():
                _evaluate_field_language(
                    text=trans,
                    expected_lang=exp_lang,
                    location=f"dialogue[{idx}].translation",
                    role_label="Dialogue translation",
                    issues=issues,
                )
        scenario = content.get("scenario")
        if isinstance(scenario, str) and scenario.strip():
            _evaluate_field_language(
                text=scenario,
                expected_lang=exp_lang,
                location="scenario",
                role_label="Conversation scenario",
                issues=issues,
                allow_langs=(exp_lang, target_lang),
            )

    elif content_type == "poetry":
        lines = [str(line).strip() for line in (content.get("lines") or []) if str(line).strip()]
        if lines:
            poem_text = "\n".join(lines)
            _evaluate_field_language(
                text=poem_text,
                expected_lang=target_lang,
                location="lines",
                role_label="Poetry lines",
                issues=issues,
            )
            _check_language_mixing(
                poem_text, expected_lang=target_lang, location="lines", issues=issues
            )
        interp = content.get("interpretation")
        if isinstance(interp, str) and interp.strip():
            _evaluate_field_language(
                text=interp,
                expected_lang=exp_lang,
                location="interpretation",
                role_label="Poetry interpretation",
                issues=issues,
                strip_quotes=True,
            )
        cult_ctx = content.get("cultural_context")
        if isinstance(cult_ctx, str) and cult_ctx.strip():
            _evaluate_field_language(
                text=cult_ctx,
                expected_lang=exp_lang,
                location="cultural_context",
                role_label="Poetry cultural context",
                issues=issues,
                strip_quotes=True,
                allow_langs=(exp_lang, target_lang),
            )

    elif content_type == "grammar":
        explanation = content.get("explanation")
        if isinstance(explanation, str) and explanation.strip():
            _evaluate_field_language(
                text=explanation,
                expected_lang=exp_lang,
                location="explanation",
                role_label="Grammar explanation",
                issues=issues,
                strip_quotes=True,
            )
            _check_language_mixing(
                _strip_quoted_examples(explanation),
                expected_lang=exp_lang,
                location="explanation",
                issues=issues,
            )
        rules = content.get("rules") or []
        if isinstance(rules, list) and rules:
            rules_text = " ".join(str(r).strip() for r in rules if isinstance(r, str))
            if rules_text:
                _evaluate_field_language(
                    text=rules_text,
                    expected_lang=exp_lang,
                    location="rules",
                    role_label="Grammar rules",
                    issues=issues,
                    strip_quotes=True,
                )
        for idx, ex in enumerate(content.get("examples") or []):
            if not isinstance(ex, dict):
                continue
            ex_text = _grammar_example_text(ex)
            if ex_text:
                _evaluate_field_language(
                    text=ex_text,
                    expected_lang=target_lang,
                    location=f"examples[{idx}]",
                    role_label="Grammar example sentence",
                    issues=issues,
                )
            trans_text = _grammar_example_translation(ex, exp_lang)
            if trans_text:
                _evaluate_field_language(
                    text=trans_text,
                    expected_lang=exp_lang,
                    location=f"examples[{idx}].translation",
                    role_label="Grammar example translation",
                    issues=issues,
                )

    elif content_type == "vocabulary":
        definition = content.get("definition")
        if isinstance(definition, str) and definition.strip():
            _evaluate_field_language(
                text=definition,
                expected_lang=exp_lang,
                location="definition",
                role_label="Vocabulary definition",
                issues=issues,
                strip_quotes=True,
            )
        for idx, sentence in enumerate(content.get("example_sentences") or []):
            if isinstance(sentence, str) and sentence.strip():
                _evaluate_field_language(
                    text=sentence,
                    expected_lang=target_lang,
                    location=f"example_sentences[{idx}]",
                    role_label="Vocabulary example sentence",
                    issues=issues,
                )
        translations = content.get("translations")
        if isinstance(translations, dict):
            for lang_key, trans_val in translations.items():
                if lang_key in _SUPPORTED_LANGS and isinstance(trans_val, str) and trans_val.strip():
                    _evaluate_field_language(
                        text=trans_val,
                        expected_lang=lang_key,
                        location=f"translations.{lang_key}",
                        role_label=f"Translation ({lang_key})",
                        issues=issues,
                    )

    elif content_type == "academic_essay":
        parts = []
        for field_name in ("thesis", "introduction", "conclusion"):
            val = content.get(field_name)
            if isinstance(val, str) and val.strip():
                parts.append(val.strip())
                _evaluate_field_language(
                    text=val,
                    expected_lang=target_lang,
                    location=field_name,
                    role_label=f"Academic essay {field_name}",
                    issues=issues,
                )
                _check_language_mixing(
                    val, expected_lang=target_lang, location=field_name, issues=issues
                )
        for idx, arg in enumerate(content.get("arguments") or []):
            if isinstance(arg, dict):
                arg_text = " ".join(
                    str(arg[k]).strip()
                    for k in ("point", "claim", "argument", "body", "text", "explanation")
                    if isinstance(arg.get(k), str) and arg[k].strip()
                )
                if arg_text:
                    _evaluate_field_language(
                        text=arg_text,
                        expected_lang=target_lang,
                        location=f"arguments[{idx}]",
                        role_label="Essay argument",
                        issues=issues,
                    )

    elif content_type == "cultural_article":
        article_body = content.get("article_body")
        if isinstance(article_body, str) and article_body.strip():
            _evaluate_field_language(
                text=article_body,
                expected_lang=target_lang,
                location="article_body",
                role_label="Cultural article body",
                issues=issues,
            )
            _check_language_mixing(
                article_body,
                expected_lang=target_lang,
                location="article_body",
                issues=issues,
            )
        notes = content.get("cultural_notes") or []
        if isinstance(notes, list):
            for idx, note in enumerate(notes):
                if isinstance(note, str) and note.strip():
                    _evaluate_field_language(
                        text=note,
                        expected_lang=exp_lang,
                        location=f"cultural_notes[{idx}]",
                        role_label="Cultural note",
                        issues=issues,
                        strip_quotes=True,
                        allow_langs=(exp_lang, target_lang),
                    )

    elif content_type == "practice":
        instructions = content.get("instructions")
        if isinstance(instructions, str) and instructions.strip():
            _evaluate_field_language(
                text=instructions,
                expected_lang=exp_lang,
                location="instructions",
                role_label="Practice instructions",
                issues=issues,
                strip_quotes=True,
            )
        for idx, exp in enumerate(content.get("explanations") or []):
            if isinstance(exp, str) and exp.strip():
                _evaluate_field_language(
                    text=exp,
                    expected_lang=exp_lang,
                    location=f"explanations[{idx}]",
                    role_label="Practice answer explanation",
                    issues=issues,
                    strip_quotes=True,
                )
        for idx, q in enumerate(content.get("questions") or []):
            if isinstance(q, dict):
                prompt = str(q.get("prompt") or q.get("question") or "").strip()
                if prompt:
                    _evaluate_field_language(
                        text=prompt,
                        expected_lang=target_lang,
                        location=f"questions[{idx}].prompt",
                        role_label="Practice question prompt",
                        issues=issues,
                        strip_quotes=True,
                        allow_langs=(target_lang, exp_lang),
                    )
                q_exp = str(q.get("explanation") or "").strip()
                if q_exp:
                    _evaluate_field_language(
                        text=q_exp,
                        expected_lang=exp_lang,
                        location=f"questions[{idx}].explanation",
                        role_label="Question explanation",
                        issues=issues,
                        strip_quotes=True,
                    )

    error_count = sum(1 for i in issues if i.severity == ValidationSeverity.ERROR)
    warning_count = sum(1 for i in issues if i.severity == ValidationSeverity.WARNING)
    info_count = sum(1 for i in issues if i.severity == ValidationSeverity.INFO)
    return issues, ValidationCheckResult(
        name="language",
        passed=error_count == 0,
        error_count=error_count,
        warning_count=warning_count,
        info_count=info_count,
        summary=(
            f"Language validation passed for {target_lang}->{exp_lang}."
            if error_count == 0
            else f"Language validation found {error_count} error(s)."
        ),
    )
