import React, { useMemo } from 'react';
import { Trophy } from 'lucide-react';
import type { OmsOrder } from '../types';
import {
  formatINR,
  getChannelColor,
  isCancelledOrReturned,
  normalizePaymentType,
  shortChannelLabel,
} from '../lib/formatters';

interface SummaryStripProps {
  orders: OmsOrder[];
  onSelectCategory?: (cat: string) => void;
  onFilterUnmapped?: () => void;
}

type Seg = { label: string; value: number; colorClass: string };

function SegBar({ segs }: { segs: Seg[] }) {
  const total = segs.reduce((a, s) => a + s.value, 0) || 1;
  return (
    <>
      <div className="flex h-2 w-full gap-0.5 overflow-hidden rounded-full bg-slate-100">
        {segs.map((s) => (
          <div
            key={s.label}
            className={`${s.colorClass} h-full transition-all`}
            style={{ width: `${Math.round((s.value / total) * 100)}%` }}
          />
        ))}
      </div>
      <dl className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs">
        {segs.map((s) => (
          <div key={s.label} className="flex items-center gap-1.5">
            <span className={`h-2 w-2 shrink-0 rounded-full ${s.colorClass}`} />
            <dt className="text-slate-600">{s.label}</dt>
            <dd className="font-mono-num font-bold text-slate-900">{s.value}</dd>
          </div>
        ))}
      </dl>
    </>
  );
}

const CAT_COLORS = ['#6366F1', '#0EA5E9', '#10B981', '#94A3B8'];

