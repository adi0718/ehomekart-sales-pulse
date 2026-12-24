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
  Settings2,
  SlidersHorizontal,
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
  small_mrp_file?: string;
  small_mrp_count?: number;
  large_mrp_file?: string;
  large_mrp_count?: number;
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

export interface MissingMrpAlert {
  batch_id: string;
  order_id: string;
  invoice_number?: string;
  awb?: string;
  asin: string;
  qty: number;
  mrp_format?: 'small' | 'a5';
  detected_at?: string;
}

export interface PrintQueueManifest {
  date: string;
  folder: string;
  scanned_at: string;
  items: PrintQueueItem[];
  missing_mrp_alerts?: MissingMrpAlert[];
  summary: {
    item_count: number;
    label_pages: number;
    invoice_pages: number;
    printed_files: number;
    deleted_files: number;
  };
  printers?: PrintQueuePrinter[];
}

interface PrinterAdvancedSettings {
  paper: string;
  scaling: 'fit' | 'shrink' | 'noscale';
  orientation: 'auto' | 'portrait' | 'landscape';
  duplex: 'simplex' | 'duplexlong' | 'duplexshort';
  copies: number;
}

interface SavedPrintPrefs {
  labelPrinter: string;
  invoicePrinter: string;
  mrpPrinter: string;
  mrpFormat: 'small' | 'a5';
  labelSettings: PrinterAdvancedSettings;
  invoiceSettings: PrinterAdvancedSettings;
  autoMovePrinted: boolean;
}

interface OrdersPrintQueueProps {
  session: Session | null;
  onCountChange?: (count: number) => void;
}

const PREFS_STORAGE_KEY = 'ehk_print_prefs_v1';
const DEFAULT_LABEL_PRINTER = 'TSC DA310';
const DEFAULT_INVOICE_PRINTER = 'HP LaserJet Pro MFP M126 plus series';
const DEFAULT_MRP_PRINTER = 'TSC DA310 (Copy 2)';

const DEFAULT_LABEL_SETTINGS: PrinterAdvancedSettings = {
  paper: '4x6',
  scaling: 'fit',
  orientation: 'auto',
  duplex: 'simplex',
  copies: 1,
};

const DEFAULT_INVOICE_SETTINGS: PrinterAdvancedSettings = {
  paper: 'A5',
  scaling: 'fit',
  orientation: 'portrait',
  duplex: 'simplex',
  copies: 1,
};

function loadSavedPrefs(): SavedPrintPrefs {
  try {
    const raw = localStorage.getItem(PREFS_STORAGE_KEY);
    if (raw) {
      const p = JSON.parse(raw) as Partial<SavedPrintPrefs>;
      return {
        labelPrinter:
          typeof p.labelPrinter === 'string' && p.labelPrinter
            ? p.labelPrinter
            : DEFAULT_LABEL_PRINTER,
        invoicePrinter:
          typeof p.invoicePrinter === 'string' && p.invoicePrinter
            ? p.invoicePrinter
            : DEFAULT_INVOICE_PRINTER,
        mrpPrinter:
          typeof p.mrpPrinter === 'string' && p.mrpPrinter
            ? p.mrpPrinter
            : DEFAULT_MRP_PRINTER,
        mrpFormat: p.mrpFormat === 'a5' ? 'a5' : 'small',
        labelSettings: { ...DEFAULT_LABEL_SETTINGS, ...(p.labelSettings || {}) },
        invoiceSettings: { ...DEFAULT_INVOICE_SETTINGS, ...(p.invoiceSettings || {}) },
        autoMovePrinted: p.autoMovePrinted !== false,
      };
    }
  } catch {
    // ignore storage errors
  }
  return {
    labelPrinter: DEFAULT_LABEL_PRINTER,
    invoicePrinter: DEFAULT_INVOICE_PRINTER,
    mrpPrinter: DEFAULT_MRP_PRINTER,
    mrpFormat: 'small',
    labelSettings: { ...DEFAULT_LABEL_SETTINGS },
    invoiceSettings: { ...DEFAULT_INVOICE_SETTINGS },
    autoMovePrinted: true,
  };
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
  if (item.small_mrp_file) out.push(item.small_mrp_file);
  if (item.large_mrp_file) out.push(item.large_mrp_file);
  if (Array.isArray(item.extra_files)) {
    for (const f of item.extra_files) if (f) out.push(f);
  }
  return Array.from(new Set(out));
}

