-- ============================================================================
-- eHomeKart Sales Pulse - Supabase PostgreSQL Schema & RLS Policies
-- ============================================================================

-- 1. Core Orders Table (mapped from 118-column OMSGuru Order Report CSV)
CREATE TABLE IF NOT EXISTS public.oms_orders (
    channel_sub_order_id TEXT PRIMARY KEY,
    channel_order_id TEXT,
    invoice_id TEXT,
    invoice_number TEXT,

    -- Timestamps
    order_date TIMESTAMPTZ,
    invoice_date TIMESTAMPTZ,
    sla_date TIMESTAMPTZ,
    shipment_date TIMESTAMPTZ,
    delivery_date TIMESTAMPTZ,
    return_date TIMESTAMPTZ,
    return_delivered_date TIMESTAMPTZ,

    -- Channel & Warehouse
    channel_id TEXT,
    channel_name TEXT,
    warehouse_name TEXT,
    order_status TEXT,
    order_type TEXT,

    -- Product & SKU
    category_name TEXT,
    product_sku_code TEXT,
    channel_sku_raw TEXT,
    brand TEXT,
    pack_qty INTEGER DEFAULT 1,
    product_name TEXT,
    listing_sku_code TEXT,
    qty INTEGER DEFAULT 0,

    -- Pricing & Financials (INR)
    selling_price_per_item NUMERIC DEFAULT 0,
    shipping_charge_per_item NUMERIC DEFAULT 0,
    promo_discount NUMERIC DEFAULT 0,
    total NUMERIC DEFAULT 0,
    cod_collectible NUMERIC DEFAULT 0,

    -- Taxes
    tax_rate NUMERIC DEFAULT 0,
    cgst_amount NUMERIC DEFAULT 0,
    sgst_amount NUMERIC DEFAULT 0,
    igst_amount NUMERIC DEFAULT 0,
    tax_due NUMERIC DEFAULT 0,
    tax_refund NUMERIC DEFAULT 0,

    -- Unit Economics & Settlement
    cost_of_goods NUMERIC DEFAULT 0,
    total_channel_fees NUMERIC DEFAULT 0,
    settlement_amount NUMERIC DEFAULT 0,
    expected_payment NUMERIC DEFAULT 0,
    net_profit NUMERIC DEFAULT 0,
    payment_received NUMERIC DEFAULT 0,

    -- Logistics & Returns
    shipping_company TEXT,
    shipment_tracker TEXT,
    return_tracking_id TEXT,
    return_reason TEXT,
    return_sub_reason TEXT,

    -- Buyer Geography
    buyer_name TEXT,
    buyer_city TEXT,
    buyer_state TEXT,
    buyer_pin_code TEXT,

    -- Sync Metadata
    synced_at TIMESTAMPTZ DEFAULT NOW()
);

-- Indexes for fast dashboard filtering & aggregations
CREATE INDEX IF NOT EXISTS idx_oms_orders_order_date ON public.oms_orders (order_date DESC);
CREATE INDEX IF NOT EXISTS idx_oms_orders_channel_name ON public.oms_orders (channel_name);
CREATE INDEX IF NOT EXISTS idx_oms_orders_order_status ON public.oms_orders (order_status);
CREATE INDEX IF NOT EXISTS idx_oms_orders_sku ON public.oms_orders (product_sku_code);
CREATE INDEX IF NOT EXISTS idx_oms_orders_synced_at ON public.oms_orders (synced_at DESC);

