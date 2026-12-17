-- Migration 001: Stage 1 Live Run Journal (ops_runs + Realtime)
-- Run in Supabase SQL Editor (idempotent)

CREATE TABLE IF NOT EXISTS public.ops_runs (
    id            BIGSERIAL PRIMARY KEY,
    job_id        BIGINT NULL,
    job_type      TEXT NOT NULL,
    channel       TEXT NOT NULL DEFAULT '',
    runner_host   TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL DEFAULT 'queued'
                  CHECK (status IN ('queued', 'running', 'ok', 'partial', 'error', 'cancelled')),
    current_step  TEXT NOT NULL DEFAULT '',
    progress_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    error_summary TEXT NOT NULL DEFAULT '',
    log_tail      TEXT NOT NULL DEFAULT '',
    started_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    heartbeat_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at   TIMESTAMPTZ NULL
);

CREATE INDEX IF NOT EXISTS idx_ops_runs_started_at ON public.ops_runs (started_at DESC);
CREATE INDEX IF NOT EXISTS idx_ops_runs_status     ON public.ops_runs (status);
CREATE INDEX IF NOT EXISTS idx_ops_runs_job_id     ON public.ops_runs (job_id);

ALTER TABLE public.ops_runs ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Allowed users read ops_runs" ON public.ops_runs;
CREATE POLICY "Allowed users read ops_runs"
    ON public.ops_runs FOR SELECT
    TO authenticated
    USING (public.is_allowed_user());

GRANT ALL ON TABLE public.ops_runs TO service_role;
GRANT SELECT ON TABLE public.ops_runs TO authenticated;
GRANT USAGE, SELECT ON SEQUENCE public.ops_runs_id_seq TO service_role;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_publication_tables
    WHERE pubname = 'supabase_realtime' AND schemaname = 'public' AND tablename = 'ops_runs'
  ) THEN
    ALTER PUBLICATION supabase_realtime ADD TABLE public.ops_runs;
  END IF;
END $$;
