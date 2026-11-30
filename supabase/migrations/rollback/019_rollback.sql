-- ==============================================================================
-- Lexilume — Migration 019 Rollback: Revert Validation Report & Review Columns
-- ==============================================================================

ALTER TABLE public.content_review_items
    DROP CONSTRAINT IF EXISTS ck_content_review_items_approved_must_pass_validation;

DROP INDEX IF EXISTS public.idx_content_review_items_validation_passed;

ALTER TABLE public.content_review_items
    DROP COLUMN IF EXISTS last_validated_at,
    DROP COLUMN IF EXISTS validator_version,
    DROP COLUMN IF EXISTS validation_report,
    DROP COLUMN IF EXISTS validation_score,
    DROP COLUMN IF EXISTS validation_passed,
    DROP COLUMN IF EXISTS validation_report_id;

DROP INDEX IF EXISTS public.idx_content_validation_reports_passed;
DROP INDEX IF EXISTS public.idx_content_validation_reports_version;
DROP INDEX IF EXISTS public.idx_content_validation_reports_review_item;

ALTER TABLE public.content_validation_reports
    DROP COLUMN IF EXISTS ai_evaluation,
    DROP COLUMN IF EXISTS checks,
    DROP COLUMN IF EXISTS issues,
    DROP COLUMN IF EXISTS info,
    DROP COLUMN IF EXISTS score,
    DROP COLUMN IF EXISTS cefr_level,
    DROP COLUMN IF EXISTS explanation_language,
    DROP COLUMN IF EXISTS target_language,
    DROP COLUMN IF EXISTS content_type,
    DROP COLUMN IF EXISTS validator_version,
    DROP COLUMN IF EXISTS review_item_id;
