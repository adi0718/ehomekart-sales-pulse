import React from 'react';
import { ChannelLogo } from './ChannelLogo';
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
  onFcDecision?: (item: OpsAttentionItem, decision: 'skip' | 'process') => void;
}

const KIND_META: Record<string, { label: string; cls: string }> = {
  stuck_new: { label: 'Stuck New Order', cls: 'bg-warning-soft text-warning border-warning/35' },
  hazmat_unavailable: { label: 'Hazmat / Disabled', cls: 'bg-accent-soft text-accent-text border-accent/35' },
  session_expired: { label: 'Session Expired', cls: 'bg-danger-soft text-danger border-danger/35' },
  missed_slot: { label: 'Missed Slot', cls: 'bg-danger-soft text-danger border-danger/35' },
  label_mismatch: { label: 'Label Mismatch', cls: 'bg-danger-soft text-danger border-danger/35' },
  portal_oms_mismatch: { label: 'Portal Truth Mismatch', cls: 'bg-fuchsia-100 text-fuchsia-900 border-fuchsia-300' },
  audit_nav_error: { label: 'Audit Nav Error', cls: 'bg-warning-soft text-warning border-warning/35' },
  dispatch_pending: { label: 'Dispatch Pending', cls: 'bg-warning-soft text-warning border-warning/35' },
  pack_failed: { label: 'Pack Failed', cls: 'bg-danger-soft text-danger border-danger/35' },
  worker_error: { label: 'Worker Timeout / Error', cls: 'bg-danger-soft text-danger border-danger/35' },
};

interface FcSkuLine {
  sku: string;
  qty: number | null;
}

interface FcSplitRow {
  order_id: string;
  sku_lines: FcSkuLine[];
  qty: number | null;
  reason: string;
}

function getFcSplitRows(item: OpsAttentionItem): FcSplitRow[] {
  const d = item.details_json || {};
  if (Array.isArray(d.items) && d.items.length > 0) {
    return d.items.map((it: any) => {
      const skus: string[] = Array.isArray(it?.skus)
        ? it.skus.map((s: any) => String(s || '').trim()).filter(Boolean)
        : [];
      const qtyVal = typeof it?.qty === 'number' ? it.qty : null;
      const lines: FcSkuLine[] =
        Array.isArray(it?.sku_lines) && it.sku_lines.length > 0
          ? it.sku_lines.map((ln: any) => ({
              sku: String(ln?.sku || '—'),
              qty: typeof ln?.qty === 'number' ? ln.qty : null,
            }))
          : skus.map((sku) => ({ sku, qty: skus.length === 1 ? qtyVal : null }));
      return {
        order_id: String(it?.order_id || '—'),
        sku_lines: lines,
        qty: qtyVal,
        reason: String(it?.reason || ''),
      };
    });
  }
  const oids: string[] = Array.isArray(d.order_ids)
    ? d.order_ids.map((x: any) => String(x || '').trim()).filter(Boolean)
    : item.order_id
    ? [String(item.order_id).trim()]
    : [];
  const skus: string[] = Array.isArray(d.skus)
    ? d.skus.map((s: any) => String(s || '').trim()).filter(Boolean)
    : [];
  const totalQty = typeof d.total_qty === 'number' ? d.total_qty : null;
  const rawLines: FcSkuLine[] =
    Array.isArray(d.sku_lines) && d.sku_lines.length > 0
      ? d.sku_lines.map((ln: any) => ({
          sku: String(ln?.sku || '—'),
          qty: typeof ln?.qty === 'number' ? ln.qty : null,
        }))
      : skus.map((sku) => ({ sku, qty: skus.length === 1 ? totalQty : null }));
  const multiSkuSet = new Set(Array.isArray(d.multi_sku_order_ids) ? d.multi_sku_order_ids.map(String) : []);
  const multiQtySet = new Set(Array.isArray(d.multi_qty_order_ids) ? d.multi_qty_order_ids.map(String) : []);
  return oids.map((oid) => {
    const rs: string[] = [];
    if (multiSkuSet.has(oid) || skus.length > 1) rs.push('multi-SKU');
    if (multiQtySet.has(oid) || (typeof totalQty === 'number' && totalQty > 1)) rs.push('multi-qty');
    return {
      order_id: oid,
      sku_lines: oids.length === 1 ? rawLines : [],
      qty: oids.length === 1 ? totalQty : null,
      reason: rs.join(' & ') || 'check split',
    };
  });
}

