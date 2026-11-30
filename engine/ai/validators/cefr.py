"""Layer C: Explainable CEFR complexity heuristics, pedagogy, and repetition checks.

Uses transparent structural and lexical heuristics rather than claiming exact
CEFR classification from raw word counts alone.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Dict, List, Set, Tuple

from .models import ValidationCheckResult, ValidationIssue, ValidationSeverity

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_WORD_RE = re.compile(r"[a-zà-öø-ÿñçãõáéíóúâêôü'-]+")
_QUOTED_CUES_RE = re.compile(r'["\'\u00ab\u201c`]([^"\'\u00bb\u201d`]{2,30})["\'\u00bb\u201d`]')

_PLACEHOLDER_PATTERNS = (
    "lorem ipsum",
    "todo:",
    "to be added",
    "tbd",
    "placeholder",
    "[insert",
    "<insert",
)

_ADVANCED_DISCOURSE_MARKERS: Set[str] = {
    "notwithstanding",
    "nevertheless",
    "nonetheless",
    "furthermore",
    "conversely",
    "moreover",
    "whereas",
    "albeit",
    "inasmuch",
    "consequently",
    "hitherto",
    "paradoxically",
    "subsequently",
    "epistemological",
    "phenomenological",
    "conquanto",
    "outrossim",
    "inobstante",
    "subjacente",
    "paradigmático",
    "epistemológico",
    "pressuposto",
    "tampouco",
    "doravante",
    "porquanto",
    "destarte",
    "entretanto",
    "todavia",
    "obstante",
    "subyacente",
    "asimismo",
    "empero",
}

_ADVANCED_DISCOURSE_PHRASES = (
    "não obstante",
    "sin embargo",
    "no obstante",
    "a pesar de que",
    "por consiguiente",
    "on the contrary",
    "in spite of",
)

_ADVANCED_GRAMMAR_JARGON = (
    "pluperfect",
    "pluscuamperfecto",
    "mais-que-perfeito",
    "futuro do subjuntivo",
    "imperfect subjunctive",
    "nominalization",
    "nominalização",
    "anaphora",
    "deixis",
    "syntactic subordination",
    "subordinação",
    "cleft sentence",
    "conditional perfect",
)


def _collect_prose_segments(content_type: str, content: Dict[str, Any]) -> List[str]:
    segments: List[str] = []
    if content_type == "story":
        if isinstance(content.get("narrative"), str):
            segments.append(content["narrative"])
    elif content_type == "cultural_article":
        if isinstance(content.get("article_body"), str):
            segments.append(content["article_body"])
    elif content_type == "academic_essay":
        for field in ("introduction", "thesis", "conclusion"):
            if isinstance(content.get(field), str):
                segments.append(content[field])
        for arg in content.get("arguments") or []:
            if isinstance(arg, dict):
                for key in ("point", "claim", "argument", "body", "text"):
                    if isinstance(arg.get(key), str):
                        segments.append(arg[key])
    elif content_type == "conversation":
        for turn in content.get("dialogue") or []:
            if isinstance(turn, dict) and isinstance(turn.get("line"), str):
                segments.append(turn["line"])
    elif content_type == "poetry":
        for line in content.get("lines") or []:
            if isinstance(line, str):
                segments.append(line)
    elif content_type == "grammar":
        for ex in content.get("examples") or []:
            if isinstance(ex, dict):
                for key in ("sentence", "target", "example", "text"):
                    if isinstance(ex.get(key), str):
                        segments.append(ex[key])
                        break
    elif content_type == "vocabulary":
        for sent in content.get("example_sentences") or []:
            if isinstance(sent, str):
                segments.append(sent)
    elif content_type == "practice":
        for q in content.get("questions") or []:
            if isinstance(q, dict) and isinstance(q.get("prompt"), str):
                segments.append(q["prompt"])
    return [s.strip() for s in segments if s and s.strip()]


def _scan_placeholders(value: Any, path: str, issues: List[ValidationIssue]) -> None:
    if isinstance(value, str):
        lowered = value.strip().lower()
        for pat in _PLACEHOLDER_PATTERNS:
            if pat in lowered:
                issues.append(
                    ValidationIssue(
                        location=path or "content",
                        severity=ValidationSeverity.ERROR,
                        rule="pedagogy.placeholder_content",
                        message=f"Placeholder text ({pat!r}) found at {path}.",
                        suggestion="Replace placeholder text with complete pedagogical content.",
                        layer="cefr_pedagogy",
                    )
                )
                break
    elif isinstance(value, dict):
        for k, v in value.items():
            _scan_placeholders(v, f"{path}.{k}" if path else str(k), issues)
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            _scan_placeholders(item, f"{path}[{idx}]", issues)


def validate_cefr_and_pedagogy(
    content_type: str,
    content: Dict[str, Any],
) -> Tuple[List[ValidationIssue], ValidationCheckResult]:
    """Run Layer C explainable CEFR appropriateness and pedagogical quality checks."""
    issues: List[ValidationIssue] = []
    if not isinstance(content, dict) or not isinstance(content.get("meta"), dict):
        return issues, ValidationCheckResult(
            name="cefr_pedagogy",
            passed=True,
            summary="Skipped CEFR/pedagogy validation (meta missing).",
        )

    meta = content["meta"]
    cefr = str(meta.get("cefr_level") or "")
    target_lang = str(meta.get("target_language") or "")
    exp_lang = str(meta.get("explanation_language") or "")

    _scan_placeholders(content, "", issues)

    # Top-level CEFR field mismatch with meta.cefr_level surfaces an advisory warning
    # (invalid CEFR codes like "Z9" remain hard errors in Layer A structural checks).
    if "cefr_level" in content and content["cefr_level"] != cefr:
        issues.append(
            ValidationIssue(
                location="cefr_level",
                severity=ValidationSeverity.WARNING,
                rule="cefr.inconsistent_level_metadata",
                message=(
                    f"Top-level cefr_level {content['cefr_level']!r} differs from "
                    f"meta.cefr_level {cefr!r}."
                ),
                suggestion=f"Align cefr_level with meta.cefr_level ({cefr!r}) if intended for that target level.",
                layer="cefr_pedagogy",
            )
        )

    # Collect target-language prose metrics for transparent heuristics.
    segments = _collect_prose_segments(content_type, content)
    combined_prose = " ".join(segments)
    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(combined_prose) if s.strip()]
    words = _WORD_RE.findall(combined_prose.lower())
    word_count = len(words)
    sentence_count = max(1, len(sentences)) if words else 0
    avg_sentence_words = (word_count / sentence_count) if sentence_count else 0.0
    unique_words = len(set(words))
    lexical_diversity = (unique_words / word_count) if word_count else 0.0
    long_word_ratio = (
        sum(1 for w in words if len(w) >= 9) / word_count if word_count else 0.0
    )

    lowered_prose = combined_prose.lower()
    adv_hits = sum(1 for w in words if w in _ADVANCED_DISCOURSE_MARKERS) + sum(
        lowered_prose.count(p) for p in _ADVANCED_DISCOURSE_PHRASES
    )

    metrics: Dict[str, Any] = {
        "word_count": word_count,
        "sentence_count": sentence_count,
        "avg_sentence_words": round(avg_sentence_words, 2),
        "lexical_diversity": round(lexical_diversity, 3),
        "long_word_ratio": round(long_word_ratio, 3),
        "advanced_discourse_cues": adv_hits,
    }

    # Explainable CEFR complexity bounds (advisory warnings; never claim exact grading).
    if cefr in {"A1", "A2"} and word_count >= 18:
        avg_threshold = 16.0 if cefr == "A1" else 21.0
        if (
            avg_sentence_words >= avg_threshold
            or adv_hits >= 2
            or (long_word_ratio >= 0.35 and avg_sentence_words >= 12.0)
        ):
            issues.append(
                ValidationIssue(
                    location="meta.cefr_level",
                    severity=ValidationSeverity.WARNING,
                    rule="cefr.complexity_above_level",
                    message=(
                        f"Text complexity signals (avg_sentence_words={avg_sentence_words:.1f}, "
                        f"advanced_cues={adv_hits}, long_word_ratio={long_word_ratio:.2f}) "
                        f"appear demanding for requested level {cefr}."
                    ),
                    suggestion=f"Simplify sentence structures or adjust CEFR level above {cefr}.",
                    layer="cefr_pedagogy",
                )
            )

    if (
        cefr in {"C1", "C2"}
        and content_type in {"story", "academic_essay", "cultural_article"}
        and word_count >= 15
        and sentence_count >= 3
    ):
        if avg_sentence_words <= 6.5 and long_word_ratio < 0.08 and adv_hits == 0:
            issues.append(
                ValidationIssue(
                    location="meta.cefr_level",
                    severity=ValidationSeverity.WARNING,
                    rule="cefr.complexity_below_level",
                    message=(
                        f"Discourse complexity signals (avg_sentence_words={avg_sentence_words:.1f}, "
                        f"advanced_cues=0) appear overly elementary for requested {cefr} {content_type}."
                    ),
                    suggestion=f"Deepen sentence cohesion and {cefr}-level lexical range.",
                    layer="cefr_pedagogy",
                )
            )

    # Repetition & loop checks (distinguish mild repetition warning from degenerate looping error).
    norm_sentences = [
        re.sub(r"\s+", " ", s.lower()).strip()
        for s in sentences
        if len(_WORD_RE.findall(s)) >= 4
    ]
    if norm_sentences:
        counts = Counter(norm_sentences)
        most_common_sent, top_count = counts.most_common(1)[0]
        if top_count >= 3:
            issues.append(
                ValidationIssue(
                    location="content",
                    severity=ValidationSeverity.ERROR,
                    rule="pedagogy.degenerate_repetition",
                    message=(
                        f"Sentence {most_common_sent!r} is repeated verbatim {top_count} times."
                    ),
                    suggestion="Remove repeated/looped sentences before review.",
                    layer="cefr_pedagogy",
                )
            )
        elif len(norm_sentences) >= 4 and len(counts) / len(norm_sentences) < 0.65:
            issues.append(
                ValidationIssue(
                    location="content",
                    severity=ValidationSeverity.WARNING,
                    rule="pedagogy.repetitive_content",
                    message="High sentence repetition detected across generated content.",
                    suggestion="Increase variety in phrasing and pedagogical examples.",
                    layer="cefr_pedagogy",
                )
            )

    # Grammar prerequisite jargon check for beginner learners.
    if content_type == "grammar" and cefr in {"A1", "A2"}:
        explanation_text = str(content.get("explanation") or "").lower()
        jargon_hits = [term for term in _ADVANCED_GRAMMAR_JARGON if term in explanation_text]
        examples_list = content.get("examples") or []
        if jargon_hits and len(examples_list) < 2:
            issues.append(
                ValidationIssue(
                    location="explanation",
                    severity=ValidationSeverity.WARNING,
                    rule="cefr.unexplained_terminology",
                    message=(
                        f"{cefr} grammar explanation uses advanced terminology ({', '.join(jargon_hits)}) "
                        "with fewer than 2 illustrative examples."
                    ),
                    suggestion="Explain grammatical terms in plain language and add at least 2 clear examples.",
                    layer="cefr_pedagogy",
                )
            )

    # Objective / example alignment checks.
    if content_type == "grammar":
        topic_str = str(content.get("grammar_topic") or "")
        quoted_targets = [
            m.strip().lower()
            for m in _QUOTED_CUES_RE.findall(topic_str)
            if len(m.strip()) >= 2
        ]
        examples_text = " ".join(segments).lower()
        if quoted_targets and examples_text:
            if not any(re.search(rf"\b{re.escape(cue)}\b", examples_text) for cue in quoted_targets):
                issues.append(
                    ValidationIssue(
                        location="examples",
                        severity=ValidationSeverity.WARNING,
                        rule="pedagogy.examples_missing_target_forms",
                        message=(
                            f"Grammar examples do not include quoted target form(s) {quoted_targets} "
                            "from grammar_topic."
                        ),
                        suggestion="Ensure examples explicitly demonstrate the target form in context.",
                        layer="cefr_pedagogy",
                    )
                )

        if target_lang != exp_lang and isinstance(content.get("examples"), list) and content["examples"]:
            has_translation = any(
                isinstance(ex, dict)
                and any(
                    isinstance(ex.get(k), str) and ex[k].strip()
                    for k in ("translation", "meaning", exp_lang)
                )
                for ex in content["examples"]
            )
            if not has_translation:
                issues.append(
                    ValidationIssue(
                        location="examples",
                        severity=ValidationSeverity.INFO,
                        rule="pedagogy.example_translations_recommended",
                        message=(
                            f"Grammar examples lack translations in explanation language '{exp_lang}'."
                        ),
                        suggestion=f"Add 'translation' in '{exp_lang}' to support learner comprehension.",
                        layer="cefr_pedagogy",
                    )
                )

    summary_text = str(meta.get("summary") or "").strip()
    if len(summary_text) < 5:
        issues.append(
            ValidationIssue(
                location="meta.summary",
                severity=ValidationSeverity.WARNING,
                rule="pedagogy.unclear_learning_objective",
                message="meta.summary is too brief to communicate a clear learning objective.",
                suggestion="Provide a concise summary stating what the learner will practice.",
                layer="cefr_pedagogy",
            )
        )

    error_count = sum(1 for i in issues if i.severity == ValidationSeverity.ERROR)
    warning_count = sum(1 for i in issues if i.severity == ValidationSeverity.WARNING)
    info_count = sum(1 for i in issues if i.severity == ValidationSeverity.INFO)
    return issues, ValidationCheckResult(
        name="cefr_pedagogy",
        passed=error_count == 0,
        error_count=error_count,
        warning_count=warning_count,
        info_count=info_count,
        summary=(
            f"CEFR & pedagogy heuristics completed for level {cefr}."
            if error_count == 0
            else f"CEFR & pedagogy checks found {error_count} error(s)."
        ),
        metrics=metrics,
    )
