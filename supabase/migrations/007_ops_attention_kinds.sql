-- 007_ops_attention_kinds.sql
-- Expand ops_attention.kind check constraint to include all kinds emitted by scraper/*.py

ALTER TABLE public.ops_attention
    DROP CONSTRAINT IF EXISTS ops_attention_kind_check;

ALTER TABLE public.ops_attention
    ADD CONSTRAINT ops_attention_kind_check
    CHECK (kind IN (
        'stuck_new',
        'hazmat_unavailable',
        'session_expired',
        'missed_slot',
        'label_mismatch',
        'worker_error',
        'ads_reset_drop',
        'ads_payment_failure',
        'pack_failed',
        'dispatch_pending'
    ));
