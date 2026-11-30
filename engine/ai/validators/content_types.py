"""Layer D: Content-type-specific pedagogical and domain validators (8 types)."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from .models import ValidationCheckResult, ValidationIssue, ValidationSeverity

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_WORD_RE = re.compile(r"[a-zà-öø-ÿñçãõáéíóúâêôü'-]+")

_INVALID_COPYRIGHT_MARKERS = (
    "unknown",
    "unverified",
    "all rights reserved",
    "restricted",
    "none",
    "tbd",
)

_POSITIVE_RIGHTS_MARKERS = (
    "original",
    "public domain",
    "domínio público",
    "dominio público",
    "creative commons",
    "cc-by",
    "cc0",
    "lexilume",
    "open license",
    "licença aberta",
    "licencia abierta",
)

_CULTURAL_GENERALIZATION_RE = re.compile(
    r"\b("
    r"all people|everyone in|always does?|never does?|every single person|without exception|100% of|"
    r"todos os [a-zà-ÿ]+|todas as [a-zà-ÿ]+|todo mundo em|sempre fazem|sem exceção|"
    r"todos los [a-zà-ÿ]+|todas las [a-zà-ÿ]+|todo el mundo en|sin excepción"
    r")\b",
    re.IGNORECASE,
)

_FACTUAL_CLAIM_RE = re.compile(
    r"((?<!\w)\d{1,3}%|\b(?:1[0-9]{3}|20[0-2][0-9])\b.*\b(?:founded|population|census|statistics|built|invented|fundado|população|censo|fundada|población|estadísticas)\b|"
    r"\b(?:founded|population|census|statistics|fundado|população|censo|fundada|población|estadísticas)\b.*\b(?:1[0-9]{3}|20[0-2][0-9]|\d+%))",
    re.IGNORECASE,
)

_PLACEHOLDER_OPTION_WORDS = {"placeholder", "dummy", "wrong answer", "distractor", "tbd", "n/a"}


def _norm(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def _is_valid_external_url(url: str) -> bool:
    u = url.strip().lower()
    return (u.startswith("http://") or u.startswith("https://")) and "." in u


def _option_text(opt: Any) -> str:
    if isinstance(opt, dict):
        return str(opt.get("text") or opt.get("label") or opt.get("value") or "").strip()
    return str(opt or "").strip()


def _validate_vocabulary(
    content: Dict[str, Any],
    issues: List[ValidationIssue],
    context: Optional[Dict[str, Any]] = None,
) -> None:
    meta = content.get("meta") or {}
    target_lang = str(meta.get("target_language") or "")
    exp_lang = str(meta.get("explanation_language") or "")
    lemma = str(content.get("lemma") or "").strip()
    lemma_norm = _norm(lemma)

    # Cross-item duplicate lemma check if caller provides existing_lemmas or duplicate_detector.
    if lemma_norm and context:
        existing_lemmas: Iterable[str] = context.get("existing_lemmas") or ()
        normalized_existing = {_norm(item) for item in existing_lemmas}
        scoped_key = f"{target_lang}:{lemma_norm}"
        detector = context.get("duplicate_detector")
        has_dup = lemma_norm in normalized_existing or scoped_key in normalized_existing
        if not has_dup and detector is not None and hasattr(detector, "has_vocabulary_lemma"):
            has_dup = bool(detector.has_vocabulary_lemma(target_lang, lemma_norm))
        if has_dup:
            issues.append(
                ValidationIssue(
                    location="lemma",
                    severity=ValidationSeverity.ERROR,
                    rule="vocabulary.duplicate_entry",
                    message=f"Duplicate vocabulary entry detected for lemma {lemma!r} ({target_lang}).",
                    suggestion="Select a distinct lemma or edit the existing vocabulary entry instead.",
                    layer="content_specific",
                )
            )

    translations = content.get("translations")
    if translations is None:
        issues.append(
            ValidationIssue(
                location="translations",
                severity=ValidationSeverity.WARNING,
                rule="vocabulary.missing_translations",
                message="Vocabulary entry has no translations mapping.",
                suggestion=f"Add translations including explanation language '{exp_lang}'.",
                layer="content_specific",
            )
        )
    elif isinstance(translations, dict):
        if not translations:
            issues.append(
                ValidationIssue(
                    location="translations",
                    severity=ValidationSeverity.WARNING,
                    rule="vocabulary.empty_translations",
                    message="Translations object is empty.",
                    suggestion=f"Provide at least a translation for '{exp_lang}'.",
                    layer="content_specific",
                )
            )
        else:
            for k, v in translations.items():
                if not isinstance(v, str) or not v.strip():
                    issues.append(
                        ValidationIssue(
                            location=f"translations.{k}",
                            severity=ValidationSeverity.ERROR,
                            rule="vocabulary.blank_translation",
                            message=f"Translation value for '{k}' must not be blank.",
                            suggestion=f"Populate translations.{k} or remove empty keys.",
                            layer="content_specific",
                        )
                    )
            if exp_lang in translations and isinstance(translations[exp_lang], str):
                tr_norm = _norm(translations[exp_lang])
                if tr_norm == lemma_norm and exp_lang != target_lang and len(lemma_norm) >= 4:
                    issues.append(
                        ValidationIssue(
                            location=f"translations.{exp_lang}",
                            severity=ValidationSeverity.WARNING,
                            rule="vocabulary.untranslated_or_cognate",
                            message=(
                                f"Translation for '{exp_lang}' ({translations[exp_lang]!r}) is identical "
                                f"to target lemma {lemma!r}; verify it is a true cognate."
                            ),
                            suggestion=f"Confirm '{lemma}' is identical in '{exp_lang}' or provide an explicit gloss.",
                            layer="content_specific",
                        )
                    )

    examples = content.get("example_sentences")
    if not examples:
        issues.append(
            ValidationIssue(
                location="example_sentences",
                severity=ValidationSeverity.WARNING,
                rule="vocabulary.missing_examples",
                message="Vocabulary entry has no example_sentences.",
                suggestion=f"Add at least one example sentence in '{target_lang}' demonstrating '{lemma}'.",
                layer="content_specific",
            )
        )
    elif isinstance(examples, list):
        seen_ex: Set[str] = set()
        demonstrates_lemma = False
        stem = lemma_norm[: max(3, len(lemma_norm) - 2)] if len(lemma_norm) >= 5 else lemma_norm

        for idx, sent in enumerate(examples):
            if not isinstance(sent, str) or not sent.strip():
                issues.append(
                    ValidationIssue(
                        location=f"example_sentences[{idx}]",
                        severity=ValidationSeverity.ERROR,
                        rule="vocabulary.empty_example_sentence",
                        message=f"example_sentences[{idx}] must be a non-empty string.",
                        suggestion="Provide a complete example sentence.",
                        layer="content_specific",
                    )
                )
                continue
            norm_sent = _norm(sent)
            if norm_sent in seen_ex:
                issues.append(
                    ValidationIssue(
                        location=f"example_sentences[{idx}]",
                        severity=ValidationSeverity.WARNING,
                        rule="vocabulary.duplicate_example",
                        message="Duplicate example sentence detected.",
                        suggestion="Provide varied contextual examples.",
                        layer="content_specific",
                    )
                )
            seen_ex.add(norm_sent)
            if lemma_norm:
                if re.search(rf"\b{re.escape(lemma_norm)}\b", norm_sent) or (
                    len(stem) >= 3 and re.search(rf"\b{re.escape(stem)}", norm_sent)
                ):
                    demonstrates_lemma = True

        if lemma_norm and seen_ex and not demonstrates_lemma:
            issues.append(
                ValidationIssue(
                    location="example_sentences",
                    severity=ValidationSeverity.WARNING,
                    rule="vocabulary.lemma_not_in_examples",
                    message=(
                        f"Provided example sentences do not visibly include lemma {lemma!r} or its stem; "
                        "verify irregular inflection or rewrite example."
                    ),
                    suggestion=f"Include '{lemma}' clearly in at least one example sentence.",
                    layer="content_specific",
                )
            )

    # Synonym/antonym conflicts and intra-list duplicates.
    syns = [_norm(s) for s in (content.get("synonyms") or []) if _norm(s)]
    ants = [_norm(a) for a in (content.get("antonyms") or []) if _norm(a)]
    overlap = set(syns) & set(ants)
    if overlap:
        issues.append(
            ValidationIssue(
                location="synonyms",
                severity=ValidationSeverity.ERROR,
                rule="vocabulary.synonym_antonym_conflict",
                message=f"Conflicting terms listed as both synonyms and antonyms: {sorted(overlap)}.",
                suggestion="Remove contradictory terms from either synonyms or antonyms.",
                layer="content_specific",
            )
        )
    if lemma_norm and lemma_norm in ants:
        issues.append(
            ValidationIssue(
                location="antonyms",
                severity=ValidationSeverity.ERROR,
                rule="vocabulary.self_antonym",
                message=f"Lemma {lemma!r} cannot be listed as its own antonym.",
                suggestion="Remove the target lemma from antonyms.",
                layer="content_specific",
            )
        )


def _validate_grammar(content: Dict[str, Any], issues: List[ValidationIssue]) -> None:
    examples = content.get("examples") or []
    seen_examples: Set[str] = set()
    for idx, ex in enumerate(examples):
        if not isinstance(ex, dict):
            issues.append(
                ValidationIssue(
                    location=f"examples[{idx}]",
                    severity=ValidationSeverity.ERROR,
                    rule="grammar.invalid_example_item",
                    message=f"examples[{idx}] must be an object.",
                    suggestion="Provide a JSON object with a 'sentence' (or 'target') field.",
                    layer="content_specific",
                )
            )
            continue
        sentence = ""
        for key in ("sentence", "target", "example", "text"):
            if isinstance(ex.get(key), str) and ex[key].strip():
                sentence = ex[key].strip()
                break
        if not sentence:
            issues.append(
                ValidationIssue(
                    location=f"examples[{idx}]",
                    severity=ValidationSeverity.ERROR,
                    rule="grammar.missing_example_sentence",
                    message=f"Grammar example examples[{idx}] has no sentence text.",
                    suggestion="Include a non-empty 'sentence' or 'target' example.",
                    layer="content_specific",
                )
            )
            continue

        if ex.get("is_correct") is False or (
            sentence.startswith("*") and not ex.get("correct") and not ex.get("correction")
        ):
            issues.append(
                ValidationIssue(
                    location=f"examples[{idx}]",
                    severity=ValidationSeverity.ERROR,
                    rule="grammar.contradictory_example",
                    message=(
                        f"Grammar example examples[{idx}] is marked as incorrect/ungrammatical "
                        "without belonging to common_mistakes."
                    ),
                    suggestion="Place ungrammatical counterexamples in 'common_mistakes' with a correction.",
                    layer="content_specific",
                )
            )

        norm_s = _norm(sentence)
        if norm_s in seen_examples:
            issues.append(
                ValidationIssue(
                    location=f"examples[{idx}]",
                    severity=ValidationSeverity.WARNING,
                    rule="grammar.duplicate_example",
                    message="Duplicate grammar example detected.",
                    suggestion="Provide distinct examples illustrating the rule.",
                    layer="content_specific",
                )
            )
        seen_examples.add(norm_s)

    for idx, mistake in enumerate(content.get("common_mistakes") or []):
        if isinstance(mistake, dict):
            inc = _norm(mistake.get("incorrect"))
            cor = _norm(mistake.get("correct"))
            if inc and cor and inc == cor:
                issues.append(
                    ValidationIssue(
                        location=f"common_mistakes[{idx}]",
                        severity=ValidationSeverity.ERROR,
                        rule="grammar.identical_mistake_and_correction",
                        message="Common mistake 'incorrect' and 'correct' forms are identical.",
                        suggestion="Ensure 'correct' demonstrates the fixed grammatical form.",
                        layer="content_specific",
                    )
                )

    explanation = str(content.get("explanation") or "").strip()
    if len(explanation) < 20:
        issues.append(
            ValidationIssue(
                location="explanation",
                severity=ValidationSeverity.WARNING,
                rule="grammar.brief_explanation",
                message="Grammar explanation is very brief (< 20 characters).",
                suggestion="Expand the explanation with clear usage conditions for learners.",
                layer="content_specific",
            )
        )


def _validate_story(content: Dict[str, Any], issues: List[ValidationIssue]) -> None:
    narrative = str(content.get("narrative") or "").strip()
    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(narrative) if s.strip()]
    words = _WORD_RE.findall(narrative.lower())

    if len(sentences) < 2 or len(words) < 12:
        issues.append(
            ValidationIssue(
                location="narrative",
                severity=ValidationSeverity.WARNING,
                rule="story.brief_narrative",
                message=(
                    f"Story narrative is brief ({len(sentences)} sentence(s), {len(words)} words); "
                    "ensure a coherent beginning, middle, and ending."
                ),
                suggestion="Expand the story arc so learners see clear narrative progression.",
                layer="content_specific",
            )
        )

    paragraphs = content.get("paragraphs")
    if isinstance(paragraphs, list) and paragraphs:
        para_text = " ".join(
            str(p.get("text") or "") for p in paragraphs if isinstance(p, dict)
        ).lower()
        para_words = set(_WORD_RE.findall(para_text))
        narr_words = set(words)
        if para_words and narr_words:
            overlap = len(para_words & narr_words) / max(1, min(len(para_words), len(narr_words)))
            if overlap < 0.25:
                issues.append(
                    ValidationIssue(
                        location="paragraphs",
                        severity=ValidationSeverity.WARNING,
                        rule="story.paragraphs_narrative_mismatch",
                        message="Story 'paragraphs' content diverges heavily from 'narrative'.",
                        suggestion="Synchronize structured paragraphs with the story narrative.",
                        layer="content_specific",
                    )
                )

    questions = content.get("comprehension_questions") or []
    for idx, q in enumerate(questions):
        if not isinstance(q, dict) or not (
            str(q.get("question") or q.get("prompt") or "").strip()
        ):
            issues.append(
                ValidationIssue(
                    location=f"comprehension_questions[{idx}]",
                    severity=ValidationSeverity.ERROR,
                    rule="story.invalid_comprehension_question",
                    message=f"comprehension_questions[{idx}] must include a non-empty question.",
                    suggestion="Populate 'question' (or 'prompt') for every comprehension question.",
                    layer="content_specific",
                )
            )
        elif not str(q.get("answer") or q.get("correct") or "").strip() and not (
            isinstance(content.get("answer_key"), list) and idx < len(content["answer_key"])
        ):
            issues.append(
                ValidationIssue(
                    location=f"comprehension_questions[{idx}]",
                    severity=ValidationSeverity.WARNING,
                    rule="story.missing_question_answer",
                    message=f"comprehension_questions[{idx}] has no answer or answer_key entry.",
                    suggestion="Include 'answer' or populate 'answer_key'.",
                    layer="content_specific",
                )
            )

    answer_key = content.get("answer_key")
    if isinstance(answer_key, list) and answer_key and len(answer_key) != len(questions):
        issues.append(
            ValidationIssue(
                location="answer_key",
                severity=ValidationSeverity.ERROR,
                rule="story.answer_key_length_mismatch",
                message=(
                    f"answer_key length ({len(answer_key)}) does not match "
                    f"comprehension_questions ({len(questions)})."
                ),
                suggestion="Provide one answer_key entry per comprehension question.",
                layer="content_specific",
            )
        )

    characters = content.get("characters") or []
    if isinstance(characters, list) and characters and len(words) >= 25:
        narr_lower = narrative.lower()
        for idx, char in enumerate(characters):
            if isinstance(char, dict) and isinstance(char.get("name"), str):
                cname = char["name"].strip().lower()
                if cname and not re.search(rf"\b{re.escape(cname)}\b", narr_lower):
                    issues.append(
                        ValidationIssue(
                            location=f"characters[{idx}].name",
                            severity=ValidationSeverity.WARNING,
                            rule="story.unused_declared_character",
                            message=f"Declared character {char['name']!r} never appears in the story narrative.",
                            suggestion="Remove unused character entries or integrate the character cleanly.",
                            layer="content_specific",
                        )
                    )


def _validate_conversation(content: Dict[str, Any], issues: List[ValidationIssue]) -> None:
    dialogue = content.get("dialogue") or []
    if len(dialogue) < 2:
        issues.append(
            ValidationIssue(
                location="dialogue",
                severity=ValidationSeverity.ERROR,
                rule="conversation.insufficient_turns",
                message="Conversation dialogue must contain at least 2 turns.",
                suggestion="Add an alternating response turn between participants.",
                layer="content_specific",
            )
        )
        return

    participants_raw = content.get("participants")
    declared_speakers = {
        _norm(p) for p in participants_raw if isinstance(p, str) and p.strip()
    } if isinstance(participants_raw, list) and participants_raw else None

    turn_speakers: List[str] = []
    consecutive_same = 1
    prev_speaker = None
    prev_line = None

    for idx, turn in enumerate(dialogue):
        if not isinstance(turn, dict):
            continue
        speaker_raw = str(turn.get("speaker") or "").strip()
        line_raw = str(turn.get("line") or "").strip()
        speaker_norm = _norm(speaker_raw)
        line_norm = _norm(line_raw)

        if speaker_norm in {"?", "??", "???", "unknown", "n/a", "tbd"}:
            issues.append(
                ValidationIssue(
                    location=f"dialogue[{idx}].speaker",
                    severity=ValidationSeverity.ERROR,
                    rule="conversation.invalid_speaker_label",
                    message=f"Placeholder or ambiguous speaker label {speaker_raw!r} at turn {idx}.",
                    suggestion="Use consistent character names or role labels (e.g., 'Cliente', 'Atendente').",
                    layer="content_specific",
                )
            )

        if declared_speakers is not None and speaker_norm and speaker_norm not in declared_speakers:
            if speaker_norm not in {"narrator", "narrador", "host"}:
                issues.append(
                    ValidationIssue(
                        location=f"dialogue[{idx}].speaker",
                        severity=ValidationSeverity.ERROR,
                        rule="conversation.undeclared_speaker",
                        message=(
                            f"Speaker {speaker_raw!r} at turn {idx} is not in declared participants "
                            f"{participants_raw}."
                        ),
                        suggestion="Add the speaker to 'participants' or fix the speaker name.",
                        layer="content_specific",
                    )
                )

        if speaker_norm:
            turn_speakers.append(speaker_norm)

        if prev_speaker is not None and speaker_norm and speaker_norm == prev_speaker:
            consecutive_same += 1
            if line_norm and line_norm == prev_line:
                issues.append(
                    ValidationIssue(
                        location=f"dialogue[{idx}]",
                        severity=ValidationSeverity.ERROR,
                        rule="conversation.duplicate_consecutive_turn",
                        message=f"Turn {idx} repeats the previous speaker and line verbatim.",
                        suggestion="Make dialogue turns alternate coherently without verbatim duplication.",
                        layer="content_specific",
                    )
                )
            elif consecutive_same >= 3:
                issues.append(
                    ValidationIssue(
                        location=f"dialogue[{idx}].speaker",
                        severity=ValidationSeverity.WARNING,
                        rule="conversation.monologue_run",
                        message=f"Speaker {speaker_raw!r} has {consecutive_same} consecutive turns without reply.",
                        suggestion="Interleave responses from the other speaker for natural dialogue flow.",
                        layer="content_specific",
                    )
                )
        else:
            consecutive_same = 1

        prev_speaker = speaker_norm
        prev_line = line_norm

    distinct_speakers = set(turn_speakers)
    if len(turn_speakers) >= 2 and len(distinct_speakers) < 2:
        issues.append(
            ValidationIssue(
                location="dialogue",
                severity=ValidationSeverity.ERROR,
                rule="conversation.single_speaker_only",
                message="Conversation dialogue only involves a single speaker across multiple turns.",
                suggestion="Include at least two interacting speakers in the dialogue.",
                layer="content_specific",
            )
        )

    if declared_speakers is not None:
        unused = declared_speakers - distinct_speakers
        if unused:
            issues.append(
                ValidationIssue(
                    location="participants",
                    severity=ValidationSeverity.WARNING,
                    rule="conversation.unused_participant",
                    message=f"Declared participant(s) never speak in dialogue: {sorted(unused)}.",
                    suggestion="Include turns for all declared participants or trim 'participants'.",
                    layer="content_specific",
                )
            )
    elif len(distinct_speakers) >= 4:
        counts = Counter(turn_speakers)
        one_off = [spk for spk, cnt in counts.items() if cnt == 1]
        if len(one_off) >= 2:
            issues.append(
                ValidationIssue(
                    location="dialogue",
                    severity=ValidationSeverity.WARNING,
                    rule="conversation.unexpected_speaker_change",
                    message=(
                        f"Dialogue introduces {len(distinct_speakers)} speakers without a 'participants' "
                        f"list ({len(one_off)} appear once)."
                    ),
                    suggestion="Declare participants explicitly or verify speaker continuity.",
                    layer="content_specific",
                )
            )


def _validate_poetry(content: Dict[str, Any], issues: List[ValidationIssue]) -> None:
    lines = [str(l).strip() for l in (content.get("lines") or []) if str(l).strip()]
    if not lines:
        issues.append(
            ValidationIssue(
                location="lines",
                severity=ValidationSeverity.ERROR,
                rule="poetry.empty_lines",
                message="Poetry 'lines' must contain at least one non-empty line.",
                suggestion="Provide the verse lines preserving intended creative formatting.",
                layer="content_specific",
            )
        )
    elif len(lines) == 1:
        issues.append(
            ValidationIssue(
                location="lines",
                severity=ValidationSeverity.WARNING,
                rule="poetry.single_line",
                message="Poem has only a single non-empty line.",
                suggestion="Verify whether complete stanzas were included.",
                layer="content_specific",
            )
        )

    copyright_raw = str(content.get("copyright") or "").strip()
    copyright_lower = copyright_raw.lower()
    meta = content.get("meta") or {}
    provenance = meta.get("provenance")

    if not copyright_raw:
        issues.append(
            ValidationIssue(
                location="copyright",
                severity=ValidationSeverity.ERROR,
                rule="poetry.missing_provenance",
                message="Poetry copyright statement cannot be empty.",
                suggestion="Specify original authorship or verified public-domain / open-license attribution.",
                layer="content_specific",
            )
        )
        return

    if any(bad in copyright_lower for bad in _INVALID_COPYRIGHT_MARKERS):
        issues.append(
            ValidationIssue(
                location="copyright",
                severity=ValidationSeverity.ERROR,
                rule="poetry.missing_provenance",
                message=f"Poetry copyright ({copyright_raw!r}) does not establish permissible provenance.",
                suggestion="Use only original work or verified public-domain / open-license poetry with attribution.",
                layer="content_specific",
            )
        )
        return

    has_provenance_obj = False
    if isinstance(provenance, dict):
        src = str(provenance.get("source_name") or "").strip()
        lic = str(provenance.get("license_name") or "").strip()
        attr = str(provenance.get("attribution") or "").strip()
        if not src or not lic or not attr:
            issues.append(
                ValidationIssue(
                    location="meta.provenance",
                    severity=ValidationSeverity.ERROR,
                    rule="poetry.incomplete_provenance",
                    message="Poetry meta.provenance must contain non-empty source_name, license_name, and attribution.",
                    suggestion="Fill all provenance attribution fields accurately.",
                    layer="content_specific",
                )
            )
        else:
            has_provenance_obj = True

    is_public_domain = any(
        term in copyright_lower for term in ("public domain", "domínio público", "dominio público")
    )
    is_original = "original" in copyright_lower or "lexilume" in copyright_lower

    if is_public_domain and not has_provenance_obj:
        # Public-domain poetry must cite source/author provenance rather than bare "Public domain".
        if len(copyright_lower) < 22 and not any(
            sep in copyright_lower for sep in ("by ", "por ", "author", "—", "-", "(")
        ):
            issues.append(
                ValidationIssue(
                    location="meta.provenance",
                    severity=ValidationSeverity.ERROR,
                    rule="poetry.public_domain_missing_provenance",
                    message="Public-domain poetry must include author/source provenance metadata.",
                    suggestion="Populate meta.provenance or cite author and source edition in copyright.",
                    layer="content_specific",
                )
            )
    elif not is_original and not has_provenance_obj and not any(
        marker in copyright_lower for marker in _POSITIVE_RIGHTS_MARKERS
    ):
        issues.append(
            ValidationIssue(
                location="copyright",
                severity=ValidationSeverity.ERROR,
                rule="poetry.missing_provenance",
                message="Poetry copyright/provenance statement is ambiguous or unverified.",
                suggestion="State whether the poem is 'Original work' or specify its verified public-domain/CC source.",
                layer="content_specific",
            )
        )
    elif not has_provenance_obj:
        issues.append(
            ValidationIssue(
                location="meta.provenance",
                severity=ValidationSeverity.WARNING,
                rule="poetry.provenance_metadata_recommended",
                message="Poetry content lacks structured meta.provenance metadata.",
                suggestion="Attach meta.provenance (source_name, license_name, attribution) for auditability.",
                layer="content_specific",
            )
        )


def _validate_academic_essay(content: Dict[str, Any], issues: List[ValidationIssue]) -> None:
    thesis = str(content.get("thesis") or "").strip()
    intro = str(content.get("introduction") or "").strip()
    conclusion = str(content.get("conclusion") or "").strip()

    if len(thesis) < 15:
        issues.append(
            ValidationIssue(
                location="thesis",
                severity=ValidationSeverity.WARNING,
                rule="academic_essay.weak_thesis",
                message="Essay thesis is very short (< 15 characters).",
                suggestion="Articulate a clear, arguable central thesis statement.",
                layer="content_specific",
            )
        )

    sections = {_norm(intro), _norm(thesis), _norm(conclusion)}
    if intro and thesis and conclusion and len(sections) < 2:
        issues.append(
            ValidationIssue(
                location="conclusion",
                severity=ValidationSeverity.ERROR,
                rule="academic_essay.collapsed_sections",
                message="Essay introduction, thesis, and conclusion are identical.",
                suggestion="Provide distinct introductory framing, central thesis, and synthesizing conclusion.",
                layer="content_specific",
            )
        )

    if len(intro) < 12:
        issues.append(
            ValidationIssue(
                location="introduction",
                severity=ValidationSeverity.WARNING,
                rule="academic_essay.brief_introduction",
                message="Essay introduction is very brief (< 12 characters).",
                suggestion="Provide contextual framing leading into the thesis statement.",
                layer="content_specific",
            )
        )
    if len(conclusion) < 12:
        issues.append(
            ValidationIssue(
                location="conclusion",
                severity=ValidationSeverity.WARNING,
                rule="academic_essay.brief_conclusion",
                message="Essay conclusion is very brief (< 12 characters).",
                suggestion="Synthesize the essay arguments and restate the conclusion clearly.",
                layer="content_specific",
            )
        )

    arguments = content.get("arguments") or []
    valid_args = 0
    seen_args: Set[str] = set()
    for idx, arg in enumerate(arguments):
        if not isinstance(arg, dict):
            issues.append(
                ValidationIssue(
                    location=f"arguments[{idx}]",
                    severity=ValidationSeverity.ERROR,
                    rule="academic_essay.invalid_argument_item",
                    message=f"arguments[{idx}] must be an object.",
                    suggestion="Provide a JSON object with a 'point' or 'claim' field.",
                    layer="content_specific",
                )
            )
            continue
        arg_text = ""
        for key in ("point", "claim", "argument", "body", "text", "heading", "title"):
            if isinstance(arg.get(key), str) and arg[key].strip():
                arg_text = arg[key].strip()
                break
        if not arg_text:
            issues.append(
                ValidationIssue(
                    location=f"arguments[{idx}]",
                    severity=ValidationSeverity.ERROR,
                    rule="academic_essay.empty_argument",
                    message=f"Essay argument arguments[{idx}] has no claim text.",
                    suggestion="Provide a substantive 'point' or 'claim' string.",
                    layer="content_specific",
                )
            )
        else:
            norm_arg = _norm(arg_text)
            if norm_arg in seen_args:
                issues.append(
                    ValidationIssue(
                        location=f"arguments[{idx}]",
                        severity=ValidationSeverity.WARNING,
                        rule="academic_essay.duplicate_argument",
                        message=f"Essay argument arguments[{idx}] duplicates an earlier argument.",
                        suggestion="Ensure each supporting paragraph advances a distinct claim.",
                        layer="content_specific",
                    )
                )
            seen_args.add(norm_arg)
            valid_args += 1

    if valid_args == 1:
        issues.append(
            ValidationIssue(
                location="arguments",
                severity=ValidationSeverity.WARNING,
                rule="academic_essay.single_argument_only",
                message="Academic essay provides only 1 supporting argument.",
                suggestion="Include at least 2 structured arguments for balanced academic progression.",
                layer="content_specific",
            )
        )

    evidence = content.get("evidence")
    if isinstance(evidence, list):
        if not evidence:
            issues.append(
                ValidationIssue(
                    location="evidence",
                    severity=ValidationSeverity.INFO,
                    rule="academic_essay.no_explicit_evidence",
                    message="Academic essay includes an empty evidence array.",
                    suggestion="Add supporting examples or references matching essay claims.",
                    layer="content_specific",
                )
            )
        else:
            for idx, ev in enumerate(evidence):
                if not isinstance(ev, dict) or not any(
                    isinstance(ev.get(k), str) and ev[k].strip()
                    for k in ("point", "source", "source_name", "quote", "citation", "title", "detail", "text", "url")
                ):
                    issues.append(
                        ValidationIssue(
                            location=f"evidence[{idx}]",
                            severity=ValidationSeverity.ERROR,
                            rule="academic_essay.malformed_evidence",
                            message=f"evidence[{idx}] has no textual citation or supporting content.",
                            suggestion="Populate evidence with a clear point, citation, or source.",
                            layer="content_specific",
                        )
                    )


def _validate_cultural_article(content: Dict[str, Any], issues: List[ValidationIssue]) -> None:
    body = str(content.get("article_body") or "").strip()
    refs = content.get("source_references") or []

    if not refs:
        issues.append(
            ValidationIssue(
                location="source_references",
                severity=ValidationSeverity.ERROR,
                rule="cultural_article.missing_references",
                message="Cultural article requires at least one entry in source_references.",
                suggestion="Provide attributed educational source_references.",
                layer="content_specific",
            )
        )
        return

    has_external_url = False
    for idx, ref in enumerate(refs):
        if not isinstance(ref, dict):
            issues.append(
                ValidationIssue(
                    location=f"source_references[{idx}]",
                    severity=ValidationSeverity.ERROR,
                    rule="cultural_article.invalid_reference",
                    message=f"source_references[{idx}] must be an object.",
                    suggestion="Provide a JSON object with source_name (or title) and optional url.",
                    layer="content_specific",
                )
            )
            continue
        name = str(ref.get("source_name") or ref.get("title") or ref.get("name") or "").strip()
        url = str(ref.get("url") or ref.get("source_url") or "").strip()
        if not name and not url:
            issues.append(
                ValidationIssue(
                    location=f"source_references[{idx}]",
                    severity=ValidationSeverity.ERROR,
                    rule="cultural_article.invalid_reference",
                    message=f"source_references[{idx}] must specify source_name or url.",
                    suggestion="Include a valid source_name and optional URL.",
                    layer="content_specific",
                )
            )
        if _is_valid_external_url(url):
            has_external_url = True

    if not has_external_url:
        issues.append(
            ValidationIssue(
                location="source_references",
                severity=ValidationSeverity.INFO,
                rule="cultural_article.references_without_external_urls",
                message="Source references lack external http(s) URLs; verify attribution manually if needed.",
                suggestion="Include verifiable source URLs where available.",
                layer="content_specific",
            )
        )

    # Check cultural generalizations & factual claims requiring editorial verification.
    if _CULTURAL_GENERALIZATION_RE.search(body):
        issues.append(
            ValidationIssue(
                location="article_body",
                severity=ValidationSeverity.WARNING,
                rule="cultural_article.cultural_generalization",
                message="Cultural article contains sweeping universal generalizations ('all people', 'always', 'sempre fazem', etc.).",
                suggestion="Use nuanced cultural framing (e.g., 'many communities', 'traditionally', 'in several regions').",
                layer="content_specific",
            )
        )

    if _FACTUAL_CLAIM_RE.search(body) and not has_external_url:
        issues.append(
            ValidationIssue(
                location="article_body",
                severity=ValidationSeverity.WARNING,
                rule="cultural_article.unverified_factual_claim",
                message="Article presents specific historical/statistical claims without an external verifiable reference URL.",
                suggestion="Attach an external verifiable source URL or flag claim for human fact-checking.",
                layer="content_specific",
            )
        )


def _validate_practice(content: Dict[str, Any], issues: List[ValidationIssue]) -> None:
    exercise_type = _norm(content.get("exercise_type"))
    questions = content.get("questions") or []
    top_options = content.get("options") if isinstance(content.get("options"), list) else None
    correct_answers = content.get("correct_answers") or []
    explanations = content.get("explanations")

    if correct_answers and len(correct_answers) != len(questions):
        issues.append(
            ValidationIssue(
                location="correct_answers",
                severity=ValidationSeverity.ERROR,
                rule="practice.answer_count_mismatch",
                message=(
                    f"correct_answers count ({len(correct_answers)}) does not match "
                    f"questions count ({len(questions)})."
                ),
                suggestion="Ensure every question in 'questions' has a corresponding entry in 'correct_answers'.",
                layer="content_specific",
            )
        )

    is_mcq = "choice" in exercise_type or exercise_type in {"mcq", "multiple_choice", "single_choice"}

    if explanations is None:
        has_inline_exps = any(
            isinstance(q, dict) and str(q.get("explanation") or "").strip() for q in questions
        )
        if not has_inline_exps:
            issues.append(
                ValidationIssue(
                    location="explanations",
                    severity=ValidationSeverity.WARNING,
                    rule="practice.missing_explanations",
                    message="Practice exercise has no answer explanations.",
                    suggestion="Include brief learner-friendly explanations in explanation_language.",
                    layer="content_specific",
                )
            )
    elif isinstance(explanations, list):
        if explanations and len(explanations) != len(questions):
            issues.append(
                ValidationIssue(
                    location="explanations",
                    severity=ValidationSeverity.WARNING,
                    rule="practice.explanation_count_mismatch",
                    message=(
                        f"explanations count ({len(explanations)}) does not match "
                        f"questions count ({len(questions)})."
                    ),
                    suggestion="Align explanations array length with questions.",
                    layer="content_specific",
                )
            )
        for idx, exp in enumerate(explanations):
            if not isinstance(exp, str) or not exp.strip():
                issues.append(
                    ValidationIssue(
                        location=f"explanations[{idx}]",
                        severity=ValidationSeverity.ERROR,
                        rule="practice.empty_explanation",
                        message=f"explanations[{idx}] must be a non-empty string.",
                        suggestion="Explain why the correct answer is right.",
                        layer="content_specific",
                    )
                )

    for idx, q in enumerate(questions):
        if not isinstance(q, dict):
            issues.append(
                ValidationIssue(
                    location=f"questions[{idx}]",
                    severity=ValidationSeverity.ERROR,
                    rule="practice.invalid_question_item",
                    message=f"questions[{idx}] must be an object.",
                    suggestion="Use an object with 'prompt', 'options', and 'correct'.",
                    layer="content_specific",
                )
            )
            continue

        prompt = str(q.get("prompt") or q.get("question") or q.get("stem") or "").strip()
        if not prompt:
            issues.append(
                ValidationIssue(
                    location=f"questions[{idx}].prompt",
                    severity=ValidationSeverity.ERROR,
                    rule="practice.missing_question_prompt",
                    message=f"questions[{idx}] has no prompt text.",
                    suggestion="Provide a clear question prompt.",
                    layer="content_specific",
                )
            )

        # Resolve per-question options from question or parallel top-level matrix.
        raw_options: Optional[List[Any]] = None
        if isinstance(q.get("options"), list):
            raw_options = q["options"]
        elif top_options is not None and idx < len(top_options) and isinstance(top_options[idx], list):
            raw_options = top_options[idx]

        # Collect declared correct answers and detect ambiguity / contradictions.
        q_correct_raw = q.get("correct")
        if q_correct_raw is None:
            q_correct_raw = q.get("correct_answer")
        if q_correct_raw is None:
            q_correct_raw = q.get("answer")

        top_correct_raw = correct_answers[idx] if idx < len(correct_answers) else None

        allow_multi = bool(q.get("allow_multiple") or q.get("multi_select"))
        multi_correct_from_question = isinstance(q_correct_raw, list) and len(q_correct_raw) > 1
        multi_correct_from_top = isinstance(top_correct_raw, list) and len(top_correct_raw) > 1

        if (multi_correct_from_question or multi_correct_from_top) and not allow_multi:
            issues.append(
                ValidationIssue(
                    location=f"questions[{idx}]",
                    severity=ValidationSeverity.ERROR,
                    rule="practice.multiple_correct_answers",
                    message=f"questions[{idx}] specifies multiple correct answers for a single-choice question.",
                    suggestion="Specify a single unambiguous correct answer.",
                    layer="content_specific",
                )
            )

        q_correct_str = (
            str(q_correct_raw[0]).strip()
            if isinstance(q_correct_raw, list) and q_correct_raw
            else ("" if q_correct_raw is None else str(q_correct_raw).strip())
        )
        top_correct_str = (
            str(top_correct_raw[0]).strip()
            if isinstance(top_correct_raw, list) and top_correct_raw
            else ("" if top_correct_raw is None else str(top_correct_raw).strip())
        )

        if q_correct_str and top_correct_str and _norm(q_correct_str) != _norm(top_correct_str):
            issues.append(
                ValidationIssue(
                    location=f"questions[{idx}]",
                    severity=ValidationSeverity.ERROR,
                    rule="practice.conflicting_correct_answer",
                    message=(
                        f"questions[{idx}] correct answer ({q_correct_str!r}) conflicts with "
                        f"correct_answers[{idx}] ({top_correct_str!r})."
                    ),
                    suggestion="Ensure question.correct matches correct_answers[i].",
                    layer="content_specific",
                )
            )

        resolved_correct = q_correct_str or top_correct_str
        if not resolved_correct:
            issues.append(
                ValidationIssue(
                    location=f"questions[{idx}]",
                    severity=ValidationSeverity.ERROR,
                    rule="practice.no_correct_answer",
                    message=f"questions[{idx}] has no non-empty correct answer.",
                    suggestion="Provide a valid correct answer in correct_answers and question.correct.",
                    layer="content_specific",
                )
            )

        option_texts: List[str] = []
        if raw_options is not None:
            dict_marked_correct = 0
            seen_opts: Set[str] = set()
            for o_idx, raw_opt in enumerate(raw_options):
                text = _option_text(raw_opt)
                if not text:
                    issues.append(
                        ValidationIssue(
                            location=f"questions[{idx}].options[{o_idx}]",
                            severity=ValidationSeverity.ERROR,
                            rule="practice.empty_option",
                            message=f"Empty option at questions[{idx}].options[{o_idx}].",
                            suggestion="Provide text for every choice option.",
                            layer="content_specific",
                        )
                    )
                    continue
                opt_norm = _norm(text)
                if opt_norm in _PLACEHOLDER_OPTION_WORDS:
                    issues.append(
                        ValidationIssue(
                            location=f"questions[{idx}].options[{o_idx}]",
                            severity=ValidationSeverity.ERROR,
                            rule="practice.placeholder_option",
                            message=f"Placeholder option {text!r} found at questions[{idx}].",
                            suggestion="Replace placeholder options with plausible distractors.",
                            layer="content_specific",
                        )
                    )
                if opt_norm in seen_opts:
                    issues.append(
                        ValidationIssue(
                            location=f"questions[{idx}].options[{o_idx}]",
                            severity=ValidationSeverity.ERROR,
                            rule="practice.duplicate_options",
                            message=f"Duplicate option {text!r} found in questions[{idx}].options.",
                            suggestion="Ensure all answer options are distinct.",
                            layer="content_specific",
                        )
                    )
                seen_opts.add(opt_norm)
                option_texts.append(text)
                if isinstance(raw_opt, dict) and raw_opt.get("is_correct") is True:
                    dict_marked_correct += 1

            if dict_marked_correct > 1 and not allow_multi:
                issues.append(
                    ValidationIssue(
                        location=f"questions[{idx}].options",
                        severity=ValidationSeverity.ERROR,
                        rule="practice.multiple_correct_answers",
                        message=f"Multiple options are marked is_correct=True in questions[{idx}].",
                        suggestion="Ensure exactly one option is correct.",
                        layer="content_specific",
                    )
                )

            if is_mcq:
                if len(option_texts) < 2:
                    issues.append(
                        ValidationIssue(
                            location=f"questions[{idx}].options",
                            severity=ValidationSeverity.ERROR,
                            rule="practice.insufficient_options",
                            message="Multiple-choice question must have at least 2 options.",
                            suggestion="Provide 3–4 plausible answer choices including one correct option.",
                            layer="content_specific",
                        )
                    )
                elif len(option_texts) < 3:
                    issues.append(
                        ValidationIssue(
                            location=f"questions[{idx}].options",
                            severity=ValidationSeverity.WARNING,
                            rule="practice.few_distractors",
                            message="Multiple-choice question has only 2 options (1 distractor).",
                            suggestion="Adding 2–3 plausible distractors improves assessment quality.",
                            layer="content_specific",
                        )
                    )

            if resolved_correct and option_texts:
                correct_norm = _norm(resolved_correct)
                matches = [o for o in option_texts if _norm(o) == correct_norm]
                if not matches:
                    issues.append(
                        ValidationIssue(
                            location=f"questions[{idx}]",
                            severity=ValidationSeverity.ERROR,
                            rule="practice.correct_answer_not_in_options",
                            message=(
                                f"Declared correct answer {resolved_correct!r} is not present among "
                                f"options {option_texts}."
                            ),
                            suggestion="Include the exact correct answer inside the question's options.",
                            layer="content_specific",
                        )
                    )

            # Check whether answer explanation contradicts correct answer by naming a distractor as correct.
            q_exp = ""
            if isinstance(explanations, list) and idx < len(explanations) and isinstance(explanations[idx], str):
                q_exp = explanations[idx].strip()
            elif isinstance(q.get("explanation"), str):
                q_exp = q["explanation"].strip()

            if q_exp and resolved_correct and option_texts:
                exp_lower = q_exp.lower()
                correct_lower = _norm(resolved_correct)
                distractors = [_norm(o) for o in option_texts if _norm(o) != correct_lower]
                if len(correct_lower) >= 2 and correct_lower not in exp_lower:
                    for dist in distractors:
                        if len(dist) >= 2 and (
                            re.search(
                                rf"\b{re.escape(dist)}\b\s+(?:is correct|é a correta|es correcta|es la correcta|is the right)",
                                exp_lower,
                            )
                            or re.search(
                                rf"(?:correct answer is|a resposta correta é|la respuesta correcta es)\s+['\"]?{re.escape(dist)}['\"]?\b",
                                exp_lower,
                            )
                        ):
                            issues.append(
                                ValidationIssue(
                                    location=f"explanations[{idx}]",
                                    severity=ValidationSeverity.ERROR,
                                    rule="practice.contradictory_explanation",
                                    message=(
                                        f"Explanation for questions[{idx}] affirms distractor {dist!r} "
                                        f"instead of correct answer {resolved_correct!r}."
                                    ),
                                    suggestion=f"Update explanation to justify {resolved_correct!r}.",
                                    layer="content_specific",
                                )
                            )
                            break


def validate_content_type_rules(
    content_type: str,
    content: Dict[str, Any],
    *,
    context: Optional[Dict[str, Any]] = None,
) -> Tuple[List[ValidationIssue], ValidationCheckResult]:
    """Run Layer D dedicated validator for one of the eight content types."""
    issues: List[ValidationIssue] = []
    if not isinstance(content, dict) or not isinstance(content.get("meta"), dict):
        return issues, ValidationCheckResult(
            name="content_specific",
            passed=True,
            summary="Skipped content-specific checks (meta missing).",
        )

    if content_type == "vocabulary":
        _validate_vocabulary(content, issues, context=context)
    elif content_type == "grammar":
        _validate_grammar(content, issues)
    elif content_type == "story":
        _validate_story(content, issues)
    elif content_type == "conversation":
        _validate_conversation(content, issues)
    elif content_type == "poetry":
        _validate_poetry(content, issues)
    elif content_type == "academic_essay":
        _validate_academic_essay(content, issues)
    elif content_type == "cultural_article":
        _validate_cultural_article(content, issues)
    elif content_type == "practice":
        _validate_practice(content, issues)

    error_count = sum(1 for i in issues if i.severity == ValidationSeverity.ERROR)
    warning_count = sum(1 for i in issues if i.severity == ValidationSeverity.WARNING)
    info_count = sum(1 for i in issues if i.severity == ValidationSeverity.INFO)
    return issues, ValidationCheckResult(
        name="content_specific",
        passed=error_count == 0,
        error_count=error_count,
        warning_count=warning_count,
        info_count=info_count,
        summary=(
            f"Content-specific validation passed for '{content_type}'."
            if error_count == 0
            else f"Content-specific validation found {error_count} error(s) for '{content_type}'."
        ),
    )
