import React, { useMemo } from 'react';
import type { OmsOrder } from '../types';
import { isCancelledOrReturned, normalizePaymentType } from '../lib/formatters';

interface SummaryStripProps {
  orders: OmsOrder[];
  onFilterUnmapped?: () => void;
}

export const SummaryStrip: React.FC<SummaryStripProps> = ({ orders, onFilterUnmapped }) => {
  const stats = useMemo(() => {
    let prepaid = 0;
    let cod = 0;
    const stateCounts = new Map<string, number>();

    let unfulfilled = 0;
    let packed = 0;
    let shipped = 0;
    let slaRisk = 0;

    const skuCounts = new Map<string, number>();
    let mappedCount = 0;
    let unmappedCount = 0;
    const nowPlus2h = Date.now() + 2 * 3600 * 1000;

    for (const o of orders) {
      if (normalizePaymentType(o.order_type) === 'COD') cod += 1;
      else prepaid += 1;

      const st = (o.buyer_state || '').trim().toUpperCase();
      if (st && st !== 'UNKNOWN' && st !== 'UNK' && st !== 'INDIA') {
        stateCounts.set(st, (stateCounts.get(st) || 0) + 1);
      }

      const status = (o.order_status || '').toLowerCase();
      if (status.includes('pack') || status.includes('ready')) packed += 1;
      else if (status.includes('ship') || status.includes('transit') || status.includes('deliver')) shipped += 1;
      else if (!isCancelledOrReturned(status)) {
        unfulfilled += 1;
        if (o.sla_date) {
          const slaTs = new Date(o.sla_date).getTime();
          if (!Number.isNaN(slaTs) && slaTs <= nowPlus2h) slaRisk += 1;
        }
      }

      const sku = o.product_sku_code || '';
      if (sku && !sku.startsWith('UNMAPPED')) mappedCount += 1;
      else unmappedCount += 1;
      if (sku) skuCounts.set(sku, (skuCounts.get(sku) || 0) + (o.qty || 1));
    }

    const total = Math.max(orders.length, 1);
    const prepaidPct = Math.round((prepaid / total) * 100);
    const codPct = 100 - prepaidPct;
    const topStates = Array.from(stateCounts.entries())
      .sort((a, b) => b[1] - a[1])
      .slice(0, 3)
      .map(([st, c]) => `${st.slice(0, 3)}: ${c}`)
      .join(' • ');

    const topSku = Array.from(skuCounts.entries()).sort((a, b) => b[1] - a[1])[0];
    const mappedPct = Math.round((mappedCount / total) * 100);

    return {
      prepaid,
      cod,
      prepaidPct,
      codPct,
      topStates,
      unfulfilled,
      packed,
      shipped,
      slaRisk,
      topSku,
      mappedPct,
      unmappedCount,
    };
  }, [orders]);

  return (
    <section className="grid grid-cols-1 md:grid-cols-3 gap-3">
      {/* 1. Payment & Top States (Excl. UNK/India) */}
      <div className="bg-white rounded-xl border border-slate-200 px-3.5 py-2.5 shadow-2xs">
        <div className="flex items-center justify-between mb-1.5">
          <span className="text-xs font-semibold text-slate-800">Payment & Top States</span>
          <span className="text-[10px] text-slate-400">Excl. Unknown</span>
        </div>
        <div className="w-full h-1.5 bg-slate-100 rounded-full overflow-hidden flex mb-1.5">
          <div className="bg-indigo-500 h-full" style={{ width: `${stats.prepaidPct}%` }} />
          <div className="bg-amber-400 h-full" style={{ width: `${stats.codPct}%` }} />
        </div>
        <p className="text-[11px] text-slate-500 truncate">
          Prepaid: {stats.prepaidPct}% ({stats.prepaid}) • COD: {stats.codPct}% ({stats.cod})
          {stats.topStates ? ` • ${stats.topStates}` : ''}
        </p>
      </div>

      {/* 2. Fulfillment & SLA Tracking */}
      <div className="bg-white rounded-xl border border-slate-200 px-3.5 py-2.5 shadow-2xs">
        <div className="flex items-center justify-between mb-1.5">
          <span className="text-xs font-semibold text-slate-800">Fulfillment & SLA</span>
          {stats.slaRisk > 0 ? (
            <span className="px-1.5 py-0.5 rounded bg-rose-50 text-rose-700 text-[10px] font-semibold">
              SLA Risk: {stats.slaRisk}
            </span>
          ) : (
            <span className="px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-700 text-[10px] font-semibold">
              100% On-Time
            </span>
          )}
        </div>
        <div className="w-full h-1.5 bg-slate-100 rounded-full overflow-hidden flex mb-1.5">
          <div
            className="bg-blue-500 h-full"
            style={{ width: `${Math.round((stats.unfulfilled / Math.max(orders.length, 1)) * 100)}%` }}
          />
          <div
            className="bg-amber-500 h-full"
            style={{ width: `${Math.round((stats.packed / Math.max(orders.length, 1)) * 100)}%` }}
          />
          <div
            className="bg-emerald-500 h-full"
            style={{ width: `${Math.round((stats.shipped / Math.max(orders.length, 1)) * 100)}%` }}
          />
        </div>
        <p className="text-[11px] text-slate-500 truncate">
          New/Pending: {stats.unfulfilled} • Packed/RTD: {stats.packed} • Shipped: {stats.shipped}
        </p>
      </div>

      {/* 3. Top Velocity & Clickable Unmapped Pill */}
      <div className="bg-white rounded-xl border border-slate-200 px-3.5 py-2.5 shadow-2xs">
        <div className="flex items-center justify-between mb-1.5">
          <span className="text-xs font-semibold text-slate-800">Top Velocity & Mapping</span>
          {stats.unmappedCount > 0 && onFilterUnmapped ? (
            <button
              type="button"
              onClick={onFilterUnmapped}
              className="px-1.5 py-0.5 rounded bg-amber-50 hover:bg-amber-100 text-amber-700 text-[10px] font-semibold cursor-pointer"
            >
              {stats.unmappedCount} Unmapped →
            </button>
          ) : (
            <span className="px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-700 text-[10px] font-semibold">
              100% Mapped
            </span>
          )}
        </div>
        <div className="w-full h-1.5 bg-slate-100 rounded-full overflow-hidden flex mb-1.5">
          <div className="bg-emerald-500 h-full" style={{ width: `${stats.mappedPct}%` }} />
        </div>
        <p className="text-[11px] text-slate-500 truncate">
          {stats.topSku ? `${stats.topSku[0]} (${stats.topSku[1]} units) • ` : ''}
          {stats.mappedPct}% mapped to FINAL EK-SKU
        </p>
      </div>
    </section>
  );
};
