-- Migration 005: Performance indexes for oms_orders 62-day window & latest sync queries
CREATE INDEX IF NOT EXISTS idx_oms_orders_order_date
    ON public.oms_orders (order_date DESC, channel_sub_order_id);

CREATE INDEX IF NOT EXISTS idx_oms_orders_synced_at
    ON public.oms_orders (synced_at DESC);
