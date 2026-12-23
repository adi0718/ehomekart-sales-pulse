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
  LabelList,
} from 'recharts';
import type { DateRangePreset, OmsOrder, SkuCatalogItem } from '../types';
import { formatINR } from '../lib/formatters';
import { resolveOrderLineProfit, type PortalProfitsData } from '../lib/portalProfit';

interface AnalyticsRowProps {
  orders: OmsOrder[];
  previousOrders?: OmsOrder[];
  datePreset: DateRangePreset;
  portalProfits?: PortalProfitsData | null;
  skuCatalog?: Record<string, SkuCatalogItem>;
  showProfit?: boolean;
}

type VelocityMode = 'hourly' | 'equity';
type MetricMode = 'sales' | 'profit';

function fmtCompactInr(v: number): string {
  const abs = Math.abs(v);
  const sign = v < 0 ? '-' : '';
  if (abs >= 100000) return `${sign}₹${(abs / 100000).toFixed(1)}L`;
  if (abs >= 1000) return `${sign}₹${Math.round(abs / 1000)}k`;
  return `${sign}₹${Math.round(abs)}`;
}

export const AnalyticsRow: React.FC<AnalyticsRowProps> = ({
  orders,
  previousOrders = [],
  datePreset,
  portalProfits = null,
  skuCatalog = {},
  showProfit = true,
}) => {
  const [chartMode, setChartMode] = useState<VelocityMode>('equity');
  const [metricMode, setMetricMode] = useState<MetricMode>('sales');

  const isProfit = showProfit && metricMode === 'profit';

  const {
    hourlyData,
    equityData,
    isMultiDayEquity,
    currentHourLabel,
    peakLabel,
    totalMetric,
    totalOrders,
    paceDiffAtNow,
    pacePctAtNow,
    nonNullEquityCount,
    lastActiveEquityIdx,
    equityLabelIndices,
    hourlyLabelIndices,
  } = useMemo(() => {
    const getVal = (o: OmsOrder) =>
      isProfit ? resolveOrderLineProfit(o, portalProfits, skuCatalog).lineProfit : o.total || 0;

    const nowIstMs = Date.now() + 5.5 * 3600 * 1000;
    const nowIstHour = new Date(nowIstMs).getUTCHours();
    const isToday = datePreset === 'today';
    const multiDay = datePreset === '7d' || datePreset === '15d' || datePreset === '30d' || datePreset === 'all' || datePreset === 'custom';

    const buckets: {
      hour: number;
      label: string;
      orders: number | null;
      value: number | null;
      cumValue: number | null;
      cumOrders: number | null;
      prevCumValue: number | null;
    }[] = [];

    const prevHourly = new Array<number>(24).fill(0);
    for (const o of previousOrders) {
      if (!o.order_date) continue;
      const dt = new Date(o.order_date);
      if (Number.isNaN(dt.getTime())) continue;
      const h = new Date(dt.getTime() + 5.5 * 3600 * 1000).getUTCHours();
      if (h >= 0 && h < 24) prevHourly[h] += getVal(o);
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
        value: isFuture ? null : 0,
        cumValue: null,
        cumOrders: null,
        prevCumValue: null,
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
        buckets[istHour].value = (buckets[istHour].value || 0) + getVal(o);
      }
    }

    let runningV = 0;
    let runningO = 0;
    let runningPrev = 0;
    let curPaceDiff: number | null = null;
    let curPacePct: number | null = null;
    const hasPrev = previousOrders.length > 0 && !multiDay;

    for (let h = 0; h <= 23; h++) {
      runningPrev += prevHourly[h];
      if (hasPrev) buckets[h].prevCumValue = runningPrev;
      if (buckets[h].value !== null) {
        runningV += buckets[h].value || 0;
        runningO += buckets[h].orders || 0;
        buckets[h].cumValue = runningV;
        buckets[h].cumOrders = runningO;
        if (isToday && h === nowIstHour && hasPrev) {
          curPaceDiff = runningV - runningPrev;
          curPacePct = runningPrev > 0 ? Math.round(((runningV - runningPrev) / runningPrev) * 1000) / 10 : null;
        }
      }
    }

    let peakBucket = buckets[0];
    for (const b of buckets) {
      if ((b.value || 0) > (peakBucket?.value || 0)) peakBucket = b;
    }
    const peak =
      peakBucket && (peakBucket.value || 0) > 0
        ? `${formatINR(peakBucket.value || 0)} · ${peakBucket.label}`
        : '';

    let eqData: {
      label: string;
      cumValue: number;
      cumOrders: number;
      dayValue: number;
      prevCumValue?: number | null;
      prevDayLabel?: string;
    }[] = [];
    const multiDayHasPrev =
      multiDay &&
      (datePreset === '7d' || datePreset === '15d' || datePreset === '30d') &&
      previousOrders.length > 0;
    if (multiDay) {
      const dayMap = new Map<string, { val: number; orders: number }>();
      for (const o of orders) {
        if (!o.order_date) continue;
        const dt = new Date(o.order_date);
        if (Number.isNaN(dt.getTime())) continue;
        const dStr = new Date(dt.getTime() + 5.5 * 3600 * 1000).toISOString().slice(0, 10);
        const ex = dayMap.get(dStr) || { val: 0, orders: 0 };
        ex.val += getVal(o);
        ex.orders += 1;
        dayMap.set(dStr, ex);
      }

      const prevDayMap = new Map<string, number>();
      if (multiDayHasPrev) {
        for (const o of previousOrders) {
          if (!o.order_date) continue;
          const dt = new Date(o.order_date);
          if (Number.isNaN(dt.getTime())) continue;
          const dStr = new Date(dt.getTime() + 5.5 * 3600 * 1000).toISOString().slice(0, 10);
          prevDayMap.set(dStr, (prevDayMap.get(dStr) || 0) + getVal(o));
        }
      }

      const periodDays = datePreset === '7d' ? 7 : datePreset === '15d' ? 15 : datePreset === '30d' ? 30 : 0;
      if (periodDays > 0) {
        const nowIstDayMs = Math.floor(nowIstMs / 86400000) * 86400000;
        let rs = 0;
        let ro = 0;
        let rPrev = 0;
        eqData = Array.from({ length: periodDays }, (_, idx) => {
          const offset = periodDays - 1 - idx;
          const curDayDt = new Date(nowIstDayMs - offset * 86400000);
          const curKey = curDayDt.toISOString().slice(0, 10);
          const curVal = dayMap.get(curKey) || { val: 0, orders: 0 };
          rs += curVal.val;
          ro += curVal.orders;

          let prevCum: number | null = null;
          let prevLbl: string | undefined;
          if (multiDayHasPrev) {
            const prevDayDt = new Date(nowIstDayMs - (offset + periodDays) * 86400000);
            const prevKey = prevDayDt.toISOString().slice(0, 10);
            rPrev += prevDayMap.get(prevKey) || 0;
            prevCum = rPrev;
            prevLbl = prevDayDt.toLocaleDateString('en-IN', { day: 'numeric', month: 'short', timeZone: 'UTC' });
          }

          const lbl = curDayDt.toLocaleDateString('en-IN', { day: 'numeric', month: 'short', timeZone: 'UTC' });
          return {
            label: lbl,
            cumValue: rs,
            cumOrders: ro,
            dayValue: curVal.val,
            prevCumValue: prevCum,
            prevDayLabel: prevLbl,
          };
        });
        if (multiDayHasPrev) {
          curPaceDiff = rs - rPrev;
          curPacePct = rPrev > 0 ? Math.round(((rs - rPrev) / rPrev) * 1000) / 10 : null;
        }
      } else {
        const sortedDays = Array.from(dayMap.entries()).sort((a, b) => a[0].localeCompare(b[0]));
        let rs = 0;
        let ro = 0;
        eqData = sortedDays.map(([dStr, val]) => {
          rs += val.val;
          ro += val.orders;
          const dt = new Date(`${dStr}T00:00:00Z`);
          const lbl = dt.toLocaleDateString('en-IN', { day: 'numeric', month: 'short', timeZone: 'UTC' });
          return { label: lbl, cumValue: rs, cumOrders: ro, dayValue: val.val };
        });
      }
    } else {
      eqData = buckets.map((b) => ({
        label: b.label,
        cumValue: b.cumValue as number,
        cumOrders: b.cumOrders as number,
        dayValue: b.value || 0,
        prevCumValue: b.prevCumValue,
      }));
    }

    const totM = orders.reduce((s, o) => s + getVal(o), 0);
    const activeEqIndices: number[] = [];
    eqData.forEach((d, idx) => {
      if (d.cumValue !== null && d.cumValue !== undefined) activeEqIndices.push(idx);
    });
    const nonNullCnt = activeEqIndices.length;
    const lastEqIdx = activeEqIndices.length > 0 ? activeEqIndices[activeEqIndices.length - 1] : -1;

    // Pick neatly spaced points along the active equity curve (always include final live point)
    const eqLblSet = new Set<number>();
    if (lastEqIdx >= 0) {
      eqLblSet.add(lastEqIdx);
      const count = activeEqIndices.length;
      if (count >= 4) {
        const stride = Math.max(2, Math.ceil(count / 5));
        for (let pos = 0; pos < count - 2; pos += stride) {
          const idx = activeEqIndices[pos];
          if ((eqData[idx].cumValue || 0) > 0 && lastEqIdx - idx >= 2) {
            eqLblSet.add(idx);
          }
        }
      } else if (count >= 2 && (eqData[activeEqIndices[0]].cumValue || 0) > 0) {
        eqLblSet.add(activeEqIndices[0]);
      }
    }

    // Pick spaced peak/notable bars on Hourly chart so labels never collide horizontally
    const hrLblSet = new Set<number>();
    const maxHrVal = Math.max(0, ...buckets.map((b) => b.value || 0));
    if (maxHrVal > 0) {
      const peakIdx = buckets.findIndex((b) => (b.value || 0) === maxHrVal);
      if (peakIdx >= 0) hrLblSet.add(peakIdx);
      const ranked = buckets
        .map((b, i) => ({ i, v: b.value || 0 }))
        .filter((x) => x.v >= maxHrVal * 0.22)
        .sort((a, b) => b.v - a.v);
      for (const cand of ranked) {
        const tooClose = Array.from(hrLblSet).some((existing) => Math.abs(existing - cand.i) < 2);
        if (!tooClose && hrLblSet.size < 6) {
          hrLblSet.add(cand.i);
        }
      }
    }

    return {
      hourlyData: buckets,
      equityData: eqData,
      isMultiDayEquity: multiDay,
      currentHourLabel: isToday ? nowLabel : '',
      peakLabel: peak,
      totalMetric: totM,
      totalOrders: orders.length,
      paceDiffAtNow: curPaceDiff,
      pacePctAtNow: curPacePct,
      nonNullEquityCount: nonNullCnt,
      lastActiveEquityIdx: lastEqIdx,
      equityLabelIndices: eqLblSet,
      hourlyLabelIndices: hrLblSet,
    };
  }, [orders, previousOrders, datePreset, isProfit, portalProfits, skuCatalog]);

  const barColor = isProfit ? '#059669' : '#6366F1';
  const lineColor = isProfit ? '#6366F1' : '#10B981';
  const metricLabel = isProfit ? 'Profit' : 'Sales';
  const showPrevEquity =
    previousOrders.length > 0 &&
    (!isMultiDayEquity || datePreset === '7d' || datePreset === '15d' || datePreset === '30d');
  const prevLegendLabel =
    datePreset === '7d'
      ? 'Prev 7d'
      : datePreset === '15d'
      ? 'Prev 15d'
      : datePreset === '30d'
      ? 'Prev 30d'
      : 'Yest Pace';
  const paceSuffix =
    datePreset === '7d'
      ? 'vs prev 7d'
      : datePreset === '15d'
      ? 'vs prev 15d'
      : datePreset === '30d'
      ? 'vs prev 30d'
      : 'vs yest pace';

  return (
    <section className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-2xs">
      <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
        <div className="flex items-center gap-2 flex-wrap">
          <h2 className="text-sm font-semibold text-slate-900">
            {chartMode === 'hourly'
              ? `Hourly ${metricLabel} & Velocity`
              : `Cumulative ${metricLabel} Equity Curve`}
          </h2>

          {chartMode === 'hourly' && peakLabel && (
            <span
              className={`px-2 py-0.5 rounded-full text-[10px] font-bold font-mono-num ${
                isProfit ? 'bg-emerald-50 text-emerald-700' : 'bg-indigo-50 text-indigo-700'
              }`}
            >
              Peak: {peakLabel}
            </span>
          )}

          {chartMode === 'equity' && (
            <div className="flex items-center gap-1.5 flex-wrap">
              <span className="px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 text-[10px] font-bold font-mono-num">
                {formatINR(totalMetric)} · {totalOrders} ord
              </span>
              {paceDiffAtNow !== null && (
                <span
                  className={`px-2 py-0.5 rounded-full text-[10px] font-bold font-mono-num ${
                    paceDiffAtNow >= 0 ? 'bg-emerald-50 text-emerald-700' : 'bg-rose-50 text-rose-700'
                  }`}
                >
                  {paceDiffAtNow >= 0 ? '+' : ''}
                  {formatINR(paceDiffAtNow)}
                  {pacePctAtNow !== null ? ` (${pacePctAtNow >= 0 ? '+' : ''}${pacePctAtNow}%)` : ''} {paceSuffix}
                </span>
              )}
            </div>
          )}
        </div>

        <div className="flex items-center gap-2 sm:gap-3 flex-wrap">
          <div className="hidden lg:flex items-center gap-3 text-[11px] text-slate-500">
            {chartMode === 'hourly' ? (
              <>
                <span className="inline-flex items-center gap-1">
                  <span
                    className="w-2 h-2 rounded-xs inline-block"
                    style={{ backgroundColor: barColor }}
                  />
                  {metricLabel} (₹)
                </span>
                <span className="inline-flex items-center gap-1">
                  <span
                    className="w-2.5 h-0.5 inline-block"
                    style={{ backgroundColor: lineColor }}
                  />
                  Orders/hr
                </span>
              </>
            ) : (
              <>
                <span className="inline-flex items-center gap-1">
                  <span className="w-2.5 h-0.5 bg-emerald-500 inline-block" /> Cumulative {metricLabel}
                </span>
                {showPrevEquity && (
                  <span className="inline-flex items-center gap-1">
                    <span className="w-2.5 h-0.5 border-t border-dashed border-slate-400 inline-block" /> {prevLegendLabel}
                  </span>
                )}
              </>
            )}
          </div>

          {/* Metric Toggle: Sales | Profit (Owner only) */}
          {showProfit && (
            <div className="inline-flex rounded-lg bg-slate-100 p-0.5 border border-slate-200 text-[11px] font-semibold">
              <button
                type="button"
                onClick={() => setMetricMode('sales')}
                className={`min-h-[28px] px-2.5 py-0.5 rounded-md transition-colors cursor-pointer ${
                  metricMode === 'sales'
                    ? 'bg-white text-slate-900 shadow-xs'
                    : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                Sales ₹
              </button>
              <button
                type="button"
                onClick={() => setMetricMode('profit')}
                className={`min-h-[28px] px-2.5 py-0.5 rounded-md transition-colors cursor-pointer ${
                  metricMode === 'profit'
                    ? 'bg-emerald-600 text-white shadow-xs'
                    : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                Profit ₹
              </button>
            </div>
          )}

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

      <div className="h-56 sm:h-60 w-full">
        {chartMode === 'hourly' ? (
          <ResponsiveContainer width="100%" height="100%">
            <ComposedChart data={hourlyData} margin={{ top: 20, right: 6, left: -10, bottom: 0 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="var(--border-card)" strokeOpacity={0.55} vertical={false} />
              <XAxis
                dataKey="label"
                tick={{ fontSize: 11, fill: 'var(--text-secondary)', fontWeight: 500 }}
                axisLine={{ stroke: 'var(--border-card)' }}
                tickLine={false}
                interval={2}
              />
              <YAxis
                yAxisId="left"
                tickCount={4}
                tick={{ fontSize: 11, fill: 'var(--text-secondary)', fontWeight: 500 }}
                axisLine={false}
                tickLine={false}
                tickFormatter={(v: number) => (Math.abs(v) >= 1000 ? `₹${Math.round(v / 1000)}k` : `₹${Math.round(v)}`)}
              />
              <YAxis
                yAxisId="right"
                orientation="right"
                tickCount={4}
                tick={{ fontSize: 11, fill: lineColor, fontWeight: 600 }}
                axisLine={false}
                tickLine={false}
                allowDecimals={false}
              />
              {currentHourLabel && (
                <ReferenceLine
                  x={currentHourLabel}
                  yAxisId="right"
                  stroke="var(--text-muted)"
                  strokeDasharray="3 3"
                  label={{ value: 'Now', position: 'top', fontSize: 11, fill: 'var(--text-secondary)', fontWeight: 600 }}
                />
              )}
              <Tooltip
                contentStyle={{
                  backgroundColor: 'var(--bg-card)',
                  borderColor: 'var(--border-card)',
                  color: 'var(--text-primary)',
                  borderRadius: '0.5rem',
                  fontSize: '12px',
                }}
                formatter={(value: number, name: string) => {
                  if (name === 'value') return [formatINR(value), metricLabel];
                  return [value, 'Orders'];
                }}
              />
              <Bar
                yAxisId="left"
                dataKey="value"
                fill={barColor}
                fillOpacity={0.82}
                radius={[3, 3, 0, 0]}
                maxBarSize={18}
              >
                <LabelList
                  dataKey="value"
                  content={(props) => {
                    const { x = 0, y = 0, width = 0, value, index } = props as {
                      x?: number;
                      y?: number;
                      width?: number;
                      value?: number | null;
                      index?: number;
                    };
                    if (index === undefined || !hourlyLabelIndices.has(index) || value === null || value === undefined) {
                      return null;
                    }
                    return (
                      <text
                        x={Number(x) + Number(width) / 2}
                        y={Number(y) - 5}
                        textAnchor="middle"
                        fill="var(--text-primary)"
                        stroke="var(--bg-card)"
                        strokeWidth={3.5}
                        paintOrder="stroke"
                        fontSize={12}
                        fontWeight={700}
                      >
                        {fmtCompactInr(Number(value))}
                      </text>
                    );
                  }}
                />
              </Bar>
              <Line
                yAxisId="right"
                type="monotone"
                dataKey="orders"
                stroke={lineColor}
                strokeWidth={1.75}
                dot={false}
                activeDot={{ r: 4 }}
                connectNulls={false}
              />
            </ComposedChart>
          </ResponsiveContainer>
        ) : (
          <ResponsiveContainer width="100%" height="100%">
            <AreaChart data={equityData} margin={{ top: 24, right: 26, left: -6, bottom: 0 }}>
              <defs>
                <linearGradient id="equityGrad" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="5%" stopColor="#10B981" stopOpacity={0.28} />
                  <stop offset="95%" stopColor="#10B981" stopOpacity={0.02} />
                </linearGradient>
              </defs>
              <CartesianGrid strokeDasharray="3 3" stroke="var(--border-card)" strokeOpacity={0.55} vertical={false} />
              <XAxis
                dataKey="label"
                tick={{ fontSize: 11, fill: 'var(--text-secondary)', fontWeight: 500 }}
                axisLine={{ stroke: 'var(--border-card)' }}
                tickLine={false}
                interval={isMultiDayEquity ? 'preserveStartEnd' : 2}
              />
              <YAxis
                tickCount={4}
                tick={{ fontSize: 11, fill: 'var(--text-secondary)', fontWeight: 500 }}
                axisLine={false}
                tickLine={false}
                tickFormatter={(v: number) =>
                  Math.abs(v) >= 100000
                    ? `₹${(v / 100000).toFixed(1)}L`
                    : Math.abs(v) >= 1000
                    ? `₹${Math.round(v / 1000)}k`
                    : `₹${Math.round(v)}`
                }
              />
              {!isMultiDayEquity && currentHourLabel && (
                <ReferenceLine
                  x={currentHourLabel}
                  stroke="var(--text-muted)"
                  strokeDasharray="3 3"
                  label={{ value: 'Now', position: 'top', fontSize: 11, fill: 'var(--text-secondary)', fontWeight: 600 }}
                />
              )}
              <Tooltip
                contentStyle={{
                  backgroundColor: 'var(--bg-card)',
                  borderColor: 'var(--border-card)',
                  color: 'var(--text-primary)',
                  borderRadius: '0.5rem',
                  fontSize: '12px',
                }}
                formatter={(value: number, name: string, item: { payload?: { cumOrders?: number; prevDayLabel?: string } }) => {
                  if (name === 'prevCumValue') {
                    const dtTxt = item?.payload?.prevDayLabel ? ` (${item.payload.prevDayLabel})` : '';
                    return [formatINR(value), `${prevLegendLabel} ${metricLabel}${dtTxt}`];
                  }
                  const ordTxt =
                    item?.payload?.cumOrders !== undefined && item?.payload?.cumOrders !== null
                      ? ` (${item.payload.cumOrders} ord)`
                      : '';
                  return [`${formatINR(value)}${ordTxt}`, `Cumulative ${metricLabel}`];
                }}
              />
              {showPrevEquity && (
                <Area
                  type="monotone"
                  dataKey="prevCumValue"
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
                dataKey="cumValue"
                stroke="#10B981"
                strokeWidth={2.25}
                fill="url(#equityGrad)"
                dot={(dotProps) => {
                  const { cx, cy, index, payload } = dotProps as {
                    cx?: number;
                    cy?: number;
                    index?: number;
                    payload?: { cumValue?: number | null };
                  };
                  if (
                    cx === undefined ||
                    cy === undefined ||
                    index === undefined ||
                    payload?.cumValue === null ||
                    payload?.cumValue === undefined
                  ) {
                    return <g key={`empty-${index}`} />;
                  }
                  if (index === lastActiveEquityIdx) {
                    return (
                      <circle
                        key={`dot-${index}`}
                        cx={cx}
                        cy={cy}
                        r={4}
                        fill="#059669"
                        stroke="#FFFFFF"
                        strokeWidth={1.5}
                      />
                    );
                  }
                  if (equityLabelIndices.has(index) || nonNullEquityCount <= 2) {
                    return <circle key={`dot-${index}`} cx={cx} cy={cy} r={2.5} fill="#10B981" />;
                  }
                  return <g key={`empty-${index}`} />;
                }}
                activeDot={{ r: 4 }}
                connectNulls={false}
              >
                <LabelList
                  dataKey="cumValue"
                  content={(props) => {
                    const { x, y, value, index } = props as {
                      x?: number;
                      y?: number;
                      value?: number | null;
                      index?: number;
                    };
                    if (
                      x === undefined ||
                      y === undefined ||
                      index === undefined ||
                      value === null ||
                      value === undefined ||
                      !equityLabelIndices.has(index)
                    ) {
                      return null;
                    }
                    const isLast = index === lastActiveEquityIdx;
                    return (
                      <text
                        x={Number(x)}
                        y={Math.max(11, Number(y) - 9)}
                        textAnchor={index === 0 ? 'start' : isLast ? 'end' : 'middle'}
                        fill="var(--text-primary)"
                        stroke="var(--bg-card)"
                        strokeWidth={4}
                        paintOrder="stroke"
                        fontSize={isLast ? 13 : 12}
                        fontWeight={isLast ? 800 : 700}
                      >
                        {fmtCompactInr(Number(value))}
                      </text>
                    );
                  }}
                />
              </Area>
            </AreaChart>
          </ResponsiveContainer>
        )}
      </div>
    </section>
  );
};
