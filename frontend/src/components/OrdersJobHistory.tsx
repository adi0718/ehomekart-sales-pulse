import React, { useMemo, useState } from 'react';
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

interface OrdersJobHistoryProps {
  jobs: OpsJob[];
  runs: OpsRun[];
  onSelectRun: (run: OpsRun) => void;
  onCancelJob?: (jobId: number) => void;
  busyCancelId?: number | null;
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
        className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-bold bg-emerald-50 text-emerald-700 border border-emerald-200"
      >
        <CheckCircle2 className="w-3 h-3" /> Fixed{fixedAt ? ` at ${fixedAt}` : ''}
      </span>
    );
  }
  const status = job.status;
  switch (status) {
    case 'ok':
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-bold bg-emerald-50 text-emerald-700 border border-emerald-200">
          <CheckCircle2 className="w-3 h-3" /> OK
        </span>
      );
    case 'partial':
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-bold bg-amber-50 text-amber-800 border border-amber-200">
          <AlertTriangle className="w-3 h-3" /> Partial
        </span>
      );
    case 'running':
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-bold bg-blue-50 text-blue-700 border border-blue-200">
          <Loader2 className="w-3 h-3 animate-spin" /> Running
        </span>
      );
    case 'queued':
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-bold bg-amber-50 text-amber-700 border border-amber-200">
          <Clock className="w-3 h-3" /> Queued
        </span>
      );
    case 'missed':
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-bold bg-rose-50 text-rose-700 border border-rose-200">
          <MinusCircle className="w-3 h-3" /> Missed
        </span>
      );
    default:
      return (
        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-bold bg-rose-50 text-rose-700 border border-rose-200">
          <AlertTriangle className="w-3 h-3" /> {status || 'Error'}
        </span>
      );
  }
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

