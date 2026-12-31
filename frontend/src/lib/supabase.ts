import { createClient, SupabaseClient } from '@supabase/supabase-js';
import { isOrdersTabJob, isOrdersTabRun, NON_ORDERS_SCAN_CHANNELS } from '../config/contracts';
import type {
  AdsBudgetLog,
  OmsOrder,
  OpsAttentionItem,
  OpsJob,
  OpsRun,
  OpsScheduleRow,
  OpsWorker,
  SkuCatalogItem,
} from '../types';

const supabaseUrl = (import.meta.env.VITE_SUPABASE_URL as string | undefined)?.trim() || '';
const supabaseAnonKey = (import.meta.env.VITE_SUPABASE_ANON_KEY as string | undefined)?.trim() || '';

export const isSupabaseConfigured = Boolean(supabaseUrl && supabaseAnonKey);

export const supabase: SupabaseClient | null = isSupabaseConfigured
  ? createClient(supabaseUrl, supabaseAnonKey)
  : null;

const OMS_ORDER_LIST_COLS =
  'brand,buyer_city,buyer_state,category_name,cgst_amount,channel_name,channel_order_id,channel_sku_raw,channel_sub_order_id,cost_of_goods,igst_amount,invoice_date,invoice_number,listing_sku_code,order_date,order_status,order_type,pack_qty,product_name,product_sku_code,qty,return_reason,return_sub_reason,sgst_amount,shipment_tracker,shipping_company,sla_date,synced_at,total,total_channel_fees';

export async function fetchOrdersFromSupabase(days = 30): Promise<OmsOrder[]> {
  if (!supabase) return [];
  const since = new Date(Date.now() - days * 86400 * 1000).toISOString();
  const byId = new Map<string, OmsOrder>();
  const pageSize = 1000;
  const maxPages = 30;
  for (let pageIdx = 0; pageIdx < maxPages; pageIdx++) {
    const from = pageIdx * pageSize;
    const to = from + pageSize - 1;
    const { data, error } = await supabase
      .from('oms_orders')
      .select(OMS_ORDER_LIST_COLS)
      .gte('order_date', since)
      .order('order_date', { ascending: false })
      .order('channel_sub_order_id', { ascending: true })
      .range(from, to);

    if (error) throw error;
    const chunk = (data as unknown as OmsOrder[]) || [];
    for (const row of chunk) {
      if (row?.channel_sub_order_id) {
        byId.set(row.channel_sub_order_id, row);
      }
    }
    if (chunk.length < pageSize) {
      return Array.from(byId.values());
    }
  }
  throw new Error(`Order fetch exceeded ${maxPages * pageSize} rows (${days}d window); narrow date range.`);
}

export async function fetchSkuCatalogFromSupabase(): Promise<SkuCatalogItem[]> {
  if (!supabase) return [];
  const { data, error } = await supabase
    .from('sku_catalog')
    .select('*')
    .order('product_sku_code', { ascending: true });

  if (error) throw error;
  return (data as SkuCatalogItem[]) || [];
}

export async function upsertSkuCatalogItem(item: Partial<SkuCatalogItem> & { product_sku_code: string }): Promise<void> {
  if (!supabase) return;
  const { error } = await supabase
    .from('sku_catalog')
    .upsert({ ...item, updated_at: new Date().toISOString() }, { onConflict: 'product_sku_code' });

  if (error) throw error;
}

export async function uploadSkuImage(skuCode: string, file: File): Promise<string> {
  if (!supabase) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ''));
      reader.onerror = () => reject(new Error('Failed to read image file'));
      reader.readAsDataURL(file);
    });
  }

  const ext = file.name.split('.').pop() || 'png';
  const safeName = skuCode.replace(/[^a-zA-Z0-9_-]/g, '_');
  const filePath = `${safeName}_${Date.now()}.${ext}`;

  const { error: uploadError } = await supabase.storage
    .from('sku-images')
    .upload(filePath, file);

  if (uploadError) throw uploadError;

  const { data } = supabase.storage.from('sku-images').getPublicUrl(filePath);
  return data.publicUrl;
}

