import React, { useMemo } from 'react';
import { Trophy } from 'lucide-react';
import type { OmsOrder } from '../types';
import { getChannelColor, isCancelledOrReturned, normalizePaymentType, shortChannelLabel } from '../lib/formatters';

interface SummaryStripProps {
  orders: OmsOrder[];
  onFilterUnmapped?: () => void;
}

type Seg = { label: string; value: number; colorClass: string };

function SegBar({ segs }: { segs: Seg[] }) {
  const total = segs.reduce((a, s) => a + s.value, 0) || 1;
  return (
    <>
      <div className="flex h-2.5 w-full gap-0.5 overflow-hidden rounded-full bg-slate-100">
        {segs.map((s) => (
          <div
            key={s.label}
            className={`${s.colorClass} h-full transition-all`}
            style={{ width: `${Math.round((s.value / total) * 100)}%` }}
          />
        ))}
      </div>
      <dl className="mt-2.5 grid grid-cols-2 sm:grid-cols-3 gap-x-3 gap-y-1 text-xs">
        {segs.map((s) => (
          <div key={s.label} className="flex items-center gap-1.5 min-w-0">
            <span className={`h-2 w-2 shrink-0 rounded-full ${s.colorClass}`} />
            <dt className="truncate text-slate-600">{s.label}</dt>
            <dd className="ml-auto font-mono-num font-bold text-slate-900">{s.value}</dd>
          </div>
        ))}
      </dl>
    </>
  );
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

    let unmappedCount = 0;
    const nowPlus2h = Date.now() + 2 * 3600 * 1000;

    // Track per-channel SKU units for Channel-Wise Top 2 Best Sellers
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
          const slaTs = new Date(o.sla_date).getTime();
          if (!Number.isNaN(slaTs) && slaTs <= nowPlus2h) slaRisk += 1;
        }
      }

      const sku = o.product_sku_code || '';
      if (!sku || sku.startsWith('UNMAPPED')) unmappedCount += 1;
      if (sku && !isCancelledOrReturned(status)) {
        const ch = o.channel_name || 'Unknown';
        const entry = byChannelSku.get(ch) || {
          label: shortChannelLabel(ch),
          color: getChannelColor(ch),
          skus: new Map<string, number>(),
        };
        entry.skus.set(sku, (entry.skus.get(sku) || 0) + (o.qty || 1));
        byChannelSku.set(ch, entry);
      }
    }

    const topStates = Array.from(stateCounts.entries())
      .sort((a, b) => b[1] - a[1])
      .slice(0, 3)
      .map(([st, count]) => ({ code: st.slice(0, 3), count }));
    const maxState = topStates[0]?.count || 1;

    const channelBestSellers = Array.from(byChannelSku.values())
      .map((ch) => {
        const totalUnits = Array.from(ch.skus.values()).reduce((a, b) => a + b, 0);
        const top2 = Array.from(ch.skus.entries())
          .sort((a, b) => b[1] - a[1])
          .slice(0, 2)
          .map(([sku, units]) => ({ sku, units }));
        const maxU = top2[0]?.units || 1;
        return { ...ch, totalUnits, top2, maxU };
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
      channelBestSellers,
    };
  }, [orders]);

  return (
    <section className="grid grid-cols-1 lg:grid-cols-3 gap-3">
      {/* 1. Payment Split & Top States Mini-Bars */}
      <div className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-2xs flex flex-col justify-between">
        <div>
          <div className="flex items-center justify-between mb-2">
            <span className="text-xs font-semibold text-slate-900">Payment & Top States</span>
            <span className="text-[11px] text-slate-400">Excl. Unknown</span>
          </div>
          <SegBar
            segs={[
              { label: 'Prepaid', value: stats.prepaid, colorClass: 'bg-violet-500' },
              { label: 'COD', value: stats.cod, colorClass: 'bg-amber-400' },
            ]}
          />
        </div>

        {stats.topStates.length > 0 && (
          <ul className="mt-3 pt-2.5 border-t border-slate-100 space-y-1.5">
            {stats.topStates.map((s) => (
              <li key={s.code} className="flex items-center gap-2 text-xs">
                <span className="w-9 font-mono-num font-bold text-slate-700">{s.code}</span>
                <div className="h-1.5 flex-1 rounded-full bg-slate-100 overflow-hidden">
                  <div
                    className="h-full rounded-full bg-slate-500"
                    style={{ width: `${Math.round((s.count / stats.maxState) * 100)}%` }}
                  />
                </div>
                <span className="w-7 text-right font-mono-num font-semibold text-slate-600">
                  {s.count}
                </span>
              </li>
            ))}
          </ul>
        )}
      </div>

      {/* 2. Fulfillment & SLA Tracking */}
      <div className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-2xs flex flex-col justify-between">
        <div>
          <div className="flex items-center justify-between mb-2">
            <span className="text-xs font-semibold text-slate-900">Fulfillment & SLA</span>
            {stats.slaRisk > 0 ? (
              <span className="px-2 py-0.5 rounded-full bg-rose-50 text-rose-700 text-[10px] font-bold">
                SLA Risk: {stats.slaRisk}
              </span>
            ) : (
              <span className="px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 text-[10px] font-bold">
                100% On-Time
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
          <div className="mt-3 pt-2.5 border-t border-slate-100 flex items-center justify-between">
            <span className="text-[11px] text-amber-700 font-medium">SKU Mapping Attention</span>
            <button
              type="button"
              onClick={onFilterUnmapped}
              className="px-2 py-0.5 rounded-full bg-amber-50 hover:bg-amber-100 text-amber-700 text-[11px] font-bold cursor-pointer"
            >
              {stats.unmappedCount} Unmapped →
            </button>
          </div>
        ) : (
          <div className="mt-3 pt-2.5 border-t border-slate-100 text-[11px] text-slate-500">
            Active fulfillment breakdown across {orders.length.toLocaleString('en-IN')} orders
          </div>
        )}
      </div>

      {/* 3. Channel-Wise Top 2 Best Sellers */}
      <div className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-2xs">
        <div className="flex items-center justify-between mb-2">
          <span className="text-xs font-semibold text-slate-900 flex items-center gap-1.5">
            <Trophy className="w-3.5 h-3.5 text-amber-500" />
            Best Sellers by Channel (Top 2)
          </span>
        </div>

        {stats.channelBestSellers.length === 0 ? (
          <div className="py-6 text-center text-xs text-slate-400">No active sales data.</div>
        ) : (
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-1 gap-2">
            {stats.channelBestSellers.map((ch) => (
              <div key={ch.label} className="space-y-1">
                <div className="flex items-center gap-1.5 text-[11px] font-bold" style={{ color: ch.color }}>
                  <span className="w-2 h-2 rounded-full shrink-0" style={{ backgroundColor: ch.color }} />
                  <span>{ch.label}</span>
                </div>
                {ch.top2.map((item, idx) => (
                  <div key={item.sku} className="flex items-center gap-2 text-[11px]">
                    <span className="w-4 font-mono-num font-bold text-slate-400">#{idx + 1}</span>
                    <span className="font-mono font-semibold text-slate-800 truncate flex-1 min-w-0">
                      {item.sku}
                    </span>
                    <div className="w-16 h-1.5 bg-slate-100 rounded-full overflow-hidden shrink-0">
                      <div
                        className="h-full rounded-full"
                        style={{
                          width: `${Math.max(12, Math.round((item.units / ch.maxU) * 100))}%`,
                          backgroundColor: ch.color,
                        }}
                      />
                    </div>
                    <span className="w-7 text-right font-mono-num font-bold text-slate-900 shrink-0">
                      {item.units}
                    </span>
                  </div>
                ))}
              </div>
            ))}
          </div>
        )}
      </div>
    </section>
  );
};
