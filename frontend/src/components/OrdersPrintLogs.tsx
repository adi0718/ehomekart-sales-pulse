import React, { useCallback, useEffect, useState } from 'react';
import type { Session } from '@supabase/supabase-js';
import {
  AlertTriangle,
  Clock,
  FileText,
  Loader2,
  Printer,
  RefreshCw,
  Save,
  X,
} from 'lucide-react';
import { formatIstTime, getIstDateStr } from '../lib/logFilters';

export interface PrintLogEntry {
  id: string;
  ts: string;
  action: string;
  user?: string;
  engine?: string;
  label_printer?: string;
  invoice_printer?: string;
  paper_label?: string;
  paper_invoice?: string;
  files?: string[];
  batch_ids?: string[];
  pages?: number;
  order_ids?: string[];
  auto_moved?: string[];
}

export interface PrintAuditReport {
  date: string;
  audited_at: string;
  spooler_event_count: number;
  spooler_pages_printed: number;
  to_print_files: number;
  to_print_pages: number;
  printed_files: number;
  printed_pages: number;
  expected_total_pages: number;
  oms_packed_orders?: number;
  pdf_order_count?: number;
  missing_from_pdfs?: string[];
  mismatches: string[];
}

export interface PrintScheduleConfig {
  enabled: boolean;
  times: string[];
  alert_on_mismatch: boolean;
}

interface OrdersPrintLogsProps {
  session: Session | null;
}

function shortHex(text: string): string {
  // Deterministic 4-char uppercase hex digest (FNV-1a 32-bit) matching Python sla_monitor.py exactly.
  let h = 0x811c9dc5;
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return h.toString(16).toUpperCase().padStart(8, '0').slice(0, 4);
}

function fmtIstCompactTs(tsIso: string): string {
  // Format an ISO timestamp as YYMMDD_HHMMSS in IST (matching Python sla_monitor.py exactly).
  const ms = Date.parse(tsIso || '');
  if (Number.isNaN(ms)) return '000000_000000';
  const ist = new Date(ms + 5.5 * 3600 * 1000);
  const pad = (n: number) => String(n).padStart(2, '0');
  return (
    `${String(ist.getUTCFullYear()).slice(2)}${pad(ist.getUTCMonth() + 1)}${pad(ist.getUTCDate())}_` +
    `${pad(ist.getUTCHours())}${pad(ist.getUTCMinutes())}${pad(ist.getUTCSeconds())}`
  );
}

function makePrintId(logId: string, tsIso: string, orderId: string): string {
  const tPart = fmtIstCompactTs(tsIso);
  return `EHK-PRN-${tPart}-${shortHex(`print|${logId}|${orderId.trim().toUpperCase()}`)}`;
}

