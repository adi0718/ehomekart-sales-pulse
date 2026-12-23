-- 008_reliability_and_shipment_docs.sql
-- Consolidated morning reliability & UX upgrade (2026-12-23)

-- 1. ops_attention: keep existing statuses + add 'retrying'
ALTER TABLE public.ops_attention
  DROP CONSTRAINT IF EXISTS ops_attention_status_check;
ALTER TABLE public.ops_attention
  ADD CONSTRAINT ops_attention_status_check
  CHECK (status IN ('open', 'handled', 'retried', 'retrying'));

-- Preserve ALL 6 key columns in uq_ops_attention_open; only add 'retrying' to WHERE clause
DROP INDEX IF EXISTS public.uq_ops_attention_open;
CREATE UNIQUE INDEX uq_ops_attention_open
  ON public.ops_attention (kind, channel, batch_id, shipment_id, order_id, slot_key)
  WHERE status IN ('open', 'retrying');

-- 2. ops_jobs: add resolution audit columns
ALTER TABLE public.ops_jobs
  ADD COLUMN IF NOT EXISTS resolved_by_job_id BIGINT NULL REFERENCES public.ops_jobs(id) ON DELETE SET NULL,
  ADD COLUMN IF NOT EXISTS resolved_at TIMESTAMPTZ NULL;

-- 3. public.shipment_docs: single anti-duplicate ledger
CREATE TABLE IF NOT EXISTS public.shipment_docs (
  shipment_id TEXT NOT NULL,
  doc_type TEXT NOT NULL CHECK (doc_type IN ('label', 'invoice')),
  status TEXT NOT NULL DEFAULT 'claimed',
  source TEXT,
  batch_id TEXT,
  file_name TEXT,
  awb TEXT,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (shipment_id, doc_type)
);
ALTER TABLE public.shipment_docs ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.shipment_docs FROM anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.shipment_docs TO service_role;
