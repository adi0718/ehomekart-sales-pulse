-- Migration 002: Stage 2 Postgres Job Queue (ops_jobs, ops_workers, claim & stale reaper RPCs)
-- Run in Supabase SQL Editor after 001_ops_runs.sql (idempotent)

CREATE TABLE IF NOT EXISTS public.ops_jobs (
    id           BIGSERIAL PRIMARY KEY,
    type         TEXT NOT NULL CHECK (type IN ('pick', 'process', 'scan', 'sync', 'ads')),
    channel      TEXT NOT NULL DEFAULT '',
    params       JSONB NOT NULL DEFAULT '{}'::jsonb,
    source       TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'schedule')),
    priority     INTEGER NOT NULL DEFAULT 10,
    status       TEXT NOT NULL DEFAULT 'queued'
                 CHECK (status IN ('queued', 'running', 'ok', 'partial', 'error', 'cancelled', 'missed')),
    slot_key     TEXT NULL,
    requested_by TEXT NOT NULL DEFAULT '',
    worker_host  TEXT NOT NULL DEFAULT '',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    started_at   TIMESTAMPTZ NULL,
    finished_at  TIMESTAMPTZ NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_ops_jobs_slot_key
    ON public.ops_jobs (slot_key) WHERE slot_key IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_ops_jobs_active_channel
    ON public.ops_jobs (type, channel)
    WHERE status IN ('queued', 'running') AND type IN ('pick', 'process');

CREATE INDEX IF NOT EXISTS idx_ops_jobs_claim
    ON public.ops_jobs (status, priority DESC, created_at ASC);

ALTER TABLE public.ops_runs DROP CONSTRAINT IF EXISTS fk_ops_runs_job_id;
ALTER TABLE public.ops_runs
    ADD CONSTRAINT fk_ops_runs_job_id
    FOREIGN KEY (job_id) REFERENCES public.ops_jobs(id) ON DELETE SET NULL;

CREATE TABLE IF NOT EXISTS public.ops_workers (
    host              TEXT PRIMARY KEY,
    last_heartbeat_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    active_job_id     BIGINT NULL REFERENCES public.ops_jobs(id) ON DELETE SET NULL,
    status            TEXT NOT NULL DEFAULT 'idle',
    meta_json         JSONB NOT NULL DEFAULT '{}'::jsonb
);

ALTER TABLE public.ops_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ops_workers ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Allowed users read ops_jobs" ON public.ops_jobs;
CREATE POLICY "Allowed users read ops_jobs"
    ON public.ops_jobs FOR SELECT
    TO authenticated
    USING (public.is_allowed_user());

DROP POLICY IF EXISTS "Allowed users read ops_workers" ON public.ops_workers;
CREATE POLICY "Allowed users read ops_workers"
    ON public.ops_workers FOR SELECT
    TO authenticated
    USING (public.is_allowed_user());

GRANT ALL ON TABLE public.ops_jobs, public.ops_workers TO service_role;
GRANT SELECT ON TABLE public.ops_jobs, public.ops_workers TO authenticated;
GRANT USAGE, SELECT ON SEQUENCE public.ops_jobs_id_seq TO service_role;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_publication_tables
    WHERE pubname = 'supabase_realtime' AND schemaname = 'public' AND tablename = 'ops_jobs'
  ) THEN
    ALTER PUBLICATION supabase_realtime ADD TABLE public.ops_jobs;
  END IF;
  IF NOT EXISTS (
    SELECT 1 FROM pg_publication_tables
    WHERE pubname = 'supabase_realtime' AND schemaname = 'public' AND tablename = 'ops_workers'
  ) THEN
    ALTER PUBLICATION supabase_realtime ADD TABLE public.ops_workers;
  END IF;
END $$;

