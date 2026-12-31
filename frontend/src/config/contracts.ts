/**
 * Single source of truth for cross-layer EHOMEKART_SALES_PULSE contracts (Frontend TS).
 * Keep aligned with `scraper/ehk_contracts.py`.
 */

import type { OpsJob, OpsRun } from '../types';

export const DEFAULT_LABEL_PRINTER = 'TSC DA310';
export const DEFAULT_INVOICE_PRINTER = 'HP LaserJet Pro MFP M126 plus series';
export const DEFAULT_DF_SMALL_LABEL_PRINTER = 'TSC DA310 (Copy 1)';
export const DEFAULT_DF_LARGE_LABEL_PRINTER = 'HP LaserJet Pro MFP M126 plus series';

export const DEFAULT_LABEL_SETTINGS = {
  paper: '4x6',
  scaling: 'fit' as const,
  orientation: 'auto' as const,
  duplex: 'simplex' as const,
  copies: 1,
};

export const DEFAULT_INVOICE_SETTINGS = {
  paper: 'A5',
  scaling: 'fit' as const,
  orientation: 'portrait' as const,
  duplex: 'simplex' as const,
  copies: 1,
};

export const DEFAULT_DF_SMALL_LABEL_SETTINGS = {
  paper: '50x25mm',
  scaling: 'noscale' as const,
  orientation: 'portrait' as const,
  duplex: 'simplex' as const,
  copies: 1,
  layout: '1-up',
  offset_x_mm: 0,
  offset_y_mm: 0,
};

export const DEFAULT_DF_LARGE_LABEL_SETTINGS = {
  paper: 'A5',
  scaling: 'noscale' as const,
  orientation: 'landscape' as const,
  duplex: 'simplex' as const,
  copies: 1,
  layout: '2x3',
  offset_x_mm: 0,
  offset_y_mm: 0,
};

/** `ops_jobs.channel` values that share `type='scan'` but must NEVER appear in the Orders tab. */
export const NON_ORDERS_SCAN_CHANNELS = ['print_queue', 'print', 'asin_health_scan'] as const;

export const ORDERS_TAB_JOB_TYPES = ['pick', 'process', 'sync', 'scan'] as const;

const CHANNEL_ALIASES: Record<string, string> = {
  flex: 'flex',
  sellerflex: 'flex',
  amazon_flex: 'flex',
  'amazon flex': 'flex',
  df: 'df',
  amazon_df: 'df',
  'amazon df': 'df',
  direct: 'df',
  fc: 'fc',
  firstcry: 'fc',
  fk: 'flipkart',
  flipkart: 'flipkart',
  oms: 'oms',
  omsguru: 'oms',
  amazon: 'amazon_sc',
  amazon_sc: 'amazon_sc',
  amzsc: 'amazon_sc',
};

export function normalizeChannel(raw?: string | null): string {
  const s = String(raw || '').trim().toLowerCase();
  return CHANNEL_ALIASES[s] || s;
}

export function isNonOrdersScanChannel(channel?: string | null): boolean {
  const ch = String(channel || '').trim().toLowerCase();
  return (NON_ORDERS_SCAN_CHANNELS as readonly string[]).includes(ch);
}

export function isOrdersTabJob(j: Pick<OpsJob, 'type' | 'channel'>): boolean {
  if (!(ORDERS_TAB_JOB_TYPES as readonly string[]).includes(j.type)) return false;
  if (j.type === 'scan' && isNonOrdersScanChannel(j.channel)) return false;
  return true;
}

export function isOrdersTabRun(r: Pick<OpsRun, 'job_type' | 'channel'>): boolean {
  if (!(ORDERS_TAB_JOB_TYPES as readonly string[]).includes(r.job_type)) return false;
  if (r.job_type === 'scan' && isNonOrdersScanChannel(r.channel)) return false;
  return true;
}

/** Normalize batch IDs for cross-layer matching ('2026-12-31-24' -> 'B24', 'P1798704549760397' -> 'P0397'). */
export function normalizeBatchToken(raw?: string | null): string {
  const s = String(raw || '').trim().toUpperCase();
  if (!s) return '';
  const mDate = /^\d{4}-\d{2}-\d{2}-(\d+)$/.exec(s);
  if (mDate) return `B${Number(mDate[1])}`;
  const mB = /^B0*(\d+)$/.exec(s);
  if (mB) return `B${Number(mB[1])}`;
  const mP = /^P(\d{5,})$/.exec(s);
  if (mP) return `P${mP[1].slice(-4)}`;
  const mPs = /^P(\d{1,4})$/.exec(s);
  if (mPs) return `P${mPs[1].padStart(4, '0')}`;
  return s;
}
