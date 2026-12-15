import React from 'react';
import { Package, IndianRupee, TrendingUp, AlertTriangle } from 'lucide-react';
import type { OmsOrder } from '../types';
import { formatINR, isCancelledOrReturned } from '../lib/formatters';

interface KpiRowProps {
  filteredOrders: OmsOrder[];
  allDateChannelOrders: OmsOrder[];
}

export const KpiRow: React.FC<KpiRowProps> = ({ filteredOrders, allDateChannelOrders }) => {
  const activeOrders = filteredOrders.filter((o) => !isCancelledOrReturned(o.order_status));
  const cancelledOrders = allDateChannelOrders.filter((o) => isCancelledOrReturned(o.order_status));

  const newOrderCount = activeOrders.length;
  const totalOrdersCount = allDateChannelOrders.length;
  const totalUnits = filteredOrders.reduce((acc, o) => acc + (o.qty || 0), 0);

  const grossSales = filteredOrders.reduce((acc, o) => acc + (o.total || 0), 0);
  const codOrders = filteredOrders.filter((o) => o.order_type?.toLowerCase() === 'cod');
  const codSales = codOrders.reduce((acc, o) => acc + (o.total || 0), 0);
  const prepaidSales = grossSales - codSales;
  const codPct = grossSales > 0 ? Math.round((codSales / grossSales) * 100) : 0;

  const aov = filteredOrders.length > 0 ? grossSales / filteredOrders.length : 0;
  const avgPerItem = totalUnits > 0 ? grossSales / totalUnits : 0;

  const cancelValue = cancelledOrders.reduce((acc, o) => acc + (o.total || 0), 0);
  const totalIgst = filteredOrders.reduce((acc, o) => acc + (o.igst_amount || 0), 0);
  const totalCgst = filteredOrders.reduce((acc, o) => acc + (o.cgst_amount || 0), 0);
  const totalSgst = filteredOrders.reduce((acc, o) => acc + (o.sgst_amount || 0), 0);
  const totalTax = totalIgst + totalCgst + totalSgst;

  return (
    <section className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
      {/* 1. New Orders */}
      <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-2xs flex flex-col justify-between">
        <div className="flex items-center justify-between">
          <span className="text-xs font-medium text-slate-500">New Orders</span>
          <div className="w-7 h-7 rounded-lg bg-blue-50 text-blue-600 flex items-center justify-center">
            <Package className="w-4 h-4" />
          </div>
        </div>
        <div className="mt-2 flex items-baseline gap-2.5">
          <span className="text-2xl font-bold text-slate-900 font-mono-num">
            {newOrderCount.toLocaleString('en-IN')}
          </span>
          <span className="text-[11px] font-medium px-2 py-0.5 rounded-full bg-slate-100 text-slate-600">
            {totalOrdersCount.toLocaleString('en-IN')} total
          </span>
        </div>
        <div className="mt-2 text-xs text-slate-500 flex items-center justify-between">
          <span>Active non-cancelled</span>
          <span className="font-semibold text-slate-700 font-mono-num">
            {totalUnits.toLocaleString('en-IN')} Units
          </span>
        </div>
      </div>

      {/* 2. Gross Sales */}
      <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-2xs flex flex-col justify-between">
        <div className="flex items-center justify-between">
          <span className="text-xs font-medium text-slate-500">Gross Sales (₹)</span>
          <div className="w-7 h-7 rounded-lg bg-emerald-50 text-emerald-600 flex items-center justify-center">
            <IndianRupee className="w-4 h-4" />
          </div>
        </div>
        <div className="mt-2">
          <span className="text-2xl font-bold text-slate-900 font-mono-num">
            {formatINR(grossSales)}
          </span>
        </div>
        <div className="mt-2 text-xs text-slate-500 flex items-center justify-between gap-2">
          <span className="truncate">
            Prepaid: <strong className="text-slate-700 font-mono-num">{formatINR(prepaidSales)}</strong>
          </span>
          <span className="shrink-0 px-1.5 py-0.5 rounded bg-amber-50 text-amber-700 font-medium text-[11px]">
            COD {codPct}%
          </span>
        </div>
      </div>

      {/* 3. Avg Order Value */}
      <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-2xs flex flex-col justify-between">
        <div className="flex items-center justify-between">
          <span className="text-xs font-medium text-slate-500">Avg Order Value (₹)</span>
          <div className="w-7 h-7 rounded-lg bg-indigo-50 text-indigo-600 flex items-center justify-center">
            <TrendingUp className="w-4 h-4" />
          </div>
        </div>
        <div className="mt-2">
          <span className="text-2xl font-bold text-slate-900 font-mono-num">
            {formatINR(aov, true)}
          </span>
        </div>
        <div className="mt-2 text-xs text-slate-500 flex items-center justify-between">
          <span>Across {filteredOrders.length.toLocaleString('en-IN')} orders</span>
          <span className="font-mono-num text-slate-700">
            {formatINR(avgPerItem)} / unit
          </span>
        </div>
      </div>

      {/* 4. Cancellations / Net Impact & Tax Summary */}
      <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-2xs flex flex-col justify-between">
        <div className="flex items-center justify-between">
          <span className="text-xs font-medium text-slate-500">Cancellations & Tax</span>
          <div className="w-7 h-7 rounded-lg bg-rose-50 text-rose-600 flex items-center justify-center">
            <AlertTriangle className="w-4 h-4" />
          </div>
        </div>
        <div className="mt-2 flex items-baseline gap-2">
          <span className="text-2xl font-bold text-rose-600 font-mono-num">
            {cancelledOrders.length.toLocaleString('en-IN')}
          </span>
          <span className="text-xs font-medium text-rose-500 font-mono-num">
            ({formatINR(cancelValue)})
          </span>
        </div>
        <div
          className="mt-2 text-[11px] text-slate-500 flex items-center justify-between"
          title={`IGST: ${formatINR(totalIgst)} | CGST: ${formatINR(totalCgst)} | SGST: ${formatINR(totalSgst)}`}
        >
          <span>GST Total:</span>
          <span className="font-medium text-slate-700 font-mono-num">
            {formatINR(totalTax)} (I:{formatINR(totalIgst)})
          </span>
        </div>
      </div>
    </section>
  );
};
