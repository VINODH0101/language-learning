"""Tests for persistent AI provider usage tracking, atomic quotas, and migration 018."""

from __future__ import annotations

import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pytest

from engine.ai import (
    ContentGenerationEngine,
    ContentType,
    DEFAULT_GLOBAL_DAILY_TOKEN_BUDGET,
    DEFAULT_MAX_TOKENS_PER_REQUEST,
    DEFAULT_PROVIDER_DAILY_REQUEST_LIMIT,
    DEFAULT_PROVIDER_DAILY_TOKEN_BUDGET,
    DefaultProviderRouter,
    FailureCategory,
    GeminiProvider,
    GenerationContext,
    GenerationTask,
    GroqProvider,
    InMemoryProviderUsageStore,
    LanguageContext,
    ProviderConfig,
    ProviderQuotaConfig,
    ProviderUsage,
    SupabaseProviderUsageStore,
    SupabaseRestClient,
    TaskType,
    UsageStoreError,
    build_default_provider_router,
)
from engine.ai.providers.http import ProviderHttpError
from engine.api import (
    AdminContentService,
    ContentAccessService,
    DiscoveryAccessService,
    HttpApiRouter,
    InMemoryContentRepository,
    SupabaseAdminAuthorizer,
)
from engine.ai import DiscoveryManager
from engine.ai.scheduling import InMemoryJobStore, GenerationScheduler
from engine.models.enums import ExplanationLanguage, Language


def _make_task(idx: int = 1, content_type: str = "story") -> GenerationTask:
    return GenerationTask(
        idempotency_key=f"quota-task-{idx}",
        task_type=TaskType.GENERATE_CONTENT,
        context=GenerationContext(
            content_type=ContentType(content_type),
            language=LanguageContext(
                target_language=Language.PORTUGUESE,
                explanation_language=ExplanationLanguage.EN,
            ),
            cefr_level="B1",
            topic=f"topic-{idx}",
        ),
        schema_name=content_type,
    )


def _story_json() -> str:
    return json.dumps(
        {
            "narrative": "Uma história curta no café da manhã.",
            "comprehension_questions": [{"question": "Quando?", "answer": "De manhã."}],
        }
    )


def _gemini_ok(prompt_tokens: int = 20, completion_tokens: int = 30, req_id: Optional[str] = None):
    def _fn(**kw) -> Dict[str, Any]:
        return {
            "responseId": req_id or f"gem-{uuid.uuid4().hex[:8]}",
            "candidates": [{"content": {"parts": [{"text": _story_json()}]}}],
            "usageMetadata": {
                "promptTokenCount": prompt_tokens,
                "candidatesTokenCount": completion_tokens,
            },
        }

    return _fn


def _openai_ok(prompt_tokens: int = 25, completion_tokens: int = 35, req_id: Optional[str] = None):
    def _fn(**kw) -> Dict[str, Any]:
        return {
            "id": req_id or f"oa-{uuid.uuid4().hex[:8]}",
            "choices": [{"message": {"content": _story_json()}}],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
            },
        }

    return _fn


