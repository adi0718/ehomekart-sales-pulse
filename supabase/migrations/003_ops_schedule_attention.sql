-- Migration 003: Stage 3 Schedule Config & Attention Queue
-- Run in Supabase SQL Editor after 002_ops_jobs_workers.sql (idempotent)

CREATE TABLE IF NOT EXISTS public.ops_schedule (
    channel     TEXT PRIMARY KEY CHECK (channel IN ('flex', 'df', 'fc', 'flipkart')),
    enabled     BOOLEAN NOT NULL DEFAULT FALSE,
    time_slots  JSONB NOT NULL DEFAULT '[]'::jsonb,
    date_filter JSONB NOT NULL DEFAULT '{"today":true,"tomorrow":false,"future":false,"future_date":""}'::jsonb,
    updated_by  TEXT NOT NULL DEFAULT '',
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Seed paused defaults so newly deployed planner never runs unprompted
INSERT INTO public.ops_schedule (channel, enabled, time_slots, date_filter)
VALUES
    ('flex',     FALSE, '["09:00","11:00","13:00","13:45","14:15","14:45","15:30","15:45"]'::jsonb, '{"today":true,"tomorrow":false,"future":false,"future_date":""}'::jsonb),
    ('df',       FALSE, '["09:10","13:00","13:45"]'::jsonb, '{"today":true,"tomorrow":true,"future":false,"future_date":""}'::jsonb),
    ('fc',       FALSE, '["09:05"]'::jsonb, '{"today":true,"tomorrow":true,"future":false,"future_date":""}'::jsonb),
    ('flipkart', FALSE, '["09:15","11:30","13:45"]'::jsonb, '{"today":true,"tomorrow":true,"future":false,"future_date":""}'::jsonb)
ON CONFLICT (channel) DO NOTHING;

CREATE TABLE IF NOT EXISTS public.ops_attention (
    id           BIGSERIAL PRIMARY KEY,
    kind         TEXT NOT NULL CHECK (kind IN (
                     'stuck_new',
                     'hazmat_unavailable',
                     'session_expired',
                     'missed_slot',
                     'label_mismatch',
                     'worker_error'
                 )),
    channel      TEXT NOT NULL DEFAULT '',
    batch_id     TEXT NOT NULL DEFAULT '',
    shipment_id  TEXT NOT NULL DEFAULT '',
    order_id     TEXT NOT NULL DEFAULT '',
    slot_key     TEXT NOT NULL DEFAULT '',
    summary      TEXT NOT NULL,
    details_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    status       TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'handled', 'retried')),
    run_id       BIGINT NULL REFERENCES public.ops_runs(id) ON DELETE SET NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    handled_at   TIMESTAMPTZ NULL,
    handled_by   TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_ops_attention_status ON public.ops_attention (status, created_at DESC);

CREATE UNIQUE INDEX IF NOT EXISTS uq_ops_attention_open
    ON public.ops_attention (kind, channel, batch_id, shipment_id, order_id, slot_key)
    WHERE status = 'open';

ALTER TABLE public.ops_schedule ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ops_attention ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Allowed users read ops_schedule" ON public.ops_schedule;
CREATE POLICY "Allowed users read ops_schedule"
    ON public.ops_schedule FOR SELECT
    TO authenticated
    USING (public.is_allowed_user());

DROP POLICY IF EXISTS "Allowed users read ops_attention" ON public.ops_attention;
CREATE POLICY "Allowed users read ops_attention"
    ON public.ops_attention FOR SELECT
    TO authenticated
    USING (public.is_allowed_user());

DROP POLICY IF EXISTS "Allowed users update ops_attention" ON public.ops_attention;
REVOKE INSERT, UPDATE, DELETE ON TABLE public.ops_schedule, public.ops_attention FROM authenticated;
GRANT ALL ON TABLE public.ops_schedule, public.ops_attention TO service_role;
GRANT SELECT ON TABLE public.ops_schedule, public.ops_attention TO authenticated;
GRANT USAGE, SELECT ON SEQUENCE public.ops_attention_id_seq TO service_role;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_publication_tables
    WHERE pubname = 'supabase_realtime' AND schemaname = 'public' AND tablename = 'ops_schedule'
  ) THEN
    ALTER PUBLICATION supabase_realtime ADD TABLE public.ops_schedule;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_publication_tables
    WHERE pubname = 'supabase_realtime' AND schemaname = 'public' AND tablename = 'ops_attention'
  ) THEN
    ALTER PUBLICATION supabase_realtime ADD TABLE public.ops_attention;
  END IF;
END $$;
