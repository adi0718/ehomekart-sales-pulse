-- Migration 012: Accounting CSV Exports & Zero-Double-Count Watermark
-- Run in Supabase SQL Editor (idempotent)

CREATE TABLE IF NOT EXISTS public.accounting_exports (
    export_id         TEXT PRIMARY KEY,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_by        TEXT NOT NULL DEFAULT '',
    date_ist          TEXT NOT NULL,
    filename          TEXT NOT NULL,
    file_path         TEXT NOT NULL DEFAULT '',
    total_skus        INTEGER NOT NULL DEFAULT 0,
    total_qty         INTEGER NOT NULL DEFAULT 0,
    order_count       INTEGER NOT NULL DEFAULT 0,
    date_range_start  TIMESTAMPTZ NULL,
    date_range_end    TIMESTAMPTZ NULL,
    csv_content       TEXT NOT NULL DEFAULT '',
    drive_written_at  TIMESTAMPTZ NULL
);

CREATE INDEX IF NOT EXISTS idx_accounting_exports_created_at
    ON public.accounting_exports (created_at DESC);

CREATE INDEX IF NOT EXISTS idx_accounting_exports_drive_pending
    ON public.accounting_exports (drive_written_at)
    WHERE drive_written_at IS NULL;

-- Join/watermark table so we never alter oms_orders or risk breaking OMSGuru sync upserts.
-- channel_sub_order_id PRIMARY KEY enforces zero double-counting at the database level.
CREATE TABLE IF NOT EXISTS public.accounting_export_items (
    channel_sub_order_id TEXT PRIMARY KEY REFERENCES public.oms_orders(channel_sub_order_id) ON DELETE CASCADE,
    export_id            TEXT NOT NULL REFERENCES public.accounting_exports(export_id) ON DELETE CASCADE,
    exported_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    sku                  TEXT NOT NULL,
    qty                  INTEGER NOT NULL DEFAULT 0,
    order_status         TEXT NOT NULL DEFAULT '',
    shipment_date        TIMESTAMPTZ NULL
);

CREATE INDEX IF NOT EXISTS idx_accounting_export_items_export_id
    ON public.accounting_export_items (export_id);

-- Atomic RPC helper: stamps unexported shipped rows in one transaction so concurrent
-- clicks can never double-count an order across multi-day gaps.
CREATE OR REPLACE FUNCTION public.create_accounting_export(
    p_export_id TEXT,
    p_created_by TEXT,
    p_date_ist TEXT,
    p_filename TEXT,
    p_file_path TEXT,
    p_items JSONB
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
    v_inserted INTEGER := 0;
    v_total_skus INTEGER := 0;
    v_total_qty INTEGER := 0;
    v_range_start TIMESTAMPTZ;
    v_range_end TIMESTAMPTZ;
    v_csv TEXT;
BEGIN
    IF p_items IS NULL OR jsonb_array_length(p_items) = 0 THEN
        RETURN jsonb_build_object('ok', false, 'error', 'No pending items to export.');
    END IF;

    INSERT INTO public.accounting_exports (
        export_id, created_by, date_ist, filename, file_path
    ) VALUES (
        p_export_id, COALESCE(p_created_by, ''), p_date_ist, p_filename, COALESCE(p_file_path, '')
    );

    WITH src AS (
        SELECT
            elem->>'channel_sub_order_id' AS channel_sub_order_id,
            elem->>'sku' AS sku,
            GREATEST(COALESCE((elem->>'qty')::INTEGER, 0), 0) AS qty,
            COALESCE(elem->>'order_status', '') AS order_status,
            NULLIF(elem->>'shipment_date', '')::TIMESTAMPTZ AS shipment_date
        FROM jsonb_array_elements(p_items) AS elem
        WHERE NULLIF(elem->>'channel_sub_order_id', '') IS NOT NULL
          AND NULLIF(elem->>'sku', '') IS NOT NULL
          AND GREATEST(COALESCE((elem->>'qty')::INTEGER, 0), 0) > 0
    ),
    ins AS (
        INSERT INTO public.accounting_export_items (
            channel_sub_order_id, export_id, sku, qty, order_status, shipment_date
        )
        SELECT channel_sub_order_id, p_export_id, sku, qty, order_status, shipment_date
        FROM src
        ON CONFLICT (channel_sub_order_id) DO NOTHING
        RETURNING sku, qty, shipment_date
    )
    SELECT
        COUNT(*)::INTEGER,
        COUNT(DISTINCT sku)::INTEGER,
        COALESCE(SUM(qty), 0)::INTEGER,
        MIN(shipment_date),
        MAX(shipment_date)
    INTO v_inserted, v_total_skus, v_total_qty, v_range_start, v_range_end
    FROM ins;

    IF v_inserted = 0 THEN
        DELETE FROM public.accounting_exports WHERE export_id = p_export_id;
        RETURN jsonb_build_object('ok', false, 'error', 'All selected orders were already exported.');
    END IF;

    SELECT E'SKU,QTY\n' || COALESCE(string_agg(line, E'\n' ORDER BY sku), '') || E'\n'
    INTO v_csv
    FROM (
        SELECT
            sku,
            CASE
                WHEN sku ~ '[",\r\n]' THEN '"' || replace(sku, '"', '""') || '"'
                ELSE sku
            END || ',' || SUM(qty)::TEXT AS line
        FROM public.accounting_export_items
        WHERE export_id = p_export_id
        GROUP BY sku
    ) agg;

    UPDATE public.accounting_exports
    SET
        total_skus = v_total_skus,
        total_qty = v_total_qty,
        order_count = v_inserted,
        date_range_start = v_range_start,
        date_range_end = v_range_end,
        csv_content = v_csv
    WHERE export_id = p_export_id;

    RETURN jsonb_build_object(
        'ok', true,
        'export_id', p_export_id,
        'date_ist', p_date_ist,
        'filename', p_filename,
        'file_path', p_file_path,
        'order_count', v_inserted,
        'total_skus', v_total_skus,
        'total_qty', v_total_qty,
        'date_range_start', v_range_start,
        'date_range_end', v_range_end,
        'csv_content', v_csv
    );
END;
$$;

REVOKE ALL ON FUNCTION public.create_accounting_export(TEXT, TEXT, TEXT, TEXT, TEXT, JSONB) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.create_accounting_export(TEXT, TEXT, TEXT, TEXT, TEXT, JSONB) TO service_role;

ALTER TABLE public.accounting_exports ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.accounting_export_items ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS "Allowed users read accounting_exports" ON public.accounting_exports;
CREATE POLICY "Allowed users read accounting_exports"
    ON public.accounting_exports FOR SELECT
    TO authenticated
    USING (public.is_allowed_user());

DROP POLICY IF EXISTS "Allowed users read accounting_export_items" ON public.accounting_export_items;
CREATE POLICY "Allowed users read accounting_export_items"
    ON public.accounting_export_items FOR SELECT
    TO authenticated
    USING (public.is_allowed_user());

REVOKE INSERT, UPDATE, DELETE ON TABLE public.accounting_exports, public.accounting_export_items FROM authenticated;
GRANT ALL ON TABLE public.accounting_exports, public.accounting_export_items TO service_role;
GRANT SELECT ON TABLE public.accounting_exports, public.accounting_export_items TO authenticated;
