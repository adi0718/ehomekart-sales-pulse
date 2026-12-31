import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { Session } from '@supabase/supabase-js';
import {
  AlertTriangle,
  CheckCircle2,
  Cpu,
  ExternalLink,
  Loader2,
  RefreshCw,
  X,
} from 'lucide-react';
import type { AdsBudgetLog, OpsJob, OpsRun, OpsWorker } from '../types';
import {
  fetchOpsJobsFromSupabase,
  fetchOpsRunsFromSupabase,
  fetchOpsWorkersFromSupabase,
  isPrintQueueJob,
  isPrintQueueRun,
  supabase,
} from '../lib/supabase';
import { LiveRunPanel, type LiveRunFallbackInfo } from './LiveRunPanel';

export interface ActiveTriggerHint {
  key: string;
  label: string;
  workflow?: string;
  mode?: 'queue' | 'github';
  jobId?: number;
  startedAt: number;
}

interface WorkflowStep {
  name: string;
  status: string;
  conclusion: string | null;
}

interface LiveWorkflowRun {
  id: number;
  workflow: string;
  label: string;
  category: string;
  display_title: string;
  status: string;
  conclusion: string | null;
  event: string;
  created_at: string;
  updated_at: string;
  run_started_at: string;
  html_url: string;
  runner_name: string | null;
  current_step: string | null;
  completed_steps: number;
  total_steps: number;
  failure_excerpt?: string | null;
  steps: WorkflowStep[];
}

interface LiveRunnerInfo {
  name: string;
  status: string;
  busy: boolean;
}

interface LiveRunnerBannerProps {
  session: Session | null;
  isDemoMode: boolean;
  category: 'orders' | 'ads' | 'print';
  activeTrigger: ActiveTriggerHint | null;
  latestLog: AdsBudgetLog | null;
  opsRuns?: OpsRun[];
  opsJobs?: OpsJob[];
  opsWorkers?: OpsWorker[];
  onSelectOpsRun?: (run: OpsRun) => void;
  onCancelJob?: (jobId: number, restart?: boolean) => void;
  busyCancelId?: number | null;
  onRunSettled?: () => void;
  onClearTrigger?: () => void;
}

function formatElapsed(secTotal: number): string {
  const s = Math.max(0, Math.floor(secTotal));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return m > 0 ? `${m}m ${String(r).padStart(2, '0')}s` : `${r}s`;
}

