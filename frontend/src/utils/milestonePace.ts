import type { DateRangePreset, OmsOrder } from '../types';

export type AvgWindow = 7 | 14;

export interface MilestoneCrossing {
  value: number;
  label: string;
  currentMin: number | null;
  currentLabel: string | null;
  prevMin: number | null;
  prevLabel: string | null;
  avgMin: number | null;
  avgLabel: string | null;
  deltaMin: number | null; // positive = faster than avg (or prev fallback)
  progressPct: number; // 0-100
  deltaText: string;
  deltaKind: 'faster' | 'slower' | 'even' | 'progress';
}

export interface MilestonePaceResult {
  isMultiDay: boolean;
  periodDays: number;
  axisMin: number;
  axisMax: number;
  axisTicks: { min: number; label: string }[];
  milestones: MilestoneCrossing[];
  avgCurveByHour: number[]; // length 24 for 1-day views
  avgCurveByDay: number[]; // length periodDays for multi-day views
  avgDaysUsed: number;
  currentTotal: number;
  prevTotal: number;
  avgTotal: number;
}

const IST_OFFSET_MS = 5.5 * 3600 * 1000;
const DAY_MS = 86400 * 1000;

const NICE_MILESTONES_INR = [
  1000, 2000, 2500, 5000, 7500,
  10000, 15000, 20000, 25000, 30000, 40000, 50000, 75000,
  100000, 150000, 200000, 250000, 300000, 400000, 500000, 750000,
  1000000, 1500000, 2000000, 2500000, 3000000, 4000000, 5000000, 7500000,
  10000000, 15000000, 20000000, 30000000, 50000000,
];

export function formatMilestoneINR(v: number): string {
  const abs = Math.abs(v);
  if (abs >= 10000000) {
    const cr = abs / 10000000;
    return `₹${Number.isInteger(cr) ? cr : cr.toFixed(1)}Cr`;
  }
  if (abs >= 100000) {
    const l = abs / 100000;
    return `₹${Number.isInteger(l) ? l : l.toFixed(1)}L`;
  }
  if (abs >= 1000) {
    const k = abs / 1000;
    return `₹${Number.isInteger(k) ? k : k.toFixed(1)}K`;
  }
  return `₹${Math.round(abs)}`;
}

export function formatTimeMinutes(min: number, isMultiDay: boolean): string {
  const clamped = Math.max(0, Math.round(min));
  const dayIdx = Math.floor(clamped / 1440);
  const inDay = clamped % 1440;
  const h24 = Math.floor(inDay / 60);
  const m = inDay % 60;
  const ampm = h24 >= 12 ? 'PM' : 'AM';
  const h12 = h24 % 12 === 0 ? 12 : h24 % 12;
  const timeStr = `${h12}:${String(m).padStart(2, '0')} ${ampm}`;
  if (!isMultiDay) return timeStr;
  return `Day ${dayIdx + 1} • ${timeStr}`;
}

export function formatDeltaMinutes(deltaMin: number): string {
  const abs = Math.abs(Math.round(deltaMin));
  if (abs === 0) return 'On pace';
  const sign = deltaMin > 0 ? '+' : '-';
  if (abs >= 1440) {
    const d = Math.floor(abs / 1440);
    const h = Math.round((abs % 1440) / 60);
    return h > 0 ? `${sign}${d}d ${h}h` : `${sign}${d}d`;
  }
  if (abs >= 60) {
    const h = Math.floor(abs / 60);
    const m = abs % 60;
    return m > 0 ? `${sign}${h}h ${m}m` : `${sign}${h}h`;
  }
  return `${sign}${abs}m`;
}

function getIstDayStartMs(ms: number): number {
  return Math.floor((ms + IST_OFFSET_MS) / DAY_MS) * DAY_MS;
}

function getIstDateKey(ms: number): string {
  return new Date(ms + IST_OFFSET_MS).toISOString().slice(0, 10);
}

function getIstMinuteOfDay(ms: number): number {
  const d = new Date(ms + IST_OFFSET_MS);
  return d.getUTCHours() * 60 + d.getUTCMinutes();
}

