import React from 'react';
import type { OmsOrder, SkuCatalogItem } from '../types';
import { formatINR, isCancelledOrReturned, normalizePaymentType } from '../lib/formatters';
import { DeltaBadge } from './ChannelHero';

interface KpiRowProps {
  filteredOrders: OmsOrder[];
  allDateChannelOrders: OmsOrder[];
  previousOrders?: OmsOrder[];
  skuCatalog: Record<string, SkuCatalogItem>;
}

function computeMarginStats(orders: OmsOrder[], skuCatalog: Record<string, SkuCatalogItem>) {
  const grossSales = orders.reduce((acc, o) => acc + (o.total || 0), 0);
  const totalTax = orders.reduce(
    (acc, o) => acc + (o.igst_amount || 0) + (o.cgst_amount || 0) + (o.sgst_amount || 0),
    0
  );
  let totalCogs = 0;
  let totalFees = 0;
  let cogsSetCount = 0;

  for (const o of orders) {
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

  return { grossSales, totalTax, totalFees, cogsSetCount, estMargin, marginPct };
}

export const KpiRow: React.FC<KpiRowProps> = ({
  filteredOrders,
  allDateChannelOrders,
  previousOrders = [],
  skuCatalog,
}) => {
  const cancelledOrders = allDateChannelOrders.filter((o) => isCancelledOrReturned(o.order_status));
  const totalUnits = filteredOrders.reduce((acc, o) => acc + (o.qty || 0), 0);
  const aov = filteredOrders.length > 0 ? filteredOrders.reduce((s, o) => s + (o.total || 0), 0) / filteredOrders.length : 0;
  const prepaidCount = filteredOrders.filter((o) => normalizePaymentType(o.order_type) !== 'COD').length;
  const codCount = filteredOrders.length - prepaidCount;

  const currentMargin = computeMarginStats(filteredOrders, skuCatalog);
  const prevMargin =
    previousOrders.length > 0 ? computeMarginStats(previousOrders, skuCatalog).estMargin : null;

  const cancelValue = cancelledOrders.reduce((acc, o) => acc + (o.total || 0), 0);
  const cancelRate =
    allDateChannelOrders.length > 0
      ? Math.round((cancelledOrders.length / allDateChannelOrders.length) * 1000) / 10
      : 0;

  const isCancelAlert = cancelRate >= 3;

  return (
    <section className="grid grid-cols-2 lg:grid-cols-4 gap-2.5 sm:gap-3">
      {/* 1. Double-Wide Hero KPI: Est. Net Margin */}
      <div className="col-span-2 rounded-2xl border border-emerald-500/30 bg-emerald-500/5 p-3.5 sm:p-4 shadow-2xs flex flex-col justify-between">
        <div className="flex items-center justify-between gap-2">
          <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-600">
            Est. Net Margin
          </span>
          <DeltaBadge
            current={currentMargin.estMargin}
            previous={prevMargin}
            titlePrefix="Yesterday Margin"
          />
        </div>

        <div className="mt-1.5 flex items-baseline gap-2.5 flex-wrap">
          <span className="font-mono-num text-2xl sm:text-3xl font-extrabold text-slate-900">
            {formatINR(currentMargin.estMargin)}
          </span>
          <span className="text-base sm:text-lg font-bold text-emerald-700 font-mono-num">
            {currentMargin.marginPct}%
          </span>
        </div>

        <div className="mt-2.5 h-1.5 w-full overflow-hidden rounded-full bg-slate-200">
          <div
            className="h-full rounded-full bg-emerald-500 transition-all duration-500"
            style={{ width: `${Math.min(100, Math.max(0, currentMargin.marginPct))}%` }}
          />
        </div>

        <p className="mt-2 text-xs text-slate-600 truncate">
          COGS set {currentMargin.cogsSetCount}/{filteredOrders.length} orders ·{' '}
          {currentMargin.totalFees > 0 ? 'Post-fees & tax' : 'Excl. commission'}
        </p>
      </div>

      {/* 2. Orders · Units & AOV */}
      <div className="rounded-2xl border border-slate-200 bg-white p-3.5 shadow-2xs flex flex-col justify-between">
        <span className="text-xs font-medium text-slate-500">Orders · Units</span>
        <div className="mt-1 font-mono-num text-xl sm:text-2xl font-extrabold text-slate-900">
          {filteredOrders.length.toLocaleString('en-IN')}{' '}
          <span className="text-sm font-semibold text-slate-500">
            / {totalUnits.toLocaleString('en-IN')} u
          </span>
        </div>
        <div className="mt-1.5 text-xs text-slate-600 font-mono-num">
          AOV <strong className="text-slate-800">{formatINR(aov)}</strong>
          <span className="hidden sm:inline text-slate-400">
            {' '}· {prepaidCount} PP / {codCount} COD
          </span>
        </div>
      </div>

      {/* 3. Cancellations & GST (Calm Neutral below 3%, Alert Rose >= 3%) */}
      <div
        className={`rounded-2xl border p-3.5 shadow-2xs flex flex-col justify-between ${
          isCancelAlert
            ? 'border-rose-300 bg-rose-50/70'
            : 'border-slate-200 bg-white'
        }`}
      >
        <div className="flex items-center justify-between gap-1">
          <span className={`text-xs font-medium ${isCancelAlert ? 'text-rose-700' : 'text-slate-500'}`}>
            Cancellations
          </span>
          <span
            className={`text-[10px] font-bold px-1.5 py-0.5 rounded-full font-mono-num ${
              isCancelAlert ? 'bg-rose-100 text-rose-700' : 'bg-slate-100 text-slate-600'
            }`}
          >
            {cancelRate}%
          </span>
        </div>
        <div className="mt-1 font-mono-num text-xl sm:text-2xl font-extrabold text-slate-900">
          {cancelledOrders.length.toLocaleString('en-IN')}{' '}
          <span className={`text-sm font-semibold ${isCancelAlert ? 'text-rose-700' : 'text-slate-500'}`}>
            · {formatINR(cancelValue)}
          </span>
        </div>
        <div className="mt-1.5 text-xs text-slate-600 font-mono-num truncate">
          Est. GST <strong className="text-slate-800">{formatINR(currentMargin.totalTax)}</strong>
        </div>
      </div>
    </section>
  );
};
