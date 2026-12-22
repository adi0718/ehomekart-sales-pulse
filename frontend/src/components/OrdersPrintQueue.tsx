import React, { useCallback, useEffect, useMemo, useState } from 'react';
import type { Session } from '@supabase/supabase-js';
import {
  CheckCircle2,
  Files,
  FolderOpen,
  Loader2,
  Merge,
  Printer,
  RefreshCw,
  Trash2,
} from 'lucide-react';
import { formatIstTime, getIstDateStr } from '../lib/logFilters';

export interface PrintQueueItem {
  id: string;
  channel: string;
  time: string;
  code: string;
  is_merged: boolean;
  label_file: string;
  label_pages: number;
  invoice_file: string;
  invoice_pages: number;
  extra_files?: string[];
  size_bytes: number;
  modified_at: string;
}

export interface PrintQueuePrinter {
  name: string;
  default: boolean;
  status: string;
  is_label_printer: boolean;
}

export interface PrintQueueManifest {
  date: string;
  folder: string;
  scanned_at: string;
  items: PrintQueueItem[];
  summary: {
    item_count: number;
    label_pages: number;
    invoice_pages: number;
    printed_files: number;
    deleted_files: number;
  };
  printers?: PrintQueuePrinter[];
}

interface OrdersPrintQueueProps {
  session: Session | null;
  onCountChange?: (count: number) => void;
}

const CHANNEL_BADGE: Record<string, string> = {
  FLEX: 'bg-orange-100 text-orange-800 border-orange-200',
  DF: 'bg-blue-100 text-blue-800 border-blue-200',
  FC: 'bg-pink-100 text-pink-800 border-pink-200',
  FK: 'bg-amber-100 text-amber-800 border-amber-200',
  OTHER: 'bg-slate-100 text-slate-700 border-slate-200',
  MERGED: 'bg-indigo-100 text-indigo-800 border-indigo-200',
};

function filesForItem(item: PrintQueueItem): string[] {
  const out: string[] = [];
  if (item.label_file) out.push(item.label_file);
  if (item.invoice_file) out.push(item.invoice_file);
  if (Array.isArray(item.extra_files)) {
    for (const f of item.extra_files) if (f) out.push(f);
  }
  return out;
}