class FakeAtomicQuotaPgServer:
    """Thread-safe simulator of migration 018 PostgreSQL tables & advisory-locked RPCs."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self.usage_rows: List[Dict[str, Any]] = []
        self.daily_rows: Dict[tuple[str, str], Dict[str, Any]] = {}
        self.reservations: Dict[str, Dict[str, Any]] = {}

    def _expire_locked(self, usage_date: str) -> None:
        now = self._clock()
        for res in self.reservations.values():
            if (
                res["usage_date"] == usage_date
                and res["status"] == "reserved"
                and res["expires_at"] <= now
            ):
                res["status"] = "expired"

    def _reserved_totals_locked(self, usage_date: str) -> tuple[Dict[str, int], Dict[str, int], int]:
        per_tokens: Dict[str, int] = {}
        per_reqs: Dict[str, int] = {}
        global_res = 0
        for res in self.reservations.values():
            if res["usage_date"] == usage_date and res["status"] == "reserved":
                pid = res["provider_id"]
                per_tokens[pid] = per_tokens.get(pid, 0) + res["reserved_tokens"]
                per_reqs[pid] = per_reqs.get(pid, 0) + 1
                global_res += res["reserved_tokens"]
        return per_tokens, per_reqs, global_res

    def __call__(
        self,
        *,
        url: str,
        method: str,
        headers: Dict[str, str],
        payload: Any,
        timeout: float,
    ) -> Any:
        assert "Bearer " in headers.get("Authorization", "")
        if "/rest/v1/rpc/reserve_ai_quota" in url:
            return self._rpc_reserve(payload)
        if "/rest/v1/rpc/reconcile_ai_quota" in url:
            return self._rpc_reconcile(payload)
        if "/rest/v1/rpc/release_ai_quota_reservation" in url:
            return self._rpc_release(payload)
        if "/rest/v1/rpc/get_ai_usage_summary" in url:
            return self._rpc_summary(payload)
        raise AssertionError(f"Unexpected PostgREST call: {method} {url}")

    def _rpc_reserve(self, p: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            day = p["p_usage_date"]
            pid = p["p_provider_id"]
            est = max(int(p.get("p_estimated_tokens") or 0), 0)
            ttl = max(int(p.get("p_ttl_seconds") or 120), 1)
            event_key = (p.get("p_event_key") or "").strip() or None
            prov_budget = int(p["p_provider_token_budget"])
            global_budget = int(p["p_global_token_budget"])
            req_limit = int(p["p_provider_request_limit"])

            self._expire_locked(day)

            if event_key:
                for res in self.reservations.values():
                    if res["usage_event_key"] == event_key and res["status"] == "reserved":
                        return {
                            "allowed": True,
                            "reason": "idempotent_reuse",
                            "reservation_id": res["id"],
                            "usage_date": day,
                            "provider_id": pid,
                            "reserved_tokens": res["reserved_tokens"],
                        }

            per_tok, per_req, global_res = self._reserved_totals_locked(day)
            daily = self.daily_rows.get((day, pid), {})
            prov_conf = daily.get("prompt_tokens", 0) + daily.get("completion_tokens", 0)
            prov_reqs = daily.get("request_count", 0)
            global_conf = sum(
                r["prompt_tokens"] + r["completion_tokens"]
                for (d, _), r in self.daily_rows.items()
                if d == day
            )

            if global_budget >= 0 and (global_conf + global_res + est) > global_budget:
                return {
                    "allowed": False,
                    "reason": "global_budget_exhausted",
                    "usage_date": day,
                    "provider_id": pid,
                    "provider_confirmed_tokens": prov_conf,
                    "provider_reserved_tokens": per_tok.get(pid, 0),
                    "provider_requests": prov_reqs,
                    "global_confirmed_tokens": global_conf,
                    "global_reserved_tokens": global_res,
                }
            if prov_budget >= 0 and (prov_conf + per_tok.get(pid, 0) + est) > prov_budget:
                return {
                    "allowed": False,
                    "reason": "provider_budget_exhausted",
                    "usage_date": day,
                    "provider_id": pid,
                    "provider_confirmed_tokens": prov_conf,
                    "provider_reserved_tokens": per_tok.get(pid, 0),
                    "provider_requests": prov_reqs,
                    "global_confirmed_tokens": global_conf,
                    "global_reserved_tokens": global_res,
                }
            if req_limit >= 0 and (prov_reqs + per_req.get(pid, 0) + 1) > req_limit:
                return {
                    "allowed": False,
                    "reason": "provider_request_limit_exhausted",
                    "usage_date": day,
                    "provider_id": pid,
                    "provider_confirmed_tokens": prov_conf,
                    "provider_reserved_tokens": per_tok.get(pid, 0),
                    "provider_requests": prov_reqs,
                    "global_confirmed_tokens": global_conf,
                    "global_reserved_tokens": global_res,
                }

            res_id = str(uuid.uuid4())
            self.reservations[res_id] = {
                "id": res_id,
                "usage_date": day,
                "provider_id": pid,
                "model_id": p.get("p_model_id", ""),
                "reserved_tokens": est,
                "status": "reserved",
                "usage_event_key": event_key,
                "expires_at": self._clock() + ttl,
            }
            return {
                "allowed": True,
                "reason": None,
                "reservation_id": res_id,
                "usage_date": day,
                "provider_id": pid,
                "reserved_tokens": est,
                "provider_confirmed_tokens": prov_conf,
                "provider_reserved_tokens": per_tok.get(pid, 0) + est,
                "provider_requests": prov_reqs,
                "global_confirmed_tokens": global_conf,
                "global_reserved_tokens": global_res + est,
            }

    def _rpc_reconcile(self, p: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            day = p["p_usage_date"]
            pid = p["p_provider_id"]
            model = p.get("p_model_id") or ""
            pt = max(int(p.get("p_prompt_tokens") or 0), 0)
            ct = max(int(p.get("p_completion_tokens") or 0), 0)
            status = p.get("p_status") or "success"
            event_key = (p.get("p_event_key") or "").strip() or None
            req_id = (p.get("p_request_id") or "").strip() or None
            res_id = p.get("p_reservation_id")

            duplicate = False
            for row in self.usage_rows:
                if event_key and row.get("usage_event_key") == event_key:
                    duplicate = True
                    break
                if req_id and row.get("provider_id") == pid and row.get("request_id") == req_id:
                    duplicate = True
                    break

            if res_id and str(res_id) in self.reservations:
                res = self.reservations[str(res_id)]
                if res["status"] == "reserved":
                    res["status"] = "committed" if (status == "success" or (pt + ct) > 0) else "released"

            if not duplicate:
                self.usage_rows.append(
                    {
                        "usage_date": day,
                        "provider_id": pid,
                        "model_id": model,
                        "prompt_tokens": pt,
                        "completion_tokens": ct,
                        "status": status,
                        "failure_category": p.get("p_failure_category"),
                        "request_id": req_id,
                        "usage_event_key": event_key,
                    }
                )
                key = (day, pid)
                cur = self.daily_rows.setdefault(
                    key,
                    {
                        "usage_date": day,
                        "provider_id": pid,
                        "model_id": model,
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "request_count": 0,
                        "failed_request_count": 0,
                        "last_reset_at": f"{day}T00:00:00+00:00",
                    },
                )
                cur["model_id"] = model
                cur["prompt_tokens"] += pt
                cur["completion_tokens"] += ct
                cur["request_count"] += 1
                if status != "success":
                    cur["failed_request_count"] += 1

            row = self.daily_rows.get((day, pid), {})
            return {
                "duplicate": duplicate,
                "usage_date": day,
                "provider_id": pid,
                "model_id": row.get("model_id", model),
                "prompt_tokens": row.get("prompt_tokens", 0),
                "completion_tokens": row.get("completion_tokens", 0),
                "confirmed_tokens": row.get("prompt_tokens", 0) + row.get("completion_tokens", 0),
                "requests_today": row.get("request_count", 0),
                "failed_requests_today": row.get("failed_request_count", 0),
                "last_reset_at": row.get("last_reset_at", f"{day}T00:00:00+00:00"),
            }

    def _rpc_release(self, p: Dict[str, Any]) -> bool:
        with self._lock:
            res_id = str(p.get("p_reservation_id") or "")
            res = self.reservations.get(res_id)
            if res and res["status"] == "reserved":
                res["status"] = "released"
                return True
            return False

    def _rpc_summary(self, p: Dict[str, Any]) -> List[Dict[str, Any]]:
        with self._lock:
            day = p["p_usage_date"]
            self._expire_locked(day)
            per_tok, per_req, _ = self._reserved_totals_locked(day)
            pids = {pid for (d, pid) in self.daily_rows if d == day} | set(per_tok.keys())
            out = []
            for pid in sorted(pids):
                d = self.daily_rows.get((day, pid), {})
                pt = d.get("prompt_tokens", 0)
                ct = d.get("completion_tokens", 0)
                out.append(
                    {
                        "usage_date": day,
                        "provider_id": pid,
                        "model_id": d.get("model_id", ""),
                        "prompt_tokens": pt,
                        "completion_tokens": ct,
                        "confirmed_tokens": pt + ct,
                        "reserved_tokens": per_tok.get(pid, 0),
                        "requests_today": d.get("request_count", 0),
                        "reserved_requests": per_req.get(pid, 0),
                        "failed_requests_today": d.get("failed_request_count", 0),
                        "last_reset_at": d.get("last_reset_at", f"{day}T00:00:00+00:00"),
                    }
                )
            return out


def _make_store(server: FakeAtomicQuotaPgServer, clock: Callable[[], float] = time.time) -> SupabaseProviderUsageStore:
    client = SupabaseRestClient("https://example.supabase.co", "service-key", rest_fn=server)
    return SupabaseProviderUsageStore(client, clock=clock)


# --- 1. Usage restoration after router restart ----------------------------


def test_usage_restored_after_router_restart():
    now = [1_700_000_000.0]
    server = FakeAtomicQuotaPgServer(clock=lambda: now[0])
    quotas = ProviderQuotaConfig(
        gemini_daily_token_budget=1000,
        groq_daily_token_budget=1000,
        deepseek_daily_token_budget=1000,
        global_daily_token_budget=2000,
        max_tokens_per_request=200,
    )

    router1 = DefaultProviderRouter(usage_store=_make_store(server, lambda: now[0]), quota_config=quotas)
    router1.register(
        GeminiProvider(api_key="k", http_fn=_gemini_ok(prompt_tokens=40, completion_tokens=60, req_id="req-1")),
        ProviderConfig(provider_id="gemini"),
        "gemini-1.5-flash",
    )
    outcome1 = ContentGenerationEngine(router=router1).generate(_make_task(1))
    assert outcome1.success is True

    # Simulate fresh process restart: brand new router + store pointing at same Supabase DB.
    router2 = DefaultProviderRouter(usage_store=_make_store(server, lambda: now[0]), quota_config=quotas)
    router2.register(
        GeminiProvider(api_key="k", http_fn=_gemini_ok()),
        ProviderConfig(provider_id="gemini"),
        "gemini-1.5-flash",
    )
    snap = router2.snapshot()[0]
    assert snap["used_tokens_today"] == 100
    assert snap["prompt_tokens_today"] == 40
    assert snap["completion_tokens_today"] == 60
    assert snap["requests_today"] == 1
    assert snap["remaining_tokens"] == 900
    assert snap["budget_exhausted"] is False


# --- 2, 3, 6, 7: Provider & Global budget enforcement + fallback ----------


def test_provider_budget_exhausted_falls_back_to_next_provider():
    now = [1_700_000_000.0]
    server = FakeAtomicQuotaPgServer(clock=lambda: now[0])
    quotas = ProviderQuotaConfig(
        gemini_daily_token_budget=350,  # allows 1 small request (~230 reserve -> 250 used), blocks 2nd
        groq_daily_token_budget=5000,
        global_daily_token_budget=10_000,
        max_tokens_per_request=50,
    )

    gem_calls = []
    groq_calls = []

    def _gem(**kw):
        gem_calls.append(1)
        return _gemini_ok(100, 150)(**kw)

    def _groq(**kw):
        groq_calls.append(1)
        return _openai_ok(20, 30)(**kw)

    router = DefaultProviderRouter(usage_store=_make_store(server, lambda: now[0]), quota_config=quotas)
    router.register(GeminiProvider(api_key="gk", http_fn=_gem), ProviderConfig(provider_id="gemini"), "gemini-1.5-flash")
    router.register(GroqProvider(api_key="qk", http_fn=_groq), ProviderConfig(provider_id="groq"), "llama-3.3-70b-versatile")

    engine = ContentGenerationEngine(router=router)
    first = engine.generate(_make_task(1))
    assert first.success is True and first.draft.provider == "gemini"
    assert len(gem_calls) == 1

    # Second request exceeds Gemini remaining (10 < reserve) -> skips Gemini cleanly and uses Groq!
    second = engine.generate(_make_task(2))
    assert second.success is True
    assert second.draft is not None and second.draft.provider == "groq"
    assert second.used_fallback is False
    assert len(gem_calls) == 1  # No extra request sent to exhausted Gemini!
    assert len(groq_calls) == 1


def test_global_budget_exhaustion_stops_ai_generation_without_silent_fallback():
    now = [1_700_000_000.0]
    server = FakeAtomicQuotaPgServer(clock=lambda: now[0])
    quotas = ProviderQuotaConfig(
        gemini_daily_token_budget=5000,
        groq_daily_token_budget=5000,
        global_daily_token_budget=350,
        max_tokens_per_request=60,
    )
    calls = []

    def _gem(**kw):
        calls.append("gemini")
        return _gemini_ok(100, 150)(**kw)  # 250 tokens used -> only 100 left globally (< next reserve)

    def _groq(**kw):
        calls.append("groq")
        return _openai_ok(10, 10)(**kw)

    router = DefaultProviderRouter(usage_store=_make_store(server, lambda: now[0]), quota_config=quotas)
    router.register(GeminiProvider(api_key="gk", http_fn=_gem), ProviderConfig(provider_id="gemini"), "gemini-1.5-flash")
    router.register(GroqProvider(api_key="qk", http_fn=_groq), ProviderConfig(provider_id="groq"), "llama-3.3-70b-versatile")

    engine = ContentGenerationEngine(router=router)
    first = engine.generate(_make_task(1))
    assert first.success is True
    assert calls == ["gemini"]

    # Next generation fails global budget reservation -> stops immediately, no provider HTTP calls, no silent fallback!
    second = engine.generate(_make_task(2))
    assert second.success is False
    assert second.failure == FailureCategory.BUDGET_EXHAUSTED
    assert second.used_fallback is False
    assert second.attempted_providers == []
    assert calls == ["gemini"]  # Strictly 0 external requests after global budget exhaustion!

    # Explicit opt-in allows deterministic fallback cleanly when desired.
    opt_in_engine = ContentGenerationEngine(
        router=router, allow_fallback_on_budget_exhausted=True
    )
    third = opt_in_engine.generate(_make_task(3))
    assert third.success is True
    assert third.used_fallback is True
    assert third.draft.provider == "deterministic"


# --- 4, 5: Zero / missing / invalid quota configuration --------------------


def test_missing_vs_zero_and_invalid_quota_configuration(monkeypatch: pytest.MonkeyPatch):
    for var in (
        "GEMINI_API_KEY",
        "GEMINI_DAILY_TOKEN_BUDGET",
        "GROQ_DAILY_TOKEN_BUDGET",
        "DEEPSEEK_DAILY_TOKEN_BUDGET",
        "AI_GLOBAL_DAILY_TOKEN_BUDGET",
        "AI_MAX_REQUESTS_PER_DAY",
        "AI_MAX_TOKENS_PER_REQUEST",
        "AI_ALLOW_UNLIMITED_BUDGET",
    ):
        monkeypatch.delenv(var, raising=False)

    # Missing config -> finite safe defaults (never unlimited!).
    defaults = ProviderQuotaConfig.from_env()
    assert defaults.gemini_daily_token_budget == DEFAULT_PROVIDER_DAILY_TOKEN_BUDGET
    assert defaults.global_daily_token_budget == DEFAULT_GLOBAL_DAILY_TOKEN_BUDGET
    assert defaults.gemini_max_requests_per_day == DEFAULT_PROVIDER_DAILY_REQUEST_LIMIT
    assert defaults.max_tokens_per_request == DEFAULT_MAX_TOKENS_PER_REQUEST

    # Explicit zero budget blocks generation immediately (0 != unlimited).
    monkeypatch.setenv("GEMINI_API_KEY", "gm-k")
    monkeypatch.setenv("GEMINI_DAILY_TOKEN_BUDGET", "0")
    router_zero = build_default_provider_router()
    assert router_zero.is_budget_exhausted("gemini") is True
    snap_zero = router_zero.snapshot()[0]
    assert snap_zero["daily_budget_tokens"] == 0
    assert snap_zero["remaining_tokens"] == 0
    assert snap_zero["budget_exhausted"] is True

    # Invalid negative, non-numeric, or unapproved 'unlimited' fail loudly.
    for bad in ("-10", "abc", "999999999999", "unlimited"):
        monkeypatch.setenv("GEMINI_DAILY_TOKEN_BUDGET", bad)
        with pytest.raises(ValueError):
            ProviderQuotaConfig.from_env()

    # Deliberate unlimited requires explicit opt-in flag.
    monkeypatch.setenv("AI_ALLOW_UNLIMITED_BUDGET", "true")
    monkeypatch.setenv("GEMINI_DAILY_TOKEN_BUDGET", "unlimited")
    unlimited_cfg = ProviderQuotaConfig.from_env()
    assert unlimited_cfg.gemini_daily_token_budget is None


# --- 8, 9, 10, 11, 12: Reconciliation, failed requests, expiry, dedupe -----


def test_reconciliation_failed_requests_expiry_and_duplicate_protection():
    now = [1_700_000_000.0]
    server = FakeAtomicQuotaPgServer(clock=lambda: now[0])
    store = _make_store(server, lambda: now[0])
    quotas = ProviderQuotaConfig(
        gemini_daily_token_budget=500,
        groq_daily_token_budget=500,
        global_daily_token_budget=1000,
        max_tokens_per_request=200,
        reservation_ttl_seconds=30,
    )

    # 8. Reconciliation releases unused hold cleanly.
    res = store.reserve_budget(
        provider_id="gemini",
        model_id="gemini-1.5-flash",
        estimated_tokens=200,
        provider_token_budget=500,
        global_token_budget=1000,
        provider_request_limit=10,
        event_key="evt-1",
    )
    assert res.allowed is True
    assert store.load_daily_summary()["gemini"].reserved_tokens == 200
    summary = store.reconcile_usage(
        reservation=res.reservation,
        usage=ProviderUsage(
            provider_id="gemini",
            model_id="gemini-1.5-flash",
            prompt_version="default",
            request_id="req-reconcile-1",
            prompt_tokens=30,
            completion_tokens=20,
            status="success",
        ),
        event_key="evt-1",
    )
    assert summary.confirmed_tokens == 50
    assert store.load_daily_summary()["gemini"].reserved_tokens == 0

    # 12. Duplicate event / request_id is ignored cleanly (never double counts!).
    summary_dup = store.reconcile_usage(
        reservation=None,
        usage=ProviderUsage(
            provider_id="gemini",
            model_id="gemini-1.5-flash",
            prompt_version="default",
            request_id="req-reconcile-1",
            prompt_tokens=30,
            completion_tokens=20,
            status="success",
        ),
        event_key="evt-1",
    )
    assert summary_dup.confirmed_tokens == 50
    assert summary_dup.requests_today == 1

    # 9. Failed request WITH tokens records actual tokens; failed request WITHOUT releases full hold.
    router = DefaultProviderRouter(usage_store=store, quota_config=quotas)
    router.register(
        GeminiProvider(
            api_key="gk",
            http_fn=lambda **kw: {
                "responseId": "gem-bad-json",
                "candidates": [{"content": {"parts": [{"text": "not valid json"}]}}],
                "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 8},
            },
        ),
        ProviderConfig(provider_id="gemini"),
        "gemini-1.5-flash",
    )
    router.register(
        GroqProvider(
            api_key="qk",
            http_fn=lambda **kw: (_ for _ in ()).throw(
                ProviderHttpError(FailureCategory.TIMEOUT, "timeout")
            ),
        ),
        ProviderConfig(provider_id="groq"),
        "llama-3.3-70b-versatile",
    )
    ContentGenerationEngine(router=router).generate(_make_task(2))
    summaries = store.load_daily_summary()
    assert summaries["gemini"].confirmed_tokens == 70  # 50 + (12+8 from failed response)
    assert summaries["gemini"].failed_requests_today == 1
    assert summaries["gemini"].reserved_tokens == 0
    assert summaries["groq"].confirmed_tokens == 0
    assert summaries["groq"].failed_requests_today == 1
    assert summaries["groq"].reserved_tokens == 0

    # 10 & 11. Explicit release + expired reservation recovery after process crash.
    crashed_res = store.reserve_budget(
        provider_id="groq",
        model_id="llama-3.3-70b-versatile",
        estimated_tokens=300,
        provider_token_budget=500,
        global_token_budget=1000,
        provider_request_limit=10,
        event_key="evt-crash",
        ttl_seconds=30,
    )
    assert crashed_res.allowed is True
    assert store.load_daily_summary()["groq"].reserved_tokens == 300
    now[0] += 31.0  # TTL elapsed -> reservation recovered cleanly!
    recovered = store.load_daily_summary()["groq"]
    assert recovered.reserved_tokens == 0

    # Explicit manual release frees hold immediately.
    manual_res = store.reserve_budget(
        provider_id="groq",
        model_id="llama-3.3-70b-versatile",
        estimated_tokens=300,
        provider_token_budget=500,
        global_token_budget=1000,
        provider_request_limit=10,
        event_key="evt-manual",
    )
    assert store.load_daily_summary()["groq"].reserved_tokens == 300
    store.release_reservation(manual_res.reservation)
    assert store.load_daily_summary()["groq"].reserved_tokens == 0


# --- 13, 14: Concurrency safety & multi-instance shared quota -------------


def test_concurrent_reservations_and_multiple_instances_cannot_exceed_budget():
    now = [1_700_000_000.0]
    server = FakeAtomicQuotaPgServer(clock=lambda: now[0])
    quotas = ProviderQuotaConfig(
        gemini_daily_token_budget=800,
        global_daily_token_budget=800,
        max_tokens_per_request=48,
    )

    def _slow_gem(**kw):
        time.sleep(0.03)
        return _gemini_ok(40, 50)(**kw)

    instance_a = DefaultProviderRouter(usage_store=_make_store(server, lambda: now[0]), quota_config=quotas)
    instance_b = DefaultProviderRouter(usage_store=_make_store(server, lambda: now[0]), quota_config=quotas)
    instance_a.register(GeminiProvider(api_key="k", http_fn=_slow_gem), ProviderConfig(provider_id="gemini"), "gemini-1.5-flash")
    instance_b.register(GeminiProvider(api_key="k", http_fn=_slow_gem), ProviderConfig(provider_id="gemini"), "gemini-1.5-flash")

    def _run(i: int):
        router = instance_a if i % 2 == 0 else instance_b
        return ContentGenerationEngine(router=router).generate(_make_task(i))

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(_run, range(10)))

    succeeded = [o for o in outcomes if o.success]
    rejected = [o for o in outcomes if not o.success]
    assert len(succeeded) >= 2
    assert len(rejected) >= 1
    assert all(o.failure == FailureCategory.BUDGET_EXHAUSTED for o in rejected)

    store = _make_store(server, lambda: now[0])
    final_summary = store.load_daily_summary()["gemini"]
    assert final_summary.confirmed_tokens <= 800
    assert final_summary.confirmed_tokens == len(succeeded) * 90

    # Advancing to the next UTC day opens a fresh quota window automatically.
    now[0] += 86_400.0
    next_day = store.load_daily_summary()
    assert next_day == {}
    next_day_outcome = ContentGenerationEngine(router=instance_a).generate(_make_task(100))
    assert next_day_outcome.success is True


# --- 15, 16: Explicit DB failures, Admin overview visibility, & In-memory ---


def test_supabase_persistence_failure_handled_explicitly_and_in_memory_mode():
    def _broken_pg(**kw):
        raise AssertionError("should not happen")

    from engine.ai.supabase_store import SupabasePersistenceError

    def _raise_pg(**kw):
        raise SupabasePersistenceError("Supabase RPC 503")

    broken_store = SupabaseProviderUsageStore(
        SupabaseRestClient("https://example.supabase.co", "key", rest_fn=_raise_pg)
    )
    with pytest.raises(UsageStoreError):
        broken_store.load_daily_summary()

    # Router initialized during DB outage marks usage_available=False (never fakes zeros!)
    quotas = ProviderQuotaConfig(gemini_daily_token_budget=1000, global_daily_token_budget=1000)
    router = DefaultProviderRouter(usage_store=broken_store, quota_config=quotas)
    router.register(GeminiProvider(api_key="k", http_fn=_gemini_ok()), ProviderConfig(provider_id="gemini"), "gemini-1.5-flash")

    admin_service = AdminContentService(router=router)
    overview = admin_service.overview()
    assert overview.providers[0].usage_available is False
    assert overview.providers[0].used_tokens_today is None
    assert overview.providers[0].remaining_tokens is None
    assert overview.providers[0].usage_error is not None
    assert overview.global_quota is not None
    assert overview.global_quota.usage_available is False
    assert overview.global_quota.used_tokens_today is None

    # HTTP POST generation endpoint surfaces explicit 503 instead of silent untracked AI calls!
    http_router = HttpApiRouter(
        content_service=ContentAccessService(InMemoryContentRepository()),
        discovery_service=DiscoveryAccessService(DiscoveryManager()),
        admin_service=admin_service,
        scheduler=GenerationScheduler(ContentGenerationEngine(router=router), InMemoryJobStore()),
        authorizer=SupabaseAdminAuthorizer(admin_token="adm-tok"),
    )
    status, _, body = http_router.dispatch(
        "POST",
        "/api/admin/generation/run",
        headers={"Authorization": "Bearer adm-tok"},
        body={},
    )
    assert status == 503
    assert body["code"] == "usage_persistence_error"

    # 16. In-memory dev mode works cleanly when Supabase is absent.
    mem_store = InMemoryProviderUsageStore()
    assert mem_store.is_persistent is False
    mem_router = DefaultProviderRouter(
        usage_store=mem_store,
        quota_config=ProviderQuotaConfig(
            gemini_daily_token_budget=500,
            global_daily_token_budget=500,
            max_tokens_per_request=50,
        ),
    )
    mem_router.register(
        GeminiProvider(api_key="k", http_fn=_gemini_ok(20, 30)),
        ProviderConfig(provider_id="gemini"),
        "gemini-1.5-flash",
    )
    ok_res = ContentGenerationEngine(router=mem_router).generate(_make_task(99))
    assert ok_res.success is True
    mem_snap = mem_router.snapshot()[0]
    assert mem_snap["used_tokens_today"] == 50
    assert mem_snap["remaining_tokens"] == 450
    assert mem_snap["requests_today"] == 1
    assert mem_snap["quota_window_utc"] is not None
    assert mem_snap["last_reset_at"] is not None


# --- 17. Migration 018 SQL integrity & rollback ---------------------------


def test_migration_018_sql_and_rollback_integrity():
    mig = Path("supabase/migrations/018_ai_usage_and_quota_enforcement.sql").read_text(
        encoding="utf-8"
    )
    for required in (
        "ALTER TABLE public.ai_provider_usage",
        "CREATE TABLE IF NOT EXISTS public.ai_provider_daily_usage",
        "CREATE TABLE IF NOT EXISTS public.ai_quota_reservations",
        "ENABLE ROW LEVEL SECURITY",
        "pg_advisory_xact_lock",
        "FUNCTION public.reserve_ai_quota",
        "FUNCTION public.reconcile_ai_quota",
        "FUNCTION public.release_ai_quota_reservation",
        "FUNCTION public.get_ai_usage_summary",
        "GRANT EXECUTE ON FUNCTION",
    ):
        assert required in mig

    rb = Path("supabase/migrations/rollback/018_rollback.sql").read_text(encoding="utf-8")
    for drop_stmt in (
        "DROP FUNCTION IF EXISTS public.get_ai_usage_summary",
        "DROP FUNCTION IF EXISTS public.release_ai_quota_reservation",
        "DROP FUNCTION IF EXISTS public.reconcile_ai_quota",
        "DROP FUNCTION IF EXISTS public.reserve_ai_quota",
        "DROP TABLE IF EXISTS public.ai_quota_reservations CASCADE",
        "DROP TABLE IF EXISTS public.ai_provider_daily_usage CASCADE",
    ):
        assert drop_stmt in rb
