import React, { useCallback, useEffect, useState } from 'react';
import type { Session } from '@supabase/supabase-js';
import {
  CheckCircle2,
  Clock,
  Download,
  FileSpreadsheet,
  FolderOpen,
  Loader2,
  Package,
  RefreshCw,
  AlertTriangle,
} from 'lucide-react';
import { formatIstDateShort, formatIstTime, getIstDateStr } from '../lib/logFilters';

interface PendingSkuRow {
  sku: string;
  qty: number;
}

interface PastAccountingExport {
  export_id: string;
  created_at: string;
  created_by: string;
  date_ist: string;
  filename: string;
  file_path: string;
  total_skus: number;
  total_qty: number;
  order_count: number;
  date_range_start: string | null;
  date_range_end: string | null;
  drive_written_at: string | null;
}

interface AccountingSummaryResponse {
  ok: boolean;
  order_count: number;
  total_skus: number;
  total_qty: number;
  date_range_start: string | null;
  date_range_end: string | null;
  last_export_at: string | null;
  since_iso: string | null;
  rows: PendingSkuRow[];
  exports: PastAccountingExport[];
  code?: string;
  error?: string;
}

interface AccountingCsvTabProps {
  session: Session | null;
  isDemoMode?: boolean;
}

function triggerCsvDownload(filename: string, csvContent: string) {
  const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

function fmtTimestamp(iso: string | null | undefined): string {
  if (!iso) return 'First export (last 7 days)';
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return `${formatIstDateShort(getIstDateStr(d))} ${formatIstTime(iso)} IST`;
  } catch {
    return String(iso);
  }
}

