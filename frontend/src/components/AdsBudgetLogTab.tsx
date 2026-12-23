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
} from 'lucide-react';
import type { AdsBudgetLog } from '../types';
import { LiveRunnerBanner, type ActiveTriggerHint } from './LiveRunnerBanner';
import { AdsRulesTable, type AdsBotConfig } from './AdsRulesTable';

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

  const runAdsInstant = async (mode: 'boost' | 'portfolio' | 'reset') => {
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
        body: JSON.stringify({ action: 'ads_run', mode, dry_run: false }),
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
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold bg-slate-100 text-slate-600">
          Dry Run
        </span>
      );
    }
    if (status === 'success') {
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold bg-emerald-50 text-emerald-700">
          <CheckCircle2 className="w-3 h-3" />
          Updated
        </span>
      );
    }
    if (status === 'no_action') {
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold bg-slate-100 text-slate-600">
          <MinusCircle className="w-3 h-3" />
          0 OOB
        </span>
      );
    }
    if (status === 'waiting_login') {
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold bg-amber-50 text-amber-700">
          <KeyRound className="w-3 h-3" />
          Waiting Login
        </span>
      );
    }
    if (status === 'AMS out of balance' || status === 'payment_failure') {
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold bg-rose-50 text-rose-700 border border-rose-200">
          <AlertTriangle className="w-3 h-3" />
          AMS out of balance
        </span>
      );
    }
    return (
      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold bg-rose-50 text-rose-700">
        <AlertTriangle className="w-3 h-3" />
        Error
      </span>
    );
  };

  return (
    <div className="space-y-3">
      {activeWaitingLog && (
        <div className="rounded-xl border border-emerald-300 bg-emerald-50 px-4 py-3 flex flex-wrap items-center justify-between gap-2 shadow-2xs">
          <div className="text-xs text-emerald-900">
            <div className="font-bold flex items-center gap-1.5">
              <KeyRound className="w-4 h-4 text-emerald-600" />
              Phone Cloud Login Ready (Expires in 4 mins)
            </div>
            <div className="text-[11px] text-emerald-800 mt-0.5">{activeWaitingLog.message}</div>
          </div>
          <button
            type="button"
            onClick={onOpenPhoneLogin}
            className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-bold cursor-pointer"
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
        <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-2.5 flex flex-wrap items-center justify-between gap-2">
          <div className="text-xs text-rose-800">
            <span className="font-bold">Latest Ads Bot Error:</span>{' '}
            <span>{latestLog.message || 'Amazon session needs refresh.'}</span>
          </div>
          <button
            type="button"
            onClick={onOpenPhoneLogin}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-700 text-white text-xs font-bold cursor-pointer"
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
        <div className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-2xs">
          <div className="flex items-center justify-between text-xs font-medium text-slate-500">
            <span className="flex items-center gap-1.5">
              <Moon className="w-3.5 h-3.5 text-indigo-500" />
              {formatHm12(adsCfg.reset_window_start)} Reset (₹{adsCfg.reset_budget})
            </span>
            {todayResetLog ? (
              <span className="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-emerald-50 text-emerald-700">
                Done Today
              </span>
            ) : missedResetToday ? (
              <span className="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-rose-50 text-rose-700">
                Missed Reset
              </span>
            ) : (
              <span className="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-amber-50 text-amber-700">
                Scheduled {formatHm12(adsCfg.reset_window_start)}
              </span>
            )}
          </div>
          <div
            className={`mt-2 text-lg font-bold font-mono-num ${
              missedResetToday ? 'text-rose-700' : 'text-slate-900'
            }`}
          >
            {todayResetLog
              ? `${formatIstTime(todayResetLog.run_at)} · ₹${adsCfg.reset_budget}`
              : missedResetToday
              ? 'Not Run Yet'
              : `Waiting ${formatHm12(adsCfg.reset_window_start)}`}
          </div>
          <p className="mt-1 text-[11px] text-slate-500 truncate">
            {todayResetLog
              ? `Reset ${todayResetLog.campaigns_count} enabled campaigns to ₹${adsCfg.reset_budget}`
              : `Clears Out-of-budget filter & sets all Enabled to ₹${adsCfg.reset_budget}`}
          </p>
        </div>

        {/* Card 2: Current Active Tiered Rule */}
        <div className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-2xs">
          <div className="flex items-center justify-between text-xs font-medium text-slate-500">
            <span className="flex items-center gap-1.5">
              <Zap className="w-3.5 h-3.5 text-orange-500" />
              Active 30m Boost Rule
            </span>
            <span className="px-2 py-0.5 rounded-full text-[10px] font-bold bg-orange-50 text-orange-700 font-mono-num">
              Next in {minsToNext30m}m
            </span>
          </div>
          <div className="mt-2 text-lg font-bold text-slate-900 font-mono-num">
            +{activePct}% every 30 min
          </div>
          <p className="mt-1 text-[11px] text-slate-500">
            {activeRuleLabel} (+{activePct}% on Out of budget)
          </p>
        </div>

        {/* Card 3: Updates Executed Today */}
        <div className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-2xs">
          <div className="flex items-center justify-between text-xs font-medium text-slate-500">
            <span className="flex items-center gap-1.5">
              <TrendingUp className="w-3.5 h-3.5 text-emerald-600" />
              Updates Today
            </span>
            <span className="text-[11px] font-mono-num text-slate-400">
              {todayLogs.length} runs
            </span>
          </div>
          <div className="mt-2 text-lg font-bold text-slate-900 font-mono-num">
            {todayBoostActions.length} Boosts · {totalCampaignsBoostedToday} Campaigns
          </div>
          <p className="mt-1 text-[11px] text-slate-500">
            Account: <span className="font-semibold text-slate-700">ehomekart AMS</span>
          </p>
        </div>

        {/* Card 4: Last Run Status */}
        <div className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-2xs">
          <div className="flex items-center justify-between text-xs font-medium text-slate-500">
            <span className="flex items-center gap-1.5">
              <Activity className="w-3.5 h-3.5 text-blue-600" />
              Latest Check Status
            </span>
            {latestLog && renderStatusBadge(latestLog.status, latestLog.dry_run)}
          </div>
          <div className="mt-2 text-lg font-bold text-slate-900 font-mono-num">
            {latestLog ? formatIstTime(latestLog.run_at) : isLoading ? 'Loading...' : 'No runs yet'}
          </div>
          <p className="mt-1 text-[11px] text-slate-500 truncate" title={latestLog?.message || ''}>
            {latestLog?.message || 'Cloud worker runs every 30 min & 12:01 AM IST'}
          </p>
        </div>
      </section>

      {/* Daily Automation Rule Schedule Bar */}
      <section className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-2xs">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-2.5">
          <h3 className="text-xs font-semibold text-slate-800 uppercase tracking-wide flex items-center gap-1.5">
            <Clock className="w-3.5 h-3.5 text-slate-500" />
            Daily Automation Schedule (IST)
          </h3>
          <span className="text-[11px] text-slate-400">
            ehomekart AMS · Auto-logged to Supabase
          </span>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-2">
          <div
            className={`rounded-lg border px-3 py-2 flex items-center justify-between text-xs ${
              todayResetLog
                ? 'bg-emerald-50/70 border-emerald-200 text-emerald-900'
                : missedResetToday
                ? 'bg-rose-50/70 border-rose-200 text-rose-900'
                : 'bg-slate-50 border-slate-200 text-slate-700'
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
                    ? 'bg-amber-50 border-amber-300 text-amber-900 ring-1 ring-amber-300/60'
                    : 'bg-slate-50 border-slate-200 text-slate-600'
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

          <div className="rounded-lg border border-purple-200 bg-purple-50/70 text-purple-900 px-3 py-2 flex items-center justify-between text-xs">
            <div>
              <div className="font-bold">Every {adsCfg.portfolio_interval_hrs}h · Portfolios</div>
              <div className="text-[11px] opacity-80">Out of budget → +₹{adsCfg.portfolio_inc}</div>
            </div>
            <span className="font-mono-num text-[11px] font-bold">+₹{adsCfg.portfolio_inc}</span>
          </div>
        </div>

        {/* Manual Schedule Override Controls */}
        <div className="mt-3 pt-2.5 border-t border-slate-100 flex flex-wrap items-center justify-between gap-2">
          <span className="text-[11px] font-semibold text-slate-600 flex items-center gap-1.5">
            <Play className="w-3.5 h-3.5 text-orange-500" />
            Manual Override (Run Instantly Without Waiting for Schedule):
          </span>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={busyMode !== null || pendingRunMode !== null}
              onClick={() => runAdsInstant('boost')}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-orange-600 hover:bg-orange-700 disabled:opacity-50 text-white text-[11px] font-bold cursor-pointer shadow-2xs"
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
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-purple-600 hover:bg-purple-700 disabled:opacity-50 text-white text-[11px] font-bold cursor-pointer shadow-2xs"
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
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 disabled:opacity-50 text-white text-[11px] font-bold cursor-pointer shadow-2xs"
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
                ? 'bg-emerald-50 border-emerald-200 text-emerald-900'
                : 'bg-rose-50 border-rose-200 text-rose-800'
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
      </section>

      {/* Activity Log of the Day */}
      <section className="bg-white rounded-xl border border-slate-200 shadow-2xs overflow-hidden">
        <div className="px-4 py-3 border-b border-slate-100 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold text-slate-900">
              Amazon Ads Budget Log ({filteredLogs.length})
            </h2>
            <p className="text-[11px] text-slate-400">
              Every 12:01 AM reset & 30-minute out-of-budget adjustment recorded automatically
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={onOpenPhoneLogin}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-orange-50 hover:bg-orange-100 text-orange-700 border border-orange-200 text-[11px] font-semibold cursor-pointer"
            >
              <Smartphone className="w-3.5 h-3.5" />
              Phone Re-Login
            </button>
            <div className="inline-flex rounded-lg bg-slate-100 p-0.5 border border-slate-200 text-[11px] font-medium">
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
                    ? 'bg-blue-600 text-white shadow-xs'
                    : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                {lbl}
              </button>
            ))}
            </div>
          </div>
        </div>

        {filteredLogs.length === 0 ? (
          <div className="py-10 px-4 text-center text-xs text-slate-400">
            No Amazon Ads budget runs recorded for this day yet. Updates will appear here automatically after the next 30-minute or 12:01 AM IST run.
          </div>
        ) : (
          <>
            {/* Mobile Compact Cards */}
            <div className="md:hidden divide-y divide-slate-100">
              {filteredLogs.map((log) => (
                <div key={log.id} className="p-3 space-y-1.5">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5">
                      <span className="font-mono-num font-bold text-xs text-slate-900">
                        {formatIstTime(log.run_at)}
                      </span>
                      {windowFilter === '7d' && (
                        <span className="text-[10px] text-slate-400">
                          ({formatIstDateShort(log.run_date_ist)})
                        </span>
                      )}
                      <span
                        className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${
                          log.mode === 'reset'
                            ? 'bg-indigo-50 text-indigo-700'
                            : log.mode === 'portfolio'
                            ? 'bg-purple-50 text-purple-700'
                            : log.rule_label.includes('10%')
                            ? 'bg-amber-50 text-amber-700'
                            : 'bg-orange-50 text-orange-700'
                        }`}
                      >
                        {log.rule_label}
                      </span>
                    </div>
                    {renderStatusBadge(log.status, log.dry_run)}
                  </div>

                  <div className="flex items-center justify-between text-xs">
                    <span className="font-semibold text-slate-800">
                      {log.status === 'waiting_login' ? 'Cloud Login Screen' : log.budget_action}
                    </span>
                    <span className="font-mono-num font-bold text-slate-900">
                      {log.campaigns_count} campaigns
                    </span>
                  </div>

                  {log.message && (
                    <p className="text-[11px] text-slate-500">{log.message}</p>
                  )}
                </div>
              ))}
            </div>

            {/* Desktop Table */}
            <div className="hidden md:block overflow-x-auto">
              <table className="w-full text-left border-collapse">
                <thead>
                  <tr className="bg-slate-50 border-b border-slate-200 text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                    <th className="py-2.5 pl-4 pr-2">Time (IST)</th>
                    <th className="py-2.5 px-2">Schedule Rule</th>
                    <th className="py-2.5 px-2">Action Applied</th>
                    <th className="py-2.5 px-2 text-right">Campaigns</th>
                    <th className="py-2.5 px-2">Status</th>
                    <th className="py-2.5 pl-2 pr-4">Details</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100 text-xs">
                  {filteredLogs.map((log) => (
                    <tr key={log.id} className="hover:bg-slate-50/70">
                      <td className="py-2.5 pl-4 pr-2 font-mono-num font-semibold text-slate-900 whitespace-nowrap">
                        {formatIstTime(log.run_at)}
                        {windowFilter === '7d' && (
                          <span className="ml-1.5 text-[10px] font-normal text-slate-400">
                            {formatIstDateShort(log.run_date_ist)}
                          </span>
                        )}
                      </td>
                      <td className="py-2.5 px-2 whitespace-nowrap">
                        <span
                          className={`px-2 py-0.5 rounded-full text-[10px] font-semibold ${
                            log.mode === 'reset'
                              ? 'bg-indigo-50 text-indigo-700'
                              : log.mode === 'portfolio'
                              ? 'bg-purple-50 text-purple-700'
                              : log.rule_label.includes('10%')
                              ? 'bg-amber-50 text-amber-700'
                              : 'bg-orange-50 text-orange-700'
                          }`}
                        >
                          {log.rule_label}
                        </span>
                      </td>
                      <td className="py-2.5 px-2 font-semibold text-slate-800 whitespace-nowrap">
                        {log.status === 'waiting_login' ? 'Cloud Login Screen' : log.budget_action}
                      </td>
                      <td className="py-2.5 px-2 text-right font-mono-num font-bold text-slate-900 tabular-nums">
                        {log.campaigns_count.toLocaleString('en-IN')}
                      </td>
                      <td className="py-2.5 px-2 whitespace-nowrap">
                        {renderStatusBadge(log.status, log.dry_run)}
                      </td>
                      <td className="py-2.5 pl-2 pr-4 text-[11px] text-slate-500">
                        {log.message || '—'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </section>
    </div>
  );
};