-- 2. SKU Catalog Table (Product thumbnails, display names & COGS)
CREATE TABLE IF NOT EXISTS public.sku_catalog (
    product_sku_code TEXT PRIMARY KEY,
    display_name TEXT,
    category_name TEXT,
    image_url TEXT,
    unit_cogs NUMERIC DEFAULT 0,
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

-- 2b. Channel-Aware SKU Mapping Table (from MASTER.MAP)
CREATE TABLE IF NOT EXISTS public.sku_mapping (
    platform_sku TEXT PRIMARY KEY,
    fsn TEXT,
    channel_sku TEXT NOT NULL,
    base_ek_sku TEXT NOT NULL,
    pack_qty INTEGER NOT NULL DEFAULT 1,
    brand TEXT,
    category2 TEXT,
    final_ek_sku TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sku_mapping_fsn ON public.sku_mapping(fsn);
CREATE INDEX IF NOT EXISTS idx_sku_mapping_channel_sku ON public.sku_mapping(channel_sku);
CREATE INDEX IF NOT EXISTS idx_sku_mapping_final_ek_sku ON public.sku_mapping(final_ek_sku);

-- 3. Row Level Security (RLS) - Enforced via Allowed Users Allowlist
CREATE TABLE IF NOT EXISTS public.allowed_users (
    email TEXT PRIMARY KEY,
    role TEXT NOT NULL DEFAULT 'member',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE public.allowed_users ENABLE ROW LEVEL SECURITY;
INSERT INTO public.allowed_users (email, role)
VALUES ('adi0723@gmail.com', 'owner')
ON CONFLICT (email) DO NOTHING;

CREATE OR REPLACE FUNCTION public.is_allowed_user()
RETURNS BOOLEAN
LANGUAGE SQL
SECURITY DEFINER
STABLE
SET search_path = public
AS $$
  SELECT EXISTS (
    SELECT 1 FROM public.allowed_users
    WHERE lower(email) = lower(coalesce(auth.jwt() ->> 'email', ''))
  );
$$;

ALTER TABLE public.oms_orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.sku_catalog ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.sku_mapping ENABLE ROW LEVEL SECURITY;

-- Policies for oms_orders (read-only for allowed users; all writes exclusively via service_role bots)
DROP POLICY IF EXISTS "Authenticated users can read oms_orders" ON public.oms_orders;
DROP POLICY IF EXISTS "Allowed users read oms_orders" ON public.oms_orders;
CREATE POLICY "Allowed users read oms_orders"
    ON public.oms_orders FOR SELECT
    TO authenticated
    USING (public.is_allowed_user());

DROP POLICY IF EXISTS "Authenticated users can insert oms_orders" ON public.oms_orders;
DROP POLICY IF EXISTS "Authenticated users can update oms_orders" ON public.oms_orders;

-- Policies for sku_mapping
DROP POLICY IF EXISTS "Allowed users read sku_mapping" ON public.sku_mapping;
CREATE POLICY "Allowed users read sku_mapping"
    ON public.sku_mapping FOR SELECT
    TO authenticated
    USING (public.is_allowed_user());

-- Policies for sku_catalog (allowed users can read + update unit COGS from UI)
DROP POLICY IF EXISTS "Authenticated users can read sku_catalog" ON public.sku_catalog;
DROP POLICY IF EXISTS "Allowed users read sku_catalog" ON public.sku_catalog;
CREATE POLICY "Allowed users read sku_catalog"
    ON public.sku_catalog FOR SELECT
    TO authenticated
    USING (public.is_allowed_user());

DROP POLICY IF EXISTS "Authenticated users can insert sku_catalog" ON public.sku_catalog;
DROP POLICY IF EXISTS "Allowed users insert sku_catalog" ON public.sku_catalog;
CREATE POLICY "Allowed users insert sku_catalog"
    ON public.sku_catalog FOR INSERT
    TO authenticated
    WITH CHECK (public.is_allowed_user());

DROP POLICY IF EXISTS "Authenticated users can update sku_catalog" ON public.sku_catalog;
DROP POLICY IF EXISTS "Allowed users update sku_catalog" ON public.sku_catalog;
CREATE POLICY "Allowed users update sku_catalog"
    ON public.sku_catalog FOR UPDATE
    TO authenticated
    USING (public.is_allowed_user())
    WITH CHECK (public.is_allowed_user());

-- 4. Explicit Role Grants (required for PostgREST / service_role & authenticated)
GRANT USAGE ON SCHEMA public TO anon, authenticated, service_role;
GRANT ALL ON TABLE public.oms_orders, public.sku_catalog, public.sku_mapping, public.allowed_users TO service_role;
REVOKE ALL ON TABLE public.allowed_users FROM anon, authenticated;
REVOKE INSERT, UPDATE, DELETE ON TABLE public.oms_orders, public.sku_mapping FROM authenticated;
GRANT SELECT ON TABLE public.oms_orders, public.sku_mapping TO authenticated;
GRANT SELECT, INSERT, UPDATE ON TABLE public.sku_catalog TO authenticated;

-- 5. Supabase Storage Bucket for SKU Product Images
INSERT INTO storage.buckets (id, name, public)
VALUES ('sku-images', 'sku-images', true)
ON CONFLICT (id) DO NOTHING;

DROP POLICY IF EXISTS "Public read access for sku-images" ON storage.objects;
CREATE POLICY "Public read access for sku-images"
    ON storage.objects FOR SELECT
    TO public
    USING (bucket_id = 'sku-images');

DROP POLICY IF EXISTS "Authenticated upload access for sku-images" ON storage.objects;
CREATE POLICY "Authenticated upload access for sku-images"
    ON storage.objects FOR INSERT
    TO authenticated
    WITH CHECK (bucket_id = 'sku-images' AND public.is_allowed_user());

DROP POLICY IF EXISTS "Authenticated update access for sku-images" ON storage.objects;
CREATE POLICY "Authenticated update access for sku-images"
    ON storage.objects FOR UPDATE
    TO authenticated
    USING (bucket_id = 'sku-images' AND public.is_allowed_user())
    WITH CHECK (bucket_id = 'sku-images' AND public.is_allowed_user());

-- 5. Seed Initial SKU Catalog Rows (from OMSGuru sample CSV)
INSERT INTO public.sku_catalog (product_sku_code, display_name, category_name, image_url, unit_cogs)
VALUES
    ('PG_6216', 'Funride Kids Folding Elephant Slide with Basketball Hoop', 'SLIDE', 'https://placehold.co/120x120/eef2ff/4f46e5?text=PG_6216', 1450),
    ('PG_206', 'Funride Garden Swing for Toddlers, Outdoor/Indoor', 'SWING', 'https://placehold.co/120x120/ecfdf5/059669?text=PG_206', 890),
    ('FR-RUSH_Yellow', 'Funride Rush Kids Kick Scooter, Yellow', 'SCOOTER', 'https://placehold.co/120x120/fefce8/ca8a04?text=FR-RUSH_Y', 780),
    ('FR-RUSH_Black', 'Funride Rush Kids Kick Scooter, Black', 'SCOOTER', 'https://placehold.co/120x120/f1f5f9/334155?text=FR-RUSH_B', 780),
    ('FR-LEHAR_Pink', 'Funride Lehar Musical Baby Swing, Pink', 'SWING', 'https://placehold.co/120x120/fdf2f8/db2777?text=FR-LEHAR_P', 420),
    ('PG_602', 'Funride Utility Attachment Basket / Small Rider Toy', 'MISC', 'https://placehold.co/120x120/fff7ed/ea580c?text=PG_602', 260)
ON CONFLICT (product_sku_code) DO NOTHING;

-- 6. Amazon Ads Budget Automation Log Table
CREATE TABLE IF NOT EXISTS public.ads_budget_logs (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    run_date_ist TEXT NOT NULL,
    account_name TEXT NOT NULL DEFAULT 'ehomekart AMS',
    mode TEXT NOT NULL,
    rule_label TEXT NOT NULL,
    budget_action TEXT NOT NULL,
    campaigns_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'success',
    message TEXT,
    dry_run BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE INDEX IF NOT EXISTS idx_ads_budget_logs_run_at ON public.ads_budget_logs (run_at DESC);
CREATE INDEX IF NOT EXISTS idx_ads_budget_logs_date_ist ON public.ads_budget_logs (run_date_ist DESC);

ALTER TABLE public.ads_budget_logs ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Authenticated users can read ads_budget_logs" ON public.ads_budget_logs;
DROP POLICY IF EXISTS "Allowed users read ads_budget_logs" ON public.ads_budget_logs;
CREATE POLICY "Allowed users read ads_budget_logs"
    ON public.ads_budget_logs FOR SELECT
    TO authenticated
    USING (public.is_allowed_user());

GRANT ALL ON TABLE public.ads_budget_logs TO service_role;
GRANT SELECT ON TABLE public.ads_budget_logs TO authenticated;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO service_role;

-- 7. Stage 1: Live Operations Run Journal (Realtime telemetry)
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

-- 8. Stage 2: Postgres Job Queue, Worker Heartbeats & Claim/Reaper RPCs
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
DROP INDEX IF EXISTS public.uq_ops_jobs_active_channel;
DROP INDEX IF EXISTS public.uq_ops_jobs_active_sync;
CREATE UNIQUE INDEX uq_ops_jobs_active_channel
    ON public.ops_jobs (type, channel)
    WHERE type IN ('pick', 'process', 'scan', 'sync', 'ads')
      AND status IN ('queued', 'running');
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
    ON public.ops_jobs FOR SELECT TO authenticated USING (public.is_allowed_user());

DROP POLICY IF EXISTS "Allowed users read ops_workers" ON public.ops_workers;
CREATE POLICY "Allowed users read ops_workers"
    ON public.ops_workers FOR SELECT TO authenticated USING (public.is_allowed_user());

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

-- 9. Stage 3: Schedule Table & Needs-Attention Queue
CREATE TABLE IF NOT EXISTS public.ops_schedule (
    channel     TEXT PRIMARY KEY CHECK (channel IN ('flex', 'df', 'fc', 'flipkart')),
    enabled     BOOLEAN NOT NULL DEFAULT FALSE,
    time_slots  JSONB NOT NULL DEFAULT '[]'::jsonb,
    date_filter JSONB NOT NULL DEFAULT '{"today":true,"tomorrow":false,"future":false,"future_date":""}'::jsonb,
    updated_by  TEXT NOT NULL DEFAULT '',
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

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
    ON public.ops_schedule FOR SELECT TO authenticated USING (public.is_allowed_user());

DROP POLICY IF EXISTS "Allowed users read ops_attention" ON public.ops_attention;
CREATE POLICY "Allowed users read ops_attention"
    ON public.ops_attention FOR SELECT TO authenticated USING (public.is_allowed_user());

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
