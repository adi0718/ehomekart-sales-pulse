-- Allow portal_oms_mismatch (plus pack_failed / dispatch_pending) in ops_attention.kind CHECK constraint
ALTER TABLE public.ops_attention
  DROP CONSTRAINT IF EXISTS ops_attention_kind_check;

ALTER TABLE public.ops_attention
  ADD CONSTRAINT ops_attention_kind_check
  CHECK (
    kind IN (
      'stuck_new',
      'hazmat_unavailable',
      'session_expired',
      'missed_slot',
      'label_mismatch',
      'worker_error',
      'pack_failed',
      'dispatch_pending',
      'portal_oms_mismatch'
    )
  );

-- Also ensure sla_date index exists (safe idempotent)
CREATE INDEX IF NOT EXISTS idx_oms_orders_sla_date
  ON public.oms_orders (sla_date);
