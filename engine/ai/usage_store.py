"""Persistent provider usage store abstractions and implementations.

Decouples the AI router from Supabase PostgreSQL RPC details while supporting:
- UTC daily usage summary restoration across process restarts
- Atomic pre-request budget reservation with TTL expiry recovery
- Post-request token reconciliation and unused-hold release
- Duplicate usage-event protection and explicit persistence error handling
"""

from __future__ import annotations

import threading
import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional, Tuple

from pydantic import BaseModel

from .provider import ProviderUsage
from .supabase_store import SupabasePersistenceError, SupabaseRestClient


class UsageStoreError(RuntimeError):
    """Raised explicitly when persistent usage tracking or quota RPCs fail."""


class ProviderUsageSummary(BaseModel):
    """Confirmed and reserved UTC daily usage snapshot for one provider."""

    provider_id: str
    model_id: str = ""
    usage_date: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    confirmed_tokens: int = 0
    reserved_tokens: int = 0
    requests_today: int = 0
    reserved_requests: int = 0
    failed_requests_today: int = 0
    last_reset_at: Optional[str] = None


class UsageReservation(BaseModel):
    """Pre-request atomic token and request-count reservation handle."""

    reservation_id: str
    provider_id: str
    model_id: str
    usage_date: str
    reserved_tokens: int
    event_key: str
    expires_at: float


class ReservationOutcome(BaseModel):
    """Result of an atomic pre-request quota reservation attempt."""

    allowed: bool
    reason: Optional[str] = None
    reservation: Optional[UsageReservation] = None
    provider_summary: Optional[ProviderUsageSummary] = None
    global_confirmed_tokens: int = 0
    global_reserved_tokens: int = 0


def utc_today_date_iso(clock: Callable[[], float] = time.time) -> str:
    return datetime.fromtimestamp(clock(), tz=timezone.utc).date().isoformat()


def utc_day_start_iso(usage_date: str) -> str:
    return f"{usage_date}T00:00:00+00:00"


