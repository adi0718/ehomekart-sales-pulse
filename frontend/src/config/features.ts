/**
 * Reversible OMS-only feature flag.
 * Defaults to `true` while direct Amazon / Flipkart browser automation is paused.
 * Set `VITE_OMS_ONLY_MODE=false` in Vercel / .env to restore all API-backed tabs & controls.
 */
export const OMS_ONLY_MODE = import.meta.env.VITE_OMS_ONLY_MODE !== 'false';

/**
 * Targeted Ads-only override while OMS_ONLY_MODE stays active.
 * Uses the official Amazon Ads API engine (zero browser scraping).
 * Set `VITE_OMS_ALLOW_ADS=false` to re-gate the Ads Bot tab instantly.
 */
export const OMS_ALLOW_ADS = import.meta.env.VITE_OMS_ALLOW_ADS !== 'false';
export const SHOW_ADS_TAB = !OMS_ONLY_MODE || OMS_ALLOW_ADS;

export const OMS_ONLY_WORKER_LANES = [
  { id: 'print', label: 'print' },
  { id: 'orders', label: 'orders' },
  { id: 'orders_oms2', label: 'orders oms2' },
  { id: 'sync_oms', label: 'sync oms' },
] as const;

export const FULL_WORKER_LANES = [
  { id: 'print', label: 'print' },
  { id: 'orders', label: 'orders' },
  { id: 'orders_oms2', label: 'orders oms2' },
  { id: 'audit', label: 'audit' },
  { id: 'sync_amazon', label: 'sync amz' },
  { id: 'sync_flipkart', label: 'sync fk' },
  { id: 'sync_firstcry', label: 'sync fc' },
  { id: 'sync_oms', label: 'sync oms' },
  { id: 'background', label: 'background' },
] as const;
