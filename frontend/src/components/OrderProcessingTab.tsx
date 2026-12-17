import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { Session } from '@supabase/supabase-js';
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  KeyRound,
  MinusCircle,
  Package,
  PauseCircle,
  Play,
  Plus,
  RefreshCw,
  Save,
  Smartphone,
  Truck,
  X,
} from 'lucide-react';
import type { AdsBudgetLog, OpsRun } from '../types';
import { fetchOpsRunsFromSupabase, supabase } from '../lib/supabase';
import { LiveRunnerBanner, type ActiveTriggerHint } from './LiveRunnerBanner';
import { LiveRunPanel } from './LiveRunPanel';
import {
  formatIstDateShort,
  formatIstTime,
  getIstDateStr,
  getIstHourMinute,
} from '../lib/logFilters';

export type ChannelKey = 'flex' | 'fc' | 'df' | 'flipkart';

interface DateSelection {
  today: boolean;
  tomorrow: boolean;
  future: boolean;
  future_date: string;
}

interface ChannelScheduleCfg {
  enabled: boolean;
  times: string[];
  dates: DateSelection;
}

interface OrderAutomationConfig {
  sellerflex_dates: DateSelection;
  channels: Record<ChannelKey, ChannelScheduleCfg>;
  kpi_snapshot: {
    updated_at: string | null;
    sellerflex?: {
      updated_at?: string;
      today?: number;
      tomorrow?: number;
      future?: number;
      prepull?: number;
      total?: number;
      future_dates?: { title: string; toBePicked: number; available: number }[];
    };
    oms_new?: Record<
      string,
      { total?: number; today?: number; tomorrow?: number; future?: number; batches?: number }
    >;
  };
  last_ran_slots?: Record<string, string>;
}

interface OrderProcessingTabProps {
  logs: AdsBudgetLog[];
  isLoading: boolean;
  isDemoMode: boolean;
  session: Session | null;
  onOpenPhoneLogin: () => void;
  onRefreshLogs: () => void;
  onWorkflowDispatched?: () => void;
}

type LogWindow = 'today' | 'yesterday' | '7d';
type StageFilter = 'all' | 'sellerflex' | 'flex' | 'df' | 'fc' | 'flipkart';

const CHANNEL_META: {
  key: ChannelKey;
  title: string;
  short: string;
  topBorder: string;
  pillCls: string;
  btnCls: string;
}[] = [
  {
    key: 'flex',
    title: 'Amazon Flex',
    short: 'Flex',
    topBorder: 'border-t-orange-500',
    pillCls: 'bg-orange-50 text-orange-700',
    btnCls: 'bg-orange-600 hover:bg-orange-700 text-white',
  },
  {
    key: 'df',
    title: 'Amazon DF',
    short: 'Amazon DF',
    topBorder: 'border-t-amber-500',
    pillCls: 'bg-amber-50 text-amber-700',
    btnCls: 'bg-amber-600 hover:bg-amber-700 text-white',
  },
  {
    key: 'fc',
    title: 'FirstCry (FC)',
    short: 'FirstCry',
    topBorder: 'border-t-pink-500',
    pillCls: 'bg-pink-50 text-pink-700',
    btnCls: 'bg-pink-600 hover:bg-pink-700 text-white',
  },
  {
    key: 'flipkart',
    title: 'Flipkart',
    short: 'Flipkart',
    topBorder: 'border-t-blue-500',
    pillCls: 'bg-blue-50 text-blue-700',
    btnCls: 'bg-blue-600 hover:bg-blue-700 text-white',
  },
];

