import React, { useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  Clock,
  PauseCircle,
  Play,
  Plus,
  Save,
  Scissors,
  X,
} from 'lucide-react';
import type { OpsScheduleDateFilter, OpsSlotScope, OpsTimeSlot } from '../types';
import { formatIstDateShort, formatIstTime, getIstDateStr } from '../lib/logFilters';

export type ScheduleChannelKey = 'flex' | 'fc' | 'df' | 'flipkart';

export interface ScheduleChannelCfg {
  enabled: boolean;
  times: OpsTimeSlot[];
  dates: OpsScheduleDateFilter;
}

const CUTOFFS_STORAGE_KEY = 'ehomekart_scheduler_cutoffs_v1';

export function getSlotTime(slot: OpsTimeSlot): string {
  if (slot && typeof slot === 'object') return String(slot.time || '').trim();
  return String(slot || '').trim();
}

export function getSlotScope(slot: OpsTimeSlot): OpsSlotScope {
  if (!slot || typeof slot !== 'object') return 'default';
  const raw = String(slot.scope || '').trim().toLowerCase();
  if (raw === 'today') return 'today';
  if (
    raw === 'today_tomorrow' ||
    raw === 'today+tomorrow' ||
    raw === 'today+tmr' ||
    raw === 'today_tmr' ||
    raw === 'today,tomorrow'
  ) {
    return 'today_tomorrow';
  }
  if (
    raw === 'all' ||
    raw === 'today_tomorrow_future' ||
    raw === 'today+tomorrow+future' ||
    raw === 'today,tomorrow,future'
  ) {
    return 'all';
  }
  const hasFlags = 'today' in slot || 'tomorrow' in slot || 'future' in slot;
  if (hasFlags) {
    if (slot.today && !slot.tomorrow && !slot.future) return 'today';
    if (slot.today && slot.tomorrow && !slot.future) return 'today_tomorrow';
    if (slot.today && slot.tomorrow && slot.future) return 'all';
  }
  return 'default';
}

export function buildSlotEntry(time: string, scope: OpsSlotScope): OpsTimeSlot {
  const t = time.trim();
  if (scope === 'default') return t;
  return { time: t, scope };
}

function scopeBadgeLabel(scope: OpsSlotScope): string {
  if (scope === 'today') return 'Today';
  if (scope === 'today_tomorrow') return 'T+1';
  if (scope === 'all') return 'All';
  return 'Def';
}

const SCOPE_OPTIONS: { value: OpsSlotScope; label: string; activeCls: string; title: string }[] = [
  {
    value: 'default',
    label: 'Def',
    activeCls: 'bg-stone-200 text-stone-800 border-stone-400',
    title: 'Use channel default date checkboxes',
  },
  {
    value: 'today',
    label: 'Today',
    activeCls: 'bg-emerald-100 text-emerald-800 border-emerald-300',
    title: 'Process Today orders only',
  },
  {
    value: 'today_tomorrow',
    label: 'T+1',
    activeCls: 'bg-amber-100 text-amber-900 border-amber-300',
    title: 'Process Today + Tomorrow orders',
  },
  {
    value: 'all',
    label: 'All',
    activeCls: 'bg-sky-100 text-sky-900 border-sky-300',
    title: 'Process Today + Tomorrow + Future orders',
  },
];

function chipTintForScope(scope: OpsSlotScope): string {
  if (scope === 'today') return 'bg-emerald-50/70 border-emerald-200 text-emerald-900';
  if (scope === 'today_tomorrow') return 'bg-amber-50/70 border-amber-200 text-amber-900';
  if (scope === 'all') return 'bg-sky-50/70 border-sky-200 text-sky-900';
  return 'bg-slate-50 border-slate-200 text-slate-800';
}

function isValidTime(hhmm: string): boolean {
  return /^([01]\d|2[0-3]):[0-5]\d$/.test(hhmm.trim());
}

function format12h(hhmm: string): string {
  const parts = hhmm.split(':');
  if (parts.length !== 2) return hhmm;
  let h = parseInt(parts[0], 10);
  const m = parts[1];
  if (Number.isNaN(h)) return hhmm;
  const ampm = h >= 12 ? 'PM' : 'AM';
  h = h % 12 || 12;
  return `${h}:${m} ${ampm}`;
}

