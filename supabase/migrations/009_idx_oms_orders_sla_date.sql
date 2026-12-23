-- Add index on oms_orders.sla_date to keep CPT/SLA queries fast as order history grows.
CREATE INDEX IF NOT EXISTS idx_oms_orders_sla_date
  ON public.oms_orders (sla_date);
