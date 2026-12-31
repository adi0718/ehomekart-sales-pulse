-- 014_audit_contract_fixes.sql
-- Idempotent remediation migration from full line-by-line audit (baseline 5324b38).
-- Fixes:
--   1. Restores ads_reset_drop & ads_payment_failure (dropped in 010) and adds 4 emitted kinds
--      (audit_nav_error, b2b_manual_required, b2b_packaging_option_missing, ghost_batch_missing_docs).
--   2. Locks public.mrp_label_master RLS to public.is_allowed_user() + explicit REVOKEs.
--   3. Fixes required_profiles_for_job() so local scan jobs (print_queue, health_check, etc.)
--      do not unnecessarily block on 'omsguru'.
--   4. Adds budget_added & acos_7d columns to public.ads_budget_logs for ads_shadow_sim.
--   5. Adds missing REVOKE ALL FROM anon on newer tables (000, 012, 013).
--   6. Updates asin_health_config default our_seller_names to include RK World Infocom Pvt Ltd.
--   7. Restricts sku_catalog & sku-images writes to owner (service_role bypasses RLS).

-- 1. Expand ops_attention_kind_check
ALTER TABLE public.ops_attention
  DROP CONSTRAINT IF EXISTS ops_attention_kind_check;

ALTER TABLE public.ops_attention
  ADD CONSTRAINT ops_attention_kind_check
  CHECK (
    kind IN (
      'stuck_new',
      'hazmat_unavailable',
      'session_expired',
      'missed_slot',
      'label_mismatch',
      'worker_error',
      'pack_failed',
      'dispatch_pending',
      'portal_oms_mismatch',
      'ads_reset_drop',
      'ads_payment_failure',
      'audit_nav_error',
      'b2b_manual_required',
      'b2b_packaging_option_missing',
      'ghost_batch_missing_docs'
    )
  );

-- 2. Lock down public.mrp_label_master
DROP POLICY IF EXISTS "authenticated_read_mrp_label_master" ON public.mrp_label_master;
CREATE POLICY "authenticated_read_mrp_label_master"
  ON public.mrp_label_master
  FOR SELECT
  TO authenticated
  USING (public.is_allowed_user());

REVOKE ALL ON TABLE public.mrp_label_master FROM anon;
REVOKE INSERT, UPDATE, DELETE ON TABLE public.mrp_label_master FROM authenticated;

-- 3. Stop locking 'omsguru' for non-OMS scan channels
CREATE OR REPLACE FUNCTION public.required_profiles_for_job(
  p_type TEXT,
  p_channel TEXT,
  p_params JSONB DEFAULT '{}'::JSONB
)
RETURNS TEXT[]
LANGUAGE plpgsql
IMMUTABLE
AS $$
DECLARE
  v_type TEXT := LOWER(COALESCE(p_type, ''));
  v_ch TEXT := LOWER(COALESCE(p_channel, ''));
BEGIN
  IF v_type = 'scan' THEN
    IF v_ch IN ('print_queue', 'print', 'health_check', 'clear_locks', 'worker_reload', 'pause_auto', 'resume_auto') THEN
      RETURN ARRAY[]::TEXT[];
    ELSIF v_ch = 'asin_health_scan' THEN
      RETURN ARRAY['amazon_sc']::TEXT[];
    ELSIF v_ch IN ('portal_audit', 'portal_canary') THEN
      RETURN ARRAY['omsguru']::TEXT[];
    END IF;
    RETURN ARRAY['omsguru']::TEXT[];
  ELSIF v_type = 'pick' THEN
    RETURN ARRAY['omsguru', 'sellerflex']::TEXT[];
  ELSIF v_type = 'process' THEN
    IF v_ch IN ('flex', 'amazon_flex', 'sellerflex') THEN
      RETURN ARRAY['omsguru', 'sellerflex']::TEXT[];
    END IF;
    RETURN ARRAY['omsguru']::TEXT[];
  ELSIF v_type = 'sync' THEN
    IF v_ch IN ('amazon_sc', 'amazon') THEN
      RETURN ARRAY['amazon_sc']::TEXT[];
    ELSIF v_ch IN ('flipkart', 'fk') THEN
      RETURN ARRAY['flipkart']::TEXT[];
    ELSIF v_ch IN ('firstcry', 'fc') THEN
      RETURN ARRAY['firstcry']::TEXT[];
    END IF;
    RETURN ARRAY['omsguru']::TEXT[];
  ELSIF v_type = 'ads' THEN
    RETURN ARRAY['amazon_sc']::TEXT[];
  END IF;
  RETURN ARRAY[]::TEXT[];
