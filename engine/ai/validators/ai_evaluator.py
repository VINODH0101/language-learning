"""Phase 4: Optional, bounded, separate AI-assisted subjective quality evaluator."""

from __future__ import annotations

import json
import os
import re
import uuid
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Tuple

from pydantic import BaseModel

from ..config import (
    DEFAULT_PROVIDER_MODELS,
    ProviderQuotaConfig,
    normalize_and_validate_model_name,
)
from ..content_types import (
    ContentType,
    GenerationContext,
    GenerationTask,
    LanguageContext,
    TaskType,
)
from ..normalization import extract_json_value
from ..provider import (
    AIProvider,
    FailureCategory,
    GenerationRequest,
    GenerationResult,
    ProviderUsage,
)
from engine.models.enums import ExplanationLanguage, Language

if TYPE_CHECKING:
    from ..usage_store import ProviderUsageStore, UsageReservation
from .models import (
    AIEvaluationOutcome,
    ValidationCheckResult,
    ValidationIssue,
    ValidationSeverity,
)

DEFAULT_EVALUATOR_TIMEOUT_SECONDS = 8.0
DEFAULT_EVALUATOR_MAX_RETRIES = 1
DEFAULT_EVALUATOR_MAX_TOKENS = 512

AI_EVALUATION_RESPONSE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "required": [
        "naturalness_score",
        "clarity_score",
        "cefr_appropriateness_score",
        "pedagogical_usefulness_score",
        "overall_notes",
    ],
    "properties": {
        "naturalness_score": {"type": "number"},
        "clarity_score": {"type": "number"},
        "cefr_appropriateness_score": {"type": "number"},
        "pedagogical_usefulness_score": {"type": "number"},
        "cultural_sensitivity_notes": {"type": "array", "items": {"type": "string"}},
        "factual_uncertainty_flags": {"type": "array", "items": {"type": "string"}},
        "overall_notes": {"type": "string"},
    },
}


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


class AIEvaluatorConfig(BaseModel):
    """Separate runtime configuration for optional subjective quality evaluation."""

    enabled: bool = False
    provider_id: Optional[str] = None
    model_id: Optional[str] = None
    timeout_seconds: float = DEFAULT_EVALUATOR_TIMEOUT_SECONDS
    max_retries: int = DEFAULT_EVALUATOR_MAX_RETRIES
    max_tokens: int = DEFAULT_EVALUATOR_MAX_TOKENS

    @classmethod
    def from_env(cls) -> "AIEvaluatorConfig":
        enabled = _env_bool("AI_QUALITY_EVALUATOR_ENABLED", False)

        raw_provider = (os.getenv("AI_EVALUATOR_PROVIDER") or "").strip().lower()
        provider_id: Optional[str] = raw_provider or None
        if provider_id is not None and provider_id not in DEFAULT_PROVIDER_MODELS:
            raise ValueError(
                f"Invalid AI_EVALUATOR_PROVIDER {raw_provider!r}: expected one of "
                f"{sorted(DEFAULT_PROVIDER_MODELS)}."
            )

        raw_model = os.getenv("AI_EVALUATOR_MODEL")
        model_id: Optional[str] = None
        if raw_model is not None and raw_model.strip():
            model_id = normalize_and_validate_model_name(
                provider_id or "gemini", raw_model, default_override="eval-model"
            )

        raw_timeout = os.getenv("AI_EVALUATOR_TIMEOUT_SECONDS")
        timeout_seconds = DEFAULT_EVALUATOR_TIMEOUT_SECONDS
        if raw_timeout is not None and raw_timeout.strip():
            try:
                timeout_seconds = float(raw_timeout.strip())
            except ValueError as exc:
                raise ValueError(
                    f"Invalid AI_EVALUATOR_TIMEOUT_SECONDS {raw_timeout!r}: must be a number."
                ) from exc
            if not (0.1 <= timeout_seconds <= 60.0):
                raise ValueError(
                    "Invalid AI_EVALUATOR_TIMEOUT_SECONDS: must be between 0.1 and 60.0 seconds."
                )

        raw_retries = os.getenv("AI_EVALUATOR_MAX_RETRIES")
        max_retries = DEFAULT_EVALUATOR_MAX_RETRIES
        if raw_retries is not None and raw_retries.strip():
            if not re.fullmatch(r"\d+", raw_retries.strip()):
                raise ValueError(
                    f"Invalid AI_EVALUATOR_MAX_RETRIES {raw_retries!r}: must be a non-negative integer."
                )
            max_retries = int(raw_retries.strip())
            if max_retries > 3:
                raise ValueError("Invalid AI_EVALUATOR_MAX_RETRIES: cannot exceed 3.")

        raw_max_tokens = os.getenv("AI_EVALUATOR_MAX_TOKENS")
        max_tokens = DEFAULT_EVALUATOR_MAX_TOKENS
        if raw_max_tokens is not None and raw_max_tokens.strip():
            if not re.fullmatch(r"\d+", raw_max_tokens.strip()):
                raise ValueError(
                    f"Invalid AI_EVALUATOR_MAX_TOKENS {raw_max_tokens!r}: must be a positive integer."
                )
            max_tokens = int(raw_max_tokens.strip())
            if not (64 <= max_tokens <= 2048):
                raise ValueError("Invalid AI_EVALUATOR_MAX_TOKENS: must be between 64 and 2048.")

        return cls(
            enabled=enabled,
            provider_id=provider_id,
            model_id=model_id,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            max_tokens=max_tokens,
        )