export async function fetchAdsBudgetLogsFromSupabase(limit = 500): Promise<AdsBudgetLog[]> {
  if (!supabase) return [];
  const { data, error } = await supabase
    .from('ads_budget_logs')
    .select('*')
    .order('run_at', { ascending: false })
    .limit(limit);

  if (error) {
    console.warn('Could not load ads_budget_logs:', error.message);
    return [];
  }
  return (data as AdsBudgetLog[]) || [];
}

const OPS_RUN_LIST_COLS =
  'id,job_id,job_type,channel,status,started_at,finished_at,heartbeat_at,runner_host,current_step,error_summary,progress_json';

const OPS_JOB_LIST_COLS =
  'id,type,channel,params,source,priority,status,slot_key,requested_by,worker_host,created_at,started_at,finished_at,resolved_by_job_id,resolved_at';

const OPS_WORKER_COLS =
  'host,last_heartbeat_at,active_job_id,status,meta_json';

const OPS_SCHEDULE_COLS =
  'channel,enabled,time_slots,date_filter,updated_by,updated_at';

const OPS_ATTENTION_COLS =
  'id,kind,channel,batch_id,shipment_id,order_id,slot_key,summary,details_json,status,run_id,created_at,handled_at,handled_by';

function isoSinceHours(hours: number): string {
  return new Date(Date.now() - Math.max(1, hours) * 3600 * 1000).toISOString();
}

export async function fetchOpsRunLogTail(runId: number): Promise<string> {
  if (!supabase || !runId) return '';
  const { data, error } = await supabase
    .from('ops_runs')
    .select('log_tail')
    .eq('id', runId)
    .limit(1);
  if (error || !data || !data[0]) return '';
  return String((data[0] as { log_tail?: string }).log_tail || '');
}

export async function fetchOpsRunsFromSupabase(limit = 40): Promise<OpsRun[]> {
  if (!supabase) return [];
  const { data, error } = await supabase
    .from('ops_runs')
    .select(OPS_RUN_LIST_COLS)
    .order('started_at', { ascending: false })
    .limit(limit);

  if (error) {
    console.warn('Could not load ops_runs:', error.message);
    return [];
  }
  return (((data as unknown as Partial<OpsRun>[]) || [])).map((r) => ({
    ...r,
    log_tail: typeof r.log_tail === 'string' ? r.log_tail : '',
  })) as OpsRun[];
}

export async function fetchOpsJobsFromSupabase(limit = 30, sinceHours = 48): Promise<OpsJob[]> {
  if (!supabase) return [];
  let q = supabase
    .from('ops_jobs')
    .select(OPS_JOB_LIST_COLS)
    .order('id', { ascending: false })
    .limit(limit);
  if (sinceHours > 0) {
    q = q.gte('created_at', isoSinceHours(sinceHours));
  }
  const { data, error } = await q;

  if (error) {
    console.warn('Could not load ops_jobs:', error.message);
    return [];
  }
  return (data as OpsJob[]) || [];
}

/** Lightweight heartbeat/active-job poll (skips finished history rows). */
export async function fetchActiveOpsJobsAndWorkers(): Promise<{
  activeJobs: OpsJob[];
  workers: OpsWorker[];
}> {
  if (!supabase) return { activeJobs: [], workers: [] };
  const [jobsRes, workersRes] = await Promise.all([
    supabase
      .from('ops_jobs')
      .select(OPS_JOB_LIST_COLS)
      .in('status', ['queued', 'running'])
      .order('id', { ascending: false })
      .limit(20),
    supabase
      .from('ops_workers')
      .select(OPS_WORKER_COLS)
      .order('host', { ascending: true }),
  ]);
  return {
    activeJobs: jobsRes.error ? [] : ((jobsRes.data as OpsJob[]) || []),
    workers: workersRes.error ? [] : ((workersRes.data as OpsWorker[]) || []),
  };
}

export function isPrintQueueJob(j: Partial<OpsJob>): boolean {
  const ch = String(j.channel || '').trim().toLowerCase();
  if (ch === 'print_queue' || ch === 'print') return true;
  const p = j.params && typeof j.params === 'object' ? (j.params as Record<string, unknown>) : null;
  if (p && p.print_action) return true;
  const host = String(j.worker_host || '').trim().toLowerCase();
  return host.endsWith(':print');
}

