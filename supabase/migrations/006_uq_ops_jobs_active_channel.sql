-- Unify active-job unique index across all queued/running ops_jobs types.
-- Run together with the Phase 1 ops_worker.py & order-actions.js deployment.

DROP INDEX IF EXISTS public.uq_ops_jobs_active_channel;
DROP INDEX IF EXISTS public.uq_ops_jobs_active_sync;

CREATE UNIQUE INDEX uq_ops_jobs_active_channel
    ON public.ops_jobs (type, channel)
    WHERE type IN ('pick', 'process', 'scan', 'sync', 'ads')
      AND status IN ('queued', 'running');