export const AccountingCsvTab: React.FC<AccountingCsvTabProps> = ({
  session,
  isDemoMode = false,
}) => {
  const [loading, setLoading] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [downloadingId, setDownloadingId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [migrationMissing, setMigrationMissing] = useState(false);
  const [toast, setToast] = useState<{ msg: string; path?: string } | null>(null);
  const [sinceDate, setSinceDate] = useState<string>('');
  const [summary, setSummary] = useState<AccountingSummaryResponse | null>(null);

  const authHeaders = useCallback((): Record<string, string> => {
    const headers: Record<string, string> = { 'Content-Type': 'application/json' };
    if (session?.access_token) {
      headers.Authorization = `Bearer ${session.access_token}`;
    }
    return headers;
  }, [session?.access_token]);

  const loadSummary = useCallback(async () => {
    if (isDemoMode) {
      setSummary({
        ok: true,
        order_count: 14,
        total_skus: 4,
        total_qty: 19,
        date_range_start: new Date(Date.now() - 86400000).toISOString(),
        date_range_end: new Date().toISOString(),
        last_export_at: new Date(Date.now() - 2 * 86400000).toISOString(),
        since_iso: null,
        rows: [
          { sku: 'FR-LEHAR', qty: 4 },
          { sku: 'PG_1116N', qty: 8 },
          { sku: 'PG_206', qty: 5 },
          { sku: 'PG_6216', qty: 2 },
        ],
        exports: [],
      });
      return;
    }
    if (!session?.access_token) return;
    setLoading(true);
    setError(null);
    setMigrationMissing(false);
    try {
      const q = sinceDate ? `?since=${encodeURIComponent(sinceDate)}` : '';
      const resp = await fetch(`/api/accounting-export${q}`, {
        method: 'GET',
        headers: authHeaders(),
        cache: 'no-store',
      });
      const data = (await resp.json().catch(() => ({}))) as AccountingSummaryResponse;
      if (!resp.ok || data.ok === false) {
        if (data.code === 'MIGRATION_REQUIRED') {
          setMigrationMissing(true);
          setError('Database migration 012_accounting_exports.sql needs to be run in Supabase SQL Editor.');
        } else {
          setError(data.error || `Failed to load accounting summary (HTTP ${resp.status}).`);
        }
        return;
      }
      setSummary(data);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to load accounting summary.');
    } finally {
      setLoading(false);
    }
  }, [authHeaders, isDemoMode, session?.access_token, sinceDate]);

  useEffect(() => {
    loadSummary();
  }, [loadSummary]);

  const handleExport = async () => {
    if (!summary || summary.order_count <= 0 || exporting) return;
    if (isDemoMode) {
      const csv = 'SKU,QTY\n' + summary.rows.map((r) => `${r.sku},${r.qty}`).join('\n') + '\n';
      triggerCsvDownload('ACCOUNTING_OUT_DEMO.csv', csv);
      setToast({ msg: 'Demo CSV downloaded.', path: 'G:\\My Drive\\ORDERS\\DAILY_PACKING_SLIPS\\DEMO' });
      return;
    }
    setExporting(true);
    setError(null);
    setToast(null);
    try {
      const resp = await fetch('/api/accounting-export', {
        method: 'POST',
        headers: authHeaders(),
        body: JSON.stringify(sinceDate ? { since: sinceDate } : {}),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || data.ok === false) {
        setError(data.error || `Export failed (HTTP ${resp.status}).`);
        return;
      }
      const filename = String(data.filename || `${data.export_id}.csv`);
      triggerCsvDownload(filename, String(data.csv_content || 'SKU,QTY\n'));
      setToast({
        msg: `Exported ${data.order_count} orders (${data.total_skus} SKUs, ${data.total_qty} qty) as ${filename}`,
        path: String(data.file_path || ''),
      });
      await loadSummary();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Export failed.');
    } finally {
      setExporting(false);
    }
  };

  const handleRedownload = async (exp: PastAccountingExport) => {
    if (downloadingId) return;
    setDownloadingId(exp.export_id);
    setError(null);
    try {
      const resp = await fetch(
        `/api/accounting-export?export_id=${encodeURIComponent(exp.export_id)}&download=1`,
        {
          method: 'GET',
          headers: session?.access_token ? { Authorization: `Bearer ${session.access_token}` } : {},
        }
      );
      if (!resp.ok) {
        const txt = await resp.text().catch(() => '');
        setError(txt || `Re-download failed (HTTP ${resp.status}).`);
        return;
      }
      const csv = await resp.text();
      triggerCsvDownload(exp.filename || `${exp.export_id}.csv`, csv);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Re-download failed.');
    } finally {
      setDownloadingId(null);
    }
  };

  const pendingCount = summary?.order_count ?? 0;
  const totalSkus = summary?.total_skus ?? 0;
  const totalQty = summary?.total_qty ?? 0;
  const rows = summary?.rows ?? [];
  const exportsList = summary?.exports ?? [];

  return (
    <div className="space-y-4">
      {/* Top summary bar & action */}
      <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-2xs space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="space-y-0.5">
            <div className="flex items-center gap-2">
              <FileSpreadsheet className="w-5 h-5 text-emerald-600" />
              <h2 className="text-base font-bold text-slate-900">Accounting CSV Export</h2>
              <span className="px-2 py-0.5 rounded-full text-[10px] font-bold bg-emerald-50 text-emerald-700 border border-emerald-200">
                SKU,QTY · Zero Double-Count
              </span>
            </div>
            <p className="text-xs text-slate-500 flex items-center gap-1.5">
              <Clock className="w-3.5 h-3.5 text-slate-400" />
              <span>Accumulating since: {fmtTimestamp(summary?.last_export_at)}</span>
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <label className="inline-flex items-center gap-1.5 text-[11px] font-medium text-slate-600">
              <span>Since:</span>
              <input
                type="date"
                value={sinceDate}
                onChange={(e) => setSinceDate(e.target.value)}
                className="px-2 py-1.5 rounded-lg border border-slate-200 bg-slate-50 text-xs font-mono-num text-slate-800"
                title="Optional override start date for unexported shipped orders"
              />
            </label>
            <button
              type="button"
              disabled={loading || exporting}
              onClick={loadSummary}
              className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg border border-slate-200 bg-slate-50 hover:bg-slate-100 text-xs font-semibold text-slate-700 cursor-pointer disabled:opacity-50"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
              <span>Refresh</span>
            </button>
            <button
              type="button"
              disabled={pendingCount === 0 || exporting || loading || migrationMissing}
              onClick={handleExport}
              className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-bold shadow-xs cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
            >
              {exporting ? (
                <Loader2 className="w-4 h-4 animate-spin" />
              ) : (
                <Download className="w-4 h-4" />
              )}
              <span>Create CSV &amp; Mark Shipped</span>
            </button>
          </div>
        </div>

        {/* KPI cards */}
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 pt-1">
          <div className="rounded-lg border border-slate-200 bg-slate-50/70 px-3 py-2">
            <div className="text-[10.5px] font-semibold text-slate-500 uppercase tracking-wide">
              Pending Orders
            </div>
            <div className="text-xl font-bold font-mono-num text-slate-900">
              {loading && !summary ? '—' : pendingCount.toLocaleString('en-IN')}
            </div>
          </div>
          <div className="rounded-lg border border-slate-200 bg-slate-50/70 px-3 py-2">
            <div className="text-[10.5px] font-semibold text-slate-500 uppercase tracking-wide">
              Unique SKUs
            </div>
            <div className="text-xl font-bold font-mono-num text-slate-900">
              {loading && !summary ? '—' : totalSkus.toLocaleString('en-IN')}
            </div>
          </div>
          <div className="rounded-lg border border-emerald-200 bg-emerald-50/60 px-3 py-2">
            <div className="text-[10.5px] font-semibold text-emerald-700 uppercase tracking-wide">
              Total Qty
            </div>
            <div className="text-xl font-bold font-mono-num text-emerald-900">
              {loading && !summary ? '—' : totalQty.toLocaleString('en-IN')}
            </div>
          </div>
          <div className="rounded-lg border border-slate-200 bg-slate-50/70 px-3 py-2">
            <div className="text-[10.5px] font-semibold text-slate-500 uppercase tracking-wide">
              Date Range
            </div>
            <div className="text-xs font-mono-num font-semibold text-slate-800 mt-1 truncate">
              {summary?.date_range_start
                ? `${formatIstDateShort(getIstDateStr(new Date(summary.date_range_start)))} → ${formatIstDateShort(
                    getIstDateStr(new Date(summary.date_range_end || summary.date_range_start))
                  )}`
                : 'Up to date'}
            </div>
          </div>
        </div>

        {toast && (
          <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-900 flex items-start gap-2">
            <CheckCircle2 className="w-4 h-4 text-emerald-600 shrink-0 mt-0.5" />
            <div className="space-y-0.5">
              <div className="font-semibold">{toast.msg}</div>
              {toast.path && (
                <div className="text-[11px] font-mono-num text-emerald-800 flex items-center gap-1">
                  <FolderOpen className="w-3.5 h-3.5 shrink-0" />
                  <span>Drive save path (synced by office-pc): {toast.path}</span>
                </div>
              )}
            </div>
          </div>
        )}

        {error && (
          <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900 flex items-start gap-2">
            <AlertTriangle className="w-4 h-4 text-amber-600 shrink-0 mt-0.5" />
            <span>{error}</span>
          </div>
        )}
      </section>

      {/* Pending SKU,QTY preview */}
      <section className="rounded-xl border border-slate-200 bg-white shadow-2xs overflow-hidden">
        <div className="px-4 py-2.5 border-b border-slate-100 flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Package className="w-4 h-4 text-slate-600" />
            <h3 className="text-xs font-bold text-slate-900 uppercase tracking-wide">
              Pending Shipped Inventory (SKU, QTY)
            </h3>
          </div>
          <span className="text-[11px] text-slate-500 font-mono-num">
            {rows.length} SKU(s) · {totalQty} unit(s)
          </span>
        </div>

        {rows.length === 0 ? (
          <div className="px-4 py-10 text-center text-xs text-slate-500">
            {loading
              ? 'Loading pending shipped orders...'
              : 'All shipped orders have been exported. New Shipped / In Transit / Delivered orders will accumulate here automatically.'}
          </div>
        ) : (
          <div className="overflow-x-auto max-h-[380px] overflow-y-auto">
            <table className="w-full text-left border-collapse text-xs">
              <thead className="sticky top-0 bg-slate-50 border-b border-slate-200 text-[10.5px] font-bold uppercase tracking-wide text-slate-600">
                <tr>
                  <th className="px-4 py-2 w-12">#</th>
                  <th className="px-4 py-2">SKU</th>
                  <th className="px-4 py-2 text-right">QTY</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {rows.map((row, idx) => (
                  <tr key={row.sku} className="hover:bg-slate-50/70">
                    <td className="px-4 py-1.5 text-slate-400 font-mono-num">{idx + 1}</td>
                    <td className="px-4 py-1.5 font-mono-num font-semibold text-slate-900">
                      {row.sku}
                    </td>
                    <td className="px-4 py-1.5 text-right font-mono-num font-bold text-emerald-700">
                      {row.qty.toLocaleString('en-IN')}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* Past exports history */}
      <section className="rounded-xl border border-slate-200 bg-white shadow-2xs overflow-hidden">
        <div className="px-4 py-2.5 border-b border-slate-100 flex items-center justify-between gap-2">
          <h3 className="text-xs font-bold text-slate-900 uppercase tracking-wide">
            Past Exports
          </h3>
          <span className="text-[11px] text-slate-500 font-mono-num">
            {exportsList.length} export(s)
          </span>
        </div>

        {exportsList.length === 0 ? (
          <div className="px-4 py-8 text-center text-xs text-slate-500">
            No accounting CSV exports created yet.
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-xs">
              <thead className="bg-slate-50 border-b border-slate-200 text-[10.5px] font-bold uppercase tracking-wide text-slate-600">
                <tr>
                  <th className="px-4 py-2">Date</th>
                  <th className="px-4 py-2">Export ID</th>
                  <th className="px-4 py-2 text-right">Orders</th>
                  <th className="px-4 py-2 text-right">Total Qty</th>
                  <th className="px-4 py-2">Saved Path</th>
                  <th className="px-4 py-2 text-right">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {exportsList.map((exp) => (
                  <tr key={exp.export_id} className="hover:bg-slate-50/70">
                    <td className="px-4 py-2 whitespace-nowrap font-mono-num text-slate-700">
                      {fmtTimestamp(exp.created_at)}
                    </td>
                    <td className="px-4 py-2 font-mono-num font-semibold text-slate-900">
                      {exp.export_id}
                    </td>
                    <td className="px-4 py-2 text-right font-mono-num text-slate-700">
                      {exp.order_count.toLocaleString('en-IN')}
                    </td>
                    <td className="px-4 py-2 text-right font-mono-num font-bold text-slate-900">
                      {exp.total_qty.toLocaleString('en-IN')}
                    </td>
                    <td className="px-4 py-2 font-mono-num text-[11px] text-slate-600 max-w-[320px] truncate" title={exp.file_path}>
                      {exp.file_path || exp.filename}
                      {exp.drive_written_at ? (
                        <span className="ml-1.5 inline-block px-1.5 py-0.2 rounded bg-emerald-50 text-emerald-700 border border-emerald-200 text-[9.5px] font-sans font-semibold">
                          On Drive
                        </span>
                      ) : (
                        <span className="ml-1.5 inline-block px-1.5 py-0.2 rounded bg-amber-50 text-amber-700 border border-amber-200 text-[9.5px] font-sans font-semibold">
                          Syncing
                        </span>
                      )}
                    </td>
                    <td className="px-4 py-2 text-right whitespace-nowrap">
                      <button
                        type="button"
                        disabled={downloadingId === exp.export_id}
                        onClick={() => handleRedownload(exp)}
                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md border border-slate-200 bg-slate-50 hover:bg-slate-100 text-[11px] font-semibold text-slate-700 cursor-pointer disabled:opacity-50"
                      >
                        {downloadingId === exp.export_id ? (
                          <Loader2 className="w-3 h-3 animate-spin" />
                        ) : (
                          <Download className="w-3 h-3" />
                        )}
                        <span>Re-download CSV</span>
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
};