function inferCutoffsFromSlots(slots: OpsTimeSlot[]): string[] {
  const sorted = [...slots]
    .map((s) => ({ time: getSlotTime(s), scope: getSlotScope(s) }))
    .filter((s) => isValidTime(s.time))
    .sort((a, b) => a.time.localeCompare(b.time));
  const cutoffs: string[] = [];
  for (let i = 1; i < sorted.length; i++) {
    if (sorted[i].scope !== sorted[i - 1].scope) {
      cutoffs.push(sorted[i].time);
    }
  }
  return Array.from(new Set(cutoffs)).sort();
}

function readStoredCutoffs(): Partial<Record<ScheduleChannelKey, string[]>> {
  try {
    const raw = localStorage.getItem(CUTOFFS_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object') return {};
    const out: Partial<Record<ScheduleChannelKey, string[]>> = {};
    for (const k of ['flex', 'fc', 'df', 'flipkart'] as ScheduleChannelKey[]) {
      if (Array.isArray(parsed[k])) {
        out[k] = Array.from(
          new Set(parsed[k].map((x: unknown) => String(x || '').trim()).filter(isValidTime))
        ).sort();
      }
    }
    return out;
  } catch {
    return {};
  }
}

function writeStoredCutoffs(map: Partial<Record<ScheduleChannelKey, string[]>>): void {
  try {
    localStorage.setItem(CUTOFFS_STORAGE_KEY, JSON.stringify(map));
  } catch {
    // Ignore storage quota/privacy errors
  }
}

interface TimeBand {
  index: number;
  label: string;
  startInclusive: string | null;
  endExclusive: string | null;
  cutoffAfter: string | null;
  slots: OpsTimeSlot[];
  uniformScope: OpsSlotScope | 'mixed' | null;
}

function buildTimeBands(slots: OpsTimeSlot[], rawCutoffs: string[]): TimeBand[] {
  const cutoffs = Array.from(new Set(rawCutoffs.filter(isValidTime))).sort();
  const sortedSlots = [...slots]
    .filter((s) => Boolean(getSlotTime(s)))
    .sort((a, b) => getSlotTime(a).localeCompare(getSlotTime(b)));

  if (cutoffs.length === 0) {
    const scopeSet = new Set(sortedSlots.map(getSlotScope));
    return [
      {
        index: 0,
        label: 'All Slots',
        startInclusive: null,
        endExclusive: null,
        cutoffAfter: null,
        slots: sortedSlots,
        uniformScope:
          scopeSet.size === 0 ? null : scopeSet.size === 1 ? Array.from(scopeSet)[0] : 'mixed',
      },
    ];
  }

  const bands: TimeBand[] = [];
  for (let i = 0; i <= cutoffs.length; i++) {
    const startInclusive = i === 0 ? null : cutoffs[i - 1];
    const endExclusive = i === cutoffs.length ? null : cutoffs[i];
    const bandSlots = sortedSlots.filter((s) => {
      const t = getSlotTime(s);
      if (startInclusive !== null && t < startInclusive) return false;
      if (endExclusive !== null && t >= endExclusive) return false;
      return true;
    });
    const scopeSet = new Set(bandSlots.map(getSlotScope));
    let label = '';
    if (startInclusive === null && endExclusive !== null) {
      label = `Before ${format12h(endExclusive)}`;
    } else if (startInclusive !== null && endExclusive === null) {
      label = `${format12h(startInclusive)} Onwards`;
    } else if (startInclusive !== null && endExclusive !== null) {
      label = `${format12h(startInclusive)} – ${format12h(endExclusive)}`;
    }
    bands.push({
      index: i,
      label,
      startInclusive,
      endExclusive,
      cutoffAfter: endExclusive,
      slots: bandSlots,
      uniformScope:
        scopeSet.size === 0 ? null : scopeSet.size === 1 ? Array.from(scopeSet)[0] : 'mixed',
    });
  }
  return bands;
}

function findBandIndexForTime(time: string, cutoffs: string[]): number {
  const sorted = Array.from(new Set(cutoffs.filter(isValidTime))).sort();
  for (let i = 0; i < sorted.length; i++) {
    if (time < sorted[i]) return i;
  }
  return sorted.length;
}

interface ChannelMetaItem {
  key: ScheduleChannelKey;
  title: string;
  short: string;
  topBorder: string;
}

interface OrdersScheduleEditorProps {
  channels: Record<ScheduleChannelKey, ScheduleChannelCfg>;
  channelMeta: ChannelMetaItem[];
  nowHm: string;
  hasActiveJob: boolean;
  busy: boolean;
  dirty: boolean;
  updatedAt: string | null;
  updatedBy: string | null;
  onUpdateChannels: (next: Record<ScheduleChannelKey, ScheduleChannelCfg>, toast?: string) => void;
  onSaveClick: () => void;
}

export const OrdersScheduleEditor: React.FC<OrdersScheduleEditorProps> = ({
  channels,
  channelMeta,
  nowHm,
  hasActiveJob,
  busy,
  dirty,
  updatedAt,
  updatedBy,
  onUpdateChannels,
  onSaveClick,
}) => {
  const [expanded, setExpanded] = useState(false);
  const [newTimeInputs, setNewTimeInputs] = useState<Record<ScheduleChannelKey, string>>({
    flex: '16:30',
    fc: '13:00',
    df: '15:30',
    flipkart: '15:30',
  });
  const [cutoffDraftOpen, setCutoffDraftOpen] = useState<Record<ScheduleChannelKey, boolean>>({
    flex: false,
    fc: false,
    df: false,
    flipkart: false,
  });
  const [cutoffDraftTime, setCutoffDraftTime] = useState<Record<ScheduleChannelKey, string>>({
    flex: '16:00',
    fc: '12:00',
    df: '16:00',
    flipkart: '16:00',
  });
  const [cutoffsByChannel, setCutoffsByChannel] = useState<
    Partial<Record<ScheduleChannelKey, string[]>>
  >(() => readStoredCutoffs());
  // Remember scope selection for empty bands so newly added slots inherit it cleanly
  const [preferredBandScopes, setPreferredBandScopes] = useState<
    Record<string, OpsSlotScope>
  >({});

  // Auto-infer initial cutoffs from saved slot scope transitions if none exist in localStorage yet
  useEffect(() => {
    setCutoffsByChannel((prev) => {
      let changed = false;
      const next = { ...prev };
      for (const k of ['flex', 'fc', 'df', 'flipkart'] as ScheduleChannelKey[]) {
        if (next[k] !== undefined) continue;
        const inferred = inferCutoffsFromSlots(channels[k]?.times || []);
        if (inferred.length > 0) {
          next[k] = inferred;
          changed = true;
        }
      }
      if (changed) {
        writeStoredCutoffs(next);
        return next;
      }
      return prev;
    });
  }, [channels]);

  const setChannelCutoffs = (ch: ScheduleChannelKey, nextCutoffs: string[]) => {
    const cleaned = Array.from(new Set(nextCutoffs.filter(isValidTime))).sort();
    setCutoffsByChannel((prev) => {
      const next = { ...prev, [ch]: cleaned };
      writeStoredCutoffs(next);
      return next;
    });
  };

  const enabledCount = useMemo(
    () => channelMeta.filter((m) => channels[m.key]?.enabled).length,
    [channels, channelMeta]
  );

  // Compute same-minute collisions across enabled channels
  const collisions = useMemo(() => {
    const byTime = new Map<string, string[]>();
    for (const m of channelMeta) {
      const cfg = channels[m.key];
      if (!cfg?.enabled) continue;
      for (const slot of cfg.times || []) {
        const t = getSlotTime(slot);
        if (!t) continue;
        const list = byTime.get(t) || [];
        list.push(m.short);
        byTime.set(t, list);
      }
    }
    const out: { time: string; channels: string[] }[] = [];
    for (const [t, list] of byTime.entries()) {
      if (list.length > 1) out.push({ time: t, channels: list });
    }
    return out.sort((a, b) => a.time.localeCompare(b.time));
  }, [channels, channelMeta]);

  // Compute next 3 upcoming IST fire events across enabled channels
  const next3Fires = useMemo(() => {
    const events: { sortKey: string; label: string; isTomorrow: boolean }[] = [];
    for (const m of channelMeta) {
      const cfg = channels[m.key];
      if (!cfg?.enabled) continue;
      for (const slot of cfg.times || []) {
        const t = getSlotTime(slot);
        if (!t) continue;
        const sc = getSlotScope(slot);
        const scopeTag = sc === 'default' ? '' : ` [${scopeBadgeLabel(sc)}]`;
        const isTomorrow = t <= nowHm;
        events.push({
          sortKey: `${isTomorrow ? '1' : '0'}_${t}_${m.key}`,
          label: `${m.short} @ ${format12h(t)}${scopeTag}${isTomorrow ? ' (Tmr)' : ''}`,
          isTomorrow,
        });
      }
    }
    return events.sort((a, b) => a.sortKey.localeCompare(b.sortKey)).slice(0, 3);
  }, [channels, channelMeta, nowHm]);

  return (
    <section className="bg-white rounded-xl border border-slate-200 shadow-2xs overflow-hidden">
      <button
        type="button"
        onClick={() => setExpanded((v) => !v)}
        className="w-full px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-2 text-left hover:bg-slate-50/70 transition-colors cursor-pointer"
      >
        <div className="flex flex-wrap items-center gap-2">
          {expanded ? (
            <ChevronDown className="w-4 h-4 text-slate-500 shrink-0" />
          ) : (
            <ChevronRight className="w-4 h-4 text-slate-500 shrink-0" />
          )}
          <Clock className="w-3.5 h-3.5 text-blue-600 shrink-0" />
          <span className="text-xs font-bold text-slate-900 uppercase tracking-wide">
            Schedule Editor
          </span>
          <span
            className={`px-2 py-0.5 rounded-full text-[10px] font-bold ${
              enabledCount > 0
                ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                : 'bg-slate-100 text-slate-600 border border-slate-200'
            }`}
          >
            {enabledCount > 0 ? `${enabledCount}/4 Active` : 'All 4 Paused'}
          </span>
          {collisions.length > 0 && (
            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-amber-50 text-amber-800 border border-amber-200 text-[10px] font-bold">
              <AlertTriangle className="w-3 h-3" />
              {collisions.length} collision(s)
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-500">
          {next3Fires.length > 0 ? (
            <span className="font-mono-num">
              Next: {next3Fires.map((f) => f.label).join(' · ')}
            </span>
          ) : (
            <span>Click to configure IST slots &amp; cutoff windows</span>
          )}
        </div>
      </button>

      {expanded && (
        <div className="px-3.5 pb-3.5 pt-2 border-t border-slate-100 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-500">
            <div className="space-y-0.5">
              {updatedAt && (
                <div>
                  Last saved {formatIstDateShort(getIstDateStr(new Date(updatedAt)))}{' '}
                  {formatIstTime(updatedAt)}
                  {updatedBy ? ` by ${updatedBy}` : ''}
                </div>
              )}
              {next3Fires.length > 0 && (
                <div className="text-slate-700 font-medium font-mono-num">
                  Next 3 IST fires: {next3Fires.map((f) => f.label).join('  →  ')}
                </div>
              )}
            </div>

            {dirty && (
              <button
                type="button"
                disabled={busy}
                onClick={onSaveClick}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white text-xs font-bold cursor-pointer disabled:opacity-50"
              >
                <Save className="w-3.5 h-3.5" />
                <span>Save Schedule</span>
              </button>
            )}
          </div>

          {hasActiveJob && (
            <div className="rounded-lg border border-blue-200 bg-blue-50 px-3 py-2 text-[11px] text-blue-900">
              A job is currently queued/running — schedule changes apply starting from the next
              scheduled slot.
            </div>
          )}

          {collisions.length > 0 && (
            <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-[11px] text-amber-900 flex items-start gap-2">
              <AlertTriangle className="w-4 h-4 text-amber-600 shrink-0 mt-0.5" />
              <div>
                <span className="font-bold">Same-minute schedule collision:</span>{' '}
                {collisions
                  .map((c) => `${format12h(c.time)} (${c.channels.join(' + ')})`)
                  .join('; ')}
                . Stagger by 5 minutes for fastest OMSGuru throughput.
              </div>
            </div>
          )}

          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-3">
            {channelMeta.map((meta) => {
              const chCfg = channels[meta.key];
              const chCutoffs = cutoffsByChannel[meta.key] || [];
              const bands = buildTimeBands(chCfg.times || [], chCutoffs);

              return (
                <div
                  key={meta.key}
                  className={`rounded-xl border border-slate-200 border-t-4 ${meta.topBorder} bg-white p-3 space-y-2.5 flex flex-col`}
                >
                  {/* Card Header */}
                  <div className="space-y-1.5">
                    <div className="flex items-center justify-between gap-1">
                      <span className="text-xs font-bold text-slate-900">{meta.title}</span>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() =>
                          onUpdateChannels({
                            ...channels,
                            [meta.key]: { ...chCfg, enabled: !chCfg.enabled },
                          })
                        }
                        className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-bold cursor-pointer ${
                          chCfg.enabled
                            ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                            : 'bg-slate-100 text-slate-500 border border-slate-200'
                        }`}
                      >
                        {chCfg.enabled ? (
                          <>
                            <Play className="w-2.5 h-2.5" /> Auto ON
                          </>
                        ) : (
                          <>
                            <PauseCircle className="w-2.5 h-2.5" /> Paused
                          </>
                        )}
                      </button>
                    </div>

                    {/* Channel default dates + Add Cutoff button */}
                    <div className="flex flex-wrap items-center justify-between gap-1.5 pt-1 border-t border-slate-100">
                      <div className="flex items-center gap-2 text-[10.5px]">
                        {(['today', 'tomorrow', 'future'] as const).map((dk) => (
                          <label
                            key={dk}
                            className="inline-flex items-center gap-1 cursor-pointer select-none font-medium text-slate-700"
                          >
                            <input
                              type="checkbox"
                              checked={chCfg.dates[dk]}
                              onChange={(e) =>
                                onUpdateChannels({
                                  ...channels,
                                  [meta.key]: {
                                    ...chCfg,
                                    dates: { ...chCfg.dates, [dk]: e.target.checked },
                                  },
                                })
                              }
                              className="w-3 h-3 accent-blue-600"
                            />
                            <span>
                              {dk === 'today' ? 'Today' : dk === 'tomorrow' ? 'Tmr' : 'Fut'}
                            </span>
                          </label>
                        ))}
                      </div>

                      <button
                        type="button"
                        disabled={busy}
                        onClick={() =>
                          setCutoffDraftOpen((prev) => ({
                            ...prev,
                            [meta.key]: !prev[meta.key],
                          }))
                        }
                        className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded border border-amber-200 bg-amber-50 hover:bg-amber-100 text-[10px] font-semibold text-amber-900 cursor-pointer transition-colors"
                      >
                        <Scissors className="w-2.5 h-2.5" />
                        <span>Add Cutoff</span>
                      </button>
                    </div>

                    {/* Inline cutoff time picker */}
                    {cutoffDraftOpen[meta.key] && (
                      <div className="flex items-center gap-1 pt-0.5">
                        <input
                          type="time"
                          value={cutoffDraftTime[meta.key]}
                          onChange={(e) =>
                            setCutoffDraftTime((prev) => ({
                              ...prev,
                              [meta.key]: e.target.value,
                            }))
                          }
                          className="flex-1 min-w-0 px-2 py-1 rounded border border-amber-200 bg-amber-50/40 text-[11px] font-mono-num text-slate-800"
                        />
                        <button
                          type="button"
                          onClick={() => {
                            const val = (cutoffDraftTime[meta.key] || '').trim();
                            if (!isValidTime(val)) return;
                            setChannelCutoffs(meta.key, [...chCutoffs, val]);
                            setCutoffDraftOpen((prev) => ({ ...prev, [meta.key]: false }));
                          }}
                          className="px-2 py-1 rounded bg-amber-600 hover:bg-amber-700 text-white text-[10.5px] font-bold cursor-pointer shrink-0"
                        >
                          Set
                        </button>
                        <button
                          type="button"
                          title="Cancel"
                          onClick={() =>
                            setCutoffDraftOpen((prev) => ({ ...prev, [meta.key]: false }))
                          }
                          className="p-1 text-slate-400 hover:text-slate-700 cursor-pointer"
                        >
                          <X className="w-3.5 h-3.5" />
                        </button>
                      </div>
                    )}

                    {chCfg.dates.future && (
                      <input
                        type="date"
                        value={chCfg.dates.future_date || ''}
                        onChange={(e) =>
                          onUpdateChannels({
                            ...channels,
                            [meta.key]: {
                              ...chCfg,
                              dates: { ...chCfg.dates, future_date: e.target.value },
                            },
                          })
                        }
                        className="w-full text-[11px] font-mono-num rounded border border-slate-200 bg-slate-50 px-2 py-1 text-slate-700"
                      />
                    )}
                  </div>

                  {/* Multi-Cutoff Time Window Bands */}
                  <div className="space-y-2 flex-1">
                    {bands.map((band) => {
                      const bandKey = `${meta.key}:${band.index}`;
                      const activeScope: OpsSlotScope | 'mixed' | null =
                        band.uniformScope ?? preferredBandScopes[bandKey] ?? null;

                      return (
                        <div key={band.index} className="space-y-1.5">
                          <div className="rounded-lg border border-stone-200/80 bg-stone-50/60 p-2 space-y-1.5">
                            {/* Band header + Scope pills */}
                            <div className="flex flex-wrap items-center justify-between gap-1">
                              <span className="text-[10.5px] font-bold text-stone-700 flex items-center gap-1">
                                <span>{band.label}</span>
                                <span className="text-[9.5px] font-mono-num font-normal text-stone-400">
                                  ({band.slots.length})
                                </span>
                                {band.uniformScope === 'mixed' && (
                                  <span className="px-1 rounded bg-stone-200 text-stone-600 text-[9px] font-semibold">
                                    mixed
                                  </span>
                                )}
                              </span>
                              <div className="inline-flex items-center gap-0.5">
                                {SCOPE_OPTIONS.map((opt) => {
                                  const isActive = activeScope === opt.value;
                                  return (
                                    <button
                                      key={opt.value}
                                      type="button"
                                      disabled={busy}
                                      title={opt.title}
                                      onClick={() => {
                                        setPreferredBandScopes((prev) => ({
                                          ...prev,
                                          [bandKey]: opt.value,
                                        }));
                                        if (band.slots.length === 0) return;
                                        const bandTimes = new Set(band.slots.map(getSlotTime));
                                        const nextTimes = chCfg.times
                                          .map((x) => {
                                            const tx = getSlotTime(x);
                                            return bandTimes.has(tx)
                                              ? buildSlotEntry(tx, opt.value)
                                              : x;
                                          })
                                          .sort((a, b) =>
                                            getSlotTime(a).localeCompare(getSlotTime(b))
                                          );
                                        onUpdateChannels({
                                          ...channels,
                                          [meta.key]: { ...chCfg, times: nextTimes },
                                        });
                                      }}
                                      className={`px-1.5 py-0.5 rounded border text-[9.5px] font-bold cursor-pointer transition-colors disabled:opacity-50 ${
                                        isActive
                                          ? opt.activeCls
                                          : 'bg-white border-stone-200 text-stone-500 hover:text-stone-800 hover:border-stone-300'
                                      }`}
                                    >
                                      {opt.label}
                                    </button>
                                  );
                                })}
                              </div>
                            </div>

                            {/* Compact wrapping time chips (no per-slot dropdowns) */}
                            {band.slots.length === 0 ? (
                              <div className="text-[10px] italic text-stone-400 py-0.5">
                                No slots in this window yet
                              </div>
                            ) : (
                              <div className="grid grid-cols-2 xl:grid-cols-3 gap-1">
                                {band.slots.map((slot) => {
                                  const t = getSlotTime(slot);
                                  const sc = getSlotScope(slot);
                                  return (
                                    <span
                                      key={t}
                                      className={`inline-flex items-center justify-between gap-1 px-1.5 py-0.5 rounded border text-[10.5px] font-mono-num ${chipTintForScope(sc)}`}
                                    >
                                      <span className="truncate">{format12h(t)}</span>
                                      <button
                                        type="button"
                                        title={`Remove ${format12h(t)}`}
                                        onClick={() =>
                                          onUpdateChannels({
                                            ...channels,
                                            [meta.key]: {
                                              ...chCfg,
                                              times: chCfg.times.filter(
                                                (x) => getSlotTime(x) !== t
                                              ),
                                            },
                                          })
                                        }
                                        className="text-slate-400 hover:text-rose-600 cursor-pointer shrink-0"
                                      >
                                        <X className="w-2.5 h-2.5" />
                                      </button>
                                    </span>
                                  );
                                })}
                              </div>
                            )}
                          </div>

                          {/* Cutoff divider with × remove button */}
                          {band.cutoffAfter && (
                            <div className="flex items-center gap-1.5 px-1">
                              <div className="flex-1 h-px bg-amber-300/80" />
                              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-amber-50 border border-amber-200 text-[9.5px] font-bold font-mono-num text-amber-900">
                                <Scissors className="w-2.5 h-2.5 text-amber-600" />
                                <span>Cutoff {format12h(band.cutoffAfter)}</span>
                                <button
                                  type="button"
                                  title={`Remove cutoff ${format12h(band.cutoffAfter)}`}
                                  onClick={() =>
                                    setChannelCutoffs(
                                      meta.key,
                                      chCutoffs.filter((c) => c !== band.cutoffAfter)
                                    )
                                  }
                                  className="text-amber-600 hover:text-rose-600 cursor-pointer"
                                >
                                  <X className="w-2.5 h-2.5" />
                                </button>
                              </span>
                              <div className="flex-1 h-px bg-amber-300/80" />
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>

                  {/* Add time (auto-places into matching cutoff band & inherits band scope) */}
                  <div className="flex items-center gap-1 pt-1 border-t border-slate-100">
                    <input
                      type="time"
                      value={newTimeInputs[meta.key]}
                      onChange={(e) =>
                        setNewTimeInputs((prev) => ({ ...prev, [meta.key]: e.target.value }))
                      }
                      className="flex-1 min-w-0 px-2 py-1 rounded border border-slate-200 bg-slate-50 text-[11px] font-mono-num text-slate-800"
                    />
                    <button
                      type="button"
                      onClick={() => {
                        const val = (newTimeInputs[meta.key] || '').trim();
                        if (!isValidTime(val)) return;
                        const targetBandIdx = findBandIndexForTime(val, chCutoffs);
                        const targetBand = bands[targetBandIdx];
                        const targetBandKey = `${meta.key}:${targetBandIdx}`;
                        const inheritedScope: OpsSlotScope =
                          targetBand && targetBand.uniformScope && targetBand.uniformScope !== 'mixed'
                            ? targetBand.uniformScope
                            : preferredBandScopes[targetBandKey] ??
                              (targetBand && targetBand.slots.length > 0
                                ? getSlotScope(targetBand.slots[0])
                                : 'default');
                        const entry = buildSlotEntry(val, inheritedScope);
                        const nextTimes = [
                          ...chCfg.times.filter((x) => getSlotTime(x) !== val),
                          entry,
                        ].sort((a, b) => getSlotTime(a).localeCompare(getSlotTime(b)));
                        onUpdateChannels({
                          ...channels,
                          [meta.key]: { ...chCfg, times: nextTimes },
                        });
                      }}
                      className="inline-flex items-center gap-0.5 px-2.5 py-1 rounded border border-slate-200 bg-slate-50 hover:bg-slate-100 text-[11px] font-semibold text-slate-700 cursor-pointer shrink-0"
                    >
                      <Plus className="w-3 h-3" /> Add
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </section>
  );
};
