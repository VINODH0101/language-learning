"""Layer A: Structural, schema, bounds, strictness, and reference validation."""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from ..content_types import CEFR_LEVELS, EXPLANATION_LANGUAGES, LEARNING_LANGUAGES
from ..providers.http import validate_json_against_schema
from ..schemas import COMMON_SCHEMA, CONTENT_SCHEMAS
from .models import ValidationCheckResult, ValidationIssue, ValidationSeverity

TITLE_MIN_LEN = 2
TITLE_MAX_LEN = 200
SHORT_TEXT_MAX_LEN = 300
SUMMARY_MAX_LEN = 600
LONG_TEXT_MAX_LEN = 25_000
MAX_ARRAY_ITEMS = 100

# Top-level array fields that must not be empty lists when present/required.
_NON_EMPTY_ARRAY_FIELDS: Dict[str, List[str]] = {
    "story": ["comprehension_questions"],
    "conversation": ["dialogue"],
    "poetry": ["lines"],
    "grammar": ["examples"],
    "vocabulary": [],
    "academic_essay": ["arguments"],
    "cultural_article": ["source_references"],
    "practice": ["questions", "correct_answers"],
}

_SHORT_STRING_FIELDS = frozenset(
    {
        "lemma",
        "part_of_speech",
        "grammar_topic",
        "scenario",
        "skill",
        "exercise_type",
        "topic",
        "region",
        "country",
        "copyright",
    }
)

_LONG_STRING_FIELDS = frozenset(
    {
        "definition",
        "explanation",
        "narrative",
        "interpretation",
        "cultural_context",
        "thesis",
        "introduction",
        "conclusion",
        "writing_exercise",
        "article_body",
        "historical_context",
        "instructions",
    }
)


def _is_valid_http_url(url: str) -> bool:
    cleaned = url.strip()
    if not cleaned:
        return True
    if any(ch.isspace() for ch in cleaned):
        return False
    parsed = urlparse(cleaned)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc) and "." in parsed.netloc


def _check_nonfinite_numbers(value: Any, path: str, issues: List[ValidationIssue]) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        issues.append(
            ValidationIssue(
                location=path or "content",
                severity=ValidationSeverity.ERROR,
                rule="structural.nonfinite_number",
                message=f"Non-finite numeric value at {path or 'root'}.",
                suggestion="Replace NaN or Infinity with a finite number.",
                layer="structural",
            )
        )
    elif isinstance(value, dict):
        for k, v in value.items():
            _check_nonfinite_numbers(v, f"{path}.{k}" if path else str(k), issues)
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            _check_nonfinite_numbers(item, f"{path}[{idx}]", issues)


def _validate_reference_urls(content: Dict[str, Any], issues: List[ValidationIssue]) -> None:
    meta = content.get("meta")
    if isinstance(meta, dict) and isinstance(meta.get("provenance"), dict):
        prov = meta["provenance"]
        for key in ("source_url", "license_url"):
            val = prov.get(key)
            if val is not None:
                if not isinstance(val, str) or (val.strip() and not _is_valid_http_url(val)):
                    issues.append(
                        ValidationIssue(
                            location=f"meta.provenance.{key}",
                            severity=ValidationSeverity.ERROR,
                            rule="structural.invalid_url",
                            message=f"Malformed URL in meta.provenance.{key}: {val!r}.",
                            suggestion="Provide a valid http:// or https:// URL or leave blank if internal.",
                            layer="structural",
                        )
                    )

    for arr_field in ("source_references", "evidence", "references"):
        refs = content.get(arr_field)
        if not isinstance(refs, list):
            continue
        for idx, entry in enumerate(refs):
            if isinstance(entry, dict):
                for url_key in ("url", "source_url", "href", "link"):
                    if url_key in entry and entry[url_key] is not None:
                        raw_url = entry[url_key]
                        if not isinstance(raw_url, str) or (
                            raw_url.strip() and not _is_valid_http_url(raw_url)
                        ):
                            issues.append(
                                ValidationIssue(
                                    location=f"{arr_field}[{idx}].{url_key}",
                                    severity=ValidationSeverity.ERROR,
                                    rule="structural.invalid_url",
                                    message=f"Malformed reference URL in {arr_field}[{idx}].{url_key}: {raw_url!r}.",
                                    suggestion="Use a well-formed http:// or https:// URL.",
                                    layer="structural",
                                )
                            )


