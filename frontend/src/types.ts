export interface OmsOrder {
  channel_sub_order_id: string;
  channel_order_id: string;
  invoice_id: string;
  invoice_number: string;
  order_date: string | null;
  invoice_date: string | null;
  sla_date: string | null;
  shipment_date: string | null;
  delivery_date: string | null;
  return_date: string | null;
  return_delivered_date: string | null;
  channel_id: string;
  channel_name: string;
  warehouse_name: string;
  order_status: string;
  order_type: string;
  category_name: string;
  product_sku_code: string;
  channel_sku_raw?: string | null;
  brand?: string | null;
  pack_qty?: number | null;
  product_name: string;
  listing_sku_code: string;
  qty: number;
  selling_price_per_item: number;
  shipping_charge_per_item: number;
  promo_discount: number;
  total: number;
  cod_collectible: number;
  tax_rate: number;
  cgst_amount: number;
  sgst_amount: number;
  igst_amount: number;
  tax_due: number;
  tax_refund: number;
  cost_of_goods: number;
  total_channel_fees: number;
  settlement_amount: number;
  expected_payment: number;
  net_profit: number;
  payment_received: number;
  shipping_company: string;
  shipment_tracker: string;
  return_tracking_id: string;
  return_reason: string;
  return_sub_reason: string;
  buyer_name: string;
  buyer_city: string;
  buyer_state: string;
  buyer_pin_code: string;
  synced_at: string;
}

export interface SkuCatalogItem {
  product_sku_code: string;
  display_name: string;
  category_name: string;
  image_url: string;
  unit_cogs: number;
  updated_at: string;
}

export interface AdsBudgetLog {
  id: number;
  run_at: string;
  run_date_ist: string;
  account_name: string;
  mode: string;
  rule_label: string;
  budget_action: string;
  campaigns_count: number;
  status: string;
  message: string | null;
  dry_run: boolean;
}

export interface OpsRunStepEntry {
  step: string;
  ts: string;
}

export interface OpsRunProgress {
  steps?: OpsRunStepEntry[];
  ready?: number;
  packed?: number;
  new?: number;
  short?: number;
  expected?: number;
  label_pages?: number;
  invoice_pages?: number;
  files?: string[];
  emitted_files?: string[];
  drive_folder?: string;
  batch_id?: string;
  batch_name?: string;
  counts?: Record<string, unknown>;
  campaigns?: number;
  oob?: number;
  [key: string]: unknown;
}

export interface OpsRun {
  id: number;
  job_id: number | null;
  job_type: string;
  channel: string;
  runner_host: string;
  status: 'queued' | 'running' | 'ok' | 'partial' | 'error' | 'cancelled' | string;
  current_step: string;
  progress_json: OpsRunProgress;
  error_summary: string;
  log_tail: string;
  started_at: string;
  heartbeat_at: string;
  finished_at: string | null;
}

export interface OpsJob {
  id: number;
  type: 'pick' | 'process' | 'scan' | 'sync' | 'ads' | string;
  channel: string;
  params: Record<string, unknown>;
  source: 'manual' | 'schedule' | string;
  priority: number;
  status: 'queued' | 'running' | 'ok' | 'partial' | 'error' | 'cancelled' | 'missed' | string;
  slot_key: string | null;
  requested_by: string;
  worker_host: string;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  resolved_by_job_id?: number | null;
  resolved_at?: string | null;
}

export interface OpsWorker {
  host: string;
  last_heartbeat_at: string;
  active_job_id: number | null;
  status: string;
  meta_json?: Record<string, unknown>;
}

export type OpsSlotScope = 'default' | 'today' | 'today_tomorrow' | 'all';

export interface OpsTimeSlotObj {
  time: string;
  scope?: Exclude<OpsSlotScope, 'default'> | string;
  today?: boolean;
  tomorrow?: boolean;
  future?: boolean;
  future_date?: string;
}

export type OpsTimeSlot = string | OpsTimeSlotObj;

export interface OpsScheduleDateFilter {
  today: boolean;
  tomorrow: boolean;
  future: boolean;
  future_date: string;
}

export interface OpsScheduleRow {
  channel: 'flex' | 'df' | 'fc' | 'flipkart' | string;
  enabled: boolean;
  time_slots: OpsTimeSlot[];
  date_filter: OpsScheduleDateFilter;
  updated_by: string;
  updated_at: string;
}

export interface OpsAttentionItem {
  id: number;
  kind:
    | 'stuck_new'
    | 'hazmat_unavailable'
    | 'session_expired'
    | 'missed_slot'
    | 'label_mismatch'
    | 'worker_error'
    | string;
  channel: string;
  batch_id: string;
  shipment_id: string;
  order_id: string;
  slot_key: string;
  summary: string;
  details_json: Record<string, unknown>;
  status: 'open' | 'handled' | 'retried' | 'retrying' | string;
  run_id: number | null;
  created_at: string;
  handled_at: string | null;
  handled_by: string;
}

export type DashboardTab = 'sales' | 'orders' | 'cpt' | 'print' | 'accounting' | 'ads' | 'asin_health';
export type DateRangePreset = 'today' | 'yesterday' | '7d' | '15d' | '30d' | 'all' | 'custom';
export type StatusFilterMode = 'active' | 'all';
