"""Content validation: multi-layer structural, language, CEFR, and domain checks.

Runs after provider/fallback output and before draft storage, as well as during
admin editing/re-validation. A hard validation failure keeps content from entering
the queue as valid or being published.
"""

from .validators import (
    AI_EVALUATION_RESPONSE_SCHEMA,
    DEFAULT_EVALUATOR_MAX_RETRIES,
    DEFAULT_EVALUATOR_MAX_TOKENS,
    DEFAULT_EVALUATOR_TIMEOUT_SECONDS,
    VALIDATOR_VERSION,
    AIEvaluationOutcome,
    AIEvaluatorConfig,
    AIQualityEvaluator,
    ContentValidator,
    LanguageDetectionProfile,
    RouterBackedAIEvaluator,
    ValidationCheckResult,
    ValidationIssue,
    ValidationReport,
    ValidationSeverity,
    compute_validation_score,
    detect_language_profile,
    validate_cefr_and_pedagogy,
    validate_content_type_rules,
    validate_language,
    validate_structural,
)

__all__ = [
    "AI_EVALUATION_RESPONSE_SCHEMA",
    "DEFAULT_EVALUATOR_MAX_RETRIES",
    "DEFAULT_EVALUATOR_MAX_TOKENS",
    "DEFAULT_EVALUATOR_TIMEOUT_SECONDS",
    "VALIDATOR_VERSION",
    "AIEvaluationOutcome",
    "AIEvaluatorConfig",
    "AIQualityEvaluator",
    "ContentValidator",
    "LanguageDetectionProfile",
    "RouterBackedAIEvaluator",
    "ValidationCheckResult",
    "ValidationIssue",
    "ValidationReport",
    "ValidationSeverity",
    "compute_validation_score",
    "detect_language_profile",
    "validate_cefr_and_pedagogy",
    "validate_content_type_rules",
    "validate_language",
    "validate_structural",
]
