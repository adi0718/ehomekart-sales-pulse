import React, { useCallback, useEffect, useMemo, useState } from 'react';
import type { Session } from '@supabase/supabase-js';
import {
  AlertTriangle,
  Clock,
  Loader2,
  Play,
  RefreshCw,
  Search,
  ShieldAlert,
} from 'lucide-react';
import { formatIstTime } from '../lib/logFilters';

export interface CptOrderItem {
  order_id: string;
  sub_order_id: string;
  channel: string;
  channel_name: string;
  sku: string;
  qty: number;
  oms_status: string;
  platform_status: string;
  picklist_id: string;
  invoice_number: string;
  order_date: string;
  cpt_at: string;
  mins_left: number | null;
  sla_pending?: boolean;
  urgent: boolean;
  warning: boolean;
}

export interface CptFeed {
  updated_at: string | null;
  total: number;
  urgent_count: number;
  warning_count: number;
  orders: CptOrderItem[];
}

interface AllOrdersCptTabProps {
  session: Session | null;
}

const CH_BADGE: Record<string, string> = {
  FLEX: 'bg-orange-100 text-orange-800 border-orange-200',
  DF: 'bg-blue-100 text-blue-800 border-blue-200',
  FC: 'bg-pink-100 text-pink-800 border-pink-200',
  FK: 'bg-amber-100 text-amber-800 border-amber-200',
  OTHER: 'bg-slate-100 text-slate-700 border-slate-200',
};

function formatCptDateTime(isoStr: string): string {
  if (!isoStr) return '';
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return isoStr;
  return d.toLocaleString('en-IN', {
    timeZone: 'Asia/Kolkata',
    day: 'numeric',
    month: 'short',
    hour: 'numeric',
    minute: '2-digit',
    hour12: true,
  });
}

function getRowKey(o: CptOrderItem): string {
  return o.sub_order_id || `${o.channel}-${o.order_id}-${o.sku}`;
}

