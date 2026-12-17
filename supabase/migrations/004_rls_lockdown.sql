-- Migration 004: Production Supabase RLS Lockdown & Anon Privilege Revocation
-- Run scraper/sync_allowed_users_to_db.py FIRST so all allowlisted members exist in public.allowed_users.

-- 1. Align public.is_allowed_user() with explicit search_path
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

ALTER TABLE public.allowed_users ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.allowed_users FROM anon, authenticated;
GRANT ALL ON TABLE public.allowed_users TO service_role;

-- 2. public.oms_orders (SELECT only for allowlisted authenticated users)
ALTER TABLE public.oms_orders ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Authenticated users can read oms_orders" ON public.oms_orders;
DROP POLICY IF EXISTS "Authenticated users can insert oms_orders" ON public.oms_orders;
DROP POLICY IF EXISTS "Authenticated users can update oms_orders" ON public.oms_orders;
DROP POLICY IF EXISTS "Allowed users read oms_orders" ON public.oms_orders;
CREATE POLICY "Allowed users read oms_orders"
    ON public.oms_orders FOR SELECT
    TO authenticated
    USING (public.is_allowed_user());
REVOKE INSERT, UPDATE, DELETE ON TABLE public.oms_orders FROM authenticated;
GRANT SELECT ON TABLE public.oms_orders TO authenticated;

-- 3. public.sku_mapping (SELECT only for allowlisted authenticated users)
ALTER TABLE public.sku_mapping ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Authenticated users can read sku_mapping" ON public.sku_mapping;
DROP POLICY IF EXISTS "Allowed users read sku_mapping" ON public.sku_mapping;
CREATE POLICY "Allowed users read sku_mapping"
    ON public.sku_mapping FOR SELECT
    TO authenticated
    USING (public.is_allowed_user());
REVOKE INSERT, UPDATE, DELETE ON TABLE public.sku_mapping FROM authenticated;
GRANT SELECT ON TABLE public.sku_mapping TO authenticated;

-- 4. public.sku_catalog (allowlisted authenticated users may read + update/insert COGS)
ALTER TABLE public.sku_catalog ENABLE ROW LEVEL SECURITY;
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
GRANT SELECT, INSERT, UPDATE ON TABLE public.sku_catalog TO authenticated;

-- 5. public.ads_budget_logs (SELECT only for allowlisted authenticated users)
ALTER TABLE public.ads_budget_logs ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS "Authenticated users can read ads_budget_logs" ON public.ads_budget_logs;
DROP POLICY IF EXISTS "Allowed users read ads_budget_logs" ON public.ads_budget_logs;
CREATE POLICY "Allowed users read ads_budget_logs"
    ON public.ads_budget_logs FOR SELECT
    TO authenticated
    USING (public.is_allowed_user());
REVOKE INSERT, UPDATE, DELETE ON TABLE public.ads_budget_logs FROM authenticated;
GRANT SELECT ON TABLE public.ads_budget_logs TO authenticated;

-- 6. Storage policies for `sku-images` (require allowlist on INSERT & UPDATE)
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

-- 7. Explicitly revoke anon privileges across all app tables
REVOKE ALL ON TABLE
    public.oms_orders,
    public.sku_catalog,
    public.sku_mapping,
    public.ads_budget_logs,
    public.allowed_users,
    public.ops_runs,
    public.ops_jobs,
    public.ops_workers,
    public.ops_schedule,
    public.ops_attention
FROM anon;
