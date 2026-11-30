-- ==============================================================================
-- Lexilume — Migration 018: Persistent AI Provider Usage & Atomic Quota Enforcement
--
-- Purpose:
--   1. Preserve existing `public.ai_provider_usage` history while adding UTC quota
--      date partitioning, reservation linkage, and idempotent deduplication keys.
--   2. Add `public.ai_provider_daily_usage` for fast, persistent UTC daily rollups.
--   3. Add `public.ai_quota_reservations` for concurrency-safe pre-request holds
--      with TTL expiry so crashed workers never leak budget permanently.
--   4. Provide transactional PostgreSQL RPCs (`reserve_ai_quota`,
--      `reconcile_ai_quota`, `release_ai_quota_reservation`, `get_ai_usage_summary`)
--      serialized via transaction-scoped advisory locks across all app instances.
-- ==============================================================================

-- ------------------------------------------------------------------------------
-- 1. Extend existing ai_provider_usage without disturbing historical rows
-- ------------------------------------------------------------------------------
ALTER TABLE public.ai_provider_usage
    ADD COLUMN IF NOT EXISTS usage_date DATE,
    ADD COLUMN IF NOT EXISTS reservation_id UUID,
    ADD COLUMN IF NOT EXISTS usage_event_key VARCHAR(200);

UPDATE public.ai_provider_usage
SET usage_date = (created_at AT TIME ZONE 'UTC')::date
WHERE usage_date IS NULL;

ALTER TABLE public.ai_provider_usage
    ALTER COLUMN usage_date SET DEFAULT ((now() AT TIME ZONE 'UTC')::date),
    ALTER COLUMN usage_date SET NOT NULL;

CREATE INDEX IF NOT EXISTS idx_ai_provider_usage_date_provider
    ON public.ai_provider_usage (usage_date DESC, provider_id);

CREATE UNIQUE INDEX IF NOT EXISTS uq_ai_provider_usage_event_key
    ON public.ai_provider_usage (usage_event_key)
    WHERE usage_event_key IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_ai_provider_usage_provider_request
    ON public.ai_provider_usage (provider_id, request_id)
    WHERE request_id IS NOT NULL AND request_id <> '';

-- ------------------------------------------------------------------------------
-- 2. UTC Daily Confirmed Usage Rollup Table
-- ------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.ai_provider_daily_usage (
    usage_date DATE NOT NULL DEFAULT ((now() AT TIME ZONE 'UTC')::date),
    provider_id VARCHAR(50) NOT NULL,
    model_id VARCHAR(100) NOT NULL DEFAULT '',
    prompt_tokens BIGINT NOT NULL DEFAULT 0 CHECK (prompt_tokens >= 0),
    completion_tokens BIGINT NOT NULL DEFAULT 0 CHECK (completion_tokens >= 0),
    request_count INTEGER NOT NULL DEFAULT 0 CHECK (request_count >= 0),
    failed_request_count INTEGER NOT NULL DEFAULT 0 CHECK (failed_request_count >= 0),
    last_reset_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc'::text, now()),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc'::text, now()),
    PRIMARY KEY (usage_date, provider_id)
);

CREATE INDEX IF NOT EXISTS idx_ai_provider_daily_usage_date
    ON public.ai_provider_daily_usage (usage_date DESC);

-- Backfill confirmed totals from existing ai_provider_usage history idempotently.
INSERT INTO public.ai_provider_daily_usage (
    usage_date,
    provider_id,
    model_id,
    prompt_tokens,
    completion_tokens,
    request_count,
    failed_request_count,
    last_reset_at,
    updated_at
)
SELECT
    u.usage_date,
    u.provider_id,
    MAX(u.model_id),
    COALESCE(SUM(u.prompt_tokens), 0),
    COALESCE(SUM(u.completion_tokens), 0),
    COUNT(*)::INTEGER,
    COUNT(*) FILTER (WHERE u.status <> 'success')::INTEGER,
    (u.usage_date::timestamp AT TIME ZONE 'UTC'),
    timezone('utc'::text, now())
