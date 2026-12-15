import React, { useMemo, useState } from 'react';
import type { OmsOrder, SkuCatalogItem } from '../types';
import {
  channelBadgeCode,
  formatINR,
  getPlaceholderThumb,
  isCancelledOrReturned,
  normalizePaymentType,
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
      .slice(0, 20);
  }, [orders, windowMode]);

  return (
    <section className="bg-white rounded-xl border border-slate-200 shadow-2xs overflow-hidden">
      <div className="px-4 py-2.5 border-b border-slate-100 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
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
              className={`px-2.5 py-0.5 rounded-md transition-colors cursor-pointer ${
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
        <div className="py-5 text-center text-xs text-slate-400">
          No orders recorded in this time window for the current filter.
        </div>
      ) : (
        <div className="max-h-72 overflow-y-auto overflow-x-auto pt-0">
          <div className="min-w-[820px]">
            {/* Sticky CSS Grid Header */}
            <div className="sticky top-0 z-10 grid grid-cols-[128px_168px_104px_1fr_130px_72px_84px_82px] items-center gap-2 px-4 py-1.5 bg-slate-50 border-b border-slate-200 text-[10px] font-semibold uppercase tracking-wide text-slate-500">
              <span>Time</span>
              <span>Order ID</span>
              <span>Channel</span>
              <span>Mapped EK-SKU</span>
              <span>City / State</span>
              <span>Payment</span>
              <span>Status</span>
              <span className="text-right">Amount</span>
            </div>

            <div className="divide-y divide-slate-100">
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
                const dotClass =
                  minsAgo <= 15
                    ? 'bg-emerald-500 animate-pulse'
                    : minsAgo <= 60
                    ? 'bg-emerald-400'
                    : 'bg-slate-300';
                const skuKey = o.product_sku_code || '';
                const baseKey = skuKey.split(' | ')[0];
                const rawKey = o.channel_sku_raw || '';
                const rawCat = rawKey ? skuCatalog[rawKey] : undefined;
                const cat = skuCatalog[skuKey] || skuCatalog[baseKey];
                const thumb =
                  (rawCat?.image_url && !rawCat.image_url.includes('placehold.co') ? rawCat.image_url : '') ||
                  cat?.image_url ||
                  getPlaceholderThumb(skuKey);
                const cityState = [o.buyer_city, o.buyer_state].filter(Boolean).join(', ') || '—';
                const payLabel = normalizePaymentType(o.order_type);

                return (
                  <div
                    key={o.channel_sub_order_id}
                    className="grid grid-cols-[128px_168px_104px_1fr_130px_72px_84px_82px] items-center gap-2 px-4 py-2 text-xs hover:bg-slate-50/70"
                  >
                    <span className="flex items-center gap-1.5 text-[11px] font-mono-num text-slate-500 truncate">
                      <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${dotClass}`} />
                      {minsAgo < 60 ? `${minsAgo}m` : `${Math.floor(minsAgo / 60)}h ${minsAgo % 60}m`} • {istTime}
                    </span>

                    <span className="font-mono text-[11px] text-slate-500 truncate">
                      #{o.channel_order_id || o.channel_sub_order_id}
                    </span>

                    <span>
                      <span className={`inline-block px-1.5 py-0.5 rounded text-[10px] font-medium border ${badge.colorClass}`}>
                        {shortChannelLabel(o.channel_name)}
                      </span>
                    </span>

                    <div className="flex items-center gap-2 min-w-0">
                      <img
                        src={thumb}
                        alt={skuKey}
                        className="w-6 h-6 rounded object-cover border border-slate-200 bg-slate-50 shrink-0"
                      />
                      <span className="font-mono font-semibold text-slate-900 truncate">{skuKey}</span>
                      {o.brand && (
                        <span className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-600 text-[10px] font-semibold shrink-0">
                          {o.brand}
                        </span>
                      )}
                    </div>

                    <span className="text-[11px] text-slate-500 truncate">{cityState}</span>

                    <span>
                      <span
                        className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${
                          payLabel === 'COD'
                            ? 'bg-amber-50 text-amber-700'
                            : 'bg-slate-100 text-slate-600'
                        }`}
                      >
                        {payLabel}
                      </span>
                    </span>

                    <span>
                      <span
                        className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${
                          cancelled ? 'bg-rose-50 text-rose-700' : 'bg-emerald-50 text-emerald-700'
                        }`}
                      >
                        {o.order_status}
                      </span>
                    </span>

                    <span className="font-mono-num font-bold text-slate-900 text-right tabular-nums">
                      {formatINR(o.total)}
                    </span>
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      )}
    </section>
  );
};