export function isPrintQueueRun(r: Partial<OpsRun>): boolean {
  const ch = String(r.channel || '').trim().toLowerCase();
  if (ch === 'print_queue' || ch === 'print') return true;
  const step = String(r.current_step || '').trim().toLowerCase();
  if (step.startsWith('print_queue')) return true;
  const host = String(r.runner_host || '').trim().toLowerCase();
  return host.endsWith(':print');
}

export async function fetchOpsRunsForOrdersTab(
  orderLimit = 30,
  syncLimit = 15,
  sinceHours: number | null = 48
): Promise<OpsRun[]> {
  if (!supabase) return [];
  let orderQ = supabase
    .from('ops_runs')
    .select(OPS_RUN_LIST_COLS)
    .in('job_type', ['pick', 'process'])
    .order('started_at', { ascending: false })
    .limit(orderLimit);
  let syncQ = supabase
    .from('ops_runs')
    .select(OPS_RUN_LIST_COLS)
    .in('job_type', ['sync', 'scan'])
    .not('channel', 'in', `(${NON_ORDERS_SCAN_CHANNELS.join(',')})`)
    .order('started_at', { ascending: false })
    .limit(syncLimit);
  if (sinceHours !== null && sinceHours > 0) {
    const sinceIso = isoSinceHours(sinceHours);
    orderQ = orderQ.gte('started_at', sinceIso);
    syncQ = syncQ.gte('started_at', sinceIso);
  }
  const [orderRes, syncRes] = await Promise.all([orderQ, syncQ]);
  if (orderRes.error) console.warn('Could not load order ops_runs:', orderRes.error.message);
  if (syncRes.error) console.warn('Could not load sync ops_runs:', syncRes.error.message);
  const merged = new Map<number, OpsRun>();
  for (const raw of [
    ...((orderRes.data as unknown as Partial<OpsRun>[]) || []),
    ...((syncRes.data as unknown as Partial<OpsRun>[]) || []),
  ]) {
    const r = { ...raw, log_tail: typeof raw?.log_tail === 'string' ? raw.log_tail : '' } as OpsRun;
    if (r?.id && !isPrintQueueRun(r) && isOrdersTabRun(r)) merged.set(r.id, r);
  }
  return Array.from(merged.values()).sort(
    (a, b) => new Date(b.started_at).getTime() - new Date(a.started_at).getTime()
  );
}

export async function fetchOpsJobsForOrdersTab(
  orderLimit = 30,
  syncLimit = 15,
  sinceHours: number | null = 48
): Promise<OpsJob[]> {
  if (!supabase) return [];
  let orderQ = supabase
    .from('ops_jobs')
    .select(OPS_JOB_LIST_COLS)
    .in('type', ['pick', 'process'])
    .order('id', { ascending: false })
    .limit(orderLimit);
  let syncQ = supabase
    .from('ops_jobs')
    .select(OPS_JOB_LIST_COLS)
    .in('type', ['sync', 'scan'])
    .not('channel', 'in', `(${NON_ORDERS_SCAN_CHANNELS.join(',')})`)
    .order('id', { ascending: false })
    .limit(syncLimit);
  if (sinceHours !== null && sinceHours > 0) {
    const sinceIso = isoSinceHours(sinceHours);
    orderQ = orderQ.gte('created_at', sinceIso);
    syncQ = syncQ.gte('created_at', sinceIso);
  }
  const [orderRes, syncRes] = await Promise.all([orderQ, syncQ]);
  if (orderRes.error) console.warn('Could not load order ops_jobs:', orderRes.error.message);
  if (syncRes.error) console.warn('Could not load sync ops_jobs:', syncRes.error.message);
  const merged = new Map<number, OpsJob>();
  for (const j of [...((orderRes.data as OpsJob[]) || []), ...((syncRes.data as OpsJob[]) || [])]) {
    if (j?.id && !isPrintQueueJob(j) && isOrdersTabJob(j)) merged.set(j.id, j);
  }
  return Array.from(merged.values()).sort((a, b) => b.id - a.id);
}

