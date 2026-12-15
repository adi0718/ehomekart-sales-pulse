import React, { useMemo, useState } from 'react';
import type { OmsOrder, SkuCatalogItem } from '../types';
import {
  channelBadgeCode,
  formatINR,
  getPlaceholderThumb,
  isCancelledOrReturned,
  shortChannelLabel,
} from '../lib/formatters';

interface LatestOrdersFeedProps {
  orders: OmsOrder[];
  skuCatalog: Record<string, SkuCatalogItem>;
}

type FeedWindow = '2h' | '6h' | 'today';

export const LatestOrdersFeed: React.FC<LatestOrdersFeedProps> = ({ orders, skuCatalog }) => {
  const [windowMode, setWindowMode] = useState<FeedWindow>('2h');

  const recentOrders = useMemo(() => {
    const now = Date.now();
    const cutoff =
      windowMode === '2h'
        ? now - 2 * 3600 * 1000
        : windowMode === '6h'
        ? now - 6 * 3600 * 1000
        : now - 24 * 3600 * 1000;

    return orders
      .filter((o) => {
        if (!o.order_date) return false;
        const ts = new Date(o.order_date).getTime();
        return !Number.isNaN(ts) && ts >= cutoff;
      })
      .sort((a, b) => {
        const ta = a.order_date ? new Date(a.order_date).getTime() : 0;
        const tb = b.order_date ? new Date(b.order_date).getTime() : 0;
        return tb - ta;
      })
      .slice(0, 15);
  }, [orders, windowMode]);

  return (
    <section className="bg-white rounded-xl border border-slate-200 shadow-2xs overflow-hidden">
      <div className="px-4 py-3 border-b border-slate-100 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2.5">
          <h2 className="text-sm font-semibold text-slate-900">
            Latest Orders ({windowMode === '2h' ? 'Last 2 Hours' : windowMode === '6h' ? 'Last 6 Hours' : 'Today'})
          </h2>
          <span className="inline-flex items-center gap-1.5 text-[11px] font-medium px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700">
            <span className="w-1.5 h-1.5 rounded-full bg-emerald-500" />
            {recentOrders.length} Orders Live
          </span>
        </div>

        <div className="inline-flex rounded-lg bg-slate-100 p-0.5 border border-slate-200 text-[11px] font-medium">
          {(
            [
              ['2h', 'Last 2 Hours'],
              ['6h', 'Last 6 Hours'],
              ['today', 'Today'],
            ] as [FeedWindow, string][]
          ).map(([key, label]) => (
            <button
              key={key}
              type="button"
              onClick={() => setWindowMode(key)}
              className={`px-2.5 py-1 rounded-md transition-colors cursor-pointer ${
                windowMode === key
                  ? 'bg-blue-600 text-white shadow-xs'
                  : 'text-slate-600 hover:text-slate-900'
              }`}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {recentOrders.length === 0 ? (
        <div className="py-6 text-center text-xs text-slate-400">
          No orders recorded in this time window for the current filter.
        </div>
      ) : (
        <div className="divide-y divide-slate-100 max-h-72 overflow-y-auto">
          {recentOrders.map((o) => {
            const badge = channelBadgeCode(o.channel_name);
            const cancelled = isCancelledOrReturned(o.order_status);
            const dt = o.order_date ? new Date(o.order_date) : null;
            const minsAgo = dt ? Math.max(1, Math.round((Date.now() - dt.getTime()) / 60000)) : 0;
            const istTime = dt
              ? dt.toLocaleTimeString('en-IN', {
                  timeZone: 'Asia/Kolkata',
                  hour: '2-digit',
                  minute: '2-digit',
                  hour12: true,
                })
              : '';
            const skuKey = o.product_sku_code || '';
            const baseKey = skuKey.split(' | ')[0];
            const cat = skuCatalog[skuKey] || skuCatalog[baseKey];
            const thumb = cat?.image_url || getPlaceholderThumb(skuKey);
            const cityState = [o.buyer_city, o.buyer_state].filter(Boolean).join(', ') || 'India';

            return (
              <div
                key={o.channel_sub_order_id}
                className="px-4 py-2.5 flex flex-wrap items-center justify-between gap-3 text-xs hover:bg-slate-50/70"
              >
                <div className="flex items-center gap-3 min-w-[180px]">
                  <span className="w-1.5 h-1.5 rounded-full bg-emerald-500 shrink-0" />
                  <span className="text-slate-500 text-[11px] font-mono-num">
                    {minsAgo < 60
                      ? `${minsAgo}m ago`
                      : `${Math.floor(minsAgo / 60)}h ${minsAgo % 60}m ago`}{' '}
                    • {istTime}
                  </span>
                </div>

                <span className="font-mono text-[11px] text-slate-500 truncate max-w-[150px]">
                  #{o.channel_order_id || o.channel_sub_order_id}
                </span>

                <span
                  className={`px-2 py-0.5 rounded text-[11px] font-medium border ${badge.colorClass}`}
                >
                  {shortChannelLabel(o.channel_name)}
                </span>

                <div className="flex items-center gap-2 min-w-[170px]">
                  <img
                    src={thumb}
                    alt={skuKey}
                    className="w-7 h-7 rounded object-cover border border-slate-200 bg-slate-50 shrink-0"
                  />
                  <span className="font-mono font-semibold text-slate-900">{skuKey}</span>
                  {o.brand && (
                    <span className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-600 text-[10px] font-semibold">
                      {o.brand}
                    </span>
                  )}
                </div>

                <span className="text-[11px] text-slate-500 truncate max-w-[140px] hidden md:inline">
                  {cityState}
                </span>

                <div className="flex items-center gap-2 shrink-0">
                  <span className="px-2 py-0.5 rounded bg-slate-100 text-slate-600 text-[10px] font-medium">
                    {o.order_type || 'PrePaid'}
                  </span>
                  <span
                    className={`px-2 py-0.5 rounded text-[10px] font-semibold ${
                      cancelled
                        ? 'bg-rose-50 text-rose-700'
                        : 'bg-emerald-50 text-emerald-700'
                    }`}
                  >
                    {o.order_status}
                  </span>
                  <span className="font-mono-num font-bold text-slate-900 w-20 text-right">
                    {formatINR(o.total)}
                  </span>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
};