function getDoNotShipIds(item: OpsAttentionItem): string[] {
  const raw = item.details_json?.do_not_ship_order_ids;
  if (!Array.isArray(raw)) return [];
  return raw.map((x) => String(x || '').trim()).filter(Boolean);
}

function isAutoResolvedItem(item: OpsAttentionItem): boolean {
  return item.status === 'handled' && String(item.handled_by || '').startsWith('auto_resolved');
}

function isPartialItem(item: OpsAttentionItem): boolean {
  if (item.status !== 'open') return false;
  const d = item.details_json || {};
  return (
    item.kind === 'dispatch_pending' ||
    item.kind === 'stuck_new' ||
    String(d.state || '').toLowerCase() === 'partial' ||
    (Array.isArray(d.missing_order_ids) && d.missing_order_ids.length > 0 && Number(d.label_pages || 0) > 0)
  );
}

function mapChannelToRelogin(ch: string, summary: string): PortalReloginTarget {
  const s = `${ch} ${summary}`.toLowerCase();
  if (s.includes('sellerflex') || s.includes('seller flex')) return 'sellerflex';
  if (s.includes('amazon df') || s === 'df ' || s.startsWith('df ') || s.includes('direct fulfillment')) return 'amazon_df';
  if (s.includes('firstcry') || s.startsWith('fc ')) return 'firstcry';
  if (s.includes('flipkart') || s.startsWith('fk ')) return 'flipkart';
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
  onFcDecision,
}) => {
  const nowMs = Date.now();
  // Persistent DO NOT PACK warnings never auto-hide until manually marked handled
  const doNotPackItems = items.filter(
    (i) => i.status !== 'handled' && getDoNotShipIds(i).length > 0
  );
  const openRedItems = items.filter(
    (i) => i.status === 'open' && !isPartialItem(i) && getDoNotShipIds(i).length === 0
  );
  const partialItems = items.filter(
    (i) => isPartialItem(i) && getDoNotShipIds(i).length === 0
  );
  const retryingItems = items.filter(
    (i) => i.status === 'retrying' && getDoNotShipIds(i).length === 0
  );
  const [dismissedAutoIds, setDismissedAutoIds] = React.useState<number[]>(() => {
    try {
      const raw = localStorage.getItem('ehk_dismissed_auto_resolved_ids');
      const arr = raw ? JSON.parse(raw) : [];
      return Array.isArray(arr) ? arr.filter((x) => typeof x === 'number').slice(-200) : [];
    } catch {
      return [];
    }
  });
  const dismissAutoResolved = (ids: number[]) => {
    setDismissedAutoIds((prev) => {
      const next = Array.from(new Set([...prev, ...ids])).slice(-200);
      try {
        localStorage.setItem('ehk_dismissed_auto_resolved_ids', JSON.stringify(next));
      } catch {
        // ignore storage quota errors
      }
      return next;
    });
  };
  const dismissedAutoSet = new Set(dismissedAutoIds);
  // Calm green auto-resolved banner fades after 30 minutes (still visible in history)
  const autoResolvedRecent = items.filter((i) => {
    if (!isAutoResolvedItem(i)) return false;
    if (dismissedAutoSet.has(i.id)) return false;
    const ts = new Date(i.handled_at || i.created_at).getTime();
    return !Number.isNaN(ts) && nowMs - ts <= 30 * 60 * 1000;
  });

  if (
    !doNotPackItems.length &&
    !openRedItems.length &&
    !partialItems.length &&
    !retryingItems.length &&
    !autoResolvedRecent.length
  ) {
    return null;
  }

  return (
    <div className="space-y-2.5">
      {doNotPackItems.length > 0 && (
        <section className="rounded-xl border-2 border-danger bg-danger-soft p-3.5 shadow-sm space-y-2">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-xs font-extrabold text-danger uppercase tracking-wide flex items-center gap-1.5">
              <AlertTriangle className="w-4 h-4 text-danger shrink-0" />
              DO NOT PACK — Hold These Orders ({doNotPackItems.length})
            </h2>
            <span className="text-[11px] text-danger font-semibold">
              Stays visible until manually marked handled
            </span>
          </div>
          {doNotPackItems.map((item) => {
            const dns = getDoNotShipIds(item);
            const isBusy = busyId === item.id;
            return (
              <div
                key={item.id}
                className="rounded-lg border border-danger/55 bg-card px-3 py-2.5 flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs"
              >
                <div className="min-w-0 space-y-1">
                  <div className="font-extrabold text-danger font-mono break-all">
                    DO NOT PACK {dns.join(', ')}
                  </div>
                  <p className="text-[11.5px] text-fg break-words">{item.summary}</p>
                </div>
                <div className="flex items-center gap-1.5 shrink-0">
                  <button
                    type="button"
                    onClick={() => {
                      try {
                        void navigator.clipboard?.writeText(`DO NOT PACK ${dns.join(', ')}\n${item.summary}`);
                      } catch {
                        // ignore clipboard errors
                      }
                    }}
                    className="min-h-[30px] px-2.5 py-1 rounded-md border border-line-strong bg-card hover:bg-subtle text-fg-2 text-[11px] font-semibold cursor-pointer"
                  >
                    Copy
                  </button>
                  <button
                    type="button"
                    disabled={isBusy}
                    onClick={() => onAction(item.id, 'mark_handled')}
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-danger hover:bg-danger/90 text-on-accent text-[11px] font-bold cursor-pointer disabled:opacity-50"
                  >
                    <Check className="w-3 h-3" />
                    Mark Handled
                  </button>
                </div>
              </div>
            );
          })}
        </section>
      )}

      {retryingItems.length > 0 && (
        <section className="rounded-xl border border-accent/35 bg-accent-soft p-3 shadow-2xs space-y-1.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-xs font-bold text-accent-text uppercase tracking-wide flex items-center gap-1.5">
              <Loader2 className="w-3.5 h-3.5 text-accent-text animate-spin shrink-0" />
              Retrying Automatically ({retryingItems.length})
            </h2>
            <span className="text-[11px] text-accent-text font-medium">
              OMSGuru not packing / checking automatically — no action needed
            </span>
          </div>
          {retryingItems.map((item) => (
            <div
              key={item.id}
              className="rounded-lg border border-blue-200/80 bg-card px-3 py-2 flex flex-wrap items-center justify-between gap-2 text-xs"
            >
              <span className="text-fg whitespace-pre-line break-words">
                <strong className="uppercase text-accent-text mr-1.5">{item.channel || item.kind}</strong>
                {item.summary}
              </span>
              <span className="text-[11px] font-mono-num text-fg-muted">
                {formatIstTime(item.created_at)}
              </span>
            </div>
          ))}
        </section>
      )}

      {partialItems.length > 0 && (
        <section className="rounded-xl border border-warning/45 bg-warning-soft p-3 shadow-2xs space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-xs font-bold text-warning uppercase tracking-wide flex items-center gap-1.5">
              <AlertTriangle className="w-3.5 h-3.5 text-warning shrink-0" />
              Partial — Waiting ({partialItems.length})
            </h2>
            <span className="text-[11px] text-warning font-medium">
              Some docs ready; remaining orders need checking
            </span>
          </div>
          {partialItems.map((item) => {
            const d = item.details_json || {};
            const exp = Number(d.expected || 0);
            const lbl = Number(d.label_pages || 0);
            const miss = Array.isArray(d.missing_order_ids) ? d.missing_order_ids.length : Math.max(0, exp - lbl);
            const isBusy = busyId === item.id;
            return (
              <div
                key={item.id}
                className="rounded-lg border border-warning/35 bg-card px-3 py-2 flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs"
              >
                <div className="min-w-0 space-y-0.5">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="px-1.5 py-0.5 rounded bg-warning-soft text-warning text-[11px] font-bold uppercase">
                      {item.channel || item.kind}
                    </span>
                    {exp > 0 && (
                      <span className="text-[11px] font-semibold text-warning">
                        {lbl} ready · {miss} waiting
                      </span>
                    )}
                    <span className="text-[11px] font-mono-num text-fg-muted">
                      {formatIstTime(item.created_at)}
                    </span>
                  </div>
                  <p className="text-[11.5px] text-fg break-words">{item.summary}</p>
                </div>
                <div className="flex flex-wrap items-center gap-1.5 shrink-0">
                  <button
                    type="button"
                    disabled={isBusy}
                    onClick={() => onAction(item.id, 'retry')}
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-warning hover:bg-amber-700 text-on-accent text-[11px] font-bold cursor-pointer disabled:opacity-50"
                  >
                    {isBusy ? <Loader2 className="w-3 h-3 animate-spin" /> : <RotateCcw className="w-3 h-3" />}
                    Retry
                  </button>
                  <button
                    type="button"
                    disabled={isBusy}
                    onClick={() => onAction(item.id, 'mark_handled')}
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-line bg-card hover:bg-subtle text-fg-2 text-[11px] font-semibold cursor-pointer disabled:opacity-50"
                  >
                    <Check className="w-3 h-3 text-success" />
                    Mark Handled
                  </button>
                </div>
              </div>
            );
          })}
        </section>
      )}

      {openRedItems.length > 0 && (
        <section className="rounded-xl border border-danger/35 bg-danger-soft p-3.5 shadow-2xs space-y-2.5">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-xs font-bold text-danger uppercase tracking-wide flex items-center gap-1.5">
              <AlertTriangle className="w-4 h-4 text-danger shrink-0" />
              Needs Attention ({openRedItems.length})
            </h2>
            <span className="text-[11px] text-danger font-medium">
              Quarantined / operator action required
            </span>
          </div>

          <div className="space-y-2">
            {openRedItems.map((item) => {
          const meta = KIND_META[item.kind] || {
            label: item.kind,
            cls: 'bg-subtle text-fg border-line',
          };
          const isBusy = busyId === item.id;
          const omsUrl = getOmsUrl(item);
          const isSession = item.kind === 'session_expired';
          const isFcSplit =
            String(item.channel || '').toLowerCase() === 'fc' &&
            (String(item.details_json?.reason || '').includes('multi_sku') ||
              String(item.summary || '').toLowerCase().includes('split required'));

          return (
            <div
              key={item.id}
              className="rounded-lg border border-rose-200/80 bg-card px-3 py-2.5 flex flex-col sm:flex-row sm:items-center justify-between gap-2.5 text-xs"
            >
              <div className="min-w-0 space-y-1">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className={`px-2 py-0.5 rounded-full text-[11px] font-bold border ${meta.cls}`}>
                    {meta.label}
                  </span>
                  {item.channel && (
                    <span className="inline-flex items-center px-1.5 py-0.5 rounded bg-subtle border border-line">
                      <ChannelLogo channel={item.channel} />
                    </span>
                  )}
                  {item.batch_id && (
                    <span className="text-[11px] font-mono text-fg-2 font-semibold">
                      Batch: {item.batch_id}
                    </span>
                  )}
                  {item.shipment_id && (
                    <span className="text-[11px] font-mono text-fg-2">
                      SID: {item.shipment_id}
                    </span>
                  )}
                  {item.order_id && (
                    <span className="text-[11px] font-mono text-fg-2">
                      Order: {item.order_id}
                    </span>
                  )}
                  <span className="text-[11px] font-mono-num text-fg-muted">
                    {formatIstTime(item.created_at)}
                  </span>
                </div>
                {isFcSplit ? (
                  <div className="mt-1.5 space-y-1.5">
                    <div className="text-[11px] font-semibold text-fg-2">
                      Decide <span className="text-warning">Skip</span> (manual on FC portal) or{' '}
                      <span className="text-success">Process</span> (run in OMSGuru):
                    </div>
                    <div
                      className="rounded-md border overflow-hidden"
                      style={{ borderColor: 'var(--border-card)', backgroundColor: 'var(--bg-subtle)' }}
                    >
                      <table className="w-full text-[11px] text-left">
                        <thead>
                          <tr
                            className="text-[10px] uppercase tracking-wide"
                            style={{ color: 'var(--text-muted)', borderBottom: '1px solid var(--border-card)' }}
                          >
                            <th className="px-2 py-1 font-semibold">Order ID</th>
                            <th className="px-2 py-1 font-semibold">SKU(s)</th>
                            <th className="px-2 py-1 font-semibold text-center">Qty</th>
                            <th className="px-2 py-1 font-semibold text-right">Flag</th>
                          </tr>
                        </thead>
                        <tbody>
                          {getFcSplitRows(item).map((row) => (
                            <tr
                              key={row.order_id}
                              style={{ borderTop: '1px solid var(--border-card)' }}
                            >
                              <td className="px-2 py-1 font-mono-num font-bold text-fg whitespace-nowrap">
                                {row.order_id}
                              </td>
                              <td className="px-2 py-1 font-mono text-fg-2 break-all">
                                {row.sku_lines.length > 0 ? (
                                  <div className="space-y-0.5">
                                    {row.sku_lines.map((ln, idx) => (
                                      <div key={`${row.order_id}-s-${idx}`}>{ln.sku}</div>
                                    ))}
                                  </div>
                                ) : (
                                  '—'
                                )}
                              </td>
                              <td className="px-2 py-1 text-center font-mono-num font-bold text-fg whitespace-nowrap">
                                {row.sku_lines.length > 0 ? (
                                  <div className="space-y-0.5">
                                    {row.sku_lines.map((ln, idx) => (
                                      <div key={`${row.order_id}-q-${idx}`}>
                                        {ln.qty !== null ? ln.qty : '—'}
                                      </div>
                                    ))}
                                  </div>
                                ) : row.qty !== null ? (
                                  row.qty
                                ) : (
                                  '—'
                                )}
                              </td>
                              <td className="px-2 py-1 text-right whitespace-nowrap">
                                <span
                                  className="px-1.5 py-0.5 rounded border text-[10px] font-semibold"
                                  style={{
                                    backgroundColor: 'var(--warning-soft, rgba(245,158,11,0.18))',
                                    color: 'var(--warning, #fbbf24)',
                                    borderColor: 'color-mix(in srgb, var(--warning, #fbbf24) 38%, transparent)',
                                  }}
                                >
                                  {row.reason || 'split'}
                                </span>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                ) : (
                  <p className="text-[11.5px] text-fg whitespace-pre-line break-words leading-snug">
                    {item.summary}
                  </p>
                )}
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
                  className="min-h-[30px] px-2.5 py-1 rounded-md border border-line-strong bg-card hover:bg-subtle text-fg-2 text-[11px] font-semibold cursor-pointer"
                  title="Copy alert details & picklist IDs"
                >
                  Copy
                </button>
                {isFcSplit && onFcDecision && (
                  <>
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => onFcDecision(item, 'skip')}
                      className="min-h-[30px] px-2.5 py-1 rounded-md border border-warning/40 bg-warning-soft text-warning text-[11px] font-bold cursor-pointer disabled:opacity-50"
                      title="Confirm skipping this FirstCry multi-qty/SKU order (stops error alerts)"
                    >
                      Skip
                    </button>
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => onFcDecision(item, 'process')}
                      className="min-h-[30px] px-2.5 py-1 rounded-md border border-success/40 bg-success-soft text-success text-[11px] font-bold cursor-pointer disabled:opacity-50"
                      title="Approve processing this FirstCry order in OMSGuru and run now"
                    >
                      Process
                    </button>
                  </>
                )}
                {isSession ? (
                  <button
                    type="button"
                    onClick={() => onRelogin(mapChannelToRelogin(item.channel, item.summary))}
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-danger hover:bg-danger/90 text-on-accent text-[11px] font-bold cursor-pointer"
                  >
                    <KeyRound className="w-3 h-3" />
                    Re-login
                  </button>
                ) : (
                  <button
                    type="button"
                    disabled={isBusy}
                    onClick={() => onAction(item.id, 'retry')}
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-accent hover:bg-accent/90 text-on-accent text-[11px] font-bold cursor-pointer disabled:opacity-50"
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
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-line bg-subtle hover:bg-subtle text-fg-2 text-[11px] font-semibold"
                  >
                    OMSGuru <ExternalLink className="w-3 h-3" />
                  </a>
                )}

                <button
                  type="button"
                  disabled={isBusy}
                  onClick={() => onAction(item.id, 'mark_handled')}
                  className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-line bg-card hover:bg-subtle text-fg-2 text-[11px] font-semibold cursor-pointer disabled:opacity-50"
                >
                  <Check className="w-3 h-3 text-success" />
                  Mark Handled
                </button>
              </div>
            </div>
          );
        })}
      </div>
    </section>
      )}

      {autoResolvedRecent.length > 0 && (
        <section className="rounded-xl border border-success/35 bg-success-soft p-3 shadow-2xs space-y-1.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-xs font-bold text-success uppercase tracking-wide flex items-center gap-1.5">
              <Check className="w-3.5 h-3.5 text-success shrink-0" />
              Fixed Automatically ({autoResolvedRecent.length})
            </h2>
            <div className="flex items-center gap-2">
              <span className="text-[11px] text-success font-medium">
                Fades after 30 min · saved in history
              </span>
              <button
                type="button"
                onClick={() => dismissAutoResolved(autoResolvedRecent.map((i) => i.id))}
                className="text-[11px] font-semibold text-success hover:text-emerald-950 bg-card/90 hover:bg-card border border-success/35 rounded-md px-2 py-0.5 cursor-pointer transition-colors"
              >
                Dismiss all
              </button>
            </div>
          </div>
          {autoResolvedRecent.map((item) => {
            const d = item.details_json || {};
            const exp = Number(d.expected || 0);
            const saved = Number(d.label_pages || exp || 0);
            const badge = exp > 0 ? `Fixed automatically: ${saved}/${exp} saved` : 'Fixed automatically';
            return (
              <div
                key={item.id}
                className="rounded-lg border border-emerald-200/80 bg-card px-3 py-1.5 flex flex-wrap items-center justify-between gap-2 text-xs"
              >
                <span className="text-fg break-words">
                  <strong className="text-success mr-1.5">{badge}</strong>
                  <span className="text-fg-muted">
                    {item.channel?.toUpperCase()} {item.batch_id ? `· ${item.batch_id}` : ''}
                  </span>
                </span>
                <span className="text-[11px] font-mono-num text-fg-muted">
                  {formatIstTime(item.handled_at || item.created_at)}
                </span>
              </div>
            );
          })}
        </section>
      )}
    </div>
  );
};
