import React from 'react';
import { IndianRupee, TrendingUp, AlertTriangle } from 'lucide-react';
import type { OmsOrder, SkuCatalogItem } from '../types';
import { formatINR, isCancelledOrReturned } from '../lib/formatters';

interface KpiRowProps {
  filteredOrders: OmsOrder[];
  allDateChannelOrders: OmsOrder[];
  skuCatalog: Record<string, SkuCatalogItem>;
}

export const KpiRow: React.FC<KpiRowProps> = ({
  filteredOrders,
  allDateChannelOrders,
  skuCatalog,
}) => {
  const activeOrders = filteredOrders.filter((o) => !isCancelledOrReturned(o.order_status));
  const cancelledOrders = allDateChannelOrders.filter((o) => isCancelledOrReturned(o.order_status));

  const newOrderCount = activeOrders.length;
  const channelCount = new Set(filteredOrders.map((o) => o.channel_name).filter(Boolean)).size;
  const totalUnits = filteredOrders.reduce((acc, o) => acc + (o.qty || 0), 0);

  const grossSales = filteredOrders.reduce((acc, o) => acc + (o.total || 0), 0);
  const aov = filteredOrders.length > 0 ? grossSales / filteredOrders.length : 0;

  const totalIgst = filteredOrders.reduce((acc, o) => acc + (o.igst_amount || 0), 0);
  const totalCgst = filteredOrders.reduce((acc, o) => acc + (o.cgst_amount || 0), 0);
  const totalSgst = filteredOrders.reduce((acc, o) => acc + (o.sgst_amount || 0), 0);
  const totalTax = totalIgst + totalCgst + totalSgst;

  let totalCogs = 0;
  let totalFees = 0;
  let cogsSetCount = 0;
  for (const o of filteredOrders) {
    const skuKey = o.product_sku_code || '';
    const baseKey = skuKey.split(' | ')[0];
    const cat = skuCatalog[skuKey] || skuCatalog[baseKey];
    const unitCogs = cat?.unit_cogs || o.cost_of_goods || 0;
    const pieces = (o.qty || 0) * (o.pack_qty || 1);
    if (unitCogs > 0) {
      totalCogs += unitCogs * pieces;
      cogsSetCount += 1;
    }
    totalFees += o.total_channel_fees || 0;
  }
  const estMargin =
    cogsSetCount > 0 ? grossSales - totalCogs - totalTax - totalFees : grossSales * 0.22;
  const marginPct = grossSales > 0 ? Math.round((estMargin / grossSales) * 1000) / 10 : 0;

  const cancelValue = cancelledOrders.reduce((acc, o) => acc + (o.total || 0), 0);
  const cancelRate =
    allDateChannelOrders.length > 0
      ? Math.round((cancelledOrders.length / allDateChannelOrders.length) * 1000) / 10
      : 0;

  return (
    <section className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
      {/* 1. New Orders */}
      <div className="bg-white rounded-xl border border-slate-200 px-3.5 py-2.5 shadow-2xs flex flex-col justify-between">
        <div className="flex items-center justify-between">
          <span className="text-xs font-medium text-slate-500">New Orders</span>
          <span className="text-[11px] font-medium px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700">
            {totalUnits.toLocaleString('en-IN')} units
          </span>
        </div>
        <div className="mt-1 flex items-end justify-between">
          <span className="text-2xl font-bold text-slate-900 font-mono-num">
            {newOrderCount.toLocaleString('en-IN')}
          </span>
          <div className="flex items-end gap-0.5 h-5">
            {[35, 55, 45, 70, 60, 85, 100].map((h, i) => (
              <span key={i} className="w-1 rounded-t bg-emerald-400/80" style={{ height: `${h}%` }} />
            ))}
          </div>
        </div>
        <p className="mt-1 text-[11px] text-slate-400">
          Across {channelCount} channel{channelCount === 1 ? '' : 's'}
        </p>
      </div>

      {/* 2. Gross Sales */}
      <div className="bg-white rounded-xl border border-slate-200 px-3.5 py-2.5 shadow-2xs flex flex-col justify-between">
        <div className="flex items-center justify-between">
          <span className="text-xs font-medium text-slate-500">Gross Sales</span>
          <div className="w-6 h-6 rounded-lg bg-emerald-50 text-emerald-600 flex items-center justify-center">
            <IndianRupee className="w-3.5 h-3.5" />
          </div>
        </div>
        <div className="mt-1">
          <span className="text-2xl font-bold text-slate-900 font-mono-num">
            {formatINR(grossSales)}
          </span>
        </div>
        <p className="mt-1 text-[11px] text-slate-400">
          Avg. order value{' '}
          <span className="font-semibold text-slate-600 font-mono-num">{formatINR(aov)}</span>
        </p>
      </div>

      {/* 3. Est. Net Margin with Confidence Sub-label */}
      <div
        className="bg-white rounded-xl border border-slate-200 px-3.5 py-2.5 shadow-2xs flex flex-col justify-between"
        title={`COGS set on ${cogsSetCount}/${filteredOrders.length} orders`}
      >
        <div className="flex items-center justify-between">
          <span className="text-xs font-medium text-slate-500">Est. Net Margin</span>
          <span className="text-[11px] font-semibold px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 font-mono-num">
            {marginPct}%
          </span>
        </div>
        <div className="mt-1 flex items-center gap-2">
          <span className="text-2xl font-bold text-slate-900 font-mono-num">
            {formatINR(estMargin)}
          </span>
          <TrendingUp className="w-4 h-4 text-emerald-500" />
        </div>
        <p className="mt-1 text-[11px] text-slate-400 truncate">
          COGS set {cogsSetCount}/{filteredOrders.length} • {totalFees > 0 ? 'Net fees' : 'Excl. comm.'}
        </p>
      </div>

      {/* 4. Cancellations & Tax */}
      <div className="bg-white rounded-xl border border-slate-200 px-3.5 py-2.5 shadow-2xs flex flex-col justify-between">
        <div className="flex items-center justify-between">
          <span className="text-xs font-medium text-slate-500">Cancellations & Tax</span>
          <div className="w-6 h-6 rounded-lg bg-rose-50 text-rose-600 flex items-center justify-center">
            <AlertTriangle className="w-3.5 h-3.5" />
          </div>
        </div>
        <div className="mt-1 flex items-baseline gap-2">
          <span className="text-2xl font-bold text-slate-900 font-mono-num">
            {cancelledOrders.length.toLocaleString('en-IN')}
          </span>
          <span className="text-xs text-rose-600 font-mono-num">({formatINR(cancelValue)})</span>
        </div>
        <p className="mt-1 text-[11px] text-slate-400">
          {cancelRate}% cancel • Est. GST{' '}
          <span className="font-semibold text-slate-600 font-mono-num">{formatINR(totalTax)}</span>
        </p>
      </div>
    </section>
  );
};