export const OrdersPrintQueue: React.FC<OrdersPrintQueueProps> = ({ session, onCountChange }) => {
  const todayIst = useMemo(() => getIstDateStr(new Date()), []);
  const [dateStr, setDateStr] = useState<string>(todayIst);
  const [manifest, setManifest] = useState<PrintQueueManifest | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [selectedPrinter, setSelectedPrinter] = useState<string>('');
  const [toast, setToast] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);

  const loadManifest = useCallback(async () => {
    if (!session?.access_token) return;
    setLoading(true);
    try {
      const resp = await fetch(
        `/api/order-actions?print_queue=1&date=${encodeURIComponent(dateStr)}`,
        {
          headers: { Authorization: `Bearer ${session.access_token}` },
          cache: 'no-store',
        }
      );
      if (!resp.ok) return;
      const data = await resp.json();
      const m = (data?.manifest || null) as PrintQueueManifest | null;
      setManifest(m);
      onCountChange?.(m?.summary?.item_count ?? 0);
      if (m?.items) {
        const validSet = new Set(m.items.map((it) => it.id));
        setSelectedIds((prev) => prev.filter((id) => validSet.has(id)));
      }
      if (!selectedPrinter && Array.isArray(m?.printers) && m.printers.length > 0) {
        const def = m.printers.find((p) => p.default) || m.printers[0];
        if (def?.name) setSelectedPrinter(def.name);
      }
    } catch {
      // ignore transient network errors on background poll
    } finally {
      setLoading(false);
    }
  }, [dateStr, onCountChange, selectedPrinter, session?.access_token]);

  useEffect(() => {
    loadManifest();
    const timer = window.setInterval(loadManifest, 20000);
    return () => window.clearInterval(timer);
  }, [loadManifest]);

  const runQueueAction = useCallback(
    async (
      printAction: 'scan' | 'merge' | 'mark_printed' | 'delete' | 'print',
      files: string[] = [],
      extra: { printer?: string; confirmText?: string } = {}
    ) => {
      if (!session?.access_token) return;
      if (extra.confirmText && !window.confirm(extra.confirmText)) return;
      setBusyAction(printAction);
      setToast(null);
      try {
        const resp = await fetch('/api/order-actions', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            Authorization: `Bearer ${session.access_token}`,
          },
          body: JSON.stringify({
            action: 'print_queue',
            print_action: printAction,
            date: dateStr,
            files,
            printer: extra.printer || '',
          }),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data?.ok) {
          setToast({ kind: 'err', text: data?.error || `Action '${printAction}' failed.` });
          return;
        }
        setToast({
          kind: 'ok',
          text: data?.message || `Queued '${printAction}' — folder refreshes in a few seconds.`,
        });
        if (printAction === 'merge' || printAction === 'mark_printed' || printAction === 'delete') {
          setSelectedIds([]);
        }
        window.setTimeout(loadManifest, 4500);
        window.setTimeout(loadManifest, 9000);
      } catch (err) {
        setToast({ kind: 'err', text: err instanceof Error ? err.message : 'Request failed' });
      } finally {
        setBusyAction(null);
      }
    },
    [dateStr, loadManifest, session?.access_token]
  );

  const items = manifest?.items || [];
  const printers = manifest?.printers || [];
  const selectedItems = useMemo(
    () => items.filter((it) => selectedIds.includes(it.id)),
    [items, selectedIds]
  );
  const selectedFiles = useMemo(
    () => selectedItems.flatMap(filesForItem),
    [selectedItems]
  );
  const selectedLabels = useMemo(
    () => selectedItems.reduce((sum, it) => sum + (it.label_pages || 0), 0),
    [selectedItems]
  );

  const toggleId = (id: string) => {
    setSelectedIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]
    );
  };

  return (
    <section className="bg-white rounded-xl border border-slate-200 border-l-4 border-l-indigo-500 p-3.5 shadow-2xs space-y-3">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <FolderOpen className="w-4 h-4 text-indigo-600" />
          <h3 className="text-sm font-semibold text-slate-900">Print Queue</h3>
          <span className="text-[11px] font-medium px-2 py-0.5 rounded-full bg-indigo-50 text-indigo-700 border border-indigo-200">
            {manifest?.summary?.item_count ?? 0} in TO_PRINT
          </span>
          {(manifest?.summary?.label_pages ?? 0) > 0 && (
            <span className="text-[11px] text-slate-500">
              {manifest?.summary.label_pages} lbl · {manifest?.summary.invoice_pages} inv
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <input
            type="date"
            value={dateStr}
            onChange={(e) => setDateStr(e.target.value || todayIst)}
            className="text-xs border border-slate-200 rounded-lg px-2 py-1 text-slate-700 bg-white"
          />
          <button
            type="button"
            onClick={() => runQueueAction('scan')}
            disabled={busyAction !== null}
            className="inline-flex items-center gap-1 text-xs font-medium px-2.5 py-1 rounded-lg border border-slate-200 text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            {busyAction === 'scan' || loading ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
            ) : (
              <RefreshCw className="w-3.5 h-3.5" />
            )}
            Refresh Folder
          </button>
        </div>
      </div>

      {/* Toast */}
      {toast && (
        <div
          className={`text-xs px-3 py-1.5 rounded-lg border ${
            toast.kind === 'ok'
              ? 'bg-emerald-50 border-emerald-200 text-emerald-800'
              : 'bg-rose-50 border-rose-200 text-rose-800'
          }`}
        >
          {toast.text}
        </div>
      )}

      {/* Quick Selectors */}
      {items.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
          <button
            type="button"
            onClick={() =>
              setSelectedIds(items.filter((i) => i.channel === 'FLEX').map((i) => i.id))
            }
            className="px-2 py-0.5 rounded-md border border-orange-200 bg-orange-50 text-orange-800 hover:bg-orange-100"
          >
            Select Flex
          </button>
          <button
            type="button"
            onClick={() =>
              setSelectedIds(items.filter((i) => i.channel !== 'FLEX').map((i) => i.id))
            }
            className="px-2 py-0.5 rounded-md border border-slate-200 bg-slate-50 text-slate-700 hover:bg-slate-100"
          >
            Select Other
          </button>
          <button
            type="button"
            onClick={() => setSelectedIds(items.map((i) => i.id))}
            className="px-2 py-0.5 rounded-md border border-slate-200 text-slate-600 hover:bg-slate-50"
          >
            Select All
          </button>
          {selectedIds.length > 0 && (
            <button
              type="button"
              onClick={() => setSelectedIds([])}
              className="px-2 py-0.5 rounded-md text-slate-500 hover:text-slate-800"
            >
              Clear ({selectedIds.length})
            </button>
          )}
        </div>
      )}

      {/* Items List */}
      {items.length === 0 ? (
        <div className="rounded-lg border border-dashed border-slate-200 bg-slate-50/70 px-3 py-4 text-center text-xs text-slate-500">
          {manifest
            ? 'TO_PRINT folder is empty for this date. Manual prints/deletes are auto-detected within ~30s.'
            : 'Waiting for first folder scan from office-pc… click Refresh Folder.'}
        </div>
      ) : (
        <div className="divide-y divide-slate-100 border border-slate-200 rounded-lg overflow-hidden">
          {items.map((item) => {
            const checked = selectedIds.includes(item.id);
            const badgeCls = CHANNEL_BADGE[item.channel] || CHANNEL_BADGE.OTHER;
            const rowFiles = filesForItem(item);
            return (
              <div
                key={item.id}
                className={`flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-xs transition-colors ${
                  checked ? 'bg-indigo-50/60' : 'bg-white hover:bg-slate-50/70'
                }`}
              >
                <label className="flex items-center gap-2.5 min-w-0 flex-1 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={() => toggleId(item.id)}
                    className="rounded border-slate-300 text-indigo-600 focus:ring-indigo-500"
                  />
                  <span className={`px-1.5 py-0.5 rounded border text-[10px] font-semibold ${badgeCls}`}>
                    {item.channel}
                  </span>
                  <span className="font-mono text-slate-700 font-medium">{item.time}</span>
                  <span className="font-mono text-slate-900 font-semibold truncate">
                    {item.code || item.label_file || item.invoice_file}
                  </span>
                  {item.is_merged && (
                    <span className="px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-700 border border-indigo-200 text-[10px]">
                      Merged
                    </span>
                  )}
                  <span className="text-slate-500 whitespace-nowrap">
                    {item.label_pages > 0 ? `${item.label_pages} lbl` : '—'} ·{' '}
                    {item.invoice_pages > 0 ? `${item.invoice_pages} inv` : '—'}
                  </span>
                </label>

                <div className="flex items-center gap-1">
                  <button
                    type="button"
                    title="Mark Printed (move to PRINTED\)"
                    disabled={busyAction !== null}
                    onClick={() => runQueueAction('mark_printed', rowFiles)}
                    className="p-1.5 rounded-md border border-emerald-200 text-emerald-700 hover:bg-emerald-50 disabled:opacity-40"
                  >
                    <CheckCircle2 className="w-3.5 h-3.5" />
                  </button>
                  <button
                    type="button"
                    title="Delete from TO_PRINT\"
                    disabled={busyAction !== null}
                    onClick={() =>
                      runQueueAction('delete', rowFiles, {
                        confirmText: `Remove ${item.channel} ${item.code || item.time} from TO_PRINT\\? (Moved safely to _archive\\deleted_from_portal\\)`,
                      })
                    }
                    className="p-1.5 rounded-md border border-rose-200 text-rose-700 hover:bg-rose-50 disabled:opacity-40"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Bulk Action Bar */}
      {selectedIds.length > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-slate-50 border border-slate-200 px-3 py-2 text-xs">
          <div className="flex items-center gap-1.5 text-slate-700 font-medium">
            <Files className="w-3.5 h-3.5 text-indigo-600" />
            Selected: {selectedIds.length} item(s) · {selectedLabels} label(s)
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {selectedIds.length >= 2 && (
              <button
                type="button"
                disabled={busyAction !== null}
                onClick={() => runQueueAction('merge', selectedFiles)}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-indigo-600 text-white font-medium hover:bg-indigo-700 disabled:opacity-50"
              >
                {busyAction === 'merge' ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Merge className="w-3.5 h-3.5" />}
                Merge Selected
              </button>
            )}

            {printers.length > 0 && (
              <select
                value={selectedPrinter}
                onChange={(e) => setSelectedPrinter(e.target.value)}
                className="text-xs border border-slate-200 rounded-lg px-2 py-1 bg-white text-slate-700 max-w-[180px]"
              >
                {printers.map((p) => (
                  <option key={p.name} value={p.name}>
                    {p.is_label_printer ? '[LBL] ' : ''}
                    {p.name}
                  </option>
                ))}
              </select>
            )}

            <button
              type="button"
              disabled={busyAction !== null}
              onClick={() =>
                runQueueAction('print', selectedFiles, {
                  printer: selectedPrinter,
                  confirmText: `Send ${selectedFiles.length} PDF(s) to printer "${selectedPrinter || 'default'}"?`,
                })
              }
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-slate-800 text-white font-medium hover:bg-slate-900 disabled:opacity-50"
            >
              {busyAction === 'print' ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Printer className="w-3.5 h-3.5" />}
              Print
            </button>

            <button
              type="button"
              disabled={busyAction !== null}
              onClick={() => runQueueAction('mark_printed', selectedFiles)}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-emerald-300 bg-emerald-50 text-emerald-800 font-medium hover:bg-emerald-100 disabled:opacity-50"
            >
              <CheckCircle2 className="w-3.5 h-3.5" />
              Mark Printed
            </button>

            <button
              type="button"
              disabled={busyAction !== null}
              onClick={() =>
                runQueueAction('delete', selectedFiles, {
                  confirmText: `Remove ${selectedFiles.length} PDF(s) from TO_PRINT\\? (Recoverable in _archive\\deleted_from_portal\\)`,
                })
              }
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-rose-200 bg-rose-50 text-rose-700 font-medium hover:bg-rose-100 disabled:opacity-50"
            >
              <Trash2 className="w-3.5 h-3.5" />
              Delete
            </button>
          </div>
        </div>
      )}

      {/* Footer Metadata */}
      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-500">
        <span>
          {manifest?.summary?.printed_files ?? 0} in PRINTED\ · {manifest?.summary?.deleted_files ?? 0} deleted ·
          Auto-syncs folder every 30s
        </span>
        <span>
          {manifest?.scanned_at ? `Scanned ${formatIstTime(manifest.scanned_at)} IST` : 'Not scanned yet'}
        </span>
      </div>
    </section>
  );
};