CREATE OR REPLACE FUNCTION public.required_profiles_for_job(
    p_type TEXT,
    p_channel TEXT,
    p_params JSONB DEFAULT '{}'::jsonb
)
RETURNS TEXT[]
LANGUAGE SQL
IMMUTABLE
SET search_path = public
AS $$
  SELECT CASE
    WHEN p_type = 'pick' THEN ARRAY['sellerflex']::TEXT[]
    WHEN p_type = 'ads' THEN ARRAY['amazon_ads_sc']::TEXT[]
    WHEN p_type IN ('process', 'scan') THEN
      CASE
        WHEN coalesce((p_params->>'refresh_sf')::boolean, false)
          THEN ARRAY['omsguru', 'sellerflex']::TEXT[]
        ELSE ARRAY['omsguru']::TEXT[]
      END
    WHEN p_type = 'sync' THEN
      CASE lower(coalesce(p_channel, ''))
        WHEN 'oms' THEN ARRAY['omsguru']::TEXT[]
        WHEN 'omsguru' THEN ARRAY['omsguru']::TEXT[]
        WHEN 'flipkart' THEN ARRAY['flipkart']::TEXT[]
        WHEN 'amazon_sc' THEN ARRAY['amazon_ads_sc']::TEXT[]
        ELSE ARRAY['omsguru']::TEXT[]
      END
    ELSE ARRAY[]::TEXT[]
  END;
$$;

CREATE OR REPLACE FUNCTION public.claim_next_ops_job(
    p_host TEXT,
    p_busy_profiles TEXT[] DEFAULT '{}'::TEXT[]
)
RETURNS SETOF public.ops_jobs
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
    v_job public.ops_jobs%ROWTYPE;
BEGIN
    SELECT j.* INTO v_job
    FROM public.ops_jobs j
    WHERE j.status = 'queued'
      AND NOT (
        public.required_profiles_for_job(j.type, j.channel, j.params)
        && coalesce(p_busy_profiles, '{}'::TEXT[])
      )
    ORDER BY j.priority DESC, j.created_at ASC
    FOR UPDATE SKIP LOCKED
    LIMIT 1;

    IF NOT FOUND THEN
        RETURN;
    END IF;

    UPDATE public.ops_jobs
       SET status = 'running',
           worker_host = p_host,
           started_at = NOW()
     WHERE id = v_job.id
    RETURNING * INTO v_job;

    RETURN NEXT v_job;
END;
$$;

REVOKE ALL ON FUNCTION public.claim_next_ops_job(TEXT, TEXT[]) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.claim_next_ops_job(TEXT, TEXT[]) TO service_role;

CREATE OR REPLACE FUNCTION public.reap_stale_ops_jobs(
    p_stale_sec INTEGER DEFAULT 600
)
RETURNS INTEGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
    v_rec RECORD;
    v_reaped INT := 0;
    v_cutoff TIMESTAMPTZ := NOW() - make_interval(secs => greatest(coalesce(p_stale_sec, 600), 60));
BEGIN
    FOR v_rec IN
        SELECT j.id, j.channel, j.slot_key,
               (SELECT r.id FROM public.ops_runs r WHERE r.job_id = j.id ORDER BY r.id DESC LIMIT 1) AS run_id
        FROM public.ops_jobs j
        WHERE j.status = 'running'
          AND coalesce(
                (SELECT max(r.heartbeat_at) FROM public.ops_runs r WHERE r.job_id = j.id),
                j.started_at,
                j.created_at
              ) < v_cutoff
    LOOP
        UPDATE public.ops_jobs
           SET status = 'error',
               finished_at = NOW()
         WHERE id = v_rec.id AND status = 'running';

        UPDATE public.ops_runs
           SET status = 'error',
               current_step = 'heartbeat timeout',
               error_summary = 'Worker heartbeat timed out',
               finished_at = NOW(),
               heartbeat_at = NOW()
         WHERE job_id = v_rec.id
           AND status IN ('queued', 'running');

        IF to_regclass('public.ops_attention') IS NOT NULL THEN
            EXECUTE
                'INSERT INTO public.ops_attention (kind, channel, slot_key, summary, details_json, run_id)
                 VALUES ($1, $2, $3, $4, $5, $6)
                 ON CONFLICT DO NOTHING'
            USING
                'worker_error',
                coalesce(v_rec.channel, ''),
                coalesce(v_rec.slot_key, ''),
                format('Job #%s (%s) timed out without heartbeat', v_rec.id, coalesce(nullif(v_rec.channel, ''), 'ops')),
                jsonb_build_object('job_id', v_rec.id, 'reason', 'heartbeat_timeout'),
                v_rec.run_id;
        END IF;

        v_reaped := v_reaped + 1;
    END LOOP;

    RETURN v_reaped;
END;
$$;

REVOKE ALL ON FUNCTION public.reap_stale_ops_jobs(INTEGER) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.reap_stale_ops_jobs(INTEGER) TO service_role;
