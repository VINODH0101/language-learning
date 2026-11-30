"""Multi-layer validation pipeline orchestrating structural, language, CEFR, and type checks."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .ai_evaluator import AIEvaluatorConfig, AIQualityEvaluator, RouterBackedAIEvaluator
from .cefr import validate_cefr_and_pedagogy
from .content_types import validate_content_type_rules
from .language import validate_language
from .models import (
    VALIDATOR_VERSION,
    AIEvaluationOutcome,
    ValidationCheckResult,
    ValidationIssue,
    ValidationReport,
    ValidationSeverity,
    compute_validation_score,
)
from .structural import validate_structural


class ContentValidator:
    """Multi-layer structural, linguistic, pedagogical, and domain validator."""

    validator_version: str = VALIDATOR_VERSION

    def __init__(
        self,
        *,
        strict_fields: bool = True,
        ai_evaluator: Optional[AIQualityEvaluator] = None,
        enable_ai_evaluator: Optional[bool] = None,
    ) -> None:
        self.strict_fields = strict_fields
        if ai_evaluator is not None:
            self.ai_evaluator: Optional[AIQualityEvaluator] = ai_evaluator
        else:
            config = AIEvaluatorConfig.from_env()
            if enable_ai_evaluator is not None:
                config = config.model_copy(update={"enabled": enable_ai_evaluator})
            self.ai_evaluator = (
                RouterBackedAIEvaluator(config=config) if config.enabled else None
            )

    def validate(
        self,
        content_type: str,
        content: Any,
        *,
        context: Optional[Dict[str, Any]] = None,
    ) -> ValidationReport:
        all_issues: List[ValidationIssue] = []
        checks: Dict[str, ValidationCheckResult] = {}

        # Layer A: Structural schema, bounds, strictness, and reference checks.
        struct_issues, struct_check = validate_structural(
            content_type, content, strict_fields=self.strict_fields
        )
        all_issues.extend(struct_issues)
        checks[struct_check.name] = struct_check

        meta = content.get("meta") if isinstance(content, dict) and isinstance(content.get("meta"), dict) else {}
        target_lang = str(meta.get("target_language") or "")
        exp_lang = str(meta.get("explanation_language") or "")
        cefr_level = str(meta.get("cefr_level") or "")

        # Only run higher-level semantic layers when root dict & meta object exist.
        if isinstance(content, dict) and isinstance(content.get("meta"), dict):
            # Layer B: Target vs explanation language & mixing checks.
            lang_issues, lang_check = validate_language(content_type, content)
            all_issues.extend(lang_issues)
            checks[lang_check.name] = lang_check

            # Layer C: Explainable CEFR & pedagogy checks.
            cefr_issues, cefr_check = validate_cefr_and_pedagogy(content_type, content)
            all_issues.extend(cefr_issues)
            checks[cefr_check.name] = cefr_check

            # Layer D: Content-type-specific domain rules.
            type_issues, type_check = validate_content_type_rules(
                content_type, content, context=context
            )
            all_issues.extend(type_issues)
            checks[type_check.name] = type_check

        deterministic_passed = not any(
            i.severity == ValidationSeverity.ERROR for i in all_issues
        )

        # Optional Phase 4 AI-assisted quality evaluator (never overrides hard failures).
        ai_outcome: Optional[AIEvaluationOutcome] = None
        if self.ai_evaluator is not None and isinstance(content, dict) and isinstance(content.get("meta"), dict):
            ai_outcome, ai_issues, ai_check = self.ai_evaluator.evaluate(
                content_type,
                content,
                deterministic_passed=deterministic_passed,
            )
            all_issues.extend(ai_issues)
            checks[ai_check.name] = ai_check

        errors = [
            i.message
            for i in all_issues
            if i.severity == ValidationSeverity.ERROR
        ]
        warnings = [
            i.message
            for i in all_issues
            if i.severity == ValidationSeverity.WARNING
        ]
        info = [
            i.message
            for i in all_issues
            if i.severity == ValidationSeverity.INFO
        ]

        passed = len(errors) == 0 and deterministic_passed
        score = compute_validation_score(all_issues, passed)

        return ValidationReport(
            passed=passed,
            score=score,
            errors=errors,
            warnings=warnings,
            info=info,
            issues=all_issues,
            checks=checks,
            validator_version=self.validator_version,
            content_type=content_type,
            target_language=target_lang,
            explanation_language=exp_lang,
            cefr_level=cefr_level,
            ai_evaluation=ai_outcome,
        )
