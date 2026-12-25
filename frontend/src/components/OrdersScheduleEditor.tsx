import React, { useMemo, useState } from 'react';
import {
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  Clock,
  PauseCircle,
  Play,
  Plus,
  Save,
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
  if (scope === 'today_tomorrow') return 'Today+Tmr';
  if (scope === 'all') return 'All';
  return 'Def';
}

function scopeSelectClass(scope: OpsSlotScope): string {
  if (scope === 'today') {
    return 'bg-emerald-50 text-emerald-800 border-emerald-200';
  }
  if (scope === 'today_tomorrow') {
    return 'bg-blue-50 text-blue-800 border-blue-200';
  }
  if (scope === 'all') {
    return 'bg-violet-50 text-violet-800 border-violet-200';
  }
  return 'bg-white text-slate-600 border-slate-200';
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
  const [newScopeInputs, setNewScopeInputs] = useState<Record<ScheduleChannelKey, OpsSlotScope>>({
    flex: 'default',
    fc: 'default',
    df: 'default',
    flipkart: 'default',
  });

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
            <span>Click to configure IST slots &amp; date rules</span>
          )}
        </div>
      </button>

      {expanded && (
        <div className="px-3.5 pb-3.5 pt-2 border-t border-slate-100 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-500">
            <div className="space-y-0.5">
              {updatedAt && (
                <div>
                  Last saved {formatIstDateShort(getIstDateStr(new Date(updatedAt)))} {formatIstTime(updatedAt)}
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
              A job is currently queued/running — schedule changes apply starting from the next scheduled slot.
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
              return (
                <div
                  key={meta.key}
                  className={`rounded-xl border border-slate-200 border-t-4 ${meta.topBorder} bg-white p-3 space-y-2`}
                >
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

                  {/* Date checkboxes */}
                  <div className="flex flex-wrap items-center gap-2 pt-1 border-t border-slate-100 text-[11px]">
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
                          className="w-3.5 h-3.5 accent-blue-600"
                        />
                        <span>{dk === 'today' ? 'Today' : dk === 'tomorrow' ? 'Tmr' : 'Future'}</span>
                      </label>
                    ))}
                  </div>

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

                  {/* Time chips with per-slot scope selector */}
                  <div className="flex flex-wrap gap-1.5 pt-0.5">
                    {chCfg.times.map((slot) => {
                      const t = getSlotTime(slot);
                      const sc = getSlotScope(slot);
                      return (
                        <span
                          key={t}
                          className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md bg-slate-50 border border-slate-200 text-[11px] font-mono-num text-slate-800"
                        >
                          <span>{format12h(t)}</span>
                          <select
                            aria-label={`Scope for ${meta.short} ${format12h(t)}`}
                            title="Order scope for this slot (Def = channel default checkboxes above)"
                            value={sc}
                            disabled={busy}
                            onChange={(e) => {
                              const nextScope = e.target.value as OpsSlotScope;
                              const nextTimes = chCfg.times
                                .map((x) => (getSlotTime(x) === t ? buildSlotEntry(t, nextScope) : x))
                                .sort((a, b) => getSlotTime(a).localeCompare(getSlotTime(b)));
                              onUpdateChannels({
                                ...channels,
                                [meta.key]: { ...chCfg, times: nextTimes },
                              });
                            }}
                            className={`text-[10px] font-sans font-semibold rounded border px-1 py-0.25 cursor-pointer focus:outline-none focus:ring-1 focus:ring-blue-400 ${scopeSelectClass(sc)}`}
                          >
                            <option value="default">Def</option>
                            <option value="today">Today</option>
                            <option value="today_tomorrow">Today+Tmr</option>
                            <option value="all">All</option>
                          </select>
                          <button
                            type="button"
                            title={`Remove ${format12h(t)}`}
                            onClick={() =>
                              onUpdateChannels({
                                ...channels,
                                [meta.key]: {
                                  ...chCfg,
                                  times: chCfg.times.filter((x) => getSlotTime(x) !== t),
                                },
                              })
                            }
                            className="text-slate-400 hover:text-rose-600 cursor-pointer"
                          >
                            <X className="w-3 h-3" />
                          </button>
                        </span>
                      );
                    })}
                  </div>

                  {/* Add time + optional scope */}
                  <div className="flex items-center gap-1 pt-0.5">
                    <input
                      type="time"
                      value={newTimeInputs[meta.key]}
                      onChange={(e) =>
                        setNewTimeInputs((prev) => ({ ...prev, [meta.key]: e.target.value }))
                      }
                      className="flex-1 min-w-0 px-2 py-1 rounded border border-slate-200 bg-slate-50 text-[11px] font-mono-num text-slate-800"
                    />
                    <select
                      aria-label={`Scope for new ${meta.short} slot`}
                      value={newScopeInputs[meta.key]}
                      onChange={(e) =>
                        setNewScopeInputs((prev) => ({
                          ...prev,
                          [meta.key]: e.target.value as OpsSlotScope,
                        }))
                      }
                      className="px-1.5 py-1 rounded border border-slate-200 bg-slate-50 text-[10.5px] font-semibold text-slate-700 cursor-pointer"
                    >
                      <option value="default">Def</option>
                      <option value="today">Today</option>
                      <option value="today_tomorrow">Today+Tmr</option>
                      <option value="all">All</option>
                    </select>
                    <button
                      type="button"
                      onClick={() => {
                        const val = (newTimeInputs[meta.key] || '').trim();
                        if (!val) return;
                        const entry = buildSlotEntry(val, newScopeInputs[meta.key] || 'default');
                        const nextTimes = [
                          ...chCfg.times.filter((x) => getSlotTime(x) !== val),
                          entry,
                        ].sort((a, b) => getSlotTime(a).localeCompare(getSlotTime(b)));
                        onUpdateChannels({
                          ...channels,
                          [meta.key]: { ...chCfg, times: nextTimes },
                        });
                      }}
                      className="inline-flex items-center gap-0.5 px-2 py-1 rounded border border-slate-200 bg-slate-50 hover:bg-slate-100 text-[11px] font-semibold text-slate-700 cursor-pointer shrink-0"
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
