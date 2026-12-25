-- Migration 013: Amazon.in ASIN Health, Buy Box & 3-Pincode Delivery Tracker
-- Run in Supabase SQL Editor (idempotent)

CREATE TABLE IF NOT EXISTS public.asin_health_config (
    id                INTEGER PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    pincodes          JSONB NOT NULL DEFAULT '[{"label":"Delhi","pin":"110008"},{"label":"Mumbai","pin":"400001"},{"label":"Bangalore","pin":"560001"}]'::jsonb,
    hero_count        INTEGER NOT NULL DEFAULT 100,
    hero_schedule     TEXT NOT NULL DEFAULT 'alternate_days',
    full_schedule     TEXT NOT NULL DEFAULT 'sunday',
    our_seller_names  TEXT[] NOT NULL DEFAULT ARRAY['ARK Traders', 'eHomeKart']::TEXT[],
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO public.asin_health_config (id)
VALUES (1)
ON CONFLICT (id) DO NOTHING;

CREATE TABLE IF NOT EXISTS public.asin_health_snapshots (
    asin                 TEXT PRIMARY KEY,
    sku                  TEXT NOT NULL DEFAULT '',
    title                TEXT NOT NULL DEFAULT '',
    is_hero              BOOLEAN NOT NULL DEFAULT FALSE,
    hero_rank            INTEGER NULL,
    status               TEXT NOT NULL DEFAULT 'active'
                         CHECK (status IN ('active', 'suppressed', 'inactive', 'out_of_stock', 'error')),
    suppression_reason   TEXT NOT NULL DEFAULT '',
    buy_box_price        NUMERIC NULL,
    buy_box_seller       TEXT NOT NULL DEFAULT '',
    buy_box_ours         BOOLEAN NULL,
    delivery_pin_1_days  INTEGER NULL,
    delivery_pin_1_text  TEXT NOT NULL DEFAULT '',
    delivery_pin_2_days  INTEGER NULL,
    delivery_pin_2_text  TEXT NOT NULL DEFAULT '',
    delivery_pin_3_days  INTEGER NULL,
    delivery_pin_3_text  TEXT NOT NULL DEFAULT '',
    scan_type            TEXT NOT NULL DEFAULT 'hero'
                         CHECK (scan_type IN ('hero', 'full')),
    scanned_at           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_asin_health_snapshots_hero
    ON public.asin_health_snapshots (is_hero DESC, hero_rank ASC NULLS LAST);

CREATE INDEX IF NOT EXISTS idx_asin_health_snapshots_status
    ON public.asin_health_snapshots (status);

CREATE TABLE IF NOT EXISTS public.asin_health_runs (
    run_id                 TEXT PRIMARY KEY,
    scan_type              TEXT NOT NULL DEFAULT 'hero'
                           CHECK (scan_type IN ('hero', 'full')),
    status                 TEXT NOT NULL DEFAULT 'running'
                           CHECK (status IN ('running', 'ok', 'partial', 'error')),
    total_asins            INTEGER NOT NULL DEFAULT 0,
    suppressed_count       INTEGER NOT NULL DEFAULT 0,
    hero_suppressed_count  INTEGER NOT NULL DEFAULT 0,
    lost_bb_count          INTEGER NOT NULL DEFAULT 0,
    started_at             TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at            TIMESTAMPTZ NULL,
    error_message          TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_asin_health_runs_started_at
    ON public.asin_health_runs (started_at DESC);

-- RLS lockdown matching repo conventions
ALTER TABLE public.asin_health_config ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.asin_health_snapshots ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.asin_health_runs ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Allowed users read asin_health_config" ON public.asin_health_config;
CREATE POLICY "Allowed users read asin_health_config"
    ON public.asin_health_config FOR SELECT
    TO authenticated
    USING (public.is_allowed_user());

DROP POLICY IF EXISTS "Allowed users read asin_health_snapshots" ON public.asin_health_snapshots;
CREATE POLICY "Allowed users read asin_health_snapshots"
    ON public.asin_health_snapshots FOR SELECT
    TO authenticated
    USING (public.is_allowed_user());

DROP POLICY IF EXISTS "Allowed users read asin_health_runs" ON public.asin_health_runs;
CREATE POLICY "Allowed users read asin_health_runs"
    ON public.asin_health_runs FOR SELECT
    TO authenticated
    USING (public.is_allowed_user());

REVOKE INSERT, UPDATE, DELETE ON TABLE
    public.asin_health_config,
    public.asin_health_snapshots,
    public.asin_health_runs
    FROM authenticated;

GRANT ALL ON TABLE
    public.asin_health_config,
    public.asin_health_snapshots,
    public.asin_health_runs
    TO service_role;

GRANT SELECT ON TABLE
    public.asin_health_config,
    public.asin_health_snapshots,
    public.asin_health_runs
    TO authenticated;