def _map_schema_error_to_issue(err: str) -> ValidationIssue:
    location = "content"
    message = err
    if ": " in err:
        prefix, rest = err.split(": ", 1)
        if prefix and " " not in prefix and not prefix.startswith("missing required"):
            location = prefix
            message = rest
    elif err.startswith("missing required field: "):
        location = err[len("missing required field: ") :].strip()
    return ValidationIssue(
        location=location,
        severity=ValidationSeverity.ERROR,
        rule="structural.schema",
        message=err,
        suggestion=f"Ensure field '{location}' satisfies the content schema.",
        layer="structural",
    )


def validate_structural(
    content_type: str,
    content: Any,
    *,
    strict_fields: bool = True,
) -> Tuple[List[ValidationIssue], ValidationCheckResult]:
    """Run Layer A structural validation against schemas, bounds, and references."""
    issues: List[ValidationIssue] = []

    schema = CONTENT_SCHEMAS.get(content_type)
    if schema is None:
        issues.append(
            ValidationIssue(
                location="content_type",
                severity=ValidationSeverity.ERROR,
                rule="structural.unknown_content_type",
                message=f"unknown content type: {content_type}",
                suggestion="Use one of the eight supported Lexilume content types.",
                layer="structural",
            )
        )
        return issues, ValidationCheckResult(
            name="structural",
            passed=False,
            error_count=1,
            summary=f"Unknown content type '{content_type}'.",
        )

    if not isinstance(content, dict):
        issues.append(
            ValidationIssue(
                location="content",
                severity=ValidationSeverity.ERROR,
                rule="structural.invalid_root_type",
                message="content payload must be a JSON object",
                suggestion="Return a top-level JSON object matching the content schema.",
                layer="structural",
            )
        )
        return issues, ValidationCheckResult(
            name="structural",
            passed=False,
            error_count=1,
            summary="Root payload is not a dictionary.",
        )

    _check_nonfinite_numbers(content, "", issues)

    meta = content.get("meta")
    if not isinstance(meta, dict):
        issues.append(
            ValidationIssue(
                location="meta",
                severity=ValidationSeverity.ERROR,
                rule="structural.missing_meta",
                message="missing meta object",
                suggestion="Include the required 'meta' object with language, CEFR, title, and summary.",
                layer="structural",
            )
        )
        return issues, ValidationCheckResult(
            name="structural",
            passed=False,
            error_count=len(issues),
            summary="Missing required meta object.",
        )

    # Required meta fields and language / CEFR invariants.
    meta_schema = COMMON_SCHEMA["$defs"]["meta"]
    for req_field in meta_schema["required"]:
        if req_field not in meta:
            issues.append(
                ValidationIssue(
                    location=f"meta.{req_field}",
                    severity=ValidationSeverity.ERROR,
                    rule="structural.required_meta_field",
                    message=f"missing required field: {req_field}",
                    suggestion=f"Populate meta.{req_field}.",
                    layer="structural",
                )
            )

    if "content_type" in meta and meta.get("content_type") != content_type:
        issues.append(
            ValidationIssue(
                location="meta.content_type",
                severity=ValidationSeverity.ERROR,
                rule="structural.mismatched_content_type",
                message=f"meta.content_type {meta.get('content_type')!r} does not match {content_type!r}",
                suggestion=f"Set meta.content_type to {content_type!r}.",
                layer="structural",
            )
        )

    target = meta.get("target_language")
    if target not in LEARNING_LANGUAGES:
        issues.append(
            ValidationIssue(
                location="meta.target_language",
                severity=ValidationSeverity.ERROR,
                rule="structural.invalid_target_language",
                message="invalid target_language",
                suggestion="Target language must be one of 'en', 'pt', or 'es' (Hindi is forbidden).",
                layer="structural",
            )
        )

    explanation = meta.get("explanation_language")
    if explanation not in EXPLANATION_LANGUAGES:
        issues.append(
            ValidationIssue(
                location="meta.explanation_language",
                severity=ValidationSeverity.ERROR,
                rule="structural.invalid_explanation_language",
                message="invalid explanation_language",
                suggestion="Explanation language must be one of 'en', 'pt', or 'es'.",
                layer="structural",
            )
        )

    cefr = meta.get("cefr_level")
    if cefr not in CEFR_LEVELS:
        issues.append(
            ValidationIssue(
                location="meta.cefr_level",
                severity=ValidationSeverity.ERROR,
                rule="structural.invalid_cefr_level",
                message="invalid cefr_level",
                suggestion="Use one of A1, A2, B1, B2, C1, or C2.",
                layer="structural",
            )
        )

    if "cefr_level" in content and content["cefr_level"] not in CEFR_LEVELS:
        issues.append(
            ValidationIssue(
                location="cefr_level",
                severity=ValidationSeverity.ERROR,
                rule="structural.invalid_cefr_level",
                message="invalid cefr_level",
                suggestion="Use one of A1, A2, B1, B2, C1, or C2.",
                layer="structural",
            )
        )

    # Strict unexpected field checks at top-level and inside meta.
    if strict_fields:
        allowed_top = set((schema.get("properties") or {}).keys())
        for extra_key in sorted(set(content.keys()) - allowed_top):
            issues.append(
                ValidationIssue(
                    location=extra_key,
                    severity=ValidationSeverity.ERROR,
                    rule="structural.unexpected_field",
                    message=f"unexpected field for {content_type}: {extra_key}",
                    suggestion=f"Remove or rename unexpected field '{extra_key}'.",
                    layer="structural",
                )
            )
        allowed_meta = set((meta_schema.get("properties") or {}).keys())
        for extra_meta in sorted(set(meta.keys()) - allowed_meta):
            issues.append(
                ValidationIssue(
                    location=f"meta.{extra_meta}",
                    severity=ValidationSeverity.ERROR,
                    rule="structural.unexpected_meta_field",
                    message=f"unexpected meta field: {extra_meta}",
                    suggestion=f"Remove unexpected field 'meta.{extra_meta}'.",
                    layer="structural",
                )
            )

    # JSON Schema recursive checks (preserving exact legacy messages for compatibility).
    schema_errors = validate_json_against_schema(
        content, schema, common_defs=COMMON_SCHEMA.get("$defs")
    )
    seen_schema_messages = {i.message for i in issues}
    for err in schema_errors:
        if err not in seen_schema_messages:
            seen_schema_messages.add(err)
            issues.append(_map_schema_error_to_issue(err))

    # Empty / whitespace / length checks for meta & top-level fields.
    title = meta.get("title")
    if isinstance(title, str):
        title_trimmed = title.strip()
        if len(title_trimmed) < TITLE_MIN_LEN:
            issues.append(
                ValidationIssue(
                    location="meta.title",
                    severity=ValidationSeverity.ERROR,
                    rule="structural.title_too_short",
                    message="title too short",
                    suggestion="Provide a meaningful title of at least 2 characters.",
                    layer="structural",
                )
            )
        elif len(title_trimmed) > TITLE_MAX_LEN:
            issues.append(
                ValidationIssue(
                    location="meta.title",
                    severity=ValidationSeverity.ERROR,
                    rule="structural.title_too_long",
                    message=f"title exceeds maximum length of {TITLE_MAX_LEN} characters",
                    suggestion=f"Shorten meta.title to under {TITLE_MAX_LEN} characters.",
                    layer="structural",
                )
            )

    summary = meta.get("summary")
    if isinstance(summary, str):
        summary_trimmed = summary.strip()
        if not summary_trimmed:
            issues.append(
                ValidationIssue(
                    location="meta.summary",
                    severity=ValidationSeverity.ERROR,
                    rule="structural.empty_required_text",
                    message="meta.summary must not be empty or whitespace",
                    suggestion="Provide a concise summary describing the learning content.",
                    layer="structural",
                )
            )
        elif len(summary_trimmed) > SUMMARY_MAX_LEN:
            issues.append(
                ValidationIssue(
                    location="meta.summary",
                    severity=ValidationSeverity.ERROR,
                    rule="structural.text_too_long",
                    message=f"meta.summary exceeds maximum length of {SUMMARY_MAX_LEN} characters",
                    suggestion=f"Trim meta.summary to under {SUMMARY_MAX_LEN} characters.",
                    layer="structural",
                )
            )

    est_minutes = meta.get("estimated_read_minutes")
    if isinstance(est_minutes, int) and not isinstance(est_minutes, bool) and est_minutes > 180:
        issues.append(
            ValidationIssue(
                location="meta.estimated_read_minutes",
                severity=ValidationSeverity.WARNING,
                rule="structural.unreasonable_read_time",
                message=f"estimated_read_minutes ({est_minutes}) is unusually high for a single unit.",
                suggestion="Verify reading length or set estimated_read_minutes <= 180.",
                layer="structural",
            )
        )

    required_body_fields = set(schema.get("required") or [])
    for field, prop_schema in (schema.get("properties") or {}).items():
        if field == "meta" or field not in content:
            continue
        val = content[field]
        if isinstance(val, str):
            trimmed = val.strip()
            if field in required_body_fields and not trimmed:
                issues.append(
                    ValidationIssue(
                        location=field,
                        severity=ValidationSeverity.ERROR,
                        rule="structural.empty_required_text",
                        message=f"{field} must not be empty or whitespace",
                        suggestion=f"Provide non-empty content for '{field}'.",
                        layer="structural",
                    )
                )
            elif field in _SHORT_STRING_FIELDS and len(trimmed) > SHORT_TEXT_MAX_LEN:
                issues.append(
                    ValidationIssue(
                        location=field,
                        severity=ValidationSeverity.ERROR,
                        rule="structural.text_too_long",
                        message=f"{field} exceeds maximum length of {SHORT_TEXT_MAX_LEN} characters",
                        suggestion=f"Shorten '{field}' to a concise label.",
                        layer="structural",
                    )
                )
            elif field in _LONG_STRING_FIELDS and len(trimmed) > LONG_TEXT_MAX_LEN:
                issues.append(
                    ValidationIssue(
                        location=field,
                        severity=ValidationSeverity.ERROR,
                        rule="structural.text_too_long",
                        message=f"{field} exceeds maximum length of {LONG_TEXT_MAX_LEN} characters",
                        suggestion=f"Split or shorten '{field}' under {LONG_TEXT_MAX_LEN} characters.",
                        layer="structural",
                    )
                )
        elif isinstance(val, list):
            if field in _NON_EMPTY_ARRAY_FIELDS.get(content_type, []) and len(val) == 0:
                issues.append(
                    ValidationIssue(
                        location=field,
                        severity=ValidationSeverity.ERROR,
                        rule="structural.empty_required_array",
                        message=f"{field} must contain at least one item",
                        suggestion=f"Populate '{field}' with at least one valid entry.",
                        layer="structural",
                    )
                )
            if len(val) > MAX_ARRAY_ITEMS:
                issues.append(
                    ValidationIssue(
                        location=field,
                        severity=ValidationSeverity.ERROR,
                        rule="structural.array_too_large",
                        message=f"{field} exceeds maximum of {MAX_ARRAY_ITEMS} items",
                        suggestion=f"Limit '{field}' to at most {MAX_ARRAY_ITEMS} items.",
                        layer="structural",
                    )
                )

    # Specific nested required blank checks (e.g. dialogue turn whitespace, blank paragraph text).
    if content_type == "conversation" and isinstance(content.get("dialogue"), list):
        for idx, turn in enumerate(content["dialogue"]):
            if isinstance(turn, dict):
                if isinstance(turn.get("speaker"), str) and not turn["speaker"].strip():
                    issues.append(
                        ValidationIssue(
                            location=f"dialogue[{idx}].speaker",
                            severity=ValidationSeverity.ERROR,
                            rule="structural.empty_required_text",
                            message=f"dialogue[{idx}].speaker must not be empty",
                            suggestion="Provide a speaker name for every dialogue turn.",
                            layer="structural",
                        )
                    )
                if isinstance(turn.get("line"), str) and not turn["line"].strip():
                    issues.append(
                        ValidationIssue(
                            location=f"dialogue[{idx}].line",
                            severity=ValidationSeverity.ERROR,
                            rule="structural.empty_required_text",
                            message=f"dialogue[{idx}].line must not be empty",
                            suggestion="Provide spoken dialogue text for every turn.",
                            layer="structural",
                        )
                    )

    if content_type == "story" and isinstance(content.get("paragraphs"), list):
        for idx, para in enumerate(content["paragraphs"]):
            if isinstance(para, dict) and isinstance(para.get("text"), str) and not para["text"].strip():
                issues.append(
                    ValidationIssue(
                        location=f"paragraphs[{idx}].text",
                        severity=ValidationSeverity.ERROR,
                        rule="structural.empty_required_text",
                        message=f"paragraphs[{idx}].text must not be empty",
                        suggestion="Remove empty paragraphs or populate paragraph text.",
                        layer="structural",
                    )
                )

    _validate_reference_urls(content, issues)

    error_count = sum(1 for i in issues if i.severity == ValidationSeverity.ERROR)
    warning_count = sum(1 for i in issues if i.severity == ValidationSeverity.WARNING)
    info_count = sum(1 for i in issues if i.severity == ValidationSeverity.INFO)
    return issues, ValidationCheckResult(
        name="structural",
        passed=error_count == 0,
        error_count=error_count,
        warning_count=warning_count,
        info_count=info_count,
        summary="Structural validation passed."
        if error_count == 0
        else f"Structural validation found {error_count} error(s).",
    )