const LiveRunnerBannerInner: React.FC<LiveRunnerBannerProps> = ({
  session,
  isDemoMode,
  category,
  activeTrigger,
  latestLog,
  opsRuns: externalOpsRuns,
  opsJobs: externalOpsJobs,
  opsWorkers: externalOpsWorkers,
  onSelectOpsRun,
  onCancelJob,
  busyCancelId,
  onRunSettled,
  onClearTrigger,
}) => {
  const [runs, setRuns] = useState<LiveWorkflowRun[]>([]);
  const [internalOpsRuns, setInternalOpsRuns] = useState<OpsRun[]>([]);
  const [opsJobs, setOpsJobs] = useState<OpsJob[]>([]);
  const [opsWorkers, setOpsWorkers] = useState<OpsWorker[]>([]);
  const [runners, setRunners] = useState<LiveRunnerInfo[]>([]);
  const [nowMs, setNowMs] = useState<number>(() => Date.now());
  const [dismissedRunId, setDismissedRunId] = useState<number | null>(null);
  const [dismissedOpsRunIds, setDismissedOpsRunIds] = useState<number[]>(() => {
    try {
      const raw = localStorage.getItem('ehk_dismissed_ops_run_ids');
      const arr = raw ? JSON.parse(raw) : [];
      return Array.isArray(arr) ? arr.filter((x) => typeof x === 'number').slice(-200) : [];
    } catch {
      return [];
    }
  });
  const dismissOpsRuns = (ids: number[]) => {
    setDismissedOpsRunIds((prev) => {
      const next = Array.from(new Set([...prev, ...ids])).slice(-200);
      try {
        localStorage.setItem('ehk_dismissed_ops_run_ids', JSON.stringify(next));
      } catch {
        // ignore storage quota errors
      }
      return next;
    });
  };
  const [selectedInternalOpsRunId, setSelectedInternalOpsRunId] = useState<number | null>(null);
  const [selectedFallbackRun, setSelectedFallbackRun] = useState<LiveRunFallbackInfo | null>(null);
  const [isChecking, setIsChecking] = useState<boolean>(false);

  const prevActiveIdsRef = useRef<Set<number>>(new Set());
  const settleCallbackRef = useRef(onRunSettled);
  settleCallbackRef.current = onRunSettled;

  // Fallback Realtime subscription if parent did not pass opsRuns
  useEffect(() => {
    if (externalOpsRuns !== undefined || isDemoMode || !session || !supabase) return;
    let mounted = true;
    fetchOpsRunsFromSupabase(25).then((rows) => {
      if (mounted) setInternalOpsRuns(rows);
    });
    const ch = supabase
      .channel(`live-ops-runs-banner-${category}`)
      .on(
        'postgres_changes',
        { event: '*', schema: 'public', table: 'ops_runs' },
        (payload) => {
          const row = payload.new as OpsRun | undefined;
          if (!row?.id) return;
          setInternalOpsRuns((prev) => {
            const rest = prev.filter((r) => r.id !== row.id);
            return [row, ...rest]
              .sort((a, b) => new Date(b.started_at).getTime() - new Date(a.started_at).getTime())
              .slice(0, 25);
          });
          if (row.status === 'ok' || row.status === 'partial' || row.status === 'error') {
            settleCallbackRef.current?.();
          }
        }
      )
      .subscribe();
    return () => {
      mounted = false;
      supabase?.removeChannel(ch);
    };
  }, [externalOpsRuns, isDemoMode, session, category]);

  // Skip redundant Realtime subscription to ops_jobs & ops_workers when parent supplies them.
  useEffect(() => {
    if (
      externalOpsJobs !== undefined &&
      externalOpsWorkers !== undefined
    ) {
      return;
    }
    if (isDemoMode || !session || !supabase) return;
    let mounted = true;
    Promise.all([fetchOpsJobsFromSupabase(25), fetchOpsWorkersFromSupabase()]).then(([jRows, wRows]) => {
      if (!mounted) return;
      setOpsJobs(jRows);
      setOpsWorkers(wRows);
    });
    const ch = supabase
      .channel(`live-ops-queue-${category}`)
      .on(
        'postgres_changes',
        { event: '*', schema: 'public', table: 'ops_jobs' },
        (payload) => {
          const row = payload.new as OpsJob | undefined;
          if (!row?.id) return;
          setOpsJobs((prev) => {
            const rest = prev.filter((j) => j.id !== row.id);
            return [row, ...rest].sort((a, b) => b.id - a.id).slice(0, 25);
          });
        }
      )
      .on(
        'postgres_changes',
        { event: '*', schema: 'public', table: 'ops_workers' },
        (payload) => {
          const row = payload.new as OpsWorker | undefined;
          if (!row?.host) return;
          setOpsWorkers((prev) => {
            const rest = prev.filter((w) => w.host !== row.host);
            return [...rest, row].sort((a, b) => a.host.localeCompare(b.host));
          });
        }
      )
      .subscribe();
    return () => {
      mounted = false;
      supabase?.removeChannel(ch);
    };
  }, [externalOpsJobs, externalOpsWorkers, isDemoMode, session, category]);

  const effectiveOpsRuns = externalOpsRuns ?? internalOpsRuns;
  const effectiveOpsJobs = externalOpsJobs ?? opsJobs;
  const effectiveOpsWorkers = externalOpsWorkers ?? opsWorkers;
  const queuedOpsJobs = useMemo(
    () =>
      effectiveOpsJobs.filter((j) => {
        if (j.status !== 'queued') return false;
        if (category === 'print') return isPrintQueueJob(j);
        if (category === 'ads') return j.type === 'ads';
        return ['pick', 'process', 'scan', 'sync'].includes(j.type) && !isPrintQueueJob(j);
      }),
    [effectiveOpsJobs, category]
  );
  const relevantOpsRuns = useMemo(
    () =>
      effectiveOpsRuns.filter((r) => {
        if (category === 'print') return isPrintQueueRun(r);
        if (category === 'ads') return r.job_type === 'ads';
        return ['pick', 'process', 'scan', 'sync'].includes(r.job_type) && !isPrintQueueRun(r);
      }),
    [effectiveOpsRuns, category]
  );

  const activeOpsRuns = useMemo(
    () =>
      relevantOpsRuns.filter((r) => {
        if (r.status !== 'running' && r.status !== 'queued') return false;
        const hbMs = new Date(r.heartbeat_at || r.started_at).getTime();
        return Number.isNaN(hbMs) || nowMs - hbMs < 25 * 60 * 1000;
      }),
    [relevantOpsRuns, nowMs]
  );

  const recentOpsRuns = useMemo(() => {
    if (activeOpsRuns.length > 0) return [];
    const dismissedSet = new Set(dismissedOpsRunIds);
    const out: OpsRun[] = [];
    for (const r of relevantOpsRuns) {
      if (r.status === 'running' || r.status === 'queued') continue;
      if (dismissedSet.has(r.id)) continue;
      const finMs = new Date(r.finished_at || r.heartbeat_at || r.started_at).getTime();
      const ageSec = (nowMs - finMs) / 1000;
      const isBad = r.status === 'error' || r.status === 'partial' || r.status === 'cancelled';
      if (ageSec <= (isBad ? 600 : 90)) {
        out.push(r);
        if (out.length >= 4) break;
      }
    }
    return out;
  }, [activeOpsRuns.length, relevantOpsRuns, dismissedOpsRunIds, nowMs]);

  const handleOpenOpsRun = (r: OpsRun) => {
    if (onSelectOpsRun) onSelectOpsRun(r);
    else setSelectedInternalOpsRunId(r.id);
  };

  const relevantRuns = useMemo(
    () => runs.filter((r) => r.category === category || r.workflow === activeTrigger?.workflow),
    [runs, category, activeTrigger]
  );

  const activeRuns = useMemo(
    () => relevantRuns.filter((r) => r.status !== 'completed'),
    [relevantRuns]
  );

  const recentCompletedRun = useMemo(() => {
    if (activeRuns.length > 0) return null;
    const recentFailure = relevantRuns.find(
      (r) =>
        r.status === 'completed' &&
        (r.conclusion === 'failure' || r.conclusion === 'timed_out') &&
        r.id !== dismissedRunId &&
        (nowMs - new Date(r.updated_at || r.created_at).getTime()) / 1000 <= 600
    );
    if (recentFailure) return recentFailure;
    const candidate = relevantRuns.find((r) => r.status === 'completed');
    if (!candidate) return null;
    if (candidate.id === dismissedRunId) return null;
    const finishedAt = new Date(candidate.updated_at || candidate.created_at).getTime();
    const ageSec = (nowMs - finishedAt) / 1000;
    const matchesTrigger =
      activeTrigger &&
      (!activeTrigger.workflow || candidate.workflow === activeTrigger.workflow) &&
      new Date(candidate.created_at).getTime() >= activeTrigger.startedAt - 15000;
    const isFailure = candidate.conclusion === 'failure' || candidate.conclusion === 'timed_out';
    if (matchesTrigger || ageSec <= (isFailure ? 600 : 75)) return candidate;
    return null;
  }, [activeRuns.length, relevantRuns, dismissedRunId, nowMs, activeTrigger]);

  const fetchLive = useCallback(async () => {
    if (isDemoMode || !session?.access_token) return;
    setIsChecking(true);
    try {
      const resp = await fetch('/api/order-actions?live_runs=1&runs_only=1', {
        headers: { Authorization: `Bearer ${session.access_token}` },
      });
      if (!resp.ok) return;
      const data = await resp.json().catch(() => null);
      if (!data?.ok) return;
      const nextRuns: LiveWorkflowRun[] = Array.isArray(data.runs) ? data.runs : [];
      const nextRunners: LiveRunnerInfo[] = Array.isArray(data.runners) ? data.runners : [];

      const stillActive = new Set(
        nextRuns.filter((r) => r.status !== 'completed').map((r) => r.id)
      );
      let justCompleted = false;
      for (const prevId of prevActiveIdsRef.current) {
        if (!stillActive.has(prevId)) {
          justCompleted = true;
          break;
        }
      }
      prevActiveIdsRef.current = stillActive;

      setRuns(nextRuns);
      setRunners(nextRunners);
      if (justCompleted) {
        settleCallbackRef.current?.();
      }
    } catch {
      // ignore transient network blip
    } finally {
      setIsChecking(false);
    }
  }, [isDemoMode, session]);

  // Immediate fetch when mounted or when a button trigger fires
  useEffect(() => {
    fetchLive();
    if (!activeTrigger) return;
    const t1 = setTimeout(fetchLive, 1500);
    const t2 = setTimeout(fetchLive, 3500);
    return () => {
      clearTimeout(t1);
      clearTimeout(t2);
    };
  }, [fetchLive, activeTrigger]);

  // Clear dismissed run when a new trigger starts
  useEffect(() => {
    if (activeTrigger) setDismissedRunId(null);
  }, [activeTrigger]);

  const isExpectingTriggerRun = Boolean(
    activeTrigger &&
      nowMs - activeTrigger.startedAt < 90000 &&
      !relevantRuns.some(
        (r) =>
          (!activeTrigger.workflow || r.workflow === activeTrigger.workflow) &&
          new Date(r.created_at).getTime() >= activeTrigger.startedAt - 15000 &&
          r.status === 'completed'
      )
  );

  const onlineWorkers = effectiveOpsWorkers.filter((w) => {
    const hb = w.last_heartbeat_at ? new Date(w.last_heartbeat_at).getTime() : 0;
    return hb > 0 && nowMs - hb <= 120 * 1000 && w.status !== 'offline';
  });

  const isFastPolling =
    activeRuns.length > 0 || activeOpsRuns.length > 0 || queuedOpsJobs.length > 0 || isExpectingTriggerRun;

  // Avoid hammering GitHub Actions REST API when local ops_workers are online & handling jobs via Realtime.
  useEffect(() => {
    if (isDemoMode || !session?.access_token) return;
    const hasActiveGithubRun = activeRuns.length > 0 || isExpectingTriggerRun;
    const intervalMs = hasActiveGithubRun
      ? 5000
      : onlineWorkers.length > 0
      ? isFastPolling
        ? 30000
        : 120000
      : isFastPolling
      ? 10000
      : 30000;
    const timer = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return;
      fetchLive();
    }, intervalMs);
    return () => clearInterval(timer);
  }, [fetchLive, isDemoMode, session, isFastPolling, activeRuns.length, isExpectingTriggerRun, onlineWorkers.length]);

  // 1s live elapsed clock tick while active or recently finished
  useEffect(() => {
    if (!isFastPolling && !recentCompletedRun) return;
    const tick = setInterval(() => setNowMs(Date.now()), 1000);
    return () => clearInterval(tick);
  }, [isFastPolling, recentCompletedRun]);

  if (isDemoMode || !session?.access_token) return null;

  const onlineRunners = runners.filter((r) => r.status === 'online');
  const waitingForInitialGithubRow =
    isExpectingTriggerRun &&
    activeTrigger?.mode !== 'queue' &&
    activeRuns.length === 0 &&
    activeOpsRuns.length === 0 &&
    queuedOpsJobs.length === 0 &&
    !recentCompletedRun &&
    activeTrigger;

  const showExpandedCard =
    queuedOpsJobs.length > 0 ||
    activeOpsRuns.length > 0 ||
    recentOpsRuns.length > 0 ||
    activeRuns.length > 0 ||
    Boolean(waitingForInitialGithubRow) ||
    Boolean(recentCompletedRun);

  return (
    <div className="space-y-2">
      {/* Compact Live Office PC Worker Strip (hidden on Orders, Ads & Print tabs) */}
      {category !== 'orders' && category !== 'ads' && category !== 'print' && (
      <div className="bg-subtle/90 rounded-xl border border-line px-3.5 py-2 flex flex-wrap items-center justify-between gap-2 text-[11px]">
        <div className="flex flex-wrap items-center gap-2">
          <span className="inline-flex items-center gap-1.5 font-semibold text-fg-2">
            <Cpu className="w-3.5 h-3.5 text-fg-muted" />
            {opsWorkers.length > 0 ? 'Queue Workers:' : 'Office PC Runners:'}
          </span>
          {opsWorkers.length > 0 &&
            opsWorkers.map((w) => {
              const hb = w.last_heartbeat_at ? new Date(w.last_heartbeat_at).getTime() : 0;
              const isOnline = hb > 0 && nowMs - hb <= 120 * 1000 && w.status !== 'offline';
              const isBusy = isOnline && (w.status === 'busy' || Boolean(w.active_job_id));
              return (
                <span
                  key={`wk-${w.host}`}
                  className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full font-semibold font-mono-num border ${
                    !isOnline
                      ? 'bg-danger-soft text-danger border-danger/35'
                      : isBusy
                      ? 'bg-warning-soft text-warning border-warning/45'
                      : 'bg-success-soft text-success border-success/35'
                  }`}
                >
                  <span
                    className={`w-1.5 h-1.5 rounded-full ${
                      !isOnline ? 'bg-danger' : isBusy ? 'bg-warning animate-ping' : 'bg-success'
                    }`}
                  />
                  {w.host}:{' '}
                  {!isOnline ? 'Offline' : isBusy ? `Job #${w.active_job_id || ''}` : 'Queue Ready'}
                </span>
              );
            })}
          {runners.length === 0 && opsWorkers.length === 0 ? (
            <span className="text-fg-muted">Checking status...</span>
          ) : (
            runners.map((rn) => (
              <span
                key={rn.name}
                className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full font-semibold font-mono-num border ${
                  rn.status !== 'online'
                    ? 'bg-danger-soft text-danger border-danger/35'
                    : rn.busy
                    ? 'bg-warning-soft text-warning border-warning/45'
                    : 'bg-success-soft text-success border-success/35'
                }`}
              >
                <span
                  className={`w-1.5 h-1.5 rounded-full ${
                    rn.status !== 'online'
                      ? 'bg-danger'
                      : rn.busy
                      ? 'bg-warning animate-ping'
                      : 'bg-success'
                  }`}
                />
                GH {rn.name}:{' '}
                {rn.status !== 'online' ? 'Offline' : rn.busy ? 'Running Job' : 'Ready'}
              </span>
            ))
          )}
          {onlineRunners.length === 0 && onlineWorkers.length === 0 && (runners.length > 0 || opsWorkers.length > 0) && (
            <span className="text-danger font-semibold">
              (Office PC appears offline — jobs will wait in queue until PC wakes)
            </span>
          )}
        </div>

        <button
          type="button"
          onClick={fetchLive}
          disabled={isChecking}
          className="inline-flex items-center gap-1 text-[11px] font-semibold text-fg-2 hover:text-fg cursor-pointer disabled:opacity-50 justify-end min-w-[74px] sm:min-w-[122px] whitespace-nowrap shrink-0"
          title="Check live GitHub Actions / Office PC queue right now"
        >
          <RefreshCw className={`w-3 h-3 ${isChecking ? 'animate-spin' : ''}`} />
          <span className="sm:hidden">{isChecking ? 'Syncing' : 'Refresh'}</span>
          <span className="hidden sm:inline">{isChecking ? 'Checking...' : 'Check Live Status'}</span>
        </button>
      </div>
      )}

      {/* Live Job Progress Tracker Card (visible whenever triggered, running, or just completed) */}
      {showExpandedCard && (
        <div className="space-y-2">
          {/* Queued Postgres ops_jobs waiting for pickup */}
          {queuedOpsJobs.map((qjob, idx) => {
            const waitSec = Math.max(0, (nowMs - new Date(qjob.created_at).getTime()) / 1000);
            return (
              <div
                key={`qjob-${qjob.id}`}
                className="rounded-xl border border-warning/35 bg-warning-soft px-4 py-2.5 text-xs text-warning shadow-2xs flex flex-wrap items-center justify-between gap-2"
              >
                <div className="flex flex-wrap items-center gap-2 font-bold">
                  <Loader2 className="w-4 h-4 text-warning animate-spin shrink-0" />
                  <span>
                    Queued #{qjob.id} · {(qjob.channel || qjob.type).toUpperCase()} ({qjob.type})
                  </span>
                  <span className="px-2 py-0.5 rounded-full text-[11px] font-bold bg-warning-soft text-warning">
                    Position {idx + 1} · waiting for free profile/worker
                  </span>
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  <span className="font-mono-num text-[11px] font-semibold text-warning">
                    {formatElapsed(waitSec)}
                  </span>
                  {onCancelJob && (
                    <>
                      <button
                        type="button"
                        disabled={busyCancelId === qjob.id}
                        onClick={() => onCancelJob(qjob.id, false)}
                        className="px-2 py-0.5 rounded border border-danger/35 bg-danger-soft hover:opacity-90 text-[11px] font-semibold text-danger cursor-pointer disabled:opacity-50"
                      >
                        {busyCancelId === qjob.id ? 'Stopping...' : 'Cancel'}
                      </button>
                      <button
                        type="button"
                        disabled={busyCancelId === qjob.id}
                        onClick={() => onCancelJob(qjob.id, true)}
                        className="px-2 py-0.5 rounded border border-warning/35 bg-card hover:opacity-90 text-[11px] font-semibold text-warning cursor-pointer disabled:opacity-50"
                      >
                        Restart
                      </button>
                    </>
                  )}
                </div>
              </div>
            );
          })}

          {/* Supabase Realtime ops_runs cards (clickable for Live Run Panel) */}
          {activeOpsRuns.map((orun) => {
            const elapsedSec = Math.max(0, (nowMs - new Date(orun.started_at).getTime()) / 1000);
            const prog = orun.progress_json || {};
            const stepsDone = Array.isArray(prog.steps) ? prog.steps.length : 0;
            return (
              <div
                key={`ops-${orun.id}`}
                role="button"
                tabIndex={0}
                onClick={() => handleOpenOpsRun(orun)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') handleOpenOpsRun(orun);
                }}
                className="rounded-xl border border-accent/35 bg-accent-soft hover:bg-accent-soft/80 transition-colors px-4 py-3 text-xs text-accent-text shadow-2xs space-y-1.5 cursor-pointer"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2 font-bold">
                    <Loader2 className="w-4 h-4 text-accent-text animate-spin shrink-0" />
                    <span>{orun.channel || orun.job_type.toUpperCase()}</span>
                    <span className="px-2 py-0.5 rounded-full text-[11px] font-bold bg-accent-soft text-accent-text">
                      {orun.current_step || orun.status}
                    </span>
                    <span className="text-[11px] font-medium text-accent-text">
                      on {orun.runner_host || 'Office PC'}
                    </span>
                  </div>
                  <div className="flex items-center gap-2.5">
                    <span className="font-mono-num text-[11px] font-bold">
                      {formatElapsed(elapsedSec)}
                    </span>
                    {onCancelJob && orun.job_id !== null && (
                      <>
                        <button
                          type="button"
                          disabled={busyCancelId === orun.job_id}
                          onClick={(e) => {
                            e.stopPropagation();
                            onCancelJob(orun.job_id as number, false);
                          }}
                          className="px-2 py-0.5 rounded border border-danger/35 bg-danger-soft hover:opacity-90 text-[11px] font-semibold text-danger cursor-pointer disabled:opacity-50"
                        >
                          {busyCancelId === orun.job_id ? 'Stopping...' : 'Cancel'}
                        </button>
                        <button
                          type="button"
                          disabled={busyCancelId === orun.job_id}
                          onClick={(e) => {
                            e.stopPropagation();
                            onCancelJob(orun.job_id as number, true);
                          }}
                          className="px-2 py-0.5 rounded border border-warning/35 bg-warning-soft hover:opacity-90 text-[11px] font-semibold text-warning cursor-pointer disabled:opacity-50"
                        >
                          Restart
                        </button>
                      </>
                    )}
                    <span className="text-[11px] font-semibold underline text-accent-text">
                      Timeline ({stepsDone}) →
                    </span>
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-2 text-[11px] text-accent-text">
                  {typeof prog.batch_name === 'string' && prog.batch_name.trim() && (
                    <span
                      onClick={(e) => e.stopPropagation()}
                      className="font-mono font-semibold px-1.5 py-0.5 rounded bg-card/80 border border-accent/35 text-fg select-all"
                    >
                      {prog.batch_name}
                    </span>
                  )}
                  {Array.isArray(prog.pending_picklists) &&
                    prog.pending_picklists.map((pl: Record<string, unknown>, idx: number) => {
                      const pid = String(pl?.picklist_id || '').trim();
                      if (!pid || pid === prog.batch_name) return null;
                      return (
                        <span
                          key={`${pid}-${idx}`}
                          onClick={(e) => e.stopPropagation()}
                          className="font-mono font-semibold px-1.5 py-0.5 rounded bg-card/80 border border-accent/35 text-fg select-all"
                        >
                          {pid}
                        </span>
                      );
                    })}
                  {typeof prog.ready === 'number' && <span>Ready: <b>{prog.ready}</b></span>}
                  {typeof prog.packed === 'number' && <span>Packed: <b>{prog.packed}</b></span>}
                  {typeof prog.new === 'number' && <span>New: <b>{prog.new}</b></span>}
                  {Array.isArray(prog.files) && prog.files.length > 0 && (
                    <span>Files: <b>{prog.files.length}</b></span>
                  )}
                </div>
              </div>
            );
          })}

          {recentOpsRuns.length > 1 && (
            <div className="flex justify-end">
              <button
                type="button"
                onClick={() => dismissOpsRuns(recentOpsRuns.map((r) => r.id))}
                className="text-[11px] font-semibold text-fg-2 hover:text-fg bg-card/90 hover:bg-card border border-line rounded-md px-2.5 py-0.5 cursor-pointer transition-colors"
              >
                Dismiss all ({recentOpsRuns.length})
              </button>
            </div>
          )}

          {recentOpsRuns.map((orun) => {
            const isOk = orun.status === 'ok';
            const isPartial = orun.status === 'partial';
            const startMs = new Date(orun.started_at).getTime();
            const endMs = new Date(orun.finished_at || orun.heartbeat_at || orun.started_at).getTime();
            const durSec = Math.max(1, (endMs - startMs) / 1000);
            const prog = orun.progress_json || {};
            return (
              <div
                key={`ops-done-${orun.id}`}
                role="button"
                tabIndex={0}
                onClick={() => handleOpenOpsRun(orun)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') handleOpenOpsRun(orun);
                }}
                className={`rounded-xl border px-4 py-2.5 text-xs flex flex-wrap items-center justify-between gap-2 shadow-2xs cursor-pointer transition-colors ${
                  isOk
                    ? 'border-success/35 bg-success-soft hover:bg-success-soft/80 text-success'
                    : isPartial
                    ? 'border-warning/35 bg-warning-soft hover:bg-warning-soft/80 text-warning'
                    : 'border-danger/35 bg-danger-soft hover:bg-danger-soft/80 text-danger'
                }`}
              >
                <div className="flex flex-wrap items-center gap-2 min-w-0">
                  {isOk ? (
                    <CheckCircle2 className="w-4 h-4 text-success shrink-0" />
                  ) : (
                    <AlertTriangle className={`w-4 h-4 shrink-0 ${isPartial ? 'text-warning' : 'text-danger'}`} />
                  )}
                  <span className="font-bold">{orun.channel || orun.job_type.toUpperCase()}</span>
                  <span
                    className={`px-2 py-0.5 rounded-full text-[11px] font-bold ${
                      isOk
                        ? 'bg-success-soft text-success'
                        : isPartial
                        ? 'bg-warning-soft text-warning'
                        : 'bg-danger-soft text-danger'
                    }`}
                  >
                    {orun.current_step || orun.status} · {orun.runner_host || 'Office PC'} · {formatElapsed(durSec)}
                  </span>
                  {Array.isArray(prog.emitted_files) && prog.emitted_files.length > 0 && (
                    <span className="text-[11px] font-mono truncate max-w-xs">
                      TO_PRINT: {prog.emitted_files.join(', ')}
                    </span>
                  )}
                  {orun.error_summary && (
                    <span className="text-[11px] font-medium truncate max-w-md">{orun.error_summary}</span>
                  )}
                </div>
                <div className="flex items-center gap-2.5 shrink-0">
                  <span className="text-[11px] font-semibold underline">Inspect Run →</span>
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      dismissOpsRuns([orun.id]);
                    }}
                    className="p-0.5 rounded hover:bg-black/5 cursor-pointer"
                    title="Dismiss"
                  >
                    <X className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
            );
          })}

          {waitingForInitialGithubRow && activeTrigger && (
            <div className="rounded-xl border border-accent/35 bg-accent-soft px-4 py-3 text-xs text-accent-text shadow-2xs space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2 font-bold">
                  <Loader2 className="w-4 h-4 text-accent-text animate-spin shrink-0" />
                  <span>{activeTrigger.label}</span>
                  <span className="px-2 py-0.5 rounded-full text-[11px] font-bold bg-accent-soft text-accent-text">
                    Dispatching to Office PC...
                  </span>
                </div>
                <span className="font-mono-num text-[11px] font-semibold text-accent-text">
                  Elapsed: {formatElapsed((nowMs - activeTrigger.startedAt) / 1000)}
                </span>
              </div>
              <div className="w-full h-1.5 rounded-full bg-accent-soft overflow-hidden">
                <div className="h-full w-1/3 bg-info rounded-full animate-pulse" />
              </div>
              <div className="text-[11px] text-accent-text">
                Signal sent to GitHub Actions — waiting ~2–5s for Office PC runner pickup...
              </div>
            </div>
          )}

          {activeRuns.map((run) => {
            const startedMs = new Date(run.run_started_at || run.created_at).getTime();
            const elapsedSec = Math.max(0, (nowMs - startedMs) / 1000);
            const isQueued = run.status === 'queued' || run.status === 'waiting';
            const totalSteps = Math.max(run.total_steps || 0, 1);
            const pct = isQueued
              ? 12
              : Math.min(95, Math.round(((run.completed_steps + 0.5) / totalSteps) * 100));

            return (
              <div
                key={run.id}
                role="button"
                tabIndex={0}
                onClick={() =>
                  setSelectedFallbackRun({
                    id: run.id,
                    label: run.label,
                    status: run.status,
                    conclusion: run.conclusion,
                    runner_name: run.runner_name,
                    current_step: run.current_step,
                    started_at: run.run_started_at || run.created_at,
                    updated_at: run.updated_at || run.created_at,
                    html_url: run.html_url,
                    failure_excerpt: run.failure_excerpt,
                    steps: run.steps,
                  })
                }
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    setSelectedFallbackRun({
                      id: run.id,
                      label: run.label,
                      status: run.status,
                      conclusion: run.conclusion,
                      runner_name: run.runner_name,
                      current_step: run.current_step,
                      started_at: run.run_started_at || run.created_at,
                      updated_at: run.updated_at || run.created_at,
                      html_url: run.html_url,
                      failure_excerpt: run.failure_excerpt,
                      steps: run.steps,
                    });
                  }
                }}
                className={`rounded-xl border px-4 py-3 text-xs shadow-2xs space-y-2 cursor-pointer ${
                  isQueued
                    ? 'border-warning/35 bg-warning-soft text-warning'
                    : 'border-accent/35 bg-accent-soft text-accent-text'
                }`}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2 font-bold">
                    <Loader2
                      className={`w-4 h-4 animate-spin shrink-0 ${
                        isQueued ? 'text-warning' : 'text-accent-text'
                      }`}
                    />
                    <span>{run.label}</span>
                    <span
                      className={`px-2 py-0.5 rounded-full text-[11px] font-bold ${
                        isQueued
                          ? 'bg-warning-soft text-warning'
                          : 'bg-accent-soft text-accent-text'
                      }`}
                    >
                      {isQueued
                        ? 'Queued · Waiting for Office PC...'
                        : `Running on ${run.runner_name || 'Office PC'}`}
                    </span>
                    {!isQueued && run.total_steps > 0 && (
                      <span className="font-mono-num text-[11px] font-semibold text-accent-text">
                        Step {Math.min(run.completed_steps + 1, run.total_steps)}/{run.total_steps}
                      </span>
                    )}
                  </div>

                  <div className="flex items-center gap-2.5">
                    <span className="font-mono-num text-[11px] font-bold">
                      {formatElapsed(elapsedSec)}
                    </span>
                    <a
                      href={run.html_url}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1 text-[11px] font-semibold underline opacity-80 hover:opacity-100"
                    >
                      Logs <ExternalLink className="w-3 h-3" />
                    </a>
                  </div>
                </div>

                {/* Progress Bar */}
                <div
                  className={`w-full h-1.5 rounded-full overflow-hidden ${
                    isQueued ? 'bg-warning-soft' : 'bg-accent-soft'
                  }`}
                >
                  <div
                    className={`h-full rounded-full transition-all duration-500 ${
                      isQueued ? 'bg-warning animate-pulse' : 'bg-accent'
                    }`}
                    style={{ width: `${pct}%` }}
                  />
                </div>

                {/* Live Step Chips */}
                {run.steps.length > 0 ? (
                  <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                    {run.steps.map((st, idx) => {
                      const done = st.status === 'completed';
                      const active = st.status === 'in_progress';
                      return (
                        <span
                          key={`${st.name}-${idx}`}
                          className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md font-medium border ${
                            done
                              ? 'bg-success-soft text-success border-success/35'
                              : active
                              ? 'bg-card text-accent-text border-blue-400 font-bold shadow-2xs'
                              : 'bg-card/70 text-fg-muted border-line'
                          }`}
                        >
                          {done ? '✓' : active ? '⟳' : '○'} {st.name}
                        </span>
                      );
                    })}
                  </div>
                ) : (
                  <div className="text-[11px] opacity-80">
                    {isQueued
                      ? 'Waiting for runner pickup on Office PC...'
                      : 'Executing automation script on Office PC...'}
                  </div>
                )}
              </div>
            );
          })}

          {recentCompletedRun && (() => {
            const isOk = recentCompletedRun.conclusion === 'success';
            const startedMs = new Date(
              recentCompletedRun.run_started_at || recentCompletedRun.created_at
            ).getTime();
            const finishedMs = new Date(
              recentCompletedRun.updated_at || recentCompletedRun.created_at
            ).getTime();
            const durSec = Math.max(1, (finishedMs - startedMs) / 1000);
            const logMatchesRecent =
              latestLog &&
              new Date(latestLog.run_at).getTime() >=
                new Date(recentCompletedRun.created_at).getTime() - 10000;

            return (
              <div
                role="button"
                tabIndex={0}
                onClick={() =>
                  setSelectedFallbackRun({
                    id: recentCompletedRun.id,
                    label: recentCompletedRun.label,
                    status: recentCompletedRun.status,
                    conclusion: recentCompletedRun.conclusion,
                    runner_name: recentCompletedRun.runner_name,
                    current_step: recentCompletedRun.current_step,
                    started_at: recentCompletedRun.run_started_at || recentCompletedRun.created_at,
                    updated_at: recentCompletedRun.updated_at || recentCompletedRun.created_at,
                    html_url: recentCompletedRun.html_url,
                    failure_excerpt: recentCompletedRun.failure_excerpt,
                    steps: recentCompletedRun.steps,
                  })
                }
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    setSelectedFallbackRun({
                      id: recentCompletedRun.id,
                      label: recentCompletedRun.label,
                      status: recentCompletedRun.status,
                      conclusion: recentCompletedRun.conclusion,
                      runner_name: recentCompletedRun.runner_name,
                      current_step: recentCompletedRun.current_step,
                      started_at: recentCompletedRun.run_started_at || recentCompletedRun.created_at,
                      updated_at: recentCompletedRun.updated_at || recentCompletedRun.created_at,
                      html_url: recentCompletedRun.html_url,
                      failure_excerpt: recentCompletedRun.failure_excerpt,
                      steps: recentCompletedRun.steps,
                    });
                  }
                }}
                className={`rounded-xl border px-4 py-2.5 text-xs flex flex-wrap items-center justify-between gap-2 shadow-2xs cursor-pointer ${
                  isOk
                    ? 'border-success/35 bg-success-soft text-success'
                    : 'border-danger/35 bg-danger-soft text-danger'
                }`}
              >
                <div className="flex flex-wrap items-center gap-2">
                  {isOk ? (
                    <CheckCircle2 className="w-4 h-4 text-success shrink-0" />
                  ) : (
                    <AlertTriangle className="w-4 h-4 text-danger shrink-0" />
                  )}
                  <span className="font-bold">{recentCompletedRun.label}</span>
                  <span
                    className={`px-2 py-0.5 rounded-full text-[11px] font-bold ${
                      isOk
                        ? 'bg-success-soft text-success'
                        : 'bg-danger-soft text-danger'
                    }`}
                  >
                    {isOk ? 'Completed' : `Finished (${recentCompletedRun.conclusion || 'error'})`} on{' '}
                    {recentCompletedRun.runner_name || 'Office PC'} in {formatElapsed(durSec)}
                  </span>
                  {logMatchesRecent && latestLog && (
                    <span className="text-[11px] opacity-90">
                      — {latestLog.budget_action}: {latestLog.message || latestLog.account_name}
                    </span>
                  )}
                  {!isOk && recentCompletedRun.failure_excerpt && (
                    <span className="text-[11px] font-mono bg-danger-soft text-danger px-2 py-0.5 rounded border border-danger/35">
                      {recentCompletedRun.failure_excerpt}
                    </span>
                  )}
                </div>

                <div className="flex items-center gap-3 shrink-0">
                  <a
                    href={recentCompletedRun.html_url}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 text-[11px] font-semibold underline opacity-80 hover:opacity-100"
                  >
                    Run Log <ExternalLink className="w-3 h-3" />
                  </a>
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      setDismissedRunId(recentCompletedRun.id);
                      onClearTrigger?.();
                    }}
                    className="p-0.5 rounded hover:bg-black/5 cursor-pointer"
                    title="Dismiss"
                  >
                    <X className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
            );
          })()}
        </div>
      )}

      {(selectedInternalOpsRunId !== null || selectedFallbackRun !== null) && (
        <LiveRunPanel
          run={
            selectedInternalOpsRunId !== null
              ? relevantOpsRuns.find((r) => r.id === selectedInternalOpsRunId) || null
              : null
          }
          fallbackRun={selectedFallbackRun}
          onClose={() => {
            setSelectedInternalOpsRunId(null);
            setSelectedFallbackRun(null);
          }}
        />
      )}
    </div>
  );
};

export const LiveRunnerBanner = React.memo(LiveRunnerBannerInner);
