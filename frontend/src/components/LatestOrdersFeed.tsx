import React, { useMemo } from 'react';
import { Clock } from 'lucide-react';
import type { OmsOrder } from '../types';
import { channelBadgeCode, formatINR, isCancelledOrReturned } from '../lib/formatters';

interface LatestOrdersFeedProps {
  orders: OmsOrder[];
}

export const LatestOrdersFeed: React.FC<LatestOrdersFeedProps> = ({ orders }) => {
  const recentOrders = useMemo(() => {
    const twoHoursAgo = Date.now() - 2 * 3600 * 1000;
    return orders
      .filter((o) => {
        if (!o.order_date) return false;
        const ts = new Date(o.order_date).getTime();
        return !Number.isNaN(ts) && ts >= twoHoursAgo;
      })
      .sort((a, b) => {
        const ta = a.order_date ? new Date(a.order_date).getTime() : 0;
        const tb = b.order_date ? new Date(b.order_date).getTime() : 0;
        return tb - ta;
      })
      .slice(0, 12);
  }, [orders]);

  return (
    <section className="bg-white rounded-xl border border-slate-200 p-4 shadow-2xs">
      <div className="flex items-center justify-between mb-3">
        <div className="flex items-center gap-2">
          <div className="w-6 h-6 rounded-md bg-blue-50 text-blue-600 flex items-center justify-center">
            <Clock className="w-3.5 h-3.5" />
          </div>
          <h2 className="text-sm font-semibold text-slate-900">
            Latest Orders (Last 2 Hours)
          </h2>
          <span className="text-[11px] font-medium px-2 py-0.5 rounded-full bg-slate-100 text-slate-600">
            {recentOrders.length} recent
          </span>
        </div>
        <span className="text-[11px] text-slate-400">Live feed • Newest first</span>
      </div>

      {recentOrders.length === 0 ? (
        <div className="py-4 text-center text-xs text-slate-400">
          No orders recorded in the last 2 hours for the current filter.
        </div>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2.5">
          {recentOrders.map((o) => {
            const badge = channelBadgeCode(o.channel_name);
            const cancelled = isCancelledOrReturned(o.order_status);
            const minsAgo = o.order_date
              ? Math.max(1, Math.round((Date.now() - new Date(o.order_date).getTime()) / 60000))
              : 0;
            return (
              <div
                key={o.channel_sub_order_id}
                className="flex items-center justify-between gap-2 px-3 py-2 rounded-lg border border-slate-100 bg-slate-50/60 hover:bg-slate-50 text-xs"
              >
                <div className="min-w-0">
                  <div className="flex items-center gap-1.5">
                    <span className="font-mono font-semibold text-slate-900 truncate">
                      {o.product_sku_code}
                    </span>
                    <span
                      className={`px-1.5 py-0.5 rounded text-[10px] font-medium border ${badge.colorClass}`}
                    >
                      {badge.code}
                    </span>
                  </div>
                  <p className="text-[11px] text-slate-400 truncate mt-0.5">
                    {minsAgo < 60 ? `${minsAgo}m ago` : `${Math.floor(minsAgo / 60)}h ${minsAgo % 60}m ago`} •{' '}
                    <span className={cancelled ? 'text-rose-600 font-medium' : 'text-emerald-600 font-medium'}>
                      {o.order_status}
                    </span>
                  </p>
                </div>
                <div className="text-right font-mono-num shrink-0">
                  <div className="font-semibold text-slate-900">{formatINR(o.total)}</div>
                  <div className="text-[10px] text-slate-400">×{o.qty}</div>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
};
