import React from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Cpu,
  ExternalLink,
  FileText,
  FolderOpen,
  Loader2,
  Terminal,
  X,
} from 'lucide-react';
import type { OpsRun } from '../types';

export interface LiveRunFallbackInfo {
  id: number;
  label: string;
  status: string;
  conclusion: string | null;
  runner_name: string | null;
  current_step: string | null;
  started_at: string;
  updated_at: string;
  html_url: string;
  failure_excerpt?: string | null;
  steps?: { name: string; status: string; conclusion: string | null }[];
}

interface LiveRunPanelProps {
  run: OpsRun | null;
  fallbackRun?: LiveRunFallbackInfo | null;
  onClose: () => void;
}

const ORDER_PROCESS_PIPELINE = [
  'queued',
  'opened OMSGuru',
  'packed',
  'dispatched',
  'docs downloaded',
  'audited',
  'saved to Drive',
];

function formatIstTimestamp(iso: string | null | undefined): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '—';
  return d.toLocaleTimeString('en-IN', {
    timeZone: 'Asia/Kolkata',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: true,
  });
}

function formatDuration(startIso: string | null | undefined, endIso: string | null | undefined): string {
  if (!startIso) return '—';
  const startMs = new Date(startIso).getTime();
  const endMs = endIso ? new Date(endIso).getTime() : Date.now();
  if (Number.isNaN(startMs) || Number.isNaN(endMs)) return '—';
  const sec = Math.max(0, Math.floor((endMs - startMs) / 1000));
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return m > 0 ? `${m}m ${s}s` : `${s}s`;
}

function statusBadgeStyle(status: string): string {
  switch (status) {
    case 'ok':
    case 'success':
      return 'bg-emerald-100 text-emerald-800 border-emerald-200';
    case 'partial':
      return 'bg-amber-100 text-amber-800 border-amber-200';
    case 'error':
    case 'failure':
    case 'timed_out':
    case 'cancelled':
      return 'bg-rose-100 text-rose-800 border-rose-200';
    case 'running':
      return 'bg-blue-100 text-blue-800 border-blue-200';
    default:
      return 'bg-slate-100 text-slate-700 border-slate-200';
  }
}

