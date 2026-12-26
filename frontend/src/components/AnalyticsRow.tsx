import React, { useEffect, useMemo, useState } from 'react';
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
import { computeMilestonePace, formatMilestoneINR, type AvgWindow } from '../utils/milestonePace';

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

const RaceCarIcon: React.FC<{
  idKey: string;
  bodyTop: string;
  bodyBottom: string;
  helmet?: string;
  className?: string;
}> = ({ idKey, bodyTop, bodyBottom, helmet = '#FFFFFF', className = 'w-8 h-[15px]' }) => {
  const gid = `f1-top-${idKey}`;
  return (
    <svg
      viewBox="0 0 40 19"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      className={className}
      aria-hidden="true"
    >
      <defs>
        <linearGradient id={gid} x1="0" y1="0" x2="1" y2="0">
          <stop offset="0%" stopColor={bodyBottom} />
          <stop offset="52%" stopColor={bodyTop} />
          <stop offset="100%" stopColor={bodyBottom} />
        </linearGradient>
      </defs>
      {/* Subtle drop shadow */}
      <ellipse cx="20" cy="10.2" rx="17" ry="6.2" fill="rgba(15,23,42,0.16)" />
      {/* Rear tires */}
      <rect x="6.5" y="1.4" width="6.5" height="3.2" rx="1.1" fill="#0F172A" stroke="rgba(255,255,255,0.22)" strokeWidth="0.45" />
      <rect x="6.5" y="14.4" width="6.5" height="3.2" rx="1.1" fill="#0F172A" stroke="rgba(255,255,255,0.22)" strokeWidth="0.45" />
      {/* Front tires */}
      <rect x="27.2" y="2.0" width="5.8" height="2.7" rx="1.0" fill="#0F172A" stroke="rgba(255,255,255,0.22)" strokeWidth="0.45" />
      <rect x="27.2" y="14.3" width="5.8" height="2.7" rx="1.0" fill="#0F172A" stroke="rgba(255,255,255,0.22)" strokeWidth="0.45" />
      {/* Suspension arms */}
      <path d="M9.8 4.6V14.4M30.1 4.7V14.3" stroke="#1E293B" strokeWidth="1.2" />
      {/* Rear wing */}
      <rect x="2.2" y="3.2" width="4.1" height="12.6" rx="1.0" fill={`url(#${gid})`} stroke="rgba(15,23,42,0.55)" strokeWidth="0.65" />
      <rect x="2.9" y="3.8" width="1.1" height="11.4" rx="0.4" fill="rgba(15,23,42,0.4)" />
      {/* Sculpted sidepods + fuselage + nose cone */}
      <path
        d="M6.2 6.8C8.4 6.2 11.4 4.8 14.8 4.8H20.8C22.4 4.8 24.4 6.9 27.6 7.4L34.8 8.3C35.8 8.5 36.2 9.0 36.2 9.5C36.2 10.0 35.8 10.5 34.8 10.7L27.6 11.6C24.4 12.1 22.4 14.2 20.8 14.2H14.8C11.4 14.2 8.4 12.8 6.2 12.2V6.8Z"
        fill={`url(#${gid})`}
        stroke="rgba(15,23,42,0.55)"
        strokeWidth="0.65"
        strokeLinejoin="round"
      />
      {/* Front wing */}
      <path d="M34.0 3.4H36.6C37.2 3.4 37.6 4.2 37.6 9.5C37.6 14.8 37.2 15.6 36.6 15.6H34.0C34.4 13.4 34.7 11.5 34.7 9.5C34.7 7.5 34.4 5.6 34.0 3.4Z" fill={`url(#${gid})`} stroke="rgba(15,23,42,0.55)" strokeWidth="0.6" />
      {/* Sidepod cooling accents */}
      <path d="M13.5 6.4H20.2M13.5 12.6H20.2" stroke="rgba(15,23,42,0.32)" strokeWidth="0.8" strokeLinecap="round" />
      {/* Cockpit */}
      <ellipse cx="18.6" cy="9.5" rx="3.4" ry="1.85" fill="#0F172A" />
      {/* Driver helmet */}
      <circle cx="19.1" cy="9.5" r="1.25" fill={helmet} stroke="rgba(15,23,42,0.45)" strokeWidth="0.4" />
      {/* Glossy centerline highlight */}
      <path d="M23.5 9.5H33.5" stroke="rgba(255,255,255,0.55)" strokeWidth="0.7" strokeLinecap="round" />
    </svg>
  );
};

