"""Structured validation models for the multi-layer AI content validator."""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, model_validator

from ..provider import ProviderUsage

VALIDATOR_VERSION = "2.0.0"


class ValidationSeverity(str, Enum):
    """Severity levels separating blocking failures from advisory feedback."""

    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class ValidationIssue(BaseModel):
    """Single actionable finding produced by any validation layer."""

    location: str
    field: Optional[str] = None
    severity: ValidationSeverity
    rule: str
    message: str
    suggestion: Optional[str] = None
    layer: str = "structural"

    @model_validator(mode="after")
    def _sync_field(self) -> "ValidationIssue":
        if not self.field:
            self.field = self.location
        if not self.location:
            self.location = self.field or "content"
        return self

    def format_summary(self) -> str:
        prefix = f"[{self.location}] " if self.location else ""
        return f"{prefix}{self.message} ({self.rule})"


class ValidationCheckResult(BaseModel):
    """Per-layer execution summary inside a ValidationReport."""

    name: str
    passed: bool = True
    error_count: int = 0
    warning_count: int = 0
    info_count: int = 0
    summary: str = ""
    metrics: Dict[str, Any] = Field(default_factory=dict)


class AIEvaluationOutcome(BaseModel):
    """Result returned by the optional subjective AI quality evaluator."""

    enabled: bool = False
    status: str = "disabled"
    provider_id: Optional[str] = None
    model_id: Optional[str] = None
    naturalness_score: Optional[float] = None
    clarity_score: Optional[float] = None
    cefr_appropriateness_score: Optional[float] = None
    pedagogical_usefulness_score: Optional[float] = None
    cultural_sensitivity_notes: List[str] = Field(default_factory=list)
    factual_uncertainty_flags: List[str] = Field(default_factory=list)
    overall_notes: Optional[str] = None
    usage: Optional[ProviderUsage] = None
    error: Optional[str] = None


def compute_validation_score(issues: List[ValidationIssue], passed: bool) -> float:
    """Compute a transparent heuristic quality score (0..100).

    Hard failures strictly cap the score below 50.0 so no score can disguise a
    blocked draft.
    """
    errors = sum(1 for item in issues if item.severity == ValidationSeverity.ERROR)
    warnings = sum(1 for item in issues if item.severity == ValidationSeverity.WARNING)
    infos = sum(1 for item in issues if item.severity == ValidationSeverity.INFO)

    raw = 100.0 - (errors * 30.0) - (warnings * 8.0) - (infos * 1.0)
    bounded = max(0.0, min(100.0, raw))
    if not passed or errors > 0:
        bounded = min(bounded, 45.0)
    return round(bounded, 1)


class ValidationReport(BaseModel):
    """Unified multi-layer validation outcome compatible with legacy consumers."""

    passed: bool
    score: Optional[float] = None
    errors: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    info: List[str] = Field(default_factory=list)
    issues: List[ValidationIssue] = Field(default_factory=list)
    checks: Dict[str, ValidationCheckResult] = Field(default_factory=dict)
    validator_version: str = VALIDATOR_VERSION
    content_type: str = ""
    target_language: str = ""
    explanation_language: str = ""
    cefr_level: str = ""
    ai_evaluation: Optional[AIEvaluationOutcome] = None

    @model_validator(mode="before")
    @classmethod
    def _normalize_legacy_inputs(cls, raw: Any) -> Any:
        if not isinstance(raw, dict):
            return raw
        data = dict(raw)

        # Allow callers to pass ValidationIssue objects in errors/warnings/issues.
        collected_issues: List[Any] = list(data.get("issues") or [])
        for key, sev in (("errors", "error"), ("warnings", "warning"), ("info", "info")):
            items = data.get(key)
            if isinstance(items, list):
                text_items: List[str] = []
                for entry in items:
                    if isinstance(entry, ValidationIssue):
                        collected_issues.append(entry)
                        text_items.append(entry.format_summary())
                    elif isinstance(entry, dict) and {"rule", "message"} <= set(entry.keys()):
                        issue = ValidationIssue(severity=ValidationSeverity(entry.get("severity", sev)), **entry)
                        collected_issues.append(issue)
                        text_items.append(issue.format_summary())
                    else:
                        text_items.append(str(entry))
                data[key] = text_items

        if collected_issues:
            data["issues"] = collected_issues
        return data

    @model_validator(mode="after")
    def _enforce_consistency(self) -> "ValidationReport":
        error_issues = [i for i in self.issues if i.severity == ValidationSeverity.ERROR]
        if error_issues or self.errors:
            self.passed = False
        if self.score is None:
            if self.issues:
                self.score = compute_validation_score(self.issues, self.passed)
            elif self.passed and not self.warnings:
                self.score = 100.0
            elif self.passed:
                self.score = max(55.0, round(100.0 - len(self.warnings) * 8.0, 1))
            else:
                self.score = min(45.0, max(0.0, round(100.0 - len(self.errors) * 30.0 - len(self.warnings) * 8.0, 1)))
        elif (error_issues or self.errors) and self.score > 45.0:
            self.score = 45.0
        return self

    @property
    def error_issues(self) -> List[ValidationIssue]:
        return [i for i in self.issues if i.severity == ValidationSeverity.ERROR]

    @property
    def warning_issues(self) -> List[ValidationIssue]:
        return [i for i in self.issues if i.severity == ValidationSeverity.WARNING]

    @property
    def info_issues(self) -> List[ValidationIssue]:
        return [i for i in self.issues if i.severity == ValidationSeverity.INFO]
