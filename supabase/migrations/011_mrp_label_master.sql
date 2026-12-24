-- 011_mrp_label_master.sql
-- Supabase master override/cache table for Amazon DF MRP / ASIN / MSKU / Title labels.
-- Merged with Excel `LABEL SHEET - RKW.xls` (`Sheet1`) so panel edits work immediately
-- even when Excel is open/locked on the office PC.

create table if not exists public.mrp_label_master (
    asin text primary key,
    merchant_sku text not null default '',
    mrp numeric(12, 2) not null default 0,
    title text not null default '',
    fnsku text default null,
    excel_sync_pending boolean not null default false,
    excel_synced_at timestamptz default null,
    source text not null default 'panel',
    updated_by text not null default '',
    updated_at timestamptz not null default now()
);

create index if not exists idx_mrp_label_master_sync_pending
    on public.mrp_label_master (excel_sync_pending)
    where excel_sync_pending = true;

alter table public.mrp_label_master enable row level security;

drop policy if exists "service_role_all_mrp_label_master" on public.mrp_label_master;
create policy "service_role_all_mrp_label_master"
    on public.mrp_label_master
    for all
    using (auth.role() = 'service_role')
    with check (auth.role() = 'service_role');

drop policy if exists "authenticated_read_mrp_label_master" on public.mrp_label_master;
create policy "authenticated_read_mrp_label_master"
    on public.mrp_label_master
    for select
    using (auth.role() = 'authenticated');

grant all on public.mrp_label_master to service_role;
grant select on public.mrp_label_master to authenticated;