const FinishFlagIcon: React.FC<{ className?: string }> = ({ className = 'w-3 h-3' }) => (
  <svg viewBox="0 0 12 12" fill="none" className={className} aria-hidden="true">
    <rect x="1.5" y="1.5" width="1.1" height="9.5" rx="0.5" fill="currentColor" opacity="0.6" />
    <rect x="2.8" y="1.8" width="2.1" height="2" fill="currentColor" opacity="0.85" />
    <rect x="4.9" y="1.8" width="2.1" height="2" fill="currentColor" opacity="0.2" />
    <rect x="7.0" y="1.8" width="2.1" height="2" fill="currentColor" opacity="0.85" />
    <rect x="2.8" y="3.8" width="2.1" height="2" fill="currentColor" opacity="0.2" />
    <rect x="4.9" y="3.8" width="2.1" height="2" fill="currentColor" opacity="0.85" />
    <rect x="7.0" y="3.8" width="2.1" height="2" fill="currentColor" opacity="0.2" />
    <rect x="2.8" y="5.8" width="2.1" height="2" fill="currentColor" opacity="0.85" />
    <rect x="4.9" y="5.8" width="2.1" height="2" fill="currentColor" opacity="0.2" />
    <rect x="7.0" y="5.8" width="2.1" height="2" fill="currentColor" opacity="0.85" />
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

  const [showBestDay, setShowBestDay] = useState<boolean>(false);
  const [replayPlaying, setReplayPlaying] = useState<boolean>(false);
  const [replayHour, setReplayHour] = useState<number | null>(null);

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
  const bestDayCurveByHour = useMemo<number[] | null>(() => {
    const src = historyOrders.length > 0 ? historyOrders : [...orders, ...previousOrders];
    if (src.length === 0) return null;
    const byDay = new Map<string, number[]>();
    const totals = new Map<string, number>();
    for (const o of src) {
      if (!o.order_date) continue;
      const ms = new Date(o.order_date).getTime();
      if (!Number.isFinite(ms)) continue;
      const v = getVal(o);
      if (!Number.isFinite(v) || v <= 0) continue;
      const ist = new Date(ms + 5.5 * 3600 * 1000);
      const key = ist.toISOString().slice(0, 10);
      const h = ist.getUTCHours();
      let arr = byDay.get(key);
      if (!arr) {
        arr = new Array<number>(24).fill(0);
        byDay.set(key, arr);
      }
      arr[h] += v;
      totals.set(key, (totals.get(key) || 0) + v);
    }
    let bestKey = '';
    let bestTot = 0;
    for (const [k, tot] of totals.entries()) {
      if (tot > bestTot) {
        bestTot = tot;
        bestKey = k;
      }
    }
    if (!bestKey || bestTot <= 0) return null;
    const raw = byDay.get(bestKey)!;
    const cum: number[] = [];
    let run = 0;
    for (let h = 0; h < 24; h++) {
      run += raw[h];
      cum.push(run);
    }
    return cum;
  }, [historyOrders, orders, previousOrders, getVal]);

  const replayMaxHour = useMemo(() => {
    if (datePreset === 'today') return new Date(Date.now() + 5.5 * 3600 * 1000).getUTCHours();
    return 23;
  }, [datePreset]);

  const channelReplayData = useMemo(() => {
    const chHours = {
      flex: new Array<number>(24).fill(0),
      df: new Array<number>(24).fill(0),
      flipkart: new Array<number>(24).fill(0),
      fc: new Array<number>(24).fill(0),
    };
    for (const o of orders) {
      if (!o.order_date) continue;
      const ms = new Date(o.order_date).getTime();
      if (!Number.isFinite(ms)) continue;
      const v = getVal(o);
      if (!Number.isFinite(v) || v <= 0) continue;
      const h = new Date(ms + 5.5 * 3600 * 1000).getUTCHours();
      const ch = String(o.channel_name || '').toLowerCase();
      if (ch.includes('flex')) chHours.flex[h] += v;
      else if (ch.includes('df') || ch.includes('direct')) chHours.df[h] += v;
      else if (ch.includes('flipkart') || ch === 'fk') chHours.flipkart[h] += v;
      else if (ch.includes('firstcry') || ch === 'fc') chHours.fc[h] += v;
    }
    const maxH = replayHour === null ? replayMaxHour : Math.min(replayHour, replayMaxHour);
    const out = [];
    let rFlex = 0, rDf = 0, rFk = 0, rFc = 0;
    for (let h = 0; h <= maxH; h++) {
      rFlex += chHours.flex[h];
      rDf += chHours.df[h];
      rFk += chHours.flipkart[h];
      rFc += chHours.fc[h];
      const ampm = h >= 12 ? 'PM' : 'AM';
      const h12 = h % 12 === 0 ? 12 : h % 12;
      out.push({
        label: `${h12} ${ampm}`,
        flex: rFlex,
        df: rDf,
        flipkart: rFk,
        fc: rFc,
        total: rFlex + rDf + rFk + rFc,
      });
    }
    return out;
  }, [orders, getVal, replayHour, replayMaxHour]);

  useEffect(() => {
    if (!replayPlaying) return;
    const t = window.setInterval(() => {
      setReplayHour((prev) => {
        const next = (prev === null ? 0 : prev + 1);
        if (next >= replayMaxHour) {
          setReplayPlaying(false);
          return replayMaxHour;
        }
        return next;
      });
    }, 250);
    return () => window.clearInterval(t);
  }, [replayPlaying, replayMaxHour]);

  const onPaceToday = useMemo(() => {
    if (datePreset !== 'today' || milestonePace.avgDaysUsed <= 0) return null;
    const nowIstHour = new Date(Date.now() + 5.5 * 3600 * 1000).getUTCHours();
    const expectedNow = milestonePace.avgCurveByHour[nowIstHour] || 0;
    if (expectedNow <= 0 || milestonePace.avgTotal <= 0 || totalMetric <= 0) return null;
    return totalMetric * (milestonePace.avgTotal / Math.max(1, expectedNow));
  }, [datePreset, milestonePace, totalMetric]);

  const equityChartRows = useMemo(() => {
    if (isMultiDayEquity || !showBestDay || !bestDayCurveByHour) return equityData;
    return equityData.map((row, idx) => ({
      ...row,
      bestDayValue: bestDayCurveByHour[idx] ?? null,
    }));
  }, [equityData, isMultiDayEquity, showBestDay, bestDayCurveByHour]);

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
              {!isMultiDayEquity && bestDayCurveByHour && (
                <button
                  type="button"
                  onClick={() => setShowBestDay((v) => !v)}
                  className={`px-2 py-0.5 rounded-full text-[10.5px] font-semibold border cursor-pointer ${
                    showBestDay
                      ? 'bg-warning-soft text-warning border-warning/40'
                      : 'bg-subtle text-fg-2 border-line hover:text-fg'
                  }`}
                  title="Toggle faint dashed Best-Ever Day cumulative curve"
                >
                  Best Day {showBestDay ? 'ON' : 'OFF'}
                </button>
              )}
              {!isMultiDayEquity && (
                <div className="inline-flex items-center gap-1">
                  <button
                    type="button"
                    onClick={() => {
                      if (replayPlaying) {
                        setReplayPlaying(false);
                      } else {
                        if (replayHour === null || replayHour >= replayMaxHour) setReplayHour(0);
                        setReplayPlaying(true);
                      }
                    }}
                    className={`px-2 py-0.5 rounded-full text-[10.5px] font-semibold border cursor-pointer ${
                      replayPlaying || replayHour !== null
                        ? 'bg-accent-soft text-accent-text border-accent/40'
                        : 'bg-subtle text-fg-2 border-line hover:text-fg'
                    }`}
                    title="Replay overlapping cumulative equity curves for all channels"
                  >
                    {replayPlaying ? 'Pause' : 'Replay'}
                  </button>
                  {replayHour !== null && (
                    <button
                      type="button"
                      onClick={() => {
                        setReplayPlaying(false);
                        setReplayHour(null);
                      }}
                      className="px-1.5 py-0.5 rounded-full text-[10px] font-semibold border border-line bg-subtle text-fg-muted hover:text-fg cursor-pointer"
                      title="Reset replay"
                    >
                      {`${replayHour % 12 === 0 ? 12 : replayHour % 12}${replayHour >= 12 ? 'P' : 'A'} ×`}
                    </button>
                  )}
                </div>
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
            <AreaChart data={equityChartRows} margin={{ top: 24, right: 26, left: -6, bottom: 0 }}>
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
              {!isMultiDayEquity && showBestDay && bestDayCurveByHour && (
                <Line
                  type="monotone"
                  dataKey="bestDayValue"
                  name="Best Day"
                  stroke="#F59E0B"
                  strokeWidth={1.75}
                  strokeDasharray="4 4"
                  dot={false}
                  isAnimationActive={false}
                />
              )}
            </AreaChart>
          </ResponsiveContainer>
        )}
      </div>

      {chartMode === 'equity' && !isMultiDayEquity && replayHour !== null && (
        <div className="mt-3 pt-3 border-t border-line space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
            <span className="font-bold text-fg uppercase tracking-wide">
              Channel Equity Replay · {replayHour % 12 === 0 ? 12 : replayHour % 12}:00 {replayHour >= 12 ? 'PM' : 'AM'}
            </span>
            <div className="flex flex-wrap items-center gap-2.5 text-[10.5px] font-semibold">
              <span style={{ color: '#2563EB' }}>● Flex</span>
              <span style={{ color: '#D97706' }}>● DF</span>
              <span style={{ color: '#CA8A04' }}>● Flipkart</span>
              <span style={{ color: '#DB2777' }}>● FirstCry</span>
              <span style={{ color: 'var(--text-primary)' }}>● Total</span>
            </div>
          </div>
          <div className="h-[190px] w-full">
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={channelReplayData} margin={{ top: 10, right: 18, left: -6, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--border-card)" opacity={0.45} />
                <XAxis dataKey="label" tick={{ fontSize: 10, fill: 'var(--text-secondary)' }} />
                <YAxis
                  tick={{ fontSize: 10, fill: 'var(--text-secondary)' }}
                  tickFormatter={(v: number) => fmtCompactInr(v)}
                />
                <Tooltip formatter={(val: unknown) => fmtCompactInr(Number(val) || 0)} />
                <Line type="monotone" dataKey="flex" name="Flex" stroke="#2563EB" strokeWidth={2} dot={false} isAnimationActive={false} />
                <Line type="monotone" dataKey="df" name="DF" stroke="#D97706" strokeWidth={2} dot={false} isAnimationActive={false} />
                <Line type="monotone" dataKey="flipkart" name="Flipkart" stroke="#CA8A04" strokeWidth={2} dot={false} isAnimationActive={false} />
                <Line type="monotone" dataKey="fc" name="FirstCry" stroke="#DB2777" strokeWidth={2} dot={false} isAnimationActive={false} />
                <Line type="monotone" dataKey="total" name="Total" stroke="var(--text-primary)" strokeWidth={2.5} strokeDasharray="4 2" dot={false} isAnimationActive={false} />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        </div>
      )}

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
              {onPaceToday !== null && (
                <span className="px-2 py-0.5 rounded-full text-[10.5px] font-bold font-mono-num bg-info-soft text-info border border-info/30">
                  On pace for {formatMilestoneINR(onPaceToday)} today
                </span>
              )}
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
              <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full border" style={{ backgroundColor: 'var(--bg-subtle)', borderColor: 'var(--border-card)' }}>
                <RaceCarIcon idKey="leg-cur" bodyTop="#60A5FA" bodyBottom="#1D4ED8" className="w-5 h-3 shrink-0" />
                <span className="font-semibold" style={{ color: 'var(--text-primary)' }}>Current</span>
              </span>
              <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full border" style={{ backgroundColor: 'var(--bg-subtle)', borderColor: 'var(--border-card)' }}>
                <RaceCarIcon idKey="leg-prev" bodyTop="#4ADE80" bodyBottom="#15803D" className="w-5 h-3 shrink-0" />
                <span>{prevLegendLabel}</span>
              </span>
              <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full border" style={{ backgroundColor: 'var(--bg-subtle)', borderColor: 'var(--border-card)' }}>
                <RaceCarIcon idKey="leg-avg" bodyTop="#FDE047" bodyBottom="#CA8A04" className="w-5 h-3 shrink-0" />
                <span>{avgLegendLabel}</span>
              </span>
            </div>
          </div>

          <div className="space-y-3">
            {(() => {
              const PACE_ANCHOR = 60;
              const MAX_DELTA_MIN = 180;
              const hitRows = milestonePace.milestones.filter((m) => m.currentMin !== null || m.prevMin !== null);
              const lastHitIdx = milestonePace.milestones.reduce(
                (acc, m, i) => (m.currentMin !== null || m.prevMin !== null ? i : acc),
                -1
              );

              return milestonePace.milestones.map((m, rowIdx) => {
                const isGoalBar = m.currentMin === null && m.prevMin === null;
                const hasAvg = m.avgMin !== null;

                const relPct = (min: number | null) => {
                  if (min === null) return null;
                  if (hasAvg && m.avgMin !== null) {
                    const deltaAheadMin = m.avgMin - min; // positive = FASTER (ahead = right of Avg line)
                    const offset = (deltaAheadMin / MAX_DELTA_MIN) * 40;
                    return Math.max(11, Math.min(89, PACE_ANCHOR + offset));
                  }
                  // Fallback when no avg history exists
                  if (m.prevMin !== null && m.currentMin !== null) {
                    const deltaAheadMin = m.prevMin - min;
                    return Math.max(11, Math.min(89, PACE_ANCHOR + (deltaAheadMin / MAX_DELTA_MIN) * 40));
                  }
                  return PACE_ANCHOR;
                };

                const avgPct = hasAvg ? PACE_ANCHOR : null;
                const prevPct = relPct(m.prevMin);
                const curPct = relPct(m.currentMin);
                const goalFillPct = m.progressPct > 0 ? Math.max(2, Math.min(100, m.progressPct)) : 0;

                const tooltipText = [
                  `${m.label} milestone`,
                  `Current: ${m.currentLabel || `${m.progressPct}% reached`}`,
                  `Prev: ${m.prevLabel || 'Not hit'}`,
                  `${avgLegendLabel}: ${m.avgLabel || 'No history'}`,
                ].join(' | ');

                const badgeStyle: React.CSSProperties =
                  m.deltaKind === 'faster'
                    ? {
                        backgroundColor: 'var(--success-soft, rgba(16,185,129,0.16))',
                        color: 'var(--success, #34d399)',
                        borderColor: 'color-mix(in srgb, var(--success, #34d399) 35%, transparent)',
                      }
                    : m.deltaKind === 'slower'
                    ? {
                        backgroundColor: 'var(--danger-soft, rgba(244,63,94,0.16))',
                        color: 'var(--danger, #fb7185)',
                        borderColor: 'color-mix(in srgb, var(--danger, #fb7185) 35%, transparent)',
                      }
                    : m.deltaKind === 'progress'
                    ? {
                        backgroundColor: 'var(--warning-soft, rgba(245,158,11,0.18))',
                        color: 'var(--warning, #fbbf24)',
                        borderColor: 'color-mix(in srgb, var(--warning, #fbbf24) 38%, transparent)',
                      }
                    : {
                        backgroundColor: 'var(--bg-subtle)',
                        color: 'var(--text-secondary)',
                        borderColor: 'var(--border-card)',
                      };

                const showAxisAfter = hitRows.length > 0 && rowIdx === lastHitIdx;

                return (
                  <React.Fragment key={`track-${m.value}`}>
                    {isGoalBar ? (
                      /* Next unreached milestone: crisp single-lane progress bar toward checkered flag */
                      <div
                        title={tooltipText}
                        className="grid grid-cols-[54px_1fr_68px] sm:grid-cols-[62px_1fr_76px] items-center gap-2 sm:gap-3 pt-1"
                      >
                        <span
                          style={{ color: 'var(--text-primary)' }}
                          className="text-xs sm:text-[13px] font-bold font-mono-num text-left truncate"
                        >
                          {m.label}
                        </span>

                        <div
                          className="relative h-8 rounded-lg border flex items-center px-2 overflow-hidden"
                          style={{
                            backgroundColor: 'var(--bg-subtle)',
                            borderColor: 'var(--border-card)',
                          }}
                        >
                          <div
                            className="relative w-full h-3 rounded-full overflow-hidden"
                            style={{ backgroundColor: 'color-mix(in srgb, var(--text-muted) 14%, transparent)' }}
                          >
                            {goalFillPct > 0 && (
                              <div
                                className="h-full rounded-full transition-all"
                                style={{
                                  width: `${Math.max(4, Math.min(92, goalFillPct * 0.92))}%`,
                                  background: 'linear-gradient(90deg, rgba(96,165,250,0.45) 0%, #3B82F6 100%)',
                                }}
                              />
                            )}
                          </div>
                          {goalFillPct > 0 && (
                            <span
                              style={{ left: `${Math.max(10, Math.min(82, goalFillPct * 0.9))}%` }}
                              className="absolute top-1/2 -translate-x-1/2 -translate-y-1/2 z-10 pointer-events-none"
                            >
                              <RaceCarIcon
                                idKey={`goal-${m.value}`}
                                bodyTop="#60A5FA"
                                bodyBottom="#1D4ED8"
                                helmet="#DBEAFE"
                                className="w-8 h-[15px] drop-shadow-xs"
                              />
                            </span>
                          )}
                          <span
                            className="absolute right-1.5 top-1/2 -translate-y-1/2 pointer-events-none"
                            style={{ color: 'var(--text-primary)', opacity: 0.85 }}
                          >
                            <FinishFlagIcon className="w-3.5 h-3.5" />
                          </span>
                        </div>

                        <span
                          style={badgeStyle}
                          className="px-2 py-0.5 rounded-full border text-[11px] font-bold font-mono-num text-center whitespace-nowrap"
                        >
                          {m.deltaText}
                        </span>
                      </div>
                    ) : (
                      /* Option A: 3-Lane Pace Track (zero overlap; Yellow locked on golden Avg Finish Line) */
                      <div
                        title={tooltipText}
                        className={`grid grid-cols-[54px_1fr_68px] sm:grid-cols-[62px_1fr_76px] items-center gap-2 sm:gap-3 ${
                          hasAvg && m.avgLabel ? 'pt-3.5' : ''
                        }`}
                      >
                        <span
                          style={{ color: 'var(--text-primary)' }}
                          className="text-xs sm:text-[13px] font-bold font-mono-num text-left truncate"
                        >
                          {m.label}
                        </span>

                        <div
                          className="relative h-[66px] rounded-xl border overflow-visible"
                          style={{
                            backgroundColor: 'var(--bg-subtle)',
                            borderColor: 'var(--border-card)',
                          }}
                        >
                          {/* Subtle 3-lane horizontal dashed separators */}
                          <div
                            className="absolute inset-x-2 border-t border-dashed pointer-events-none"
                            style={{ top: '33.3%', borderColor: 'var(--text-muted)', opacity: 0.25 }}
                          />
                          <div
                            className="absolute inset-x-2 border-t border-dashed pointer-events-none"
                            style={{ top: '66.6%', borderColor: 'var(--text-muted)', opacity: 0.25 }}
                          />

                          {/* Bold vertical golden dashed Avg Finish Line */}
                          {avgPct !== null && (
                            <>
                              <div
                                className="absolute top-0 bottom-0 border-l-2 border-dashed pointer-events-none z-0"
                                style={{ left: `${avgPct}%`, borderColor: 'rgba(202,138,4,0.68)' }}
                              />
                              {m.avgLabel && (
                                <span
                                  style={{
                                    left: `${avgPct}%`,
                                    backgroundColor: 'var(--warning-soft, rgba(254,243,199,0.95))',
                                    color: 'var(--warning, #92400E)',
                                    borderColor: 'rgba(202,138,4,0.48)',
                                  }}
                                  className="absolute -top-3.5 -translate-x-1/2 px-1.5 py-0.5 rounded-full border text-[9px] leading-none font-mono-num font-bold whitespace-nowrap shadow-2xs z-20 pointer-events-none"
                                >
                                  {m.avgLabel}
                                </span>
                              )}
                            </>
                          )}

                          {/* Soft rose/emerald gap connector on Lane 3 (Blue vs Avg Finish Line) */}
                          {curPct !== null && avgPct !== null && Math.abs(curPct - avgPct) > 0.5 && (
                            <div
                              className="absolute h-2 rounded-full pointer-events-none z-0"
                              style={{
                                top: '83.3%',
                                transform: 'translateY(-50%)',
                                left: `${Math.min(curPct, avgPct)}%`,
                                width: `${Math.abs(curPct - avgPct)}%`,
                                background:
                                  curPct >= avgPct
                                    ? 'linear-gradient(90deg, rgba(34,197,94,0.12), rgba(34,197,94,0.42))'
                                    : 'linear-gradient(90deg, rgba(244,63,94,0.42), rgba(244,63,94,0.12))',
                              }}
                            />
                          )}

                          {/* Lane 1 (top): Yellow 7d Avg Pace Car */}
                          {avgPct !== null && (
                            <span
                              title={`${avgLegendLabel}: ${m.avgLabel}`}
                              style={{ left: `${avgPct}%`, top: '16.7%' }}
                              className="absolute -translate-x-1/2 -translate-y-1/2 z-10 pointer-events-auto"
                            >
                              <RaceCarIcon
                                idKey={`avg-${m.value}`}
                                bodyTop="#FDE047"
                                bodyBottom="#CA8A04"
                                helmet="#FEF9C3"
                                className="w-8 h-[15px] drop-shadow-xs"
                              />
                            </span>
                          )}

                          {/* Lane 2 (middle): Green Yesterday Car + time label */}
                          {prevPct !== null && (
                            <span
                              title={`Prev: ${m.prevLabel}`}
                              style={{ left: `${prevPct}%`, top: '50%' }}
                              className="absolute -translate-x-1/2 -translate-y-1/2 z-20 pointer-events-auto"
                            >
                              <span className="relative inline-flex items-center">
                                <RaceCarIcon
                                  idKey={`prev-${m.value}`}
                                  bodyTop="#4ADE80"
                                  bodyBottom="#15803D"
                                  helmet="#DCFCE7"
                                  className="w-8 h-[15px] drop-shadow-xs"
                                />
                                {m.prevLabel && (
                                  <span
                                    style={{
                                      backgroundColor: 'var(--success-soft, rgba(220,252,231,0.92))',
                                      color: 'var(--success, #166534)',
                                      borderColor: 'color-mix(in srgb, var(--success, #16A34A) 35%, transparent)',
                                    }}
                                    className={`absolute ${
                                      prevPct > 72 ? 'right-full mr-1' : 'left-full ml-1'
                                    } px-1 py-0.5 rounded border text-[8px] leading-none font-mono-num font-bold whitespace-nowrap pointer-events-none`}
                                  >
                                    {m.prevLabel}
                                  </span>
                                )}
                              </span>
                            </span>
                          )}

                          {/* Lane 3 (bottom): Blue Current Car + time label */}
                          {curPct !== null && (
                            <span
                              title={`Current: ${m.currentLabel}`}
                              style={{ left: `${curPct}%`, top: '83.3%' }}
                              className="absolute -translate-x-1/2 -translate-y-1/2 z-30 pointer-events-auto"
                            >
                              <span className="relative inline-flex items-center">
                                <RaceCarIcon
                                  idKey={`cur-${m.value}`}
                                  bodyTop="#60A5FA"
                                  bodyBottom="#1D4ED8"
                                  helmet="#DBEAFE"
                                  className="w-8 h-[15px] drop-shadow-sm"
                                />
                                {m.currentLabel && (
                                  <span
                                    style={{
                                      backgroundColor: 'rgba(219,234,254,0.95)',
                                      color: '#1D4ED8',
                                      borderColor: 'rgba(37,99,235,0.35)',
                                    }}
                                    className={`absolute ${
                                      curPct > 72 ? 'right-full mr-1' : 'left-full ml-1'
                                    } px-1 py-0.5 rounded border text-[8px] leading-none font-mono-num font-bold whitespace-nowrap pointer-events-none`}
                                  >
                                    {m.currentLabel}
                                  </span>
                                )}
                              </span>
                            </span>
                          )}
                        </div>

                        <span
                          style={badgeStyle}
                          className="px-2 py-0.5 rounded-full border text-[11px] font-bold font-mono-num text-center whitespace-nowrap"
                        >
                          {m.deltaText}
                        </span>
                      </div>
                    )}

                    {showAxisAfter && (
                      <div className="grid grid-cols-[54px_1fr_68px] sm:grid-cols-[62px_1fr_76px] gap-2 sm:gap-3 -mt-1.5 pb-0.5">
                        <div />
                        <div className="relative h-4 text-[9.5px] font-semibold tracking-wide">
                          <span className="absolute left-1 whitespace-nowrap" style={{ color: 'var(--text-muted)' }}>
                            ← Behind Avg
                          </span>
                          <span
                            className="absolute -translate-x-1/2 whitespace-nowrap font-bold"
                            style={{ left: '60%', color: 'var(--warning, #B45309)' }}
                          >
                            Avg Finish Line
                          </span>
                          <span className="absolute right-1 whitespace-nowrap" style={{ color: 'var(--text-muted)' }}>
                            Ahead →
                          </span>
                        </div>
                        <div />
                      </div>
                    )}
                  </React.Fragment>
                );
              });
            })()}
          </div>
        </div>
      )}
    </section>
  );
};