END;
$$;

-- 4. Add columns expected by ads_shadow_sim (nullable for backward compatibility)
ALTER TABLE public.ads_budget_logs
  ADD COLUMN IF NOT EXISTS budget_added NUMERIC(12, 2),
  ADD COLUMN IF NOT EXISTS acos_7d NUMERIC(8, 2);

-- 5. Least-privilege anon revokes
REVOKE ALL ON TABLE public.allowed_users FROM anon, authenticated;
REVOKE ALL ON TABLE public.accounting_exports FROM anon;
REVOKE ALL ON TABLE public.accounting_export_items FROM anon;
REVOKE ALL ON TABLE public.asin_health_config FROM anon;
REVOKE ALL ON TABLE public.asin_health_snapshots FROM anon;
REVOKE ALL ON TABLE public.asin_health_runs FROM anon;

-- 6. Align asin_health_config default sellers with API/Python
ALTER TABLE public.asin_health_config
  ALTER COLUMN our_seller_names SET DEFAULT ARRAY['ARK Traders', 'eHomeKart', 'RK World Infocom Pvt Ltd']::TEXT[];

-- 7. Restrict sku_catalog & sku-images mutations to owner (service_role bypasses RLS)
DROP POLICY IF EXISTS "Authenticated users can insert sku_catalog" ON public.sku_catalog;
DROP POLICY IF EXISTS "Allowed users insert sku_catalog" ON public.sku_catalog;
DROP POLICY IF EXISTS "Owner inserts sku_catalog" ON public.sku_catalog;
CREATE POLICY "Owner inserts sku_catalog"
  ON public.sku_catalog FOR INSERT
  TO authenticated
  WITH CHECK (
    public.is_allowed_user()
    AND LOWER(COALESCE(auth.jwt() ->> 'email', '')) = 'adi0723@gmail.com'
  );

DROP POLICY IF EXISTS "Authenticated users can update sku_catalog" ON public.sku_catalog;
DROP POLICY IF EXISTS "Allowed users update sku_catalog" ON public.sku_catalog;
DROP POLICY IF EXISTS "Owner updates sku_catalog" ON public.sku_catalog;
CREATE POLICY "Owner updates sku_catalog"
  ON public.sku_catalog FOR UPDATE
  TO authenticated
  USING (
    public.is_allowed_user()
    AND LOWER(COALESCE(auth.jwt() ->> 'email', '')) = 'adi0723@gmail.com'
  )
  WITH CHECK (
    public.is_allowed_user()
    AND LOWER(COALESCE(auth.jwt() ->> 'email', '')) = 'adi0723@gmail.com'
  );

DROP POLICY IF EXISTS "Authenticated upload access for sku-images" ON storage.objects;
DROP POLICY IF EXISTS "Allowed users upload sku-images" ON storage.objects;
DROP POLICY IF EXISTS "Owner uploads sku-images" ON storage.objects;
CREATE POLICY "Owner uploads sku-images"
  ON storage.objects FOR INSERT
  TO authenticated
  WITH CHECK (
    bucket_id = 'sku-images'
    AND public.is_allowed_user()
    AND LOWER(COALESCE(auth.jwt() ->> 'email', '')) = 'adi0723@gmail.com'
  );

DROP POLICY IF EXISTS "Authenticated update access for sku-images" ON storage.objects;
DROP POLICY IF EXISTS "Allowed users update sku-images" ON storage.objects;
DROP POLICY IF EXISTS "Owner updates sku-images" ON storage.objects;
CREATE POLICY "Owner updates sku-images"
  ON storage.objects FOR UPDATE
  TO authenticated
  USING (
    bucket_id = 'sku-images'
    AND public.is_allowed_user()
    AND LOWER(COALESCE(auth.jwt() ->> 'email', '')) = 'adi0723@gmail.com'
  )
  WITH CHECK (
    bucket_id = 'sku-images'
    AND public.is_allowed_user()
    AND LOWER(COALESCE(auth.jwt() ->> 'email', '')) = 'adi0723@gmail.com'
  );
