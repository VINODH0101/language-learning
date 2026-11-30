"""
Admin content studio service (Phase 8).

Bridges generation, review, publication, provider monitoring, and discovery
source management. The frontend Admin studio consumes these read models; the
HTTP transport is added later. Drafts are never auto-published: they enter a
review queue and are published only on explicit approval.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from ..ai.content_types import CEFR_LEVELS, ContentType
from ..ai.discovery_adapters import DiscoverySourceAdapter
from ..ai.generation import ContentDraft
from ..ai.router import DefaultProviderRouter
from ..ai.scheduling import ContentSchedule, GenerationScheduler, InMemoryJobStore
from ..ai.validation import ContentValidator, ValidationReport
from .content_service import ContentRepository, InMemoryContentRepository
from .models import ContentRecord


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ReviewStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class ReviewItem(BaseModel):
    id: str
    draft: ContentDraft
    status: ReviewStatus = ReviewStatus.PENDING
    reason_flagged: Optional[str] = None
    created_at: str = Field(default_factory=_now)
    reviewed_at: Optional[str] = None


class ProviderSnapshot(BaseModel):
    provider_id: str
    model_id: str
    enabled: bool
    priority: int
    health: str
    used_tokens_today: Optional[int] = 0
    reserved_tokens_today: Optional[int] = 0
    prompt_tokens_today: Optional[int] = 0
    completion_tokens_today: Optional[int] = 0
    daily_budget_tokens: Optional[int] = 0
    remaining_tokens: Optional[int] = None
    requests_today: Optional[int] = 0
    failed_requests_today: Optional[int] = 0
    daily_request_limit: Optional[int] = None
    budget_exhausted: bool = False
    quota_window_utc: Optional[str] = None
    last_reset_at: Optional[str] = None
    usage_available: bool = True
    usage_error: Optional[str] = None
    last_error: Optional[str] = None


class GlobalQuotaSnapshot(BaseModel):
    usage_date: Optional[str] = None
    used_tokens_today: Optional[int] = 0
    reserved_tokens_today: Optional[int] = 0
    daily_token_budget: Optional[int] = None
    remaining_tokens: Optional[int] = None
    budget_exhausted: bool = False
    last_reset_at: Optional[str] = None
    usage_available: bool = True
    usage_error: Optional[str] = None


class SourceSnapshot(BaseModel):
    source_id: str
    healthy: bool


class AdminOverview(BaseModel):
    pending_review: int = 0
    published: int = 0
    drafts: int = 0
    failed_jobs: int = 0
    providers: List[ProviderSnapshot] = Field(default_factory=list)
    global_quota: Optional[GlobalQuotaSnapshot] = None
    discovery_sources: List[SourceSnapshot] = Field(default_factory=list)


def content_record_from_draft(draft: ContentDraft) -> ContentRecord:
    body = {k: v for k, v in draft.content.items() if k != "meta"}
    return ContentRecord(
        id=str(uuid.uuid4()),
        content_type=draft.content_type,
        target_language=draft.target_language,
        explanation_language=draft.explanation_language,
        cefr_level=draft.cefr_level,
        title=draft.title,
        summary=draft.summary,
        status="published",
        current_version_id=str(uuid.uuid4()),
        estimated_read_minutes=draft.content.get("meta", {}).get("estimated_read_minutes", 1),
        published_at=_now(),
        body=body,
    )


class AdminContentService:
    """Generation config, review queue, publication, and monitoring."""

    def __init__(
        self,
        repository: Optional[ContentRepository] = None,
        router: Optional[DefaultProviderRouter] = None,
        schedules: Optional[List[ContentSchedule]] = None,
        discovery_sources: Optional[List[DiscoverySourceAdapter]] = None,
        validator: Optional[ContentValidator] = None,
    ) -> None:
        self.repository = repository or InMemoryContentRepository()
        self.router = router
        self.schedules: List[ContentSchedule] = schedules or []
        self.discovery_sources = discovery_sources or []
        self.validator = validator or ContentValidator()
        self._reviews: Dict[str, ReviewItem] = {}
        self._draft_count = 0

    # --- Review queue ------------------------------------------------------

    def _flag_from_report(self, report: ValidationReport) -> Optional[str]:
        if not report.passed and report.errors:
            return "; ".join(str(e) for e in report.errors[:3])[:500]
        if report.warnings:
            return "; ".join(str(w) for w in report.warnings[:3])[:500]
        return None

    def _item_from_row(self, row: Dict[str, Any]) -> Optional[ReviewItem]:
        payload = row.get("draft_payload")
        if not isinstance(payload, dict):
            return None
        try:
            draft = ContentDraft(**payload)
        except Exception:
            return None
        persisted_report = row.get("validation_report")
        if isinstance(persisted_report, dict):
            try:
                draft = draft.model_copy(
                    update={"validation": ValidationReport(**persisted_report)}
                )
            except Exception:
                pass
        return ReviewItem(
            id=str(row["id"]),
            draft=draft,
            status=ReviewStatus(row.get("status", "pending")),
            reason_flagged=row.get("reason_flagged") or self._flag_from_report(draft.validation),
            created_at=str(row.get("created_at") or _now()),
            reviewed_at=row.get("reviewed_at"),
        )

    def submit_draft(self, draft: ContentDraft) -> ReviewItem:
        """Route a validated generated draft into the review queue (no auto-publish)."""
        if not draft.validation.passed:
            raise ValueError(
                "Cannot submit draft with hard validation failures to the review queue."
            )
        self._draft_count += 1
        review_id = draft.idempotency_key
        if hasattr(self.repository, "save_draft_for_review"):
            review_id = self.repository.save_draft_for_review(draft)
        item = ReviewItem(
            id=review_id,
            draft=draft,
            reason_flagged=self._flag_from_report(draft.validation),
        )
        self._reviews[item.id] = item
        return item

    def get_review(self, review_id: str) -> Optional[ReviewItem]:
        item = self._reviews.get(review_id)
        if item is not None:
            return item
        if hasattr(self.repository, "get_review_item"):
            row = self.repository.get_review_item(review_id)
            if isinstance(row, dict):
                loaded = self._item_from_row(row)
                if loaded is not None:
                    self._reviews[review_id] = loaded
                return loaded
        for pending in self.pending_reviews():
            if pending.id == review_id:
                return pending
        return None

    def pending_reviews(self) -> List[ReviewItem]:
        if hasattr(self.repository, "pending_reviews"):
            rows = self.repository.pending_reviews()
            items: List[ReviewItem] = []
            for row in rows:
                loaded = self._item_from_row(row)
                if loaded is not None:
                    items.append(loaded)
            return items
        return [r for r in self._reviews.values() if r.status == ReviewStatus.PENDING]

    def revalidate_review(
        self,
        review_id: str,
        *,
        updated_content: Optional[Dict[str, Any]] = None,
        title: Optional[str] = None,
        summary: Optional[str] = None,
    ) -> Optional[ReviewItem]:
        """Edit and/or re-run multi-layer validation on a queued review item."""
        item = self.get_review(review_id)
        if item is None:
            return None

        draft = item.draft
        content = dict(draft.content)
        existing_meta = dict(content.get("meta") or {}) if isinstance(content.get("meta"), dict) else {}

        if isinstance(updated_content, dict):
            if "meta" in updated_content:
                # Full document replacement while allowing partial meta patching if meta is a dict.
                new_meta = updated_content.get("meta")
                content = dict(updated_content)
                if isinstance(new_meta, dict):
                    content["meta"] = {**existing_meta, **new_meta}
            else:
                for key, val in updated_content.items():
                    content[key] = val
                if existing_meta:
                    content["meta"] = existing_meta

        meta = dict(content.get("meta") or {}) if isinstance(content.get("meta"), dict) else {}
        if title is not None:
            meta["title"] = title
        if summary is not None:
            meta["summary"] = summary
        if meta or isinstance(content.get("meta"), dict):
            content["meta"] = meta

        report = self.validator.validate(draft.content_type, content)

        resolved_title = str(meta.get("title") or draft.title)
        resolved_summary = str(meta.get("summary") or draft.summary)
        target_lang = str(meta.get("target_language") or draft.target_language)
        if target_lang not in ("en", "pt", "es"):
            target_lang = draft.target_language
        exp_lang = str(meta.get("explanation_language") or draft.explanation_language)
        if exp_lang not in ("en", "pt", "es"):
            exp_lang = draft.explanation_language
        cefr = str(meta.get("cefr_level") or draft.cefr_level)
        if cefr not in CEFR_LEVELS:
            cefr = draft.cefr_level

        updated_draft = draft.model_copy(
            update={
                "title": resolved_title,
                "summary": resolved_summary,
                "target_language": target_lang,
                "explanation_language": exp_lang,
                "cefr_level": cefr,
                "content": content,
                "validation": report,
            }
        )
        updated_item = item.model_copy(
            update={
                "draft": updated_draft,
                "reason_flagged": self._flag_from_report(report),
            }
        )
        self._reviews[review_id] = updated_item
        if hasattr(self.repository, "update_review_draft"):
            self.repository.update_review_draft(review_id, updated_draft)
        return updated_item

    def approve(self, review_id: str) -> Optional[ContentRecord]:
        item = self.get_review(review_id)
        if item is None:
            if hasattr(self.repository, "approve_review"):
                return self.repository.approve_review(review_id)
            return None
        if item.status != ReviewStatus.PENDING:
            return None
        if not item.draft.validation.passed:
            raise ValueError(
                "Cannot approve review item with failing validation report. Fix and re-validate first."
            )
        if hasattr(self.repository, "approve_review"):
            record = self.repository.approve_review(review_id)
            if record is not None:
                item.status = ReviewStatus.APPROVED
                item.reviewed_at = _now()
                return record
        record = content_record_from_draft(item.draft)
        self.repository.publish(record)
        item.status = ReviewStatus.APPROVED
        item.reviewed_at = _now()
        return record

    def reject(self, review_id: str) -> bool:
        item = self._reviews.get(review_id)
        if item is None:
            if hasattr(self.repository, "reject_review"):
                return self.repository.reject_review(review_id)
            return False
        if hasattr(self.repository, "reject_review"):
            self.repository.reject_review(review_id)
        item.status = ReviewStatus.REJECTED
        item.reviewed_at = _now()
        return True

    # --- Schedules ---------------------------------------------------------

    def set_schedules(self, schedules: List[ContentSchedule]) -> None:
        self.schedules = schedules

    def run_generation(
        self, scheduler: GenerationScheduler, today=None
    ) -> dict:
        """Run the scheduler, routing drafts into the review queue."""
        scheduler.on_review = self.submit_draft
        report = scheduler.run(self.schedules, today=today)
        return report.model_dump()

    # --- Monitoring ---------------------------------------------------------

    def overview(self) -> AdminOverview:
        providers: List[ProviderSnapshot] = []
        global_quota: Optional[GlobalQuotaSnapshot] = None
        if self.router is not None:
            providers = [
                ProviderSnapshot(**snap) for snap in self.router.snapshot()
            ]
            if hasattr(self.router, "global_snapshot"):
                global_quota = GlobalQuotaSnapshot(**self.router.global_snapshot())
        sources = [
            SourceSnapshot(source_id=s.source_id, healthy=s.health_check())
            for s in self.discovery_sources
        ]
        published_count = len(self.repository.published_items())
        return AdminOverview(
            pending_review=len(self.pending_reviews()),
            published=published_count,
            drafts=self._draft_count,
            providers=providers,
            global_quota=global_quota,
            discovery_sources=sources,
        )