export const LiveRunPanel: React.FC<LiveRunPanelProps> = ({ run, fallbackRun, onClose }) => {
  if (!run && !fallbackRun) return null;

  const isOps = Boolean(run);
  const status = run ? run.status : fallbackRun!.conclusion || fallbackRun!.status;
  const title = run
    ? `${run.channel || run.job_type.toUpperCase()} · ${run.job_type}`
    : fallbackRun!.label;
  const runnerHost = run ? run.runner_host || 'Office PC' : fallbackRun!.runner_name || 'Office PC';
  const startedAt = run ? run.started_at : fallbackRun!.started_at;
  const finishedAt = run ? run.finished_at : fallbackRun!.status === 'completed' ? fallbackRun!.updated_at : null;
  const heartbeatAt = run ? run.heartbeat_at : fallbackRun!.updated_at;
  const errorText = run ? run.error_summary : fallbackRun!.failure_excerpt || '';
  const logTail = run ? run.log_tail : '';

  const prog = run?.progress_json || {};
  const recordedSteps = Array.isArray(prog.steps) ? prog.steps : [];

  // Build ordered timeline for OpsRun (preserving standard OMSGuru pipeline when applicable)
  const timelineRows: { label: string; ts?: string; state: 'done' | 'active' | 'error' | 'pending' }[] = [];
  if (run) {
    const byName = new Map<string, string>();
    for (const s of recordedSteps) {
      if (s?.step) byName.set(String(s.step), String(s.ts || ''));
    }
    const isRunning = run.status === 'running' || run.status === 'queued';
    const isError = run.status === 'error' || run.status === 'cancelled';
    const useProcessPipeline =
      run.job_type === 'process' && ORDER_PROCESS_PIPELINE.some((p) => byName.has(p));

    if (useProcessPipeline) {
      const extras = recordedSteps.filter((s) => !ORDER_PROCESS_PIPELINE.includes(s.step));
      const orderedNames = [...ORDER_PROCESS_PIPELINE];
      for (const ex of extras) {
        if (ex?.step && !orderedNames.includes(ex.step)) orderedNames.push(ex.step);
      }
      for (const name of orderedNames) {
        const ts = byName.get(name);
        const isCurrent = run.current_step === name;
        let state: 'done' | 'active' | 'error' | 'pending' = 'pending';
        if (isCurrent && isError) state = 'error';
        else if (isCurrent && isRunning) state = 'active';
        else if (ts) state = 'done';
        timelineRows.push({ label: name, ts, state });
      }
    } else if (recordedSteps.length > 0) {
      recordedSteps.forEach((s, idx) => {
        const isLast = idx === recordedSteps.length - 1;
        let state: 'done' | 'active' | 'error' | 'pending' = 'done';
        if (isLast && isError) state = 'error';
        else if (isLast && isRunning) state = 'active';
        timelineRows.push({ label: s.step, ts: s.ts, state });
      });
    } else if (run.current_step) {
      timelineRows.push({
        label: run.current_step,
        ts: run.heartbeat_at || run.started_at,
        state: isError ? 'error' : isRunning ? 'active' : 'done',
      });
    }
  } else if (fallbackRun?.steps?.length) {
    for (const st of fallbackRun.steps) {
      const state: 'done' | 'active' | 'error' | 'pending' =
        st.conclusion === 'failure'
          ? 'error'
          : st.status === 'completed'
          ? 'done'
          : st.status === 'in_progress'
          ? 'active'
          : 'pending';
      timelineRows.push({ label: st.name, state });
    }
  }

  const metricChips: { label: string; value: string }[] = [];
  if (typeof prog.ready === 'number') metricChips.push({ label: 'Ready', value: String(prog.ready) });
  if (typeof prog.packed === 'number') metricChips.push({ label: 'Packed', value: String(prog.packed) });
  if (typeof prog.new === 'number') metricChips.push({ label: 'New', value: String(prog.new) });
  if (typeof prog.short === 'number' && prog.short > 0) metricChips.push({ label: 'Short', value: String(prog.short) });
  if (typeof prog.expected === 'number') metricChips.push({ label: 'Expected', value: String(prog.expected) });
  if (typeof prog.label_pages === 'number') metricChips.push({ label: 'Label Pages', value: String(prog.label_pages) });
  if (typeof prog.invoice_pages === 'number') metricChips.push({ label: 'Invoice Pages', value: String(prog.invoice_pages) });
  if (typeof prog.campaigns === 'number') metricChips.push({ label: 'Campaigns', value: String(prog.campaigns) });
  if (typeof prog.batch_name === 'string' && prog.batch_name) {
    metricChips.push({ label: 'Batch', value: prog.batch_name });
  }

  const emittedFiles = Array.isArray(prog.emitted_files) ? prog.emitted_files.map(String) : [];
  const rawFiles = Array.isArray(prog.files) ? prog.files.map(String) : [];
  const driveFolder = typeof prog.drive_folder === 'string' ? prog.drive_folder : '';

  return (
    <div
      className="fixed inset-0 z-50 bg-slate-900/50 backdrop-blur-[1px] flex items-end sm:items-center justify-center p-0 sm:p-4"
      onClick={onClose}
    >
      <div
        className="w-full sm:max-w-2xl bg-white rounded-t-2xl sm:rounded-2xl border border-slate-200 shadow-2xl max-h-[88vh] flex flex-col overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="px-4 py-3.5 border-b border-slate-200 flex items-center justify-between gap-3 bg-slate-50/80">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-sm font-bold text-slate-900 truncate">{title}</h3>
              <span className={`px-2 py-0.5 rounded-full text-[10px] font-bold border uppercase ${statusBadgeStyle(status)}`}>
                {status}
              </span>
              {isOps && (
                <span className="text-[11px] font-mono text-slate-500">Run #{run!.id}</span>
              )}
            </div>
            <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-slate-500">
              <span className="inline-flex items-center gap-1">
                <Cpu className="w-3 h-3" /> {runnerHost}
              </span>
              <span className="inline-flex items-center gap-1">
                <Clock className="w-3 h-3" /> Started {formatIstTimestamp(startedAt)} IST
              </span>
              <span className="font-mono-num">Duration {formatDuration(startedAt, finishedAt)}</span>
              {!finishedAt && (
                <span className="text-blue-700 font-medium">
                  Heartbeat {formatIstTimestamp(heartbeatAt)} IST
                </span>
              )}
            </div>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            {fallbackRun?.html_url && (
              <a
                href={fallbackRun.html_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-slate-200 bg-white text-[11px] font-semibold text-slate-700 hover:bg-slate-50"
              >
                GH Logs <ExternalLink className="w-3 h-3" />
              </a>
            )}
            <button
              type="button"
              onClick={onClose}
              className="p-1.5 rounded-lg text-slate-500 hover:text-slate-900 hover:bg-slate-200/60 cursor-pointer"
              aria-label="Close Live Run Panel"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* Scrollable Body */}
        <div className="p-4 space-y-4 overflow-y-auto text-xs">
          {/* Plain-English Failure Callout */}
          {errorText && (
            <div className="rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-rose-900 flex items-start gap-2.5">
              <AlertTriangle className="w-4 h-4 text-rose-600 shrink-0 mt-0.5" />
              <div className="min-w-0">
                <div className="font-bold text-rose-950">Failure Summary</div>
                <div className="mt-0.5 text-[11.5px] leading-relaxed break-words">{errorText}</div>
              </div>
            </div>
          )}

          {/* Live Counts Grid */}
          {metricChips.length > 0 && (
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
              {metricChips.map((m) => (
                <div
                  key={m.label}
                  className="rounded-lg border border-slate-200 bg-slate-50/70 px-3 py-2"
                >
                  <div className="text-[10px] uppercase tracking-wider text-slate-500 font-semibold">
                    {m.label}
                  </div>
                  <div className="mt-0.5 text-sm font-bold text-slate-900 font-mono-num truncate">
                    {m.value}
                  </div>
                </div>
              ))}
            </div>
          )}

          {/* Step Timeline */}
          <div className="rounded-xl border border-slate-200 bg-white p-3.5">
            <div className="text-[11px] font-bold uppercase tracking-wider text-slate-500 mb-2.5">
              Step Timeline (IST)
            </div>
            {timelineRows.length === 0 ? (
              <div className="text-slate-400 text-[11px]">Waiting for first step update...</div>
            ) : (
              <div className="space-y-2">
                {timelineRows.map((row, idx) => (
                  <div key={`${row.label}-${idx}`} className="flex items-center justify-between gap-3">
                    <div className="flex items-center gap-2 min-w-0">
                      {row.state === 'done' ? (
                        <CheckCircle2 className="w-4 h-4 text-emerald-600 shrink-0" />
                      ) : row.state === 'active' ? (
                        <Loader2 className="w-4 h-4 text-blue-600 animate-spin shrink-0" />
                      ) : row.state === 'error' ? (
                        <AlertTriangle className="w-4 h-4 text-rose-600 shrink-0" />
                      ) : (
                        <span className="w-4 h-4 rounded-full border-2 border-slate-300 inline-block shrink-0" />
                      )}
                      <span
                        className={`truncate ${
                          row.state === 'active'
                            ? 'font-bold text-blue-900'
                            : row.state === 'error'
                            ? 'font-bold text-rose-800'
                            : row.state === 'done'
                            ? 'font-medium text-slate-800'
                            : 'text-slate-400'
                        }`}
                      >
                        {row.label}
                      </span>
                    </div>
                    <span className="font-mono-num text-[11px] text-slate-500 shrink-0">
                      {row.ts ? formatIstTimestamp(row.ts) : '—'}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Saved Drive Folder & Filenames */}
          {(driveFolder || emittedFiles.length > 0 || rawFiles.length > 0) && (
            <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-3.5 space-y-2">
              <div className="flex items-center gap-1.5 text-[11px] font-bold uppercase tracking-wider text-slate-600">
                <FolderOpen className="w-3.5 h-3.5 text-amber-600" />
                Saved Drive Documents
              </div>
              {driveFolder && (
                <div className="text-[11px] font-mono text-slate-700 break-all bg-white border border-slate-200 rounded-lg px-2.5 py-1.5">
                  {driveFolder}
                </div>
              )}
              {emittedFiles.length > 0 && (
                <div>
                  <div className="text-[10px] font-bold text-emerald-700 uppercase mb-1">
                    TO_PRINT Delta Packets ({emittedFiles.length})
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {emittedFiles.map((fn) => (
                      <span
                        key={fn}
                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-emerald-50 text-emerald-800 border border-emerald-200 text-[11px] font-mono"
                      >
                        <FileText className="w-3 h-3 shrink-0" />
                        {fn}
                      </span>
                    ))}
                  </div>
                </div>
              )}
              {rawFiles.length > 0 && (
                <div>
                  <div className="text-[10px] font-bold text-slate-500 uppercase mb-1">
                    Raw / Batch Files ({rawFiles.length})
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {rawFiles.map((fn) => (
                      <span
                        key={fn}
                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-white text-slate-700 border border-slate-200 text-[11px] font-mono"
                      >
                        <FileText className="w-3 h-3 shrink-0 text-slate-400" />
                        {fn}
                      </span>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}

          {/* Log Tail */}
          {logTail && (
            <div className="rounded-xl border border-slate-800 bg-slate-950 text-slate-100 p-3">
              <div className="flex items-center gap-1.5 text-[10px] font-bold uppercase tracking-wider text-slate-400 mb-2">
                <Terminal className="w-3.5 h-3.5" />
                Last 40 Log Lines
              </div>
              <pre className="text-[10.5px] leading-relaxed font-mono whitespace-pre-wrap break-words max-h-56 overflow-y-auto text-slate-200">
                {logTail}
              </pre>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
