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

export const OrdersPrintLogs: React.FC<OrdersPrintLogsProps> = ({ session }) => {
  const todayIst = getIstDateStr(new Date());
  const [logs, setLogs] = useState<PrintLogEntry[]>([]);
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
          {audit?.mismatches && audit.mismatches.length > 0 && (
            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-bold bg-amber-50 text-amber-800 border border-amber-200">
              <AlertTriangle className="w-3 h-3" /> {audit.mismatches.length} mismatch
            </span>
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
                <div className="rounded-lg border border-slate-200 p-2 bg-white">
                  <div className="text-[10px] text-slate-500">Mismatches</div>
                  <div className={`text-sm font-bold font-mono-num ${audit.mismatches.length ? 'text-rose-700' : 'text-emerald-700'}`}>
                    {audit.mismatches.length}
                  </div>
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