def _resolve_configured_evaluator_provider(
    config: AIEvaluatorConfig,
) -> Optional[AIProvider]:
    from ..providers import DeepSeekProvider, GeminiProvider, GroqProvider

    registry = {
        "gemini": GeminiProvider,
        "groq": GroqProvider,
        "deepseek": DeepSeekProvider,
    }
    candidates = [config.provider_id] if config.provider_id else ["gemini", "groq", "deepseek"]
    for pid in candidates:
        cls = registry.get(pid)
        if cls is None:
            continue
        model = config.model_id or DEFAULT_PROVIDER_MODELS[pid]
        inst = cls(model=model)
        if inst.is_configured:
            return inst
    return None


def _bounded_score(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number between 0 and 10")
    score = float(value)
    if not (0.0 <= score <= 10.0):
        raise ValueError(f"{name} ({score}) must be between 0 and 10")
    return round(score, 2)


def _parse_ai_eval_payload(raw_content: Any) -> Dict[str, Any]:
    parsed, _, err = extract_json_value(raw_content, allow_non_dict=False)
    if err is not None or not isinstance(parsed, dict):
        raise ValueError(err or "AI evaluation output is not a JSON object")

    return {
        "naturalness_score": _bounded_score(parsed.get("naturalness_score"), "naturalness_score"),
        "clarity_score": _bounded_score(parsed.get("clarity_score"), "clarity_score"),
        "cefr_appropriateness_score": _bounded_score(
            parsed.get("cefr_appropriateness_score"), "cefr_appropriateness_score"
        ),
        "pedagogical_usefulness_score": _bounded_score(
            parsed.get("pedagogical_usefulness_score"), "pedagogical_usefulness_score"
        ),
        "cultural_sensitivity_notes": [
            str(item).strip()
            for item in (parsed.get("cultural_sensitivity_notes") or [])
            if str(item).strip()
        ],
        "factual_uncertainty_flags": [
            str(item).strip()
            for item in (parsed.get("factual_uncertainty_flags") or [])
            if str(item).strip()
        ],
        "overall_notes": str(parsed.get("overall_notes") or "").strip(),
    }


def _build_eval_prompt(content_type: str, content: Dict[str, Any]) -> str:
    meta = content.get("meta") or {}
    excerpt = json.dumps(content, ensure_ascii=False)[:3000]
    return (
        "You are a pedagogical quality evaluator for Lexilume (en/pt/es only).\n"
        f"Content type: {content_type}\n"
        f"Target language: {meta.get('target_language')}\n"
        f"Explanation language: {meta.get('explanation_language')}\n"
        f"Requested CEFR level: {meta.get('cefr_level')}\n"
        "Evaluate naturalness, clarity, CEFR appropriateness, pedagogical usefulness (0-10), "
        "plus cultural sensitivity notes and factual uncertainty flags.\n"
        "Respond strictly with JSON matching AI_EVALUATION_RESPONSE_SCHEMA.\n"
        f"Draft:\n{excerpt}"
    )


class AIQualityEvaluator(ABC):
    """Interface for optional subjective quality evaluators."""

    @abstractmethod
    def evaluate(
        self,
        content_type: str,
        content: Dict[str, Any],
        *,
        deterministic_passed: bool,
    ) -> Tuple[AIEvaluationOutcome, List[ValidationIssue], ValidationCheckResult]:
        """Evaluate subjective pedagogical quality without overriding hard failures."""


class RouterBackedAIEvaluator(AIQualityEvaluator):
    """Bounded provider-backed AI quality evaluator with strict recursion & failure guards."""

    def __init__(
        self,
        config: Optional[AIEvaluatorConfig] = None,
        provider: Optional[AIProvider] = None,
        usage_store: Optional[ProviderUsageStore] = None,
        quota_config: Optional[ProviderQuotaConfig] = None,
        on_usage: Optional[Callable[[ProviderUsage], Any]] = None,
    ) -> None:
        self.config = config or AIEvaluatorConfig.from_env()
        self._explicit_provider = provider
        self.usage_store = usage_store
        self.quota_config = quota_config
        self.on_usage = on_usage
        self._in_progress = False

    def evaluate(
        self,
        content_type: str,
        content: Dict[str, Any],
        *,
        deterministic_passed: bool,
    ) -> Tuple[AIEvaluationOutcome, List[ValidationIssue], ValidationCheckResult]:
        if not self.config.enabled:
            outcome = AIEvaluationOutcome(enabled=False, status="disabled")
            return outcome, [], ValidationCheckResult(
                name="ai_evaluation",
                passed=True,
                summary="Optional AI quality evaluator is disabled.",
            )

        if self._in_progress:
            outcome = AIEvaluationOutcome(
                enabled=True,
                status="skipped_recursive",
                error="Recursive evaluator invocation blocked.",
            )
            return outcome, [], ValidationCheckResult(
                name="ai_evaluation",
                passed=True,
                summary="Recursive AI evaluation call blocked cleanly.",
            )

        if not deterministic_passed:
            outcome = AIEvaluationOutcome(
                enabled=True,
                status="skipped_hard_failure",
                overall_notes="Skipped AI evaluation because deterministic validation failed.",
            )
            return outcome, [], ValidationCheckResult(
                name="ai_evaluation",
                passed=True,
                summary="AI evaluation skipped due to deterministic hard failure.",
            )

        provider = self._explicit_provider or _resolve_configured_evaluator_provider(self.config)
        if provider is None:
            outcome = AIEvaluationOutcome(
                enabled=True,
                status="failed",
                error="No configured AI provider available for evaluation.",
            )
            return outcome, [], ValidationCheckResult(
                name="ai_evaluation",
                passed=True,
                summary="AI evaluation skipped: no configured provider.",
            )

        meta = content.get("meta") or {}
        model_id = self.config.model_id or getattr(
            provider, "model", DEFAULT_PROVIDER_MODELS.get(provider.provider_id, "eval")
        )
        eval_nonce = uuid.uuid4().hex[:12]
        task = GenerationTask(
            idempotency_key=f"eval-{content_type}-{meta.get('target_language', 'pt')}-{meta.get('cefr_level', 'B1')}-{eval_nonce}",
            task_type=TaskType.VALIDATE,
            context=GenerationContext(
                content_type=ContentType(content_type),
                language=LanguageContext(
                    target_language=Language(str(meta.get("target_language", "pt"))),
                    explanation_language=ExplanationLanguage(
                        str(meta.get("explanation_language", "en"))
                    ),
                ),
                cefr_level=str(meta.get("cefr_level", "B1")),
                topic=str(meta.get("title", "")),
            ),
            schema_name="ai_evaluation",
            max_attempts=self.config.max_retries + 1,
        )
        request = GenerationRequest(
            task=task,
            prompt=_build_eval_prompt(content_type, content),
            response_schema=AI_EVALUATION_RESPONSE_SCHEMA,
            temperature=0.1,
            max_tokens=self.config.max_tokens,
        )

        self._in_progress = True
        last_error = "evaluation failed"
        total_prompt = 0
        total_completion = 0
        usage_store_error_cls: type[Exception] = Exception
        quota_cfg: Optional[ProviderQuotaConfig] = None
        if self.usage_store is not None:
            from ..usage_store import UsageStoreError

            usage_store_error_cls = UsageStoreError
            quota_cfg = self.quota_config or ProviderQuotaConfig.from_env()
        try:
            for attempt in range(self.config.max_retries + 1):
                reservation: Optional[UsageReservation] = None
                if self.usage_store is not None and quota_cfg is not None:
                    try:
                        res_outcome = self.usage_store.reserve_budget(
                            provider_id=provider.provider_id,
                            model_id=model_id,
                            estimated_tokens=self.config.max_tokens + 256,
                            provider_token_budget=quota_cfg.token_budget_for(provider.provider_id),
                            global_token_budget=quota_cfg.global_daily_token_budget,
                            provider_request_limit=quota_cfg.request_limit_for(provider.provider_id),
                            ttl_seconds=int(max(10, self.config.timeout_seconds * 2)),
                            event_key=f"eval:{task.idempotency_key}:{attempt}",
                        )
                        if not res_outcome.allowed:
                            outcome = AIEvaluationOutcome(
                                enabled=True,
                                status="failed",
                                provider_id=provider.provider_id,
                                model_id=model_id,
                                error=res_outcome.reason or "Evaluation budget exhausted.",
                            )
                            return outcome, [], ValidationCheckResult(
                                name="ai_evaluation",
                                passed=True,
                                summary="AI evaluation skipped: budget exhausted.",
                            )
                        reservation = res_outcome.reservation
                    except usage_store_error_cls as exc:
                        outcome = AIEvaluationOutcome(
                            enabled=True,
                            status="failed",
                            error=f"Evaluation usage store error: {exc}",
                        )
                        return outcome, [], ValidationCheckResult(
                            name="ai_evaluation",
                            passed=True,
                            summary="AI evaluation unavailable due to usage persistence error.",
                        )

                result = self._invoke_with_timeout(provider, request)
                if result.usage is not None:
                    total_prompt += result.usage.prompt_tokens
                    total_completion += result.usage.completion_tokens

                parsed_eval: Optional[Dict[str, Any]] = None
                if result.failure is None:
                    try:
                        parsed_eval = _parse_ai_eval_payload(result.content)
                    except ValueError as exc:
                        last_error = str(exc)
                        result = result.model_copy(
                            update={
                                "failure": FailureCategory.SCHEMA_VIOLATION,
                                "error": last_error,
                            }
                        )
                else:
                    last_error = result.error or result.failure.value

                usage_rec = (
                    result.usage.model_copy(
                        update={
                            "prompt_version": "eval-1.0.0",
                            "status": "success" if result.failure is None else "failed",
                            "failure_category": result.failure,
                        }
                    )
                    if result.usage is not None
                    else ProviderUsage(
                        provider_id=provider.provider_id,
                        model_id=model_id,
                        prompt_version="eval-1.0.0",
                        status="success" if result.failure is None else "failed",
                        failure_category=result.failure,
                    )
                )

                if reservation is not None and self.usage_store is not None:
                    try:
                        self.usage_store.reconcile_usage(
                            reservation=reservation,
                            usage=usage_rec,
                            event_key=f"eval:{task.idempotency_key}:{attempt}",
                        )
                    except usage_store_error_cls:
                        pass

                if self.on_usage is not None:
                    self.on_usage(usage_rec)

                if parsed_eval is not None:
                    agg_usage = usage_rec.model_copy(
                        update={
                            "prompt_tokens": total_prompt or usage_rec.prompt_tokens,
                            "completion_tokens": total_completion or usage_rec.completion_tokens,
                        }
                    )
                    outcome = AIEvaluationOutcome(
                        enabled=True,
                        status="completed",
                        provider_id=provider.provider_id,
                        model_id=model_id,
                        usage=agg_usage,
                        **parsed_eval,
                    )
                    eval_issues = _issues_from_ai_outcome(outcome)
                    return outcome, eval_issues, ValidationCheckResult(
                        name="ai_evaluation",
                        passed=True,
                        warning_count=sum(
                            1 for i in eval_issues if i.severity == ValidationSeverity.WARNING
                        ),
                        info_count=sum(
                            1 for i in eval_issues if i.severity == ValidationSeverity.INFO
                        ),
                        summary="Optional AI quality evaluation completed.",
                        metrics={
                            "naturalness": outcome.naturalness_score,
                            "clarity": outcome.clarity_score,
                            "cefr_appropriateness": outcome.cefr_appropriateness_score,
                            "pedagogical_usefulness": outcome.pedagogical_usefulness_score,
                        },
                    )

            status_label = "timeout" if "timed out" in last_error.lower() else "failed"
            outcome = AIEvaluationOutcome(
                enabled=True,
                status=status_label,
                provider_id=provider.provider_id,
                model_id=model_id,
                error=last_error,
            )
            info_issue = ValidationIssue(
                location="ai_evaluation",
                severity=ValidationSeverity.INFO,
                rule="ai_evaluation.unavailable",
                message=f"Optional AI quality evaluation did not complete: {last_error}",
                suggestion="Review subjective quality manually in the Admin moderation queue.",
                layer="ai_evaluation",
            )
            return outcome, [info_issue], ValidationCheckResult(
                name="ai_evaluation",
                passed=True,
                info_count=1,
                summary=f"Optional AI evaluation {status_label}: {last_error}",
            )
        finally:
            self._in_progress = False

    def _invoke_with_timeout(
        self, provider: AIProvider, request: GenerationRequest
    ) -> GenerationResult:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(
                provider.generate_structured,
                request,
                AI_EVALUATION_RESPONSE_SCHEMA,
            )
            try:
                return future.result(timeout=self.config.timeout_seconds)
            except FutureTimeoutError:
                return GenerationResult(
                    provider_id=provider.provider_id,
                    model_id=self.config.model_id or "eval",
                    content=None,
                    failure=FailureCategory.TIMEOUT,
                    error=f"AI evaluator timed out after {self.config.timeout_seconds:.1f}s",
                )
            except Exception as exc:
                return GenerationResult(
                    provider_id=provider.provider_id,
                    model_id=self.config.model_id or "eval",
                    content=None,
                    failure=FailureCategory.UNKNOWN,
                    error=f"AI evaluator provider call failed: {exc}",
                )


def _issues_from_ai_outcome(outcome: AIEvaluationOutcome) -> List[ValidationIssue]:
    issues: List[ValidationIssue] = []
    for note in outcome.cultural_sensitivity_notes:
        issues.append(
            ValidationIssue(
                location="cultural_sensitivity",
                severity=ValidationSeverity.WARNING,
                rule="ai_evaluation.cultural_sensitivity",
                message=note,
                suggestion="Review cultural framing prior to approval.",
                layer="ai_evaluation",
            )
        )
    for flag in outcome.factual_uncertainty_flags:
        issues.append(
            ValidationIssue(
                location="factual_claims",
                severity=ValidationSeverity.WARNING,
                rule="ai_evaluation.factual_uncertainty",
                message=flag,
                suggestion="Verify cited facts or add authoritative references.",
                layer="ai_evaluation",
            )
        )
    low_dimensions = []
    for label, score in (
        ("naturalness", outcome.naturalness_score),
        ("clarity", outcome.clarity_score),
        ("cefr_appropriateness", outcome.cefr_appropriateness_score),
        ("pedagogical_usefulness", outcome.pedagogical_usefulness_score),
    ):
        if score is not None and score < 5.0:
            low_dimensions.append(f"{label}={score}")
    if low_dimensions:
        issues.append(
            ValidationIssue(
                location="content",
                severity=ValidationSeverity.WARNING,
                rule="ai_evaluation.low_subjective_score",
                message=f"AI evaluator rated subjective quality low: {', '.join(low_dimensions)}.",
                suggestion=outcome.overall_notes or "Consider revising before approval.",
                layer="ai_evaluation",
            )
        )
    elif outcome.overall_notes:
        issues.append(
            ValidationIssue(
                location="content",
                severity=ValidationSeverity.INFO,
                rule="ai_evaluation.notes",
                message=outcome.overall_notes,
                layer="ai_evaluation",
            )
        )
    return issues
