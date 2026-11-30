-- ==============================================================================
-- Lexilume — Migration 019: Multi-Layer Validation Reports & Review Integration
--
-- Purpose:
--   1. Extend `public.content_validation_reports` (from migration 017) to store
--      full multi-layer ValidationReport payloads (score, validator_version,
--      linguistic context, structured issues, per-layer checks, and optional
--      AI evaluation outcome) plus a foreign key to `content_review_items`.
--   2. Extend `public.content_review_items` (from migrations 014 & 017) with
--      structured validation summary columns (`validation_passed`,
--      `validation_score`, `validation_report`, `validator_version`,
--      `last_validated_at`, `validation_report_id`).
--   3. Backfill validation columns from existing `draft_payload->'validation'`
--      records idempotently and enforce at the database level that an item
--      with `validation_passed = FALSE` cannot be approved.
-- ==============================================================================

-- ------------------------------------------------------------------------------
-- 1. Extend content_validation_reports
-- ------------------------------------------------------------------------------
ALTER TABLE public.content_validation_reports
    ADD COLUMN IF NOT EXISTS review_item_id VARCHAR(64)
        REFERENCES public.content_review_items(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS validator_version VARCHAR(32) NOT NULL DEFAULT '2.0.0',
    ADD COLUMN IF NOT EXISTS content_type VARCHAR(30),
    ADD COLUMN IF NOT EXISTS target_language VARCHAR(10),
    ADD COLUMN IF NOT EXISTS explanation_language VARCHAR(10),
    ADD COLUMN IF NOT EXISTS cefr_level VARCHAR(5),
    ADD COLUMN IF NOT EXISTS score NUMERIC(5,2),
    ADD COLUMN IF NOT EXISTS info JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS issues JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS checks JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS ai_evaluation JSONB;

CREATE INDEX IF NOT EXISTS idx_content_validation_reports_review_item
    ON public.content_validation_reports (review_item_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_content_validation_reports_version
    ON public.content_validation_reports (content_version_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_content_validation_reports_passed
    ON public.content_validation_reports (passed, created_at DESC);

-- ------------------------------------------------------------------------------
-- 2. Extend content_review_items with persisted validation status & report
-- ------------------------------------------------------------------------------
ALTER TABLE public.content_review_items
    ADD COLUMN IF NOT EXISTS validation_report_id UUID
        REFERENCES public.content_validation_reports(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS validation_passed BOOLEAN NOT NULL DEFAULT TRUE,
    ADD COLUMN IF NOT EXISTS validation_score NUMERIC(5,2),
    ADD COLUMN IF NOT EXISTS validation_report JSONB,
    ADD COLUMN IF NOT EXISTS validator_version VARCHAR(32),
    ADD COLUMN IF NOT EXISTS last_validated_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_content_review_items_validation_passed
    ON public.content_review_items (status, validation_passed, created_at DESC);

-- Backfill existing review items that carry a validation block inside draft_payload
UPDATE public.content_review_items
SET
    validation_passed = COALESCE((draft_payload->'validation'->>'passed')::boolean, TRUE),
    validation_score = NULLIF(draft_payload->'validation'->>'score', '')::numeric(5,2),
    validation_report = draft_payload->'validation',
    validator_version = NULLIF(draft_payload->'validation'->>'validator_version', ''),
    last_validated_at = COALESCE(updated_at, created_at)
WHERE draft_payload IS NOT NULL
  AND draft_payload ? 'validation'
  AND validation_report IS NULL;

-- Database guardrail: prevent approving any review item whose validation failed
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'ck_content_review_items_approved_must_pass_validation'
          AND conrelid = 'public.content_review_items'::regclass
    ) THEN
        ALTER TABLE public.content_review_items
            ADD CONSTRAINT ck_content_review_items_approved_must_pass_validation
            CHECK (status <> 'approved' OR validation_passed = TRUE);
    END IF;
END $$;
