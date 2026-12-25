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
import { computeMilestonePace, type AvgWindow } from '../utils/milestonePace';

interface AnalyticsRowProps {
  orders: OmsOrder[];
  previousOrders?: OmsOrder[];
  historyOrders?: OmsOrder[];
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

const RaceCarIcon: React.FC<{ color: string; className?: string; title?: string }> = ({
  color,
  className = 'w-5 h-3.5',
  title,
}) => (
  <svg
    viewBox="0 0 28 16"
    fill="none"
    xmlns="http://www.w3.org/2000/svg"
    className={className}
    aria-hidden="true"
  >
    {title && <title>{title}</title>}
    <path d="M2 5.5H4.5V8H2.5L2 5.5Z" fill={color} stroke="rgba(15,23,42,0.55)" strokeWidth="0.9" strokeLinejoin="round" />
    <path
      d="M4 11.5V8.5C4 7.7 4.6 7 5.4 7H8.8L11.6 4.4C12.1 3.9 12.8 3.6 13.5 3.6H17.6C18.5 3.6 19.3 4 19.8 4.7L21.4 7H24.2C25.5 7 26.5 8 26.5 9.3V10.6C26.5 11.1 26.1 11.5 25.6 11.5H4Z"
      fill={color}
      stroke="rgba(15,23,42,0.55)"
      strokeWidth="0.9"
      strokeLinejoin="round"
    />
    <path d="M12.2 6.8L14 4.9H17.4L18.8 6.8H12.2Z" fill="rgba(255,255,255,0.78)" />
    <circle cx="8.5" cy="12" r="2.4" fill="#1E293B" stroke="#F8FAFC" strokeWidth="0.8" />
    <circle cx="20.5" cy="12" r="2.4" fill="#1E293B" stroke="#F8FAFC" strokeWidth="0.8" />
  </svg>
);

export const AnalyticsRow: React.FC<AnalyticsRowProps> = ({
  orders,
  previousOrders = [],
  historyOrders = [],
  datePreset,
  portalProfits = null,
  skuCatalog = {},
  showProfit = true,
}) => {
  const [chartMode, setChartMode] = useState<VelocityMode>('equity');
  const [metricMode, setMetricMode] = useState<MetricMode>('sales');
  const [showMilestones, setShowMilestones] = useState<boolean>(true);
  const [avgWindow, setAvgWindow] = useState<AvgWindow>(7);

  const isProfit = showProfit && metricMode === 'profit';

  const getVal = useMemo(
    () => (o: OmsOrder) =>
      isProfit ? resolveOrderLineProfit(o, portalProfits, skuCatalog).lineProfit : o.total || 0,
    [isProfit, portalProfits, skuCatalog]
  );

  const milestonePace = useMemo(
    () =>
      computeMilestonePace({
        orders,
        previousOrders,
        historyOrders: historyOrders.length > 0 ? historyOrders : [...orders, ...previousOrders],
        datePreset,
        avgWindow,
        getValue: getVal,
      }),
    [orders, previousOrders, historyOrders, datePreset, avgWindow, getVal]
  );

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
      avgCumValue?: number | null;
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
            avgCumValue:
              milestonePace.avgDaysUsed > 0 ? milestonePace.avgCurveByDay[idx] ?? null : null,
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
        eqData = sortedDays.map(([dStr, val], idx) => {
          rs += val.val;
          ro += val.orders;
          const dt = new Date(`${dStr}T00:00:00Z`);
          const lbl = dt.toLocaleDateString('en-IN', { day: 'numeric', month: 'short', timeZone: 'UTC' });
          return {
            label: lbl,
            cumValue: rs,
            cumOrders: ro,
            dayValue: val.val,
            avgCumValue:
              milestonePace.avgDaysUsed > 0 ? milestonePace.avgCurveByDay[idx] ?? null : null,
          };
        });
      }
    } else {
      eqData = buckets.map((b, idx) => ({
        label: b.label,
        cumValue: b.cumValue as number,
        cumOrders: b.cumOrders as number,
        dayValue: b.value || 0,
        prevCumValue: b.prevCumValue,
        avgCumValue:
          milestonePace.avgDaysUsed > 0 ? milestonePace.avgCurveByHour[idx] ?? null : null,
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
  }, [orders, previousOrders, datePreset, getVal, milestonePace]);

  const avgLegendLabel = `${avgWindow}d Avg`;
  const hasAvgCurve = milestonePace.avgDaysUsed > 0;
  const milestoneCrossIndices = useMemo(() => {
    const out = new Map<number, string[]>();
    if (!showMilestones || milestonePace.milestones.length === 0) return out;
    for (const m of milestonePace.milestones) {
      if (m.currentMin === null) continue;
      const idx = isMultiDayEquity
        ? Math.min(equityData.length - 1, Math.max(0, Math.floor(m.currentMin / 1440)))
        : Math.min(23, Math.max(0, Math.floor(m.currentMin / 60)));
      const list = out.get(idx) || [];
      list.push(m.label);
      out.set(idx, list);
    }
    return out;
  }, [showMilestones, milestonePace.milestones, isMultiDayEquity, equityData.length]);

  const barColor = isProfit ? 'var(--chart-2)' : 'var(--chart-1)';
  const lineColor = isProfit ? 'var(--chart-1)' : 'var(--chart-2)';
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
    <section className="bg-card rounded-xl border border-line p-3.5 shadow-2xs">
      <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
        <div className="flex items-center gap-2 flex-wrap">
          <h2 className="text-sm font-semibold text-fg">
            {chartMode === 'hourly'
              ? `Hourly ${metricLabel} & Velocity`
              : `Cumulative ${metricLabel} Equity Curve`}
          </h2>

          {chartMode === 'hourly' && peakLabel && (
            <span
              className={`px-2 py-0.5 rounded-full text-[11px] font-bold font-mono-num ${
                isProfit ? 'bg-success-soft text-success' : 'bg-info-soft text-info'
              }`}
            >
              Peak: {peakLabel}
            </span>
          )}

          {chartMode === 'equity' && (
            <div className="flex items-center gap-1.5 flex-wrap">
              <span className="px-2 py-0.5 rounded-full bg-success-soft text-success text-[11px] font-bold font-mono-num">
                {formatINR(totalMetric)} · {totalOrders} ord
              </span>
              {paceDiffAtNow !== null && (
                <span
                  className={`px-2 py-0.5 rounded-full text-[11px] font-bold font-mono-num ${
                    paceDiffAtNow >= 0 ? 'bg-success-soft text-success' : 'bg-danger-soft text-danger'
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
          <div className="hidden lg:flex items-center gap-3 text-[11px] text-fg-muted">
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
                  <span className="w-2.5 h-0.5 inline-block" style={{ backgroundColor: 'var(--chart-2)' }} /> Cumulative {metricLabel}
                </span>
                {showPrevEquity && (
                  <span className="inline-flex items-center gap-1">
                    <span className="w-2.5 h-0.5 border-t border-dashed inline-block" style={{ borderColor: 'var(--chart-compare)' }} /> {prevLegendLabel}
                  </span>
                )}
                {showMilestones && hasAvgCurve && (
                  <span className="inline-flex items-center gap-1">
                    <span className="w-2.5 h-0.5 border-t-2 border-dotted inline-block" style={{ borderColor: 'var(--chart-1)' }} /> {avgLegendLabel}
                  </span>
                )}
              </>
            )}
          </div>

          {/* Option A: Milestones Toggle & 7d / 14d Avg Selector */}
          {chartMode === 'equity' && (
            <div className="inline-flex items-center gap-1.5">
              <button
                type="button"
                onClick={() => setShowMilestones((v) => !v)}
                style={
                  showMilestones
                    ? {
                        backgroundColor: 'var(--accent-soft)',
                        borderColor: 'var(--accent)',
                        color: 'var(--accent)',
                      }
                    : {
                        backgroundColor: 'var(--bg-subtle)',
                        borderColor: 'var(--border-card)',
                        color: 'var(--text-secondary)',
                      }
                }
                className="min-h-[28px] px-2.5 py-0.5 rounded-lg border text-[11px] font-semibold transition-colors cursor-pointer"
              >
                Milestones
              </button>
              <div
                style={{
                  backgroundColor: 'var(--bg-subtle)',
                  borderColor: 'var(--border-card)',
                }}
                className="inline-flex rounded-lg p-0.5 border text-[11px] font-semibold"
              >
                {([7, 14] as AvgWindow[]).map((w) => (
                  <button
                    key={w}
                    type="button"
                    onClick={() => setAvgWindow(w)}
                    style={
                      avgWindow === w
                        ? {
                            backgroundColor: 'var(--bg-card)',
                            color: 'var(--text-primary)',
                          }
                        : {
                            color: 'var(--text-secondary)',
                          }
                    }
                    className={`min-h-[26px] px-2 py-0.5 rounded-md transition-colors cursor-pointer ${
                      avgWindow === w ? 'shadow-xs' : ''
                    }`}
                  >
                    {w}d Avg
                  </button>
                ))}
              </div>
            </div>
          )}

          {/* Metric Toggle: Sales | Profit (Owner only) */}
          {showProfit && (
            <div className="inline-flex rounded-lg bg-subtle p-0.5 border border-line text-[11px] font-semibold">
              <button
                type="button"
                onClick={() => setMetricMode('sales')}
                className={`min-h-[28px] px-2.5 py-0.5 rounded-md transition-colors cursor-pointer ${
                  metricMode === 'sales'
                    ? 'bg-card text-fg ring-1 ring-line-strong shadow-xs'
                    : 'text-fg-2 hover:text-fg'
                }`}
              >
                Sales ₹
              </button>
              <button
                type="button"
                onClick={() => setMetricMode('profit')}
                className={`min-h-[28px] px-2.5 py-0.5 rounded-md transition-colors cursor-pointer ${
                  metricMode === 'profit'
                    ? 'bg-success text-on-accent shadow-xs'
                    : 'text-fg-2 hover:text-fg'
                }`}
              >
                Profit ₹
              </button>
            </div>
          )}

          {/* Chart View Toggle: Hourly Split | Equity Curve */}
          <div className="inline-flex rounded-lg bg-subtle p-0.5 border border-line text-[11px] font-semibold">
            <button
              type="button"
              onClick={() => setChartMode('hourly')}
              className={`min-h-[28px] px-2.5 py-0.5 rounded-md transition-colors cursor-pointer ${
                chartMode === 'hourly'
                  ? 'bg-card text-fg ring-1 ring-line-strong shadow-xs'
                  : 'text-fg-2 hover:text-fg'
              }`}
            >
              Hourly Split
            </button>
            <button
              type="button"
              onClick={() => setChartMode('equity')}
              className={`min-h-[28px] px-2.5 py-0.5 rounded-md transition-colors cursor-pointer ${
                chartMode === 'equity'
                  ? 'bg-card text-fg ring-1 ring-line-strong shadow-xs'
                  : 'text-fg-2 hover:text-fg'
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
              <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" strokeOpacity={0.65} vertical={false} />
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
                  <stop offset="5%" stopColor="var(--chart-2)" stopOpacity={0.28} />
                  <stop offset="95%" stopColor="var(--chart-2)" stopOpacity={0.02} />
                </linearGradient>
              </defs>
              <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" strokeOpacity={0.65} vertical={false} />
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
              {showMilestones &&
                milestonePace.milestones.map((m) => (
                  <ReferenceLine
                    key={`ms-${m.value}`}
                    y={m.value}
                    stroke="var(--chart-1)"
                    strokeOpacity={0.5}
                    strokeDasharray="3 4"
                    label={{
                      value: m.label,
                      position: 'insideTopRight',
                      fontSize: 11,
                      fill: 'var(--accent-text)',
                      fontWeight: 700,
                    }}
                  />
                ))}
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
                  if (name === 'avgCumValue') {
                    return [formatINR(value), `${avgLegendLabel} Pace`];
                  }
                  const ordTxt =
                    item?.payload?.cumOrders !== undefined && item?.payload?.cumOrders !== null
                      ? ` (${item.payload.cumOrders} ord)`
                      : '';
                  return [`${formatINR(value)}${ordTxt}`, `Current ${metricLabel}`];
                }}
              />
              {showPrevEquity && (
                <Area
                  type="monotone"
                  dataKey="prevCumValue"
                  stroke="var(--chart-compare)"
                  strokeWidth={1.5}
                  strokeDasharray="4 3"
                  fill="none"
                  dot={false}
                  connectNulls={false}
                />
              )}
              {showMilestones && hasAvgCurve && (
                <Area
                  type="monotone"
                  dataKey="avgCumValue"
                  stroke="var(--chart-1)"
                  strokeWidth={1.75}
                  strokeDasharray="2 4"
                  fill="none"
                  dot={false}
                  connectNulls={true}
                />
              )}
              <Area
                type="monotone"
                dataKey="cumValue"
                stroke="var(--chart-2)"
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
                        fill="var(--chart-2)"
                        stroke="var(--bg-card)"
                        strokeWidth={1.5}
                      />
                    );
                  }
                  if (milestoneCrossIndices.has(index)) {
                    const msLabels = milestoneCrossIndices.get(index)!.join(', ');
                    return (
                      <g key={`msdot-${index}`}>
                        <title>{`Milestone hit: ${msLabels}`}</title>
                        <circle
                          cx={cx}
                          cy={cy}
                          r={4.2}
                          fill="var(--chart-1)"
                          stroke="var(--bg-card)"
                          strokeWidth={1.5}
                        />
                      </g>
                    );
                  }
                  if (equityLabelIndices.has(index) || nonNullEquityCount <= 2) {
                    return <circle key={`dot-${index}`} cx={cx} cy={cy} r={2.5} fill="var(--chart-2)" />;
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

      {/* Option B: Timeline Race Track (Dot Plot) docked directly underneath */}
      {chartMode === 'equity' && milestonePace.milestones.length > 0 && (
        <div
          style={{ borderColor: 'var(--border-card)' }}
          className="mt-3 pt-3 border-t space-y-2.5"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <h3
                style={{ color: 'var(--text-primary)' }}
                className="text-[11px] font-bold uppercase tracking-wide"
              >
                Milestone Race Track
              </h3>
              <span
                style={{ color: 'var(--text-secondary)' }}
                className="text-[11px]"
              >
                vs {avgLegendLabel}
                {milestonePace.avgDaysUsed > 0 && milestonePace.avgDaysUsed < avgWindow
                  ? ` (${milestonePace.avgDaysUsed}d avail.)`
                  : ''}
              </span>
            </div>
            <div
              style={{ color: 'var(--text-secondary)' }}
              className="flex flex-wrap items-center gap-3 text-[11px]"
            >
              <span className="inline-flex items-center gap-1">
                <RaceCarIcon color="#2563EB" className="w-4 h-3 shrink-0" />
                Current
              </span>
              <span className="inline-flex items-center gap-1">
                <RaceCarIcon color="#16A34A" className="w-4 h-3 shrink-0" />
                {prevLegendLabel}
              </span>
              <span className="inline-flex items-center gap-1">
                <RaceCarIcon color="#EAB308" className="w-4 h-3 shrink-0" />
                {avgLegendLabel}
              </span>
            </div>
          </div>

          <div className="space-y-2">
            {milestonePace.milestones.map((m) => {
              const span = Math.max(1, milestonePace.axisMax - milestonePace.axisMin);
              const pctOf = (min: number | null) => {
                if (min === null) return null;
                return Math.max(0, Math.min(100, ((min - milestonePace.axisMin) / span) * 100));
              };
              const curPct = pctOf(m.currentMin);
              const prevPct = pctOf(m.prevMin);
              const avgPct = pctOf(m.avgMin);
              const fillPct = curPct !== null ? curPct : m.progressPct > 0 ? Math.min(100, m.progressPct) : 0;
              const tooltipText = [
                `${m.label} milestone`,
                `Current: ${m.currentLabel || `${m.progressPct}% reached`}`,
                `Prev: ${m.prevLabel || 'Not hit'}`,
                `${avgLegendLabel}: ${m.avgLabel || 'No history'}`,
              ].join(' | ');

              const deltaBadgeCls =
                m.deltaKind === 'faster'
                  ? 'bg-success-soft text-success border-success/35'
                  : m.deltaKind === 'slower'
                  ? 'bg-danger-soft text-danger border-danger/35'
                  : m.deltaKind === 'progress'
                  ? 'bg-warning-soft text-warning border-warning/35'
                  : '';
              const deltaBadgeStyle =
                m.deltaKind === 'even'
                  ? {
                      backgroundColor: 'var(--bg-subtle)',
                      borderColor: 'var(--border-card)',
                      color: 'var(--text-secondary)',
                    }
                  : undefined;

              return (
                <div
                  key={`track-${m.value}`}
                  title={tooltipText}
                  className="grid grid-cols-[54px_1fr_64px] sm:grid-cols-[62px_1fr_72px] items-center gap-2 sm:gap-3"
                >
                  {/* Left milestone pill */}
                  <span
                    style={{
                      backgroundColor: 'var(--accent-soft)',
                      borderColor: 'var(--border-card)',
                      color: 'var(--text-primary)',
                    }}
                    className="px-1.5 py-0.5 rounded-md border text-[11px] font-bold font-mono-num text-center truncate"
                  >
                    {m.label}
                  </span>

                  {/* Horizontal race track */}
                  <div className="relative h-6 flex items-center">
                    <div className="w-full h-1.5 rounded-full bg-subtle ring-1 ring-line-strong overflow-hidden">
                      {fillPct > 0 && (
                        <div
                          className="h-full rounded-full bg-accent transition-all"
                          style={{
                            width: `${fillPct}%`,
                            opacity: curPct !== null ? 0.5 : 0.35,
                          }}
                        />
                      )}
                    </div>

                    {/* Avg car (yellow) + tiny data label */}
                    {avgPct !== null && (
                      <span
                        title={`${avgLegendLabel}: ${m.avgLabel}`}
                        style={{ left: `${avgPct}%` }}
                        className="absolute -translate-x-1/2 -translate-y-1 z-10 drop-shadow-xs flex flex-col items-center"
                      >
                        <RaceCarIcon color="#EAB308" className="w-5 h-3.5" />
                        {m.avgLabel && (
                          <span
                            style={{ color: 'var(--text-muted)' }}
                            className="text-[8px] leading-none font-mono-num font-semibold whitespace-nowrap mt-0.5 pointer-events-none"
                          >
                            {m.avgLabel}
                          </span>
                        )}
                      </span>
                    )}

                    {/* Yesterday car (green) */}
                    {prevPct !== null && (
                      <span
                        title={`Prev: ${m.prevLabel}`}
                        style={{ left: `${prevPct}%` }}
                        className="absolute -translate-x-1/2 -translate-y-1 z-20 drop-shadow-xs"
                      >
                        <RaceCarIcon color="#16A34A" className="w-5 h-3.5" />
                      </span>
                    )}

                    {/* Current car (blue) */}
                    {curPct !== null && (
                      <span
                        title={`Current: ${m.currentLabel}`}
                        style={{ left: `${curPct}%` }}
                        className="absolute -translate-x-1/2 -translate-y-1 z-30 drop-shadow-sm"
                      >
                        <RaceCarIcon color="#2563EB" className="w-5 h-3.5" />
                      </span>
                    )}
                  </div>

                  {/* Right delta / progress pill */}
                  <span
                    style={deltaBadgeStyle}
                    className={`px-1.5 py-0.5 rounded-full border text-[11px] font-bold font-mono-num text-center whitespace-nowrap ${deltaBadgeCls}`}
                  >
                    {m.deltaText}
                  </span>
                </div>
              );
            })}

            {/* Shared horizontal time axis */}
            <div className="grid grid-cols-[54px_1fr_64px] sm:grid-cols-[62px_1fr_72px] gap-2 sm:gap-3 pt-0.5">
              <div />
              <div
                style={{ color: 'var(--text-secondary)' }}
                className="relative h-4 text-[11px] sm:text-[11px] font-medium font-mono-num"
              >
                {milestonePace.axisTicks.map((tk, idx) => {
                  const span = Math.max(1, milestonePace.axisMax - milestonePace.axisMin);
                  const pct = Math.max(0, Math.min(100, ((tk.min - milestonePace.axisMin) / span) * 100));
                  const isFirst = idx === 0;
                  const isLast = idx === milestonePace.axisTicks.length - 1;
                  return (
                    <span
                      key={`tick-${tk.min}`}
                      className={`absolute whitespace-nowrap ${
                        isFirst ? 'translate-x-0' : isLast ? '-translate-x-full' : '-translate-x-1/2'
                      }`}
                      style={{ left: `${pct}%` }}
                    >
                      {tk.label}
                    </span>
                  );
                })}
              </div>
              <div />
            </div>
          </div>
        </div>
      )}
    </section>
  );
};
