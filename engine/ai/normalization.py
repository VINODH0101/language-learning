"""Shared AI provider response normalization and validation layer.

Converts native structured JSON dictionaries, raw JSON strings, and Markdown
code-fenced JSON text into schema-validated dictionaries with consistent failure
classification across Gemini, Groq, and DeepSeek.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

from engine.ai.provider import FailureCategory

VALID_CEFR_LEVELS = frozenset({"A1", "A2", "B1", "B2", "C1", "C2"})
VALID_LEARNING_LANGUAGES = frozenset({"pt", "es", "en"})
VALID_EXPLANATION_LANGUAGES = frozenset({"en", "pt", "es"})
VALID_CONTENT_TYPES = frozenset(
    {
        "story",
        "conversation",
        "poetry",
        "grammar",
        "vocabulary",
        "academic_essay",
        "cultural_article",
        "practice",
    }
)

_FENCE_BLOCK_RE = re.compile(
    r"```(?:json\b|JSON\b)?[ \t]*(?:\r?\n)?([\s\S]*?)```"
)


def _reject_nonfinite_json(value: str) -> Any:
    raise ValueError(f"Non-standard JSON constant {value!r} is not allowed")


def _strict_json_loads(candidate: str) -> Any:
    parsed = json.loads(candidate, parse_constant=_reject_nonfinite_json)
    if isinstance(parsed, float) and not math.isfinite(parsed):
        raise ValueError("Non-finite float is not allowed in JSON")
    return parsed


def _strip_outer_markdown_fence(text: str) -> Optional[str]:
    """Strip an outer ```json ... ``` fence when the entire string is fenced."""
    if not text.startswith("```"):
        return None
    if not text.endswith("```") or len(text) < 6:
        return None
    first_newline = text.find("\n")
    if first_newline != -1:
        opening = text[:first_newline].strip()
        if opening not in {"```", "```json", "```JSON"}:
            return None
        body = text[first_newline + 1 : -3].strip()
    else:
        inner = text[3:-3].strip()
        if inner.lower().startswith("json"):
            rest = inner[4:]
            if not rest or rest[0] in (" ", "\t", "{", "["):
                inner = rest.strip()
        body = inner
    return body


class NormalizedResponse(BaseModel):
    """Normalized outcome from parsing and validating a provider payload."""

    ok: bool
    data: Optional[Dict[str, Any]] = None
    raw_text: Optional[str] = None
    failure: Optional[FailureCategory] = None
    errors: List[str] = Field(default_factory=list)
    structured: bool = False
    source_format: str = "empty"


def extract_json_value(
    raw: Any,
    *,
    allow_non_dict: bool = True,
) -> Tuple[Optional[Any], str, Optional[str]]:
    """Extract and strictly parse JSON from native dicts, plain JSON, or Markdown fences."""
    if raw is None:
        return None, "empty", "response payload is empty"

    if isinstance(raw, dict):
        return raw, "dict", None

    if not isinstance(raw, str):
        if allow_non_dict:
            return raw, "native", None
        return None, "invalid", f"expected JSON object, got {type(raw).__name__}"

    stripped = raw.strip()
    if not stripped:
        return None, "empty", "response text is empty"

    try:
        parsed = _strict_json_loads(stripped)
        if not allow_non_dict and not isinstance(parsed, dict):
            return None, "invalid", f"expected JSON object, got {type(parsed).__name__}"
        return parsed, "json_text", None
    except (json.JSONDecodeError, ValueError):
        pass

    outer_inner = _strip_outer_markdown_fence(stripped)
    if outer_inner is not None:
        if not outer_inner:
            return None, "invalid", "empty markdown code fence"
        try:
            parsed = _strict_json_loads(outer_inner)
            if not allow_non_dict and not isinstance(parsed, dict):
                return None, "invalid", f"expected JSON object, got {type(parsed).__name__}"
            return parsed, "fenced_json", None
        except (json.JSONDecodeError, ValueError) as exc:
            return None, "invalid", f"malformed JSON inside markdown code fence: {exc}"

    fence_matches = list(_FENCE_BLOCK_RE.finditer(stripped))
    if fence_matches:
        non_dict_error: Optional[str] = None
        for match in fence_matches:
            inner = match.group(1).strip()
            if not inner:
                continue
            try:
                parsed = _strict_json_loads(inner)
            except (json.JSONDecodeError, ValueError):
                continue
            if not allow_non_dict and not isinstance(parsed, dict):
                non_dict_error = f"expected JSON object, got {type(parsed).__name__}"
                continue
            return parsed, "fenced_json", None
        if non_dict_error is not None:
            return None, "invalid", non_dict_error
        return None, "invalid", "malformed JSON inside markdown code fence"

    return None, "invalid", "malformed JSON response"


def _enum_str(value: Any) -> str:
    return value.value if hasattr(value, "value") else str(value)


def extract_task_metadata(task: Any) -> Tuple[str, str, str, str]:
    """Extract (content_type, target_language, explanation_language, cefr_level)."""
    ctx = task.context
    lang_ctx = ctx.language
    return (
        _enum_str(ctx.content_type),
        _enum_str(lang_ctx.target_language),
        _enum_str(lang_ctx.explanation_language),
        _enum_str(ctx.cefr_level),
    )


def validate_expected_metadata(
    *,
    target_language: Optional[str] = None,
    explanation_language: Optional[str] = None,
    cefr_level: Optional[str] = None,
    content_type: Optional[str] = None,
) -> List[str]:
    """Validate task/request linguistic metadata against supported invariants."""
    errors: List[str] = []
    if target_language is not None and target_language not in VALID_LEARNING_LANGUAGES:
        errors.append(f"invalid target_language: {target_language!r}")
    if (
        explanation_language is not None
        and explanation_language not in VALID_EXPLANATION_LANGUAGES
    ):
        errors.append(f"invalid explanation_language: {explanation_language!r}")
    if cefr_level is not None and cefr_level not in VALID_CEFR_LEVELS:
        errors.append(f"invalid cefr_level: {cefr_level!r}")
    if content_type is not None and content_type not in VALID_CONTENT_TYPES:
        errors.append(f"invalid content_type: {content_type!r}")
    return errors


def validate_payload_metadata(
    data: Dict[str, Any],
    *,
    expected_content_type: Optional[str] = None,
) -> List[str]:
    """Validate optional CEFR and language metadata returned inside a model payload."""
    errors: List[str] = []

    if "cefr_level" in data:
        cefr = data["cefr_level"]
        if not isinstance(cefr, str) or cefr not in VALID_CEFR_LEVELS:
            errors.append(f"invalid cefr_level in payload: {cefr!r}")

    if "target_language" in data:
        lang = data["target_language"]
        if not isinstance(lang, str) or lang not in VALID_LEARNING_LANGUAGES:
            errors.append(f"invalid target_language in payload: {lang!r}")

    if "explanation_language" in data:
        exp_lang = data["explanation_language"]
        if not isinstance(exp_lang, str) or exp_lang not in VALID_EXPLANATION_LANGUAGES:
            errors.append(f"invalid explanation_language in payload: {exp_lang!r}")

    meta = data.get("meta")
    if meta is not None:
        if not isinstance(meta, dict):
            errors.append("meta must be an object when provided")
        else:
            if "cefr_level" in meta and (
                not isinstance(meta["cefr_level"], str)
                or meta["cefr_level"] not in VALID_CEFR_LEVELS
            ):
                errors.append(f"invalid meta.cefr_level: {meta['cefr_level']!r}")
            if "target_language" in meta and (
                not isinstance(meta["target_language"], str)
                or meta["target_language"] not in VALID_LEARNING_LANGUAGES
            ):
                errors.append(
                    f"invalid meta.target_language: {meta['target_language']!r}"
                )
            if "explanation_language" in meta and (
                not isinstance(meta["explanation_language"], str)
                or meta["explanation_language"] not in VALID_EXPLANATION_LANGUAGES
            ):
                errors.append(
                    f"invalid meta.explanation_language: {meta['explanation_language']!r}"
                )
            if "content_type" in meta:
                ctype = meta["content_type"]
                if not isinstance(ctype, str) or ctype not in VALID_CONTENT_TYPES:
                    errors.append(f"invalid meta.content_type: {ctype!r}")
                elif expected_content_type is not None and ctype != expected_content_type:
                    errors.append(
                        f"mismatched meta.content_type {ctype!r}, expected {expected_content_type!r}"
                    )

    return errors


def _default_schema_validator() -> Callable[[Any, Dict[str, Any]], List[str]]:
    from engine.ai.providers.http import validate_json_against_schema
    from engine.ai.schemas import COMMON_SCHEMA

    common_defs = COMMON_SCHEMA.get("$defs")
    return lambda data, schema: validate_json_against_schema(
        data, schema, common_defs=common_defs
    )


def normalize_provider_response(
    raw_content: Any,
    *,
    schema: Optional[Dict[str, Any]] = None,
    content_type: Optional[str] = None,
    expected_target_language: Optional[str] = None,
    expected_explanation_language: Optional[str] = None,
    expected_cefr_level: Optional[str] = None,
    schema_validator: Optional[Callable[[Any, Dict[str, Any]], List[str]]] = None,
    strip_meta: bool = False,
) -> NormalizedResponse:
    """Normalize and validate an AI provider response into a schema-checked JSON dict."""
    expected_errors = validate_expected_metadata(
        target_language=expected_target_language,
        explanation_language=expected_explanation_language,
        cefr_level=expected_cefr_level,
        content_type=content_type,
    )
    if expected_errors:
        return NormalizedResponse(
            ok=False,
            raw_text=raw_content if isinstance(raw_content, str) else None,
            failure=FailureCategory.SCHEMA_VIOLATION,
            errors=expected_errors,
            source_format="invalid",
        )

    parsed, source_format, parse_error = extract_json_value(
        raw_content, allow_non_dict=False
    )
    raw_text = raw_content if isinstance(raw_content, str) else None
    if parse_error is not None or not isinstance(parsed, dict):
        return NormalizedResponse(
            ok=False,
            raw_text=raw_text,
            failure=FailureCategory.INVALID_RESPONSE,
            errors=[parse_error or "response is not a JSON object"],
            source_format=source_format,
        )

    data = dict(parsed)
    meta_errors = validate_payload_metadata(
        data, expected_content_type=content_type
    )
    if meta_errors:
        return NormalizedResponse(
            ok=False,
            data=data,
            raw_text=raw_text,
            failure=FailureCategory.SCHEMA_VIOLATION,
            errors=meta_errors,
            source_format=source_format,
        )

    if schema is not None:
        validator = schema_validator or _default_schema_validator()
        schema_errors = validator(data, schema)
        if schema_errors:
            return NormalizedResponse(
                ok=False,
                data=data,
                raw_text=raw_text,
                failure=FailureCategory.SCHEMA_VIOLATION,
                errors=schema_errors,
                source_format=source_format,
            )

    if strip_meta:
        data.pop("meta", None)

    return NormalizedResponse(
        ok=True,
        data=data,
        raw_text=raw_text,
        failure=None,
        errors=[],
        structured=True,
        source_format=source_format,
    )
