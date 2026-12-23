import React from 'react';
import {
  AlertTriangle,
  Check,
  ExternalLink,
  KeyRound,
  Loader2,
  RotateCcw,
} from 'lucide-react';
import type { OpsAttentionItem } from '../types';
import type { PortalReloginTarget } from './AmazonSessionModal';
import { formatIstTime } from '../lib/logFilters';

interface OrdersNeedsAttentionProps {
  items: OpsAttentionItem[];
  busyId: number | null;
  onAction: (id: number, operation: 'mark_handled' | 'retry') => void;
  onRelogin: (target: PortalReloginTarget) => void;
}

const KIND_META: Record<string, { label: string; cls: string }> = {
  stuck_new: { label: 'Stuck New Order', cls: 'bg-amber-100 text-amber-800 border-amber-200' },
  hazmat_unavailable: { label: 'Hazmat / Disabled', cls: 'bg-orange-100 text-orange-800 border-orange-200' },
  session_expired: { label: 'Session Expired', cls: 'bg-rose-100 text-rose-800 border-rose-200' },
  missed_slot: { label: 'Missed Slot', cls: 'bg-rose-100 text-rose-800 border-rose-200' },
  label_mismatch: { label: 'Label Mismatch', cls: 'bg-rose-100 text-rose-800 border-rose-200' },
  worker_error: { label: 'Worker Timeout / Error', cls: 'bg-rose-100 text-rose-800 border-rose-200' },
};

function mapChannelToRelogin(ch: string, summary: string): PortalReloginTarget {
  const s = `${ch} ${summary}`.toLowerCase();
  if (s.includes('sellerflex') || s.includes('seller flex')) return 'sellerflex';
  if (s.includes('oms')) return 'omsguru';
  return 'amazon';
}

function getOmsUrl(item: OpsAttentionItem): string | null {
  const rawOmsId = String(item.details_json?.oms_batch_id || item.batch_id || '').trim();
  if (/^\d+$/.test(rawOmsId)) {
    return `https://client.omsguru.com/invoice_pack_logs/view/${rawOmsId}`;
  }
  const ch = (item.channel || '').toLowerCase();
  if (['flex', 'df', 'fc', 'flipkart', 'omsguru'].some((k) => ch.includes(k)) || item.batch_id) {
    return 'https://client.omsguru.com/orders/newOrders';
  }
  return null;
}