export const SummaryStrip: React.FC<SummaryStripProps> = ({
  orders,
  onSelectCategory,
  onFilterUnmapped,
}) => {
  const stats = useMemo(() => {
    let prepaid = 0;
    let cod = 0;
    const stateCounts = new Map<string, number>();

    let unfulfilled = 0;
    let packed = 0;
    let shipped = 0;
    let slaRisk = 0;
    let unmappedCount = 0;
    const nowPlus2h = Date.now() + 2 * 3600 * 1000;

    const catMap = new Map<string, { category: string; sales: number; skuCount: Set<string> }>();
    let totalSales = 0;

    const byChannelSku = new Map<
      string,
      { label: string; color: string; skus: Map<string, number> }
    >();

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
          const rawSla = String(o.sla_date).trim();
          const slaStr = /^\d{4}-\d{2}-\d{2}$/.test(rawSla) ? `${rawSla}T23:59:59+05:30` : rawSla;
          const slaTs = new Date(slaStr).getTime();
          if (!Number.isNaN(slaTs) && slaTs <= nowPlus2h) slaRisk += 1;
        }
      }

      const sku = o.product_sku_code || '';
      if (!sku || sku.startsWith('UNMAPPED')) unmappedCount += 1;

      const cat = (o.category_name || 'MISC').trim();
      const catEntry = catMap.get(cat) || { category: cat, sales: 0, skuCount: new Set<string>() };
      catEntry.sales += o.total || 0;
      if (sku) catEntry.skuCount.add(sku);
      totalSales += o.total || 0;
      catMap.set(cat, catEntry);

      if (sku && !isCancelledOrReturned(status)) {
        const ch = o.channel_name || 'Unknown';
        const chEntry = byChannelSku.get(ch) || {
          label: shortChannelLabel(ch),
          color: getChannelColor(ch),
          skus: new Map<string, number>(),
        };
        chEntry.skus.set(sku, (chEntry.skus.get(sku) || 0) + (o.qty || 1));
        byChannelSku.set(ch, chEntry);
      }
    }

    const topStates = Array.from(stateCounts.entries())
      .sort((a, b) => b[1] - a[1])
      .slice(0, 3)
      .map(([st, count]) => ({ code: st.slice(0, 3), count }));
    const maxState = topStates[0]?.count || 1;

    const sortedCats = Array.from(catMap.values()).sort((a, b) => b.sales - a.sales);
    const top3Cats = sortedCats.slice(0, 3).map((c) => ({
      label: c.category,
      sales: c.sales,
      sharePct: totalSales > 0 ? Math.round((c.sales / totalSales) * 100) : 0,
      isOther: false,
    }));
    const restCats = sortedCats.slice(3);
    if (restCats.length > 0) {
      const restSales = restCats.reduce((s, r) => s + r.sales, 0);
      const restSkus = new Set<string>();
      for (const r of restCats) {
        r.skuCount.forEach((sk) => restSkus.add(sk));
      }
      top3Cats.push({
        label: `Other · ${restSkus.size} SKUs`,
        sales: restSales,
        sharePct: totalSales > 0 ? Math.round((restSales / totalSales) * 100) : 0,
        isOther: true,
      });
    }

    const channelBestSellers = Array.from(byChannelSku.values())
      .map((ch) => {
        const totalUnits = Array.from(ch.skus.values()).reduce((a, b) => a + b, 0);
        const top3 = Array.from(ch.skus.entries())
          .sort((a, b) => b[1] - a[1])
          .slice(0, 3)
          .map(([sku, units]) => ({ sku, units }));
        const maxU = top3[0]?.units || 1;
        return { ...ch, totalUnits, top3, maxU };
      })
      .sort((a, b) => b.totalUnits - a.totalUnits);

    return {
      prepaid,
      cod,
      topStates,
      maxState,
      unfulfilled,
      packed,
      shipped,
      slaRisk,
      unmappedCount,
      categoryRows: top3Cats,
      channelBestSellers,
    };
  }, [orders]);

  return (
    <div className="space-y-3">
      {/* Row 1: Even 3-Card Strip — Payment, Fulfilment, Category Mix (Zero Dead Space) */}
      <section className="grid grid-cols-1 lg:grid-cols-3 gap-3">
        {/* Card 1: Payment & Top States */}
        <div className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-2xs flex flex-col justify-between">
          <div>
            <div className="flex items-center justify-between mb-2">
              <span className="text-xs font-bold text-slate-900">Payment</span>
              <span className="text-[10px] text-slate-400">Top States</span>
            </div>
            <SegBar
              segs={[
                { label: 'Prepaid', value: stats.prepaid, colorClass: 'bg-violet-500' },
                { label: 'COD', value: stats.cod, colorClass: 'bg-amber-400' },
              ]}
            />
          </div>

          {stats.topStates.length > 0 && (
            <ul className="mt-2.5 pt-2 border-t border-slate-100 space-y-1">
              {stats.topStates.map((s) => (
                <li key={s.code} className="flex items-center gap-2 text-[11px]">
                  <span className="w-8 font-mono-num font-bold text-slate-700">{s.code}</span>
                  <div className="h-1.5 flex-1 rounded-full bg-slate-100 overflow-hidden">
                    <div
                      className="h-full rounded-full bg-slate-500"
                      style={{ width: `${Math.round((s.count / stats.maxState) * 100)}%` }}
                    />
                  </div>
                  <span className="w-6 text-right font-mono-num font-bold text-slate-700">{s.count}</span>
                </li>
              ))}
            </ul>
          )}
        </div>

        {/* Card 2: Fulfilment & SLA */}
        <div className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-2xs flex flex-col justify-between">
          <div>
            <div className="flex items-center justify-between mb-2">
              <span className="text-xs font-bold text-slate-900">Fulfilment</span>
              {stats.slaRisk > 0 ? (
                <span className="px-2 py-0.5 rounded-full bg-rose-50 text-rose-700 text-[10px] font-bold">
                  SLA Risk: {stats.slaRisk}
                </span>
              ) : (
                <span className="px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 text-[10px] font-bold">
                  100% on time
                </span>
              )}
            </div>
            <SegBar
              segs={[
                { label: 'Pending', value: stats.unfulfilled, colorClass: 'bg-blue-500' },
                { label: 'Packed', value: stats.packed, colorClass: 'bg-amber-500' },
                { label: 'Shipped', value: stats.shipped, colorClass: 'bg-emerald-500' },
              ]}
            />
          </div>

          {stats.unmappedCount > 0 && onFilterUnmapped ? (
            <div className="mt-2.5 pt-2 border-t border-slate-100 flex items-center justify-between">
              <span className="text-[11px] text-amber-700 font-medium">Unmapped SKUs found</span>
              <button
                type="button"
                onClick={onFilterUnmapped}
                className="px-2 py-0.5 rounded-full bg-amber-50 hover:bg-amber-100 text-amber-700 text-[11px] font-bold cursor-pointer"
              >
                {stats.unmappedCount} Unmapped →
              </button>
            </div>
          ) : (
            <div className="mt-2.5 pt-2 border-t border-slate-100 text-[11px] text-slate-500 font-mono-num">
              Across {orders.length.toLocaleString('en-IN')} active orders
            </div>
          )}
        </div>

        {/* Card 3: Category Mix */}
        <div className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-2xs flex flex-col justify-between">
          <div className="flex items-center justify-between mb-2">
            <span className="text-xs font-bold text-slate-900">Category mix</span>
            <span className="text-[10px] text-slate-400">Click to filter</span>
          </div>

          {stats.categoryRows.length === 0 ? (
            <div className="py-6 text-center text-xs text-slate-400">No category data.</div>
          ) : (
            <div className="space-y-1.5">
              {stats.categoryRows.map((c, idx) => (
                <button
                  key={c.label}
                  type="button"
                  onClick={() => !c.isOther && onSelectCategory && onSelectCategory(c.label)}
                  className={`w-full text-left space-y-1 ${
                    c.isOther ? 'cursor-default' : 'cursor-pointer hover:opacity-85'
                  }`}
                >
                  <div className="flex items-center justify-between text-[11px]">
                    <span className="font-semibold text-slate-800 truncate">{c.label}</span>
                    <span className="font-mono-num text-slate-600 shrink-0">
                      <strong className="text-slate-900">{c.sharePct}%</strong> · {formatINR(c.sales)}
                    </span>
                  </div>
                  <div className="w-full h-1.5 bg-slate-100 rounded-full overflow-hidden">
                    <div
                      className="h-full rounded-full"
                      style={{
                        width: `${Math.max(4, c.sharePct)}%`,
                        backgroundColor: CAT_COLORS[idx % CAT_COLORS.length],
                      }}
                    />
                  </div>
                </button>
              ))}
            </div>
          )}
        </div>
      </section>

      {/* Row 2: Full-Width Channel-Wise Top 2 Best Sellers (4 Side-by-Side Cards) */}
      <section className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-2xs">
        <div className="flex items-center justify-between mb-2.5">
          <h3 className="text-xs sm:text-sm font-bold text-slate-900 flex items-center gap-1.5">
            <Trophy className="w-3.5 h-3.5 text-amber-500" />
            Best sellers by channel
            <span className="font-normal text-[11px] text-slate-400">· top 3 by units</span>
          </h3>
        </div>

        {stats.channelBestSellers.length === 0 ? (
          <div className="py-4 text-center text-xs text-slate-400">No active unit sales yet.</div>
        ) : (
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2.5">
            {stats.channelBestSellers.map((ch) => (
              <div
                key={ch.label}
                style={{ borderLeftColor: ch.color }}
                className="rounded-xl border border-slate-200 border-l-4 p-2.5 bg-slate-50/40 space-y-2"
              >
                <div className="text-xs font-bold" style={{ color: ch.color }}>
                  {ch.label}
                </div>
                <div className="space-y-1.5">
                  {ch.top3.map((item, idx) => (
                    <div key={item.sku} className="space-y-0.5">
                      <div className="flex items-center justify-between gap-1.5 text-[11px]">
                        <span className="inline-flex items-center gap-1.5 min-w-0">
                          <span className="w-4 h-4 rounded-full bg-slate-200/80 text-slate-700 font-mono-num text-[10px] font-bold flex items-center justify-center shrink-0">
                            {idx + 1}
                          </span>
                          <span className="font-mono font-bold text-slate-900 truncate">
                            {item.sku}
                          </span>
                        </span>
                        <span className="font-mono-num font-extrabold text-slate-900 shrink-0">
                          {item.units}
                        </span>
                      </div>
                      <div className="w-full h-1.5 bg-slate-200/70 rounded-full overflow-hidden">
                        <div
                          className="h-full rounded-full"
                          style={{
                            width: `${Math.max(12, Math.round((item.units / ch.maxU) * 100))}%`,
                            backgroundColor: ch.color,
                          }}
                        />
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
};
