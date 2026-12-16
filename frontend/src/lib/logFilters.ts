import type { AdsBudgetLog } from '../types';

const ORDER_MODES = new Set([
  'sellerflex_pick',
  'oms_process',
  'oms_alert',
  'order_pipeline',
  'oms_df',
  'oms_firstcry',
]);

export function isOrderProcessingLog(log: AdsBudgetLog): boolean {
  const mode = (log.mode || '').toLowerCase();
  if (ORDER_MODES.has(mode)) return true;
  if (mode === 'relogin') {
    const label = `${log.account_name || ''} ${log.rule_label || ''}`.toLowerCase();
    return label.includes('omsguru') || label.includes('seller flex') || label.includes('sellerflex');
  }
  return false;
}

export function getIstDateStr(date: Date): string {
  return new Date(date.getTime() + 5.5 * 3600 * 1000).toISOString().slice(0, 10);
}

export function getIstHourMinute(date: Date): { hour: number; minute: number } {
  const ist = new Date(date.getTime() + 5.5 * 3600 * 1000);
  return { hour: ist.getUTCHours(), minute: ist.getUTCMinutes() };
}

export function formatIstTime(isoStr: string): string {
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return isoStr;
  return d.toLocaleTimeString('en-IN', {
    timeZone: 'Asia/Kolkata',
    hour: '2-digit',
    minute: '2-digit',
    hour12: true,
  });
}

export function formatIstDateShort(dateStr: string): string {
  if (!dateStr) return '';
  const parts = dateStr.split('-');
  if (parts.length !== 3) return dateStr;
  const d = new Date(`${dateStr}T00:00:00Z`);
  return d.toLocaleDateString('en-IN', { day: 'numeric', month: 'short', timeZone: 'UTC' });
}