function pickNiceMilestones(maxVal: number): number[] {
  if (!Number.isFinite(maxVal) || maxVal <= 0) return [];
  const cap = maxVal * 1.08;
  const floor = maxVal * 0.12;
  const eligible = NICE_MILESTONES_INR.filter((m) => m <= cap && m >= floor);
  if (eligible.length === 0) {
    const smaller = NICE_MILESTONES_INR.filter((m) => m <= cap);
    if (smaller.length > 0) return smaller.slice(-4);
    // Ultra low volume fallback: clean quartiles rounded to 100
    const step = Math.max(100, Math.ceil(maxVal / 4 / 100) * 100);
    return [step, step * 2, step * 3, step * 4].filter((v) => v <= maxVal * 1.25);
  }
  if (eligible.length <= 5) return eligible;

  // Pick 4 evenly spaced nice numbers prioritizing the upper end up to maxVal
  const desired = 4;
  const picked: number[] = [];
  for (let i = 0; i < desired; i++) {
    const idx = Math.round((i * (eligible.length - 1)) / (desired - 1));
    picked.push(eligible[idx]);
  }
  return Array.from(new Set(picked)).sort((a, b) => a - b);
}

function findCrossingMinuteFromEvents(
  events: { min: number; val: number }[],
  target: number
): number | null {
  if (target <= 0 || events.length === 0) return null;
  let running = 0;
  for (const ev of events) {
    running += ev.val;
    if (running >= target) return ev.min;
  }
  return null;
}

function findCrossingMinuteFromCurve(
  cumPoints: number[],
  stepMinutes: number,
  target: number
): number | null {
  if (target <= 0 || cumPoints.length === 0) return null;
  for (let i = 0; i < cumPoints.length; i++) {
    const cur = cumPoints[i];
    if (cur >= target) {
      const prev = i === 0 ? 0 : cumPoints[i - 1];
      const startMin = i * stepMinutes;
      const frac = cur > prev ? (target - prev) / (cur - prev) : 1;
      return Math.max(0, startMin + Math.max(0, Math.min(1, frac)) * stepMinutes);
    }
  }
  return null;
}

