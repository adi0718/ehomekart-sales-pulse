import React, { useMemo, useState } from 'react';
import { ChannelLogo } from './ChannelLogo';
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Cpu,
  History,
  Loader2,
  MinusCircle,
} from 'lucide-react';
import type { OpsJob, OpsRun } from '../types';
import { formatIstDateShort, formatIstTime, getIstDateStr } from '../lib/logFilters';
import { isPrintQueueJob, isPrintQueueRun } from '../lib/supabase';
import { isOrdersTabJob } from '../config/contracts';

interface OrdersJobHistoryProps {
  jobs: OpsJob[];
  runs: OpsRun[];
  onSelectRun: (run: OpsRun) => void;
  onCancelJob?: (jobId: number, restart?: boolean) => void;
  busyCancelId?: number | null;
  onLoadMore?: () => void;
  hasMore?: boolean;
  loadingMore?: boolean;
}

type ChannelFilter = 'all' | 'flex' | 'df' | 'fc' | 'flipkart';
type StatusFilter = 'all' | 'active' | 'ok' | 'partial' | 'error' | 'missed';
type LogCategoryTab = 'orders' | 'syncs';

function formatDur(startIso: string | null, endIso: string | null): string {
  if (!startIso) return '—';
  const s = new Date(startIso).getTime();
  const e = endIso ? new Date(endIso).getTime() : Date.now();
  if (Number.isNaN(s) || Number.isNaN(e)) return '—';
  const sec = Math.max(0, Math.floor((e - s) / 1000));
  const m = Math.floor(sec / 60);
  const rem = sec % 60;
  return m > 0 ? `${m}m ${rem}s` : `${rem}s`;
}

function renderJobStatusBadge(job: OpsJob) {
  if (job.resolved_by_job_id) {
    const fixedAt = job.resolved_at ? formatIstTime(job.resolved_at) : '';
    return (
      <span
        title={`Recovered automatically by Job #${job.resolved_by_job_id}`}
        className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-bold bg-success-soft text-success border border-success/35"
      >
        <CheckCircle2 className="w-3 h-3" /> Fixed{fixedAt ? ` at ${fixedAt}` : ''}
      </span>
    );
  }
  const status = job.status;
  switch (status) {
    case 'ok':
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-bold bg-success-soft text-success border border-success/35">
          <CheckCircle2 className="w-3 h-3" /> OK
        </span>
      );
    case 'partial':
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-bold bg-warning-soft text-warning border border-warning/35">
          <AlertTriangle className="w-3 h-3" /> Partial
        </span>
      );
    case 'running':
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-bold bg-accent-soft text-accent-text border border-accent/35">
          <Loader2 className="w-3 h-3 animate-spin" /> Running
        </span>
      );
    case 'queued':
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-bold bg-warning-soft text-warning border border-warning/35">
          <Clock className="w-3 h-3" /> Queued
        </span>
      );
    case 'missed':
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-bold bg-danger-soft text-danger border border-danger/35">
          <MinusCircle className="w-3 h-3" /> Missed
        </span>
      );
    default:
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-bold bg-danger-soft text-danger border border-danger/35">
          <AlertTriangle className="w-3 h-3" /> {status || 'Error'}
        </span>
      );
  }
}

function extractExactOmsBatchIds(job: OpsJob, run: OpsRun | undefined): string[] {
  const out: string[] = [];
  const push = (val: unknown) => {
    const s = String(val ?? '').trim();
    if (s && !out.includes(s)) out.push(s);
  };
  const prog = (run?.progress_json || {}) as Record<string, unknown>;
  push(prog.batch_name);
  if (Array.isArray(prog.batch_names)) {
    for (const bn of prog.batch_names) push(bn);
  }
  if (Array.isArray(prog.oms_batch_ids)) {
    for (const bn of prog.oms_batch_ids) push(bn);
  }
  if (Array.isArray(prog.pending_picklists)) {
    for (const pl of prog.pending_picklists) {
      if (pl && typeof pl === 'object') {
        push((pl as Record<string, unknown>).picklist_id);
      }
    }
  }
  if (out.length === 0 && job.params && typeof job.params === 'object') {
    const p = job.params as Record<string, unknown>;
    push(p.batch_name);
    if (p.batch_id) push(p.batch_id);
  }
  return out;
}

