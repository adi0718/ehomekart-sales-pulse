-- Migration 000: Prerequisite allowlist table & public.is_allowed_user() helper
-- Needed before 001_ops_runs.sql..003_ops_schedule_attention.sql if not yet applied from schema.sql

CREATE TABLE IF NOT EXISTS public.allowed_users (
    email      TEXT PRIMARY KEY,
    role       TEXT NOT NULL DEFAULT 'member',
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

GRANT ALL ON TABLE public.allowed_users TO service_role;
GRANT EXECUTE ON FUNCTION public.is_allowed_user() TO authenticated, service_role;