export function computeMilestonePace(params: {
  orders: OmsOrder[];
  previousOrders: OmsOrder[];
  historyOrders: OmsOrder[];
  datePreset: DateRangePreset;
  avgWindow: AvgWindow;
  getValue: (o: OmsOrder) => number;
  nowMs?: number;
}): MilestonePaceResult {
  const {
    orders,
    previousOrders,
    historyOrders,
    datePreset,
    avgWindow,
    getValue,
    nowMs = Date.now(),
  } = params;

  const isMultiDay =
    datePreset === '7d' ||
    datePreset === '15d' ||
    datePreset === '30d' ||
    datePreset === 'all' ||
    datePreset === 'custom';

  const periodDays =
    datePreset === '7d'
      ? 7
      : datePreset === '15d'
      ? 15
      : datePreset === '30d'
      ? 30
      : 1;

  const todayIstStartMs = getIstDayStartMs(nowMs);
  const currentPeriodEndDayMs =
    datePreset === 'yesterday' ? todayIstStartMs - DAY_MS : todayIstStartMs;
  const currentPeriodStartDayMs =
    isMultiDay && periodDays > 1
      ? currentPeriodEndDayMs - (periodDays - 1) * DAY_MS
      : currentPeriodEndDayMs;

  // Build sorted event lists for Current & Previous periods
  const toEvents = (list: OmsOrder[], periodStartMs: number): { min: number; val: number }[] => {
    const out: { min: number; val: number }[] = [];
    for (const o of list) {
      if (!o.order_date) continue;
      const dt = new Date(o.order_date);
      if (Number.isNaN(dt.getTime())) continue;
      const v = getValue(o);
      if (!Number.isFinite(v) || v <= 0) continue;
      if (!isMultiDay) {
        out.push({ min: getIstMinuteOfDay(dt.getTime()), val: v });
      } else {
        const dayMs = getIstDayStartMs(dt.getTime());
        const dayIdx = Math.max(0, Math.round((dayMs - periodStartMs) / DAY_MS));
        const inDay = getIstMinuteOfDay(dt.getTime());
        out.push({ min: dayIdx * 1440 + inDay, val: v });
      }
    }
    out.sort((a, b) => a.min - b.min);
    return out;
  };

  // For 'all' or 'custom', derive actual start/end from orders
  let effectiveStartDayMs = currentPeriodStartDayMs;
  let effectivePeriodDays = periodDays;
  if (isMultiDay && (datePreset === 'all' || datePreset === 'custom')) {
    const dayTimes = orders
      .map((o) => (o.order_date ? new Date(o.order_date).getTime() : NaN))
      .filter((t) => Number.isFinite(t));
    if (dayTimes.length > 0) {
      const minD = getIstDayStartMs(Math.min(...dayTimes));
      const maxD = getIstDayStartMs(Math.max(...dayTimes));
      effectiveStartDayMs = minD;
      effectivePeriodDays = Math.max(1, Math.round((maxD - minD) / DAY_MS) + 1);
    }
  }

  const prevStartDayMs = isMultiDay
    ? effectiveStartDayMs - effectivePeriodDays * DAY_MS
    : currentPeriodEndDayMs - DAY_MS;

  const currentEvents = toEvents(orders, effectiveStartDayMs);
  const prevEvents = toEvents(previousOrders, prevStartDayMs);

  const currentTotal = currentEvents.reduce((s, e) => s + e.val, 0);
  const prevTotal = prevEvents.reduce((s, e) => s + e.val, 0);

  // Build rolling 7d / 14d Avg curves from historyOrders
  const avgCurveByHour = new Array<number>(24).fill(0);
  const avgCurveByDay = new Array<number>(Math.max(1, effectivePeriodDays)).fill(0);
  let avgDaysUsed = 0;
  let avgTotal = 0;

  // Group historyOrders by IST day -> hourly buckets
  const byDayHourly = new Map<string, number[]>();
  const byDayTotal = new Map<string, number>();
  for (const o of historyOrders) {
    if (!o.order_date) continue;
    const dt = new Date(o.order_date);
    if (Number.isNaN(dt.getTime())) continue;
    const v = getValue(o);
    if (!Number.isFinite(v) || v <= 0) continue;
    const key = getIstDateKey(dt.getTime());
    const h = Math.floor(getIstMinuteOfDay(dt.getTime()) / 60);
    let arr = byDayHourly.get(key);
    if (!arr) {
      arr = new Array<number>(24).fill(0);
      byDayHourly.set(key, arr);
    }
    if (h >= 0 && h < 24) arr[h] += v;
    byDayTotal.set(key, (byDayTotal.get(key) || 0) + v);
  }

  if (!isMultiDay) {
    // Average last N days strictly prior to the current period day
    const dayKeys: string[] = [];
    for (let d = 1; d <= avgWindow; d++) {
      const key = getIstDateKey(currentPeriodEndDayMs - IST_OFFSET_MS - d * DAY_MS);
      if (byDayHourly.has(key)) dayKeys.push(key);
    }
    avgDaysUsed = dayKeys.length;
    if (avgDaysUsed > 0) {
      let running = 0;
      for (let h = 0; h < 24; h++) {
        let sumH = 0;
        for (const k of dayKeys) {
          sumH += byDayHourly.get(k)?.[h] || 0;
        }
        running += sumH / avgDaysUsed;
        avgCurveByHour[h] = running;
      }
      avgTotal = avgCurveByHour[23];
    }
  } else {
    // For multi-day views, compute avg daily run rate over the last avgWindow days before today
    // (or across available historical days), then construct the cumulative curve across effectivePeriodDays.
    const refEndMs = effectiveStartDayMs - IST_OFFSET_MS;
    const priorDayTotals: number[] = [];
    for (let d = 1; d <= avgWindow; d++) {
      const key = getIstDateKey(refEndMs - d * DAY_MS);
      const val = byDayTotal.get(key);
      if (val !== undefined && val > 0) priorDayTotals.push(val);
    }
    // Fallback if no days strictly prior to start: use active days in historyOrders
    if (priorDayTotals.length === 0) {
      const allVals = Array.from(byDayTotal.values()).filter((v) => v > 0);
      priorDayTotals.push(...allVals.slice(-avgWindow));
    }
    avgDaysUsed = priorDayTotals.length;
    if (avgDaysUsed > 0) {
      const avgDaily = priorDayTotals.reduce((s, v) => s + v, 0) / avgDaysUsed;
      for (let i = 0; i < effectivePeriodDays; i++) {
        avgCurveByDay[i] = avgDaily * (i + 1);
      }
      avgTotal = avgCurveByDay[effectivePeriodDays - 1];
    }
  }

  const maxVal = Math.max(currentTotal, prevTotal, avgTotal);
  const milestoneValues = pickNiceMilestones(maxVal);

  const milestones: MilestoneCrossing[] = milestoneValues.map((target) => {
    const currentMin = findCrossingMinuteFromEvents(currentEvents, target);
    const prevMin = findCrossingMinuteFromEvents(prevEvents, target);
    const avgMin = isMultiDay
      ? avgDaysUsed > 0
        ? findCrossingMinuteFromCurve(avgCurveByDay, 1440, target)
        : null
      : avgDaysUsed > 0
      ? findCrossingMinuteFromCurve(avgCurveByHour, 60, target)
      : null;

    const progressPct = Math.min(
      100,
      Math.max(0, Math.round((currentTotal / target) * 100))
    );

    const refMin = avgMin !== null ? avgMin : prevMin;
    let deltaMin: number | null = null;
    let deltaText = `${progressPct}%`;
    let deltaKind: MilestoneCrossing['deltaKind'] = 'progress';

    if (currentMin !== null) {
      if (refMin !== null) {
        deltaMin = refMin - currentMin;
        deltaText = formatDeltaMinutes(deltaMin);
        deltaKind = deltaMin > 0 ? 'faster' : deltaMin < 0 ? 'slower' : 'even';
      } else {
        deltaText = 'Hit';
        deltaKind = 'even';
      }
    }

    return {
      value: target,
      label: formatMilestoneINR(target),
      currentMin,
      currentLabel: currentMin !== null ? formatTimeMinutes(currentMin, isMultiDay) : null,
      prevMin,
      prevLabel: prevMin !== null ? formatTimeMinutes(prevMin, isMultiDay) : null,
      avgMin,
      avgLabel: avgMin !== null ? formatTimeMinutes(avgMin, isMultiDay) : null,
      deltaMin,
      progressPct,
      deltaText,
      deltaKind,
    };
  });

  // Compute clean shared horizontal axis bounds & ticks for Option B Race Track
  let axisMin = 0;
  let axisMax = isMultiDay ? Math.max(1, effectivePeriodDays) * 1440 : 1440;
  let axisTicks: { min: number; label: string }[] = [];

  if (!isMultiDay) {
    const allHitMins = milestones
      .flatMap((m) => [m.currentMin, m.prevMin, m.avgMin])
      .filter((x): x is number => x !== null && Number.isFinite(x));
    const minHit = allHitMins.length > 0 ? Math.min(...allHitMins) : 8 * 60;
    const maxHit = allHitMins.length > 0 ? Math.max(...allHitMins) : 20 * 60;
    axisMin = Math.max(0, Math.min(8 * 60, Math.floor(minHit / 120) * 120));
    axisMax = Math.min(1440, Math.max(20 * 60, Math.ceil(maxHit / 120) * 120));
    if (axisMax <= axisMin) {
      axisMin = 0;
      axisMax = 1440;
    }
    const span = axisMax - axisMin;
    const stepH = span > 16 * 60 ? 6 : span > 10 * 60 ? 4 : 3;
    for (let h = Math.ceil(axisMin / 60); h <= Math.floor(axisMax / 60); h += stepH) {
      const ampm = h >= 12 ? 'PM' : 'AM';
      const h12 = h % 12 === 0 ? 12 : h % 12;
      axisTicks.push({ min: h * 60, label: h === 24 ? '12 AM' : `${h12} ${ampm}` });
    }
  } else {
    axisMin = 0;
    axisMax = Math.max(1, effectivePeriodDays) * 1440;
    const stepDays = effectivePeriodDays <= 7 ? 1 : effectivePeriodDays <= 15 ? 3 : 5;
    for (let d = 0; d < effectivePeriodDays; d += stepDays) {
      axisTicks.push({ min: d * 1440, label: `Day ${d + 1}` });
    }
    const lastDayMin = (effectivePeriodDays - 1) * 1440;
    if (axisTicks.length === 0 || axisTicks[axisTicks.length - 1].min < lastDayMin) {
      axisTicks.push({ min: lastDayMin, label: `Day ${effectivePeriodDays}` });
    }
  }

  return {
    isMultiDay,
    periodDays: effectivePeriodDays,
    axisMin,
    axisMax,
    axisTicks,
    milestones,
    avgCurveByHour,
    avgCurveByDay,
    avgDaysUsed,
    currentTotal,
    prevTotal,
    avgTotal,
  };
}