export async function fetchOpsWorkersFromSupabase(opts?: { throwOnError?: boolean }): Promise<OpsWorker[]> {
  if (!supabase) return [];
  const { data, error } = await supabase
    .from('ops_workers')
    .select(OPS_WORKER_COLS)
    .order('host', { ascending: true });

  if (error) {
    console.warn('Could not load ops_workers:', error.message);
    if (opts?.throwOnError) throw new Error(error.message);
    return [];
  }
  return (data as OpsWorker[]) || [];
}

export async function fetchOpsSchedulesFromSupabase(): Promise<OpsScheduleRow[]> {
  if (!supabase) return [];
  const { data, error } = await supabase
    .from('ops_schedule')
    .select(OPS_SCHEDULE_COLS)
    .order('channel', { ascending: true });

  if (error) {
    console.warn('Could not load ops_schedule:', error.message);
    return [];
  }
  return (data as OpsScheduleRow[]) || [];
}

export async function fetchOpsAttentionFromSupabase(
  status: string | 'active_and_resolved' = 'open',
  limit = 40
): Promise<OpsAttentionItem[]> {
  if (!supabase) return [];
  if (status === 'active_and_resolved') {
    const startOfToday = new Date();
    startOfToday.setHours(0, 0, 0, 0);
    const [activeRes, resolvedRes] = await Promise.all([
      supabase
        .from('ops_attention')
        .select(OPS_ATTENTION_COLS)
        .in('status', ['open', 'retrying'])
        .order('created_at', { ascending: false })
        .limit(limit),
      supabase
        .from('ops_attention')
        .select(OPS_ATTENTION_COLS)
        .eq('status', 'handled')
        .ilike('handled_by', 'auto_resolved%')
        .gte('handled_at', startOfToday.toISOString())
        .order('handled_at', { ascending: false })
        .limit(15),
    ]);
    // Backwards-compat if 008 CHECK constraint hasn't added 'retrying' yet
    let activeRows: OpsAttentionItem[] = [];
    if (activeRes.error) {
      const fb = await supabase
        .from('ops_attention')
        .select(OPS_ATTENTION_COLS)
        .eq('status', 'open')
        .order('created_at', { ascending: false })
        .limit(limit);
      if (fb.error) console.warn('Could not load ops_attention:', fb.error.message);
      activeRows = (fb.data as OpsAttentionItem[]) || [];
    } else {
      activeRows = (activeRes.data as OpsAttentionItem[]) || [];
    }
    const resolvedRows = resolvedRes.error ? [] : ((resolvedRes.data as OpsAttentionItem[]) || []);
    return [...activeRows, ...resolvedRows];
  }

  const { data, error } = await supabase
    .from('ops_attention')
    .select(OPS_ATTENTION_COLS)
    .eq('status', status)
    .order('created_at', { ascending: false })
    .limit(limit);

  if (error) {
    console.warn('Could not load ops_attention:', error.message);
    return [];
  }
  return (data as OpsAttentionItem[]) || [];
}

export async function fetchLatestOrderSyncTime(): Promise<string | null> {
  if (!supabase) return null;
  const { data, error } = await supabase
    .from('oms_orders')
    .select('synced_at')
    .order('synced_at', { ascending: false })
    .limit(1);

  if (error || !data || !data[0]) return null;
  return (data[0] as { synced_at?: string }).synced_at || null;
}

export async function fetchLastSyncOkByChannel(opts?: { throwOnError?: boolean }): Promise<Record<string, string | null>> {
  const out: Record<string, string | null> = { oms: null, flipkart: null, amazon_sc: null };
  if (!supabase) return out;
  const results = await Promise.all(
    (['oms', 'flipkart', 'amazon_sc'] as const).map(async (ch) => {
      const { data, error } = await supabase!
        .from('ops_runs')
        .select('finished_at')
        .eq('job_type', 'sync')
        .eq('channel', ch)
        .eq('status', 'ok')
        .order('finished_at', { ascending: false })
        .limit(1);
      if (error && opts?.throwOnError) throw new Error(error.message);
      const ts = data && data[0] ? (data[0] as { finished_at?: string }).finished_at || null : null;
      return [ch, ts] as const;
    })
  );
  for (const [ch, ts] of results) {
    out[ch] = ts;
  }
  return out;
}