function summarizeRunResult(job: OpsJob, run: OpsRun | undefined): string {
  if (job.resolved_by_job_id) {
    const fixedAt = job.resolved_at ? formatIstTime(job.resolved_at) : '';
    const orig = run?.error_summary ? ` (was: ${run.error_summary.slice(0, 80)})` : '';
    return `Fixed${fixedAt ? ` at ${fixedAt}` : ''} by #${job.resolved_by_job_id}${orig}`;
  }
  if (run?.error_summary) return run.error_summary;
  const prog = run?.progress_json || {};
  const parts: string[] = [];
  if (run?.current_step) parts.push(run.current_step);
  if (typeof prog.ready === 'number') parts.push(`Ready ${prog.ready}`);
  if (typeof prog.packed === 'number') parts.push(`Packed ${prog.packed}`);
  if (
    (job.status === 'partial' || job.status === 'error') &&
    typeof prog.new === 'number' &&
    prog.new > 0
  ) {
    parts.push(`New ${prog.new} stuck`);
  }
  if (job.status === 'partial') {
    if (job.params?.pending_sync) {
      const attempt = Number(job.params?.retry_attempt || 1);
      parts.push(`Auto-retrying every 5m (#${attempt})`);
    } else if (typeof prog.skipped === 'number' && prog.skipped > 0) {
      parts.push(`${prog.skipped} skipped`);
    } else if (typeof prog.new === 'number' && prog.new > 0) {
      parts.push('Check OMSGuru / Retry');
    } else {
      parts.push('Partial — inspect run');
    }
  }
  if (Array.isArray(prog.emitted_files) && prog.emitted_files.length > 0) {
    parts.push(`${prog.emitted_files.length} packet(s)`);
  }
  if (parts.length > 0) return parts.join(' · ');
  if (job.status === 'missed') return 'Passed 45m catch-up window';
  return job.slot_key ? `Slot ${job.slot_key}` : '—';
}

