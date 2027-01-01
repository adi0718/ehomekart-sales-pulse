import React, { useEffect, useMemo, useRef, useState } from 'react';
import type { Session } from '@supabase/supabase-js';
import {
  CheckCircle2,
  Clock,
  AlertTriangle,
  Zap,
  Moon,
  TrendingUp,
  Activity,
  MinusCircle,
  Smartphone,
  KeyRound,
  Play,
  Briefcase,
  Calendar,
  ChevronDown,
  ChevronRight,
} from 'lucide-react';
import type { AdsBudgetLog } from '../types';
import { LiveRunnerBanner, type ActiveTriggerHint } from './LiveRunnerBanner';
import { AdsRulesTable, type AdsBotConfig } from './AdsRulesTable';
import { supabase } from '../lib/supabase';

interface AdsPerfRow {
  name: string;
  spend: number;
  sales: number;
  acos: number;
}

interface AdsDailySnapshot {
  date_ist?: string;
  start_date?: string;
  end_date?: string;
  updated_at?: string;
  total_spend?: number;
  total_sales?: number;
  acos?: number;
  portfolios?: AdsPerfRow[];
  top_campaigns?: AdsPerfRow[];
}

interface AdsDaySummary {
  date_ist: string;
  total_spend: number;
  total_sales: number;
  acos: number;
  finalized?: boolean;
  updated_at?: string;
}

type PerfPreset = 'today' | 'last3' | 'last7' | 'this_month' | 'last_month' | 'this_year' | 'custom';

interface AdsBudgetLogTabProps {
  logs: AdsBudgetLog[];
  isLoading: boolean;
  isDemoMode?: boolean;
  session?: Session | null;
  onOpenPhoneLogin: () => void;
  onRefreshLogs?: () => void;
}

type LogWindow = 'today' | 'yesterday' | '7d';

function getIstDateStr(date: Date): string {
  return new Date(date.getTime() + 5.5 * 3600 * 1000).toISOString().slice(0, 10);
}

function getIstHourMinute(date: Date): { hour: number; minute: number } {
  const ist = new Date(date.getTime() + 5.5 * 3600 * 1000);
  return { hour: ist.getUTCHours(), minute: ist.getUTCMinutes() };
}

function formatIstTime(isoStr: string): string {
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return isoStr;
  return d.toLocaleTimeString('en-IN', {
    timeZone: 'Asia/Kolkata',
    hour: '2-digit',
    minute: '2-digit',
    hour12: true,
  });
}

function hmToMin(hhmm: string): number {
  const [h, m] = String(hhmm || '0:0').split(':').map((x) => Number(x) || 0);
  return h * 60 + m;
}

function formatHm12(hhmm: string): string {
  const [hRaw, mRaw] = String(hhmm || '0:0').split(':').map((x) => Number(x) || 0);
  const h = ((hRaw % 24) + 24) % 24;
  const suffix = h >= 12 ? 'PM' : 'AM';
  const h12 = h % 12 === 0 ? 12 : h % 12;
  return `${h12}:${String(mRaw).padStart(2, '0')} ${suffix}`;
}

