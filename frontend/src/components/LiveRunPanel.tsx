import React, { useEffect, useMemo, useState } from 'react';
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
import type { OmsOrder, OpsRun } from '../types';
import { fetchOpsRunLogTail } from '../lib/supabase';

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
  orders?: OmsOrder[];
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
      return 'bg-success-soft text-success border-success/35';
    case 'partial':
      return 'bg-warning-soft text-warning border-warning/35';
    case 'error':
    case 'failure':
    case 'timed_out':
    case 'cancelled':
      return 'bg-danger-soft text-danger border-danger/35';
    case 'running':
      return 'bg-accent-soft text-accent-text border-accent/35';
    default:
      return 'bg-subtle text-fg-2 border-line';
  }
}

export const LiveRunPanel: React.FC<LiveRunPanelProps> = ({ run, orders = [], fallbackRun, onClose }) => {
  const [selectedMetric, setSelectedMetric] = useState<{ label: string; value: string } | null>(null);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const matchedOrders = useMemo(() => {
    if (!run || orders.length === 0) return [];
    const prog = (run.progress_json || {}) as Record<string, unknown>;
    const recordedIds = Array.isArray(prog.order_ids)
      ? new Set(prog.order_ids.map((x) => String(x || '').trim()).filter(Boolean))
      : new Set<string>();
    if (recordedIds.size > 0) {
      return orders.filter(
        (o) => recordedIds.has(o.channel_order_id) || recordedIds.has(o.channel_sub_order_id)
      );
    }

    // Fallback for historical runs without progress_json.order_ids: match channel + invoice_date window
    const chRaw = (run.channel || '').toLowerCase();
    const matchCh = (chName: string): boolean => {
      const low = (chName || '').toLowerCase();
      if (chRaw.includes('flex')) return low.includes('flex');
      if (chRaw === 'df' || chRaw.includes('direct')) return low.includes('direct') || low.includes(' df');
      if (chRaw === 'fc' || chRaw.includes('firstcry')) return low.includes('firstcry') || low.includes('first cry');
      if (chRaw.includes('flipkart') || chRaw === 'fk') return low.includes('flipkart');
      return false;
    };

    const startMs = run.started_at ? new Date(run.started_at).getTime() : 0;
    const endMs = run.finished_at ? new Date(run.finished_at).getTime() : startMs + 10 * 60000;
    if (!startMs || Number.isNaN(startMs)) return [];
    const winStart = startMs - 5 * 60000;
    const winEnd = endMs + 5 * 60000;

    return orders.filter((o) => {
      if (!matchCh(o.channel_name)) return false;
      const invMs = o.invoice_date ? new Date(o.invoice_date).getTime() : 0;
      if (invMs >= winStart && invMs <= winEnd) return true;
      return false;
    });
  }, [run, orders]);

  const [fetchedLogTail, setFetchedLogTail] = useState<string>('');
  useEffect(() => {
    const rid = run?.id;
    if (!rid) {
      setFetchedLogTail('');
      return;
    }
    if (run.log_tail) {
      setFetchedLogTail(run.log_tail);
      return;
    }
    setFetchedLogTail('');
    let alive = true;
    const loadTail = () => {
      if (typeof document !== 'undefined' && document.hidden) return;
      fetchOpsRunLogTail(rid).then((txt) => {
        if (alive) setFetchedLogTail(txt || '');
      });
    };
    loadTail();
    if (run.status === 'running' || run.status === 'queued') {
      const iv = window.setInterval(loadTail, 6000);
      return () => {
        alive = false;
        window.clearInterval(iv);
      };
    }
    return () => {
      alive = false;
    };
  }, [run?.id, run?.status, run?.log_tail]);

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
  const logTail = run ? (run.log_tail || fetchedLogTail) : '';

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
  if (typeof prog.asins_done === 'number' && typeof prog.asins_total === 'number' && prog.asins_total > 0) {
    metricChips.push({ label: 'ASINs Done', value: `${prog.asins_done} / ${prog.asins_total}` });
  }
  if (typeof prog.checks_done === 'number' && typeof prog.checks_total === 'number' && prog.checks_total > 0) {
    metricChips.push({ label: 'Pin Checks', value: `${prog.checks_done} / ${prog.checks_total}` });
  }
  if (typeof prog.pin_idx === 'number' && typeof prog.total_passes === 'number' && prog.total_passes > 0) {
    const lbl = typeof prog.pin_label === 'string' && prog.pin_label ? ` (${prog.pin_label})` : '';
    metricChips.push({ label: 'Pass', value: `${prog.pin_idx} / ${prog.total_passes}${lbl}` });
  }
  if (typeof prog.suppressed_so_far === 'number') {
    metricChips.push({ label: 'Suppressed', value: String(prog.suppressed_so_far) });
  }
  if (typeof prog.lost_bb_so_far === 'number') {
    metricChips.push({ label: 'Lost BB', value: String(prog.lost_bb_so_far) });
  }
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
        className="w-full sm:max-w-2xl bg-card rounded-t-2xl sm:rounded-2xl border border-line shadow-2xl max-h-[88vh] flex flex-col overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="px-4 py-3.5 border-b border-line flex items-center justify-between gap-3 bg-subtle/80">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-sm font-bold text-fg truncate">{title}</h3>
              <span className={`px-2 py-0.5 rounded-full text-[11px] font-bold border uppercase ${statusBadgeStyle(status)}`}>
                {status}
              </span>
              {isOps && (
                <span className="text-[11px] font-mono text-fg-muted">Run #{run!.id}</span>
              )}
            </div>
            <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-fg-muted">
              <span className="inline-flex items-center gap-1">
                <Cpu className="w-3 h-3" /> {runnerHost}
              </span>
              <span className="inline-flex items-center gap-1">
                <Clock className="w-3 h-3" /> Started {formatIstTimestamp(startedAt)} IST
              </span>
              <span className="font-mono-num">Duration {formatDuration(startedAt, finishedAt)}</span>
              {!finishedAt && (
                <span className="text-accent-text font-medium">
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
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-line bg-card text-[11px] font-semibold text-fg-2 hover:bg-subtle"
              >
                GH Logs <ExternalLink className="w-3 h-3" />
              </a>
            )}
            <button
              type="button"
              onClick={onClose}
              className="p-1.5 rounded-lg text-fg-muted hover:text-fg hover:bg-subtle cursor-pointer"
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
            <div className="rounded-xl border border-danger/35 bg-danger-soft px-3.5 py-2.5 text-danger flex items-start gap-2.5">
              <AlertTriangle className="w-4 h-4 text-danger shrink-0 mt-0.5" />
              <div className="min-w-0">
                <div className="font-bold text-danger">Failure Summary</div>
                <div className="mt-0.5 text-[11.5px] leading-relaxed break-words">{errorText}</div>
              </div>
            </div>
          )}

          {/* Live Counts Grid (clickable to inspect matched Order IDs & details) */}
          {metricChips.length > 0 && (
            <div className="space-y-2">
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
                {metricChips.map((m) => {
                  const isActive = selectedMetric?.label === m.label;
                  const canInspect = Boolean(run && run.job_type === 'process');
                  return (
                    <button
                      type="button"
                      key={m.label}
                      disabled={!canInspect}
                      onClick={() =>
                        canInspect &&
                        setSelectedMetric((prev) => (prev?.label === m.label ? null : m))
                      }
                      className={`text-left rounded-lg border px-3 py-2 transition-colors ${
                        isActive
                          ? 'border-blue-400 bg-accent-soft ring-1 ring-blue-300'
                          : 'border-line bg-subtle/70'
                      } ${canInspect ? 'cursor-pointer hover:border-blue-300' : 'cursor-default'}`}
                    >
                      <div className="flex items-center justify-between gap-1 text-[11px] uppercase tracking-wider text-fg-muted font-semibold">
                        <span>{m.label}</span>
                        {canInspect && (
                          <span className="text-[11px] text-accent-text normal-case font-medium">View</span>
                        )}
                      </div>
                      <div className="mt-0.5 text-sm font-bold text-fg font-mono-num truncate">
                        {m.value}
                      </div>
                    </button>
                  );
                })}
              </div>

              {selectedMetric && (() => {
                const lbl = selectedMetric.label.toLowerCase();
                const filtered =
                  lbl === 'new'
                    ? matchedOrders.filter((o) => ['new', 'pending'].includes((o.order_status || '').toLowerCase()))
                    : lbl === 'ready' || lbl === 'packed'
                    ? matchedOrders.filter((o) => !['new', 'pending', 'cancelled'].includes((o.order_status || '').toLowerCase()))
                    : matchedOrders;
                return (
                  <div className="rounded-xl border border-accent/35 bg-accent-soft p-3 space-y-2">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-[11px] font-bold text-accent-text">
                        {selectedMetric.label}: {selectedMetric.value} — Matched Orders ({filtered.length})
                      </span>
                      <div className="flex items-center gap-2">
                        {filtered.length > 0 && (
                          <button
                            type="button"
                            onClick={() => {
                              const uniqIds = Array.from(
                                new Set(
                                  filtered
                                    .map((o) => String(o.channel_order_id || o.channel_sub_order_id || '').trim())
                                    .filter(Boolean)
                                )
                              );
                              if (uniqIds.length === 0) return;
                              navigator.clipboard?.writeText(uniqIds.join('\n')).catch(() => {});
                              setCopiedId('__ALL__');
                              window.setTimeout(() => setCopiedId(null), 1600);
                            }}
                            className="px-2 py-0.5 rounded border border-accent/40 bg-card text-[11px] font-semibold text-accent-text hover:opacity-85 cursor-pointer whitespace-nowrap"
                            title="Copy all order IDs (one per line) to paste directly in the Print tab"
                          >
                            {copiedId === '__ALL__'
                              ? `Copied ${Array.from(new Set(filtered.map((o) => String(o.channel_order_id || o.channel_sub_order_id || '').trim()).filter(Boolean))).length} IDs`
                              : `Copy All (${Array.from(new Set(filtered.map((o) => String(o.channel_order_id || o.channel_sub_order_id || '').trim()).filter(Boolean))).length})`}
                          </button>
                        )}
                        <button
                          type="button"
                          onClick={() => setSelectedMetric(null)}
                          className="text-[11px] font-semibold text-accent-text hover:underline cursor-pointer"
                        >
                          Close
                        </button>
                      </div>
                    </div>
                    {filtered.length === 0 ? (
                      <div className="text-[11px] text-fg-2">
                        No order records matched this run&apos;s window in loaded orders yet. (Future runs record exact <code>order_ids</code> automatically.)
                      </div>
                    ) : (
                      <div className="space-y-1.5 max-h-56 overflow-y-auto">
                        {filtered.map((o) => {
                          const oid = o.channel_order_id || o.channel_sub_order_id;
                          return (
                            <div
                              key={o.channel_sub_order_id}
                              className="rounded-lg border border-line bg-card px-2.5 py-2 text-[11px] space-y-0.5"
                            >
                              <div className="flex flex-wrap items-center justify-between gap-2">
                                <span className="font-mono-num font-bold text-fg">{oid}</span>
                                <div className="flex items-center gap-1.5">
                                  <span className="px-1.5 py-0.5 rounded bg-success-soft text-success border border-success/35 text-[11px] font-semibold">
                                    {o.order_status}
                                  </span>
                                  <button
                                    type="button"
                                    onClick={() => {
                                      navigator.clipboard?.writeText(oid).catch(() => {});
                                      setCopiedId(oid);
                                      window.setTimeout(() => setCopiedId(null), 1200);
                                    }}
                                    className="px-1.5 py-0.5 rounded border border-line bg-subtle text-[11px] font-semibold text-fg-2 cursor-pointer"
                                  >
                                    {copiedId === oid ? 'Copied' : 'Copy'}
                                  </button>
                                </div>
                              </div>
                              <div className="text-fg-2">
                                SKU: <b className="font-mono-num">{o.product_sku_code || o.listing_sku_code || '—'}</b> · Qty <b>{o.qty}</b> · ₹{Number(o.total || 0).toLocaleString('en-IN')}
                              </div>
                              <div className="text-[11px] font-mono-num text-fg-muted flex flex-wrap gap-x-2">
                                {o.invoice_number && <span>Inv: {o.invoice_number}</span>}
                                {o.shipment_tracker && <span>· AWB: {o.shipment_tracker}</span>}
                                {o.sla_date && <span>· SLA: {formatIstTimestamp(o.sla_date)}</span>}
                                {o.invoice_date && <span>· InvAt: {formatIstTimestamp(o.invoice_date)}</span>}
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>
                );
              })()}
            </div>
          )}

          {/* Step Timeline */}
          <div className="rounded-xl border border-line bg-card p-3.5">
            <div className="text-[11px] font-bold uppercase tracking-wider text-fg-muted mb-2.5">
              Step Timeline (IST)
            </div>
            {timelineRows.length === 0 ? (
              <div className="text-fg-muted text-[11px]">Waiting for first step update...</div>
            ) : (
              <div className="space-y-2">
                {timelineRows.map((row, idx) => (
                  <div key={`${row.label}-${idx}`} className="flex items-center justify-between gap-3">
                    <div className="flex items-center gap-2 min-w-0">
                      {row.state === 'done' ? (
                        <CheckCircle2 className="w-4 h-4 text-success shrink-0" />
                      ) : row.state === 'active' ? (
                        <Loader2 className="w-4 h-4 text-accent-text animate-spin shrink-0" />
                      ) : row.state === 'error' ? (
                        <AlertTriangle className="w-4 h-4 text-danger shrink-0" />
                      ) : (
                        <span className="w-4 h-4 rounded-full border-2 border-line-strong inline-block shrink-0" />
                      )}
                      <span
                        className={`truncate ${
                          row.state === 'active'
                            ? 'font-bold text-accent-text'
                            : row.state === 'error'
                            ? 'font-bold text-danger'
                            : row.state === 'done'
                            ? 'font-medium text-fg'
                            : 'text-fg-muted'
                        }`}
                      >
                        {row.label}
                      </span>
                    </div>
                    <span className="font-mono-num text-[11px] text-fg-muted shrink-0">
                      {row.ts ? formatIstTimestamp(row.ts) : '—'}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Saved Drive Folder & Filenames */}
          {(driveFolder || emittedFiles.length > 0 || rawFiles.length > 0) && (
            <div className="rounded-xl border border-line bg-subtle/70 p-3.5 space-y-2">
              <div className="flex items-center gap-1.5 text-[11px] font-bold uppercase tracking-wider text-fg-2">
                <FolderOpen className="w-3.5 h-3.5 text-warning" />
                Saved Drive Documents
              </div>
              {driveFolder && (
                <div className="text-[11px] font-mono text-fg-2 break-all bg-card border border-line rounded-lg px-2.5 py-1.5">
                  {driveFolder}
                </div>
              )}
              {emittedFiles.length > 0 && (
                <div>
                  <div className="text-[11px] font-bold text-success uppercase mb-1">
                    TO_PRINT Delta Packets ({emittedFiles.length})
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {emittedFiles.map((fn) => (
                      <span
                        key={fn}
                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-success-soft text-success border border-success/35 text-[11px] font-mono"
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
                  <div className="text-[11px] font-bold text-fg-muted uppercase mb-1">
                    Raw / Batch Files ({rawFiles.length})
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {rawFiles.map((fn) => (
                      <span
                        key={fn}
                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-card text-fg-2 border border-line text-[11px] font-mono"
                      >
                        <FileText className="w-3 h-3 shrink-0 text-fg-muted" />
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
              <div className="flex items-center gap-1.5 text-[11px] font-bold uppercase tracking-wider text-fg-muted mb-2">
                <Terminal className="w-3.5 h-3.5" />
                Last 40 Log Lines
              </div>
              <pre className="text-[11px] leading-relaxed font-mono whitespace-pre-wrap break-words max-h-56 overflow-y-auto text-slate-200">
                {logTail}
              </pre>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