function createDefaultConfig(): OrderAutomationConfig {
  return {
    sellerflex_dates: { today: true, tomorrow: false, future: false, future_date: '' },
    channels: {
      flex: {
        enabled: true,
        times: ['09:00', '11:00', '13:00', '13:45', '14:15', '14:45', '15:30', '15:45'],
        dates: { today: true, tomorrow: false, future: false, future_date: '' },
      },
      fc: {
        enabled: true,
        times: ['09:05'],
        dates: { today: true, tomorrow: true, future: false, future_date: '' },
      },
      df: {
        enabled: true,
        times: ['09:10', '13:00', '13:45'],
        dates: { today: true, tomorrow: true, future: false, future_date: '' },
      },
      flipkart: {
        enabled: true,
        times: ['09:15', '11:30', '13:45'],
        dates: { today: true, tomorrow: true, future: false, future_date: '' },
      },
    },
    kpi_snapshot: { updated_at: null, sellerflex: {}, oms_new: {} },
  };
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

function getNextScheduledSlot(times: string[], nowHm: string): string {
  if (!times || times.length === 0) return '—';
  const sorted = [...times].sort();
  const upcoming = sorted.find((t) => t > nowHm);
  return upcoming ? format12h(upcoming) : `${format12h(sorted[0])} (Tmr)`;
}

export const OrderProcessingTab: React.FC<OrderProcessingTabProps> = ({
  logs,
  isLoading,
  isDemoMode,
  session,
  onOpenPhoneLogin,
  onRefreshLogs,
  onWorkflowDispatched,
}) => {
  const [windowFilter, setWindowFilter] = useState<LogWindow>('today');
  const [stageFilter, setStageFilter] = useState<StageFilter>('all');
  const [config, setConfig] = useState<OrderAutomationConfig>(createDefaultConfig);
  const [newTimeInputs, setNewTimeInputs] = useState<Record<ChannelKey, string>>({
    flex: '16:30',
    fc: '13:00',
    df: '15:30',
    flipkart: '15:30',
  });
  const [hasGithubPat, setHasGithubPat] = useState<boolean>(true);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [pendingAction, setPendingAction] = useState<string | null>(null);
  const [pendingBaselineId, setPendingBaselineId] = useState<number>(0);
  const [dirtySchedule, setDirtySchedule] = useState<boolean>(false);
  const [actionBanner, setActionBanner] = useState<{ tone: 'ok' | 'err'; text: string } | null>(null);
  const [activeTrigger, setActiveTrigger] = useState<ActiveTriggerHint | null>(null);
  const [opsRuns, setOpsRuns] = useState<OpsRun[]>([]);
  const [selectedOpsRunId, setSelectedOpsRunId] = useState<number | null>(null);
  const pollTimerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const configRevRef = useRef<number>(0);
  const saveInFlightRef = useRef<number>(0);
  const saveChainRef = useRef<Promise<void>>(Promise.resolve());
  const pendingMetaRef = useRef<{ mode: string; accountKw?: string } | null>(null);

  const loadConfig = useCallback(async () => {
    if (isDemoMode || !session?.access_token) return;
    if (saveInFlightRef.current > 0) return;
    const revAtStart = configRevRef.current;
    try {
      const resp = await fetch('/api/order-actions', {
        headers: { Authorization: `Bearer ${session.access_token}` },
      });
      if (!resp.ok) return;
      const data = await resp.json();
      if (data?.config && revAtStart === configRevRef.current && saveInFlightRef.current === 0) {
        setConfig(data.config);
        setDirtySchedule(false);
      }
      if (typeof data?.hasGithubPat === 'boolean') setHasGithubPat(data.hasGithubPat);
    } catch {
      // ignore blip
    }
  }, [isDemoMode, session]);

  useEffect(() => {
    loadConfig();
  }, [loadConfig]);

  useEffect(() => {
    if (isDemoMode || !session || !supabase) return;
    let mounted = true;
    fetchOpsRunsFromSupabase(40).then((rows) => {
      if (mounted) setOpsRuns(rows);
    });
    const channel = supabase
      .channel('live-ops-runs-orders')
      .on(
        'postgres_changes',
        { event: '*', schema: 'public', table: 'ops_runs' },
        (payload) => {
          const row = payload.new as OpsRun | undefined;
          if (!row?.id) return;
          setOpsRuns((prev) => {
            const rest = prev.filter((r) => r.id !== row.id);
            return [row, ...rest]
              .sort((a, b) => new Date(b.started_at).getTime() - new Date(a.started_at).getTime())
              .slice(0, 40);
          });
          if (row.status === 'ok' || row.status === 'partial' || row.status === 'error') {
            if (saveInFlightRef.current === 0) loadConfig();
            onRefreshLogs();
          }
        }
      )
      .subscribe();
    return () => {
      mounted = false;
      supabase?.removeChannel(channel);
    };
  }, [isDemoMode, session, loadConfig, onRefreshLogs]);

  const latestLogId = logs[0]?.id || 0;
  useEffect(() => {
    // Keep KPI cards synced whenever a new Realtime log row lands (only if no local save is in-flight)
    if (latestLogId > 0 && saveInFlightRef.current === 0) {
      loadConfig();
    }
    if (!pendingAction) return;
    const expected = pendingMetaRef.current;
    const newer = logs.find((l) => {
      if (l.id <= pendingBaselineId) return false;
      if (!expected) return true;
      if (l.mode !== expected.mode) return false;
      if (expected.accountKw) {
        return String(l.account_name || '').toLowerCase().includes(expected.accountKw);
      }
      return true;
    });
    if (newer) {
      setPendingAction(null);
      pendingMetaRef.current = null;
      if (pollTimerRef.current) {
        clearInterval(pollTimerRef.current);
        pollTimerRef.current = null;
      }
      setActionBanner({
        tone: newer.status === 'error' ? 'err' : 'ok',
        text: `Completed: ${newer.account_name} — ${newer.message || newer.budget_action}`,
      });
    }
  }, [latestLogId, logs, pendingAction, pendingBaselineId, loadConfig]);

  useEffect(() => {
    return () => {
      if (pollTimerRef.current) clearInterval(pollTimerRef.current);
    };
  }, []);

  const callOrderApi = async (
    actionKey: string,
    payload: Record<string, unknown>,
    opts?: { silentBanner?: boolean }
  ) => {
    if (isDemoMode || !session?.access_token) {
      setActionBanner({ tone: 'err', text: 'Sign in with live Supabase mode to trigger Office PC actions.' });
      return;
    }
    const maxIdBefore = logs.reduce((m, l) => Math.max(m, l.id || 0), 0);
    setBusyAction(actionKey);
    if (!opts?.silentBanner) setActionBanner(null);

    const guessWorkflow = (key: string) => {
      if (key.startsWith('sellerflex')) return 'sellerflex_pick.yml';
      if (key === 'oms_sync') return 'oms_sync.yml';
      return 'oms_order_process.yml';
    };
    const friendlyLabel = (key: string, p: Record<string, unknown>) => {
      if (key === 'sellerflex_inspect') return 'Sync Seller Flex Panel';
      if (key === 'sellerflex_activate') return 'Activate Seller Flex Picklist';
      if (key === 'refresh_counts') return 'Refresh Available Counts';
      if (key === 'oms_sync') return 'Sync Portals & Sales';
      const ch = String(p.channel || '').toUpperCase();
      return p.dry_run ? `Dry-Run Test (${ch})` : `Process ${ch} Orders`;
    };
    const startedNow = Date.now();
    if (actionKey !== 'save_config') {
      setActiveTrigger({
        key: actionKey,
        label: friendlyLabel(actionKey, payload),
        workflow: guessWorkflow(actionKey),
        startedAt: startedNow,
      });
    }

    try {
      const resp = await fetch('/api/order-actions', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${session.access_token}`,
        },
        body: JSON.stringify(payload),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        if (actionKey !== 'save_config') setActiveTrigger(null);
        setActionBanner({
          tone: 'err',
          text: data?.message || data?.error || `Request failed (HTTP ${resp.status})`,
        });
        return;
      }
      if (actionKey !== 'save_config' && (data?.workflow || data?.mode === 'queue')) {
        setActiveTrigger({
          key: actionKey,
          label: friendlyLabel(actionKey, payload),
          workflow: data?.workflow ? String(data.workflow) : undefined,
          mode: data?.mode === 'queue' ? 'queue' : 'github',
          jobId: typeof data?.jobId === 'number' ? data.jobId : undefined,
          startedAt: startedNow,
        });
      }
      if (data?.config) {
        setConfig(data.config);
        setDirtySchedule(false);
      }
      if (!opts?.silentBanner && data?.message) {
        setActionBanner({ tone: 'ok', text: data.message });
      }
      if (actionKey !== 'save_config') {
        const ch = String(payload.channel || '').toLowerCase();
        const chKw =
          ch === 'fc' || ch === 'firstcry'
            ? 'firstcry'
            : ch === 'df'
            ? 'df'
            : ch === 'flipkart' || ch === 'fk'
            ? 'flipkart'
            : ch === 'flex'
            ? 'flex'
            : undefined;
        pendingMetaRef.current = {
          mode: actionKey.startsWith('sellerflex') ? 'sellerflex_pick' : 'oms_process',
          accountKw: chKw,
        };
        setPendingBaselineId(maxIdBefore);
        setPendingAction(actionKey);
        if (pollTimerRef.current) clearInterval(pollTimerRef.current);
        let ticks = 0;
        pollTimerRef.current = setInterval(() => {
          ticks += 1;
          onRefreshLogs();
          loadConfig();
          if (ticks >= 32) {
            if (pollTimerRef.current) {
              clearInterval(pollTimerRef.current);
              pollTimerRef.current = null;
            }
            pendingMetaRef.current = null;
            setPendingAction(null);
          }
        }, 5000);
      }
    } catch (err: unknown) {
      if (actionKey !== 'save_config') setActiveTrigger(null);
      setActionBanner({
        tone: 'err',
        text: err instanceof Error ? err.message : 'Network error.',
      });
    } finally {
      setBusyAction(null);
    }
  };

  const persistConfig = (nextCfg: OrderAutomationConfig, toastText?: string) => {
    const rev = ++configRevRef.current;
    setConfig(nextCfg);
    saveInFlightRef.current += 1;

    saveChainRef.current = saveChainRef.current
      .then(async () => {
        if (isDemoMode || !session?.access_token) return;
        const resp = await fetch('/api/order-actions', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            Authorization: `Bearer ${session.access_token}`,
          },
          body: JSON.stringify({
            action: 'save_config',
            sellerflex_dates: nextCfg.sellerflex_dates,
            channels: nextCfg.channels,
          }),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) {
          setActionBanner({
            tone: 'err',
            text: data?.message || data?.error || `Save failed (HTTP ${resp.status})`,
          });
          return;
        }
        if (data?.config && rev === configRevRef.current) {
          setConfig(data.config);
          setDirtySchedule(false);
          if (toastText) setActionBanner({ tone: 'ok', text: toastText });
        }
      })
      .catch((err: unknown) => {
        setActionBanner({
          tone: 'err',
          text: err instanceof Error ? err.message : 'Network error saving config.',
        });
      })
      .finally(() => {
        saveInFlightRef.current = Math.max(0, saveInFlightRef.current - 1);
      });
  };

  const triggerSyncFlexPanel = () => {
    callOrderApi('sellerflex_inspect', {
      action: 'sellerflex_inspect',
      sellerflex_dates: {
        today: true,
        tomorrow: true,
        future: true,
        future_date: config.sellerflex_dates.future_date || '',
      },
    });
    onWorkflowDispatched?.();
  };

  const now = new Date();
  const todayIst = getIstDateStr(now);
  const yesterdayIst = getIstDateStr(new Date(now.getTime() - 86400000));
  const sevenDaysAgoIst = getIstDateStr(new Date(now.getTime() - 6 * 86400000));
  const { hour: istHour, minute: istMin } = getIstHourMinute(now);
  const nowHm = `${String(istHour).padStart(2, '0')}:${String(istMin).padStart(2, '0')}`;

  const sfSnap = config.kpi_snapshot?.sellerflex || {};
  const omsSnap = config.kpi_snapshot?.oms_new || {};

  const sfToday = sfSnap.today ?? 0;
  const sfTomorrow = sfSnap.tomorrow ?? 0;
  const sfFuture = sfSnap.future ?? 0;
  const sfTotal = sfSnap.total ?? sfToday + sfTomorrow + sfFuture;

  const sfCheckedCount =
    (config.sellerflex_dates.today ? sfToday : 0) +
    (config.sellerflex_dates.tomorrow ? sfTomorrow : 0) +
    (config.sellerflex_dates.future ? sfFuture : 0);

  const todayLogs = useMemo(
    () => logs.filter((l) => l.run_date_ist === todayIst),
    [logs, todayIst]
  );

  const filteredLogs = useMemo(() => {
    return logs.filter((l) => {
      if (windowFilter === 'today' && l.run_date_ist !== todayIst) return false;
      if (windowFilter === 'yesterday' && l.run_date_ist !== yesterdayIst) return false;
      if (windowFilter === '7d' && l.run_date_ist < sevenDaysAgoIst) return false;

      const acct = `${l.account_name || ''} ${l.rule_label || ''}`.toLowerCase();
      if (stageFilter === 'sellerflex') return l.mode === 'sellerflex_pick';
      if (stageFilter === 'flex') return l.mode === 'oms_process' && acct.includes('flex');
      if (stageFilter === 'df') return l.mode === 'oms_process' && (acct.includes('df') || acct.includes('direct'));
      if (stageFilter === 'fc') return l.mode === 'oms_process' && acct.includes('firstcry');
      if (stageFilter === 'flipkart') return l.mode === 'oms_process' && acct.includes('flipkart');
      return true;
    });
  }, [logs, windowFilter, stageFilter, todayIst, yesterdayIst, sevenDaysAgoIst]);

  const getPackedTodayCount = (needle: string) =>
    todayLogs
      .filter(
        (l) =>
          l.mode === 'oms_process' &&
          !l.dry_run &&
          l.status === 'success' &&
          `${l.account_name} ${l.message || ''}`.toLowerCase().includes(needle)
      )
      .reduce((s, l) => s + (l.campaigns_count || 0), 0);

  const renderStatusBadge = (status: string, dryRun: boolean) => {
    if (status === 'error') {
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold bg-rose-50 text-rose-700">
          <AlertTriangle className="w-3 h-3" />
          Error
        </span>
      );
    }
    if (dryRun || status === 'dry_run') {
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold bg-blue-50 text-blue-700">
          Dry Run
        </span>
      );
    }
    if (status === 'success') {
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold bg-emerald-50 text-emerald-700">
          <CheckCircle2 className="w-3 h-3" />
          Processed
        </span>
      );
    }
    if (status === 'no_action') {
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold bg-slate-100 text-slate-600">
          <MinusCircle className="w-3 h-3" />
          0 Pending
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
    return (
      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold bg-rose-50 text-rose-700">
        <AlertTriangle className="w-3 h-3" />
        Error
      </span>
    );
  };

  return (
    <div className="space-y-3">
      {/* Compact Background Refresh & Action Strip */}
      <div className="bg-white rounded-xl border border-slate-200 px-3.5 py-2 flex flex-wrap items-center justify-between gap-2 shadow-2xs text-xs">
        <div className="flex flex-wrap items-center gap-2.5">
          <span className="inline-flex items-center gap-1.5 font-semibold text-slate-800">
            <span className="w-2 h-2 rounded-full bg-emerald-500 animate-pulse" />
            Auto Refresh: Every 30 min (Seller Flex Dry Run + OMS &amp; Portals Sync)
          </span>
          {sfSnap.updated_at && (
            <span className="text-[11px] font-mono-num text-slate-500">
              Counts updated {formatIstTime(sfSnap.updated_at)}
            </span>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            disabled={busyAction !== null || !hasGithubPat}
            onClick={() => callOrderApi('refresh_counts', { action: 'refresh_counts' })}
            className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-slate-50 hover:bg-slate-100 border border-slate-200 text-[11px] font-semibold text-slate-700 cursor-pointer disabled:opacity-50"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${busyAction === 'refresh_counts' ? 'animate-spin' : ''}`} />
            <span>{busyAction === 'refresh_counts' ? 'Scanning...' : 'Refresh Counts'}</span>
          </button>
          <button
            type="button"
            disabled={busyAction !== null || !hasGithubPat}
            onClick={() => callOrderApi('oms_sync', { action: 'oms_sync' })}
            className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-blue-50 hover:bg-blue-100 border border-blue-200 text-[11px] font-semibold text-blue-700 cursor-pointer disabled:opacity-50"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${busyAction === 'oms_sync' ? 'animate-spin' : ''}`} />
            <span>{busyAction === 'oms_sync' ? 'Syncing...' : 'Sync Portals'}</span>
          </button>
          <button
            type="button"
            onClick={onOpenPhoneLogin}
            className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-orange-50 hover:bg-orange-100 border border-orange-200 text-[11px] font-semibold text-orange-700 cursor-pointer"
          >
            <Smartphone className="w-3.5 h-3.5" />
            <span>Re-Login</span>
          </button>
        </div>
      </div>

      <LiveRunnerBanner
        session={session}
        isDemoMode={isDemoMode}
        category="orders"
        activeTrigger={activeTrigger}
        latestLog={logs[0] || null}
        opsRuns={opsRuns}
        onSelectOpsRun={(r) => setSelectedOpsRunId(r.id)}
        onRunSettled={() => {
          onRefreshLogs();
          loadConfig();
        }}
        onClearTrigger={() => setActiveTrigger(null)}
      />

      {actionBanner && (
        <div
          className={`rounded-xl border px-4 py-2.5 text-xs flex items-center justify-between gap-2 ${
            actionBanner.tone === 'ok'
              ? 'bg-emerald-50 border-emerald-200 text-emerald-900'
              : 'bg-rose-50 border-rose-200 text-rose-800'
          }`}
        >
          <span>{actionBanner.text}</span>
          <button
            type="button"
            onClick={() => setActionBanner(null)}
            className="font-semibold underline cursor-pointer shrink-0"
          >
            Dismiss
          </button>
        </div>
      )}

      {/* TOP 4 KPI CARDS: Orders Available to be Fetched */}
      <section className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
        {/* KPI 1: Seller Flex Ready to Fetch */}
        <div className="bg-white rounded-xl border border-slate-200 border-l-4 border-l-orange-500 p-3.5 shadow-2xs">
          <div className="flex items-center justify-between gap-2 text-xs font-medium text-slate-500">
            <span className="flex items-center gap-1.5">
              <Truck className="w-3.5 h-3.5 text-orange-500" />
              Seller Flex Ready to Fetch
            </span>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                disabled={busyAction !== null || !hasGithubPat}
                onClick={triggerSyncFlexPanel}
                title="Run Seller Flex dry-run to refresh Today / Tomorrow / Future counts"
                className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-orange-50 hover:bg-orange-100 border border-orange-200 text-[10px] font-semibold text-orange-700 cursor-pointer disabled:opacity-50"
              >
                <RefreshCw className={`w-2.5 h-2.5 ${busyAction === 'sellerflex_inspect' ? 'animate-spin' : ''}`} />
                <span>{busyAction === 'sellerflex_inspect' ? 'Syncing...' : 'Sync Flex'}</span>
              </button>
              <span className="px-2 py-0.5 rounded-full bg-orange-50 text-orange-700 text-[10px] font-bold">
                QNMP
              </span>
            </div>
          </div>
          <div className="mt-1.5 flex items-baseline gap-2">
            <span className="text-2xl font-bold text-slate-900 font-mono-num">
              {sfTotal}
            </span>
            <span className="text-[11px] text-slate-500">orders available</span>
          </div>
          <div className="mt-2 flex flex-wrap gap-1.5 text-[11px] font-mono-num">
            <span className="px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-700 font-semibold">
              Today: {sfToday}
            </span>
            <span className="px-1.5 py-0.5 rounded bg-blue-50 text-blue-700 font-semibold">
              Tmr: {sfTomorrow}
            </span>
            <span className="px-1.5 py-0.5 rounded bg-purple-50 text-purple-700 font-semibold">
              Fut: {sfFuture}
            </span>
          </div>
        </div>

        {/* KPI 2: Amazon DF Available */}
        <div className="bg-white rounded-xl border border-slate-200 border-l-4 border-l-amber-500 p-3.5 shadow-2xs">
          <div className="flex items-center justify-between text-xs font-medium text-slate-500">
            <span className="flex items-center gap-1.5">
              <Package className="w-3.5 h-3.5 text-amber-500" />
              Amazon DF Pending
            </span>
            <span className="px-2 py-0.5 rounded-full bg-amber-50 text-amber-700 text-[10px] font-bold">
              OMSGuru
            </span>
          </div>
          <div className="mt-1.5 flex items-baseline gap-2">
            <span className="text-2xl font-bold text-slate-900 font-mono-num">
              {omsSnap.df?.total ?? 0}
            </span>
            <span className="text-[11px] text-slate-500">New to fetch</span>
          </div>
          <p className="mt-2 text-[11px] text-slate-500 font-mono-num">
            Today: {omsSnap.df?.today ?? 0} · Tmr: {omsSnap.df?.tomorrow ?? 0} · Packed: {getPackedTodayCount('df') + getPackedTodayCount('direct')}
          </p>
        </div>

        {/* KPI 3: FirstCry Available */}
        <div className="bg-white rounded-xl border border-slate-200 border-l-4 border-l-pink-500 p-3.5 shadow-2xs">
          <div className="flex items-center justify-between text-xs font-medium text-slate-500">
            <span className="flex items-center gap-1.5">
              <Package className="w-3.5 h-3.5 text-pink-500" />
              FirstCry Pending
            </span>
            <span className="px-2 py-0.5 rounded-full bg-pink-50 text-pink-700 text-[10px] font-bold">
              OMSGuru
            </span>
          </div>
          <div className="mt-1.5 flex items-baseline gap-2">
            <span className="text-2xl font-bold text-slate-900 font-mono-num">
              {omsSnap.fc?.total ?? 0}
            </span>
            <span className="text-[11px] text-slate-500">New to fetch</span>
          </div>
          <p className="mt-2 text-[11px] text-slate-500 font-mono-num">
            Today: {omsSnap.fc?.today ?? 0} · Tmr: {omsSnap.fc?.tomorrow ?? 0} · Packed: {getPackedTodayCount('firstcry')}
          </p>
        </div>

        {/* KPI 4: Flipkart Available */}
        <div className="bg-white rounded-xl border border-slate-200 border-l-4 border-l-blue-500 p-3.5 shadow-2xs">
          <div className="flex items-center justify-between text-xs font-medium text-slate-500">
            <span className="flex items-center gap-1.5">
              <Package className="w-3.5 h-3.5 text-blue-600" />
              Flipkart Pending
            </span>
            <span className="px-2 py-0.5 rounded-full bg-blue-50 text-blue-700 text-[10px] font-bold">
              OMSGuru
            </span>
          </div>
          <div className="mt-1.5 flex items-baseline gap-2">
            <span className="text-2xl font-bold text-slate-900 font-mono-num">
              {omsSnap.flipkart?.total ?? 0}
            </span>
            <span className="text-[11px] text-slate-500">New to fetch</span>
          </div>
          <p className="mt-2 text-[11px] text-slate-500 font-mono-num">
            Today: {omsSnap.flipkart?.today ?? 0} · Tmr: {omsSnap.flipkart?.tomorrow ?? 0} · Packed: {getPackedTodayCount('flipkart')}
          </p>
        </div>
      </section>

      {/* STEP 1: SINGLE SELLER FLEX PICKLIST BAR WITH TODAY / TOMORROW / ANY FUTURE DATE */}
      <section className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-2xs space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-xs font-bold text-slate-900 uppercase tracking-wide flex items-center gap-1.5">
              <Truck className="w-3.5 h-3.5 text-teal-600" />
              Step 1 · Activate Seller Flex Picklist (QNMP)
            </h2>
            <p className="text-[11px] text-slate-500 mt-0.5">
              Select which date tiles to activate. Once activated, orders sync into OMSGuru in ~1–2 mins — meanwhile process DF / FirstCry / Flipkart below.
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
          <div className="flex flex-wrap items-center gap-2">
            <label className="inline-flex items-center gap-2 px-3 py-1.5 rounded-lg border border-slate-200 bg-slate-50 cursor-pointer select-none text-xs font-semibold min-h-[40px]">
              <input
                type="checkbox"
                checked={config.sellerflex_dates.today}
                onChange={(e) => {
                  const next = {
                    ...config,
                    sellerflex_dates: { ...config.sellerflex_dates, today: e.target.checked },
                  };
                  persistConfig(next);
                }}
                className="w-4 h-4 accent-teal-600"
              />
              <span>Today</span>
              <span className="px-1.5 py-0.5 rounded bg-emerald-100 text-emerald-800 text-[10px] font-mono-num">
                {sfToday} ord
              </span>
            </label>

            <label className="inline-flex items-center gap-2 px-3 py-1.5 rounded-lg border border-slate-200 bg-slate-50 cursor-pointer select-none text-xs font-semibold min-h-[40px]">
              <input
                type="checkbox"
                checked={config.sellerflex_dates.tomorrow}
                onChange={(e) => {
                  const next = {
                    ...config,
                    sellerflex_dates: { ...config.sellerflex_dates, tomorrow: e.target.checked },
                  };
                  persistConfig(next);
                }}
                className="w-4 h-4 accent-teal-600"
              />
              <span>Tomorrow</span>
              <span className="px-1.5 py-0.5 rounded bg-blue-100 text-blue-800 text-[10px] font-mono-num">
                {sfTomorrow} ord
              </span>
            </label>

            <div className="inline-flex flex-wrap items-center gap-2 px-3 py-1 rounded-lg border border-slate-200 bg-slate-50 min-h-[40px]">
              <label className="inline-flex items-center gap-2 cursor-pointer select-none text-xs font-semibold">
                <input
                  type="checkbox"
                  checked={config.sellerflex_dates.future}
                  onChange={(e) => {
                    const next = {
                      ...config,
                      sellerflex_dates: { ...config.sellerflex_dates, future: e.target.checked },
                    };
                    persistConfig(next);
                  }}
                  className="w-4 h-4 accent-teal-600"
                />
                <span>Any Future Date</span>
                <span className="px-1.5 py-0.5 rounded bg-purple-100 text-purple-800 text-[10px] font-mono-num">
                  {sfFuture} ord
                </span>
              </label>
              <input
                type="date"
                value={config.sellerflex_dates.future_date || ''}
                onChange={(e) => {
                  const next = {
                    ...config,
                    sellerflex_dates: { ...config.sellerflex_dates, future_date: e.target.value },
                  };
                  persistConfig(next);
                }}
                title="Optional specific future date (leave blank for all ready future dates)"
                className="text-[11px] font-mono-num rounded border border-slate-200 bg-white px-2 py-1 text-slate-700"
              />
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={busyAction !== null || !hasGithubPat}
              onClick={triggerSyncFlexPanel}
              className="min-h-[44px] inline-flex items-center justify-center gap-1.5 px-4 py-2 rounded-xl border border-orange-200 bg-orange-50 hover:bg-orange-100 disabled:opacity-50 text-orange-800 text-xs font-bold cursor-pointer transition-colors"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${busyAction === 'sellerflex_inspect' ? 'animate-spin' : ''}`} />
              <span>{busyAction === 'sellerflex_inspect' ? 'Syncing Flex...' : 'Sync Flex Counts'}</span>
            </button>
            <button
              type="button"
              disabled={
                busyAction !== null ||
                !hasGithubPat ||
                (!config.sellerflex_dates.today &&
                  !config.sellerflex_dates.tomorrow &&
                  !config.sellerflex_dates.future)
              }
              onClick={() =>
                callOrderApi('sellerflex_activate', {
                  action: 'sellerflex_activate',
                  sellerflex_dates: config.sellerflex_dates,
                })
              }
              className="min-h-[44px] inline-flex items-center justify-center gap-2 px-5 py-2 rounded-xl bg-teal-600 hover:bg-teal-700 disabled:opacity-50 text-white text-xs font-bold shadow-xs cursor-pointer transition-colors"
            >
              <Play className="w-3.5 h-3.5" />
              <span>
                {busyAction === 'sellerflex_activate'
                  ? 'Activating...'
                  : `Activate Seller Flex Picklist${sfCheckedCount > 0 ? ` (${sfCheckedCount} ord)` : ''}`}
              </span>
            </button>
          </div>
        </div>
      </section>

      {/* STEP 2: EDITABLE CHANNEL-WISE CHECK SCHEDULES + DATE CHECKBOXES + INSTANT PROCESS */}
      <section className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-2xs space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-xs font-bold text-slate-900 uppercase tracking-wide flex items-center gap-1.5">
              <Clock className="w-3.5 h-3.5 text-blue-600" />
              Step 2 · Channel Check Schedules &amp; Order Processing (Editable)
            </h2>
            <p className="text-[11px] text-slate-500 mt-0.5">
              Office PC runs each channel strictly at its saved IST times, packs matching Today/Tomorrow/Future SLA orders in OMSGuru, and saves bulk PDFs into timestamped Drive folders (<span className="font-mono-num font-semibold">YYYY-MM-DD\Channel_HH-MM</span>).
            </p>
          </div>
          {dirtySchedule && (
            <button
              type="button"
              disabled={busyAction !== null}
              onClick={() =>
                persistConfig(config, 'Saved channel schedules & date filters to Supabase.')
              }
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white text-xs font-bold cursor-pointer"
            >
              <Save className="w-3.5 h-3.5" />
              <span>Save Schedule</span>
            </button>
          )}
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-3">
          {CHANNEL_META.map((meta) => {
            const chCfg = config.channels[meta.key];
            const snap = omsSnap[meta.key] || {};
            const nextRunStr = getNextScheduledSlot(chCfg.times, nowHm);
            const procBusyKey = `oms_process_${meta.key}`;

            return (
              <div
                key={meta.key}
                className={`rounded-xl border border-slate-200 border-t-4 ${meta.topBorder} bg-white p-3 flex flex-col justify-between gap-2.5`}
              >
                <div className="space-y-2">
                  {/* Channel Header + Auto Toggle */}
                  <div className="flex items-center justify-between gap-1">
                    <div>
                      <div className="text-xs font-bold text-slate-900">{meta.title}</div>
                      <div className="text-[11px] text-slate-500 font-mono-num">
                        New: <b>{snap.total ?? 0}</b> · Next: {nextRunStr}
                      </div>
                    </div>
                    <button
                      type="button"
                      disabled={busyAction !== null}
                      onClick={() => {
                        const next = {
                          ...config,
                          channels: {
                            ...config.channels,
                            [meta.key]: { ...chCfg, enabled: !chCfg.enabled },
                          },
                        };
                        persistConfig(next);
                      }}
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

                  {/* Per-Channel Today / Tomorrow / Future Date Checkboxes */}
                  <div className="flex flex-wrap items-center gap-2 pt-1 border-t border-slate-100 text-[11px]">
                    {(['today', 'tomorrow', 'future'] as const).map((dk) => (
                      <label
                        key={dk}
                        className="inline-flex items-center gap-1 cursor-pointer select-none font-medium text-slate-700"
                      >
                        <input
                          type="checkbox"
                          checked={chCfg.dates[dk]}
                          onChange={(e) => {
                            const next = {
                              ...config,
                              channels: {
                                ...config.channels,
                                [meta.key]: {
                                  ...chCfg,
                                  dates: { ...chCfg.dates, [dk]: e.target.checked },
                                },
                              },
                            };
                            persistConfig(next);
                          }}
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
                      onChange={(e) => {
                        const next = {
                          ...config,
                          channels: {
                            ...config.channels,
                            [meta.key]: {
                              ...chCfg,
                              dates: { ...chCfg.dates, future_date: e.target.value },
                            },
                          },
                        };
                        persistConfig(next);
                      }}
                      className="w-full text-[11px] font-mono-num rounded border border-slate-200 bg-slate-50 px-2 py-1 text-slate-700"
                    />
                  )}

                  {/* Editable Schedule Time Chips */}
                  <div className="flex flex-wrap gap-1 pt-0.5">
                    {chCfg.times.map((t) => (
                      <span
                        key={t}
                        className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-slate-100 border border-slate-200 text-[11px] font-mono-num text-slate-800"
                      >
                        {format12h(t)}
                        <button
                          type="button"
                          title={`Remove ${format12h(t)}`}
                          onClick={() => {
                            const nextTimes = chCfg.times.filter((x) => x !== t);
                            const next = {
                              ...config,
                              channels: {
                                ...config.channels,
                                [meta.key]: { ...chCfg, times: nextTimes },
                              },
                            };
                            persistConfig(next);
                          }}
                          className="text-slate-400 hover:text-rose-600 cursor-pointer"
                        >
                          <X className="w-3 h-3" />
                        </button>
                      </span>
                    ))}
                  </div>

                  {/* Add Custom Time */}
                  <div className="flex items-center gap-1 pt-0.5">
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
                        if (!val) return;
                        const nextTimes = Array.from(new Set([...chCfg.times, val])).sort();
                        const next = {
                          ...config,
                          channels: {
                            ...config.channels,
                            [meta.key]: { ...chCfg, times: nextTimes },
                          },
                        };
                        persistConfig(next);
                      }}
                      className="inline-flex items-center gap-0.5 px-2 py-1 rounded border border-slate-200 bg-slate-50 hover:bg-slate-100 text-[11px] font-semibold text-slate-700 cursor-pointer"
                    >
                      <Plus className="w-3 h-3" /> Add
                    </button>
                  </div>
                </div>

                {/* Manual Instant Override Action */}
                <div className="pt-1 space-y-1">
                  <button
                    type="button"
                    disabled={busyAction !== null || !hasGithubPat}
                    onClick={() =>
                      callOrderApi(procBusyKey, {
                        action: 'oms_process',
                        channel: meta.key,
                        dates: chCfg.dates,
                        dry_run: false,
                      })
                    }
                    className={`w-full min-h-[38px] rounded-lg px-3 py-1.5 text-xs font-bold cursor-pointer disabled:opacity-50 transition-colors ${meta.btnCls}`}
                  >
                    {busyAction === procBusyKey
                      ? 'Queuing...'
                      : `Process ${meta.short} Now`}
                  </button>
                  <button
                    type="button"
                    disabled={busyAction !== null || !hasGithubPat}
                    onClick={() =>
                      callOrderApi(`${procBusyKey}_dry`, {
                        action: 'oms_process',
                        channel: meta.key,
                        dates: chCfg.dates,
                        dry_run: true,
                      })
                    }
                    className="w-full py-1 text-[11px] font-medium text-slate-500 hover:text-slate-800 cursor-pointer"
                  >
                    Dry-Run Test ({meta.short})
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      </section>

      {/* ORDER PROCESSING LOG */}
      <section className="bg-white rounded-xl border border-slate-200 shadow-2xs overflow-hidden">
        <div className="px-4 py-3 border-b border-slate-100 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold text-slate-900">
              Order Processing Log ({filteredLogs.length})
            </h2>
            <p className="text-[11px] text-slate-400">
              30-min Dry Runs, Seller Flex picklists &amp; OMSGuru Pack/Dispatch runs with timestamped Drive paths
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <div className="inline-flex rounded-lg bg-slate-100 p-0.5 border border-slate-200 text-[11px] font-medium overflow-x-auto max-w-full">
              {(
                [
                  ['all', 'All'],
                  ['sellerflex', 'Seller Flex'],
                  ['flex', 'Flex'],
                  ['df', 'DF'],
                  ['fc', 'FirstCry'],
                  ['flipkart', 'Flipkart'],
                ] as [StageFilter, string][]
              ).map(([k, lbl]) => (
                <button
                  key={k}
                  type="button"
                  onClick={() => setStageFilter(k)}
                  className={`px-2 py-1 rounded-md cursor-pointer transition-colors whitespace-nowrap ${
                    stageFilter === k
                      ? 'bg-white text-slate-900 shadow-xs'
                      : 'text-slate-600 hover:text-slate-900'
                  }`}
                >
                  {lbl}
                </button>
              ))}
            </div>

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
            No order processing runs recorded for this filter yet.
          </div>
        ) : (
          <>
            {/* Mobile Cards */}
            <div className="md:hidden divide-y divide-slate-100">
              {filteredLogs.map((log) => {
                const logMs = new Date(log.run_at).getTime();
                const matchedRun = opsRuns.find((r) => {
                  const rMs = new Date(r.finished_at || r.started_at).getTime();
                  if (Math.abs(rMs - logMs) > 180000) return false;
                  const acct = log.account_name.toLowerCase();
                  const ch = (r.channel || '').toLowerCase();
                  return !ch || acct.includes(ch) || ch.includes('oms') && acct.includes('oms');
                });
                return (
                <div
                  key={log.id}
                  onClick={() => matchedRun && setSelectedOpsRunId(matchedRun.id)}
                  className={`p-3 space-y-1.5 ${matchedRun ? 'cursor-pointer active:bg-slate-50' : ''}`}
                >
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
                          log.mode === 'sellerflex_pick'
                            ? 'bg-teal-50 text-teal-700'
                            : log.mode === 'oms_alert'
                            ? 'bg-rose-50 text-rose-700'
                            : 'bg-blue-50 text-blue-700'
                        }`}
                      >
                        {log.account_name}
                      </span>
                    </div>
                    <div className="flex items-center gap-1.5">
                      {matchedRun && (
                        <span className="text-[10px] font-semibold text-blue-700 underline">
                          Timeline
                        </span>
                      )}
                      {renderStatusBadge(log.status, log.dry_run)}
                    </div>
                  </div>

                  <div className="flex items-center justify-between text-xs">
                    <span className="font-semibold text-slate-800">{log.budget_action}</span>
                    <span className="font-mono-num font-bold text-slate-900">
                      {log.campaigns_count} orders
                    </span>
                  </div>

                  {log.message && <p className="text-[11px] text-slate-500 break-all">{log.message}</p>}
                </div>
              );
              })}
            </div>

            {/* Desktop Table */}
            <div className="hidden md:block overflow-x-auto">
              <table className="w-full text-left border-collapse">
                <thead>
                  <tr className="bg-slate-50 border-b border-slate-200 text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                    <th className="py-2.5 pl-4 pr-2">Time (IST)</th>
                    <th className="py-2.5 px-2">Stage</th>
                    <th className="py-2.5 px-2">Channel / Account</th>
                    <th className="py-2.5 px-2">Action Applied</th>
                    <th className="py-2.5 px-2 text-right">Orders</th>
                    <th className="py-2.5 px-2">Status</th>
                    <th className="py-2.5 pl-2 pr-4">Batch &amp; Google Drive Path</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100 text-xs">
                  {filteredLogs.map((log) => {
                    const logMs = new Date(log.run_at).getTime();
                    const matchedRun = opsRuns.find((r) => {
                      const rMs = new Date(r.finished_at || r.started_at).getTime();
                      if (Math.abs(rMs - logMs) > 180000) return false;
                      const acct = log.account_name.toLowerCase();
                      const ch = (r.channel || '').toLowerCase();
                      return !ch || acct.includes(ch) || (ch.includes('oms') && acct.includes('oms'));
                    });
                    return (
                    <tr
                      key={log.id}
                      onClick={() => matchedRun && setSelectedOpsRunId(matchedRun.id)}
                      className={`hover:bg-slate-50/70 ${matchedRun ? 'cursor-pointer' : ''}`}
                    >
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
                            log.mode === 'sellerflex_pick'
                              ? 'bg-teal-50 text-teal-700'
                              : log.mode === 'oms_alert'
                              ? 'bg-rose-50 text-rose-700'
                              : 'bg-blue-50 text-blue-700'
                          }`}
                        >
                          {log.rule_label}
                        </span>
                      </td>
                      <td className="py-2.5 px-2 text-slate-700 whitespace-nowrap font-medium">
                        {log.account_name}
                      </td>
                      <td className="py-2.5 px-2 font-semibold text-slate-800 whitespace-nowrap">
                        {log.budget_action}
                      </td>
                      <td className="py-2.5 px-2 text-right font-mono-num font-bold text-slate-900 tabular-nums">
                        {log.campaigns_count.toLocaleString('en-IN')}
                      </td>
                      <td className="py-2.5 px-2 whitespace-nowrap">
                        <div className="inline-flex items-center gap-1.5">
                          {renderStatusBadge(log.status, log.dry_run)}
                          {matchedRun && (
                            <span className="text-[10px] font-semibold text-blue-700 underline">
                              Timeline
                            </span>
                          )}
                        </div>
                      </td>
                      <td className="py-2.5 pl-2 pr-4 text-[11px] text-slate-500">
                        {log.message || '—'}
                      </td>
                    </tr>
                  );
                  })}
                </tbody>
              </table>
            </div>
          </>
        )}
      </section>

      {selectedOpsRunId !== null && (
        <LiveRunPanel
          run={opsRuns.find((r) => r.id === selectedOpsRunId) || null}
          onClose={() => setSelectedOpsRunId(null)}
        />
      )}
    </div>
  );
};