function addDaysIst(dateStr: string, deltaDays: number): string {
  const d = new Date(`${dateStr}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + deltaDays);
  return d.toISOString().slice(0, 10);
}

function getPresetRange(preset: PerfPreset, todayIst: string, customDate: string): { start: string; end: string } {
  const [yStr, mStr] = todayIst.split('-');
  const year = Number(yStr);
  const month = Number(mStr); // 1-12
  if (preset === 'today') return { start: todayIst, end: todayIst };
  if (preset === 'last3') return { start: addDaysIst(todayIst, -2), end: todayIst };
  if (preset === 'last7') return { start: addDaysIst(todayIst, -6), end: todayIst };
  if (preset === 'this_month') return { start: `${yStr}-${mStr}-01`, end: todayIst };
  if (preset === 'last_month') {
    const prevStart = new Date(Date.UTC(year, month - 2, 1));
    const prevEnd = new Date(Date.UTC(year, month - 1, 0));
    return { start: prevStart.toISOString().slice(0, 10), end: prevEnd.toISOString().slice(0, 10) };
  }
  if (preset === 'this_year') return { start: `${yStr}-01-01`, end: todayIst };
  const target = customDate || todayIst;
  return { start: target, end: target };
}

function formatIstDateShort(dateStr: string): string {
  if (!dateStr) return '';
  const parts = dateStr.split('-');
  if (parts.length !== 3) return dateStr;
  const d = new Date(`${dateStr}T00:00:00Z`);
  return d.toLocaleDateString('en-IN', { day: 'numeric', month: 'short', timeZone: 'UTC' });
}

export const AdsBudgetLogTab: React.FC<AdsBudgetLogTabProps> = ({
  logs,
  isLoading,
  isDemoMode = false,
  session = null,
  onOpenPhoneLogin,
  onRefreshLogs,
}) => {
  const [windowFilter, setWindowFilter] = useState<LogWindow>('today');
  const [busyMode, setBusyMode] = useState<'boost' | 'portfolio' | 'reset' | null>(null);
  const [pendingRunMode, setPendingRunMode] = useState<'boost' | 'portfolio' | 'reset' | null>(null);
  const [pendingBaselineId, setPendingBaselineId] = useState<number>(0);
  const [overrideMsg, setOverrideMsg] = useState<{ tone: 'ok' | 'err'; text: string } | null>(null);
  const [activeTrigger, setActiveTrigger] = useState<ActiveTriggerHint | null>(null);
  const [dailySnap, setDailySnap] = useState<AdsDailySnapshot | null>(null);
  const [dailyRows, setDailyRows] = useState<AdsDaySummary[]>([]);
  const [perfPreset, setPerfPreset] = useState<PerfPreset>('today');
  const [customPerfDate, setCustomPerfDate] = useState<string>(() => getIstDateStr(new Date()));
  const [perfLoading, setPerfLoading] = useState<boolean>(false);
  const [collapsedSections, setCollapsedSections] = useState<Record<string, boolean>>(() => {
    try {
      const raw = localStorage.getItem('ads_bot_collapsed_sections');
      const parsed = raw ? JSON.parse(raw) : {};
      return parsed && typeof parsed === 'object' ? { ...parsed, ad_perf: parsed.ad_perf ?? false } : { ad_perf: false };
    } catch {
      return { ad_perf: false };
    }
  });
  const toggleSection = (key: string) => {
    setCollapsedSections((prev) => {
      const next = { ...prev, [key]: !prev[key] };
      try {
        localStorage.setItem('ads_bot_collapsed_sections', JSON.stringify(next));
      } catch {
        // ignore storage quota errors
      }
      return next;
    });
  };
  const Chevron = ({ id }: { id: string }) =>
    collapsedSections[id] ? (
      <ChevronRight className="w-3.5 h-3.5 text-fg-muted shrink-0" />
    ) : (
      <ChevronDown className="w-3.5 h-3.5 text-fg-muted shrink-0" />
    );
  const [portSort, setPortSort] = useState<{ key: 'name' | 'spend' | 'sales' | 'acos'; dir: 'asc' | 'desc' }>({ key: 'sales', dir: 'desc' });
  const [campSort, setCampSort] = useState<{ key: 'name' | 'spend' | 'sales' | 'acos'; dir: 'asc' | 'desc' }>({ key: 'sales', dir: 'desc' });
  const toggleSort = (
    setter: React.Dispatch<React.SetStateAction<{ key: 'name' | 'spend' | 'sales' | 'acos'; dir: 'asc' | 'desc' }>>,
    key: 'name' | 'spend' | 'sales' | 'acos'
  ) => {
    setter((prev) => ({ key, dir: prev.key === key && prev.dir === 'desc' ? 'asc' : 'desc' }));
  };
  const sortRows = (rows: AdsPerfRow[], cfg: { key: 'name' | 'spend' | 'sales' | 'acos'; dir: 'asc' | 'desc' }) => {
    const mul = cfg.dir === 'asc' ? 1 : -1;
    return [...rows].sort((a, b) => {
      if (cfg.key === 'name') return a.name.localeCompare(b.name) * mul;
      const av = Number(a[cfg.key] || 0);
      const bv = Number(b[cfg.key] || 0);
      if (av !== bv) return (av - bv) * mul;
      return (Number(b.sales || 0) - Number(a.sales || 0)) || (Number(b.spend || 0) - Number(a.spend || 0));
    });
  };
  const arrowFor = (cfg: { key: string; dir: 'asc' | 'desc' }, key: string) =>
    cfg.key === key ? (cfg.dir === 'asc' ? ' ▲' : ' ▼') : '';

  const perfTodayIst = getIstDateStr(new Date());
  const perfRange = useMemo(
    () => getPresetRange(perfPreset, perfTodayIst, customPerfDate),
    [perfPreset, perfTodayIst, customPerfDate]
  );

  useEffect(() => {
    if (isDemoMode || !session?.access_token) return;
    let cancelled = false;
    setPerfLoading(true);
    fetch('/api/order-actions', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${session.access_token}`,
      },
      body: JSON.stringify({
        action: 'get_ads_snapshot',
        start_date: perfRange.start,
        end_date: perfRange.end,
      }),
    })
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => {
        if (cancelled) return;
        if (data?.snapshot && typeof data.snapshot === 'object') {
          setDailySnap(data.snapshot as AdsDailySnapshot);
        } else {
          setDailySnap(null);
        }
        setDailyRows(Array.isArray(data?.days) ? (data.days as AdsDaySummary[]) : []);
      })
      .catch(() => {})
      .finally(() => {
        if (!cancelled) setPerfLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [isDemoMode, session?.access_token, perfRange.start, perfRange.end, perfPreset === 'today' ? logs.length : 0]);
  const [adsCfg, setAdsCfg] = useState<AdsBotConfig>({
    reset_budget: 100,
    reset_window_start: '00:00',
    reset_window_end: '00:45',
    portfolio_inc: 300,
    portfolio_interval_hrs: 2,
    cooldown_min: 25,
    boost_rules: [
      { from: '00:45', to: '14:00', pct: 10, label: 'Pre-2PM Boost', enabled: true },
      { from: '14:00', to: '23:59', pct: 6, label: 'Post-2PM Boost', enabled: true },
    ],
  });
  const pollTimerRef = useRef<ReturnType<typeof setInterval> | null>(null);

  useEffect(() => {
    if (!pendingRunMode) return;
    const newer = logs.find(
      (l) => l.id > pendingBaselineId && !l.dry_run && l.mode === pendingRunMode
    );
    if (newer) {
      setPendingRunMode(null);
      if (pollTimerRef.current) {
        clearInterval(pollTimerRef.current);
        pollTimerRef.current = null;
      }
      setOverrideMsg({
        tone: newer.status === 'error' ? 'err' : 'ok',
        text: `Completed: ${newer.rule_label} — ${newer.message || newer.budget_action}`,
      });
    }
  }, [logs, pendingBaselineId, pendingRunMode]);

  useEffect(() => {
    return () => {
      if (pollTimerRef.current) clearInterval(pollTimerRef.current);
    };
  }, []);

  const runAdsInstant = async (mode: 'boost' | 'portfolio' | 'reset', dryRun = false) => {
    if (isDemoMode || !session?.access_token) {
      setOverrideMsg({ tone: 'err', text: 'Sign in with live Supabase mode to trigger Ads Bot.' });
      return;
    }
    if (mode === 'reset') {
      const typed = window.prompt(
        `SAFETY CHECK: Type RESET to set ALL Enabled Amazon Ads campaigns to ₹${adsCfg.reset_budget} right now.`
      );
      if ((typed || '').trim() !== 'RESET') return;
    }
    const maxIdBefore = logs.reduce((m, l) => Math.max(m, l.id || 0), 0);
    const labelMap = {
      boost: 'Out-of-Budget Boost',
      portfolio: `Portfolio Check (+₹${adsCfg.portfolio_inc})`,
      reset: `Midnight Reset (₹${adsCfg.reset_budget})`,
    };
    setBusyMode(mode);
    setOverrideMsg(null);
    setActiveTrigger({
      key: `ads_${mode}`,
      label: labelMap[mode],
      workflow: 'amazon_ads_budget.yml',
      startedAt: Date.now(),
    });
    try {
      const resp = await fetch('/api/order-actions', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${session.access_token}`,
        },
        body: JSON.stringify({ action: 'ads_run', mode, dry_run: dryRun }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        setActiveTrigger(null);
        setOverrideMsg({
          tone: 'err',
          text: data?.message || data?.error || `Failed (HTTP ${resp.status})`,
        });
        return;
      }
      if (data?.mode === 'queue') {
        setActiveTrigger({
          key: `ads_${mode}`,
          label: labelMap[mode],
          mode: 'queue',
          jobId: typeof data?.jobId === 'number' ? data.jobId : undefined,
          startedAt: Date.now(),
        });
      }
      setPendingBaselineId(maxIdBefore);
      setPendingRunMode(mode);
      setOverrideMsg({ tone: 'ok', text: data?.message || 'Triggered Ads Bot on Office PC (~45–90s)...' });
      if (pollTimerRef.current) clearInterval(pollTimerRef.current);
      let ticks = 0;
      pollTimerRef.current = setInterval(() => {
        ticks += 1;
        onRefreshLogs?.();
        if (ticks >= 24) {
          if (pollTimerRef.current) {
            clearInterval(pollTimerRef.current);
            pollTimerRef.current = null;
          }
          setPendingRunMode(null);
        }
      }, 5000);
    } catch (err: unknown) {
      setActiveTrigger(null);
      setOverrideMsg({
        tone: 'err',
        text: err instanceof Error ? err.message : 'Network error triggering Ads Bot.',
      });
    } finally {
      setBusyMode(null);
    }
  };

  const now = new Date();
  const todayIst = getIstDateStr(now);
  const yesterdayIst = getIstDateStr(new Date(now.getTime() - 86400000));
  const sevenDaysAgoIst = getIstDateStr(new Date(now.getTime() - 6 * 86400000));
  const { hour: istHour, minute: istMinute } = getIstHourMinute(now);

  const curIstMin = istHour * 60 + istMinute;
  const enabledRules = adsCfg.boost_rules.filter((r) => r.enabled !== false);
  const activeRule =
    enabledRules.find((r) => curIstMin >= hmToMin(r.from) && curIstMin <= hmToMin(r.to)) ||
    enabledRules[0] ||
    null;
  const isMorningPhase = istHour < 14;
  const activePct = activeRule ? activeRule.pct : isMorningPhase ? 10 : 6;
  const activeRuleLabel = activeRule ? activeRule.label : isMorningPhase ? 'Pre-2PM Boost' : 'Post-2PM Boost';
  const minsToNext30m =
    istMinute < 17 ? 17 - istMinute : istMinute < 47 ? 47 - istMinute : 77 - istMinute;

  const todayLogs = useMemo(
    () => logs.filter((l) => l.run_date_ist === todayIst && !l.dry_run),
    [logs, todayIst]
  );

  const todayResetLog = useMemo(
    () => todayLogs.find((l) => l.mode === 'reset' && l.status === 'success') || null,
    [todayLogs]
  );
  const missedResetToday = !todayResetLog && (istHour > 0 || istMinute >= 45);

  const todayBoostActions = useMemo(
    () => todayLogs.filter((l) => l.mode === 'boost' && l.status === 'success'),
    [todayLogs]
  );

  const totalCampaignsBoostedToday = useMemo(
    () => todayBoostActions.reduce((s, l) => s + (l.campaigns_count || 0), 0),
    [todayBoostActions]
  );

  const latestLog = useMemo(() => logs.find((l) => !l.dry_run) || logs[0] || null, [logs]);

  const activeWaitingLog = useMemo(() => {
    const nowMs = Date.now();
    return (
      logs.find(
        (l) =>
          l.mode === 'relogin' &&
          l.status === 'waiting_login' &&
          nowMs - new Date(l.run_at).getTime() < 5 * 60 * 1000
      ) || null
    );
  }, [logs]);

  const filteredLogs = useMemo(() => {
    return logs.filter((l) => {
      if (windowFilter === 'today') return l.run_date_ist === todayIst;
      if (windowFilter === 'yesterday') return l.run_date_ist === yesterdayIst;
      return l.run_date_ist >= sevenDaysAgoIst;
    });
  }, [logs, windowFilter, todayIst, yesterdayIst, sevenDaysAgoIst]);

  const renderStatusBadge = (status: string, dryRun: boolean) => {
    if (dryRun || status === 'dry_run') {
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-semibold bg-subtle text-fg-2">
          Dry Run
        </span>
      );
    }
    if (status === 'success') {
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-semibold bg-success-soft text-success">
          <CheckCircle2 className="w-3 h-3" />
          Updated
        </span>
      );
    }
    if (status === 'no_action') {
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-semibold bg-subtle text-fg-2">
          <MinusCircle className="w-3 h-3" />
          0 OOB
        </span>
      );
    }
    if (status === 'waiting_login') {
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-semibold bg-warning-soft text-warning">
          <KeyRound className="w-3 h-3" />
          Waiting Login
        </span>
      );
    }
    if (status === 'AMS out of balance' || status === 'payment_failure') {
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-semibold bg-danger-soft text-danger border border-danger/35">
          <AlertTriangle className="w-3 h-3" />
          AMS out of balance
        </span>
      );
    }
    return (
      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-semibold bg-danger-soft text-danger">
        <AlertTriangle className="w-3 h-3" />
        Error
      </span>
    );
  };

  const [strategyMode, setStrategyMode] = useState<'normal' | 'conservative' | 'aggressive' | 'hybrid'>('normal');
  const [acosStopPct, setAcosStopPct] = useState<number>(35);
  const [acosBoostPct, setAcosBoostPct] = useState<number>(15);
  const [boostMultiplier, setBoostMultiplier] = useState<number>(2);
  const [daypartingEnabled, setDaypartingEnabled] = useState<boolean>(false);
  const [strategySaving, setStrategySaving] = useState<boolean>(false);
  const [strategyMsg, setStrategyMsg] = useState<string>('');
  const [shadowSim, setShadowSim] = useState<Record<string, { stopped_count: number; boosted_count: number; spend_saved_inr: number; extra_boost_inr: number; net_delta_inr: number }> | null>(null);
  const [shadowBusy, setShadowBusy] = useState<boolean>(false);

  useEffect(() => {
    if (isDemoMode || !session?.access_token) return;
    fetch('/api/order-actions', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${session.access_token}`,
      },
      body: JSON.stringify({ action: 'get_ads_strategy' }),
    })
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        const c = d?.config;
        if (!c) return;
        if (['normal', 'conservative', 'aggressive', 'hybrid'].includes(c.mode)) setStrategyMode(c.mode);
        if (typeof c.acos_stop_pct === 'number') setAcosStopPct(c.acos_stop_pct);
        if (typeof c.acos_boost_pct === 'number') setAcosBoostPct(c.acos_boost_pct);
        if (typeof c.boost_multiplier === 'number') setBoostMultiplier(c.boost_multiplier);
        if (typeof c.dayparting_enabled === 'boolean') setDaypartingEnabled(c.dayparting_enabled);
      })
      .catch(() => {});
  }, [isDemoMode, session?.access_token]);

  const saveAdsStrategy = async (overrides?: Partial<{ mode: 'normal' | 'conservative' | 'aggressive' | 'hybrid'; acos_stop_pct: number; acos_boost_pct: number; boost_multiplier: number; dayparting_enabled: boolean }>) => {
    if (!session?.access_token) return;
    const next = {
      mode: overrides?.mode ?? strategyMode,
      lookback_days: 7,
      acos_stop_pct: overrides?.acos_stop_pct ?? acosStopPct,
      acos_boost_pct: overrides?.acos_boost_pct ?? acosBoostPct,
      boost_multiplier: overrides?.boost_multiplier ?? boostMultiplier,
      dayparting_enabled: overrides?.dayparting_enabled ?? daypartingEnabled,
      peak_start_hour: 10,
      peak_end_hour: 22,
    };
    setStrategySaving(true);
    setStrategyMsg('');
    try {
      const resp = await fetch('/api/order-actions', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${session.access_token}`,
        },
        body: JSON.stringify({ action: 'save_ads_strategy', ...next }),
      });
      const data = await resp.json().catch(() => null);
      if (resp.ok && data?.ok) {
        setStrategyMode(next.mode);
        setAcosStopPct(next.acos_stop_pct);
        setAcosBoostPct(next.acos_boost_pct);
        setBoostMultiplier(next.boost_multiplier);
        setDaypartingEnabled(next.dayparting_enabled);
        setStrategyMsg(data.message || 'Saved.');
      } else {
        setStrategyMsg(data?.message || 'Save failed.');
      }
    } finally {
      setStrategySaving(false);
    }
  };

  const runShadowSim = async () => {
    if (!session?.access_token) return;
    setShadowBusy(true);
    setStrategyMsg('');
    try {
      const resp = await fetch('/api/order-actions', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${session.access_token}`,
        },
        body: JSON.stringify({
          action: 'ads_shadow_sim',
          lookback_days: 7,
          acos_stop_pct: acosStopPct,
          acos_boost_pct: acosBoostPct,
          boost_multiplier: boostMultiplier,
        }),
      });
      const data = await resp.json().catch(() => null);
      if (resp.ok && data?.ok && data?.sim) {
        setShadowSim(data.sim);
        setStrategyMsg(`Simulated ${data.sample_rows || 0} log row(s) from last 10d (read-only).`);
      } else {
        setStrategyMsg(data?.message || 'Simulation failed.');
      }
    } finally {
      setShadowBusy(false);
    }
  };

  return (
    <div className="space-y-3">
      {activeWaitingLog && (
        <div className="rounded-xl border border-success/45 bg-success-soft px-4 py-3 flex flex-wrap items-center justify-between gap-2 shadow-2xs">
          <div className="text-xs text-success">
            <div className="font-bold flex items-center gap-1.5">
              <KeyRound className="w-4 h-4 text-success" />
              Phone Cloud Login Ready (Expires in 4 mins)
            </div>
            <div className="text-[11px] text-success mt-0.5">{activeWaitingLog.message}</div>
          </div>
          <button
            type="button"
            onClick={onOpenPhoneLogin}
            className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg bg-success hover:bg-success/90 text-on-accent text-xs font-bold cursor-pointer"
          >
            <Smartphone className="w-3.5 h-3.5" />
            Open Amazon Login
          </button>
        </div>
      )}

      {!activeWaitingLog &&
        (latestLog?.status === 'error' ||
          latestLog?.status === 'AMS out of balance' ||
          latestLog?.status === 'payment_failure') && (
        <div className="rounded-xl border border-danger/35 bg-danger-soft px-4 py-2.5 flex flex-wrap items-center justify-between gap-2">
          <div className="text-xs text-danger">
            <span className="font-bold">Latest Ads Bot Error:</span>{' '}
            <span>{latestLog.message || 'Amazon session needs refresh.'}</span>
          </div>
          <button
            type="button"
            onClick={onOpenPhoneLogin}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-danger hover:bg-danger/90 text-on-accent text-xs font-bold cursor-pointer"
          >
            <Smartphone className="w-3.5 h-3.5" />
            Re-Login from Phone
          </button>
        </div>
      )}
      {/* Editable Ads Bot Rules at the TOP of the page */}
      <AdsRulesTable
        session={session || null}
        isOwner={['adi0723@gmail.com', 'arktraders1@gmail.com'].includes(
          (session?.user?.email || '').toLowerCase()
        )}
        onConfigChange={setAdsCfg}
      />

      {/* Top 4 Summary Cards */}
      <section className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
        {/* Card 1: Midnight Reset */}
        <div className="bg-card rounded-xl border border-line p-3.5 shadow-2xs">
          <div className="flex items-center justify-between text-xs font-medium text-fg-muted">
            <span className="flex items-center gap-1.5">
              <Moon className="w-3.5 h-3.5 text-info" />
              {formatHm12(adsCfg.reset_window_start)} Reset (₹{adsCfg.reset_budget})
            </span>
            {todayResetLog ? (
              <span className="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-success-soft text-success">
                Done Today
              </span>
            ) : missedResetToday ? (
              <span className="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-danger-soft text-danger">
                Missed Reset
              </span>
            ) : (
              <span className="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-warning-soft text-warning">
                Scheduled {formatHm12(adsCfg.reset_window_start)}
              </span>
            )}
          </div>
          <div
            className={`mt-2 text-lg font-bold font-mono-num ${
              missedResetToday ? 'text-danger' : 'text-fg'
            }`}
          >
            {todayResetLog
              ? `${formatIstTime(todayResetLog.run_at)} · ₹${adsCfg.reset_budget}`
              : missedResetToday
              ? 'Not Run Yet'
              : `Waiting ${formatHm12(adsCfg.reset_window_start)}`}
          </div>
          <p className="mt-1 text-[11px] text-fg-muted truncate">
            {todayResetLog
              ? `Reset ${todayResetLog.campaigns_count} enabled campaigns to ₹${adsCfg.reset_budget}`
              : `Clears Out-of-budget filter & sets all Enabled to ₹${adsCfg.reset_budget}`}
          </p>
        </div>

        {/* Card 2: Current Active Tiered Rule */}
        <div className="bg-card rounded-xl border border-line p-3.5 shadow-2xs">
          <div
            onClick={() => toggleSection('boost_rule')}
            className="flex items-center justify-between text-xs font-medium text-fg-muted cursor-pointer select-none"
          >
            <span className="flex items-center gap-1.5">
              <Chevron id="boost_rule" />
              <Zap className="w-3.5 h-3.5 text-accent-text" />
              Active 30m Boost Rule
            </span>
            <span className="px-2 py-0.5 rounded-full text-[11px] font-bold bg-accent-soft text-accent-text font-mono-num">
              Next in {minsToNext30m}m
            </span>
          </div>
          {!collapsedSections['boost_rule'] && (
            <>
              <div className="mt-2 text-lg font-bold text-fg font-mono-num">
                +{activePct}% every 30 min
              </div>
              <p className="mt-1 text-[11px] text-fg-muted">
                {activeRuleLabel} (+{activePct}% on Out of budget)
              </p>
            </>
          )}
        </div>

        {/* Card 3: Updates Executed Today */}
        <div className="bg-card rounded-xl border border-line p-3.5 shadow-2xs">
          <div
            onClick={() => toggleSection('updates_today')}
            className="flex items-center justify-between text-xs font-medium text-fg-muted cursor-pointer select-none"
          >
            <span className="flex items-center gap-1.5">
              <Chevron id="updates_today" />
              <TrendingUp className="w-3.5 h-3.5 text-success" />
              Updates Today
            </span>
            <span className="text-[11px] font-mono-num text-fg-muted">
              {todayLogs.length} runs
            </span>
          </div>
          {!collapsedSections['updates_today'] && (
            <>
              <div className="mt-2 text-lg font-bold text-fg font-mono-num">
                {todayBoostActions.length} Boosts · {totalCampaignsBoostedToday} Campaigns
              </div>
              <p className="mt-1 text-[11px] text-fg-muted">
                Account: <span className="font-semibold text-fg-2">ehomekart AMS</span>
              </p>
            </>
          )}
        </div>

        {/* Ad Performance: Date-range selector + KPIs + Date-wise + Portfolio + Top Campaigns */}
        <div className="col-span-full bg-card rounded-xl border border-line p-3.5 shadow-2xs space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div
              onClick={() => toggleSection('ad_perf')}
              className="text-xs font-bold text-fg flex items-center gap-1.5 cursor-pointer select-none"
            >
              <Chevron id="ad_perf" />
              <TrendingUp className="w-3.5 h-3.5 text-success" />
              Ad Performance
              <span className="text-[10.5px] font-normal font-mono-num text-fg-muted ml-1">
                {perfRange.start === perfRange.end
                  ? perfRange.start
                  : `${perfRange.start} → ${perfRange.end}`}
                {perfLoading ? ' · Loading…' : ''}
              </span>
            </div>
            <div className="flex flex-wrap items-center gap-1">
              {(
                [
                  { id: 'today', label: 'Today' },
                  { id: 'last3', label: 'Last 3d' },
                  { id: 'last7', label: 'Last 7d' },
                  { id: 'this_month', label: 'This Month' },
                  { id: 'last_month', label: 'Last Month' },
                  { id: 'this_year', label: 'This Year' },
                ] as { id: PerfPreset; label: string }[]
              ).map((p) => (
                <button
                  key={p.id}
                  type="button"
                  onClick={() => setPerfPreset(p.id)}
                  className={`px-2 py-0.5 rounded-md border text-[10.5px] font-semibold cursor-pointer transition-colors ${
                    perfPreset === p.id
                      ? 'bg-accent-soft border-accent/40 text-accent-text'
                      : 'bg-subtle border-line text-fg-2 hover:text-fg'
                  }`}
                >
                  {p.label}
                </button>
              ))}
              <label className="inline-flex items-center gap-1 ml-1 text-[10.5px] text-fg-muted">
                <Calendar className="w-3 h-3" />
                <input
                  type="date"
                  value={perfPreset === 'custom' ? customPerfDate : perfRange.end}
                  max={todayIst}
                  onChange={(e) => {
                    if (e.target.value) {
                      setCustomPerfDate(e.target.value);
                      setPerfPreset('custom');
                    }
                  }}
                  aria-label="Select specific Ad Performance date"
                  className="px-1.5 py-0.5 rounded-md border border-line bg-subtle text-fg text-[10.5px] font-mono-num"
                />
              </label>
            </div>
          </div>

          {!collapsedSections['ad_perf'] && (
          <>
          <div className="grid grid-cols-3 gap-2">
            <div className="rounded-lg border border-line bg-subtle/60 px-2.5 py-2">
              <div className="text-[10px] font-medium text-fg-muted">Total Spend</div>
              <div className="text-base font-bold text-fg font-mono-num">
                ₹{Number(dailySnap?.total_spend || 0).toLocaleString('en-IN', { maximumFractionDigits: 0 })}
              </div>
            </div>
            <div className="rounded-lg border border-line bg-subtle/60 px-2.5 py-2">
              <div className="text-[10px] font-medium text-fg-muted">Total Sales</div>
              <div className="text-base font-bold text-fg font-mono-num">
                ₹{Number(dailySnap?.total_sales || 0).toLocaleString('en-IN', { maximumFractionDigits: 0 })}
              </div>
            </div>
            <div className="rounded-lg border border-line bg-subtle/60 px-2.5 py-2">
              <div className="text-[10px] font-medium text-fg-muted">ACOS</div>
              <div className="text-base font-bold text-fg font-mono-num">
                {dailySnap?.total_sales ? `${Number(dailySnap.acos || 0).toFixed(1)}%` : '—'}
              </div>
            </div>
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-3 gap-3">
            {/* Date-wise Performance Table */}
            <div className="rounded-lg border border-line overflow-hidden">
              <div className="px-2.5 py-1.5 bg-subtle text-[11px] font-bold text-fg-2 flex items-center justify-between gap-1.5">
                <span className="flex items-center gap-1.5">
                  <Calendar className="w-3 h-3" />
                  Date-wise Performance
                </span>
                <span className="text-[10px] font-normal font-mono-num text-fg-muted">
                  {dailyRows.length} day{dailyRows.length === 1 ? '' : 's'}
                </span>
              </div>
              <div className="overflow-x-auto max-h-60 overflow-y-auto">
                <table className="w-full text-[11px]">
                  <thead className="text-fg-muted border-b border-line sticky top-0 bg-card">
                    <tr>
                      <th className="text-left px-2.5 py-1 font-semibold">Date</th>
                      <th className="text-right px-2 py-1 font-semibold">Spend</th>
                      <th className="text-right px-2 py-1 font-semibold">Sales</th>
                      <th className="text-right px-2.5 py-1 font-semibold">ACOS</th>
                    </tr>
                  </thead>
                  <tbody>
                    {dailyRows.length === 0 ? (
                      <tr>
                        <td colSpan={4} className="px-2.5 py-3 text-center text-fg-muted">
                          No snapshot for selected range
                        </td>
                      </tr>
                    ) : (
                      dailyRows.map((row) => (
                        <tr
                          key={row.date_ist}
                          onClick={() => {
                            setCustomPerfDate(row.date_ist);
                            setPerfPreset('custom');
                          }}
                          className="border-t border-line/60 hover:bg-subtle/60 cursor-pointer"
                          title={`Click to view ${row.date_ist}`}
                        >
                          <td className="px-2.5 py-1 font-medium text-fg font-mono-num whitespace-nowrap">
                            {row.date_ist}
                          </td>
                          <td className="px-2 py-1 text-right font-mono-num">₹{Math.round(row.total_spend || 0).toLocaleString('en-IN')}</td>
                          <td className="px-2 py-1 text-right font-mono-num">₹{Math.round(row.total_sales || 0).toLocaleString('en-IN')}</td>
                          <td className="px-2.5 py-1 text-right font-mono-num">{row.total_sales > 0 ? `${Number(row.acos || 0).toFixed(1)}%` : '—'}</td>
                        </tr>
                      ))
                    )}
                  </tbody>
                  {dailyRows.length > 0 && (
                    <tfoot className="border-t-2 border-line bg-subtle/70 font-bold text-fg">
                      <tr>
                        <td className="px-2.5 py-1">Total</td>
                        <td className="px-2 py-1 text-right font-mono-num">
                          ₹{Math.round(dailySnap?.total_spend || 0).toLocaleString('en-IN')}
                        </td>
                        <td className="px-2 py-1 text-right font-mono-num">
                          ₹{Math.round(dailySnap?.total_sales || 0).toLocaleString('en-IN')}
                        </td>
                        <td className="px-2.5 py-1 text-right font-mono-num">
                          {dailySnap?.total_sales ? `${Number(dailySnap.acos || 0).toFixed(1)}%` : '—'}
                        </td>
                      </tr>
                    </tfoot>
                  )}
                </table>
              </div>
            </div>

            <div className="rounded-lg border border-line overflow-hidden">
              <div className="px-2.5 py-1.5 bg-subtle text-[11px] font-bold text-fg-2 flex items-center gap-1.5">
                <Briefcase className="w-3 h-3" />
                Portfolio Performance
              </div>
              <div className="overflow-x-auto max-h-60 overflow-y-auto">
                <table className="w-full text-[11px]">
                  <thead className="text-fg-muted border-b border-line sticky top-0 bg-card">
                    <tr>
                      <th onClick={() => toggleSort(setPortSort, 'name')} className="text-left px-2.5 py-1 font-semibold cursor-pointer select-none hover:text-fg">Portfolio{arrowFor(portSort, 'name')}</th>
                      <th onClick={() => toggleSort(setPortSort, 'spend')} className="text-right px-2 py-1 font-semibold cursor-pointer select-none hover:text-fg">Spend{arrowFor(portSort, 'spend')}</th>
                      <th onClick={() => toggleSort(setPortSort, 'sales')} className="text-right px-2 py-1 font-semibold cursor-pointer select-none hover:text-fg">Sales{arrowFor(portSort, 'sales')}</th>
                      <th onClick={() => toggleSort(setPortSort, 'acos')} className="text-right px-2.5 py-1 font-semibold cursor-pointer select-none hover:text-fg">ACOS{arrowFor(portSort, 'acos')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(dailySnap?.portfolios || []).length === 0 ? (
                      <tr>
                        <td colSpan={4} className="px-2.5 py-3 text-center text-fg-muted">
                          No portfolio snapshot yet
                        </td>
                      </tr>
                    ) : (
                      sortRows(dailySnap?.portfolios || [], portSort).map((row) => (
                        <tr key={row.name} className="border-t border-line/60">
                          <td className="px-2.5 py-1 font-medium text-fg truncate max-w-[140px]">{row.name}</td>
                          <td className="px-2 py-1 text-right font-mono-num">₹{Math.round(row.spend || 0).toLocaleString('en-IN')}</td>
                          <td className="px-2 py-1 text-right font-mono-num">₹{Math.round(row.sales || 0).toLocaleString('en-IN')}</td>
                          <td className="px-2.5 py-1 text-right font-mono-num">{row.sales > 0 ? `${Number(row.acos || 0).toFixed(1)}%` : '—'}</td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </div>

            <div className="rounded-lg border border-line overflow-hidden">
              <div className="px-2.5 py-1.5 bg-subtle text-[11px] font-bold text-fg-2 flex items-center gap-1.5">
                <Zap className="w-3 h-3" />
                Top 5 Campaigns
              </div>
              <div className="overflow-x-auto max-h-60 overflow-y-auto">
                <table className="w-full text-[11px]">
                  <thead className="text-fg-muted border-b border-line sticky top-0 bg-card">
                    <tr>
                      <th onClick={() => toggleSort(setCampSort, 'name')} className="text-left px-2.5 py-1 font-semibold cursor-pointer select-none hover:text-fg">Campaign{arrowFor(campSort, 'name')}</th>
                      <th onClick={() => toggleSort(setCampSort, 'spend')} className="text-right px-2 py-1 font-semibold cursor-pointer select-none hover:text-fg">Spend{arrowFor(campSort, 'spend')}</th>
                      <th onClick={() => toggleSort(setCampSort, 'sales')} className="text-right px-2 py-1 font-semibold cursor-pointer select-none hover:text-fg">Sales{arrowFor(campSort, 'sales')}</th>
                      <th onClick={() => toggleSort(setCampSort, 'acos')} className="text-right px-2.5 py-1 font-semibold cursor-pointer select-none hover:text-fg">ACOS{arrowFor(campSort, 'acos')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(dailySnap?.top_campaigns || []).length === 0 ? (
                      <tr>
                        <td colSpan={4} className="px-2.5 py-3 text-center text-fg-muted">
                          No campaign snapshot yet
                        </td>
                      </tr>
                    ) : (
                      sortRows(dailySnap?.top_campaigns || [], campSort).slice(0, 10).map((row) => (
                        <tr key={row.name} className="border-t border-line/60">
                          <td className="px-2.5 py-1 font-medium text-fg truncate max-w-[160px]">{row.name}</td>
                          <td className="px-2 py-1 text-right font-mono-num">₹{Math.round(row.spend || 0).toLocaleString('en-IN')}</td>
                          <td className="px-2 py-1 text-right font-mono-num">₹{Math.round(row.sales || 0).toLocaleString('en-IN')}</td>
                          <td className="px-2.5 py-1 text-right font-mono-num">{row.sales > 0 ? `${Number(row.acos || 0).toFixed(1)}%` : '—'}</td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
          </>
          )}
        </div>

        {/* Card 4: Last Run Status */}
        <div className="bg-card rounded-xl border border-line p-3.5 shadow-2xs">
          <div
            onClick={() => toggleSection('latest_status')}
            className="flex items-center justify-between text-xs font-medium text-fg-muted cursor-pointer select-none"
          >
            <span className="flex items-center gap-1.5">
              <Chevron id="latest_status" />
              <Activity className="w-3.5 h-3.5 text-accent-text" />
              Latest Check Status
            </span>
            {latestLog && renderStatusBadge(latestLog.status, latestLog.dry_run)}
          </div>
          {!collapsedSections['latest_status'] && (
            <>
              <div className="mt-2 text-lg font-bold text-fg font-mono-num">
                {latestLog ? formatIstTime(latestLog.run_at) : isLoading ? 'Loading...' : 'No runs yet'}
              </div>
              <p className="mt-1 text-[11px] text-fg-muted truncate" title={latestLog?.message || ''}>
                {latestLog?.message || 'Cloud worker runs every 30 min & 12:01 AM IST'}
              </p>
            </>
          )}
        </div>
      </section>

      {/* Strategy Mode, Dayparting & 7d Shadow Simulator */}
      {!isDemoMode && (
        <section className="bg-card rounded-xl border border-line p-3.5 shadow-2xs space-y-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3
              onClick={() => toggleSection('strategy_mode')}
              className="text-xs font-semibold text-fg uppercase tracking-wide flex items-center gap-1.5 cursor-pointer select-none"
            >
              <Chevron id="strategy_mode" />
              <Zap className="w-3.5 h-3.5 text-fg-muted" />
              Ads Strategy Mode
            </h3>
            <div className="flex flex-wrap items-center gap-1.5">
              {(['normal', 'conservative', 'aggressive', 'hybrid'] as const).map((m) => (
                <button
                  key={m}
                  type="button"
                  disabled={strategySaving}
                  onClick={() => saveAdsStrategy({ mode: m })}
                  className={`px-2.5 py-1 rounded-lg border text-[11px] font-semibold capitalize cursor-pointer disabled:opacity-50 ${
                    strategyMode === m
                      ? 'bg-accent-soft border-accent/40 text-accent-text'
                      : 'bg-subtle border-line text-fg-2 hover:text-fg'
                  }`}
                >
                  {m}
                </button>
              ))}
              <button
                type="button"
                disabled={strategySaving}
                onClick={() => saveAdsStrategy({ dayparting_enabled: !daypartingEnabled })}
                className={`px-2.5 py-1 rounded-lg border text-[11px] font-semibold cursor-pointer disabled:opacity-50 ${
                  daypartingEnabled
                    ? 'bg-warning-soft border-warning/40 text-warning'
                    : 'bg-subtle border-line text-fg-2 hover:text-fg'
                }`}
                title="Aggressive during 10–22 IST, Conservative outside peak hours"
              >
                Dayparting 10–22 IST: {daypartingEnabled ? 'ON' : 'OFF'}
              </button>
              <button
                type="button"
                disabled={shadowBusy}
                onClick={runShadowSim}
                className="px-2.5 py-1 rounded-lg border border-info/40 bg-info-soft text-info text-[11px] font-semibold cursor-pointer disabled:opacity-50"
              >
                {shadowBusy ? 'Simulating…' : 'Shadow Mode (10d)'}
              </button>
            </div>
          </div>
          {!collapsedSections['strategy_mode'] && (
          <>
          <div className="flex flex-wrap items-center gap-3 text-[11px] text-fg-2">
            <label className="inline-flex items-center gap-1.5">
              Stop boost &gt;
              <input
                type="number"
                min={1}
                max={200}
                value={acosStopPct}
                onChange={(e) => setAcosStopPct(Number(e.target.value) || 35)}
                className="w-14 px-1.5 py-0.5 rounded border border-line bg-subtle text-fg font-mono-num"
              />
              % ACoS
            </label>
            <label className="inline-flex items-center gap-1.5">
              <input
                type="number"
                step={0.1}
                min={1}
                max={5}
                value={boostMultiplier}
                onChange={(e) => setBoostMultiplier(Math.max(1, Math.min(5, Number(e.target.value) || 2)))}
                className="w-12 px-1 py-0.5 rounded border border-line bg-subtle text-fg font-mono-num"
              />
              × boost &lt;
              <input
                type="number"
                min={1}
                max={100}
                value={acosBoostPct}
                onChange={(e) => setAcosBoostPct(Number(e.target.value) || 15)}
                className="w-14 px-1.5 py-0.5 rounded border border-line bg-subtle text-fg font-mono-num"
              />
              % ACoS
            </label>
            <button
              type="button"
              disabled={strategySaving}
              onClick={() => saveAdsStrategy()}
              className="px-2 py-0.5 rounded border border-line bg-card text-fg font-semibold hover:bg-subtle cursor-pointer"
            >
              Save Thresholds
            </button>
            <button
              type="button"
              disabled={busyMode !== null}
              onClick={() => runAdsInstant('boost', true)}
              className="px-2 py-0.5 rounded border border-brand/50 bg-brand-soft text-brand font-semibold hover:bg-brand/15 cursor-pointer disabled:opacity-50"
            >
              {busyMode === 'boost' ? 'Running…' : 'Dry Run'}
            </button>
            {strategyMsg && <span className="text-fg-muted">{strategyMsg}</span>}
          </div>
          {shadowSim && (
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 pt-1">
              {(['conservative', 'aggressive', 'hybrid'] as const).map((m) => {
                const s = shadowSim[m];
                if (!s) return null;
                return (
                  <div key={m} className="rounded-lg border border-line bg-subtle px-3 py-2 text-[11px] space-y-0.5">
                    <div className="font-bold text-fg capitalize">{m}</div>
                    <div className="font-mono-num text-fg-2">
                      Stop: <b>{s.stopped_count}</b> · {boostMultiplier}× Boost: <b>{s.boosted_count}</b>
                    </div>
                    <div className="font-mono-num text-fg-2">
                      Saved: <b>₹{s.spend_saved_inr}</b> · Extra: <b>₹{s.extra_boost_inr}</b>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
          </>
          )}
        </section>
      )}

      {/* Daily Automation Rule Schedule Bar */}
      <section className="bg-card rounded-xl border border-line p-3.5 shadow-2xs">
        <div
          onClick={() => toggleSection('schedule')}
          className="flex flex-wrap items-center justify-between gap-2 mb-2.5 cursor-pointer select-none"
        >
          <h3 className="text-xs font-semibold text-fg uppercase tracking-wide flex items-center gap-1.5">
            <Chevron id="schedule" />
            <Clock className="w-3.5 h-3.5 text-fg-muted" />
            Daily Automation Schedule (IST)
          </h3>
          <span className="text-[11px] text-fg-muted">
            ehomekart AMS · Auto-logged to Supabase
          </span>
        </div>

        {!collapsedSections['schedule'] && (
        <>
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-2">
          <div
            className={`rounded-lg border px-3 py-2 flex items-center justify-between text-xs ${
              todayResetLog
                ? 'bg-success-soft border-success/35 text-success'
                : missedResetToday
                ? 'bg-danger-soft border-danger/35 text-danger'
                : 'bg-subtle border-line text-fg-2'
            }`}
          >
            <div>
              <div className="font-bold">Daily Reset ({formatHm12(adsCfg.reset_window_start)}–{formatHm12(adsCfg.reset_window_end)})</div>
              <div className="text-[11px] opacity-80">All Enabled → Set budget to ₹{adsCfg.reset_budget}</div>
            </div>
            <span className="font-mono-num text-[11px] font-bold">
              {todayResetLog ? '✓ Done' : missedResetToday ? 'Missed' : `${formatHm12(adsCfg.reset_window_start)}`}
            </span>
          </div>

          {enabledRules.map((rule, rIdx) => {
            const isAct = curIstMin >= hmToMin(rule.from) && curIstMin <= hmToMin(rule.to);
            return (
              <div
                key={`${rule.label}-${rIdx}`}
                className={`rounded-lg border px-3 py-2 flex items-center justify-between text-xs ${
                  isAct
                    ? 'bg-warning-soft border-warning/45 text-warning ring-1 ring-amber-300/60'
                    : 'bg-subtle border-line text-fg-2'
                }`}
              >
                <div>
                  <div className="font-bold">{formatHm12(rule.from)}–{formatHm12(rule.to)} ({rule.label})</div>
                  <div className="text-[11px] opacity-80">Out of budget → +{rule.pct}% every 30 min</div>
                </div>
                <span className="font-mono-num text-[11px] font-bold">
                  {isAct ? '● ACTIVE' : `+${rule.pct}%`}
                </span>
              </div>
            );
          })}

          <div className="rounded-lg border border-info/35 bg-info-soft text-info px-3 py-2 flex items-center justify-between text-xs">
            <div>
              <div className="font-bold">Every {adsCfg.portfolio_interval_hrs}h · Portfolios</div>
              <div className="text-[11px] opacity-80">Out of budget → +₹{adsCfg.portfolio_inc}</div>
            </div>
            <span className="font-mono-num text-[11px] font-bold">+₹{adsCfg.portfolio_inc}</span>
          </div>
        </div>

        {/* Manual Schedule Override Controls */}
        <div className="mt-3 pt-2.5 border-t border-line flex flex-wrap items-center justify-between gap-2">
          <span className="text-[11px] font-semibold text-fg-2 flex items-center gap-1.5">
            <Play className="w-3.5 h-3.5 text-accent-text" />
            Manual Override (Run Instantly Without Waiting for Schedule):
          </span>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={busyMode !== null || pendingRunMode !== null}
              onClick={() => runAdsInstant('boost')}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-accent hover:bg-orange-700 disabled:opacity-50 text-on-accent text-[11px] font-bold cursor-pointer shadow-2xs"
            >
              <Zap className={`w-3.5 h-3.5 ${pendingRunMode === 'boost' ? 'animate-spin' : ''}`} />
              <span>
                {busyMode === 'boost'
                  ? 'Starting...'
                  : pendingRunMode === 'boost'
                  ? 'Running Boost...'
                  : `Boost OOB Now (+${activePct}%)`}
              </span>
            </button>

            <button
              type="button"
              disabled={busyMode !== null || pendingRunMode !== null}
              onClick={() => runAdsInstant('portfolio')}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-info hover:bg-purple-700 disabled:opacity-50 text-on-accent text-[11px] font-bold cursor-pointer shadow-2xs"
            >
              <Briefcase className={`w-3.5 h-3.5 ${pendingRunMode === 'portfolio' ? 'animate-spin' : ''}`} />
              <span>
                {busyMode === 'portfolio'
                  ? 'Starting...'
                  : pendingRunMode === 'portfolio'
                  ? 'Running Portfolio Check...'
                  : `Portfolio Check Now (+₹${adsCfg.portfolio_inc})`}
              </span>
            </button>

            <button
              type="button"
              disabled={busyMode !== null || pendingRunMode !== null}
              onClick={() => runAdsInstant('reset')}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-accent hover:bg-accent/90 disabled:opacity-50 text-on-accent text-[11px] font-bold cursor-pointer shadow-2xs"
            >
              <Moon className={`w-3.5 h-3.5 ${pendingRunMode === 'reset' ? 'animate-spin' : ''}`} />
              <span>
                {busyMode === 'reset'
                  ? 'Resetting...'
                  : pendingRunMode === 'reset'
                  ? 'Running Reset...'
                  : `Reset ₹${adsCfg.reset_budget} Now`}
              </span>
            </button>
          </div>
        </div>

        {overrideMsg && (
          <div
            className={`mt-2.5 rounded-lg border px-3 py-2 text-xs flex items-center justify-between gap-2 ${
              overrideMsg.tone === 'ok'
                ? 'bg-success-soft border-success/35 text-success'
                : 'bg-danger-soft border-danger/35 text-danger'
            }`}
          >
            <span>{overrideMsg.text}</span>
            <button
              type="button"
              onClick={() => setOverrideMsg(null)}
              className="font-semibold underline cursor-pointer shrink-0"
            >
              Dismiss
            </button>
          </div>
        )}

        <div className="mt-2.5">
          <LiveRunnerBanner
            session={session ?? null}
            isDemoMode={isDemoMode}
            category="ads"
            activeTrigger={activeTrigger}
            latestLog={latestLog}
            onRunSettled={() => onRefreshLogs?.()}
            onClearTrigger={() => setActiveTrigger(null)}
          />
        </div>
        </>
        )}
      </section>

      {/* Activity Log of the Day */}
      <section className="bg-card rounded-xl border border-line shadow-2xs overflow-hidden">
        <div className="px-4 py-3 border-b border-line flex flex-wrap items-center justify-between gap-2">
          <div
            onClick={() => toggleSection('activity_log')}
            className="cursor-pointer select-none"
          >
            <h2 className="text-sm font-semibold text-fg flex items-center gap-1.5">
              <Chevron id="activity_log" />
              Amazon Ads Budget Log ({filteredLogs.length})
            </h2>
            <p className="text-[11px] text-fg-muted">
              Every 12:01 AM reset & 30-minute out-of-budget adjustment recorded automatically
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={onOpenPhoneLogin}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-accent-soft hover:bg-accent-soft text-accent-text border border-accent/35 text-[11px] font-semibold cursor-pointer"
            >
              <Smartphone className="w-3.5 h-3.5" />
              Phone Re-Login
            </button>
            <div className="inline-flex rounded-lg bg-subtle p-0.5 border border-line text-[11px] font-medium">
            {(
              [
                ['today', 'Today'],
                ['yesterday', 'Yesterday'],
                ['7d', 'Last 7 Days'],
              ] as [LogWindow, string][]
            ).map(([k, lbl]) => (
              <button
                key={k}
                type="button"
                onClick={() => setWindowFilter(k)}
                className={`px-2.5 py-1 rounded-md cursor-pointer transition-colors ${
                  windowFilter === k
                    ? 'bg-accent text-on-accent shadow-xs'
                    : 'text-fg-2 hover:text-fg'
                }`}
              >
                {lbl}
              </button>
            ))}
            </div>
          </div>
        </div>

        {!collapsedSections['activity_log'] && (filteredLogs.length === 0 ? (
          <div className="py-10 px-4 text-center text-xs text-fg-muted">
            No Amazon Ads budget runs recorded for this day yet. Updates will appear here automatically after the next 30-minute or 12:01 AM IST run.
          </div>
        ) : (
          <>
            {/* Mobile Compact Cards */}
            <div className="md:hidden divide-y divide-line">
              {filteredLogs.map((log) => (
                <div key={log.id} className="p-3 space-y-1.5">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5">
                      <span className="font-mono-num font-bold text-xs text-fg">
                        {formatIstTime(log.run_at)}
                      </span>
                      {windowFilter === '7d' && (
                        <span className="text-[11px] text-fg-muted">
                          ({formatIstDateShort(log.run_date_ist)})
                        </span>
                      )}
                      <span
                        className={`px-1.5 py-0.5 rounded text-[11px] font-semibold ${
                          log.mode === 'reset'
                            ? 'bg-info-soft text-info'
                            : log.mode === 'portfolio'
                            ? 'bg-info-soft text-info'
                            : log.rule_label.includes('10%')
                            ? 'bg-warning-soft text-warning'
                            : 'bg-accent-soft text-accent-text'
                        }`}
                      >
                        {log.rule_label}
                      </span>
                    </div>
                    {renderStatusBadge(log.status, log.dry_run)}
                  </div>

                  <div className="flex items-center justify-between text-xs">
                    <span className="font-semibold text-fg">
                      {log.status === 'waiting_login' ? 'Cloud Login Screen' : log.budget_action}
                    </span>
                    <span className="font-mono-num font-bold text-fg">
                      {log.campaigns_count} campaigns
                    </span>
                  </div>

                  {log.message && (
                    <p className="text-[11px] text-fg-muted">{log.message}</p>
                  )}
                </div>
              ))}
            </div>

            {/* Desktop Table */}
            <div className="hidden md:block overflow-x-auto">
              <table className="w-full text-left border-collapse">
                <thead>
                  <tr className="bg-subtle border-b border-line text-[11px] font-semibold uppercase tracking-wider text-fg-muted">
                    <th className="py-2.5 pl-4 pr-2">Time (IST)</th>
                    <th className="py-2.5 px-2">Schedule Rule</th>
                    <th className="py-2.5 px-2">Action Applied</th>
                    <th className="py-2.5 px-2 text-right">Campaigns</th>
                    <th className="py-2.5 px-2">Status</th>
                    <th className="py-2.5 pl-2 pr-4">Details</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line text-xs">
                  {filteredLogs.map((log) => (
                    <tr key={log.id} className="hover:bg-subtle/70">
                      <td className="py-2.5 pl-4 pr-2 font-mono-num font-semibold text-fg whitespace-nowrap">
                        {formatIstTime(log.run_at)}
                        {windowFilter === '7d' && (
                          <span className="ml-1.5 text-[11px] font-normal text-fg-muted">
                            {formatIstDateShort(log.run_date_ist)}
                          </span>
                        )}
                      </td>
                      <td className="py-2.5 px-2 whitespace-nowrap">
                        <span
                          className={`px-2 py-0.5 rounded-full text-[11px] font-semibold ${
                            log.mode === 'reset'
                              ? 'bg-info-soft text-info'
                              : log.mode === 'portfolio'
                              ? 'bg-info-soft text-info'
                              : log.rule_label.includes('10%')
                              ? 'bg-warning-soft text-warning'
                              : 'bg-accent-soft text-accent-text'
                          }`}
                        >
                          {log.rule_label}
                        </span>
                      </td>
                      <td className="py-2.5 px-2 font-semibold text-fg whitespace-nowrap">
                        {log.status === 'waiting_login' ? 'Cloud Login Screen' : log.budget_action}
                      </td>
                      <td className="py-2.5 px-2 text-right font-mono-num font-bold text-fg tabular-nums">
                        {log.campaigns_count.toLocaleString('en-IN')}
                      </td>
                      <td className="py-2.5 px-2 whitespace-nowrap">
                        {renderStatusBadge(log.status, log.dry_run)}
                      </td>
                      <td className="py-2.5 pl-2 pr-4 text-[11px] text-fg-muted">
                        {log.message || '—'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        ))}
      </section>
    </div>
  );
};