export const OrdersPrintLogs: React.FC<OrdersPrintLogsProps> = ({ session }) => {
  const todayIst = getIstDateStr(new Date());
  const [logs, setLogs] = useState<PrintLogEntry[]>([]);
  const [queuedJobs, setQueuedJobs] = useState<
    { id: number; status: string; priority?: number; created_at?: string; params?: Record<string, any> }[]
  >([]);
  const [audit, setAudit] = useState<PrintAuditReport | null>(null);
  const [sched, setSched] = useState<PrintScheduleConfig>({
    enabled: true,
    times: ['09:15', '11:15', '13:45', '16:05'],
    alert_on_mismatch: true,
  });
  const [timesText, setTimesText] = useState('09:15, 11:15, 13:45, 16:05');
  const [selected, setSelected] = useState<PrintLogEntry | null>(null);
  const [open, setOpen] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const [orderLookup, setOrderLookup] = useState<string>('');
  const [ackKeys, setAckKeys] = useState<string[]>(() => {
    try {
      const raw = localStorage.getItem('ehk_ack_print_mismatches_v1');
      const arr = raw ? JSON.parse(raw) : [];
      return Array.isArray(arr) ? arr.filter((x) => typeof x === 'string').slice(-50) : [];
    } catch {
      return [];
    }
  });

  const mismatchAckKey = audit?.mismatches?.length
    ? `${audit.date || todayIst}|${audit.audited_at || ''}|${audit.mismatches.join('|')}`
    : '';
  const isMismatchAcked = Boolean(mismatchAckKey && ackKeys.includes(mismatchAckKey));
  const activeMismatchCount = audit?.mismatches?.length && !isMismatchAcked ? audit.mismatches.length : 0;

  const acknowledgeMismatch = (e?: React.MouseEvent) => {
    e?.stopPropagation();
    if (!mismatchAckKey) return;
    setAckKeys((prev) => {
      const next = Array.from(new Set([...prev, mismatchAckKey])).slice(-50);
      try {
        localStorage.setItem('ehk_ack_print_mismatches_v1', JSON.stringify(next));
      } catch {
        // ignore storage quota errors
      }
      return next;
    });
    setToast('Mismatch acknowledged — notification cleared (history kept in Print Logs).');
  };

  const orderPrintMatches = React.useMemo(() => {
    const q = orderLookup.trim().toLowerCase();
    if (!q) return null;
    const labels: { ts: string; batch: string; files: string[]; action: string; printId: string }[] = [];
    const invoices: { ts: string; batch: string; files: string[]; action: string; printId: string }[] = [];
    const matchedEntries: PrintLogEntry[] = [];
    const matchedPrintIds: string[] = [];
    for (const entry of logs) {
      const oids = (entry.order_ids || []).map((id) => String(id).trim());
      const files = entry.files || [];
      const hitOid = oids.find((id) => id.toLowerCase().includes(q));
      const hitFile = files.some((f) => f.toLowerCase().includes(q));
      const hitPrn =
        hitOid && entry.id
          ? makePrintId(entry.id, entry.ts, hitOid)
          : entry.id && oids.length === 1
          ? makePrintId(entry.id, entry.ts, oids[0])
          : '';
      const hitByPrintId = hitPrn ? hitPrn.toLowerCase().includes(q) : false;
      if (!hitOid && !hitFile && !hitByPrintId) continue;
      matchedEntries.push(entry);
      const printId = entry.action === 'print' && hitPrn ? hitPrn : '';
      if (printId && !matchedPrintIds.includes(printId)) matchedPrintIds.push(printId);
      const batchTxt = (entry.batch_ids || []).join(', ') || '—';
      // Group per print action (bulk prints bundle multiple batch PDFs into 1 log entry).
      const lblFiles = files.filter((f) => /label/i.test(f));
      const invFiles = files.filter((f) => /invoice|bill/i.test(f));
      if (lblFiles.length) {
        labels.push({ ts: entry.ts, batch: batchTxt, files: lblFiles, action: entry.action, printId });
      }
      if (invFiles.length) {
        invoices.push({ ts: entry.ts, batch: batchTxt, files: invFiles, action: entry.action, printId });
      }
      if (!lblFiles.length && !invFiles.length && files.length) {
        labels.push({ ts: entry.ts, batch: batchTxt, files, action: entry.action, printId });
      }
    }
    return { query: orderLookup.trim(), labels, invoices, matchedEntries, matchedPrintIds };
  }, [orderLookup, logs]);

  const load = useCallback(async () => {
    if (!session?.access_token) return;
    try {
      const resp = await fetch(`/api/order-actions?print_logs=1&date=${encodeURIComponent(todayIst)}`, {
        headers: { Authorization: `Bearer ${session.access_token}` },
        cache: 'no-store',
      });
      if (!resp.ok) return;
      const data = await resp.json();
      if (Array.isArray(data?.logs)) setLogs(data.logs);
      if (Array.isArray(data?.queuedJobs)) setQueuedJobs(data.queuedJobs);
      if (data?.audit) setAudit(data.audit);
      if (data?.printSchedule) {
        setSched(data.printSchedule);
        if (Array.isArray(data.printSchedule.times)) {
          setTimesText(data.printSchedule.times.join(', '));
        }
      }
    } catch {
      // ignore transient poll error
    }
  }, [session?.access_token, todayIst]);

  useEffect(() => {
    if (open) load();
  }, [open, load]);

  useEffect(() => {
    if (!open || queuedJobs.length === 0) return;
    const t = window.setInterval(load, 5000);
    return () => window.clearInterval(t);
  }, [open, queuedJobs.length, load]);

  const runAuditNow = async () => {
    if (!session?.access_token) return;
    setBusy('audit');
    setToast(null);
    try {
      await fetch('/api/order-actions', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${session.access_token}`,
        },
        body: JSON.stringify({ action: 'print_queue', print_action: 'audit', date: todayIst }),
      });
      setToast('Windows Event 307 print audit queued on office-pc.');
      window.setTimeout(load, 5000);
    } finally {
      setBusy(null);
    }
  };

  const saveSchedule = async () => {
    if (!session?.access_token) return;
    const times = timesText
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean);
    setBusy('save');
    setToast(null);
    try {
      const resp = await fetch('/api/order-actions', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${session.access_token}`,
        },
        body: JSON.stringify({
          action: 'save_print_schedule',
          print_schedule: { ...sched, times },
        }),
      });
      const data = await resp.json().catch(() => ({}));
      setToast(resp.ok ? 'Print audit schedule saved.' : data?.error || 'Failed to save schedule.');
    } finally {
      setBusy(null);
    }
  };

  return (
    <section className="bg-white rounded-xl border border-slate-200 shadow-2xs overflow-hidden">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="w-full px-4 py-2.5 flex items-center justify-between text-left hover:bg-slate-50 cursor-pointer"
      >
        <div className="flex items-center gap-2">
          <Printer className="w-4 h-4 text-slate-600" />
          <span className="text-sm font-semibold text-slate-900">Print Logs &amp; Audit Schedule</span>
          {activeMismatchCount > 0 && (
            <>
              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-bold bg-amber-50 text-amber-800 border border-amber-200">
                <AlertTriangle className="w-3 h-3" /> {activeMismatchCount} mismatch
              </span>
              <button
                type="button"
                onClick={acknowledgeMismatch}
                className="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-white border border-amber-300 text-amber-900 hover:bg-amber-50 cursor-pointer"
                title="Acknowledge mismatch and dismiss notification (keeps audit record inside logs)"
              >
                Acknowledge
              </button>
            </>
          )}
        </div>
        <span className="text-xs text-slate-500">{open ? 'Hide' : 'Open'}</span>
      </button>

      {open && (
        <div className="p-4 pt-3 border-t border-slate-100 space-y-3 text-xs">
          {toast && (
            <div className="px-3 py-1.5 rounded-lg bg-emerald-50 border border-emerald-200 text-emerald-800">
              {toast}
            </div>
          )}

          {queuedJobs.length > 0 && (
            <div className="rounded-lg bg-amber-50 border border-amber-200 px-3 py-2 space-y-1">
              <div className="font-semibold text-amber-900 flex items-center gap-1.5">
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
                Active Print Jobs ({queuedJobs.length})
              </div>
              {queuedJobs.map((qj) => {
                const act = String(qj.params?.print_action || 'scan').toUpperCase();
                const by = String(qj.params?.requested_by || '').trim();
                const st = String(qj.status || 'queued').toUpperCase();
                return (
                  <div key={qj.id} className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-amber-900">
                    <span>
                      <span className="font-mono-num font-bold">#{qj.id}</span> · {act}
                      {qj.created_at ? ` · ${formatIstTime(qj.created_at)}` : ''}
                      {by ? ` · ${by}` : ''}
                    </span>
                    <span className="px-2 py-0.5 rounded-full text-[10px] font-bold bg-white border border-amber-300">
                      {st}
                    </span>
                  </div>
                );
              })}
            </div>
          )}

          {/* Print Audit Schedule */}
          <div className="rounded-lg bg-slate-50 border border-slate-200 p-3 flex flex-wrap items-end justify-between gap-2.5">
            <div className="flex flex-wrap items-center gap-3">
              <label className="flex items-center gap-1.5 font-medium text-slate-700">
                <input
                  type="checkbox"
                  checked={sched.enabled}
                  onChange={(e) => setSched({ ...sched, enabled: e.target.checked })}
                />
                Auto Audit
              </label>
              <label className="flex items-center gap-1.5 font-medium text-slate-700">
                <input
                  type="checkbox"
                  checked={sched.alert_on_mismatch}
                  onChange={(e) => setSched({ ...sched, alert_on_mismatch: e.target.checked })}
                />
                Alert on Mismatch
              </label>
              <label className="flex items-center gap-1.5 text-slate-600">
                <Clock className="w-3.5 h-3.5" />
                <input
                  type="text"
                  value={timesText}
                  onChange={(e) => setTimesText(e.target.value)}
                  placeholder="09:15, 11:15, 13:45"
                  className="rounded border border-slate-200 bg-white px-2 py-1 font-mono-num text-slate-900 w-52"
                />
              </label>
            </div>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                disabled={busy !== null}
                onClick={saveSchedule}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-slate-900 text-white font-medium hover:bg-slate-800 disabled:opacity-50 cursor-pointer"
              >
                <Save className="w-3.5 h-3.5" /> Save
              </button>
              <button
                type="button"
                disabled={busy !== null}
                onClick={runAuditNow}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-slate-200 bg-white text-slate-700 hover:bg-slate-50 disabled:opacity-50 cursor-pointer"
              >
                {busy === 'audit' ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RefreshCw className="w-3.5 h-3.5" />}
                Audit Now
              </button>
            </div>
          </div>

          {/* Audit Summary */}
          {audit && (
            <div className="space-y-2">
              <div className="grid grid-cols-2 sm:grid-cols-5 gap-2">
                <div className="rounded-lg border border-slate-200 p-2 bg-white">
                  <div className="text-[10px] text-slate-500">Spooler Printed (307)</div>
                  <div className="text-sm font-bold font-mono-num text-slate-900">
                    {audit.spooler_pages_printed}p ({audit.spooler_event_count} jobs)
                  </div>
                </div>
                <div className="rounded-lg border border-slate-200 p-2 bg-white">
                  <div className="text-[10px] text-slate-500">In PRINTED\</div>
                  <div className="text-sm font-bold font-mono-num text-emerald-700">
                    {audit.printed_pages}p ({audit.printed_files} files)
                  </div>
                </div>
                <div className="rounded-lg border border-slate-200 p-2 bg-white">
                  <div className="text-[10px] text-slate-500">Pending TO_PRINT\</div>
                  <div className="text-sm font-bold font-mono-num text-amber-700">
                    {audit.to_print_pages}p ({audit.to_print_files} files)
                  </div>
                </div>
                <div className="rounded-lg border border-slate-200 p-2 bg-white">
                  <div className="text-[10px] text-slate-500">OMS vs PDF Orders</div>
                  <div className="text-sm font-bold font-mono-num text-slate-900">
                    {audit.pdf_order_count ?? 0} / {audit.oms_packed_orders ?? 0}
                  </div>
                </div>
                <div className="rounded-lg border border-slate-200 p-2 bg-white flex items-center justify-between gap-2">
                  <div>
                    <div className="text-[10px] text-slate-500">Mismatches</div>
                    <div className={`text-sm font-bold font-mono-num ${activeMismatchCount ? 'text-rose-700' : 'text-emerald-700'}`}>
                      {activeMismatchCount}
                      {isMismatchAcked && audit.mismatches.length > 0 && (
                        <span className="ml-1 text-[10px] font-normal text-slate-500">(ack&apos;d)</span>
                      )}
                    </div>
                  </div>
                  {activeMismatchCount > 0 && (
                    <button
                      type="button"
                      onClick={acknowledgeMismatch}
                      className="px-2 py-1 rounded border border-amber-300 bg-amber-50 text-amber-900 text-[10px] font-semibold hover:bg-amber-100 cursor-pointer"
                    >
                      Ack
                    </button>
                  )}
                </div>
              </div>
              {audit.missing_from_pdfs && audit.missing_from_pdfs.length > 0 && (
                <div className="rounded-lg border border-amber-200 bg-amber-50 p-2 text-[11px] text-amber-900">
                  <strong>Missing from PDFs:</strong>{' '}
                  <span className="font-mono">{audit.missing_from_pdfs.slice(0, 12).join(', ')}</span>
                </div>
              )}
            </div>
          )}

          {/* Order Print Lookup (Label & Invoice separately) */}
          <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-2.5 space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <FileText className="w-3.5 h-3.5 text-slate-500 shrink-0" />
              <span className="font-semibold text-slate-700">Check Order Print Status (Label &amp; Invoice):</span>
              <input
                type="text"
                value={orderLookup}
                onChange={(e) => setOrderLookup(e.target.value)}
                placeholder="Search Order ID…"
                className="rounded border border-slate-200 bg-white px-2.5 py-1 font-mono text-slate-900 w-56 text-xs"
              />
              {orderLookup && (
                <button
                  type="button"
                  onClick={() => setOrderLookup('')}
                  className="text-[11px] text-slate-500 hover:text-slate-800 cursor-pointer"
                >
                  Clear
                </button>
              )}
            </div>
            {orderPrintMatches && (
              <div className="space-y-2">
                <div className="flex flex-wrap items-center gap-2 text-[11px]">
                  <span className="font-semibold text-slate-600">Print Tab ID:</span>
                  {orderPrintMatches.matchedPrintIds.length > 0 ? (
                    orderPrintMatches.matchedPrintIds.map((pid) => (
                      <span
                        key={pid}
                        className="px-2 py-0.5 rounded bg-blue-50 text-blue-800 border border-blue-200 font-mono font-bold"
                      >
                        {pid}
                      </span>
                    ))
                  ) : (
                    <span className="text-slate-500">Not printed via Print Tab</span>
                  )}
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-[11px]">
                <div className={`rounded-md border p-2 ${orderPrintMatches.labels.length ? 'bg-emerald-50 border-emerald-200' : 'bg-white border-slate-200'}`}>
                  <div className="font-bold text-slate-800 mb-0.5">
                    Label: {orderPrintMatches.labels.length ? <span className="text-emerald-700">✓ Printed ({orderPrintMatches.labels.length} job{orderPrintMatches.labels.length === 1 ? '' : 's'})</span> : <span className="text-rose-600">✗ Not found in logs</span>}
                  </div>
                  {orderPrintMatches.labels.map((m, i) => (
                    <div key={`lbl-${i}`} className="font-mono text-[10px] text-slate-700">
                      <div className="truncate font-semibold">
                        {formatIstTime(m.ts)} · {m.batch}
                        {m.files.length > 1 ? ` (${m.files.length} bundled PDFs)` : ''}
                      </div>
                      <div className="truncate opacity-80">{m.files.join(', ')}</div>
                    </div>
                  ))}
                </div>
                <div className={`rounded-md border p-2 ${orderPrintMatches.invoices.length ? 'bg-emerald-50 border-emerald-200' : 'bg-white border-slate-200'}`}>
                  <div className="font-bold text-slate-800 mb-0.5">
                    Invoice: {orderPrintMatches.invoices.length ? <span className="text-emerald-700">✓ Printed ({orderPrintMatches.invoices.length} job{orderPrintMatches.invoices.length === 1 ? '' : 's'})</span> : <span className="text-rose-600">✗ Not found in logs</span>}
                  </div>
                  {orderPrintMatches.invoices.map((m, i) => (
                    <div key={`inv-${i}`} className="font-mono text-[10px] text-slate-700">
                      <div className="truncate font-semibold">
                        {formatIstTime(m.ts)} · {m.batch}
                        {m.files.length > 1 ? ` (${m.files.length} bundled PDFs)` : ''}
                      </div>
                      <div className="truncate opacity-80">{m.files.join(', ')}</div>
                    </div>
                  ))}
                </div>
              </div>
              </div>
            )}
          </div>

          {/* Logs Table */}
          {logs.length === 0 ? (
            <div className="text-center text-slate-500 py-4 border border-dashed border-slate-200 rounded-lg">
              No print log entries yet for {todayIst}.
            </div>
          ) : (
            <div className="border border-slate-200 rounded-lg overflow-x-auto">
              <table className="w-full text-left">
                <thead className="bg-slate-50 text-[11px] text-slate-600">
                  <tr>
                    <th className="px-2.5 py-2">Time</th>
                    <th className="px-2.5 py-2">Action</th>
                    <th className="px-2.5 py-2">Batches</th>
                    <th className="px-2.5 py-2">Pages</th>
                    <th className="px-2.5 py-2">Order IDs</th>
                    <th className="px-2.5 py-2">By</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {logs.slice(0, 25).map((entry) => (
                    <tr
                      key={entry.id}
                      onClick={() => setSelected(entry)}
                      className="hover:bg-slate-50 cursor-pointer"
                    >
                      <td className="px-2.5 py-1.5 font-mono-num whitespace-nowrap text-slate-700">
                        {formatIstTime(entry.ts)}
                      </td>
                      <td className="px-2.5 py-1.5 font-semibold uppercase text-[10px] text-slate-900">
                        {entry.action}
                      </td>
                      <td className="px-2.5 py-1.5 font-mono text-slate-700">
                        {(entry.batch_ids || []).join(', ') || (entry.files || []).length + ' file(s)'}
                      </td>
                      <td className="px-2.5 py-1.5 font-mono-num text-slate-800">{entry.pages || 0}</td>
                      <td className="px-2.5 py-1.5 text-indigo-700 font-medium">
                        {(entry.order_ids || []).length > 0
                          ? `${entry.order_ids!.length} order(s) — view`
                          : 'View files'}
                      </td>
                      <td className="px-2.5 py-1.5 text-slate-500">{entry.user || '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {/* Detail Modal */}
      {selected && (
        <div
          className="fixed inset-0 z-50 bg-slate-950/60 flex items-center justify-center p-4"
          onClick={() => setSelected(null)}
        >
          <div
            className="bg-white rounded-xl border border-slate-200 max-w-lg w-full max-h-[80vh] overflow-y-auto p-4 space-y-3 shadow-xl text-xs"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2">
                <FileText className="w-4 h-4 text-indigo-600" />
                <h4 className="text-sm font-semibold text-slate-900">
                  Print Log · {selected.action.toUpperCase()} ({formatIstTime(selected.ts)})
                </h4>
              </div>
              <button type="button" onClick={() => setSelected(null)} className="p-1 rounded hover:bg-slate-100">
                <X className="w-4 h-4 text-slate-500" />
              </button>
            </div>
            <div className="grid grid-cols-2 gap-2 text-[11px]">
              <div><span className="text-slate-500">By:</span> <strong className="text-slate-900">{selected.user || '—'}</strong></div>
              <div><span className="text-slate-500">Pages:</span> <strong className="text-slate-900">{selected.pages || 0}</strong></div>
              {selected.label_printer && (
                <div><span className="text-slate-500">Label Printer:</span> <strong className="text-slate-900">{selected.label_printer} ({selected.paper_label})</strong></div>
              )}
              {selected.invoice_printer && (
                <div><span className="text-slate-500">Invoice Printer:</span> <strong className="text-slate-900">{selected.invoice_printer} ({selected.paper_invoice})</strong></div>
              )}
            </div>
            <div>
              <div className="font-semibold text-slate-700 mb-1">Batch IDs ({(selected.batch_ids || []).length})</div>
              {(selected.batch_ids || []).length === 0 ? (
                <div className="text-slate-500">No batch IDs recorded for this action.</div>
              ) : (
                <div className="flex flex-wrap gap-1.5 bg-slate-50 border border-slate-200 rounded-lg p-2">
                  {selected.batch_ids!.map((bid) => (
                    <span key={bid} className="font-mono text-[11px] px-1.5 py-0.5 rounded bg-white border border-slate-200 text-slate-900 font-semibold">
                      {bid}
                    </span>
                  ))}
                </div>
              )}
            </div>
            <div>
              <div className="font-semibold text-slate-700 mb-1">Files ({(selected.files || []).length})</div>
              <ul className="space-y-1 font-mono text-[11px] bg-slate-50 border border-slate-200 rounded-lg p-2">
                {(selected.files || []).map((f) => (
                  <li key={f} className="text-slate-800 break-all">{f}</li>
                ))}
              </ul>
            </div>
            <div>
              <div className="font-semibold text-slate-700 mb-1">Order IDs ({(selected.order_ids || []).length})</div>
              {(selected.order_ids || []).length === 0 ? (
                <div className="text-slate-500">No text Order IDs parsed for this action.</div>
              ) : (
                <div className="flex flex-wrap gap-1.5 bg-slate-50 border border-slate-200 rounded-lg p-2">
                  {selected.order_ids!.map((oid) => (
                    <span key={oid} className="font-mono text-[11px] px-1.5 py-0.5 rounded bg-white border border-slate-200 text-slate-800">
                      {oid}
                    </span>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </section>
  );
};
