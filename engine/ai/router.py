"""Default provider router with persistent usage tracking, atomic quotas, and fallback.

Selection order is driven by configured priority, never random. When a
:class:`ProviderUsageStore` and/or :class:`ProviderQuotaConfig` is attached, the
router restores today's UTC usage on startup, reserves estimated token budget
atomically before invoking any external provider, reconciles actual token usage
(including reported failure tokens), and rejects generation when global daily
quotas are exhausted.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from .config import (
    DEFAULT_MAX_TOKENS_PER_REQUEST,
    ProviderModelConfig,
    ProviderQuotaConfig,
)
from .content_types import GenerationTask
from .normalization import (
    extract_task_metadata,
    normalize_provider_response,
    validate_expected_metadata,
)
from .provider import (
    AIProvider,
    CapabilityRecord,
    FailureCategory,
    GenerationRequest,
    GenerationResult,
    ProviderConfig,
    ProviderRouter,
    ProviderUsage,
)
from .providers.http import ProviderHttpError
from .registry import resolve_configured_capability
from .supabase_store import SupabaseRestClient
from .usage_store import (
    InMemoryProviderUsageStore,
    ProviderUsageStore,
    ProviderUsageSummary,
    SupabaseProviderUsageStore,
    UsageReservation,
    UsageStoreError,
    utc_day_start_iso,
)


@dataclass
class ProviderEntry:
    provider: AIProvider
    config: Any
    capability: Any
    health: str = "unknown"
    used_tokens_today: int = 0
    reserved_tokens_today: int = 0
    prompt_tokens_today: int = 0
    completion_tokens_today: int = 0
    requests_today: int = 0
    failed_requests_today: int = 0
    quota_window_utc: Optional[str] = None
    last_reset_at: Optional[str] = None
    last_error: Optional[str] = None
    last_error_detail: Optional[str] = None
    cooldown_until: float = 0.0


_TRANSIENT_FAILURES = (
    FailureCategory.RATE_LIMIT,
    FailureCategory.TIMEOUT,
    FailureCategory.PROVIDER_UNAVAILABLE,
)


def estimate_request_tokens(
    prompt: str,
    max_tokens: Optional[int],
    default_max_tokens: int = DEFAULT_MAX_TOKENS_PER_REQUEST,
) -> int:
    """Conservatively estimate total tokens (prompt + bounded output) before invocation."""
    prompt_est = max(1, (len(prompt) + 3) // 4 + 32)
    output_cap = (
        max(int(max_tokens), 1)
        if max_tokens is not None
        else max(int(default_max_tokens), 1)
    )
    return prompt_est + output_cap


class DefaultProviderRouter(ProviderRouter):
    """Capability-aware router with optional persistent usage and atomic quota tracking."""

    def __init__(
        self,
        cooldown_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        usage_store: Optional[ProviderUsageStore] = None,
        quota_config: Optional[ProviderQuotaConfig] = None,
    ) -> None:
        self._entries: Dict[str, ProviderEntry] = {}
        self._priority_order: List[str] = []
        self._cooldown_seconds = cooldown_seconds
        self._clock = clock
        self._quota_config = quota_config
        self._usage_store: Optional[ProviderUsageStore] = (
            usage_store
            if usage_store is not None
            else (InMemoryProviderUsageStore() if quota_config is not None else None)
        )
        self._usage_available: bool = True
        self._usage_error: Optional[str] = None
        self._external_global_confirmed: int = 0
        self._external_global_reserved: int = 0
        self._last_summaries: Dict[str, ProviderUsageSummary] = {}
        self.last_attempts: List[GenerationResult] = []
        self.last_failure_details: Dict[str, str] = {}
        self.last_budget_exhausted_scope: Optional[str] = None

        if self._usage_store is not None:
            self.restore_daily_usage(raise_on_error=False)

    @property
    def has_persistent_usage_store(self) -> bool:
        return bool(self._usage_store is not None and self._usage_store.is_persistent)

    @property
    def allow_fallback_on_budget_exhausted(self) -> bool:
        if self._quota_config is not None:
            return self._quota_config.allow_fallback_on_budget_exhausted
        return False

    def register(
        self,
        provider: AIProvider,
        config: Any,
        model_id: str,
        *,
        capability: Optional[CapabilityRecord] = None,
    ) -> None:
        resolved_capability = (
            capability if capability is not None else provider.capability(model_id)
        )
        entry = ProviderEntry(
            provider=provider,
            config=config,
            capability=resolved_capability,
            health="healthy" if resolved_capability.enabled else "disabled",
        )
        if provider.provider_id in self._last_summaries:
            self._apply_summary_to_entry(entry, self._last_summaries[provider.provider_id])
        self._entries[provider.provider_id] = entry
        if provider.provider_id not in self._priority_order:
            self._priority_order.append(provider.provider_id)
        self._recompute_external_global()

    def _apply_summary_to_entry(
        self, entry: ProviderEntry, summary: ProviderUsageSummary
    ) -> None:
        entry.used_tokens_today = summary.confirmed_tokens
        entry.reserved_tokens_today = summary.reserved_tokens
        entry.prompt_tokens_today = summary.prompt_tokens
        entry.completion_tokens_today = summary.completion_tokens
        entry.requests_today = summary.requests_today
        entry.failed_requests_today = summary.failed_requests_today
        entry.quota_window_utc = summary.usage_date
        entry.last_reset_at = summary.last_reset_at or utc_day_start_iso(summary.usage_date)

    def _recompute_external_global(self) -> None:
        ext_confirmed = 0
        ext_reserved = 0
        for pid, summary in self._last_summaries.items():
            if pid not in self._entries:
                ext_confirmed += summary.confirmed_tokens
                ext_reserved += summary.reserved_tokens
        self._external_global_confirmed = ext_confirmed
        self._external_global_reserved = ext_reserved

    def restore_daily_usage(
        self, *, raise_on_error: bool = True
    ) -> Dict[str, ProviderUsageSummary]:
        """Load today's UTC usage counters from the configured usage store."""
        if self._usage_store is None:
            return {}
        try:
            summaries = self._usage_store.load_daily_summary()
        except UsageStoreError as exc:
            self._usage_available = False
            self._usage_error = str(exc)
            if raise_on_error:
                raise
            return {}

        self._usage_available = True
        self._usage_error = None
        self._last_summaries = dict(summaries)
        utc_day = self._usage_store.current_utc_date()
        for pid, entry in self._entries.items():
            if pid in summaries:
                self._apply_summary_to_entry(entry, summaries[pid])
            else:
                entry.used_tokens_today = 0
                entry.reserved_tokens_today = 0
                entry.prompt_tokens_today = 0
                entry.completion_tokens_today = 0
                entry.requests_today = 0
                entry.failed_requests_today = 0
                entry.quota_window_utc = utc_day
                entry.last_reset_at = utc_day_start_iso(utc_day)
            if (
                entry.health == "budget_exhausted"
                and not self._is_entry_budget_exhausted(entry)
            ):
                entry.health = "healthy" if entry.capability.enabled else "disabled"
        self._recompute_external_global()
        return summaries

    def _effective_token_budget(self, entry: ProviderEntry) -> Optional[int]:
        if self._quota_config is not None:
            return self._quota_config.token_budget_for(entry.provider.provider_id)
        budget = entry.capability.daily_budget_tokens
        if self._usage_store is not None:
            return budget
        return budget if budget > 0 else None

    def _effective_request_limit(self, entry: ProviderEntry) -> Optional[int]:
        if self._quota_config is not None:
            return self._quota_config.request_limit_for(entry.provider.provider_id)
        return None

    def _global_token_budget(self) -> Optional[int]:
        if self._quota_config is not None:
            return self._quota_config.global_daily_token_budget
        return None

    def _global_totals(self) -> Tuple[int, int]:
        confirmed = self._external_global_confirmed + sum(
            entry.used_tokens_today for entry in self._entries.values()
        )
        reserved = self._external_global_reserved + sum(
            entry.reserved_tokens_today for entry in self._entries.values()
        )
        return confirmed, reserved

    def _is_entry_budget_exhausted(self, entry: ProviderEntry) -> bool:
        token_budget = self._effective_token_budget(entry)
        if token_budget is not None and (
            entry.used_tokens_today + entry.reserved_tokens_today >= token_budget
        ):
            return True
        req_limit = self._effective_request_limit(entry)
        if req_limit is not None and entry.requests_today >= req_limit:
            return True
        return False

    def is_global_budget_exhausted(self) -> bool:
        global_budget = self._global_token_budget()
        if global_budget is None:
            return False
        confirmed, reserved = self._global_totals()
        return (confirmed + reserved) >= global_budget

    def is_budget_exhausted(self, provider_id: str) -> bool:
        entry = self._entries.get(provider_id)
        if entry is None:
            return False
        if self._usage_store is not None and not self._usage_available:
            return True
        return self._is_entry_budget_exhausted(entry)

    def _ordered(self) -> List[ProviderEntry]:
        return sorted(
            self._entries.values(),
            key=lambda entry: entry.capability.priority,
        )

    def _is_entry_eligible(self, entry: ProviderEntry, task: GenerationTask) -> bool:
        if not entry.capability.enabled:
            return False
        if entry.health in ("error", "disabled"):
            return False
        if entry.health == "cooldown":
            if self._clock() < entry.cooldown_until:
                return False
            # Cooldown expired: allow half-open retry in degraded state.
            entry.health = "degraded"
            entry.cooldown_until = 0.0
        if task.context.content_type.value not in entry.capability.content_types:
            return False
        if task.task_type.value not in entry.capability.task_types:
            return False
        if self.is_budget_exhausted(entry.provider.provider_id):
            entry.health = "budget_exhausted"
            return False
        if entry.health == "budget_exhausted":
            entry.health = "healthy"
        return True

    def select(self, task: GenerationTask) -> Optional[AIProvider]:
        if self.is_global_budget_exhausted():
            return None
        for entry in self._ordered():
            if self._is_entry_eligible(entry, task):
                return entry.provider
        return None

    def record_failure(
        self,
        provider_id: str,
        category: FailureCategory,
        detail: Optional[str] = None,
    ) -> None:
        entry = self._entries.get(provider_id)
        if entry is None:
            return
        entry.last_error = category.value
        entry.last_error_detail = detail
        if category in (FailureCategory.AUTHENTICATION, FailureCategory.NOT_CONFIGURED):
            entry.health = "error"
            entry.cooldown_until = 0.0
        elif category == FailureCategory.BUDGET_EXHAUSTED:
            entry.health = "budget_exhausted"
            entry.cooldown_until = 0.0
        elif category in _TRANSIENT_FAILURES:
            entry.health = "cooldown"
            entry.cooldown_until = self._clock() + self._cooldown_seconds
        else:
            entry.health = "degraded"

    def record_success(self, provider_id: str, result: GenerationResult) -> None:
        entry = self._entries.get(provider_id)
        if entry is None:
            return
        entry.health = "healthy"
        entry.last_error = None
        entry.last_error_detail = None
        entry.cooldown_until = 0.0
        if self._usage_store is None and result.usage is not None:
            entry.prompt_tokens_today += result.usage.prompt_tokens
            entry.completion_tokens_today += result.usage.completion_tokens
            entry.used_tokens_today += (
                result.usage.prompt_tokens + result.usage.completion_tokens
            )
            entry.requests_today += 1

    def global_snapshot(self) -> Dict[str, Any]:
        """Return global UTC quota state without swallowing usage load errors."""
        if self._usage_store is not None:
            self.restore_daily_usage(raise_on_error=False)
        utc_day = (
            self._usage_store.current_utc_date()
            if self._usage_store is not None
            else None
        )
        global_budget = self._global_token_budget()
        if not self._usage_available:
            return {
                "usage_date": utc_day,
                "used_tokens_today": None,
                "reserved_tokens_today": None,
                "daily_token_budget": global_budget,
                "remaining_tokens": None,
                "budget_exhausted": True,
                "last_reset_at": utc_day_start_iso(utc_day) if utc_day else None,
                "usage_available": False,
                "usage_error": self._usage_error,
            }

        confirmed, reserved = self._global_totals()
        remaining = (
            max(0, global_budget - confirmed - reserved)
            if global_budget is not None
            else None
        )
        return {
            "usage_date": utc_day,
            "used_tokens_today": confirmed,
            "reserved_tokens_today": reserved,
            "daily_token_budget": global_budget,
            "remaining_tokens": remaining,
            "budget_exhausted": (
                confirmed + reserved >= global_budget
                if global_budget is not None
                else False
            ),
            "last_reset_at": utc_day_start_iso(utc_day) if utc_day else None,
            "usage_available": True,
            "usage_error": None,
        }

    def snapshot(self) -> List[Dict[str, Any]]:
        """Read model of provider state for Admin monitoring (no secrets)."""
        if self._usage_store is not None:
            self.restore_daily_usage(raise_on_error=False)

        out: List[Dict[str, Any]] = []
        utc_day = (
            self._usage_store.current_utc_date()
            if self._usage_store is not None
            else None
        )
        for entry in self._ordered():
            capability = entry.capability
            token_budget = self._effective_token_budget(entry)
            req_limit = self._effective_request_limit(entry)

            if not self._usage_available:
                out.append(
                    {
                        "provider_id": entry.provider.provider_id,
                        "model_id": capability.model_id,
                        "enabled": capability.enabled,
                        "priority": capability.priority,
                        "health": "usage_unavailable",
                        "used_tokens_today": None,
                        "reserved_tokens_today": None,
                        "prompt_tokens_today": None,
                        "completion_tokens_today": None,
                        "daily_budget_tokens": token_budget,
                        "remaining_tokens": None,
                        "requests_today": None,
                        "failed_requests_today": None,
                        "daily_request_limit": req_limit,
                        "budget_exhausted": True,
                        "quota_window_utc": entry.quota_window_utc or utc_day,
                        "last_reset_at": entry.last_reset_at
                        or (utc_day_start_iso(utc_day) if utc_day else None),
                        "usage_available": False,
                        "usage_error": self._usage_error,
                        "last_error": entry.last_error,
                        "last_error_detail": entry.last_error_detail,
                    }
                )
                continue

            exhausted = self._is_entry_budget_exhausted(entry)
            remaining = (
                max(0, token_budget - entry.used_tokens_today - entry.reserved_tokens_today)
                if token_budget is not None
                else None
            )
            out.append(
                {
                    "provider_id": entry.provider.provider_id,
                    "model_id": capability.model_id,
                    "enabled": capability.enabled,
                    "priority": capability.priority,
                    "health": "budget_exhausted" if exhausted else entry.health,
                    "used_tokens_today": entry.used_tokens_today,
                    "reserved_tokens_today": entry.reserved_tokens_today,
                    "prompt_tokens_today": entry.prompt_tokens_today,
                    "completion_tokens_today": entry.completion_tokens_today,
                    "daily_budget_tokens": token_budget,
                    "remaining_tokens": remaining,
                    "requests_today": entry.requests_today,
                    "failed_requests_today": entry.failed_requests_today,
                    "daily_request_limit": req_limit,
                    "budget_exhausted": exhausted,
                    "quota_window_utc": entry.quota_window_utc or utc_day,
                    "last_reset_at": entry.last_reset_at
                    or (utc_day_start_iso(utc_day) if utc_day else None),
                    "usage_available": True,
                    "usage_error": None,
                    "last_error": entry.last_error,
                    "last_error_detail": entry.last_error_detail,
                }
            )
        return out

    @staticmethod
    def _failed_usage_for(
        result: GenerationResult,
        provider_id: str,
        failure: FailureCategory,
    ) -> ProviderUsage:
        if result.usage is not None:
            return result.usage.model_copy(
                update={"status": "failed", "failure_category": failure}
            )
        return ProviderUsage(
            provider_id=provider_id,
            model_id=result.model_id,
            prompt_version="default",
            status="failed",
            failure_category=failure,
        )

    def _effective_max_tokens(self, requested_max: Optional[int]) -> int:
        default_cap = (
            self._quota_config.max_tokens_per_request
            if self._quota_config is not None
            else DEFAULT_MAX_TOKENS_PER_REQUEST
        )
        if requested_max is None:
            return default_cap
        return max(1, min(int(requested_max), default_cap))

    def _reconcile_store_attempt(
        self,
        *,
        entry: ProviderEntry,
        reservation: Optional[UsageReservation],
        result: GenerationResult,
        event_key: str,
    ) -> None:
        if self._usage_store is None:
            return
        usage = result.usage or ProviderUsage(
            provider_id=entry.provider.provider_id,
            model_id=result.model_id,
            prompt_version="default",
            status="failed" if result.failure is not None else "success",
            failure_category=result.failure,
        )
        summary = self._usage_store.reconcile_usage(
            reservation=reservation, usage=usage, event_key=event_key
        )
        self._last_summaries[entry.provider.provider_id] = summary
        self._apply_summary_to_entry(entry, summary)
        self._recompute_external_global()

    def generate_with_fallback(
        self,
        task: GenerationTask,
        prompt: str,
        schema: Optional[Dict[str, Any]],
        *,
        max_tokens: Optional[int] = None,
    ) -> Tuple[Optional[GenerationResult], List[str]]:
        """Execute providers in priority order with quota reservation and normalization."""
        self.last_attempts = []
        self.last_failure_details = {}
        self.last_budget_exhausted_scope = None
        attempted: List[str] = []
        last_result: Optional[GenerationResult] = None

        content_type, target_lang, explanation_lang, cefr_level = extract_task_metadata(
            task
        )
        if schema is not None:
            meta_errors = validate_expected_metadata(
                target_language=target_lang,
                explanation_language=explanation_lang,
                cefr_level=cefr_level,
                content_type=content_type,
            )
            if meta_errors:
                detail = "; ".join(meta_errors)
                self.last_failure_details["validation"] = (
                    f"{FailureCategory.SCHEMA_VIOLATION.value}: {detail}"
                )
                return (
                    GenerationResult(
                        provider_id="validation",
                        model_id="schema",
                        content=None,
                        failure=FailureCategory.SCHEMA_VIOLATION,
                        error=detail,
                    ),
                    attempted,
                )

        # Ensure persisted usage is available & check global budget before invoking providers.
        if self._usage_store is not None:
            self.restore_daily_usage(raise_on_error=True)

        if self.is_global_budget_exhausted():
            self.last_budget_exhausted_scope = "global"
            detail = "Global daily AI token budget exhausted"
            self.last_failure_details["quota"] = (
                f"{FailureCategory.BUDGET_EXHAUSTED.value}: {detail}"
            )
            return (
                GenerationResult(
                    provider_id="quota",
                    model_id="global",
                    content=None,
                    failure=FailureCategory.BUDGET_EXHAUSTED,
                    error=detail,
                ),
                attempted,
            )

        effective_max_tokens = (
            self._effective_max_tokens(max_tokens)
            if (self._quota_config is not None or self._usage_store is not None)
            else max_tokens
        )
        estimated_tokens = estimate_request_tokens(prompt, effective_max_tokens)
        ttl_seconds = (
            self._quota_config.reservation_ttl_seconds
            if self._quota_config is not None
            else 120
        )

        budget_skipped_providers: List[str] = []
        ordered_entries = self._ordered()
        for entry in ordered_entries:
            if not self._is_entry_eligible(entry, task):
                if entry.health == "budget_exhausted":
                    budget_skipped_providers.append(entry.provider.provider_id)
                continue

            provider = entry.provider
            reservation: Optional[UsageReservation] = None
            event_key = f"{task.idempotency_key}:{provider.provider_id}:{uuid.uuid4().hex[:12]}"

            if self._usage_store is not None:
                res_outcome = self._usage_store.reserve_budget(
                    provider_id=provider.provider_id,
                    model_id=entry.capability.model_id,
                    estimated_tokens=estimated_tokens,
                    provider_token_budget=self._effective_token_budget(entry),
                    global_token_budget=self._global_token_budget(),
                    provider_request_limit=self._effective_request_limit(entry),
                    event_key=event_key,
                    ttl_seconds=ttl_seconds,
                )
                if res_outcome.provider_summary is not None:
                    self._last_summaries[provider.provider_id] = res_outcome.provider_summary
                    self._apply_summary_to_entry(entry, res_outcome.provider_summary)

                if not res_outcome.allowed:
                    if res_outcome.reason == "global_budget_exhausted":
                        self.last_budget_exhausted_scope = "global"
                        detail = "Global daily AI token budget exhausted"
                        self.last_failure_details["quota"] = (
                            f"{FailureCategory.BUDGET_EXHAUSTED.value}: {detail}"
                        )
                        return (
                            GenerationResult(
                                provider_id="quota",
                                model_id="global",
                                content=None,
                                failure=FailureCategory.BUDGET_EXHAUSTED,
                                error=detail,
                            ),
                            attempted,
                        )
                    budget_skipped_providers.append(provider.provider_id)
                    self.last_failure_details[provider.provider_id] = (
                        f"{FailureCategory.BUDGET_EXHAUSTED.value}: {res_outcome.reason or 'provider quota reached'}"
                    )
                    self.record_failure(
                        provider.provider_id,
                        FailureCategory.BUDGET_EXHAUSTED,
                        res_outcome.reason or "provider quota reached",
                    )
                    continue
                reservation = res_outcome.reservation

            request = GenerationRequest(
                task=task,
                prompt=prompt,
                response_schema=schema,
                max_tokens=effective_max_tokens,
            )
            attempted.append(provider.provider_id)

            reconciled = False
            try:
                try:
                    if schema is not None and entry.capability.supports_json_schema:
                        result = provider.generate_structured(request, schema)
                    else:
                        result = provider.generate(request)
                except ProviderHttpError as exc:
                    result = GenerationResult(
                        provider_id=provider.provider_id,
                        model_id=entry.capability.model_id,
                        content=None,
                        failure=exc.category,
                        error=str(exc),
                        usage=ProviderUsage(
                            provider_id=provider.provider_id,
                            model_id=entry.capability.model_id,
                            prompt_version="default",
                            status="failed",
                            failure_category=exc.category,
                        ),
                    )
                except TimeoutError as exc:
                    result = GenerationResult(
                        provider_id=provider.provider_id,
                        model_id=entry.capability.model_id,
                        content=None,
                        failure=FailureCategory.TIMEOUT,
                        error=f"Request timed out: {exc}",
                        usage=ProviderUsage(
                            provider_id=provider.provider_id,
                            model_id=entry.capability.model_id,
                            prompt_version="default",
                            status="failed",
                            failure_category=FailureCategory.TIMEOUT,
                        ),
                    )
                except Exception as exc:
                    result = GenerationResult(
                        provider_id=provider.provider_id,
                        model_id=entry.capability.model_id,
                        content=None,
                        failure=FailureCategory.PROVIDER_UNAVAILABLE,
                        error=f"Unexpected provider exception: {exc}",
                        usage=ProviderUsage(
                            provider_id=provider.provider_id,
                            model_id=entry.capability.model_id,
                            prompt_version="default",
                            status="failed",
                            failure_category=FailureCategory.PROVIDER_UNAVAILABLE,
                        ),
                    )

                if result.failure is None and schema is not None:
                    normalized = normalize_provider_response(
                        result.content,
                        schema=schema,
                        content_type=content_type,
                        expected_target_language=target_lang,
                        expected_explanation_language=explanation_lang,
                        expected_cefr_level=cefr_level,
                    )
                    if normalized.ok and normalized.data is not None:
                        result = result.model_copy(
                            update={
                                "content": normalized.data,
                                "structured": True,
                                "failure": None,
                                "error": None,
                            }
                        )
                    else:
                        failure_cat = (
                            normalized.failure or FailureCategory.SCHEMA_VIOLATION
                        )
                        detail = "; ".join(normalized.errors)
                        result = result.model_copy(
                            update={
                                "content": None,
                                "structured": False,
                                "failure": failure_cat,
                                "error": detail,
                                "usage": self._failed_usage_for(
                                    result, provider.provider_id, failure_cat
                                ),
                            }
                        )

                if result.failure is not None:
                    result = result.model_copy(
                        update={
                            "usage": self._failed_usage_for(
                                result, provider.provider_id, result.failure
                            )
                        }
                    )

                self._reconcile_store_attempt(
                    entry=entry,
                    reservation=reservation,
                    result=result,
                    event_key=event_key,
                )
                reconciled = True
            finally:
                if not reconciled and reservation is not None and self._usage_store is not None:
                    try:
                        self._usage_store.release_reservation(reservation)
                    except UsageStoreError:
                        pass

            self.last_attempts.append(result)

            if result.failure is None:
                self.record_success(provider.provider_id, result)
                return result, attempted

            detail_text = (
                f"{result.failure.value}: {result.error}"
                if result.error
                else result.failure.value
            )
            self.last_failure_details[provider.provider_id] = detail_text
            self.record_failure(provider.provider_id, result.failure, result.error)
            last_result = result

        if last_result is None and budget_skipped_providers:
            self.last_budget_exhausted_scope = "provider"
            detail = "All configured providers have exhausted their daily budget"
            self.last_failure_details["quota"] = (
                f"{FailureCategory.BUDGET_EXHAUSTED.value}: {detail}"
            )
            return (
                GenerationResult(
                    provider_id="quota",
                    model_id="provider",
                    content=None,
                    failure=FailureCategory.BUDGET_EXHAUSTED,
                    error=detail,
                ),
                attempted,
            )

        return last_result, attempted