export const AllOrdersCptTab: React.FC<AllOrdersCptTabProps> = ({ session }) => {
  const [feed, setFeed] = useState<CptFeed | null>(null);
  const [loading, setLoading] = useState(false);
  const [chFilter, setChFilter] = useState<string>('ALL');
  const [slaFilter, setSlaFilter] = useState<'ALL' | 'URGENT' | 'SOON'>('ALL');
  const [query, setQuery] = useState('');
  const [selected, setSelected] = useState<string[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!session?.access_token) return;
    setLoading(true);
    try {
      const resp = await fetch('/api/order-actions?cpt_feed=1', {
        headers: { Authorization: `Bearer ${session.access_token}` },
        cache: 'no-store',
      });
      if (!resp.ok) return;
      const data = await resp.json();
      if (data?.feed) setFeed(data.feed);
    } catch {
      // ignore transient error
    } finally {
      setLoading(false);
    }
  }, [session?.access_token]);

  useEffect(() => {
    load();
    const t = window.setInterval(load, 30000);
    return () => window.clearInterval(t);
  }, [load]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (feed?.orders || []).filter((o) => {
      if (chFilter !== 'ALL' && String(o.channel || '').toUpperCase() !== chFilter) return false;
      if (slaFilter === 'URGENT' && !o.urgent) return false;
      if (slaFilter === 'SOON' && !(o.urgent || o.warning)) return false;
      if (q) {
        const hay = `${o.order_id} ${o.sub_order_id} ${o.sku} ${o.picklist_id} ${o.channel_name}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [feed?.orders, chFilter, slaFilter, query]);

  const urgentOrders = useMemo(
    () => (feed?.orders || []).filter((o) => o.urgent),
    [feed?.orders]
  );

  const triggerChannelProcess = async (ch: string, subset?: CptOrderItem[]) => {
    if (!session?.access_token) return;
    const apiCh = ch === 'FK' ? 'flipkart' : ch.toLowerCase();
    const picklistIds = Array.from(new Set((subset || []).map((o) => o.picklist_id).filter(Boolean)));
    const orderIds = Array.from(new Set((subset || []).map((o) => o.order_id).filter(Boolean)));
    setBusy(`proc_${ch}`);
    setToast(null);
    try {
      const resp = await fetch('/api/order-actions', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${session.access_token}` },
        body: JSON.stringify({
          action: apiCh === 'flex' ? 'flex_chain' : 'oms_process',
          channel: apiCh,
          dates: { today: true, tomorrow: true, future: false },
          batch_name: picklistIds[0] || undefined,
          order_ids: orderIds.length > 0 ? orderIds : undefined,
          dry_run: false,
        }),
      });
      const data = await resp.json().catch(() => ({}));
      setToast(
        resp.ok
          ? data?.message ||
              `Queued ${ch} processing${orderIds.length ? ` (${orderIds.length} selected order(s))` : ''}.`
          : data?.error || 'Failed to queue.'
      );
    } finally {
      setBusy(null);
    }
  };

  const triggerFallback = async (orders: CptOrderItem[]) => {
    if (!session?.access_token || orders.length === 0) return;
    setBusy('fallback');
    setToast(null);
    try {
      const ch = orders[0].channel.toLowerCase();
      const resp = await fetch('/api/order-actions', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${session.access_token}` },
        body: JSON.stringify({
          action: 'platform_fallback',
          channel: ch,
          batch_name: orders[0].picklist_id || '',
          order_ids: orders.map((o) => o.order_id),
          error_reason: 'manual_urgent_fallback',
        }),
      });
      const data = await resp.json().catch(() => ({}));
      setToast(resp.ok ? data?.message || 'Fallback queued.' : data?.error || 'Fallback failed.');
    } finally {
      setBusy(null);
    }
  };

  const selectedOrders = useMemo(
    () => (feed?.orders || []).filter((o) => selected.includes(getRowKey(o))),
    [feed?.orders, selected]
  );

  return (
    <div className="space-y-3">
      {/* Urgent <=10m SLA Banner */}
      {urgentOrders.length > 0 && (
        <section className="rounded-xl border-2 border-rose-500 bg-rose-50 p-3.5 space-y-2 shadow-sm">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-rose-800 font-bold text-sm">
              <ShieldAlert className="w-5 h-5 animate-pulse" />
              URGENT SLA: {urgentOrders.length} order(s) with ≤ 10 min left!
            </div>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                disabled={busy !== null}
                onClick={() => triggerChannelProcess(urgentOrders[0].channel, urgentOrders.filter((o) => o.channel === urgentOrders[0].channel))}
                className="px-2.5 py-1 rounded-lg bg-rose-600 text-white text-xs font-semibold hover:bg-rose-700 cursor-pointer"
              >
                Process {urgentOrders[0].channel} Now
              </button>
              <button
                type="button"
                disabled={busy !== null}
                onClick={() => triggerFallback(urgentOrders)}
                className="px-2.5 py-1 rounded-lg border border-rose-300 bg-white text-rose-700 text-xs font-semibold hover:bg-rose-100 cursor-pointer"
              >
                Platform Fallback
              </button>
            </div>
          </div>
          <div className="text-xs text-rose-800 flex flex-wrap gap-2">
            {urgentOrders.slice(0, 6).map((o) => (
              <span key={o.order_id} className="font-mono px-2 py-0.5 rounded bg-white border border-rose-200">
                {o.channel} · {o.order_id} · {o.mins_left}m
              </span>
            ))}
          </div>
        </section>
      )}

      {/* Main CPT Table */}
      <section className="bg-white rounded-xl border border-slate-200 p-3.5 space-y-3 shadow-2xs">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold text-slate-900">
              All Orders · CPT &amp; SLA Queue ({filtered.length})
            </h2>
            <p className="text-[11px] text-slate-500">
              Sorted by soonest CPT · {feed?.updated_at ? `Updated ${formatIstTime(feed.updated_at)} IST` : 'Waiting for first sync…'}
            </p>
          </div>
          <button
            type="button"
            onClick={load}
            disabled={loading}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-slate-200 text-xs text-slate-700 hover:bg-slate-50 cursor-pointer"
          >
            {loading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RefreshCw className="w-3.5 h-3.5" />}
            Refresh
          </button>
        </div>

        {toast && (
          <div className="text-xs px-3 py-1.5 rounded-lg bg-emerald-50 border border-emerald-200 text-emerald-800">
            {toast}
          </div>
        )}

        {/* Filters */}
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <div className="inline-flex rounded-lg bg-slate-100 p-0.5 border border-slate-200">
            {['ALL', 'FLEX', 'DF', 'FC', 'FK'].map((c) => (
              <button
                key={c}
                type="button"
                onClick={() => setChFilter(c)}
                className={`px-2 py-1 rounded-md font-medium cursor-pointer ${
                  chFilter === c ? 'bg-white text-slate-900 shadow-xs' : 'text-slate-600'
                }`}
              >
                {c}
              </button>
            ))}
          </div>

          <div className="inline-flex rounded-lg bg-slate-100 p-0.5 border border-slate-200">
            {(
              [
                ['ALL', 'All SLA'],
                ['URGENT', '≤10m Urgent'],
                ['SOON', '≤15m Warn'],
              ] as const
            ).map(([k, lbl]) => (
              <button
                key={k}
                type="button"
                onClick={() => setSlaFilter(k)}
                className={`px-2 py-1 rounded-md font-medium cursor-pointer ${
                  slaFilter === k ? 'bg-white text-slate-900 shadow-xs' : 'text-slate-600'
                }`}
              >
                {lbl}
              </button>
            ))}
          </div>

          <div className="relative flex-1 min-w-[180px]">
            <Search className="w-3.5 h-3.5 absolute left-2.5 top-2 text-slate-400" />
            <input
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Filter Order ID, SKU, or Picklist…"
              className="w-full pl-8 pr-2.5 py-1.5 rounded-lg border border-slate-200 bg-white text-slate-900 text-xs"
            />
          </div>
        </div>

        {/* Bulk Bar */}
        {selectedOrders.length > 0 && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-slate-50 border border-slate-200 px-3 py-2 text-xs">
            <span className="font-medium text-slate-700">{selectedOrders.length} order(s) selected</span>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                disabled={busy !== null}
                onClick={() => triggerChannelProcess(selectedOrders[0].channel, selectedOrders.filter((o) => o.channel === selectedOrders[0].channel))}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-slate-900 text-white font-medium cursor-pointer"
              >
                <Play className="w-3 h-3" /> Process Selected ({selectedOrders[0].channel})
              </button>
              <button
                type="button"
                disabled={busy !== null}
                onClick={() => triggerFallback(selectedOrders)}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-amber-300 bg-amber-50 text-amber-800 font-medium cursor-pointer"
              >
                <AlertTriangle className="w-3 h-3" /> Fallback Direct
              </button>
            </div>
          </div>
        )}

        {/* Table */}
        <div className="border border-slate-200 rounded-lg overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="bg-slate-50 text-[11px] text-slate-600">
              <tr>
                <th className="px-2.5 py-2 w-8"></th>
                <th className="px-2.5 py-2">Channel</th>
                <th className="px-2.5 py-2">Order ID</th>
                <th className="px-2.5 py-2">Picklist / Batch</th>
                <th className="px-2.5 py-2">SKU · Qty</th>
                <th className="px-2.5 py-2">CPT / SLA</th>
                <th className="px-2.5 py-2">Platform</th>
                <th className="px-2.5 py-2">OMS Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {filtered.length === 0 ? (
                <tr>
                  <td colSpan={8} className="px-3 py-6 text-center text-slate-500">
                    No active orders match these filters.
                  </td>
                </tr>
              ) : (
                filtered.map((o) => {
                  const rowKey = getRowKey(o);
                  const checked = selected.includes(rowKey);
                  const badge = CH_BADGE[o.channel] || CH_BADGE.OTHER;
                  const showMins = o.mins_left !== null && o.mins_left < 60;
                  return (
                    <tr
                      key={rowKey}
                      className={o.urgent ? 'bg-rose-50/70' : o.warning ? 'bg-amber-50/60' : 'hover:bg-slate-50'}
                    >
                      <td className="px-2.5 py-2">
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() =>
                            setSelected((prev) =>
                              checked ? prev.filter((x) => x !== rowKey) : [...prev, rowKey]
                            )
                          }
                        />
                      </td>
                      <td className="px-2.5 py-2">
                        <span className={`px-1.5 py-0.5 rounded border text-[10px] font-bold ${badge}`}>
                          {o.channel}
                        </span>
                      </td>
                      <td className="px-2.5 py-2 font-mono text-slate-900 font-medium">{o.order_id}</td>
                      <td className="px-2.5 py-2 font-mono text-[11px] text-slate-600">{o.picklist_id || '—'}</td>
                      <td className="px-2.5 py-2 text-slate-700 font-mono-num">
                        {o.sku} ×{o.qty}
                      </td>
                      <td className="px-2.5 py-2 font-mono-num whitespace-nowrap">
                        {o.cpt_at ? (
                          <div className="inline-flex items-center gap-1.5">
                            <Clock
                              className={`w-3 h-3 shrink-0 ${
                                o.urgent ? 'text-rose-600' : o.warning ? 'text-amber-600' : 'text-slate-400'
                              }`}
                            />
                            <span
                              className={
                                o.urgent
                                  ? 'font-semibold text-rose-700'
                                  : o.warning
                                  ? 'font-semibold text-amber-700'
                                  : 'text-slate-800'
                              }
                            >
                              {formatCptDateTime(o.cpt_at)}
                            </span>
                            {showMins && (
                              <span
                                className={`px-1.5 py-0.2 rounded text-[10px] font-bold ${
                                  o.urgent
                                    ? 'bg-rose-100 text-rose-700'
                                    : o.warning
                                    ? 'bg-amber-100 text-amber-800'
                                    : 'bg-slate-100 text-slate-700'
                                }`}
                              >
                                {o.mins_left! <= 0 ? 'DUE' : `${o.mins_left}m left`}
                              </span>
                            )}
                          </div>
                        ) : (
                          <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-slate-100 text-slate-600 text-[11px] font-medium">
                            Pending
                          </span>
                        )}
                      </td>
                      <td className="px-2.5 py-2 text-slate-600">{o.platform_status}</td>
                      <td className="px-2.5 py-2 font-medium text-slate-900">{o.oms_status}</td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
};