const OrdersJobHistoryInner: React.FC<OrdersJobHistoryProps> = ({
  jobs,
  runs,
  onSelectRun,
  onCancelJob,
  busyCancelId,
  onLoadMore,
  hasMore = false,
  loadingMore = false,
}) => {
  const [logCategory, setLogCategory] = useState<LogCategoryTab>('orders');
  const [channelFilter, setChannelFilter] = useState<ChannelFilter>('all');
  const [statusFilter, setStatusFilter] = useState<StatusFilter>('all');
  const [visibleLimit, setVisibleLimit] = useState<number>(30);

  const runByJobId = useMemo(() => {
    const map = new Map<number, OpsRun>();
    for (const r of runs) {
      if (r.job_id !== null && !map.has(r.job_id)) {
        map.set(r.job_id, r);
      }
    }
    return map;
  }, [runs]);

  const allFilteredJobs = useMemo(() => {
    return jobs.filter((j) => {
      // Ads logs belong exclusively on the Ads Bot tab, never in Orders
      if (j.type === 'ads') return false;
      // Print Queue, Ads, and ASIN Health jobs belong in their own tabs, never in Orders -> Sync Logs
      const linkedRun = runByJobId.get(j.id);
      if (!isOrdersTabJob(j) || isPrintQueueJob(j) || (linkedRun && isPrintQueueRun(linkedRun))) return false;
      if (logCategory === 'orders') {
        if (j.type !== 'pick' && j.type !== 'process') return false;
      } else {
        if (j.type !== 'sync' && j.type !== 'scan') return false;
      }
      const ch = (j.channel || '').toLowerCase();
      if (channelFilter === 'flex' && ch !== 'flex' && ch !== 'sellerflex' && j.type !== 'pick') return false;
      if (channelFilter === 'df' && ch !== 'df') return false;
      if (channelFilter === 'fc' && ch !== 'fc') return false;
      if (channelFilter === 'flipkart' && ch !== 'flipkart') return false;

      if (statusFilter === 'active' && !['queued', 'running'].includes(j.status)) return false;
      if (statusFilter === 'ok' && j.status !== 'ok') return false;
      if (statusFilter === 'partial' && j.status !== 'partial') return false;
      if (statusFilter === 'error' && !['error', 'cancelled'].includes(j.status)) return false;
      if (statusFilter === 'missed' && j.status !== 'missed') return false;
      return true;
    });
  }, [jobs, runByJobId, logCategory, channelFilter, statusFilter]);

  const filteredJobs = useMemo(
    () => allFilteredJobs.slice(0, visibleLimit),
    [allFilteredJobs, visibleLimit]
  );
  const canLoadMore = allFilteredJobs.length > visibleLimit || hasMore;

  return (
    <section className="bg-card rounded-xl border border-line shadow-2xs overflow-hidden">
      <div className="px-4 py-3 border-b border-line flex flex-wrap items-center justify-between gap-2.5">
        <div>
          <h2 className="text-sm font-semibold text-fg flex items-center gap-1.5">
            <History className="w-4 h-4 text-fg-muted" />
            Job History ({filteredJobs.length})
          </h2>
          <p className="text-[11px] text-fg-muted">
            Last 20 queued &amp; scheduled runs — tap any row to open the Live Run Panel timeline &amp; logs
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex rounded-lg bg-subtle p-0.5 border border-line text-[11px] font-semibold">
            {(
              [
                ['orders', 'Order Processing'],
                ['syncs', 'Sync Logs'],
              ] as [LogCategoryTab, string][]
            ).map(([k, lbl]) => (
              <button
                key={k}
                type="button"
                onClick={() => setLogCategory(k)}
                className={`px-2.5 py-1 rounded-md cursor-pointer transition-colors whitespace-nowrap ${
                  logCategory === k
                    ? 'bg-accent text-on-accent shadow-xs'
                    : 'text-fg-2 hover:text-fg'
                }`}
              >
                {lbl}
              </button>
            ))}
          </div>

          <div className="inline-flex rounded-lg bg-subtle p-0.5 border border-line text-[11px] font-medium overflow-x-auto max-w-full">
            {(
              [
                ['all', 'All'],
                ['flex', 'Amazon Flex'],
                ['df', 'DF'],
                ['fc', 'FirstCry'],
                ['flipkart', 'Flipkart'],
              ] as [ChannelFilter, string][]
            ).map(([k, lbl]) => (
              <button
                key={k}
                type="button"
                onClick={() => setChannelFilter(k)}
                className={`inline-flex items-center gap-1 px-2 py-1 rounded-md cursor-pointer transition-colors whitespace-nowrap ${
                  channelFilter === k
                    ? 'bg-card text-fg ring-1 ring-line-strong shadow-xs'
                    : 'text-fg-2 hover:text-fg'
                }`}
              >
                {k !== 'all' && <ChannelLogo channel={k} showLabel={false} />}
                <span>{lbl}</span>
              </button>
            ))}
          </div>

          <div className="inline-flex rounded-lg bg-subtle p-0.5 border border-line text-[11px] font-medium">
            {(
              [
                ['all', 'All'],
                ['active', 'Active'],
                ['ok', 'OK'],
                ['partial', 'Partial'],
                ['error', 'Error'],
                ['missed', 'Missed'],
              ] as [StatusFilter, string][]
            ).map(([k, lbl]) => (
              <button
                key={k}
                type="button"
                onClick={() => setStatusFilter(k)}
                className={`px-2 py-1 rounded-md cursor-pointer transition-colors ${
                  statusFilter === k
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

      {filteredJobs.length === 0 ? (
        <div className="py-10 px-4 text-center text-xs text-fg-muted">
          No jobs match this filter yet.
        </div>
      ) : (
        <>
          {/* Mobile Cards */}
          <div className="md:hidden divide-y divide-line">
            {filteredJobs.map((job) => {
              const run = runByJobId.get(job.id);
              const ts = job.started_at || job.created_at;
              const batchIds = extractExactOmsBatchIds(job, run);
              return (
                <div
                  key={job.id}
                  onClick={() => run && onSelectRun(run)}
                  className={`p-3 space-y-1.5 ${run ? 'cursor-pointer active:bg-subtle' : ''}`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 min-w-0">
                      <span className="font-mono-num font-bold text-xs text-fg">
                        #{job.id} · {formatIstTime(ts)}
                      </span>
                      <span className="inline-flex items-center px-1.5 py-0.5 rounded bg-subtle border border-line">
                        <ChannelLogo channel={job.channel || job.type} />
                      </span>
                      <span className="px-1.5 py-0.5 rounded bg-accent-soft text-accent-text text-[11px] font-semibold">
                        {job.source}
                      </span>
                    </div>
                    {renderJobStatusBadge(job)}
                  </div>
                  {batchIds.length > 0 && (
                    <div className="flex flex-wrap items-center gap-1">
                      <span className="text-[10.5px] font-semibold text-fg-muted">OMS Batch:</span>
                      {batchIds.map((bid) => (
                        <span
                          key={bid}
                          onClick={(e) => e.stopPropagation()}
                          className="font-mono text-[11px] font-semibold px-1.5 py-0.5 rounded bg-subtle border border-line text-fg select-all"
                        >
                          {bid}
                        </span>
                      ))}
                    </div>
                  )}
                  <div className="text-[11px] text-fg-2 break-words">
                    {summarizeRunResult(job, run)}
                  </div>
                  <div className="flex items-center justify-between text-[11px] text-fg-muted">
                    <span>{job.requested_by || 'planner'} · {job.worker_host || 'unassigned'}</span>
                    <span className="font-mono-num">{formatDur(job.started_at || job.created_at, job.finished_at)}</span>
                  </div>
                  {(job.status === 'queued' || job.status === 'running') && onCancelJob && (
                    <div className="flex items-center gap-2 pt-1">
                      <button
                        type="button"
                        disabled={busyCancelId === job.id}
                        onClick={(e) => {
                          e.stopPropagation();
                          onCancelJob(job.id, false);
                        }}
                        className="px-2.5 py-1 rounded border border-danger/35 bg-danger-soft text-[11px] font-semibold text-danger cursor-pointer disabled:opacity-50"
                      >
                        {busyCancelId === job.id ? 'Stopping...' : 'Cancel'}
                      </button>
                      <button
                        type="button"
                        disabled={busyCancelId === job.id}
                        onClick={(e) => {
                          e.stopPropagation();
                          onCancelJob(job.id, true);
                        }}
                        className="px-2.5 py-1 rounded border border-warning/35 bg-warning-soft text-[11px] font-semibold text-warning cursor-pointer disabled:opacity-50"
                      >
                        Cancel &amp; Restart
                      </button>
                    </div>
                  )}
                </div>
              );
            })}
          </div>

          {/* Desktop Table */}
          <div className="hidden md:block overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="bg-subtle border-b border-line text-[11px] font-semibold uppercase tracking-wider text-fg-muted">
                  <th className="py-2.5 pl-4 pr-2">Job / Time (IST)</th>
                  <th className="py-2.5 px-2">Source</th>
                  <th className="py-2.5 px-2">Channel · Type</th>
                  <th className="py-2.5 px-2">OMS Batch ID</th>
                  <th className="py-2.5 px-2">Worker</th>
                  <th className="py-2.5 px-2">Status</th>
                  <th className="py-2.5 px-2 text-right">Duration</th>
                  <th className="py-2.5 pl-2 pr-4">Result &amp; Timeline</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line text-xs">
                {filteredJobs.map((job) => {
                  const run = runByJobId.get(job.id);
                  const ts = job.started_at || job.created_at;
                  const batchIds = extractExactOmsBatchIds(job, run);
                  return (
                    <tr
                      key={job.id}
                      onClick={() => run && onSelectRun(run)}
                      className={`hover:bg-subtle/80 ${run ? 'cursor-pointer' : ''}`}
                    >
                      <td className="py-2.5 pl-4 pr-2 whitespace-nowrap font-mono-num">
                        <span className="font-bold text-fg">#{job.id}</span>{' '}
                        <span className="text-fg-2">{formatIstTime(ts)}</span>{' '}
                        <span className="text-[11px] text-fg-muted">
                          {formatIstDateShort(getIstDateStr(new Date(ts)))}
                        </span>
                      </td>
                      <td className="py-2.5 px-2 whitespace-nowrap">
                        <span
                          className={`px-2 py-0.5 rounded-full text-[11px] font-semibold ${
                            job.source === 'manual'
                              ? 'bg-info-soft text-info'
                              : 'bg-subtle text-fg-2'
                          }`}
                        >
                          {job.source === 'manual' ? 'Manual' : 'Schedule'}
                        </span>
                        {job.requested_by && (
                          <div className="text-[11px] text-fg-muted truncate max-w-[140px]">
                            {job.requested_by}
                          </div>
                        )}
                      </td>
                      <td className="py-2.5 px-2 whitespace-nowrap font-semibold text-fg">
                        <span className="inline-flex items-center gap-1.5">
                          <ChannelLogo channel={job.channel || 'all'} />
                          <span className="text-fg-muted font-normal">· {job.type}</span>
                        </span>
                      </td>
                      <td className="py-2.5 px-2">
                        {batchIds.length > 0 ? (
                          <div className="flex flex-wrap gap-1 max-w-[230px]">
                            {batchIds.map((bid) => (
                              <span
                                key={bid}
                                onClick={(e) => e.stopPropagation()}
                                className="font-mono text-[11px] font-semibold px-1.5 py-0.5 rounded bg-subtle border border-line text-fg select-all whitespace-nowrap"
                              >
                                {bid}
                              </span>
                            ))}
                          </div>
                        ) : (
                          <span className="text-fg-muted">—</span>
                        )}
                      </td>
                      <td className="py-2.5 px-2 whitespace-nowrap text-[11px] text-fg-2">
                        <span className="inline-flex items-center gap-1">
                          <Cpu className="w-3 h-3 text-fg-muted" />
                          {job.worker_host || '—'}
                        </span>
                      </td>
                      <td className="py-2.5 px-2 whitespace-nowrap">{renderJobStatusBadge(job)}</td>
                      <td className="py-2.5 px-2 whitespace-nowrap text-right font-mono-num text-fg-2">
                        {formatDur(job.started_at || job.created_at, job.finished_at)}
                      </td>
                      <td className="py-2.5 pl-2 pr-4 text-[11px] text-fg-2">
                        <div className="flex items-center justify-between gap-2">
                          <span className="truncate max-w-md">{summarizeRunResult(job, run)}</span>
                          <div className="flex items-center gap-2 shrink-0">
                            {(job.status === 'queued' || job.status === 'running') && onCancelJob && (
                              <>
                                <button
                                  type="button"
                                  disabled={busyCancelId === job.id}
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    onCancelJob(job.id, false);
                                  }}
                                  title={job.status === 'running' ? 'Stop this running job' : 'Cancel this queued job'}
                                  className="px-2 py-0.5 rounded border border-danger/35 bg-danger-soft hover:opacity-90 text-[11px] font-semibold text-danger cursor-pointer disabled:opacity-50"
                                >
                                  {busyCancelId === job.id ? 'Stopping...' : 'Cancel'}
                                </button>
                                <button
                                  type="button"
                                  disabled={busyCancelId === job.id}
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    onCancelJob(job.id, true);
                                  }}
                                  title="Cancel this run and immediately queue a fresh restart"
                                  className="px-2 py-0.5 rounded border border-warning/35 bg-warning-soft hover:opacity-90 text-[11px] font-semibold text-warning cursor-pointer disabled:opacity-50"
                                >
                                  Restart
                                </button>
                              </>
                            )}
                            {run && (
                              <span className="text-[11px] font-semibold text-accent-text underline">
                                Inspect →
                              </span>
                            )}
                          </div>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          {canLoadMore && (
            <div className="px-4 py-2.5 border-t border-line bg-subtle/40 flex justify-center">
              <button
                type="button"
                disabled={loadingMore}
                onClick={() => {
                  setVisibleLimit((prev) => prev + 30);
                  if (allFilteredJobs.length <= visibleLimit && onLoadMore) onLoadMore();
                }}
                className="px-3.5 py-1.5 rounded-lg border border-line bg-card hover:bg-subtle text-xs font-semibold text-fg-2 cursor-pointer disabled:opacity-50"
              >
                {loadingMore ? 'Loading older jobs…' : 'Load more'}
              </button>
            </div>
          )}
        </>
      )}
    </section>
  );
};

export const OrdersJobHistory = React.memo(OrdersJobHistoryInner);
