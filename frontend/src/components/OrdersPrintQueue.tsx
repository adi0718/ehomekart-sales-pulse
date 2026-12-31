import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ChannelLogo } from './ChannelLogo';
import type { Session } from '@supabase/supabase-js';
import {
  AlertTriangle,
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
import { supabase } from '../lib/supabase';
import { readSwrCache, writeSwrCache } from '../lib/swrCache';

export interface PrintQueueFailedOrder {
  id: number;
  kind: string;
  channel: string;
  batch_id: string;
  picklist_id: string;
  order_ids: string[];
  summary: string;
  status: string;
  created_at?: string | null;
}

export interface PrintQueueItem {
  id: string;
  channel: string;
  time: string;
  code: string;
  full_batch_name?: string;
  full_batch_id?: string;
  full_batch_ids?: string[];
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

export interface FcB2BStatusItem {
  order_id: string;
  batch_name?: string;
  state: string;
  awb?: string;
  courier?: string;
  awb_scanned?: boolean;
  oms_overridden?: boolean;
  updated_at?: string;
}

export interface PrintQueueManifest {
  date: string;
  folder: string;
  scanned_at: string;
  items: PrintQueueItem[];
  printed_batches?: PrintQueueItem[];
  missing_mrp_alerts?: MissingMrpAlert[];
  fc_b2b_orders?: FcB2BStatusItem[];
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

import {
  DEFAULT_DF_LARGE_LABEL_PRINTER,
  DEFAULT_DF_SMALL_LABEL_PRINTER,
  DEFAULT_INVOICE_PRINTER,
  DEFAULT_INVOICE_SETTINGS,
  DEFAULT_LABEL_PRINTER,
  DEFAULT_LABEL_SETTINGS,
} from '../config/contracts';

interface SavedPrintPrefs {
  labelPrinter: string;
  invoicePrinter: string;
  mrpPrinter: string;
  dfLargeLabelPrinter: string;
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
const DEFAULT_MRP_PRINTER = DEFAULT_DF_SMALL_LABEL_PRINTER;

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
          typeof p.mrpPrinter === 'string' && p.mrpPrinter && !/copy\s*2/i.test(p.mrpPrinter)
            ? p.mrpPrinter
            : DEFAULT_MRP_PRINTER,
        dfLargeLabelPrinter:
          typeof p.dfLargeLabelPrinter === 'string' && p.dfLargeLabelPrinter
            ? p.dfLargeLabelPrinter
            : DEFAULT_DF_LARGE_LABEL_PRINTER,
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
    dfLargeLabelPrinter: DEFAULT_DF_LARGE_LABEL_PRINTER,
    mrpFormat: 'small',
    labelSettings: { ...DEFAULT_LABEL_SETTINGS },
    invoiceSettings: { ...DEFAULT_INVOICE_SETTINGS },
    autoMovePrinted: true,
  };
}

function fmtPrinterStatus(status?: string | number): string {
  const s = String(status ?? '').trim().toLowerCase();
  if (s === '7' || s === 'offline' || s.includes('offline')) return 'Offline';
  if (s === 'disconnected' || s.includes('disconnect')) return 'Disconnected';
  if (!s || s === '0' || s === 'normal' || s === 'idle' || s === 'ready') return 'Ready · Connected';
  if (s === '3' || s === 'error' || s.includes('error')) return 'Error';
  return String(status);
}

const CHANNEL_BADGE: Record<string, string> = {
  FLEX: 'bg-accent-soft text-accent-text border-accent/35',
  DF: 'bg-accent-soft text-accent-text border-accent/35',
  FC: 'bg-danger-soft text-danger border-pink-200',
  FK: 'bg-warning-soft text-warning border-warning/35',
  OTHER: 'bg-subtle text-fg-2 border-line',
  DOC: 'bg-subtle text-fg-2 border-line',
  MERGED: 'bg-info-soft text-info border-info/35',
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

const OrdersPrintQueueInner: React.FC<OrdersPrintQueueProps> = ({ session, onCountChange }) => {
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
  const cachedManifestInit = useMemo(
    () =>
      readSwrCache<{
        manifest: PrintQueueManifest | null;
        failedOrders: PrintQueueFailedOrder[];
        tomorrowItemCount: number;
        autoPrintEnabled: boolean;
        daytimeOnly: boolean;
      }>(`print_manifest_${todayIst}`),
    [todayIst]
  );
  const [tomorrowCount, setTomorrowCount] = useState<number>(() => cachedManifestInit?.tomorrowItemCount ?? 0);
  const [autoPrintEnabled, setAutoPrintEnabled] = useState<boolean>(() => Boolean(cachedManifestInit?.autoPrintEnabled));
  const [daytimeOnly, setDaytimeOnly] = useState<boolean>(() => cachedManifestInit?.daytimeOnly !== false);
  const [savingAutoCfg, setSavingAutoCfg] = useState<boolean>(false);
  const [manifest, setManifest] = useState<PrintQueueManifest | null>(() => cachedManifestInit?.manifest ?? null);
  const [failedOrders, setFailedOrders] = useState<PrintQueueFailedOrder[]>(() => cachedManifestInit?.failedOrders || []);
  const [markingFoId, setMarkingFoId] = useState<number | null>(null);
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
  const [reprintPickerOpen, setReprintPickerOpen] = useState<boolean>(false);
  const [pickerChannel, setPickerChannel] = useState<string>('ALL');
  const [pickerSearch, setPickerSearch] = useState<string>('');
  const [pickerSelectedBatches, setPickerSelectedBatches] = useState<string[]>([]);
  const [pickerDocTypes, setPickerDocTypes] = useState<Record<'shipping_label' | 'invoice' | 'small_mrp' | 'large_mrp', boolean>>({
    shipping_label: true,
    invoice: false,
    small_mrp: false,
    large_mrp: false,
  });
  const [printLogs, setPrintLogs] = useState<
    Array<{
      print_id?: string;
      source_print_id?: string;
      batch_ids?: string[];
      batches?: string[];
      files?: string[];
    }>
  >([]);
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

  const handleMarkFailedHandled = useCallback(
    async (attentionId: number) => {
      if (!session?.access_token) return;
      setMarkingFoId(attentionId);
      try {
        const resp = await fetch('/api/order-actions', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            Authorization: `Bearer ${session.access_token}`,
          },
          body: JSON.stringify({
            action: 'attention_action',
            attention_id: attentionId,
            operation: 'mark_handled',
          }),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) {
          setToast({
            kind: 'err',
            text: data?.message || data?.error || `Failed to mark handled (HTTP ${resp.status})`,
          });
          return;
        }
        setFailedOrders((prev) => prev.filter((fo) => fo.id !== attentionId));
        setToast({ kind: 'ok', text: `Marked alert #${attentionId} as handled.` });
      } catch (e: any) {
        setToast({ kind: 'err', text: e?.message || 'Failed to mark handled.' });
      } finally {
        setMarkingFoId(null);
      }
    },
    [session?.access_token]
  );

  const handleMarkAllFailedHandled = useCallback(
    async (ids: number[]) => {
      if (!session?.access_token || ids.length === 0) return;
      setMarkingFoId(-1);
      try {
        const results = await Promise.all(
          ids.map((id) =>
            fetch('/api/order-actions', {
              method: 'POST',
              headers: {
                'Content-Type': 'application/json',
                Authorization: `Bearer ${session.access_token}`,
              },
              body: JSON.stringify({
                action: 'attention_action',
                attention_id: id,
                operation: 'mark_handled',
              }),
            })
          )
        );
        const okIds = new Set(ids.filter((_, i) => results[i].ok));
        setFailedOrders((prev) => prev.filter((fo) => !okIds.has(fo.id)));
        setToast({
          kind: okIds.size === ids.length ? 'ok' : 'err',
          text: `Marked ${okIds.size}/${ids.length} alert(s) as handled.`,
        });
      } catch (e: any) {
        setToast({ kind: 'err', text: e?.message || 'Failed to mark all handled.' });
      } finally {
        setMarkingFoId(null);
      }
    },
    [session?.access_token]
  );

  const inFlightManifestRef = useRef<Promise<void> | null>(null);
  const lastManualScanRef = useRef<number>(0);

  const loadManifest = useCallback(async () => {
    if (!session?.access_token) return;
    if (inFlightManifestRef.current) return inFlightManifestRef.current;
    setLoading(true);
    const ctrl = new AbortController();
    const timer = window.setTimeout(() => ctrl.abort(), 12000);
    const run = (async () => {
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
        if (Array.isArray(data?.failedOrders)) setFailedOrders(data.failedOrders);
        setManifest(m);
        writeSwrCache(`print_manifest_${dateStr}`, {
          manifest: m,
          failedOrders: Array.isArray(data?.failedOrders) ? data.failedOrders : [],
          tomorrowItemCount: typeof data?.tomorrowItemCount === 'number' ? data.tomorrowItemCount : 0,
          autoPrintEnabled: Boolean(data?.printConfig?.auto_print_enabled),
          daytimeOnly: data?.printConfig?.daytime_only !== false,
        });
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
                pList.find((p) => p.name.toLowerCase().includes('copy 1')) ||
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
        inFlightManifestRef.current = null;
        setLoading(false);
      }
    })();
    inFlightManifestRef.current = run;
    return run;
  }, [dateStr, onCountChange, session?.access_token, todayIst]);

  useEffect(() => {
    loadManifest();
    const timer = window.setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return;
      loadManifest();
    }, 60000);
    return () => window.clearInterval(timer);
  }, [loadManifest]);

  useEffect(() => {
    if (!supabase) return;
    let sub: ReturnType<typeof supabase.channel> | null = null;
    try {
      sub = supabase
        .channel(`print_queue_jobs_${dateStr}`)
        .on(
          'postgres_changes',
          { event: '*', schema: 'public', table: 'ops_jobs', filter: 'channel=eq.print_queue' },
          () => {
            loadManifest();
          }
        )
        .subscribe();
    } catch {
      // graceful fallback to polling when Realtime is unavailable
    }
    return () => {
      if (sub && supabase) {
        supabase.removeChannel(sub);
      }
    };
  }, [dateStr, loadManifest]);

  useEffect(() => {
    if (!reprintPickerOpen || !session?.access_token) return;
    let cancelled = false;
    (async () => {
      try {
        const resp = await fetch(
          `/api/order-actions?print_logs=1&date=${encodeURIComponent(dateStr)}&limit=30`,
          {
            headers: { Authorization: `Bearer ${session.access_token}` },
            cache: 'no-store',
          }
        );
        if (!resp.ok || cancelled) return;
        const data = await resp.json();
        if (!cancelled && Array.isArray(data?.logs)) {
          setPrintLogs(data.logs);
        }
      } catch {
        // ignore transient error
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [reprintPickerOpen, dateStr, session?.access_token]);

  const runQueueAction = useCallback(
    async (
      printAction: 'scan' | 'merge' | 'mark_printed' | 'delete' | 'print' | 'printer_prefs' | 'reprint_last_batch' | 'reprint_batches',
      files: string[] = [],
      extra: { printer?: string; confirmText?: string; extra?: Record<string, unknown> } = {}
    ) => {
      if (!session?.access_token) return;
      if (printAction === 'scan') {
        const now = Date.now();
        if (now - lastManualScanRef.current < 2500) return;
        lastManualScanRef.current = now;
      }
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
            ...(extra.extra || {}),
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
      (item.large_mrp_count || 0) > 0 ||
      (item.extra_files?.length || 0) > 0
  );
  const missingMrpAlerts = manifest?.missing_mrp_alerts || [];
  const printers = manifest?.printers || [];

  const handleMrpRecovery = useCallback(
    async (alert: MissingMrpAlert, mode: 'mrp_fill_print' | 'mrp_reload_print') => {
      if (!session?.access_token) return;
      const key = `${alert.batch_id}:${alert.order_id || ''}:${alert.invoice_number || alert.awb || ''}:${alert.asin}`;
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
      <div className="mt-2 pt-2 border-t border-line grid grid-cols-2 sm:grid-cols-3 gap-2 text-[11px]">
        <label className="flex flex-col gap-0.5 text-fg-2">
          <span>Paper Size</span>
          <select
            value={s.paper}
            onChange={(e) => updateField('paper', e.target.value)}
            className="border border-line rounded-md px-1.5 py-1 bg-card text-fg"
          >
            {papers.map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
          </select>
        </label>

        <label className="flex flex-col gap-0.5 text-fg-2">
          <span>Scaling</span>
          <select
            value={s.scaling}
            onChange={(e) => updateField('scaling', e.target.value as PrinterAdvancedSettings['scaling'])}
            className="border border-line rounded-md px-1.5 py-1 bg-card text-fg"
          >
            <option value="fit">Fit to page</option>
            <option value="shrink">Shrink oversized</option>
            <option value="noscale">Actual size</option>
          </select>
        </label>

        <label className="flex flex-col gap-0.5 text-fg-2">
          <span>Orientation</span>
          <select
            value={s.orientation}
            onChange={(e) =>
              updateField('orientation', e.target.value as PrinterAdvancedSettings['orientation'])
            }
            className="border border-line rounded-md px-1.5 py-1 bg-card text-fg"
          >
            <option value="auto">Auto</option>
            <option value="portrait">Portrait</option>
            <option value="landscape">Landscape</option>
          </select>
        </label>

        {kind === 'invoice' && (
          <label className="flex flex-col gap-0.5 text-fg-2">
            <span>Sides / Duplex</span>
            <select
              value={s.duplex}
              onChange={(e) =>
                updateField('duplex', e.target.value as PrinterAdvancedSettings['duplex'])
              }
              className="border border-line rounded-md px-1.5 py-1 bg-card text-fg"
            >
              <option value="simplex">One-sided</option>
              <option value="duplexlong">Two-sided (long)</option>
              <option value="duplexshort">Two-sided (short)</option>
            </select>
          </label>
        )}

        <label className="flex flex-col gap-0.5 text-fg-2">
          <span>Copies</span>
          <input
            type="number"
            min={1}
            max={20}
            value={s.copies}
            onChange={(e) =>
              updateField('copies', Math.max(1, Math.min(20, Number(e.target.value) || 1)))
            }
            className="border border-line rounded-md px-1.5 py-1 bg-card text-fg"
          />
        </label>

        <div className="flex items-end">
          <button
            type="button"
            disabled={!printerName || busyAction !== null}
            onClick={() => runQueueAction('printer_prefs', [], { printer: printerName })}
            className="w-full inline-flex items-center justify-center gap-1 px-2 py-1 rounded-md border border-line-strong bg-card text-fg-2 hover:bg-subtle disabled:opacity-40 cursor-pointer"
          >
            <SlidersHorizontal className="w-3 h-3" />
            Windows Prefs
          </button>
        </div>
      </div>
    );
  };

  return (
    <section className="bg-card rounded-xl border border-line border-l-4 border-l-indigo-500 p-3.5 shadow-2xs space-y-3">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <FolderOpen className="w-4 h-4 text-info" />
          <h3 className="text-sm font-semibold text-fg">Print Queue</h3>
          <span className="text-[11px] font-medium px-2 py-0.5 rounded-full bg-info-soft text-info border border-info/35">
            {manifest?.summary?.item_count ?? 0} in TO_PRINT
          </span>
          {(manifest?.summary?.label_pages ?? 0) > 0 && (
            <span className="text-[11px] text-fg-muted">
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
                ? 'bg-success text-on-accent border-emerald-700 hover:bg-success/90'
                : 'bg-subtle text-fg-2 border-line hover:bg-subtle'
            }`}
            title="When ON, newly processed OK batches print automatically and move to PRINTED\"
          >
            <Printer className="w-3 h-3" />
            Auto-Print: {autoPrintEnabled ? 'ON' : 'OFF'}
          </button>
          {autoPrintEnabled && (
            <label className="inline-flex items-center gap-1 text-[11px] text-fg-2 bg-success-soft border border-success/35 rounded-lg px-2 py-1 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={daytimeOnly}
                disabled={savingAutoCfg}
                onChange={(e) => saveAutoPrintConfig(autoPrintEnabled, e.target.checked)}
                className="rounded border-line-strong text-success"
              />
              9 AM–7 PM only
            </label>
          )}
          <label className="inline-flex items-center gap-1.5 text-[11px] text-fg-2 bg-subtle border border-line rounded-lg px-2 py-1 cursor-pointer select-none">
            <input
              type="checkbox"
              checked={prefs.autoMovePrinted}
              onChange={(e) => setPrefs((p) => ({ ...p, autoMovePrinted: e.target.checked }))}
              className="rounded border-line-strong text-success focus:ring-emerald-500"
            />
            Auto-move to PRINTED\
          </label>
          <div className="inline-flex rounded-lg border border-line bg-card overflow-hidden text-[11px]">
            <button
              type="button"
              onClick={() => setDateStr(todayIst)}
              className={`px-2 py-1 font-semibold cursor-pointer ${
                dateStr === todayIst ? 'bg-accent text-on-accent' : 'text-fg-2 hover:bg-subtle'
              }`}
            >
              Today
            </button>
            <button
              type="button"
              onClick={() => setDateStr(tomorrowIst)}
              className={`px-2 py-1 font-semibold cursor-pointer ${
                dateStr === tomorrowIst
                  ? 'bg-accent text-on-accent'
                  : isPost4PmIst || tomorrowCount > 0
                  ? 'bg-info-soft text-info hover:bg-info-soft'
                  : 'text-fg-2 hover:bg-subtle'
              }`}
            >
              Tmr{tomorrowCount > 0 ? ` (${tomorrowCount})` : ''}
            </button>
          </div>
          <input
            type="date"
            value={dateStr}
            onChange={(e) => setDateStr(e.target.value || todayIst)}
            className="text-xs border border-line rounded-lg px-2 py-1 text-fg-2 bg-card"
          />
          <button
            type="button"
            onClick={() => setShowPrinterSettings((v) => !v)}
            className={`inline-flex items-center gap-1 text-xs font-medium px-2.5 py-1 rounded-lg border cursor-pointer ${
              showPrinterSettings
                ? 'bg-info-soft border-info/45 text-info'
                : 'border-line text-fg-2 hover:bg-subtle'
            }`}
          >
            <Settings2 className="w-3.5 h-3.5" />
            {showPrinterSettings ? 'Hide Printer Settings' : 'Printer Settings (4)'}
          </button>
          <button
            type="button"
            onClick={() => setReprintPickerOpen(true)}
            disabled={busyAction !== null}
            className="inline-flex items-center gap-1 text-xs font-medium px-2.5 py-1 rounded-lg border border-warning/40 bg-warning-soft text-warning hover:opacity-90 disabled:opacity-50 cursor-pointer"
            title="Open Reprint Picker to choose exact channel, batches, and document types from PRINTED/"
          >
            <Printer className="w-3.5 h-3.5" />
            Reprint...
          </button>
          <button
            type="button"
            onClick={() => runQueueAction('scan')}
            disabled={busyAction !== null}
            className="inline-flex items-center gap-1 text-xs font-medium px-2.5 py-1 rounded-lg border border-line text-fg-2 hover:bg-subtle disabled:opacity-50 cursor-pointer"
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
        <div className="rounded-lg border border-line bg-subtle/70 p-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-fg">
              <span className="px-1.5 py-0.5 rounded bg-accent-soft text-accent-text border border-accent/35 text-[11px]">
                LABELS
              </span>
              <span className="text-fg-muted font-normal">Printer</span>
            </div>
            <button
              type="button"
              onClick={() => setShowLabelAdv((v) => !v)}
              className="inline-flex items-center gap-1 text-[11px] font-medium text-info hover:text-indigo-900 cursor-pointer"
            >
              <Settings2 className="w-3 h-3" />
              {showLabelAdv ? 'Hide Advanced' : 'Advanced Settings'}
            </button>
          </div>
          <select
            value={prefs.labelPrinter}
            onChange={(e) => setPrefs((p) => ({ ...p, labelPrinter: e.target.value }))}
            className="mt-1.5 w-full text-xs border border-line rounded-lg px-2 py-1.5 bg-card text-fg"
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
                  {` — ${fmtPrinterStatus(p.status)}`}
                </option>
              ))
            )}
          </select>
          {showLabelAdv && renderAdvancedPanel('label')}
        </div>

        {/* Invoice Printer Card */}
        <div className="rounded-lg border border-line bg-subtle/70 p-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-fg">
              <span className="px-1.5 py-0.5 rounded bg-accent-soft text-accent-text border border-accent/35 text-[11px]">
                INVOICES
              </span>
              <span className="text-fg-muted font-normal">Printer</span>
            </div>
            <button
              type="button"
              onClick={() => setShowInvoiceAdv((v) => !v)}
              className="inline-flex items-center gap-1 text-[11px] font-medium text-info hover:text-indigo-900 cursor-pointer"
            >
              <Settings2 className="w-3 h-3" />
              {showInvoiceAdv ? 'Hide Advanced' : 'Advanced Settings'}
            </button>
          </div>
          <select
            value={prefs.invoicePrinter}
            onChange={(e) => setPrefs((p) => ({ ...p, invoicePrinter: e.target.value }))}
            className="mt-1.5 w-full text-xs border border-line rounded-lg px-2 py-1.5 bg-card text-fg"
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
                  {` — ${fmtPrinterStatus(p.status)}`}
                </option>
              ))
            )}
          </select>
          {showInvoiceAdv && renderAdvancedPanel('invoice')}
        </div>

        {/* DF SMALL LABEL Printer Card (50x25mm, 1-up, TSC DA310 (Copy 1)) */}
        <div className="rounded-lg border border-emerald-200/80 bg-success-soft p-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-fg">
              <span className="px-1.5 py-0.5 rounded bg-success-soft text-success border border-success/35 text-[11px]">
                DF SMALL LABEL
              </span>
              <span className="text-fg-muted font-normal">Printer</span>
            </div>
            <span className="text-[11px] text-success font-medium">50×25mm · 1-up · 100%</span>
          </div>
          <select
            value={prefs.mrpPrinter}
            onChange={(e) => setPrefs((p) => ({ ...p, mrpPrinter: e.target.value }))}
            className="mt-1.5 w-full text-xs border border-line rounded-lg px-2 py-1.5 bg-card text-fg"
          >
            {printers.length === 0 ? (
              <option value={prefs.mrpPrinter}>
                {prefs.mrpPrinter || 'TSC DA310 (Copy 1)'}
              </option>
            ) : (
              printers.map((p) => (
                <option key={p.name} value={p.name}>
                  {p.is_label_printer ? '[LBL] ' : ''}
                  {p.name}
                  {p.default ? ' (Default)' : ''}
                  {` — ${fmtPrinterStatus(p.status)}`}
                </option>
              ))
            )}
          </select>
          <div className="mt-1.5 flex items-center justify-between text-[11px] text-fg-muted">
            <span>Portrait · No Scale · Copies: 1 · Simplex</span>
            <button
              type="button"
              onClick={() => setPrefs((p) => ({ ...p, mrpFormat: 'small' }))}
              className={`px-1.5 py-0.5 rounded font-semibold cursor-pointer ${
                prefs.mrpFormat === 'small' ? 'bg-success text-on-accent' : 'bg-card border border-success/35 text-success'
              }`}
            >
              Always Active
            </button>
          </div>
        </div>

        {/* DF LARGE LABEL Printer Card (A5 210x148mm, 2x3 6-up) */}
        <div className="rounded-lg border border-info/35 bg-info-soft p-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-fg">
              <span className="px-1.5 py-0.5 rounded bg-info-soft text-info border border-info/35 text-[11px]">
                DF LARGE LABEL
              </span>
              <span className="text-fg-muted font-normal">Printer</span>
            </div>
            <span className="text-[11px] text-info font-medium">A5 · 2×3 (6-up) · 100%</span>
          </div>
          <select
            value={prefs.dfLargeLabelPrinter}
            onChange={(e) => setPrefs((p) => ({ ...p, dfLargeLabelPrinter: e.target.value }))}
            className="mt-1.5 w-full text-xs border border-line rounded-lg px-2 py-1.5 bg-card text-fg"
          >
            {printers.length === 0 ? (
              <option value={prefs.dfLargeLabelPrinter}>
                {prefs.dfLargeLabelPrinter || DEFAULT_DF_LARGE_LABEL_PRINTER}
              </option>
            ) : (
              printers.map((p) => (
                <option key={p.name} value={p.name}>
                  {p.is_label_printer ? '[LBL] ' : ''}
                  {p.name}
                  {p.default ? ' (Default)' : ''}
                  {` — ${fmtPrinterStatus(p.status)}`}
                </option>
              ))
            )}
          </select>
          <div className="mt-1.5 flex items-center justify-between text-[11px] text-fg-muted">
            <span>Landscape · No Scale · Copies: 1 · Simplex</span>
            <button
              type="button"
              onClick={() => setPrefs((p) => ({ ...p, mrpFormat: 'a5' }))}
              className={`px-1.5 py-0.5 rounded font-semibold cursor-pointer ${
                prefs.mrpFormat === 'a5' ? 'bg-info text-on-accent' : 'bg-card border border-info/35 text-info'
              }`}
            >
              Always Active
            </button>
          </div>
        </div>
      </div>
      )}

      {/* Reprint Orders (Single or Bulk) with live client-side channel detection */}
      <div className="rounded-lg border border-line bg-subtle/70 p-2.5 space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-xs font-semibold text-fg">Reprint Orders (Single or Bulk)</span>
          <span className="text-[11px] text-fg-muted">DF · FLEX · FLIPKART — MRP labels are DF-only.</span>
        </div>
        <div className="flex flex-col gap-2 text-[11px]">
          <textarea
            rows={Math.min(4, Math.max(1, reprintOrderId.split(/\r?\n/).length))}
            placeholder="Paste 1 or more Order IDs (comma, tab, or newline separated — e.g. 407-... or OD...)"
            value={reprintOrderId}
            onChange={(e) => setReprintOrderId(e.target.value)}
            className="w-full border border-line rounded-md px-2.5 py-1.5 bg-card text-fg font-mono text-[11px] resize-y"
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
              <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                <span className="px-1.5 py-0.5 rounded bg-subtle text-fg font-semibold">
                  {parsed.length} {parsed.length === 1 ? 'order' : 'orders'}
                </span>
                {counts.FLIPKART > 0 && (
                  <span className="px-1.5 py-0.5 rounded bg-warning-soft text-warning border border-warning/35 font-semibold">
                    {parsed.length === 1 ? 'Detected: FLIPKART' : `${counts.FLIPKART} FLIPKART`}
                  </span>
                )}
                {counts.AMAZON > 0 && (
                  <span className="px-1.5 py-0.5 rounded bg-accent-soft text-accent-text border border-accent/35 font-semibold">
                    {parsed.length === 1 ? 'Detected: AMAZON (DF/FLEX)' : `${counts.AMAZON} AMAZON (DF/FLEX)`}
                  </span>
                )}
                {counts.UNKNOWN > 0 && (
                  <span className="px-1.5 py-0.5 rounded bg-subtle text-fg-2 border border-line">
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
            <label key={key} className="inline-flex items-center gap-1 text-fg-2 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={reprintDocs[key]}
                onChange={(e) => setReprintDocs((prev) => ({ ...prev, [key]: e.target.checked }))}
                className="rounded border-line-strong text-info"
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
                    df_large_label_printer: prefs.dfLargeLabelPrinter,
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
            className="ml-auto inline-flex items-center gap-1 px-3 py-1.5 rounded-md bg-accent text-on-accent font-semibold hover:bg-accent/90 disabled:opacity-50 cursor-pointer"
          >
            <Printer className="w-3.5 h-3.5" />
            {reprinting ? 'Queuing…' : 'Print Orders'}
          </button>
          </div>
        </div>
      </div>

      {/* Missing MRP Label Alert Cards */}
      {missingMrpAlerts.length > 0 && (
        <div className="rounded-lg border border-warning/45 bg-warning-soft p-3 space-y-2.5">
          <div className="flex items-center justify-between gap-2">
            <h4 className="text-xs font-bold text-warning">
              Missing MRP Label ({missingMrpAlerts.length}) — Amazon DF
            </h4>
            <span className="text-[11px] text-warning">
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
              <div key={key} className="rounded-md border border-warning/35 bg-card p-2.5 space-y-2">
                <div className="flex flex-wrap items-center gap-2 text-[11px] font-medium text-fg">
                  <span className="px-1.5 py-0.5 rounded bg-warning-soft text-warning">Batch {al.batch_id}</span>
                  <span>Order: {al.order_id || '—'}</span>
                  {al.invoice_number && <span className="text-fg-2">Inv: {al.invoice_number}</span>}
                  {al.awb && <span className="text-fg-2">AWB: {al.awb}</span>}
                  <span className="font-mono font-bold text-info">{al.asin}</span>
                  <span className="px-1.5 py-0.5 rounded bg-subtle text-fg-2">Qty {al.qty}</span>
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-4 gap-1.5 text-[11px]">
                  <input
                    type="text"
                    placeholder="Merchant SKU *"
                    value={form.merchant_sku}
                    onChange={(e) => update('merchant_sku', e.target.value)}
                    className="border border-line rounded px-2 py-1"
                  />
                  <input
                    type="number"
                    placeholder="MRP (Rs.) *"
                    value={form.mrp}
                    onChange={(e) => update('mrp', e.target.value)}
                    className="border border-line rounded px-2 py-1"
                  />
                  <input
                    type="text"
                    placeholder="Product Title *"
                    value={form.title}
                    onChange={(e) => update('title', e.target.value)}
                    className="border border-line rounded px-2 py-1 sm:col-span-2"
                  />
                  <input
                    type="text"
                    placeholder="FNSKU (optional)"
                    value={form.fnsku}
                    onChange={(e) => update('fnsku', e.target.value)}
                    className="border border-line rounded px-2 py-1 sm:col-span-2"
                  />
                  <div className="flex flex-wrap gap-1.5 sm:col-span-2 sm:justify-end">
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => handleMrpRecovery(al, 'mrp_fill_print')}
                      className="px-2.5 py-1 rounded bg-success text-on-accent font-semibold hover:bg-success/90 disabled:opacity-50 cursor-pointer"
                    >
                      {isBusy ? 'Working…' : 'Fill & Print Now'}
                    </button>
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => handleMrpRecovery(al, 'mrp_reload_print')}
                      className="px-2.5 py-1 rounded border border-line-strong bg-card text-fg-2 font-semibold hover:bg-subtle disabled:opacity-50 cursor-pointer"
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
              ? 'bg-success-soft border-success/35 text-success'
              : 'bg-danger-soft border-danger/35 text-danger'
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
            className="px-2 py-1 rounded-md border border-accent/35 bg-accent-soft text-accent-text font-medium hover:bg-accent-soft cursor-pointer"
          >
            Select Flex
          </button>
          <button
            type="button"
            onClick={() =>
              setSelectedIds(
                items.filter((i) => ['DF', 'FC', 'FK', 'OTHER', 'DOC'].includes(i.channel)).map((i) => i.id)
              )
            }
            className="px-2 py-1 rounded-md border border-warning/35 bg-warning-soft text-warning font-medium hover:bg-warning-soft cursor-pointer"
          >
            Select Other
          </button>
          <button
            type="button"
            onClick={() => setSelectedIds(items.map((i) => i.id))}
            className="px-2 py-1 rounded-md border border-line text-fg-2 font-medium hover:bg-subtle cursor-pointer"
          >
            Select All
          </button>
          {selectedIds.length > 0 && (
            <button
              type="button"
              onClick={() => setSelectedIds([])}
              className="px-2 py-1 rounded-md text-fg-muted hover:text-fg cursor-pointer"
            >
              Clear ({selectedIds.length})
            </button>
          )}
        </div>
      )}

      {/* Item List */}
      {items.length === 0 ? (
        <div className="text-xs text-fg-muted bg-subtle border border-dashed border-line rounded-lg px-3 py-4 text-center">
          {manifest?.scanned_at
            ? 'TO_PRINT\\ is empty for this date. Any manual deletions or moves reflect here within ~30s.'
            : 'Waiting for first folder scan from office-pc… click Refresh Folder.'}
        </div>
      ) : (
        <div className="divide-y divide-line border border-line rounded-lg overflow-hidden">
          {(() => {
            const matchFailed = (it: PrintQueueItem, fo: PrintQueueFailedOrder) => {
              const code = String(it.code || '').trim().toUpperCase();
              if (!code) return false;
              const bid = String(fo.batch_id || '').trim().toUpperCase();
              const pid = String(fo.picklist_id || '').trim().toUpperCase();
              const hitBatch = bid && (code === bid || code.includes(bid) || bid.includes(code));
              const hitPick = pid && (code === pid || pid.split(/[,\s]+/).some((x) => x && (code === x || code.includes(x))));
              return Boolean((hitBatch || hitPick) && (!fo.channel || fo.channel === 'OTHER' || fo.channel === it.channel));
            };
            const matchedFoIds = new Set<number>();
            const rowsWithFailures = items.map((item) => {
              const matched = failedOrders.filter((fo) => matchFailed(item, fo));
              matched.forEach((fo) => matchedFoIds.add(fo.id));
              return { item, matched };
            });
            const unmatchedFailed = failedOrders.filter((fo) => !matchedFoIds.has(fo.id));
            const b2bOrders = (manifest?.fc_b2b_orders || []).filter(
              (b) => !b.awb_scanned || !b.oms_overridden || b.state !== 'tspl_queued'
            );
            return (
              <>
                {b2bOrders.length > 0 && (
                  <div
                    className="px-3 py-2 text-[11px] border-b flex flex-wrap items-center gap-2"
                    style={{
                      backgroundColor: 'var(--bg-subtle, rgba(15,23,42,0.03))',
                      borderColor: 'var(--border-card)',
                    }}
                  >
                    <span className="font-bold text-fg-muted">FirstCry B2B:</span>
                    {b2bOrders.slice(0, 3).map((b) => (
                      <span
                        key={b.order_id}
                        className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded border font-mono"
                        style={{
                          backgroundColor: 'var(--bg-card)',
                          borderColor: 'var(--border-card)',
                        }}
                      >
                        <span className="font-semibold">{b.order_id}</span>
                        {b.awb && <span className="text-fg-muted">AWB {b.awb}</span>}
                        <span className={b.awb_scanned ? 'text-emerald-700 font-semibold' : 'text-amber-700'}>
                          {b.awb_scanned ? 'Scanned' : 'Scan pending'}
                        </span>
                        <span className={b.oms_overridden ? 'text-emerald-700 font-semibold' : 'text-amber-700'}>
                          {b.oms_overridden ? 'OMS OK' : 'OMS New'}
                        </span>
                      </span>
                    ))}
                  </div>
                )}
                {unmatchedFailed.length > 0 && (
                  <div
                    className="px-3 py-2.5 text-xs space-y-1.5 border-b"
                    style={{
                      backgroundColor: 'var(--warning-soft, rgba(245,158,11,0.16))',
                      borderColor: 'color-mix(in srgb, var(--warning, #f59e0b) 35%, transparent)',
                    }}
                  >
                    <div
                      className="font-bold flex items-center justify-between gap-2"
                      style={{ color: 'var(--warning, #b45309)' }}
                    >
                      <div className="flex items-center gap-1.5 min-w-0">
                        <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
                        <span>
                          {unmatchedFailed.length} Failed Order(s) — Manage on Portal
                        </span>
                      </div>
                      {unmatchedFailed.length > 1 && (
                        <button
                          type="button"
                          disabled={markingFoId !== null}
                          onClick={() => void handleMarkAllFailedHandled(unmatchedFailed.map((fo) => fo.id))}
                          className="inline-flex items-center gap-1 px-2 py-0.5 rounded border text-[10.5px] font-semibold cursor-pointer disabled:opacity-50 shrink-0"
                          style={{
                            backgroundColor: 'var(--bg-card)',
                            borderColor: 'var(--border-card)',
                            color: 'var(--text-primary)',
                          }}
                        >
                          <CheckCircle2 className="w-3 h-3" />
                          <span>{markingFoId === -1 ? 'Saving...' : 'Mark All Handled'}</span>
                        </button>
                      )}
                    </div>
                    {unmatchedFailed.map((fo) => (
                      <div
                        key={`unfo-${fo.id}`}
                        className="rounded-md border px-2.5 py-1.5 space-y-0.5 text-[11px]"
                        style={{
                          backgroundColor: 'var(--bg-card)',
                          borderColor: 'var(--border-card)',
                          color: 'var(--text-primary)',
                        }}
                      >
                        <div className="flex flex-wrap items-center justify-between gap-1.5 font-semibold">
                          <div className="flex flex-wrap items-center gap-1.5 min-w-0">
                            <span className="inline-flex items-center px-1 py-0.5 rounded border" style={{ borderColor: 'var(--border-card)' }}>
                              <ChannelLogo channel={fo.channel} />
                            </span>
                            {(fo.picklist_id || fo.batch_id) && (
                              <span className="font-mono">
                                Picklist/Batch: {fo.picklist_id || fo.batch_id}
                              </span>
                            )}
                            {fo.order_ids.length > 0 && (
                              <span className="font-mono" style={{ color: 'var(--danger, #dc2626)' }}>
                                Order ID: {fo.order_ids.slice(0, 6).join(', ')}
                              </span>
                            )}
                          </div>
                          <button
                            type="button"
                            disabled={markingFoId === fo.id}
                            onClick={() => void handleMarkFailedHandled(fo.id)}
                            className="inline-flex items-center gap-1 px-2 py-0.5 rounded border text-[10.5px] font-semibold cursor-pointer disabled:opacity-50 shrink-0"
                            style={{
                              backgroundColor: 'var(--bg-card)',
                              borderColor: 'var(--border-card)',
                              color: 'var(--text-primary)',
                            }}
                            title="Mark this failed order alert as handled"
                          >
                            <CheckCircle2 className="w-3 h-3" />
                            <span>{markingFoId === fo.id ? 'Saving...' : 'Mark Handled'}</span>
                          </button>
                        </div>
                        <div className="text-[10.5px]" style={{ color: 'var(--text-secondary)' }}>
                          Manage on portal — {fo.summary.split('\n')[0].slice(0, 140)}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
                {rowsWithFailures.map(({ item, matched }) => {
                  const checked = selectedIds.includes(item.id);
                  const badgeCls = CHANNEL_BADGE[item.channel] || CHANNEL_BADGE.OTHER;
                  const rowFiles = filesForItem(item);
                  return (
                    <div
                      key={item.id}
                      className={`px-3 py-2 text-xs transition-colors space-y-1.5 ${
                        checked ? 'bg-info-soft' : 'bg-card hover:bg-subtle/70'
                      }`}
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                <label className="flex flex-wrap items-center gap-x-2.5 gap-y-1 min-w-0 flex-1 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={() => toggleId(item.id)}
                    className="shrink-0 rounded border-line-strong text-info focus:ring-accent"
                  />
                  <span className={`shrink-0 inline-flex items-center px-1.5 py-0.5 rounded border text-[11px] font-semibold ${badgeCls}`}>
                    {item.channel === 'DOC' || (item.extra_files?.[0] || '').toUpperCase().startsWith('DOC_')
                      ? 'Non-Order PDF'
                      : <ChannelLogo channel={item.channel} />}
                  </span>
                  <span className="shrink-0 font-mono text-fg-2 font-medium">{item.time}</span>
                  <span
                    className="font-mono text-fg font-semibold select-all whitespace-nowrap"
                    title={
                      item.full_batch_ids?.join(', ') ||
                      item.full_batch_id ||
                      item.full_batch_name ||
                      item.code ||
                      item.label_file ||
                      item.invoice_file ||
                      item.extra_files?.[0]
                    }
                  >
                    {(() => {
                      const extra0 = item.extra_files?.[0] || '';
                      if (extra0.toUpperCase().startsWith('DOC_')) {
                        const m = extra0.match(/^DOC_\d{4}_Pages\d+_(.+)\.pdf$/i);
                        if (m?.[1]) return m[1].replace(/_/g, ' ');
                      }
                      return item.full_batch_ids?.length
                        ? item.full_batch_ids.join(', ')
                        : item.full_batch_id ||
                          item.full_batch_name ||
                          item.code ||
                          item.label_file ||
                          item.invoice_file ||
                          extra0;
                    })()}
                  </span>
                  {item.is_merged && (
                    <span className="shrink-0 px-1.5 py-0.5 rounded bg-info-soft text-info border border-info/35 text-[11px]">
                      Merged
                    </span>
                  )}
                  <span className="text-fg-muted whitespace-normal sm:whitespace-nowrap">
                    {(() => {
                      const extra0 = item.extra_files?.[0] || '';
                      if (
                        item.label_pages === 0 &&
                        item.invoice_pages === 0 &&
                        extra0
                      ) {
                        const m = extra0.match(/_Pages(\d+)_/i);
                        return m ? `${m[1]} pages` : 'PDF';
                      }
                      if (item.channel === 'DF' && ((item.small_mrp_count || 0) > 0 || (item.large_mrp_count || 0) > 0)) {
                        return `${item.label_pages} lbl · ${item.invoice_pages} inv · ${item.small_mrp_count || 0} sml lbl · ${item.large_mrp_count || 0} A5 Lbl`;
                      }
                      return `${item.label_pages} lbl · ${item.invoice_pages} inv`;
                    })()}
                  </span>
                  {item.channel === 'DF' && item.label_pages > 0 && (item.small_mrp_count || 0) > item.label_pages && (
                    <span
                      className="px-1.5 py-0.5 rounded border text-[10px] font-bold whitespace-nowrap"
                      style={{
                        backgroundColor: 'var(--warning-soft, rgba(245,158,11,0.16))',
                        borderColor: 'color-mix(in srgb, var(--warning, #f59e0b) 40%, transparent)',
                        color: 'var(--warning, #b45309)',
                      }}
                      title="At least one parcel has Qty > 1 — check invoice for extra MRP stickers"
                    >
                      +{(item.small_mrp_count || 0) - item.label_pages} extra MRP
                    </span>
                  )}
                </label>

                <div className="flex items-center gap-1">
                  <button
                    type="button"
                    title="1-click Print (Labels + Invoices)"
                    disabled={busyAction !== null}
                    onClick={() => runQueueAction('print', rowFiles)}
                    className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-accent text-on-accent text-[11px] font-medium hover:bg-accent/90 disabled:opacity-40 cursor-pointer"
                  >
                    <Printer className="w-3 h-3" />
                    Print
                  </button>
                  <button
                    type="button"
                    title="Mark Printed (move to PRINTED\)"
                    disabled={busyAction !== null}
                    onClick={() => runQueueAction('mark_printed', rowFiles)}
                    className="p-1.5 rounded-md border border-success/35 text-success hover:bg-success-soft disabled:opacity-40 cursor-pointer"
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
                    className="p-1.5 rounded-md border border-danger/35 text-danger hover:bg-danger-soft disabled:opacity-40 cursor-pointer"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>
                      </div>
                      {matched.length > 0 && (
                        <div className="space-y-1 pl-6">
                          {matched.map((fo) => (
                            <div
                              key={`mfo-${item.id}-${fo.id}`}
                              className="rounded-md border px-2.5 py-1.5 text-[11px] flex flex-wrap items-center gap-x-2 gap-y-0.5"
                              style={{
                                backgroundColor: 'var(--danger-soft, rgba(244,63,94,0.14))',
                                borderColor: 'color-mix(in srgb, var(--danger, #f43f5e) 35%, transparent)',
                                color: 'var(--danger, #be123c)',
                              }}
                            >
                              <AlertTriangle className="w-3 h-3 shrink-0" />
                              <span className="font-bold">Manage on portal:</span>
                              {(fo.picklist_id || fo.batch_id) && (
                                <span className="font-mono font-semibold">
                                  Picklist/Batch {fo.picklist_id || fo.batch_id}
                                </span>
                              )}
                              {fo.order_ids.length > 0 && (
                                <span className="font-mono font-bold">
                                  Order ID: {fo.order_ids.slice(0, 6).join(', ')}
                                </span>
                              )}
                              <span style={{ color: 'var(--text-secondary)' }}>
                                {fo.summary.split('\n')[0].slice(0, 120)}
                              </span>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  );
                })}
              </>
            );
          })()}
        </div>
      )}

      {/* Bulk Action Bar */}
      {selectedIds.length > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-2 bg-info-soft border border-info/35 rounded-lg px-3 py-2 text-xs">
          <div className="flex items-center gap-2 text-info font-medium">
            <Files className="w-4 h-4 text-info" />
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
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-accent text-on-accent font-medium hover:bg-accent/90 disabled:opacity-50 cursor-pointer"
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
              className="inline-flex items-center gap-1 px-3 py-1 rounded-lg bg-accent text-on-accent font-semibold hover:bg-black disabled:opacity-50 cursor-pointer"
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
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-success/45 bg-success-soft text-success font-medium hover:bg-success-soft disabled:opacity-50 cursor-pointer"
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
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-danger/35 bg-danger-soft text-danger font-medium hover:bg-danger-soft disabled:opacity-50 cursor-pointer"
            >
              <Trash2 className="w-3.5 h-3.5" />
              Delete
            </button>
          </div>
        </div>
      )}

      {/* Reprint Picker Modal (PRINTED/ only — never pending TO_PRINT/) */}
      {reprintPickerOpen && (() => {
        const printedItems = (manifest?.printed_batches ?? []).filter((it) => it && it.code);
        const channels: Array<{ key: string; label: string }> = [
          { key: 'ALL', label: 'All' },
          { key: 'FLEX', label: 'Amazon Flex' },
          { key: 'DF', label: 'Amazon DF' },
          { key: 'FK', label: 'Flipkart' },
          { key: 'FC', label: 'FirstCry' },
        ];
        const printIdsByBatchId = new Map<string, string[]>();
        for (const it of printedItems) {
          const ids = new Set<string>();
          const codeUp = String(it.code || '').trim().toUpperCase();
          const itemFiles = [it.label_file, it.invoice_file, it.small_mrp_file, it.large_mrp_file]
            .filter(Boolean)
            .map((f) => String(f).trim().toUpperCase());
          for (const entry of printLogs) {
            const pids = [entry.print_id, entry.source_print_id]
              .map((p) => String(p || '').trim())
              .filter(Boolean);
            if (pids.length === 0) continue;
            const entryBatches = [
              ...(Array.isArray(entry.batch_ids) ? entry.batch_ids : []),
              ...(Array.isArray(entry.batches) ? entry.batches : []),
            ].map((b) => String(b || '').trim().toUpperCase());
            const entryFiles = (Array.isArray(entry.files) ? entry.files : []).map((f) =>
              String(f || '').trim().toUpperCase()
            );
            const batchHit = Boolean(codeUp && entryBatches.includes(codeUp));
            const fileHit = itemFiles.some((fn) => entryFiles.includes(fn));
            if (batchHit || fileHit) {
              for (const p of pids) ids.add(p);
            }
          }
          printIdsByBatchId.set(it.id, Array.from(ids));
        }
        const q = pickerSearch.trim().toLowerCase();
        const filteredBatches = printedItems.filter((it) => {
          if (pickerChannel !== 'ALL' && String(it.channel || '').toUpperCase() !== pickerChannel) return false;
          if (!q) return true;
          const pids = printIdsByBatchId.get(it.id) || [];
          return (
            String(it.code || '').toLowerCase().includes(q) ||
            String(it.channel || '').toLowerCase().includes(q) ||
            String(it.label_file || '').toLowerCase().includes(q) ||
            String(it.invoice_file || '').toLowerCase().includes(q) ||
            pids.some((pid) => pid.toLowerCase().includes(q))
          );
        });
        const selectedItems = filteredBatches.filter((it) => pickerSelectedBatches.includes(it.code));
        const hasDoc = {
          shipping_label: selectedItems.some((it) => (it.label_pages || 0) > 0),
          invoice: selectedItems.some((it) => (it.invoice_pages || 0) > 0),
          small_mrp: selectedItems.some((it) => (it.small_mrp_count || 0) > 0),
          large_mrp: selectedItems.some((it) => (it.large_mrp_count || 0) > 0),
        };
        const activeDocs = (['shipping_label', 'invoice', 'small_mrp', 'large_mrp'] as const).filter(
          (k) => pickerDocTypes[k] && hasDoc[k]
        );
        const totalPages = selectedItems.reduce((sum, it) => {
          let p = 0;
          if (pickerDocTypes.shipping_label) p += it.label_pages || 0;
          if (pickerDocTypes.invoice) p += it.invoice_pages || 0;
          if (pickerDocTypes.small_mrp) p += it.small_mrp_count || 0;
          if (pickerDocTypes.large_mrp) p += it.large_mrp_count || 0;
          return sum + p;
        }, 0);
        const canConfirm = selectedItems.length > 0 && activeDocs.length > 0;
        const docLabels: Record<'shipping_label' | 'invoice' | 'small_mrp' | 'large_mrp', string> = {
          shipping_label: 'Shipping Label',
          invoice: 'Invoice',
          small_mrp: 'Small MRP (50×25) [DF]',
          large_mrp: 'Large MRP (A5) [DF]',
        };

        return (
          <div className="fixed inset-0 z-50 bg-black/50 flex items-center justify-center p-4" onClick={() => setReprintPickerOpen(false)}>
            <div className="bg-card border border-line rounded-xl shadow-xl max-w-lg w-full p-4 space-y-3" onClick={(e) => e.stopPropagation()}>
              <div className="flex items-center justify-between">
                <h3 className="text-sm font-bold text-fg flex items-center gap-1.5">
                  <Printer className="w-4 h-4 text-warning" />
                  Reprint Picker
                </h3>
                <button
                  type="button"
                  onClick={() => setReprintPickerOpen(false)}
                  className="text-xs text-fg-muted hover:text-fg px-2 py-0.5 cursor-pointer"
                >
                  Close
                </button>
              </div>

              {/* Channel filter pills */}
              <div className="flex flex-wrap gap-1.5">
                {channels.map((ch) => (
                  <button
                    key={ch.key}
                    type="button"
                    onClick={() => {
                      setPickerChannel(ch.key);
                      setPickerSelectedBatches([]);
                    }}
                    className={`px-2.5 py-1 rounded-full text-[11px] font-semibold border cursor-pointer ${
                      pickerChannel === ch.key
                        ? 'bg-brand-soft border-brand text-brand'
                        : 'bg-subtle border-line text-fg-2'
                    }`}
                  >
                    {ch.label}
                  </button>
                ))}
              </div>

              {/* Search printed batches */}
              <input
                type="text"
                value={pickerSearch}
                onChange={(e) => setPickerSearch(e.target.value)}
                placeholder="Search Print ID, Batch ID, Channel, or filename..."
                className="w-full px-2.5 py-1.5 rounded-lg border border-line bg-subtle text-xs text-fg placeholder:text-fg-muted"
              />

              {/* Batch multi-select */}
              <div className="space-y-1.5">
                <div className="flex items-center justify-between text-[11px] text-fg-muted">
                  <span>Select Batches / Picklists ({filteredBatches.length})</span>
                  <div className="flex gap-2">
                    <button
                      type="button"
                      onClick={() => setPickerSelectedBatches(filteredBatches.map((b) => b.code))}
                      className="text-brand hover:underline cursor-pointer"
                    >
                      Select All
                    </button>
                    <button
                      type="button"
                      onClick={() => setPickerSelectedBatches([])}
                      className="hover:underline cursor-pointer"
                    >
                      Clear
                    </button>
                  </div>
                </div>
                <div className="max-h-40 overflow-y-auto border border-line rounded-lg divide-y divide-line">
                  {filteredBatches.length === 0 ? (
                    <div className="p-3 text-xs text-fg-muted text-center">No batches available for this filter.</div>
                  ) : (
                    filteredBatches.map((it) => {
                      const checked = pickerSelectedBatches.includes(it.code);
                      const rowPrintIds = printIdsByBatchId.get(it.id) || [];
                      return (
                        <label key={it.id} className="flex items-center justify-between px-3 py-1.5 text-xs hover:bg-subtle cursor-pointer">
                          <span className="flex items-center gap-2 min-w-0">
                            <input
                              type="checkbox"
                              checked={checked}
                              onChange={() =>
                                setPickerSelectedBatches((prev) =>
                                  prev.includes(it.code) ? prev.filter((c) => c !== it.code) : [...prev, it.code]
                                )
                              }
                            />
                            <span className="font-mono font-semibold text-fg">{it.code}</span>
                            <span className="px-1.5 py-0.5 rounded bg-subtle border border-line text-[10px] font-bold text-fg-2">
                              {it.channel}
                            </span>
                            {rowPrintIds.slice(0, 2).map((pid) => (
                              <span
                                key={pid}
                                className="px-1.5 py-0.5 rounded bg-brand-soft border border-brand/30 text-[10px] font-mono font-semibold text-brand"
                              >
                                {pid}
                              </span>
                            ))}
                          </span>
                          <span className="text-[11px] text-fg-muted font-mono-num shrink-0 ml-2">
                            {it.label_pages || 0} lbl · {it.invoice_pages || 0} inv
                          </span>
                        </label>
                      );
                    })
                  )}
                </div>
              </div>

              {/* Document Type checkboxes */}
              <div className="grid grid-cols-2 gap-1.5">
                {(['shipping_label', 'invoice', 'small_mrp', 'large_mrp'] as const).map((dt) => {
                  const disabled = !hasDoc[dt];
                  return (
                    <label
                      key={dt}
                      className={`flex items-center gap-2 px-2.5 py-1.5 rounded-lg border text-[11px] ${
                        disabled
                          ? 'opacity-45 border-line bg-subtle text-fg-muted cursor-not-allowed'
                          : 'border-line bg-card text-fg cursor-pointer hover:bg-subtle'
                      }`}
                    >
                      <input
                        type="checkbox"
                        disabled={disabled}
                        checked={pickerDocTypes[dt] && !disabled}
                        onChange={(e) => setPickerDocTypes((prev) => ({ ...prev, [dt]: e.target.checked }))}
                      />
                      <span>{docLabels[dt]}</span>
                    </label>
                  );
                })}
              </div>

              {/* Live Summary Bar */}
              <div className="rounded-lg bg-subtle border border-line px-3 py-2 text-[11px] text-fg-2 flex flex-wrap items-center justify-between gap-2">
                <span>
                  {canConfirm
                    ? `${selectedItems.length} batch(es) (${selectedItems.map((b) => b.code).join(', ')}) · ${activeDocs.map((d) => docLabels[d]).join(', ')} · ${totalPages} pages`
                    : 'Select at least 1 batch and 1 available document type.'}
                </span>
                <button
                  type="button"
                  disabled={!canConfirm || busyAction !== null}
                  onClick={async () => {
                    const matchedPrintIds = Array.from(
                      new Set(
                        selectedItems.flatMap((b) => printIdsByBatchId.get(b.id) || [])
                      )
                    ).filter((pid) => (q ? pid.toLowerCase().includes(q) : false));
                    const sourcePrintId = matchedPrintIds.length === 1 ? matchedPrintIds[0] : '';
                    setReprintPickerOpen(false);
                    await runQueueAction('reprint_batches', [], {
                      extra: {
                        batch_ids: selectedItems.map((b) => b.code),
                        channel: pickerChannel === 'ALL' ? '' : pickerChannel,
                        doc_types: activeDocs,
                        label_printer: prefs.labelPrinter,
                        invoice_printer: prefs.invoicePrinter,
                        df_small_label_printer: prefs.mrpPrinter,
                        df_large_label_printer: prefs.dfLargeLabelPrinter,
                        mrp_printer: prefs.mrpPrinter,
                        ...(sourcePrintId ? { print_id: sourcePrintId } : {}),
                      },
                    });
                  }}
                  className="px-3 py-1.5 rounded-lg bg-warning hover:bg-amber-700 text-on-accent font-bold disabled:opacity-40 cursor-pointer"
                >
                  Confirm Reprint
                </button>
              </div>
            </div>
          </div>
        );
      })()}

      {/* Footer Metadata */}
      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-fg-muted">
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

export const OrdersPrintQueue = React.memo(OrdersPrintQueueInner);