export const OrdersPrintQueue: React.FC<OrdersPrintQueueProps> = ({ session, onCountChange }) => {
  const todayIst = useMemo(() => getIstDateStr(new Date()), []);
  const tomorrowIst = useMemo(() => {
    const ms = Date.now() + 5.5 * 3600 * 1000 + 86400000;
    return new Date(ms).toISOString().slice(0, 10);
  }, []);
  const isPost4PmIst = useMemo(() => {
    const hr = new Date(Date.now() + 5.5 * 3600 * 1000).getUTCHours();
    return hr >= 16;
  }, []);
  const [dateStr, setDateStr] = useState<string>(todayIst);
  const [tomorrowCount, setTomorrowCount] = useState<number>(0);
  const [autoPrintEnabled, setAutoPrintEnabled] = useState<boolean>(false);
  const [daytimeOnly, setDaytimeOnly] = useState<boolean>(true);
  const [savingAutoCfg, setSavingAutoCfg] = useState<boolean>(false);
  const [manifest, setManifest] = useState<PrintQueueManifest | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [prefs, setPrefs] = useState<SavedPrintPrefs>(() => loadSavedPrefs());
  const [showLabelAdv, setShowLabelAdv] = useState<boolean>(false);
  const [showInvoiceAdv, setShowInvoiceAdv] = useState<boolean>(false);
  const [showPrinterSettings, setShowPrinterSettings] = useState<boolean>(false);
  const [reprintOrderId, setReprintOrderId] = useState<string>('');
  const [reprintDocs, setReprintDocs] = useState<Record<'small_mrp' | 'large_mrp' | 'shipping_label' | 'invoice', boolean>>({
    small_mrp: true,
    large_mrp: false,
    shipping_label: false,
    invoice: false,
  });
  const [reprinting, setReprinting] = useState<boolean>(false);
  const [toast, setToast] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);
  const [mrpForms, setMrpForms] = useState<Record<string, { merchant_sku: string; mrp: string; title: string; fnsku: string }>>({});
  const [busyMrpKey, setBusyMrpKey] = useState<string | null>(null);

  useEffect(() => {
    try {
      localStorage.setItem(PREFS_STORAGE_KEY, JSON.stringify(prefs));
    } catch {
      // ignore storage quota errors
    }
  }, [prefs]);

  const loadManifest = useCallback(async () => {
    if (!session?.access_token) return;
    setLoading(true);
    const ctrl = new AbortController();
    const timer = window.setTimeout(() => ctrl.abort(), 12000);
    try {
      const resp = await fetch(
        `/api/order-actions?print_queue=1&date=${encodeURIComponent(dateStr)}`,
        {
          headers: { Authorization: `Bearer ${session.access_token}` },
          cache: 'no-store',
          signal: ctrl.signal,
        }
      );
      if (resp.status === 504) {
        setToast({ kind: 'err', text: 'Supabase DB timing out (504) — retrying automatically.' });
        return;
      }
      if (!resp.ok) return;
      const data = await resp.json();
      const m = (data?.manifest || null) as PrintQueueManifest | null;
      setManifest(m);
      if (typeof data?.tomorrowItemCount === 'number') {
        setTomorrowCount(data.tomorrowItemCount);
      }
      if (data?.printConfig && typeof data.printConfig === 'object') {
        setAutoPrintEnabled(Boolean(data.printConfig.auto_print_enabled));
        setDaytimeOnly(data.printConfig.daytime_only !== false);
      }
      if (dateStr === todayIst) {
        onCountChange?.(m?.summary?.item_count ?? 0);
      }
      if (m?.items) {
        const validSet = new Set(m.items.map((it) => it.id));
        setSelectedIds((prev) => prev.filter((id) => validSet.has(id)));
      }
      if (Array.isArray(m?.printers) && m.printers.length > 0) {
        const pList = m.printers;
        setPrefs((prev) => {
          const valid = new Set(pList.map((p) => p.name));
          let nextLabel = prev.labelPrinter && valid.has(prev.labelPrinter) ? prev.labelPrinter : '';
          let nextInv = prev.invoicePrinter && valid.has(prev.invoicePrinter) ? prev.invoicePrinter : '';
          if (!nextLabel) {
            const lblP = pList.find((p) => p.is_label_printer) || pList.find((p) => p.default) || pList[0];
            nextLabel = lblP?.name || '';
          }
          if (!nextInv) {
            const invP = pList.find((p) => !p.is_label_printer) || pList.find((p) => p.default) || pList[0];
            nextInv = invP?.name || '';
          }
          let nextMrp = prev.mrpPrinter && valid.has(prev.mrpPrinter) ? prev.mrpPrinter : '';
          if (!nextMrp) {
            const mrpP =
              pList.find((p) => p.name.toLowerCase().includes('copy 2')) ||
              pList.find((p) => p.is_label_printer) ||
              pList[0];
            nextMrp = mrpP?.name || '';
          }
          if (
            nextLabel === prev.labelPrinter &&
            nextInv === prev.invoicePrinter &&
            nextMrp === prev.mrpPrinter
          ) {
            return prev;
          }
          return { ...prev, labelPrinter: nextLabel, invoicePrinter: nextInv, mrpPrinter: nextMrp };
        });
      }
    } catch {
      // ignore transient network errors on background poll
    } finally {
      window.clearTimeout(timer);
      setLoading(false);
    }
  }, [dateStr, onCountChange, session?.access_token, todayIst]);

  useEffect(() => {
    loadManifest();
    const timer = window.setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return;
      loadManifest();
    }, 30000);
    return () => window.clearInterval(timer);
  }, [loadManifest]);

  const runQueueAction = useCallback(
    async (
      printAction: 'scan' | 'merge' | 'mark_printed' | 'delete' | 'print' | 'printer_prefs',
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
            label_printer: prefs.labelPrinter,
            invoice_printer: prefs.invoicePrinter,
            mrp_printer: prefs.mrpPrinter,
            mrp_format: prefs.mrpFormat,
            label_settings: prefs.labelSettings,
            invoice_settings: prefs.invoiceSettings,
            auto_move_printed: prefs.autoMovePrinted,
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
        if (printAction === 'merge' || printAction === 'mark_printed' || printAction === 'delete' || printAction === 'print') {
          setSelectedIds([]);
        }
        if (printAction === 'print') {
          // Give Acrobat/Sumatra + auto-move to PRINTED\ time to finish syncing
          window.setTimeout(loadManifest, 5000);
          window.setTimeout(loadManifest, 13000);
        } else if (printAction !== 'printer_prefs') {
          window.setTimeout(loadManifest, 4500);
          window.setTimeout(loadManifest, 9000);
        }
      } catch (err) {
        setToast({ kind: 'err', text: err instanceof Error ? err.message : 'Request failed' });
      } finally {
        setBusyAction(null);
      }
    },
    [dateStr, loadManifest, prefs, session?.access_token]
  );

  const saveAutoPrintConfig = useCallback(
    async (nextAuto: boolean, nextDaytime: boolean) => {
      if (!session?.access_token) return;
      setSavingAutoCfg(true);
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
            print_action: 'save_config',
            config: {
              auto_print_enabled: nextAuto,
              daytime_only: nextDaytime,
              quiet_start_hour: 9,
              quiet_end_hour: 19,
              auto_move_printed: prefs.autoMovePrinted,
              label_printer: prefs.labelPrinter,
              invoice_printer: prefs.invoicePrinter,
              label_settings: prefs.labelSettings,
              invoice_settings: prefs.invoiceSettings,
            },
          }),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data?.ok) {
          setToast({ kind: 'err', text: data?.error || 'Could not save Auto-Print settings.' });
          return;
        }
        setAutoPrintEnabled(Boolean(data?.printConfig?.auto_print_enabled));
        setDaytimeOnly(data?.printConfig?.daytime_only !== false);
        setToast({ kind: 'ok', text: data?.message || 'Auto-Print settings saved.' });
      } catch (err) {
        setToast({ kind: 'err', text: err instanceof Error ? err.message : 'Save failed' });
      } finally {
        setSavingAutoCfg(false);
      }
    },
    [prefs, session?.access_token]
  );

  const items = (manifest?.items || []).filter(
    (item) =>
      item.label_pages > 0 ||
      item.invoice_pages > 0 ||
      (item.small_mrp_count || 0) > 0 ||
      (item.large_mrp_count || 0) > 0
  );
  const missingMrpAlerts = manifest?.missing_mrp_alerts || [];
  const printers = manifest?.printers || [];

  const handleMrpRecovery = useCallback(
    async (alert: MissingMrpAlert, mode: 'mrp_fill_print' | 'mrp_reload_print') => {
      if (!session?.access_token) return;
      const key = `${alert.batch_id}:${alert.asin}`;
      const form = mrpForms[key] || { merchant_sku: '', mrp: '', title: '', fnsku: '' };
      if (mode === 'mrp_fill_print' && (!form.merchant_sku.trim() || !form.mrp.trim() || !form.title.trim())) {
        setToast({ kind: 'err', text: 'Enter Merchant SKU, MRP, and Title before printing.' });
        return;
      }
      setBusyMrpKey(key);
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
            print_action: mode,
            date: dateStr,
            batch_id: alert.batch_id,
            order_id: alert.order_id,
            asin: alert.asin,
            qty: alert.qty,
            mrp_printer: prefs.mrpPrinter,
            mrp_format: alert.mrp_format || prefs.mrpFormat,
            label_printer: prefs.labelPrinter,
            invoice_printer: prefs.invoicePrinter,
            auto_move_printed: prefs.autoMovePrinted,
            print_now: true,
            ...(mode === 'mrp_fill_print'
              ? {
                  merchant_sku: form.merchant_sku.trim(),
                  mrp: Number(form.mrp) || 0,
                  title: form.title.trim(),
                  fnsku: form.fnsku.trim(),
                }
              : {}),
          }),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data?.ok) {
          setToast({ kind: 'err', text: data?.error || 'MRP recovery failed.' });
          return;
        }
        setToast({
          kind: 'ok',
          text:
            mode === 'mrp_fill_print'
              ? `Saved ${alert.asin} and queued MRP label print on office-pc.`
              : `Reloaded Excel and queued ${alert.asin} MRP label print.`,
        });
        window.setTimeout(loadManifest, 4000);
        window.setTimeout(loadManifest, 9000);
      } catch (err) {
        setToast({ kind: 'err', text: err instanceof Error ? err.message : 'MRP recovery failed' });
      } finally {
        setBusyMrpKey(null);
      }
    },
    [dateStr, loadManifest, mrpForms, prefs, session?.access_token]
  );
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

  const renderAdvancedPanel = (kind: 'label' | 'invoice') => {
    const s = kind === 'label' ? prefs.labelSettings : prefs.invoiceSettings;
    const printerName = kind === 'label' ? prefs.labelPrinter : prefs.invoicePrinter;
    const updateField = <K extends keyof PrinterAdvancedSettings>(
      key: K,
      value: PrinterAdvancedSettings[K]
    ) => {
      setPrefs((prev) => ({
        ...prev,
        [kind === 'label' ? 'labelSettings' : 'invoiceSettings']: {
          ...(kind === 'label' ? prev.labelSettings : prev.invoiceSettings),
          [key]: value,
        },
      }));
    };

    const papers = kind === 'label' ? ['4x6', '4x4', 'A5', 'A4', 'Auto'] : ['A4', 'A5', 'Letter', 'Auto'];

    return (
      <div className="mt-2 pt-2 border-t border-slate-200/80 grid grid-cols-2 sm:grid-cols-3 gap-2 text-[11px]">
        <label className="flex flex-col gap-0.5 text-slate-600">
          <span>Paper Size</span>
          <select
            value={s.paper}
            onChange={(e) => updateField('paper', e.target.value)}
            className="border border-slate-200 rounded-md px-1.5 py-1 bg-white text-slate-800"
          >
            {papers.map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
          </select>
        </label>

        <label className="flex flex-col gap-0.5 text-slate-600">
          <span>Scaling</span>
          <select
            value={s.scaling}
            onChange={(e) => updateField('scaling', e.target.value as PrinterAdvancedSettings['scaling'])}
            className="border border-slate-200 rounded-md px-1.5 py-1 bg-white text-slate-800"
          >
            <option value="fit">Fit to page</option>
            <option value="shrink">Shrink oversized</option>
            <option value="noscale">Actual size</option>
          </select>
        </label>

        <label className="flex flex-col gap-0.5 text-slate-600">
          <span>Orientation</span>
          <select
            value={s.orientation}
            onChange={(e) =>
              updateField('orientation', e.target.value as PrinterAdvancedSettings['orientation'])
            }
            className="border border-slate-200 rounded-md px-1.5 py-1 bg-white text-slate-800"
          >
            <option value="auto">Auto</option>
            <option value="portrait">Portrait</option>
            <option value="landscape">Landscape</option>
          </select>
        </label>

        {kind === 'invoice' && (
          <label className="flex flex-col gap-0.5 text-slate-600">
            <span>Sides / Duplex</span>
            <select
              value={s.duplex}
              onChange={(e) =>
                updateField('duplex', e.target.value as PrinterAdvancedSettings['duplex'])
              }
              className="border border-slate-200 rounded-md px-1.5 py-1 bg-white text-slate-800"
            >
              <option value="simplex">One-sided</option>
              <option value="duplexlong">Two-sided (long)</option>
              <option value="duplexshort">Two-sided (short)</option>
            </select>
          </label>
        )}

        <label className="flex flex-col gap-0.5 text-slate-600">
          <span>Copies</span>
          <input
            type="number"
            min={1}
            max={20}
            value={s.copies}
            onChange={(e) =>
              updateField('copies', Math.max(1, Math.min(20, Number(e.target.value) || 1)))
            }
            className="border border-slate-200 rounded-md px-1.5 py-1 bg-white text-slate-800"
          />
        </label>

        <div className="flex items-end">
          <button
            type="button"
            disabled={!printerName || busyAction !== null}
            onClick={() => runQueueAction('printer_prefs', [], { printer: printerName })}
            className="w-full inline-flex items-center justify-center gap-1 px-2 py-1 rounded-md border border-slate-300 bg-white text-slate-700 hover:bg-slate-50 disabled:opacity-40 cursor-pointer"
          >
            <SlidersHorizontal className="w-3 h-3" />
            Windows Prefs
          </button>
        </div>
      </div>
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
          <button
            type="button"
            disabled={savingAutoCfg}
            onClick={() => saveAutoPrintConfig(!autoPrintEnabled, daytimeOnly)}
            className={`inline-flex items-center gap-1.5 text-[11px] font-semibold px-2.5 py-1 rounded-lg border cursor-pointer transition-colors disabled:opacity-50 ${
              autoPrintEnabled
                ? 'bg-emerald-600 text-white border-emerald-700 hover:bg-emerald-700'
                : 'bg-slate-50 text-slate-700 border-slate-200 hover:bg-slate-100'
            }`}
            title="When ON, newly processed OK batches print automatically and move to PRINTED\"
          >
            <Printer className="w-3 h-3" />
            Auto-Print: {autoPrintEnabled ? 'ON' : 'OFF'}
          </button>
          {autoPrintEnabled && (
            <label className="inline-flex items-center gap-1 text-[11px] text-slate-600 bg-emerald-50 border border-emerald-200 rounded-lg px-2 py-1 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={daytimeOnly}
                disabled={savingAutoCfg}
                onChange={(e) => saveAutoPrintConfig(autoPrintEnabled, e.target.checked)}
                className="rounded border-slate-300 text-emerald-600"
              />
              9 AM–7 PM only
            </label>
          )}
          <label className="inline-flex items-center gap-1.5 text-[11px] text-slate-600 bg-slate-50 border border-slate-200 rounded-lg px-2 py-1 cursor-pointer select-none">
            <input
              type="checkbox"
              checked={prefs.autoMovePrinted}
              onChange={(e) => setPrefs((p) => ({ ...p, autoMovePrinted: e.target.checked }))}
              className="rounded border-slate-300 text-emerald-600 focus:ring-emerald-500"
            />
            Auto-move to PRINTED\
          </label>
          <div className="inline-flex rounded-lg border border-slate-200 bg-white overflow-hidden text-[11px]">
            <button
              type="button"
              onClick={() => setDateStr(todayIst)}
              className={`px-2 py-1 font-semibold cursor-pointer ${
                dateStr === todayIst ? 'bg-slate-900 text-white' : 'text-slate-600 hover:bg-slate-50'
              }`}
            >
              Today
            </button>
            <button
              type="button"
              onClick={() => setDateStr(tomorrowIst)}
              className={`px-2 py-1 font-semibold cursor-pointer ${
                dateStr === tomorrowIst
                  ? 'bg-indigo-600 text-white'
                  : isPost4PmIst || tomorrowCount > 0
                  ? 'bg-indigo-50 text-indigo-700 hover:bg-indigo-100'
                  : 'text-slate-600 hover:bg-slate-50'
              }`}
            >
              Tmr{tomorrowCount > 0 ? ` (${tomorrowCount})` : ''}
            </button>
          </div>
          <input
            type="date"
            value={dateStr}
            onChange={(e) => setDateStr(e.target.value || todayIst)}
            className="text-xs border border-slate-200 rounded-lg px-2 py-1 text-slate-700 bg-white"
          />
          <button
            type="button"
            onClick={() => setShowPrinterSettings((v) => !v)}
            className={`inline-flex items-center gap-1 text-xs font-medium px-2.5 py-1 rounded-lg border cursor-pointer ${
              showPrinterSettings
                ? 'bg-indigo-50 border-indigo-300 text-indigo-800'
                : 'border-slate-200 text-slate-700 hover:bg-slate-50'
            }`}
          >
            <Settings2 className="w-3.5 h-3.5" />
            {showPrinterSettings ? 'Hide Printer Settings' : 'Printer Settings (4)'}
          </button>
          <button
            type="button"
            onClick={() => runQueueAction('scan')}
            disabled={busyAction !== null}
            className="inline-flex items-center gap-1 text-xs font-medium px-2.5 py-1 rounded-lg border border-slate-200 text-slate-700 hover:bg-slate-50 disabled:opacity-50 cursor-pointer"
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

      {/* Dedicated 2x2 Printer Grid: collapsed by default */}
      {showPrinterSettings && (
      <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
        {/* Label Printer Card */}
        <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-slate-800">
              <span className="px-1.5 py-0.5 rounded bg-orange-100 text-orange-800 border border-orange-200 text-[10px]">
                LABELS
              </span>
              <span className="text-slate-500 font-normal">Printer</span>
            </div>
            <button
              type="button"
              onClick={() => setShowLabelAdv((v) => !v)}
              className="inline-flex items-center gap-1 text-[11px] font-medium text-indigo-700 hover:text-indigo-900 cursor-pointer"
            >
              <Settings2 className="w-3 h-3" />
              {showLabelAdv ? 'Hide Advanced' : 'Advanced Settings'}
            </button>
          </div>
          <select
            value={prefs.labelPrinter}
            onChange={(e) => setPrefs((p) => ({ ...p, labelPrinter: e.target.value }))}
            className="mt-1.5 w-full text-xs border border-slate-200 rounded-lg px-2 py-1.5 bg-white text-slate-800"
          >
            {printers.length === 0 ? (
              <option value={prefs.labelPrinter}>
                {prefs.labelPrinter || 'Waiting for printer list from office-pc…'}
              </option>
            ) : (
              printers.map((p) => (
                <option key={p.name} value={p.name}>
                  {p.is_label_printer ? '[LBL] ' : ''}
                  {p.name}
                  {p.default ? ' (Default)' : ''}
                </option>
              ))
            )}
          </select>
          {showLabelAdv && renderAdvancedPanel('label')}
        </div>

        {/* Invoice Printer Card */}
        <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-slate-800">
              <span className="px-1.5 py-0.5 rounded bg-blue-100 text-blue-800 border border-blue-200 text-[10px]">
                INVOICES
              </span>
              <span className="text-slate-500 font-normal">Printer</span>
            </div>
            <button
              type="button"
              onClick={() => setShowInvoiceAdv((v) => !v)}
              className="inline-flex items-center gap-1 text-[11px] font-medium text-indigo-700 hover:text-indigo-900 cursor-pointer"
            >
              <Settings2 className="w-3 h-3" />
              {showInvoiceAdv ? 'Hide Advanced' : 'Advanced Settings'}
            </button>
          </div>
          <select
            value={prefs.invoicePrinter}
            onChange={(e) => setPrefs((p) => ({ ...p, invoicePrinter: e.target.value }))}
            className="mt-1.5 w-full text-xs border border-slate-200 rounded-lg px-2 py-1.5 bg-white text-slate-800"
          >
            {printers.length === 0 ? (
              <option value={prefs.invoicePrinter}>
                {prefs.invoicePrinter || 'Waiting for printer list from office-pc…'}
              </option>
            ) : (
              printers.map((p) => (
                <option key={p.name} value={p.name}>
                  {p.is_label_printer ? '[LBL] ' : ''}
                  {p.name}
                  {p.default ? ' (Default)' : ''}
                </option>
              ))
            )}
          </select>
          {showInvoiceAdv && renderAdvancedPanel('invoice')}
        </div>

        {/* DF SMALL LABEL Printer Card (50x25mm, 1-up, TSC DA310 (Copy 2)) */}
        <div className="rounded-lg border border-emerald-200/80 bg-emerald-50/40 p-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-slate-800">
              <span className="px-1.5 py-0.5 rounded bg-emerald-100 text-emerald-800 border border-emerald-200 text-[10px]">
                DF SMALL LABEL
              </span>
              <span className="text-slate-500 font-normal">Printer</span>
            </div>
            <span className="text-[10px] text-emerald-800 font-medium">50×25mm · 1-up · 100%</span>
          </div>
          <select
            value={prefs.mrpPrinter}
            onChange={(e) => setPrefs((p) => ({ ...p, mrpPrinter: e.target.value }))}
            className="mt-1.5 w-full text-xs border border-slate-200 rounded-lg px-2 py-1.5 bg-white text-slate-800"
          >
            {printers.length === 0 ? (
              <option value={prefs.mrpPrinter}>
                {prefs.mrpPrinter || 'TSC DA310 (Copy 2)'}
              </option>
            ) : (
              printers.map((p) => (
                <option key={p.name} value={p.name}>
                  {p.is_label_printer ? '[LBL] ' : ''}
                  {p.name}
                  {p.default ? ' (Default)' : ''}
                </option>
              ))
            )}
          </select>
          <div className="mt-1.5 flex items-center justify-between text-[10px] text-slate-500">
            <span>Portrait · No Scale · Copies: 1 · Simplex</span>
            <button
              type="button"
              onClick={() => setPrefs((p) => ({ ...p, mrpFormat: 'small' }))}
              className={`px-1.5 py-0.5 rounded font-semibold cursor-pointer ${
                prefs.mrpFormat === 'small' ? 'bg-emerald-600 text-white' : 'bg-white border border-emerald-200 text-emerald-800'
              }`}
            >
              {prefs.mrpFormat === 'small' ? 'Active Default' : 'Set Default'}
            </button>
          </div>
        </div>

        {/* DF LARGE LABEL Printer Card (A5 210x148mm, 2x3 6-up) */}
        <div className="rounded-lg border border-purple-200/80 bg-purple-50/40 p-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-slate-800">
              <span className="px-1.5 py-0.5 rounded bg-purple-100 text-purple-800 border border-purple-200 text-[10px]">
                DF LARGE LABEL
              </span>
              <span className="text-slate-500 font-normal">Printer</span>
            </div>
            <span className="text-[10px] text-purple-800 font-medium">A5 · 2×3 (6-up) · 100%</span>
          </div>
          <select
            value={prefs.invoicePrinter}
            onChange={(e) => setPrefs((p) => ({ ...p, invoicePrinter: e.target.value }))}
            className="mt-1.5 w-full text-xs border border-slate-200 rounded-lg px-2 py-1.5 bg-white text-slate-800"
          >
            {printers.length === 0 ? (
              <option value={prefs.invoicePrinter}>
                {prefs.invoicePrinter || 'HP LaserJet Pro MFP M126 plus series'}
              </option>
            ) : (
              printers.map((p) => (
                <option key={p.name} value={p.name}>
                  {p.is_label_printer ? '[LBL] ' : ''}
                  {p.name}
                  {p.default ? ' (Default)' : ''}
                </option>
              ))
            )}
          </select>
          <div className="mt-1.5 flex items-center justify-between text-[10px] text-slate-500">
            <span>Landscape · No Scale · Copies: 1 · Simplex</span>
            <button
              type="button"
              onClick={() => setPrefs((p) => ({ ...p, mrpFormat: 'a5' }))}
              className={`px-1.5 py-0.5 rounded font-semibold cursor-pointer ${
                prefs.mrpFormat === 'a5' ? 'bg-purple-600 text-white' : 'bg-white border border-purple-200 text-purple-800'
              }`}
            >
              {prefs.mrpFormat === 'a5' ? 'Active Default' : 'Set Default'}
            </button>
          </div>
        </div>
      </div>
      )}

      {/* Reprint Orders (Single or Bulk) with live client-side channel detection */}
      <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-2.5 space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-xs font-semibold text-slate-800">Reprint Orders (Single or Bulk)</span>
          <span className="text-[10px] text-slate-500">DF · FLEX · FLIPKART — MRP labels are DF-only.</span>
        </div>
        <div className="flex flex-col gap-2 text-[11px]">
          <textarea
            rows={Math.min(4, Math.max(1, reprintOrderId.split(/\r?\n/).length))}
            placeholder="Paste 1 or more Order IDs (comma, tab, or newline separated — e.g. 407-... or OD...)"
            value={reprintOrderId}
            onChange={(e) => setReprintOrderId(e.target.value)}
            className="w-full border border-slate-200 rounded-md px-2.5 py-1.5 bg-white text-slate-800 font-mono text-[11px] resize-y"
          />
          {reprintOrderId.trim() && (() => {
            const seen = new Set<string>();
            const parsed: string[] = [];
            for (const tok of reprintOrderId.split(/[,;\t\r\n]+/)) {
              const t = tok.trim().toUpperCase();
              if (t && !seen.has(t)) {
                seen.add(t);
                parsed.push(t);
              }
            }
            const counts: Record<string, number> = { DF: 0, FLEX: 0, FLIPKART: 0, AMAZON: 0, UNKNOWN: 0 };
            for (const id of parsed) {
              if (id.startsWith('OD')) counts.FLIPKART++;
              else if (/^\d{3}-\d{7}-\d{7}$/.test(id)) counts.AMAZON++;
              else counts.UNKNOWN++;
            }
            return (
              <div className="flex flex-wrap items-center gap-1.5 text-[10px]">
                <span className="px-1.5 py-0.5 rounded bg-slate-200 text-slate-800 font-semibold">
                  {parsed.length} {parsed.length === 1 ? 'order' : 'orders'}
                </span>
                {counts.FLIPKART > 0 && (
                  <span className="px-1.5 py-0.5 rounded bg-amber-100 text-amber-800 border border-amber-200 font-semibold">
                    {parsed.length === 1 ? 'Detected: FLIPKART' : `${counts.FLIPKART} FLIPKART`}
                  </span>
                )}
                {counts.AMAZON > 0 && (
                  <span className="px-1.5 py-0.5 rounded bg-blue-100 text-blue-800 border border-blue-200 font-semibold">
                    {parsed.length === 1 ? 'Detected: AMAZON (DF/FLEX)' : `${counts.AMAZON} AMAZON (DF/FLEX)`}
                  </span>
                )}
                {counts.UNKNOWN > 0 && (
                  <span className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-600 border border-slate-200">
                    {counts.UNKNOWN} Other/Suffix
                  </span>
                )}
              </div>
            );
          })()}
          <div className="flex flex-wrap items-center gap-2">
          {([
            ['shipping_label', 'Shipping Label'],
            ['invoice', 'Invoice'],
            ['small_mrp', 'Small MRP (50×25) [DF]'],
            ['large_mrp', 'Large MRP (A5) [DF]'],
          ] as const).map(([key, label]) => (
            <label key={key} className="inline-flex items-center gap-1 text-slate-700 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={reprintDocs[key]}
                onChange={(e) => setReprintDocs((prev) => ({ ...prev, [key]: e.target.checked }))}
                className="rounded border-slate-300 text-indigo-600"
              />
              {label}
            </label>
          ))}
          <button
            type="button"
            disabled={reprinting || !reprintOrderId.trim()}
            onClick={async () => {
              if (!session?.access_token) return;
              const docs = Object.entries(reprintDocs).filter(([, v]) => v).map(([k]) => k);
              if (docs.length === 0) {
                setToast({ kind: 'err', text: 'Select at least one document type.' });
                return;
              }
              const seen = new Set<string>();
              const order_ids: string[] = [];
              for (const tok of reprintOrderId.split(/[,;\t\r\n]+/)) {
                const t = tok.trim().toUpperCase();
                if (t && !seen.has(t)) {
                  seen.add(t);
                  order_ids.push(t);
                }
              }
              setReprinting(true);
              setToast(null);
              const ctrl = new AbortController();
              const timer = window.setTimeout(() => ctrl.abort(), 25000);
              try {
                const resp = await fetch('/api/order-actions', {
                  method: 'POST',
                  headers: {
                    'Content-Type': 'application/json',
                    Authorization: `Bearer ${session.access_token}`,
                  },
                  signal: ctrl.signal,
                  body: JSON.stringify({
                    action: 'print_queue',
                    print_action: 'reprint_order',
                    date: dateStr,
                    order_ids,
                    order_id: order_ids[0] || '',
                    docs,
                    mrp_printer: prefs.mrpPrinter,
                    df_small_label_printer: prefs.mrpPrinter,
                    df_large_label_printer: prefs.invoicePrinter,
                    label_printer: prefs.labelPrinter,
                    invoice_printer: prefs.invoicePrinter,
                    print_now: true,
                  }),
                });
                const data = await resp.json().catch(() => ({}));
                if (!resp.ok || !data?.ok) {
                  setToast({ kind: 'err', text: data?.error || `Reprint failed (HTTP ${resp.status}).` });
                } else {
                  setToast({
                    kind: 'ok',
                    text: `Queued reprint (${order_ids.length} order${order_ids.length === 1 ? '' : 's'}: ${docs.join(', ')}) on office-pc${data?.job?.id ? ` [job #${data.job.id}]` : ''}.`,
                  });
                  window.setTimeout(loadManifest, 4500);
                  window.setTimeout(loadManifest, 12000);
                }
              } catch (err) {
                const isAbort = err instanceof Error && err.name === 'AbortError';
                setToast({
                  kind: 'err',
                  text: isAbort
                    ? 'Request timed out after 25s. Please try again.'
                    : err instanceof Error
                    ? err.message
                    : 'Reprint failed',
                });
              } finally {
                window.clearTimeout(timer);
                setReprinting(false);
              }
            }}
            className="ml-auto inline-flex items-center gap-1 px-3 py-1.5 rounded-md bg-indigo-600 text-white font-semibold hover:bg-indigo-700 disabled:opacity-50 cursor-pointer"
          >
            <Printer className="w-3.5 h-3.5" />
            {reprinting ? 'Queuing…' : 'Print Orders'}
          </button>
          </div>
        </div>
      </div>

      {/* Missing MRP Label Alert Cards */}
      {missingMrpAlerts.length > 0 && (
        <div className="rounded-lg border border-amber-300 bg-amber-50 p-3 space-y-2.5">
          <div className="flex items-center justify-between gap-2">
            <h4 className="text-xs font-bold text-amber-900">
              Missing MRP Label ({missingMrpAlerts.length}) — Amazon DF
            </h4>
            <span className="text-[10px] text-amber-800">
              Matched ASINs printed normally. Fill details or update Excel to print missed labels.
            </span>
          </div>
          {missingMrpAlerts.map((al) => {
            const key = `${al.batch_id}:${al.order_id || ''}:${al.invoice_number || al.awb || ''}:${al.asin}`;
            const form = mrpForms[key] || { merchant_sku: '', mrp: '', title: '', fnsku: '' };
            const isBusy = busyMrpKey === key;
            const update = (field: 'merchant_sku' | 'mrp' | 'title' | 'fnsku', val: string) =>
              setMrpForms((prev) => ({
                ...prev,
                [key]: { ...form, [field]: val },
              }));
            return (
              <div key={key} className="rounded-md border border-amber-200 bg-white p-2.5 space-y-2">
                <div className="flex flex-wrap items-center gap-2 text-[11px] font-medium text-slate-800">
                  <span className="px-1.5 py-0.5 rounded bg-amber-100 text-amber-900">Batch {al.batch_id}</span>
                  <span>Order: {al.order_id || '—'}</span>
                  {al.invoice_number && <span className="text-slate-600">Inv: {al.invoice_number}</span>}
                  {al.awb && <span className="text-slate-600">AWB: {al.awb}</span>}
                  <span className="font-mono font-bold text-indigo-700">{al.asin}</span>
                  <span className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-700">Qty {al.qty}</span>
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-4 gap-1.5 text-[11px]">
                  <input
                    type="text"
                    placeholder="Merchant SKU *"
                    value={form.merchant_sku}
                    onChange={(e) => update('merchant_sku', e.target.value)}
                    className="border border-slate-200 rounded px-2 py-1"
                  />
                  <input
                    type="number"
                    placeholder="MRP (Rs.) *"
                    value={form.mrp}
                    onChange={(e) => update('mrp', e.target.value)}
                    className="border border-slate-200 rounded px-2 py-1"
                  />
                  <input
                    type="text"
                    placeholder="Product Title *"
                    value={form.title}
                    onChange={(e) => update('title', e.target.value)}
                    className="border border-slate-200 rounded px-2 py-1 sm:col-span-2"
                  />
                  <input
                    type="text"
                    placeholder="FNSKU (optional)"
                    value={form.fnsku}
                    onChange={(e) => update('fnsku', e.target.value)}
                    className="border border-slate-200 rounded px-2 py-1 sm:col-span-2"
                  />
                  <div className="flex flex-wrap gap-1.5 sm:col-span-2 sm:justify-end">
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => handleMrpRecovery(al, 'mrp_fill_print')}
                      className="px-2.5 py-1 rounded bg-emerald-600 text-white font-semibold hover:bg-emerald-700 disabled:opacity-50 cursor-pointer"
                    >
                      {isBusy ? 'Working…' : 'Fill & Print Now'}
                    </button>
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => handleMrpRecovery(al, 'mrp_reload_print')}
                      className="px-2.5 py-1 rounded border border-slate-300 bg-white text-slate-700 font-semibold hover:bg-slate-50 disabled:opacity-50 cursor-pointer"
                    >
                      Reload Excel &amp; Print
                    </button>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}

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
            className="px-2 py-1 rounded-md border border-orange-200 bg-orange-50 text-orange-800 font-medium hover:bg-orange-100 cursor-pointer"
          >
            Select Flex
          </button>
          <button
            type="button"
            onClick={() =>
              setSelectedIds(
                items.filter((i) => ['DF', 'FC', 'FK', 'OTHER'].includes(i.channel)).map((i) => i.id)
              )
            }
            className="px-2 py-1 rounded-md border border-amber-200 bg-amber-50 text-amber-800 font-medium hover:bg-amber-100 cursor-pointer"
          >
            Select Other
          </button>
          <button
            type="button"
            onClick={() => setSelectedIds(items.map((i) => i.id))}
            className="px-2 py-1 rounded-md border border-slate-200 text-slate-700 font-medium hover:bg-slate-50 cursor-pointer"
          >
            Select All
          </button>
          {selectedIds.length > 0 && (
            <button
              type="button"
              onClick={() => setSelectedIds([])}
              className="px-2 py-1 rounded-md text-slate-500 hover:text-slate-800 cursor-pointer"
            >
              Clear ({selectedIds.length})
            </button>
          )}
        </div>
      )}

      {/* Item List */}
      {items.length === 0 ? (
        <div className="text-xs text-slate-500 bg-slate-50 border border-dashed border-slate-200 rounded-lg px-3 py-4 text-center">
          {manifest?.scanned_at
            ? 'TO_PRINT\\ is empty for this date. Any manual deletions or moves reflect here within ~30s.'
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
                    {item.channel === 'DF' && ((item.small_mrp_count || 0) > 0 || (item.large_mrp_count || 0) > 0)
                      ? `${item.label_pages} lbl · ${item.invoice_pages} inv · ${item.small_mrp_count || 0} sml lbl · ${item.large_mrp_count || 0} A5 Lbl`
                      : `${item.label_pages} lbl · ${item.invoice_pages} inv`}
                  </span>
                </label>

                <div className="flex items-center gap-1">
                  <button
                    type="button"
                    title="1-click Print (Labels + Invoices)"
                    disabled={busyAction !== null}
                    onClick={() => runQueueAction('print', rowFiles)}
                    className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-slate-800 text-white text-[11px] font-medium hover:bg-slate-900 disabled:opacity-40 cursor-pointer"
                  >
                    <Printer className="w-3 h-3" />
                    Print
                  </button>
                  <button
                    type="button"
                    title="Mark Printed (move to PRINTED\)"
                    disabled={busyAction !== null}
                    onClick={() => runQueueAction('mark_printed', rowFiles)}
                    className="p-1.5 rounded-md border border-emerald-200 text-emerald-700 hover:bg-emerald-50 disabled:opacity-40 cursor-pointer"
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
                    className="p-1.5 rounded-md border border-rose-200 text-rose-700 hover:bg-rose-50 disabled:opacity-40 cursor-pointer"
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
        <div className="flex flex-wrap items-center justify-between gap-2 bg-indigo-50/80 border border-indigo-200 rounded-lg px-3 py-2 text-xs">
          <div className="flex items-center gap-2 text-indigo-900 font-medium">
            <Files className="w-4 h-4 text-indigo-600" />
            <span>
              Selected: {selectedItems.length} item(s) · {selectedLabels} label(s)
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {selectedItems.length >= 2 && (
              <button
                type="button"
                disabled={busyAction !== null}
                onClick={() => runQueueAction('merge', selectedFiles)}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-indigo-600 text-white font-medium hover:bg-indigo-700 disabled:opacity-50 cursor-pointer"
              >
                {busyAction === 'merge' ? (
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                ) : (
                  <Merge className="w-3.5 h-3.5" />
                )}
                Merge Selected ({selectedItems.length})
              </button>
            )}

            <button
              type="button"
              disabled={busyAction !== null}
              onClick={() => runQueueAction('print', selectedFiles)}
              className="inline-flex items-center gap-1 px-3 py-1 rounded-lg bg-slate-900 text-white font-semibold hover:bg-black disabled:opacity-50 cursor-pointer"
            >
              {busyAction === 'print' ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <Printer className="w-3.5 h-3.5" />
              )}
              Print Selected ({selectedItems.length})
            </button>

            <button
              type="button"
              disabled={busyAction !== null}
              onClick={() => runQueueAction('mark_printed', selectedFiles)}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-emerald-300 bg-emerald-50 text-emerald-800 font-medium hover:bg-emerald-100 disabled:opacity-50 cursor-pointer"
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
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-rose-200 bg-rose-50 text-rose-700 font-medium hover:bg-rose-100 disabled:opacity-50 cursor-pointer"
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
