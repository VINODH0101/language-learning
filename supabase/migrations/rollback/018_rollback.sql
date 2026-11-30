-- ==============================================================================
-- Lexilume — Migration 018 Rollback: Revert Persistent AI Quota Functions & Tables
-- ==============================================================================

DROP FUNCTION IF EXISTS public.get_ai_usage_summary(DATE);
DROP FUNCTION IF EXISTS public.release_ai_quota_reservation(UUID);
DROP FUNCTION IF EXISTS public.reconcile_ai_quota(UUID, TEXT, TEXT, INTEGER, INTEGER, TEXT, TEXT, INTEGER, TEXT, TEXT, TEXT, DATE);
DROP FUNCTION IF EXISTS public.reserve_ai_quota(DATE, TEXT, TEXT, INTEGER, BIGINT, BIGINT, INTEGER, INTEGER, TEXT);

DROP TABLE IF EXISTS public.ai_quota_reservations CASCADE;
DROP TABLE IF EXISTS public.ai_provider_daily_usage CASCADE;

DROP INDEX IF EXISTS public.uq_ai_provider_usage_provider_request;
DROP INDEX IF EXISTS public.uq_ai_provider_usage_event_key;
DROP INDEX IF EXISTS public.idx_ai_provider_usage_date_provider;

ALTER TABLE public.ai_provider_usage
    DROP COLUMN IF EXISTS usage_event_key,
    DROP COLUMN IF EXISTS reservation_id,
    DROP COLUMN IF EXISTS usage_date;