FROM public.ai_provider_usage u
GROUP BY u.usage_date, u.provider_id
ON CONFLICT (usage_date, provider_id) DO NOTHING;

-- ------------------------------------------------------------------------------
-- 3. Transactional Quota Reservation Table (crash-safe TTL expiry)
-- ------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.ai_quota_reservations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    usage_date DATE NOT NULL DEFAULT ((now() AT TIME ZONE 'UTC')::date),
    provider_id VARCHAR(50) NOT NULL,
    model_id VARCHAR(100) NOT NULL DEFAULT '',
    reserved_tokens INTEGER NOT NULL CHECK (reserved_tokens >= 0),
    request_count INTEGER NOT NULL DEFAULT 1 CHECK (request_count >= 0),
    status VARCHAR(20) NOT NULL DEFAULT 'reserved'
        CHECK (status IN ('reserved', 'committed', 'released', 'expired')),
    usage_event_key VARCHAR(200),
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc'::text, now()),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc'::text, now())
);

CREATE INDEX IF NOT EXISTS idx_ai_quota_reservations_active
    ON public.ai_quota_reservations (usage_date, status, expires_at);

CREATE INDEX IF NOT EXISTS idx_ai_quota_reservations_provider
    ON public.ai_quota_reservations (usage_date, provider_id, status);

CREATE UNIQUE INDEX IF NOT EXISTS uq_ai_quota_reservations_event_key
    ON public.ai_quota_reservations (usage_event_key)
    WHERE usage_event_key IS NOT NULL;

-- ------------------------------------------------------------------------------
-- 4. Row-Level Security
-- ------------------------------------------------------------------------------
ALTER TABLE public.ai_provider_daily_usage ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ai_quota_reservations ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Admin access on ai_provider_daily_usage" ON public.ai_provider_daily_usage;
CREATE POLICY "Admin access on ai_provider_daily_usage"
    ON public.ai_provider_daily_usage FOR ALL TO authenticated
    USING (public.is_admin() OR auth.jwt() ->> 'role' = 'service_role')
    WITH CHECK (public.is_admin() OR auth.jwt() ->> 'role' = 'service_role');

DROP POLICY IF EXISTS "Service role full access on ai_provider_daily_usage" ON public.ai_provider_daily_usage;
CREATE POLICY "Service role full access on ai_provider_daily_usage"
    ON public.ai_provider_daily_usage FOR ALL TO service_role
    USING (TRUE)
    WITH CHECK (TRUE);

DROP POLICY IF EXISTS "Admin access on ai_quota_reservations" ON public.ai_quota_reservations;
CREATE POLICY "Admin access on ai_quota_reservations"
    ON public.ai_quota_reservations FOR ALL TO authenticated
    USING (public.is_admin() OR auth.jwt() ->> 'role' = 'service_role')
    WITH CHECK (public.is_admin() OR auth.jwt() ->> 'role' = 'service_role');

DROP POLICY IF EXISTS "Service role full access on ai_quota_reservations" ON public.ai_quota_reservations;
CREATE POLICY "Service role full access on ai_quota_reservations"
    ON public.ai_quota_reservations FOR ALL TO service_role
    USING (TRUE)
    WITH CHECK (TRUE);

