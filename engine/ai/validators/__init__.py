"""Modular multi-layer AI content validation package."""

from .ai_evaluator import (
    AI_EVALUATION_RESPONSE_SCHEMA,
    DEFAULT_EVALUATOR_MAX_RETRIES,
    DEFAULT_EVALUATOR_MAX_TOKENS,
    DEFAULT_EVALUATOR_TIMEOUT_SECONDS,
    AIEvaluatorConfig,
    AIQualityEvaluator,
    RouterBackedAIEvaluator,
)
from .cefr import validate_cefr_and_pedagogy
from .content_types import validate_content_type_rules
from .language import LanguageDetectionProfile, detect_language_profile, validate_language
from .models import (
    VALIDATOR_VERSION,
    AIEvaluationOutcome,
    ValidationCheckResult,
    ValidationIssue,
    ValidationReport,
    ValidationSeverity,
    compute_validation_score,
)
from .pipeline import ContentValidator
from .structural import validate_structural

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