class ProviderUsageStore(ABC):
    """Abstract persistence contract for AI usage counters and atomic reservations."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock

    def current_utc_date(self) -> str:
        return utc_today_date_iso(self._clock)

    @property
    @abstractmethod
    def is_persistent(self) -> bool:
        """Return True for multi-instance persistent stores (False in dev memory mode)."""

    @abstractmethod
    def load_daily_summary(
        self, usage_date: Optional[str] = None
    ) -> Dict[str, ProviderUsageSummary]:
        """Load UTC daily confirmed + active reserved totals per provider."""

    @abstractmethod
    def reserve_budget(
        self,
        *,
        provider_id: str,
        model_id: str,
        estimated_tokens: int,
        provider_token_budget: Optional[int],
        global_token_budget: Optional[int],
        provider_request_limit: Optional[int],
        event_key: Optional[str] = None,
        ttl_seconds: int = 120,
    ) -> ReservationOutcome:
        """Atomically reserve tokens/request capacity before a provider call."""

    @abstractmethod
    def reconcile_usage(
        self,
        *,
        reservation: Optional[UsageReservation],
        usage: ProviderUsage,
        event_key: Optional[str] = None,
    ) -> ProviderUsageSummary:
        """Record actual request usage, deduplicate duplicates, and release unused hold."""

    @abstractmethod
    def release_reservation(self, reservation: UsageReservation) -> None:
        """Release an active reservation without recording usage (e.g. abrupt cancel)."""


@dataclass
class _MemDailyCounter:
    model_id: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    requests_today: int = 0
    failed_requests_today: int = 0
    last_reset_at: str = ""

    @property
    def confirmed_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass
class _MemReservation:
    reservation_id: str
    usage_date: str
    provider_id: str
    model_id: str
    reserved_tokens: int
    event_key: str
    expires_at: float
    status: str = "reserved"  # reserved | committed | released | expired


class InMemoryProviderUsageStore(ProviderUsageStore):
    """Thread-safe single-process usage store for local development & tests.

    Note: Protects concurrent threads within one Python process via an internal
    lock. Multi-process / distributed production deployments must configure
    :class:`SupabaseProviderUsageStore` for cross-instance PostgreSQL atomicity.
    """

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        super().__init__(clock=clock)
        self._lock = threading.RLock()
        self._daily: Dict[Tuple[str, str], _MemDailyCounter] = {}
        self._reservations: Dict[str, _MemReservation] = {}
        self._seen_events: set[str] = set()
        self._seen_requests: set[Tuple[str, str]] = set()
        self._event_to_reservation: Dict[str, str] = {}

    @property
    def is_persistent(self) -> bool:
        return False

    def _sweep_expired(self, usage_date: str) -> None:
        now = self._clock()
        for res in self._reservations.values():
            if (
                res.usage_date == usage_date
                and res.status == "reserved"
                and res.expires_at <= now
            ):
                res.status = "expired"

    def _active_holds_for_day(
        self, usage_date: str
    ) -> Tuple[Dict[str, int], Dict[str, int], int]:
        per_provider_tokens: Dict[str, int] = {}
        per_provider_reqs: Dict[str, int] = {}
        global_reserved = 0
        for res in self._reservations.values():
            if res.usage_date == usage_date and res.status == "reserved":
                per_provider_tokens[res.provider_id] = (
                    per_provider_tokens.get(res.provider_id, 0) + res.reserved_tokens
                )
                per_provider_reqs[res.provider_id] = (
                    per_provider_reqs.get(res.provider_id, 0) + 1
                )
                global_reserved += res.reserved_tokens
        return per_provider_tokens, per_provider_reqs, global_reserved

    def _summary_for_locked(
        self, usage_date: str, provider_id: str
    ) -> ProviderUsageSummary:
        counter = self._daily.get((usage_date, provider_id))
        per_tokens, per_reqs, _ = self._active_holds_for_day(usage_date)
        return ProviderUsageSummary(
            provider_id=provider_id,
            model_id=counter.model_id if counter else "",
            usage_date=usage_date,
            prompt_tokens=counter.prompt_tokens if counter else 0,
            completion_tokens=counter.completion_tokens if counter else 0,
            confirmed_tokens=counter.confirmed_tokens if counter else 0,
            reserved_tokens=per_tokens.get(provider_id, 0),
            requests_today=counter.requests_today if counter else 0,
            reserved_requests=per_reqs.get(provider_id, 0),
            failed_requests_today=counter.failed_requests_today if counter else 0,
            last_reset_at=(
                counter.last_reset_at if counter else utc_day_start_iso(usage_date)
            ),
        )

    def load_daily_summary(
        self, usage_date: Optional[str] = None
    ) -> Dict[str, ProviderUsageSummary]:
        target_date = usage_date or self.current_utc_date()
        with self._lock:
            self._sweep_expired(target_date)
            provider_ids = {
                pid for (day, pid) in self._daily.keys() if day == target_date
            }
            for res in self._reservations.values():
                if res.usage_date == target_date and res.status == "reserved":
                    provider_ids.add(res.provider_id)
            return {
                pid: self._summary_for_locked(target_date, pid) for pid in provider_ids
            }

    def reserve_budget(
        self,
        *,
        provider_id: str,
        model_id: str,
        estimated_tokens: int,
        provider_token_budget: Optional[int],
        global_token_budget: Optional[int],
        provider_request_limit: Optional[int],
        event_key: Optional[str] = None,
        ttl_seconds: int = 120,
    ) -> ReservationOutcome:
        est = max(int(estimated_tokens), 0)
        ttl = max(int(ttl_seconds), 1)
        target_date = self.current_utc_date()
        clean_event_key = (event_key or "").strip() or f"res:{uuid.uuid4()}"

        with self._lock:
            self._sweep_expired(target_date)

            existing_id = self._event_to_reservation.get(clean_event_key)
            if existing_id and existing_id in self._reservations:
                existing = self._reservations[existing_id]
                if existing.status == "reserved":
                    summary = self._summary_for_locked(target_date, provider_id)
                    global_conf = sum(
                        c.confirmed_tokens
                        for (d, _), c in self._daily.items()
                        if d == target_date
                    )
                    _, _, global_res = self._active_holds_for_day(target_date)
                    return ReservationOutcome(
                        allowed=True,
                        reason="idempotent_reuse",
                        reservation=UsageReservation(
                            reservation_id=existing.reservation_id,
                            provider_id=existing.provider_id,
                            model_id=existing.model_id,
                            usage_date=existing.usage_date,
                            reserved_tokens=existing.reserved_tokens,
                            event_key=existing.event_key,
                            expires_at=existing.expires_at,
                        ),
                        provider_summary=summary,
                        global_confirmed_tokens=global_conf,
                        global_reserved_tokens=global_res,
                    )

            per_tokens, per_reqs, global_res = self._active_holds_for_day(target_date)
            global_conf = sum(
                c.confirmed_tokens
                for (d, _), c in self._daily.items()
                if d == target_date
            )
            summary = self._summary_for_locked(target_date, provider_id)

            if global_token_budget is not None and (
                global_conf + global_res + est > global_token_budget
            ):
                return ReservationOutcome(
                    allowed=False,
                    reason="global_budget_exhausted",
                    provider_summary=summary,
                    global_confirmed_tokens=global_conf,
                    global_reserved_tokens=global_res,
                )

            if provider_token_budget is not None and (
                summary.confirmed_tokens + per_tokens.get(provider_id, 0) + est
                > provider_token_budget
            ):
                return ReservationOutcome(
                    allowed=False,
                    reason="provider_budget_exhausted",
                    provider_summary=summary,
                    global_confirmed_tokens=global_conf,
                    global_reserved_tokens=global_res,
                )

            if provider_request_limit is not None and (
                summary.requests_today + per_reqs.get(provider_id, 0) + 1
                > provider_request_limit
            ):
                return ReservationOutcome(
                    allowed=False,
                    reason="provider_request_limit_exhausted",
                    provider_summary=summary,
                    global_confirmed_tokens=global_conf,
                    global_reserved_tokens=global_res,
                )

            res_id = str(uuid.uuid4())
            expires_at = self._clock() + ttl
            rec = _MemReservation(
                reservation_id=res_id,
                usage_date=target_date,
                provider_id=provider_id,
                model_id=model_id,
                reserved_tokens=est,
                event_key=clean_event_key,
                expires_at=expires_at,
            )
            self._reservations[res_id] = rec
            self._event_to_reservation[clean_event_key] = res_id
            updated_summary = self._summary_for_locked(target_date, provider_id)

            return ReservationOutcome(
                allowed=True,
                reservation=UsageReservation(
                    reservation_id=res_id,
                    provider_id=provider_id,
                    model_id=model_id,
                    usage_date=target_date,
                    reserved_tokens=est,
                    event_key=clean_event_key,
                    expires_at=expires_at,
                ),
                provider_summary=updated_summary,
                global_confirmed_tokens=global_conf,
                global_reserved_tokens=global_res + est,
            )

    def reconcile_usage(
        self,
        *,
        reservation: Optional[UsageReservation],
        usage: ProviderUsage,
        event_key: Optional[str] = None,
    ) -> ProviderUsageSummary:
        target_date = (
            reservation.usage_date if reservation is not None else self.current_utc_date()
        )
        dedupe_event = (
            (event_key or "").strip()
            or (reservation.event_key if reservation is not None else "")
        ).strip()
        req_id = (usage.request_id or "").strip()

        with self._lock:
            is_duplicate = False
            if dedupe_event and dedupe_event in self._seen_events:
                is_duplicate = True
            elif req_id and (usage.provider_id, req_id) in self._seen_requests:
                is_duplicate = True

            prompt_tokens = max(int(usage.prompt_tokens), 0)
            completion_tokens = max(int(usage.completion_tokens), 0)
            failed = usage.status != "success"

            if reservation is not None and reservation.reservation_id in self._reservations:
                res = self._reservations[reservation.reservation_id]
                if res.status == "reserved":
                    res.status = (
                        "committed"
                        if (not failed or (prompt_tokens + completion_tokens) > 0)
                        else "released"
                    )

            if not is_duplicate:
                if dedupe_event:
                    self._seen_events.add(dedupe_event)
                if req_id:
                    self._seen_requests.add((usage.provider_id, req_id))

                key = (target_date, usage.provider_id)
                counter = self._daily.get(key)
                if counter is None:
                    counter = _MemDailyCounter(
                        last_reset_at=utc_day_start_iso(target_date)
                    )
                    self._daily[key] = counter
                counter.model_id = usage.model_id
                counter.prompt_tokens += prompt_tokens
                counter.completion_tokens += completion_tokens
                counter.requests_today += 1
                if failed:
                    counter.failed_requests_today += 1

            return self._summary_for_locked(target_date, usage.provider_id)

    def release_reservation(self, reservation: UsageReservation) -> None:
        with self._lock:
            rec = self._reservations.get(reservation.reservation_id)
            if rec is not None and rec.status == "reserved":
                rec.status = "released"


class SupabaseProviderUsageStore(ProviderUsageStore):
    """Authoritative PostgreSQL-backed usage store via Supabase PostgREST RPCs."""

    def __init__(
        self,
        client: SupabaseRestClient,
        clock: Callable[[], float] = time.time,
    ) -> None:
        super().__init__(clock=clock)
        self.client = client

    @property
    def is_persistent(self) -> bool:
        return True

    def load_daily_summary(
        self, usage_date: Optional[str] = None
    ) -> Dict[str, ProviderUsageSummary]:
        target_date = usage_date or self.current_utc_date()
        try:
            raw = self.client.rpc(
                "get_ai_usage_summary", {"p_usage_date": target_date}
            )
        except SupabasePersistenceError as exc:
            raise UsageStoreError(f"Failed to load persistent AI usage: {exc}") from exc

        rows = raw if isinstance(raw, list) else ([raw] if isinstance(raw, dict) else [])
        out: Dict[str, ProviderUsageSummary] = {}
        for item in rows:
            if not isinstance(item, dict) or not item.get("provider_id"):
                continue
            pid = str(item["provider_id"])
            out[pid] = ProviderUsageSummary(
                provider_id=pid,
                model_id=str(item.get("model_id") or ""),
                usage_date=str(item.get("usage_date") or target_date),
                prompt_tokens=int(item.get("prompt_tokens", 0) or 0),
                completion_tokens=int(item.get("completion_tokens", 0) or 0),
                confirmed_tokens=int(item.get("confirmed_tokens", 0) or 0),
                reserved_tokens=int(item.get("reserved_tokens", 0) or 0),
                requests_today=int(item.get("requests_today", 0) or 0),
                reserved_requests=int(item.get("reserved_requests", 0) or 0),
                failed_requests_today=int(item.get("failed_requests_today", 0) or 0),
                last_reset_at=(
                    str(item["last_reset_at"])
                    if item.get("last_reset_at") is not None
                    else utc_day_start_iso(target_date)
                ),
            )
        return out

    def reserve_budget(
        self,
        *,
        provider_id: str,
        model_id: str,
        estimated_tokens: int,
        provider_token_budget: Optional[int],
        global_token_budget: Optional[int],
        provider_request_limit: Optional[int],
        event_key: Optional[str] = None,
        ttl_seconds: int = 120,
    ) -> ReservationOutcome:
        target_date = self.current_utc_date()
        clean_event_key = (event_key or "").strip() or f"res:{uuid.uuid4()}"
        est = max(int(estimated_tokens), 0)
        ttl = max(int(ttl_seconds), 1)
        params = {
            "p_usage_date": target_date,
            "p_provider_id": provider_id,
            "p_model_id": model_id,
            "p_estimated_tokens": est,
            "p_provider_token_budget": -1 if provider_token_budget is None else int(provider_token_budget),
            "p_global_token_budget": -1 if global_token_budget is None else int(global_token_budget),
            "p_provider_request_limit": -1 if provider_request_limit is None else int(provider_request_limit),
            "p_ttl_seconds": ttl,
            "p_event_key": clean_event_key,
        }
        try:
            raw = self.client.rpc("reserve_ai_quota", params)
        except SupabasePersistenceError as exc:
            raise UsageStoreError(f"Failed to reserve AI quota: {exc}") from exc

        row = raw[0] if isinstance(raw, list) and raw else (raw if isinstance(raw, dict) else None)
        if not isinstance(row, dict) or "allowed" not in row:
            raise UsageStoreError(
                f"Invalid RPC response from reserve_ai_quota: {raw!r}"
            )

        summary = ProviderUsageSummary(
            provider_id=provider_id,
            model_id=model_id,
            usage_date=str(row.get("usage_date") or target_date),
            confirmed_tokens=int(row.get("provider_confirmed_tokens", 0) or 0),
            reserved_tokens=int(row.get("provider_reserved_tokens", 0) or 0),
            requests_today=int(row.get("provider_requests", 0) or 0),
            last_reset_at=utc_day_start_iso(target_date),
        )
        allowed = bool(row["allowed"])
        res_id = row.get("reservation_id")
        reservation = (
            UsageReservation(
                reservation_id=str(res_id),
                provider_id=provider_id,
                model_id=model_id,
                usage_date=target_date,
                reserved_tokens=int(row.get("reserved_tokens", est) or 0),
                event_key=clean_event_key,
                expires_at=self._clock() + ttl,
            )
            if allowed and res_id
            else None
        )
        return ReservationOutcome(
            allowed=allowed,
            reason=str(row["reason"]) if row.get("reason") else None,
            reservation=reservation,
            provider_summary=summary,
            global_confirmed_tokens=int(row.get("global_confirmed_tokens", 0) or 0),
            global_reserved_tokens=int(row.get("global_reserved_tokens", 0) or 0),
        )

    def reconcile_usage(
        self,
        *,
        reservation: Optional[UsageReservation],
        usage: ProviderUsage,
        event_key: Optional[str] = None,
    ) -> ProviderUsageSummary:
        target_date = (
            reservation.usage_date if reservation is not None else self.current_utc_date()
        )
        dedupe_event = (
            (event_key or "").strip()
            or (reservation.event_key if reservation is not None else "")
        ).strip() or None
        params = {
            "p_reservation_id": reservation.reservation_id if reservation is not None else None,
            "p_provider_id": usage.provider_id,
            "p_model_id": usage.model_id,
            "p_prompt_tokens": max(int(usage.prompt_tokens), 0),
            "p_completion_tokens": max(int(usage.completion_tokens), 0),
            "p_status": usage.status,
            "p_failure_category": usage.failure_category.value if usage.failure_category else None,
            "p_duration_ms": max(int(usage.duration_ms), 0),
            "p_prompt_version": usage.prompt_version,
            "p_request_id": usage.request_id,
            "p_event_key": dedupe_event,
            "p_usage_date": target_date,
        }
        try:
            raw = self.client.rpc("reconcile_ai_quota", params)
        except SupabasePersistenceError as exc:
            raise UsageStoreError(f"Failed to reconcile AI usage: {exc}") from exc

        row = raw[0] if isinstance(raw, list) and raw else (raw if isinstance(raw, dict) else None)
        if not isinstance(row, dict):
            raise UsageStoreError(f"Invalid RPC response from reconcile_ai_quota: {raw!r}")

        return ProviderUsageSummary(
            provider_id=str(row.get("provider_id") or usage.provider_id),
            model_id=str(row.get("model_id") or usage.model_id),
            usage_date=str(row.get("usage_date") or target_date),
            prompt_tokens=int(row.get("prompt_tokens", 0) or 0),
            completion_tokens=int(row.get("completion_tokens", 0) or 0),
            confirmed_tokens=int(row.get("confirmed_tokens", 0) or 0),
            reserved_tokens=0,
            requests_today=int(row.get("requests_today", 0) or 0),
            failed_requests_today=int(row.get("failed_requests_today", 0) or 0),
            last_reset_at=(
                str(row["last_reset_at"])
                if row.get("last_reset_at") is not None
                else utc_day_start_iso(target_date)
            ),
        )

    def release_reservation(self, reservation: UsageReservation) -> None:
        try:
            self.client.rpc(
                "release_ai_quota_reservation",
                {"p_reservation_id": reservation.reservation_id},
            )
        except SupabasePersistenceError as exc:
            raise UsageStoreError(f"Failed to release AI quota reservation: {exc}") from exc