def build_default_provider_router(
    model_config: Optional[ProviderModelConfig] = None,
    quota_config: Optional[ProviderQuotaConfig] = None,
    usage_store: Optional[ProviderUsageStore] = None,
    supabase_client: Optional[SupabaseRestClient] = None,
) -> DefaultProviderRouter:
    """Construct a DefaultProviderRouter with centralized model, quota, and usage tracking."""
    from .providers import DeepSeekProvider, GeminiProvider, GroqProvider

    resolved_models = model_config or ProviderModelConfig.from_env()
    resolved_quotas = quota_config or ProviderQuotaConfig.from_env()

    resolved_store = usage_store
    if resolved_store is None:
        sb_client = supabase_client if supabase_client is not None else SupabaseRestClient.from_env()
        resolved_store = (
            SupabaseProviderUsageStore(sb_client)
            if sb_client is not None
            else InMemoryProviderUsageStore()
        )

    router = DefaultProviderRouter(
        usage_store=resolved_store,
        quota_config=resolved_quotas,
    )
    for provider_cls in (GeminiProvider, GroqProvider, DeepSeekProvider):
        model_id = resolved_models.model_for(provider_cls.provider_id)
        provider = provider_cls(model=model_id)
        if not provider.is_configured:
            continue
        capability = resolve_configured_capability(provider.provider_id, provider.model)
        token_budget = resolved_quotas.token_budget_for(provider.provider_id)
        if token_budget is not None:
            capability = capability.model_copy(
                update={"daily_budget_tokens": token_budget}
            )
        config = ProviderConfig(
            provider_id=provider.provider_id,
            enabled=True,
            models=[provider.model],
            priority=capability.priority,
            api_key_env=provider.api_key_env,
        )
        router.register(provider, config, provider.model, capability=capability)
    return router


# Backward-compatible alias for callers expecting the prior name.
build_router_from_env = build_default_provider_router
