"""
Content generation engine (Phase 4).

Orchestrates: prompt assembly -> provider generation (with deterministic
fallback) -> enrichment -> validation -> deduplication -> draft storage.
Output is a *draft*; it is never auto-published.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from .content_types import ContentType, GenerationTask
from .dedupe import DuplicateDetector
from .enrichment import enrich, _extract_text
from .fallback import DeterministicContentFallback
from .normalization import (
    extract_task_metadata,
    normalize_provider_response,
    validate_expected_metadata,
)
from .prompts import body_schema, build_prompt
from .provider import FailureCategory, ProviderRouter, ProviderUsage
from .validation import ContentValidator, ValidationReport


class ContentDraft(BaseModel):
    """A validated, enriched, non-published draft ready for storage/review."""

    idempotency_key: str
    content_type: str
    target_language: str
    explanation_language: str
    cefr_level: str
    title: str
    summary: str
    content: Dict[str, Any]
    validation: ValidationReport
    provider: str
    model: Optional[str] = None
    status: str = "draft"


class GenerationOutcome(BaseModel):
    success: bool
    draft: Optional[ContentDraft] = None
    failure: Optional[FailureCategory] = None
    validation: Optional[ValidationReport] = None
    attempted_providers: List[str] = Field(default_factory=list)
    used_fallback: bool = False
    duplicate: bool = False
    usage: Optional[ProviderUsage] = None
    provider_usages: List[ProviderUsage] = Field(default_factory=list)
    failure_details: Dict[str, str] = Field(default_factory=dict)


def _derive_title(content_type: str, body: Dict[str, Any], topic: str) -> str:
    if content_type == "vocabulary" and body.get("lemma"):
        return str(body["lemma"])
    if content_type == "grammar" and body.get("grammar_topic"):
        return str(body["grammar_topic"])
    if content_type == "conversation" and body.get("scenario"):
        return str(body["scenario"])
    if content_type == "practice" and body.get("skill"):
        return f"{body['skill']} practice"
    return topic or f"{content_type.replace('_', ' ').title()}"


class ContentGenerationEngine:
    """Centralized generation for all eight content types."""

    def __init__(
        self,
        router: Optional[ProviderRouter] = None,
        dedupe: Optional[DuplicateDetector] = None,
        validator: Optional[ContentValidator] = None,
        fallback: Optional[DeterministicContentFallback] = None,
        allow_fallback_on_budget_exhausted: Optional[bool] = None,
    ) -> None:
        self.router = router
        self.dedupe = dedupe
        self.validator = validator or ContentValidator()
        self.fallback = fallback or DeterministicContentFallback()
        if allow_fallback_on_budget_exhausted is not None:
            self.allow_fallback_on_budget_exhausted = allow_fallback_on_budget_exhausted
        else:
            self.allow_fallback_on_budget_exhausted = bool(
                getattr(router, "allow_fallback_on_budget_exhausted", False)
            )

    def generate(self, task: GenerationTask) -> GenerationOutcome:
        ctx = task.context
        content_type, target_lang, explanation_lang, cefr_level = extract_task_metadata(
            task
        )
        topic = ctx.topic or ""

        expected_errors = validate_expected_metadata(
            target_language=target_lang,
            explanation_language=explanation_lang,
            cefr_level=cefr_level,
            content_type=content_type,
        )
        if expected_errors:
            return GenerationOutcome(
                success=False,
                failure=FailureCategory.SCHEMA_VIOLATION,
                validation=ValidationReport(passed=False, errors=expected_errors),
                attempted_providers=[],
                used_fallback=False,
                failure_details={
                    "validation": f"{FailureCategory.SCHEMA_VIOLATION.value}: {'; '.join(expected_errors)}"
                },
            )

        body: Optional[Dict[str, Any]] = None
        provider = "deterministic"
        model: Optional[str] = None
        attempted: List[str] = []
        used_fallback = False
        usage: Optional[ProviderUsage] = None
        provider_usages: List[ProviderUsage] = []
        failure_details: Dict[str, str] = {}

        if self.router is not None:
            schema = body_schema(content_type)
            prompt = build_prompt(
                content_type,
                target_lang,
                explanation_lang,
                cefr_level,
                topic,
            )
            result, attempted = self.router.generate_with_fallback(
                task, prompt, schema
            )
            router_attempts = getattr(self.router, "last_attempts", None)
            if isinstance(router_attempts, list):
                provider_usages = [
                    attempt.usage
                    for attempt in router_attempts
                    if getattr(attempt, "usage", None) is not None
                ]
            router_failures = getattr(self.router, "last_failure_details", None)
            if isinstance(router_failures, dict):
                failure_details.update(router_failures)

            if result is not None:
                usage = result.usage
                if result.usage is not None and not provider_usages:
                    provider_usages.append(result.usage)

                if result.failure is None:
                    normalized = normalize_provider_response(
                        result.content,
                        schema=schema,
                        content_type=content_type,
                        expected_target_language=target_lang,
                        expected_explanation_language=explanation_lang,
                        expected_cefr_level=cefr_level,
                        strip_meta=True,
                    )
                    if normalized.ok and normalized.data is not None:
                        body = normalized.data
                        provider = result.provider_id
                        model = result.model_id
                    else:
                        failure_cat = (
                            normalized.failure or FailureCategory.SCHEMA_VIOLATION
                        )
                        detail = "; ".join(normalized.errors)
                        failure_details[result.provider_id] = (
                            f"{failure_cat.value}: {detail}"
                            if detail
                            else failure_cat.value
                        )
                        if usage is not None:
                            usage = usage.model_copy(
                                update={
                                    "status": "failed",
                                    "failure_category": failure_cat,
                                }
                            )
                            provider_usages = [
                                usage if item is result.usage else item
                                for item in provider_usages
                            ]
                elif result.provider_id not in failure_details:
                    failure_details[result.provider_id] = (
                        f"{result.failure.value}: {result.error}"
                        if result.error
                        else result.failure.value
                    )

                if (
                    result.failure
                    in (
                        FailureCategory.BUDGET_EXHAUSTED,
                        FailureCategory.USAGE_UNAVAILABLE,
                    )
                    and not self.allow_fallback_on_budget_exhausted
                ):
                    return GenerationOutcome(
                        success=False,
                        failure=result.failure,
                        attempted_providers=attempted,
                        used_fallback=False,
                        usage=usage,
                        provider_usages=provider_usages,
                        failure_details=failure_details,
                    )

        if body is None:
            body = self._build_fallback(content_type, topic, ctx)
            used_fallback = True

        content, report = self._build_content(task, body)

        # Provider output failed validation: retry deterministically so the
        # learner platform remains usable and no invalid content is published.
        if not report.passed and not used_fallback:
            failure_details[provider] = (
                f"{FailureCategory.SCHEMA_VIOLATION.value}: {'; '.join(report.errors)}"
            )
            if usage is not None:
                failed_usage = usage.model_copy(
                    update={
                        "status": "failed",
                        "failure_category": FailureCategory.SCHEMA_VIOLATION,
                    }
                )
                provider_usages = [
                    failed_usage if item is usage else item for item in provider_usages
                ]
                usage = failed_usage
            body = self._build_fallback(content_type, topic, ctx)
            used_fallback = True
            provider = "deterministic"
            model = None
            content, report = self._build_content(task, body)

        if not report.passed:
            return GenerationOutcome(
                success=False,
                failure=FailureCategory.SCHEMA_VIOLATION,
                validation=report,
                attempted_providers=attempted,
                used_fallback=used_fallback,
                usage=usage,
                provider_usages=provider_usages,
                failure_details=failure_details,
            )

        if self.dedupe is not None and self.dedupe.is_duplicate(content_type, content):
            return GenerationOutcome(
                success=False,
                duplicate=True,
                attempted_providers=attempted,
                used_fallback=used_fallback,
                usage=usage,
                provider_usages=provider_usages,
                failure_details=failure_details,
            )

        if self.dedupe is not None:
            self.dedupe.register(content_type, content)

        meta = content["meta"]
        draft = ContentDraft(
            idempotency_key=task.idempotency_key,
            content_type=content_type,
            target_language=meta["target_language"],
            explanation_language=meta["explanation_language"],
            cefr_level=meta["cefr_level"],
            title=meta["title"],
            summary=meta["summary"],
            content=content,
            validation=report,
            provider=provider,
            model=model,
            status="draft",
        )

        return GenerationOutcome(
            success=True,
            draft=draft,
            attempted_providers=attempted,
            used_fallback=used_fallback,
            usage=usage,
            provider_usages=provider_usages,
            failure_details=failure_details,
        )

    def _build_fallback(self, content_type: str, topic: str, ctx: Any) -> Dict[str, Any]:
        try:
            return self.fallback.build(
                content_type,
                topic,
                target_language=ctx.language.target_language.value,
                explanation_language=ctx.language.explanation_language.value,
                cefr_level=ctx.cefr_level,
            )
        except TypeError:
            return self.fallback.build(content_type, topic)

    def _build_content(
        self, task: GenerationTask, body: Dict[str, Any]
    ) -> tuple[Dict[str, Any], ValidationReport]:
        ctx = task.context
        content_type, target, explanation, cefr = extract_task_metadata(task)
        sanitized_body = dict(body)
        sanitized_body.pop("meta", None)

        meta: Dict[str, Any] = {
            "content_type": content_type,
            "target_language": target,
            "explanation_language": explanation,
            "cefr_level": cefr,
            "title": _derive_title(content_type, sanitized_body, ctx.topic or ""),
            "summary": " ".join(_extract_text(sanitized_body, content_type).split())[:140],
        }
        content = {"meta": meta, **sanitized_body}
        content = enrich(content_type, content)
        report = self.validator.validate(content_type, content)
        return content, report
