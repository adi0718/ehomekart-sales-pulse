import React, { useMemo, useState } from 'react';
import { Flame, Sparkles } from 'lucide-react';
import type { OmsOrder, SkuCatalogItem } from '../types';
import {
  formatINR,
  getChannelColor,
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

  const { recentOrders, totalWindowValue } = useMemo(() => {
    const now = Date.now();
    const cutoff =
      windowMode === '2h'
        ? now - 2 * 3600 * 1000
        : windowMode === '6h'
        ? now - 6 * 3600 * 1000
        : now - 24 * 3600 * 1000;

    const list = orders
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

    const val = list.reduce((s, o) => s + (o.total || 0), 0);
    return { recentOrders: list, totalWindowValue: val };
  }, [orders, windowMode]);

  return (
    <section className="bg-white rounded-xl border border-slate-200 shadow-2xs overflow-hidden">
      <div className="px-3.5 sm:px-4 py-2.5 border-b border-slate-100 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 flex-wrap">
          <h2 className="text-sm font-semibold text-slate-900 flex items-center gap-1.5">
            <Sparkles className="w-3.5 h-3.5 text-amber-500" />
            Latest Orders ({windowMode === '2h' ? '2h' : windowMode === '6h' ? '6h' : 'Today'})
          </h2>
          <span className="inline-flex items-center gap-1.5 text-[11px] font-semibold px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 font-mono-num">
            <span className="w-1.5 h-1.5 rounded-full bg-emerald-500 animate-pulse" />
            {recentOrders.length} live · {formatINR(totalWindowValue)}
          </span>
        </div>

        <div className="inline-flex rounded-lg bg-slate-100 p-0.5 border border-slate-200 text-[11px] font-medium">
          {(
            [
              ['2h', '2H'],
              ['6h', '6H'],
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
        <div className="max-h-72 overflow-y-auto">
          {/* Desktop Compact 5-Column Layout */}
          <div className="hidden md:block">
            <div className="sticky top-0 z-10 grid grid-cols-[135px_115px_1fr_95px_90px] items-center gap-2 px-4 py-1.5 bg-slate-50 border-b border-slate-200 text-[10px] font-semibold uppercase tracking-wide text-slate-500">
              <span>Time</span>
              <span>Channel</span>
              <span>Mapped EK-SKU</span>
              <span>Status</span>
              <span className="text-right">Amount</span>
            </div>

            <div className="divide-y divide-slate-100">
              {recentOrders.map((o) => {
                const cancelled = isCancelledOrReturned(o.order_status);
                const chColor = getChannelColor(o.channel_name);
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
                const isFresh = minsAgo <= 15;
                const skuKey = o.product_sku_code || '';
                const baseKey = skuKey.split(' | ')[0];
                const rawKey = o.channel_sku_raw || '';
                const rawCat = rawKey ? skuCatalog[rawKey] : undefined;
                const cat = skuCatalog[skuKey] || skuCatalog[baseKey];
                const thumb =
                  (rawCat?.image_url && !rawCat.image_url.includes('placehold.co') ? rawCat.image_url : '') ||
                  cat?.image_url ||
                  getPlaceholderThumb(skuKey);

                return (
                  <div
                    key={o.channel_sub_order_id}
                    className="grid grid-cols-[135px_115px_1fr_95px_90px] items-center gap-2 px-4 py-1.5 text-xs hover:bg-slate-50/80 transition-colors"
                    style={{ borderLeft: `3px solid ${chColor}` }}
                  >
                    <span className="flex items-center gap-1.5 text-[11px] font-mono-num text-slate-500 truncate">
                      <span
                        className={`w-2 h-2 rounded-full shrink-0 ${
                          isFresh ? 'bg-emerald-500 animate-ping' : minsAgo <= 60 ? 'bg-emerald-400' : 'bg-slate-300'
                        }`}
                      />
                      <span>
                        {minsAgo < 60 ? `${minsAgo}m` : `${Math.floor(minsAgo / 60)}h ${minsAgo % 60}m`} · {istTime}
                      </span>
                    </span>

                    <span className="truncate">
                      <span
                        className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[10px] font-semibold"
                        style={{ backgroundColor: `${chColor}16`, color: chColor }}
                      >
                        <span className="w-1.5 h-1.5 rounded-full shrink-0" style={{ backgroundColor: chColor }} />
                        {shortChannelLabel(o.channel_name)}
                      </span>
                    </span>

                    <div className="flex items-center gap-2.5 min-w-0">
                      <img
                        src={thumb}
                        alt={skuKey}
                        className="w-8 h-8 rounded-lg object-cover border border-slate-200 bg-slate-50 shrink-0"
                      />
                      <span className="font-mono font-bold text-slate-900 truncate">{skuKey}</span>
                      {(o.qty || 1) > 1 && (
                        <span className="px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-700 text-[10px] font-bold font-mono-num shrink-0">
                          ×{o.qty}
                        </span>
                      )}
                      {o.brand && (
                        <span className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-600 text-[10px] font-semibold shrink-0">
                          {o.brand}
                        </span>
                      )}
                      {isFresh && <Flame className="w-3.5 h-3.5 text-orange-500 shrink-0" />}
                    </div>

                    <span>
                      <span
                        className={`px-2 py-0.5 rounded-full text-[10px] font-semibold ${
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

          {/* Mobile Compact Visual Card Feed (Prominent SKU Photo, Zero Clipped Text) */}
          <div className="md:hidden divide-y divide-slate-100">
            {recentOrders.map((o) => {
              const cancelled = isCancelledOrReturned(o.order_status);
              const chColor = getChannelColor(o.channel_name);
              const dt = o.order_date ? new Date(o.order_date) : null;
              const minsAgo = dt ? Math.max(1, Math.round((Date.now() - dt.getTime()) / 60000)) : 0;
              const isFresh = minsAgo <= 15;
              const skuKey = o.product_sku_code || '';
              const baseKey = skuKey.split(' | ')[0];
              const rawKey = o.channel_sku_raw || '';
              const rawCat = rawKey ? skuCatalog[rawKey] : undefined;
              const cat = skuCatalog[skuKey] || skuCatalog[baseKey];
              const thumb =
                (rawCat?.image_url && !rawCat.image_url.includes('placehold.co') ? rawCat.image_url : '') ||
                cat?.image_url ||
                getPlaceholderThumb(skuKey);

              return (
                <div
                  key={o.channel_sub_order_id}
                  className="flex items-center gap-2.5 px-3 py-2"
                  style={{ borderLeft: `3px solid ${chColor}` }}
                >
                  <div className="relative shrink-0">
                    <img
                      src={thumb}
                      alt={skuKey}
                      className="w-10 h-10 rounded-lg object-cover border border-slate-200 bg-slate-50"
                    />
                    {isFresh && (
                      <span className="absolute -top-1 -right-1 w-2.5 h-2.5 rounded-full bg-emerald-500 ring-2 ring-white animate-pulse" />
                    )}
                  </div>

                  <div className="flex-1 min-w-0">
                    <div className="flex items-center gap-1.5">
                      <span className="font-mono font-bold text-xs text-slate-900 truncate">{skuKey}</span>
                      {(o.qty || 1) > 1 && (
                        <span className="px-1 py-0.5 rounded bg-indigo-50 text-indigo-700 text-[9px] font-bold font-mono-num shrink-0">
                          ×{o.qty}
                        </span>
                      )}
                      {o.brand && (
                        <span className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-600 text-[9px] font-semibold shrink-0">
                          {o.brand}
                        </span>
                      )}
                    </div>
                    <div className="flex items-center gap-1.5 mt-1 flex-wrap text-[10px]">
                      <span
                        className="px-1.5 py-0.5 rounded-full font-semibold"
                        style={{ backgroundColor: `${chColor}16`, color: chColor }}
                      >
                        {shortChannelLabel(o.channel_name)}
                      </span>
                      <span className="text-slate-400 font-mono-num">
                        {minsAgo < 60 ? `${minsAgo}m ago` : `${Math.floor(minsAgo / 60)}h ${minsAgo % 60}m ago`}
                      </span>
                      <span
                        className={`px-1.5 py-0.5 rounded-full font-semibold ${
                          cancelled ? 'bg-rose-50 text-rose-700' : 'bg-emerald-50 text-emerald-700'
                        }`}
                      >
                        {o.order_status}
                      </span>
                    </div>
                  </div>

                  <div className="text-right shrink-0 font-mono-num">
                    <div className="text-xs font-extrabold text-slate-900">{formatINR(o.total)}</div>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </section>
  );
};
