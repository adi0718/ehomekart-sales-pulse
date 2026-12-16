import React, { useCallback, useEffect, useMemo, useState } from 'react';
import type { Session } from '@supabase/supabase-js';
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Clock,
  FolderOpen,
  KeyRound,
  MinusCircle,
  Package,
  Play,
  RefreshCw,
  Search,
  Smartphone,
  Truck,
  PauseCircle,
} from 'lucide-react';
import type { AdsBudgetLog } from '../types';
import {
  formatIstDateShort,
  formatIstTime,
  getIstDateStr,
} from '../lib/logFilters';

interface OrderAutomationConfig {
  auto_enabled: boolean;
  include_prepull: boolean;
  schedule_label: string;
  updated_at: string | null;
  updated_by: string | null;
}

interface OrderProcessingTabProps {
  logs: AdsBudgetLog[];
  isLoading: boolean;
  isDemoMode: boolean;
  session: Session | null;
  onOpenPhoneLogin: () => void;
  onRefreshLogs: () => void;
}

type LogWindow = 'today' | 'yesterday' | '7d';
type StageFilter = 'all' | 'sellerflex' | 'oms';

export const OrderProcessingTab: React.FC<OrderProcessingTabProps> = ({
  logs,
  isLoading,
  isDemoMode,
  session,
  onOpenPhoneLogin,
  onRefreshLogs,
}) => {
  const [windowFilter, setWindowFilter] = useState<LogWindow>('today');
  const [stageFilter, setStageFilter] = useState<StageFilter>('all');
  const [batchIdInput, setBatchIdInput] = useState('');
  const [selectedChannel, setSelectedChannel] = useState<'flex' | 'df' | 'firstcry'>('flex');

  const [config, setConfig] = useState<OrderAutomationConfig>({
    auto_enabled: true,
    include_prepull: false,
    schedule_label: 'Every 30 min (9:30 AM – 8:00 PM IST)',
    updated_at: null,
    updated_by: null,
  });
  const [hasGithubPat, setHasGithubPat] = useState<boolean>(true);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [actionBanner, setActionBanner] = useState<{ tone: 'ok' | 'err'; text: string } | null>(null);

  const loadConfig = useCallback(async () => {
    if (isDemoMode || !session?.access_token) return;
    try {
      const resp = await fetch('/api/order-actions', {
        headers: { Authorization: `Bearer ${session.access_token}` },
      });
      if (!resp.ok) return;
      const data = await resp.json();
      if (data?.config) setConfig(data.config);
      if (typeof data?.hasGithubPat === 'boolean') setHasGithubPat(data.hasGithubPat);
    } catch {
      // keep optimistic defaults cleanly
    }
  }, [isDemoMode, session]);

  useEffect(() => {
    loadConfig();
  }, [loadConfig]);

  const callOrderApi = async (actionKey: string, payload: Record<string, unknown>) => {
    if (isDemoMode || !session?.access_token) {
      setActionBanner({ tone: 'err', text: 'Sign in with live Supabase mode to trigger Office PC actions.' });
      return;
    }
    setBusyAction(actionKey);
    setActionBanner(null);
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
        setActionBanner({
          tone: 'err',
          text: data?.message || data?.error || `Request failed (HTTP ${resp.status})`,
        });
        return;
      }
      if (data?.config) setConfig(data.config);
      setActionBanner({ tone: 'ok', text: data?.message || 'Action queued on Office PC.' });
      setTimeout(() => {
        onRefreshLogs();
      }, 2500);
    } catch (err: unknown) {
      setActionBanner({
        tone: 'err',
        text: err instanceof Error ? err.message : 'Network error triggering action.',
      });
    } finally {
      setBusyAction(null);
    }
  };

  const now = new Date();
  const todayIst = getIstDateStr(now);
  const yesterdayIst = getIstDateStr(new Date(now.getTime() - 86400000));
  const sevenDaysAgoIst = getIstDateStr(new Date(now.getTime() - 6 * 86400000));

  const todayLogs = useMemo(
    () => logs.filter((l) => l.run_date_ist === todayIst && !l.dry_run),
    [logs, todayIst]
  );

  const todayFlexActivatedOrders = useMemo(
    () =>
      todayLogs
        .filter((l) => l.mode === 'sellerflex_pick' && l.status === 'success')
        .reduce((s, l) => s + (l.campaigns_count || 0), 0),
    [todayLogs]
  );

  const todayOmsRuns = useMemo(
    () => todayLogs.filter((l) => l.mode === 'oms_process' && l.status === 'success'),
    [todayLogs]
  );

  const todayOmsOrdersCount = useMemo(
    () => todayOmsRuns.reduce((s, l) => s + (l.campaigns_count || 0), 0),
    [todayOmsRuns]
  );

  const latestDrivePath = useMemo(() => {
    for (const l of logs) {
      const msg = l.message || '';
      const m = msg.match(/([A-Z]:\\My Drive\\ORDERS\\DAILY_PACKING_SLIPS\\[^\s.]+)/i);
      if (m) return m[1];
    }
    return '';
  }, [logs]);

  const latestLog = useMemo(() => logs.find((l) => !l.dry_run) || logs[0] || null, [logs]);

  const filteredLogs = useMemo(() => {
    return logs.filter((l) => {
      if (windowFilter === 'today' && l.run_date_ist !== todayIst) return false;
      if (windowFilter === 'yesterday' && l.run_date_ist !== yesterdayIst) return false;
      if (windowFilter === '7d' && l.run_date_ist < sevenDaysAgoIst) return false;

      if (stageFilter === 'sellerflex') return l.mode === 'sellerflex_pick';
      if (stageFilter === 'oms') return l.mode === 'oms_process' || l.mode === 'oms_alert';
      return true;
    });
  }, [logs, windowFilter, stageFilter, todayIst, yesterdayIst, sevenDaysAgoIst]);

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

      {/* Top 4 KPI Summary Cards */}
      <section className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
        {/* Card 1: Auto Schedule Switch */}
        <div className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-2xs">
          <div className="flex items-center justify-between text-xs font-medium text-slate-500">
            <span className="flex items-center gap-1.5">
              <Clock className="w-3.5 h-3.5 text-teal-600" />
              Auto Order Schedule
            </span>
            <button
              type="button"
              disabled={busyAction !== null}
              onClick={() =>
                callOrderApi('toggle_auto', {
                  action: 'set_auto_config',
                  auto_enabled: !config.auto_enabled,
                })
              }
              className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-bold cursor-pointer transition-colors ${
                config.auto_enabled
                  ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                  : 'bg-amber-50 text-amber-700 border border-amber-200'
              }`}
            >
              {config.auto_enabled ? (
                <>
                  <Play className="w-2.5 h-2.5" /> ON (Tap to Pause)
                </>
              ) : (
                <>
                  <PauseCircle className="w-2.5 h-2.5" /> PAUSED (Tap to Resume)
                </>
              )}
            </button>
          </div>
          <div className="mt-2 text-lg font-bold text-slate-900 font-mono-num">
            Every 30 min
          </div>
          <div className="mt-1 flex items-center justify-between gap-2 text-[11px] text-slate-500">
            <span>9:30 AM – 8:00 PM IST</span>
            <label className="inline-flex items-center gap-1 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={config.include_prepull}
                disabled={busyAction !== null}
                onChange={(e) =>
                  callOrderApi('toggle_prepull', {
                    action: 'set_auto_config',
                    include_prepull: e.target.checked,
                  })
                }
                className="rounded border-slate-300 text-teal-600"
              />
              <span>Pre-pull</span>
            </label>
          </div>
        </div>

        {/* Card 2: Seller Flex (QNMP) */}
        <div className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-2xs">
          <div className="flex items-center justify-between text-xs font-medium text-slate-500">
            <span className="flex items-center gap-1.5">
              <Truck className="w-3.5 h-3.5 text-teal-600" />
              Seller Flex (QNMP)
            </span>
            <span className="text-[11px] font-mono-num text-slate-400">Today</span>
          </div>
          <div className="mt-2 text-lg font-bold text-slate-900 font-mono-num">
            {todayFlexActivatedOrders} Orders Picked
          </div>
          <p className="mt-1 text-[11px] text-slate-500 truncate">
            {todayLogs.filter((l) => l.mode === 'sellerflex_pick' && l.status === 'success').length} picklist activation(s) today
          </p>
        </div>

        {/* Card 3: OMSGuru Bulk Pack & Dispatch */}
        <div className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-2xs">
          <div className="flex items-center justify-between text-xs font-medium text-slate-500">
            <span className="flex items-center gap-1.5">
              <Package className="w-3.5 h-3.5 text-blue-600" />
              OMSGuru Dispatched
            </span>
            <span className="text-[11px] font-mono-num text-slate-400">
              {todayOmsRuns.length} batch{todayOmsRuns.length === 1 ? '' : 'es'}
            </span>
          </div>
          <div className="mt-2 text-lg font-bold text-slate-900 font-mono-num">
            {todayOmsOrdersCount} Orders Ready
          </div>
          <p className="mt-1 text-[11px] text-slate-500 truncate">
            Bulk Pack + Dispatch → Ready to ship
          </p>
        </div>

        {/* Card 4: Latest Status & Drive Folder */}
        <div className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-2xs">
          <div className="flex items-center justify-between text-xs font-medium text-slate-500">
            <span className="flex items-center gap-1.5">
              <Activity className="w-3.5 h-3.5 text-emerald-600" />
              Latest Process Run
            </span>
            {latestLog && renderStatusBadge(latestLog.status, latestLog.dry_run)}
          </div>
          <div className="mt-2 text-lg font-bold text-slate-900 font-mono-num">
            {latestLog ? formatIstTime(latestLog.run_at) : isLoading ? 'Loading...' : 'No runs yet'}
          </div>
          <p className="mt-1 text-[11px] text-slate-500 truncate" title={latestDrivePath || latestLog?.message || ''}>
            {latestDrivePath ? `Drive: ${latestDrivePath.split('\\').slice(-2).join('\\')}` : latestLog?.message || 'Waiting for first order run'}
          </p>
        </div>
      </section>

      {/* Manual & Auto Pipeline Controls */}
      <section className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-2xs space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-xs font-semibold text-slate-800 uppercase tracking-wide flex items-center gap-1.5">
              <Play className="w-3.5 h-3.5 text-emerald-600" />
              Manual &amp; Scheduled Order Controls (Runs on Office PC)
            </h3>
            <p className="text-[11px] text-slate-500 mt-0.5">
              Multi-order batches download bulk merged PDFs (Labels, Invoices, Packing List) into timestamped Drive folders: <span className="font-mono-num font-semibold">YYYY-MM-DD\Amazon_Flex_HH-MM</span>
            </p>
          </div>
          <button
            type="button"
            onClick={onOpenPhoneLogin}
            className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-slate-50 hover:bg-slate-100 text-slate-700 border border-slate-200 text-[11px] font-semibold cursor-pointer"
          >
            <Smartphone className="w-3.5 h-3.5 text-orange-500" />
            Portal Re-Login
          </button>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2">
          {/* Action 1: Full End-to-End Pipeline */}
          <button
            type="button"
            disabled={busyAction !== null || !hasGithubPat}
            onClick={() =>
              callOrderApi('run_full_pipeline', {
                action: 'run_full_pipeline',
                include_prepull: config.include_prepull,
              })
            }
            className="min-h-[44px] flex items-center justify-center gap-2 px-3 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-700 disabled:opacity-50 text-white text-xs font-bold shadow-xs cursor-pointer transition-colors"
          >
            <Play className="w-3.5 h-3.5" />
            <span>{busyAction === 'run_full_pipeline' ? 'Starting...' : 'Run Full Pipeline Now'}</span>
          </button>

          {/* Action 2: Seller Flex Picklist Activate */}
          <button
            type="button"
            disabled={busyAction !== null || !hasGithubPat}
            onClick={() =>
              callOrderApi('sellerflex_activate', {
                action: 'sellerflex_activate',
                include_prepull: config.include_prepull,
              })
            }
            className="min-h-[44px] flex items-center justify-center gap-2 px-3 py-2 rounded-xl bg-teal-600 hover:bg-teal-700 disabled:opacity-50 text-white text-xs font-bold shadow-xs cursor-pointer transition-colors"
          >
            <Truck className="w-3.5 h-3.5" />
            <span>{busyAction === 'sellerflex_activate' ? 'Starting...' : 'Activate Seller Flex'}</span>
          </button>

          {/* Action 3: Seller Flex Dry-Run Inspect */}
          <button
            type="button"
            disabled={busyAction !== null || !hasGithubPat}
            onClick={() =>
              callOrderApi('sellerflex_inspect', {
                action: 'sellerflex_inspect',
                include_prepull: config.include_prepull,
              })
            }
            className="min-h-[44px] flex items-center justify-center gap-2 px-3 py-2 rounded-xl bg-slate-100 hover:bg-slate-200 disabled:opacity-50 text-slate-800 border border-slate-200 text-xs font-semibold cursor-pointer transition-colors"
          >
            <Search className="w-3.5 h-3.5 text-slate-600" />
            <span>{busyAction === 'sellerflex_inspect' ? 'Checking...' : 'Inspect Seller Flex (Dry Run)'}</span>
          </button>

          {/* Action 4: Sync OMSGuru + Channels */}
          <button
            type="button"
            disabled={busyAction !== null || !hasGithubPat}
            onClick={() => callOrderApi('oms_sync', { action: 'oms_sync' })}
            className="min-h-[44px] flex items-center justify-center gap-2 px-3 py-2 rounded-xl bg-blue-600 hover:bg-blue-700 disabled:opacity-50 text-white text-xs font-bold shadow-xs cursor-pointer transition-colors"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${busyAction === 'oms_sync' ? 'animate-spin' : ''}`} />
            <span>{busyAction === 'oms_sync' ? 'Syncing...' : 'Sync OMS + Portals'}</span>
          </button>
        </div>

        {/* Specific Channel / Explicit Batch Processor */}
        <div className="pt-2 border-t border-slate-100 flex flex-wrap items-center gap-2">
          <div className="inline-flex rounded-lg bg-slate-100 p-0.5 border border-slate-200 text-[11px] font-semibold">
            {(
              [
                ['flex', 'Amazon Flex', true],
                ['df', 'Amazon DF (Soon)', false],
                ['firstcry', 'FirstCry (Soon)', false],
              ] as const
            ).map(([chKey, chLabel, enabled]) => (
              <button
                key={chKey}
                type="button"
                disabled={!enabled}
                onClick={() => enabled && setSelectedChannel(chKey)}
                className={`px-2.5 py-1 rounded-md transition-colors ${
                  selectedChannel === chKey
                    ? 'bg-white text-slate-900 shadow-xs'
                    : enabled
                    ? 'text-slate-600 hover:text-slate-900 cursor-pointer'
                    : 'text-slate-400 cursor-not-allowed'
                }`}
              >
                {chLabel}
              </button>
            ))}
          </div>

          <input
            type="text"
            value={batchIdInput}
            onChange={(e) => setBatchIdInput(e.target.value)}
            placeholder="Optional Batch ID (blank = all pending)"
            className="min-h-[36px] flex-1 min-w-[200px] max-w-xs px-3 py-1.5 rounded-lg border border-slate-200 bg-slate-50 text-xs font-mono-num text-slate-800 focus:outline-none focus:ring-2 focus:ring-blue-500/30"
          />

          <button
            type="button"
            disabled={busyAction !== null || !hasGithubPat}
            onClick={() =>
              callOrderApi('oms_process', {
                action: 'oms_process',
                channel: selectedChannel,
                batch_id: batchIdInput.trim(),
              })
            }
            className="min-h-[36px] inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg bg-slate-900 hover:bg-slate-800 disabled:opacity-50 text-white text-xs font-semibold cursor-pointer"
          >
            <FolderOpen className="w-3.5 h-3.5" />
            <span>
              {busyAction === 'oms_process'
                ? 'Queuing...'
                : batchIdInput.trim()
                ? `Pack & Download Batch ${batchIdInput.trim()}`
                : 'Pack & Download Pending Batches'}
            </span>
          </button>
        </div>
      </section>

      {/* Order Processing Activity Log */}
      <section className="bg-white rounded-xl border border-slate-200 shadow-2xs overflow-hidden">
        <div className="px-4 py-3 border-b border-slate-100 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold text-slate-900">
              Order Processing Log ({filteredLogs.length})
            </h2>
            <p className="text-[11px] text-slate-400">
              Separate log for Seller Flex picklists, OMSGuru Pack/Dispatch batches &amp; timestamped Drive slips
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <div className="inline-flex rounded-lg bg-slate-100 p-0.5 border border-slate-200 text-[11px] font-medium">
              {(
                [
                  ['all', 'All Stages'],
                  ['sellerflex', 'Seller Flex'],
                  ['oms', 'OMSGuru'],
                ] as [StageFilter, string][]
              ).map(([k, lbl]) => (
                <button
                  key={k}
                  type="button"
                  onClick={() => setStageFilter(k)}
                  className={`px-2 py-1 rounded-md cursor-pointer transition-colors ${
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
            No order processing runs recorded for this window yet. Tap a manual button above or wait for the next 30-min scheduled check.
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
                          log.mode === 'sellerflex_pick'
                            ? 'bg-teal-50 text-teal-700'
                            : log.mode === 'oms_alert'
                            ? 'bg-rose-50 text-rose-700'
                            : 'bg-blue-50 text-blue-700'
                        }`}
                      >
                        {log.rule_label}
                      </span>
                    </div>
                    {renderStatusBadge(log.status, log.dry_run)}
                  </div>

                  <div className="flex items-center justify-between text-xs">
                    <span className="font-semibold text-slate-800">{log.budget_action}</span>
                    <span className="font-mono-num font-bold text-slate-900">
                      {log.campaigns_count} orders
                    </span>
                  </div>

                  {log.message && <p className="text-[11px] text-slate-500 break-all">{log.message}</p>}
                </div>
              ))}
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