export const OrdersNeedsAttention: React.FC<OrdersNeedsAttentionProps> = ({
  items,
  busyId,
  onAction,
  onRelogin,
}) => {
  const openItems = items.filter((i) => i.status === 'open');
  const retryingItems = items.filter((i) => i.status === 'retrying');

  if (!openItems.length && !retryingItems.length) return null;

  return (
    <div className="space-y-2.5">
      {retryingItems.length > 0 && (
        <section className="rounded-xl border border-blue-200 bg-blue-50/70 p-3 shadow-2xs space-y-1.5">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-xs font-bold text-blue-950 uppercase tracking-wide flex items-center gap-1.5">
              <Loader2 className="w-3.5 h-3.5 text-blue-600 animate-spin shrink-0" />
              Retrying Automatically ({retryingItems.length})
            </h2>
            <span className="text-[11px] text-blue-700 font-medium">
              No action needed — checking again shortly
            </span>
          </div>
          {retryingItems.map((item) => (
            <div
              key={item.id}
              className="rounded-lg border border-blue-200/80 bg-white px-3 py-2 flex flex-wrap items-center justify-between gap-2 text-xs"
            >
              <span className="text-slate-800 whitespace-pre-line break-words">
                <strong className="uppercase text-blue-700 mr-1.5">{item.channel || item.kind}</strong>
                {item.summary}
              </span>
              <span className="text-[10px] font-mono-num text-slate-400">
                {formatIstTime(item.created_at)}
              </span>
            </div>
          ))}
        </section>
      )}

      {openItems.length > 0 && (
        <section className="rounded-xl border border-rose-200 bg-rose-50/70 p-3.5 shadow-2xs space-y-2.5">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-xs font-bold text-rose-950 uppercase tracking-wide flex items-center gap-1.5">
              <AlertTriangle className="w-4 h-4 text-rose-600 shrink-0" />
              Needs Attention ({openItems.length})
            </h2>
            <span className="text-[11px] text-rose-700 font-medium">
              Quarantined / operator action required
            </span>
          </div>

          <div className="space-y-2">
            {openItems.map((item) => {
          const meta = KIND_META[item.kind] || {
            label: item.kind,
            cls: 'bg-slate-100 text-slate-800 border-slate-200',
          };
          const isBusy = busyId === item.id;
          const omsUrl = getOmsUrl(item);
          const isSession = item.kind === 'session_expired';

          return (
            <div
              key={item.id}
              className="rounded-lg border border-rose-200/80 bg-white px-3 py-2.5 flex flex-col sm:flex-row sm:items-center justify-between gap-2.5 text-xs"
            >
              <div className="min-w-0 space-y-1">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className={`px-2 py-0.5 rounded-full text-[10px] font-bold border ${meta.cls}`}>
                    {meta.label}
                  </span>
                  {item.channel && (
                    <span className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-700 text-[10px] font-semibold uppercase">
                      {item.channel}
                    </span>
                  )}
                  {item.batch_id && (
                    <span className="text-[11px] font-mono text-slate-700 font-semibold">
                      Batch: {item.batch_id}
                    </span>
                  )}
                  {item.shipment_id && (
                    <span className="text-[11px] font-mono text-slate-600">
                      SID: {item.shipment_id}
                    </span>
                  )}
                  {item.order_id && (
                    <span className="text-[11px] font-mono text-slate-600">
                      Order: {item.order_id}
                    </span>
                  )}
                  <span className="text-[10px] font-mono-num text-slate-400">
                    {formatIstTime(item.created_at)}
                  </span>
                </div>
                <p className="text-[11.5px] text-slate-800 whitespace-pre-line break-words leading-snug">
                  {item.summary}
                </p>
              </div>

              <div className="flex flex-wrap items-center gap-1.5 shrink-0">
                <button
                  type="button"
                  onClick={() => {
                    try {
                      void navigator.clipboard?.writeText(item.summary);
                    } catch {
                      // ignore clipboard errors on restricted contexts
                    }
                  }}
                  className="min-h-[30px] px-2.5 py-1 rounded-md border border-slate-300 bg-white hover:bg-slate-50 text-slate-700 text-[11px] font-semibold cursor-pointer"
                  title="Copy alert details & picklist IDs"
                >
                  Copy
                </button>
                {isSession ? (
                  <button
                    type="button"
                    onClick={() => onRelogin(mapChannelToRelogin(item.channel, item.summary))}
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-700 text-white text-[11px] font-bold cursor-pointer"
                  >
                    <KeyRound className="w-3 h-3" />
                    Re-login
                  </button>
                ) : (
                  <button
                    type="button"
                    disabled={isBusy}
                    onClick={() => onAction(item.id, 'retry')}
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white text-[11px] font-bold cursor-pointer disabled:opacity-50"
                  >
                    {isBusy ? (
                      <Loader2 className="w-3 h-3 animate-spin" />
                    ) : (
                      <RotateCcw className="w-3 h-3" />
                    )}
                    Retry
                  </button>
                )}

                {omsUrl && (
                  <a
                    href={omsUrl}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-200 bg-slate-50 hover:bg-slate-100 text-slate-700 text-[11px] font-semibold"
                  >
                    OMSGuru <ExternalLink className="w-3 h-3" />
                  </a>
                )}

                <button
                  type="button"
                  disabled={isBusy}
                  onClick={() => onAction(item.id, 'mark_handled')}
                  className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 text-[11px] font-semibold cursor-pointer disabled:opacity-50"
                >
                  <Check className="w-3 h-3 text-emerald-600" />
                  Mark Handled
                </button>
              </div>
            </div>
          );
        })}
      </div>
    </section>
      )}
    </div>
  );
};
