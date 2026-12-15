import React, { useMemo, useState } from 'react';
import {
  ResponsiveContainer,
  ComposedChart,
  AreaChart,
  Area,
  Bar,
  Line,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ReferenceLine,
} from 'recharts';
import type { DateRangePreset, OmsOrder } from '../types';
import { formatINR } from '../lib/formatters';

interface AnalyticsRowProps {
  orders: OmsOrder[];
  previousOrders?: OmsOrder[];
  datePreset: DateRangePreset;
}

type VelocityMode = 'hourly' | 'equity';

export const AnalyticsRow: React.FC<AnalyticsRowProps> = ({
  orders,
  previousOrders = [],
  datePreset,
}) => {
  const [chartMode, setChartMode] = useState<VelocityMode>('hourly');

  const {
    hourlyData,
    equityData,
    isMultiDayEquity,
    currentHourLabel,
    peakLabel,
    totalSales,
    totalOrders,
    paceDiffAtNow,
    pacePctAtNow,
    nonNullEquityCount,
  } = useMemo(() => {
    const nowIstMs = Date.now() + 5.5 * 3600 * 1000;
    const nowIstHour = new Date(nowIstMs).getUTCHours();
    const isToday = datePreset === 'today';
    const multiDay = datePreset === '7d' || datePreset === '30d' || datePreset === 'all' || datePreset === 'custom';

    const buckets: {
      hour: number;
      label: string;
      orders: number | null;
      sales: number | null;
      cumSales: number | null;
      cumOrders: number | null;
      prevCumSales: number | null;
    }[] = [];

    const prevHourlySales = new Array<number>(24).fill(0);
    for (const o of previousOrders) {
      if (!o.order_date) continue;
      const dt = new Date(o.order_date);
      if (Number.isNaN(dt.getTime())) continue;
      const h = new Date(dt.getTime() + 5.5 * 3600 * 1000).getUTCHours();
      if (h >= 0 && h < 24) prevHourlySales[h] += o.total || 0;
    }

    let nowLabel = '';
    for (let h = 0; h <= 23; h++) {
      const ampm = h >= 12 ? 'PM' : 'AM';
      const hr12 = h % 12 === 0 ? 12 : h % 12;
      const label = `${String(hr12).padStart(2, '0')} ${ampm}`;
      if (h === nowIstHour) nowLabel = label;
      const isFuture = isToday && h > nowIstHour;
      buckets.push({
        hour: h,
        label,
        orders: isFuture ? null : 0,
        sales: isFuture ? null : 0,
        cumSales: null,
        cumOrders: null,
        prevCumSales: null,
      });
    }

    for (const o of orders) {
      if (!o.order_date) continue;
      const dt = new Date(o.order_date);
      if (Number.isNaN(dt.getTime())) continue;
      const istMs = dt.getTime() + 5.5 * 3600 * 1000;
      const istHour = new Date(istMs).getUTCHours();
      if (istHour >= 0 && istHour < buckets.length && buckets[istHour].orders !== null) {
        buckets[istHour].orders = (buckets[istHour].orders || 0) + 1;
        buckets[istHour].sales = (buckets[istHour].sales || 0) + (o.total || 0);
      }
    }

    let runningS = 0;
    let runningO = 0;
    let runningPrev = 0;
    let curPaceDiff: number | null = null;
    let curPacePct: number | null = null;
    const hasPrev = previousOrders.length > 0 && !multiDay;

    for (let h = 0; h <= 23; h++) {
      runningPrev += prevHourlySales[h];
      if (hasPrev) buckets[h].prevCumSales = runningPrev;
      if (buckets[h].sales !== null) {
        runningS += buckets[h].sales || 0;
        runningO += buckets[h].orders || 0;
        buckets[h].cumSales = runningS;
        buckets[h].cumOrders = runningO;
        if (isToday && h === nowIstHour && hasPrev) {
          curPaceDiff = runningS - runningPrev;
          curPacePct = runningPrev > 0 ? Math.round(((runningS - runningPrev) / runningPrev) * 1000) / 10 : null;
        }
      }
    }

    let peakBucket = buckets[0];
    for (const b of buckets) {
      if ((b.sales || 0) > (peakBucket?.sales || 0)) peakBucket = b;
    }
    const peak =
      peakBucket && (peakBucket.sales || 0) > 0
        ? `${formatINR(peakBucket.sales || 0)} · ${peakBucket.label}`
        : '';

    // Daily cumulative equity curve for multi-day presets
    let eqData: { label: string; cumSales: number; cumOrders: number; daySales: number; prevCumSales?: number | null }[] =
      [];
    if (multiDay) {
      const dayMap = new Map<string, { sales: number; orders: number }>();
      for (const o of orders) {
        if (!o.order_date) continue;
        const dt = new Date(o.order_date);
        if (Number.isNaN(dt.getTime())) continue;
        const dStr = new Date(dt.getTime() + 5.5 * 3600 * 1000).toISOString().slice(0, 10);
        const ex = dayMap.get(dStr) || { sales: 0, orders: 0 };
        ex.sales += o.total || 0;
        ex.orders += 1;
        dayMap.set(dStr, ex);
      }
      const sortedDays = Array.from(dayMap.entries()).sort((a, b) => a[0].localeCompare(b[0]));
      let rs = 0;
      let ro = 0;
      eqData = sortedDays.map(([dStr, val]) => {
        rs += val.sales;
        ro += val.orders;
        const dt = new Date(`${dStr}T00:00:00Z`);
        const lbl = dt.toLocaleDateString('en-IN', { day: 'numeric', month: 'short', timeZone: 'UTC' });
        return { label: lbl, cumSales: rs, cumOrders: ro, daySales: val.sales };
      });
    } else {
      eqData = buckets.map((b) => ({
        label: b.label,
        cumSales: b.cumSales as number,
        cumOrders: b.cumOrders as number,
        daySales: b.sales || 0,
        prevCumSales: b.prevCumSales,
      }));
    }

    const totS = orders.reduce((s, o) => s + (o.total || 0), 0);
    const nonNullCnt = eqData.filter((d) => d.cumSales !== null && d.cumSales !== undefined).length;

    return {
      hourlyData: buckets,
      equityData: eqData,
      isMultiDayEquity: multiDay,
      currentHourLabel: isToday ? nowLabel : '',
      peakLabel: peak,
      totalSales: totS,
      totalOrders: orders.length,
      paceDiffAtNow: curPaceDiff,
      pacePctAtNow: curPacePct,
      nonNullEquityCount: nonNullCnt,
    };
  }, [orders, previousOrders, datePreset]);

  return (
    <section className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-2xs">
      <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
        <div className="flex items-center gap-2 flex-wrap">
          <h2 className="text-sm font-semibold text-slate-900">
            {chartMode === 'hourly' ? 'Hourly Sales & Velocity' : 'Cumulative Sales Equity Curve'}
          </h2>

          {chartMode === 'hourly' && peakLabel && (
            <span className="px-2 py-0.5 rounded-full bg-indigo-50 text-indigo-700 text-[10px] font-bold font-mono-num">
              Peak: {peakLabel}
            </span>
          )}

          {chartMode === 'equity' && (
            <div className="flex items-center gap-1.5 flex-wrap">
              <span className="px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 text-[10px] font-bold font-mono-num">
                {formatINR(totalSales)} · {totalOrders} ord
              </span>
              {paceDiffAtNow !== null && (
                <span
                  className={`px-2 py-0.5 rounded-full text-[10px] font-bold font-mono-num ${
                    paceDiffAtNow >= 0 ? 'bg-emerald-50 text-emerald-700' : 'bg-rose-50 text-rose-700'
                  }`}
                >
                  {paceDiffAtNow >= 0 ? '+' : ''}
                  {formatINR(paceDiffAtNow)}
                  {pacePctAtNow !== null ? ` (${pacePctAtNow >= 0 ? '+' : ''}${pacePctAtNow}%)` : ''} vs yest pace
                </span>
              )}
            </div>
          )}
        </div>

        <div className="flex items-center gap-3 flex-wrap">
          <div className="hidden sm:flex items-center gap-3 text-[11px] text-slate-500">
            {chartMode === 'hourly' ? (
              <>
                <span className="inline-flex items-center gap-1">
                  <span className="w-2 h-2 rounded-xs bg-indigo-500 inline-block" /> Sales (₹)
                </span>
                <span className="inline-flex items-center gap-1">
                  <span className="w-2.5 h-0.5 bg-emerald-500 inline-block" /> Orders/hr
                </span>
              </>
            ) : (
              <>
                <span className="inline-flex items-center gap-1">
                  <span className="w-2.5 h-0.5 bg-emerald-500 inline-block" /> Cumulative ₹
                </span>
                {previousOrders.length > 0 && !isMultiDayEquity && (
                  <span className="inline-flex items-center gap-1">
                    <span className="w-2.5 h-0.5 border-t border-dashed border-slate-400 inline-block" /> Yest Pace
                  </span>
                )}
              </>
            )}
          </div>

          {/* Chart View Toggle: Hourly Split | Equity Curve */}
          <div className="inline-flex rounded-lg bg-slate-100 p-0.5 border border-slate-200 text-[11px] font-semibold">
            <button
              type="button"
              onClick={() => setChartMode('hourly')}
              className={`min-h-[28px] px-2.5 py-0.5 rounded-md transition-colors cursor-pointer ${
                chartMode === 'hourly'
                  ? 'bg-white text-slate-900 shadow-xs'
                  : 'text-slate-600 hover:text-slate-900'
              }`}
            >
              Hourly Split
            </button>
            <button
              type="button"
              onClick={() => setChartMode('equity')}
              className={`min-h-[28px] px-2.5 py-0.5 rounded-md transition-colors cursor-pointer ${
                chartMode === 'equity'
                  ? 'bg-white text-slate-900 shadow-xs'
                  : 'text-slate-600 hover:text-slate-900'
              }`}
            >
              Equity Curve
            </button>
          </div>
        </div>
      </div>

      <div className="h-52 sm:h-56 w-full">
        {chartMode === 'hourly' ? (
          <ResponsiveContainer width="100%" height="100%">
            <ComposedChart data={hourlyData} margin={{ top: 8, right: 4, left: -14, bottom: 0 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#F1F5F9" vertical={false} />
              <XAxis
                dataKey="label"
                tick={{ fontSize: 10, fill: '#64748B' }}
                axisLine={{ stroke: '#E2E8F0' }}
                tickLine={false}
                interval={2}
              />
              <YAxis
                yAxisId="left"
                tickCount={4}
                tick={{ fontSize: 10, fill: '#64748B' }}
                axisLine={false}
                tickLine={false}
                tickFormatter={(v: number) => (v >= 1000 ? `₹${Math.round(v / 1000)}k` : `₹${v}`)}
              />
              <YAxis
                yAxisId="right"
                orientation="right"
                tickCount={4}
                tick={{ fontSize: 10, fill: '#10B981' }}
                axisLine={false}
                tickLine={false}
                allowDecimals={false}
              />
              {currentHourLabel && (
                <ReferenceLine
                  x={currentHourLabel}
                  yAxisId="right"
                  stroke="#94A3B8"
                  strokeDasharray="3 3"
                  label={{ value: 'Now', position: 'top', fontSize: 9, fill: '#64748B' }}
                />
              )}
              <Tooltip
                contentStyle={{
                  backgroundColor: '#FFFFFF',
                  borderColor: '#E2E8F0',
                  borderRadius: '0.5rem',
                  fontSize: '11px',
                }}
                formatter={(value: number, name: string) => {
                  if (name === 'sales') return [formatINR(value), 'Sales'];
                  return [value, 'Orders'];
                }}
              />
              <Bar
                yAxisId="left"
                dataKey="sales"
                fill="#6366F1"
                fillOpacity={0.8}
                radius={[3, 3, 0, 0]}
                maxBarSize={18}
              />
              <Line
                yAxisId="right"
                type="monotone"
                dataKey="orders"
                stroke="#10B981"
                strokeWidth={1.75}
                dot={false}
                activeDot={{ r: 4 }}
                connectNulls={false}
              />
            </ComposedChart>
          </ResponsiveContainer>
        ) : (
          <ResponsiveContainer width="100%" height="100%">
            <AreaChart data={equityData} margin={{ top: 8, right: 8, left: -10, bottom: 0 }}>
              <defs>
                <linearGradient id="equityGrad" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="5%" stopColor="#10B981" stopOpacity={0.28} />
                  <stop offset="95%" stopColor="#10B981" stopOpacity={0.02} />
                </linearGradient>
              </defs>
              <CartesianGrid strokeDasharray="3 3" stroke="#F1F5F9" vertical={false} />
              <XAxis
                dataKey="label"
                tick={{ fontSize: 10, fill: '#64748B' }}
                axisLine={{ stroke: '#E2E8F0' }}
                tickLine={false}
                interval={isMultiDayEquity ? 'preserveStartEnd' : 2}
              />
              <YAxis
                tickCount={4}
                tick={{ fontSize: 10, fill: '#64748B' }}
                axisLine={false}
                tickLine={false}
                tickFormatter={(v: number) =>
                  v >= 100000 ? `₹${(v / 100000).toFixed(1)}L` : v >= 1000 ? `₹${Math.round(v / 1000)}k` : `₹${v}`
                }
              />
              {!isMultiDayEquity && currentHourLabel && (
                <ReferenceLine
                  x={currentHourLabel}
                  stroke="#94A3B8"
                  strokeDasharray="3 3"
                  label={{ value: 'Now', position: 'top', fontSize: 9, fill: '#64748B' }}
                />
              )}
              <Tooltip
                contentStyle={{
                  backgroundColor: '#FFFFFF',
                  borderColor: '#E2E8F0',
                  borderRadius: '0.5rem',
                  fontSize: '11px',
                }}
                formatter={(value: number, name: string, item: { payload?: { cumOrders?: number } }) => {
                  if (name === 'prevCumSales') return [formatINR(value), 'Yesterday Pace'];
                  const ordTxt =
                    item?.payload?.cumOrders !== undefined && item?.payload?.cumOrders !== null
                      ? ` (${item.payload.cumOrders} ord)`
                      : '';
                  return [`${formatINR(value)}${ordTxt}`, 'Cumulative Sales'];
                }}
              />
              {!isMultiDayEquity && previousOrders.length > 0 && (
                <Area
                  type="monotone"
                  dataKey="prevCumSales"
                  stroke="#94A3B8"
                  strokeWidth={1.5}
                  strokeDasharray="4 3"
                  fill="none"
                  dot={false}
                  connectNulls={false}
                />
              )}
              <Area
                type="monotone"
                dataKey="cumSales"
                stroke="#10B981"
                strokeWidth={2.25}
                fill="url(#equityGrad)"
                dot={nonNullEquityCount <= 2 ? { r: 3.5, fill: '#10B981', strokeWidth: 0 } : false}
                activeDot={{ r: 4 }}
                connectNulls={false}
              />
            </AreaChart>
          </ResponsiveContainer>
        )}
      </div>
    </section>
  );
};