export const OrdersJobHistory: React.FC<OrdersJobHistoryProps> = ({
  jobs,
  runs,
  onSelectRun,
  onCancelJob,
  busyCancelId,
}) => {
  const [logCategory, setLogCategory] = useState<LogCategoryTab>('orders');
  const [channelFilter, setChannelFilter] = useState<ChannelFilter>('all');
  const [statusFilter, setStatusFilter] = useState<StatusFilter>('all');

  const runByJobId = useMemo(() => {
    const map = new Map<number, OpsRun>();
    for (const r of runs) {
      if (r.job_id !== null && !map.has(r.job_id)) {
        map.set(r.job_id, r);
      }
    }
    return map;
  }, [runs]);

  const filteredJobs = useMemo(() => {
    return jobs
      .filter((j) => {
        // Ads logs belong exclusively on the Ads Bot tab, never in Orders
        if (j.type === 'ads') return false;
        // Print Queue logs belong exclusively in Print Logs, never in Orders -> Sync Logs
        if ((j.channel || '').toLowerCase() === 'print_queue') return false;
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
      })
      .slice(0, 20);
  }, [jobs, logCategory, channelFilter, statusFilter]);

  return (
    <section className="bg-white rounded-xl border border-slate-200 shadow-2xs overflow-hidden">
      <div className="px-4 py-3 border-b border-slate-100 flex flex-wrap items-center justify-between gap-2.5">
        <div>
          <h2 className="text-sm font-semibold text-slate-900 flex items-center gap-1.5">
            <History className="w-4 h-4 text-slate-500" />
            Job History ({filteredJobs.length})
          </h2>
          <p className="text-[11px] text-slate-400">
            Last 20 queued &amp; scheduled runs — tap any row to open the Live Run Panel timeline &amp; logs
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="inline-flex rounded-lg bg-slate-100 p-0.5 border border-slate-200 text-[11px] font-semibold">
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
                    ? 'bg-slate-900 text-white shadow-xs'
                    : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                {lbl}
              </button>
            ))}
          </div>

          <div className="inline-flex rounded-lg bg-slate-100 p-0.5 border border-slate-200 text-[11px] font-medium overflow-x-auto max-w-full">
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
                className={`px-2 py-1 rounded-md cursor-pointer transition-colors whitespace-nowrap ${
                  channelFilter === k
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

      {filteredJobs.length === 0 ? (
        <div className="py-10 px-4 text-center text-xs text-slate-400">
          No jobs match this filter yet.
        </div>
      ) : (
        <>
          {/* Mobile Cards */}
          <div className="md:hidden divide-y divide-slate-100">
            {filteredJobs.map((job) => {
              const run = runByJobId.get(job.id);
              const ts = job.started_at || job.created_at;
              return (
                <div
                  key={job.id}
                  onClick={() => run && onSelectRun(run)}
                  className={`p-3 space-y-1.5 ${run ? 'cursor-pointer active:bg-slate-50' : ''}`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5 min-w-0">
                      <span className="font-mono-num font-bold text-xs text-slate-900">
                        #{job.id} · {formatIstTime(ts)}
                      </span>
                      <span className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-700 text-[10px] font-semibold uppercase">
                        {job.channel || job.type}
                      </span>
                      <span className="px-1.5 py-0.5 rounded bg-blue-50 text-blue-700 text-[10px] font-semibold">
                        {job.source}
                      </span>
                    </div>
                    {renderJobStatusBadge(job)}
                  </div>
                  <div className="text-[11px] text-slate-700 break-words">
                    {summarizeRunResult(job, run)}
                  </div>
                  <div className="flex items-center justify-between text-[10px] text-slate-400">
                    <span>{job.requested_by || 'planner'} · {job.worker_host || 'unassigned'}</span>
                    <span className="font-mono-num">{formatDur(job.started_at || job.created_at, job.finished_at)}</span>
                  </div>
                </div>
              );
            })}
          </div>

          {/* Desktop Table */}
          <div className="hidden md:block overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="bg-slate-50 border-b border-slate-200 text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                  <th className="py-2.5 pl-4 pr-2">Job / Time (IST)</th>
                  <th className="py-2.5 px-2">Source</th>
                  <th className="py-2.5 px-2">Channel · Type</th>
                  <th className="py-2.5 px-2">Worker</th>
                  <th className="py-2.5 px-2">Status</th>
                  <th className="py-2.5 px-2 text-right">Duration</th>
                  <th className="py-2.5 pl-2 pr-4">Result &amp; Timeline</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 text-xs">
                {filteredJobs.map((job) => {
                  const run = runByJobId.get(job.id);
                  const ts = job.started_at || job.created_at;
                  return (
                    <tr
                      key={job.id}
                      onClick={() => run && onSelectRun(run)}
                      className={`hover:bg-slate-50/80 ${run ? 'cursor-pointer' : ''}`}
                    >
                      <td className="py-2.5 pl-4 pr-2 whitespace-nowrap font-mono-num">
                        <span className="font-bold text-slate-900">#{job.id}</span>{' '}
                        <span className="text-slate-600">{formatIstTime(ts)}</span>{' '}
                        <span className="text-[10px] text-slate-400">
                          {formatIstDateShort(getIstDateStr(new Date(ts)))}
                        </span>
                      </td>
                      <td className="py-2.5 px-2 whitespace-nowrap">
                        <span
                          className={`px-2 py-0.5 rounded-full text-[10px] font-semibold ${
                            job.source === 'manual'
                              ? 'bg-indigo-50 text-indigo-700'
                              : 'bg-slate-100 text-slate-600'
                          }`}
                        >
                          {job.source === 'manual' ? 'Manual' : 'Schedule'}
                        </span>
                        {job.requested_by && (
                          <div className="text-[10px] text-slate-400 truncate max-w-[140px]">
                            {job.requested_by}
                          </div>
                        )}
                      </td>
                      <td className="py-2.5 px-2 whitespace-nowrap font-semibold text-slate-800">
                        {job.channel || 'all'} <span className="text-slate-400 font-normal">· {job.type}</span>
                      </td>
                      <td className="py-2.5 px-2 whitespace-nowrap text-[11px] text-slate-600">
                        <span className="inline-flex items-center gap-1">
                          <Cpu className="w-3 h-3 text-slate-400" />
                          {job.worker_host || '—'}
                        </span>
                      </td>
                      <td className="py-2.5 px-2 whitespace-nowrap">{renderJobStatusBadge(job)}</td>
                      <td className="py-2.5 px-2 whitespace-nowrap text-right font-mono-num text-slate-600">
                        {formatDur(job.started_at || job.created_at, job.finished_at)}
                      </td>
                      <td className="py-2.5 pl-2 pr-4 text-[11px] text-slate-600">
                        <div className="flex items-center justify-between gap-2">
                          <span className="truncate max-w-md">{summarizeRunResult(job, run)}</span>
                          <div className="flex items-center gap-2 shrink-0">
                            {job.status === 'queued' && onCancelJob && (
                              <button
                                type="button"
                                disabled={busyCancelId === job.id}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  onCancelJob(job.id);
                                }}
                                className="px-2 py-0.5 rounded border border-rose-200 bg-rose-50 hover:bg-rose-100 text-[10px] font-semibold text-rose-700 cursor-pointer disabled:opacity-50"
                              >
                                {busyCancelId === job.id ? 'Cancelling...' : 'Cancel'}
                              </button>
                            )}
                            {job.status === 'running' && (
                              <span
                                title="Running jobs cannot be cancelled in Phase 1"
                                className="text-[10px] text-slate-400"
                              >
                                In progress
                              </span>
                            )}
                            {run && (
                              <span className="text-[10px] font-semibold text-blue-700 underline">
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
        </>
      )}
    </section>
  );
};