-- ------------------------------------------------------------------------------
-- 5. Atomic Quota Reservation, Reconciliation & Recovery RPCs
-- ------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.reserve_ai_quota(
    p_usage_date DATE,
    p_provider_id TEXT,
    p_model_id TEXT,
    p_estimated_tokens INTEGER,
    p_provider_token_budget BIGINT,
    p_global_token_budget BIGINT,
    p_provider_request_limit INTEGER,
    p_ttl_seconds INTEGER DEFAULT 120,
    p_event_key TEXT DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
    v_now TIMESTAMPTZ := timezone('utc'::text, now());
    v_est INTEGER := GREATEST(COALESCE(p_estimated_tokens, 0), 0);
    v_ttl INTEGER := GREATEST(COALESCE(p_ttl_seconds, 120), 1);
    v_existing RECORD;
    v_res_id UUID;
    v_prov_confirmed BIGINT := 0;
    v_prov_requests INTEGER := 0;
    v_prov_reserved BIGINT := 0;
    v_prov_reserved_reqs INTEGER := 0;
    v_global_confirmed BIGINT := 0;
    v_global_reserved BIGINT := 0;
BEGIN
    -- Serialize concurrent quota checks across all application instances for this UTC day.
    PERFORM pg_advisory_xact_lock(hashtext('ai_quota:' || p_usage_date::text));

    -- Recover stale/crashed reservations before evaluating available headroom.
    UPDATE public.ai_quota_reservations
    SET status = 'expired',
        updated_at = v_now
    WHERE usage_date = p_usage_date
      AND status = 'reserved'
      AND expires_at <= v_now;

    -- Return existing active reservation idempotently if retried with same event key.
    IF p_event_key IS NOT NULL AND btrim(p_event_key) <> '' THEN
        SELECT id, reserved_tokens, status
        INTO v_existing
        FROM public.ai_quota_reservations
        WHERE usage_event_key = p_event_key
        LIMIT 1;

        IF FOUND AND v_existing.status = 'reserved' THEN
            RETURN jsonb_build_object(
                'allowed', TRUE,
                'reason', 'idempotent_reuse',
                'reservation_id', v_existing.id,
                'usage_date', p_usage_date,
                'provider_id', p_provider_id,
                'reserved_tokens', v_existing.reserved_tokens
            );
        END IF;
    END IF;

    SELECT
        COALESCE(prompt_tokens + completion_tokens, 0),
        COALESCE(request_count, 0)
    INTO v_prov_confirmed, v_prov_requests
    FROM public.ai_provider_daily_usage
    WHERE usage_date = p_usage_date
      AND provider_id = p_provider_id;

    SELECT
        COALESCE(SUM(reserved_tokens), 0),
        COALESCE(SUM(request_count), 0)::INTEGER
    INTO v_prov_reserved, v_prov_reserved_reqs
    FROM public.ai_quota_reservations
    WHERE usage_date = p_usage_date
      AND provider_id = p_provider_id
      AND status = 'reserved';

    SELECT COALESCE(SUM(prompt_tokens + completion_tokens), 0)
    INTO v_global_confirmed
    FROM public.ai_provider_daily_usage
    WHERE usage_date = p_usage_date;

    SELECT COALESCE(SUM(reserved_tokens), 0)
    INTO v_global_reserved
    FROM public.ai_quota_reservations
    WHERE usage_date = p_usage_date
      AND status = 'reserved';

    -- Note: -1 means explicit unlimited opt-in; 0 means zero quota allowed.
    IF p_global_token_budget IS NOT NULL AND p_global_token_budget >= 0 THEN
        IF (v_global_confirmed + v_global_reserved + v_est) > p_global_token_budget THEN
            RETURN jsonb_build_object(
                'allowed', FALSE,
                'reason', 'global_budget_exhausted',
                'usage_date', p_usage_date,
                'provider_id', p_provider_id,
                'provider_confirmed_tokens', v_prov_confirmed,
                'provider_reserved_tokens', v_prov_reserved,
                'provider_requests', v_prov_requests,
                'global_confirmed_tokens', v_global_confirmed,
                'global_reserved_tokens', v_global_reserved
            );
        END IF;
    END IF;

    IF p_provider_token_budget IS NOT NULL AND p_provider_token_budget >= 0 THEN
        IF (v_prov_confirmed + v_prov_reserved + v_est) > p_provider_token_budget THEN
            RETURN jsonb_build_object(
                'allowed', FALSE,
                'reason', 'provider_budget_exhausted',
                'usage_date', p_usage_date,
                'provider_id', p_provider_id,
                'provider_confirmed_tokens', v_prov_confirmed,
                'provider_reserved_tokens', v_prov_reserved,
                'provider_requests', v_prov_requests,
                'global_confirmed_tokens', v_global_confirmed,
                'global_reserved_tokens', v_global_reserved
            );
        END IF;
    END IF;

    IF p_provider_request_limit IS NOT NULL AND p_provider_request_limit >= 0 THEN
        IF (v_prov_requests + v_prov_reserved_reqs + 1) > p_provider_request_limit THEN
            RETURN jsonb_build_object(
                'allowed', FALSE,
                'reason', 'provider_request_limit_exhausted',
                'usage_date', p_usage_date,
                'provider_id', p_provider_id,
                'provider_confirmed_tokens', v_prov_confirmed,
                'provider_reserved_tokens', v_prov_reserved,
                'provider_requests', v_prov_requests,
                'global_confirmed_tokens', v_global_confirmed,
                'global_reserved_tokens', v_global_reserved
            );
        END IF;
    END IF;

    INSERT INTO public.ai_quota_reservations (
        usage_date,
        provider_id,
        model_id,
        reserved_tokens,
        request_count,
        status,
        usage_event_key,
        expires_at,
        created_at,
        updated_at
    )
    VALUES (
        p_usage_date,
        p_provider_id,
        COALESCE(p_model_id, ''),
        v_est,
        1,
        'reserved',
        NULLIF(btrim(COALESCE(p_event_key, '')), ''),
        v_now + make_interval(secs => v_ttl),
        v_now,
        v_now
    )
    RETURNING id INTO v_res_id;

    RETURN jsonb_build_object(
        'allowed', TRUE,
        'reason', NULL,
        'reservation_id', v_res_id,
        'usage_date', p_usage_date,
        'provider_id', p_provider_id,
        'reserved_tokens', v_est,
        'provider_confirmed_tokens', v_prov_confirmed,
        'provider_reserved_tokens', v_prov_reserved + v_est,
        'provider_requests', v_prov_requests,
        'global_confirmed_tokens', v_global_confirmed,
        'global_reserved_tokens', v_global_reserved + v_est
    );
END;
$$;

CREATE OR REPLACE FUNCTION public.reconcile_ai_quota(
    p_reservation_id UUID,
    p_provider_id TEXT,
    p_model_id TEXT,
    p_prompt_tokens INTEGER,
    p_completion_tokens INTEGER,
    p_status TEXT,
    p_failure_category TEXT DEFAULT NULL,
    p_duration_ms INTEGER DEFAULT 0,
    p_prompt_version TEXT DEFAULT 'default',
    p_request_id TEXT DEFAULT NULL,
    p_event_key TEXT DEFAULT NULL,
    p_usage_date DATE DEFAULT ((now() AT TIME ZONE 'UTC')::date)
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
    v_now TIMESTAMPTZ := timezone('utc'::text, now());
    v_prompt INTEGER := GREATEST(COALESCE(p_prompt_tokens, 0), 0);
    v_completion INTEGER := GREATEST(COALESCE(p_completion_tokens, 0), 0);
    v_clean_event_key TEXT := NULLIF(btrim(COALESCE(p_event_key, '')), '');
    v_clean_req_id TEXT := NULLIF(btrim(COALESCE(p_request_id, '')), '');
    v_duplicate BOOLEAN := FALSE;
    v_failed_inc INTEGER := CASE WHEN COALESCE(p_status, 'success') = 'success' THEN 0 ELSE 1 END;
    v_row RECORD;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtext('ai_quota:' || p_usage_date::text));

    IF v_clean_event_key IS NOT NULL AND EXISTS (
        SELECT 1 FROM public.ai_provider_usage WHERE usage_event_key = v_clean_event_key
    ) THEN
        v_duplicate := TRUE;
    ELSIF v_clean_req_id IS NOT NULL AND EXISTS (
        SELECT 1 FROM public.ai_provider_usage
        WHERE provider_id = p_provider_id AND request_id = v_clean_req_id
    ) THEN
        v_duplicate := TRUE;
    END IF;

    IF p_reservation_id IS NOT NULL THEN
        UPDATE public.ai_quota_reservations
        SET status = CASE
                WHEN v_failed_inc = 0 OR (v_prompt + v_completion) > 0 THEN 'committed'
                ELSE 'released'
            END,
            updated_at = v_now
        WHERE id = p_reservation_id
          AND status = 'reserved';
    END IF;

    IF NOT v_duplicate THEN
        INSERT INTO public.ai_provider_usage (
            usage_date,
            reservation_id,
            usage_event_key,
            provider_id,
            model_id,
            prompt_version,
            request_id,
            prompt_tokens,
            completion_tokens,
            duration_ms,
            status,
            failure_category,
            created_at
        )
        VALUES (
            p_usage_date,
            p_reservation_id,
            v_clean_event_key,
            p_provider_id,
            COALESCE(p_model_id, ''),
            COALESCE(p_prompt_version, 'default'),
            v_clean_req_id,
            v_prompt,
            v_completion,
            GREATEST(COALESCE(p_duration_ms, 0), 0),
            COALESCE(p_status, 'success'),
            p_failure_category,
            v_now
        );

        INSERT INTO public.ai_provider_daily_usage (
            usage_date,
            provider_id,
            model_id,
            prompt_tokens,
            completion_tokens,
            request_count,
            failed_request_count,
            last_reset_at,
            updated_at
        )
        VALUES (
            p_usage_date,
            p_provider_id,
            COALESCE(p_model_id, ''),
            v_prompt,
            v_completion,
            1,
            v_failed_inc,
            (p_usage_date::timestamp AT TIME ZONE 'UTC'),
            v_now
        )
        ON CONFLICT (usage_date, provider_id) DO UPDATE SET
            model_id = EXCLUDED.model_id,
            prompt_tokens = public.ai_provider_daily_usage.prompt_tokens + EXCLUDED.prompt_tokens,
            completion_tokens = public.ai_provider_daily_usage.completion_tokens + EXCLUDED.completion_tokens,
            request_count = public.ai_provider_daily_usage.request_count + 1,
            failed_request_count = public.ai_provider_daily_usage.failed_request_count + EXCLUDED.failed_request_count,
            updated_at = v_now;
    END IF;

    SELECT
        usage_date,
        provider_id,
        model_id,
        prompt_tokens,
        completion_tokens,
        request_count,
        failed_request_count,
        last_reset_at
    INTO v_row
    FROM public.ai_provider_daily_usage
    WHERE usage_date = p_usage_date
      AND provider_id = p_provider_id;

    RETURN jsonb_build_object(
        'duplicate', v_duplicate,
        'usage_date', p_usage_date,
        'provider_id', p_provider_id,
        'model_id', COALESCE(v_row.model_id, p_model_id, ''),
        'prompt_tokens', COALESCE(v_row.prompt_tokens, 0),
        'completion_tokens', COALESCE(v_row.completion_tokens, 0),
        'confirmed_tokens', COALESCE(v_row.prompt_tokens + v_row.completion_tokens, 0),
        'requests_today', COALESCE(v_row.request_count, 0),
        'failed_requests_today', COALESCE(v_row.failed_request_count, 0),
        'last_reset_at', COALESCE(v_row.last_reset_at, (p_usage_date::timestamp AT TIME ZONE 'UTC'))
    );
END;
$$;

CREATE OR REPLACE FUNCTION public.release_ai_quota_reservation(p_reservation_id UUID)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
    v_updated INTEGER := 0;
BEGIN
    UPDATE public.ai_quota_reservations
    SET status = 'released',
        updated_at = timezone('utc'::text, now())
    WHERE id = p_reservation_id
      AND status = 'reserved';
    GET DIAGNOSTICS v_updated = ROW_COUNT;
    RETURN v_updated > 0;
END;
$$;

CREATE OR REPLACE FUNCTION public.get_ai_usage_summary(
    p_usage_date DATE DEFAULT ((now() AT TIME ZONE 'UTC')::date)
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
    v_now TIMESTAMPTZ := timezone('utc'::text, now());
    v_items JSONB;
BEGIN
    UPDATE public.ai_quota_reservations
    SET status = 'expired',
        updated_at = v_now
    WHERE usage_date = p_usage_date
      AND status = 'reserved'
      AND expires_at <= v_now;

    WITH all_providers AS (
        SELECT provider_id FROM public.ai_provider_daily_usage WHERE usage_date = p_usage_date
        UNION
        SELECT provider_id FROM public.ai_quota_reservations WHERE usage_date = p_usage_date AND status = 'reserved'
    ),
    res_agg AS (
        SELECT
            provider_id,
            COALESCE(SUM(reserved_tokens), 0)::BIGINT AS reserved_tokens,
            COALESCE(SUM(request_count), 0)::INTEGER AS reserved_requests
        FROM public.ai_quota_reservations
        WHERE usage_date = p_usage_date
          AND status = 'reserved'
        GROUP BY provider_id
    )
    SELECT COALESCE(
        jsonb_agg(
            jsonb_build_object(
                'usage_date', p_usage_date,
                'provider_id', ap.provider_id,
                'model_id', COALESCE(d.model_id, ''),
                'prompt_tokens', COALESCE(d.prompt_tokens, 0),
                'completion_tokens', COALESCE(d.completion_tokens, 0),
                'confirmed_tokens', COALESCE(d.prompt_tokens + d.completion_tokens, 0),
                'reserved_tokens', COALESCE(r.reserved_tokens, 0),
                'requests_today', COALESCE(d.request_count, 0),
                'reserved_requests', COALESCE(r.reserved_requests, 0),
                'failed_requests_today', COALESCE(d.failed_request_count, 0),
                'last_reset_at', COALESCE(d.last_reset_at, (p_usage_date::timestamp AT TIME ZONE 'UTC'))
            )
        ),
        '[]'::jsonb
    )
    INTO v_items
    FROM all_providers ap
    LEFT JOIN public.ai_provider_daily_usage d
        ON d.usage_date = p_usage_date AND d.provider_id = ap.provider_id
    LEFT JOIN res_agg r
        ON r.provider_id = ap.provider_id;

    RETURN v_items;
END;
$$;

REVOKE ALL ON FUNCTION public.reserve_ai_quota(DATE, TEXT, TEXT, INTEGER, BIGINT, BIGINT, INTEGER, INTEGER, TEXT) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.reserve_ai_quota(DATE, TEXT, TEXT, INTEGER, BIGINT, BIGINT, INTEGER, INTEGER, TEXT) TO service_role;

REVOKE ALL ON FUNCTION public.reconcile_ai_quota(UUID, TEXT, TEXT, INTEGER, INTEGER, TEXT, TEXT, INTEGER, TEXT, TEXT, TEXT, DATE) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.reconcile_ai_quota(UUID, TEXT, TEXT, INTEGER, INTEGER, TEXT, TEXT, INTEGER, TEXT, TEXT, TEXT, DATE) TO service_role;

REVOKE ALL ON FUNCTION public.release_ai_quota_reservation(UUID) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.release_ai_quota_reservation(UUID) TO service_role;

REVOKE ALL ON FUNCTION public.get_ai_usage_summary(DATE) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.get_ai_usage_summary(DATE) TO service_role;
