import React, { useCallback, useEffect, useRef, useState } from 'react';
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
import { supabase } from '../lib/supabase';
import { readSwrCache, writeSwrCache } from '../lib/swrCache';

export interface PrintLogEntry {
  id: string;
  print_id?: string;
  source_print_id?: string;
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

const OrdersPrintLogsInner: React.FC<OrdersPrintLogsProps> = ({ session }) => {
  const todayIst = getIstDateStr(new Date());
  const swrKey = `print_logs_${todayIst}`;
  const cachedInit = readSwrCache<{
    logs: PrintLogEntry[];
    audit: PrintAuditReport | null;
    printSchedule?: PrintScheduleConfig;
    hasMore?: boolean;
    total?: number;
  }>(swrKey);
  const [logs, setLogs] = useState<PrintLogEntry[]>(() => cachedInit?.logs || []);
  const [hasMore, setHasMore] = useState<boolean>(() => Boolean(cachedInit?.hasMore));
  const [totalLogs, setTotalLogs] = useState<number>(() => Number(cachedInit?.total || 0));
  const [loadingMore, setLoadingMore] = useState<boolean>(false);
  const [queuedJobs, setQueuedJobs] = useState<
    { id: number; status: string; priority?: number; created_at?: string; params?: Record<string, any> }[]
  >([]);
  const [audit, setAudit] = useState<PrintAuditReport | null>(() => cachedInit?.audit || null);
  const [sched, setSched] = useState<PrintScheduleConfig>(() => cachedInit?.printSchedule || {
    enabled: true,
    times: ['09:15', '11:15', '13:45', '16:05'],
    alert_on_mismatch: true,
  });
  const [timesText, setTimesText] = useState('09:15, 11:15, 13:45, 16:05');
  const [selected, setSelected] = useState<PrintLogEntry | null>(null);
  const [expandedReprintId, setExpandedReprintId] = useState<string | null>(null);
  const [inlineBatches, setInlineBatches] = useState<string[]>([]);
  const [inlineDocTypes, setInlineDocTypes] = useState<Record<'shipping_label' | 'invoice' | 'small_mrp' | 'large_mrp', boolean>>({
    shipping_label: true,
    invoice: false,
    small_mrp: false,
    large_mrp: false,
  });
  const [inlineBusy, setInlineBusy] = useState<boolean>(false);
  const [inlineStatus, setInlineStatus] = useState<string>('');
  const [open, setOpen] = useState(false);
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

  const inFlightRef = useRef<Promise<void> | null>(null);
  const latestTsRef = useRef<string>(cachedInit?.logs?.[0]?.ts || '');
  const lastManualRefreshRef = useRef<number>(0);

  const load = useCallback(async (opts?: { offset?: number; append?: boolean; delta?: boolean; manual?: boolean }) => {
    if (!session?.access_token) return;
    const offset = opts?.offset ?? 0;
    const append = Boolean(opts?.append);
    const useDelta = Boolean(opts?.delta) && !append && offset === 0 && Boolean(latestTsRef.current);
    if (opts?.manual) {
      const now = Date.now();
      if (now - lastManualRefreshRef.current < 2500) return;
      lastManualRefreshRef.current = now;
    }
    if (!append && inFlightRef.current) {
      return inFlightRef.current;
    }
    if (append) setLoadingMore(true);
    const run = (async () => {
      try {
        const tomorrowIst = getIstDateStr(new Date(Date.now() + 86400 * 1000));
        const sincePart = useDelta ? `&since=${encodeURIComponent(latestTsRef.current)}` : '';
        const resp = await fetch(
          `/api/order-actions?print_logs=1&date=${encodeURIComponent(todayIst)}&limit=30&offset=${offset}${sincePart}`,
          {
            headers: { Authorization: `Bearer ${session.access_token}` },
            cache: 'no-store',
          }
        );
        if (!resp.ok) return;
        const data = await resp.json();
        let nextLogs: PrintLogEntry[] = Array.isArray(data?.logs) ? data.logs : [];
        const queuedForTomorrow = Array.isArray(data?.queuedJobs)
          ? data.queuedJobs.some((j: any) => String(j?.params?.date || '') === tomorrowIst)
          : false;
        if (!append && !useDelta && offset === 0 && (todayIst === tomorrowIst || queuedForTomorrow)) {
          try {
            const tResp = await fetch(
              `/api/order-actions?print_logs=1&date=${encodeURIComponent(tomorrowIst)}&limit=30&offset=0`,
              {
                headers: { Authorization: `Bearer ${session.access_token}` },
                cache: 'no-store',
              }
            );
            if (tResp.ok) {
              const tData = await tResp.json();
              const tLogs: PrintLogEntry[] = Array.isArray(tData?.logs) ? tData.logs : [];
              if (tLogs.length > 0) {
                const seenIds = new Set(nextLogs.map((x) => x.id));
                const combined = [...tLogs.filter((x) => !seenIds.has(x.id)), ...nextLogs];
                combined.sort((a, b) => String(b.ts || '').localeCompare(String(a.ts || '')));
                nextLogs = combined;
              }
            }
          } catch {
            // ignore tomorrow log fetch error
          }
        }
        const isDelta = Boolean(data?.isDelta) && useDelta;
        let mergedForCache: PrintLogEntry[] | null = null;
        if (append) {
          setLogs((prev) => {
            const seen = new Set(prev.map((x) => x.id));
            return [...prev, ...nextLogs.filter((x) => !seen.has(x.id))];
          });
        } else if (isDelta) {
          if (nextLogs.length > 0) {
            setLogs((prev) => {
              const seen = new Set(prev.map((x) => x.id));
              const fresh = nextLogs.filter((x) => !seen.has(x.id));
              mergedForCache = fresh.length ? [...fresh, ...prev] : prev;
              return mergedForCache;
            });
          }
        } else if (Array.isArray(data?.logs)) {
          mergedForCache = nextLogs;
          setLogs(nextLogs);
        }
        if (typeof data?.latestTs === 'string' && data.latestTs) {
          latestTsRef.current = data.latestTs;
        } else if (nextLogs.length > 0 && nextLogs[0]?.ts && !append) {
          latestTsRef.current = nextLogs[0].ts;
        }
        if (typeof data?.hasMore === 'boolean') setHasMore(data.hasMore);
        if (typeof data?.total === 'number') setTotalLogs(data.total);
        if (Array.isArray(data?.queuedJobs)) setQueuedJobs(data.queuedJobs);
        if (data?.audit) setAudit(data.audit);
        if (data?.printSchedule) {
          setSched(data.printSchedule);
          if (Array.isArray(data.printSchedule.times)) {
            setTimesText(data.printSchedule.times.join(', '));
          }
        }
        if (!append && mergedForCache) {
          writeSwrCache(swrKey, {
            logs: mergedForCache,
            audit: data?.audit || null,
            printSchedule: data?.printSchedule,
            hasMore: Boolean(data?.hasMore),
            total: Number(data?.total || mergedForCache.length),
          });
        }
      } catch {
        // ignore transient poll error
      } finally {
        if (append) setLoadingMore(false);
        if (!append) inFlightRef.current = null;
      }
    })();
    if (!append) inFlightRef.current = run;
    return run;
  }, [session?.access_token, todayIst, swrKey]);

  useEffect(() => {
    if (open) load({ delta: Boolean(latestTsRef.current) });
  }, [open, load]);

  useEffect(() => {
    if (!open || !supabase) return;
    let sub: ReturnType<typeof supabase.channel> | null = null;
    try {
      sub = supabase
        .channel(`print_logs_jobs_${todayIst}`)
        .on(
          'postgres_changes',
          { event: '*', schema: 'public', table: 'ops_jobs', filter: 'channel=eq.print_queue' },
          () => {
            load({ delta: true });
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
  }, [open, todayIst, load]);

  useEffect(() => {
    if (!open || queuedJobs.length === 0) return;
    const t = window.setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return;
      load({ delta: true });
    }, 15000);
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
    <section className="bg-card rounded-xl border border-line shadow-2xs overflow-hidden">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="w-full px-4 py-2.5 flex items-center justify-between text-left hover:bg-subtle cursor-pointer"
      >
        <div className="flex items-center gap-2">
          <Printer className="w-4 h-4 text-fg-2" />
          <span className="text-sm font-semibold text-fg">Print Logs &amp; Audit Schedule</span>
          {activeMismatchCount > 0 && (
            <>
              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-bold bg-warning-soft text-warning border border-warning/35">
                <AlertTriangle className="w-3 h-3" /> {activeMismatchCount} mismatch
              </span>
              <button
                type="button"
                onClick={acknowledgeMismatch}
                className="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-card border border-warning/45 text-warning hover:bg-warning-soft cursor-pointer"
                title="Acknowledge mismatch and dismiss notification (keeps audit record inside logs)"
              >
                Acknowledge
              </button>
            </>
          )}
        </div>
        <span className="text-xs text-fg-muted">{open ? 'Hide' : 'Open'}</span>
      </button>

      {open && (
        <div className="p-4 pt-3 border-t border-line space-y-3 text-xs">
          {toast && (
            <div className="px-3 py-1.5 rounded-lg bg-success-soft border border-success/35 text-success">
              {toast}
            </div>
          )}

          {queuedJobs.length > 0 && (
            <div className="rounded-lg bg-warning-soft border border-warning/35 px-3 py-2 space-y-1">
              <div className="font-semibold text-warning flex items-center gap-1.5">
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
                Active Print Jobs ({queuedJobs.length})
              </div>
              {queuedJobs.map((qj) => {
                const act = String(qj.params?.print_action || 'scan').toUpperCase();
                const by = String(qj.params?.requested_by || '').trim();
                const st = String(qj.status || 'queued').toUpperCase();
                return (
                  <div key={qj.id} className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-warning">
                    <span>
                      <span className="font-mono-num font-bold">#{qj.id}</span> · {act}
                      {qj.created_at ? ` · ${formatIstTime(qj.created_at)}` : ''}
                      {by ? ` · ${by}` : ''}
                    </span>
                    <span className="px-2 py-0.5 rounded-full text-[11px] font-bold bg-card border border-warning/45">
                      {st}
                    </span>
                  </div>
                );
              })}
            </div>
          )}

          {/* Print Audit Schedule (hidden) */}
          <div className="hidden">
          <div className="rounded-lg bg-subtle border border-line p-3 flex flex-wrap items-end justify-between gap-2.5">
            <div className="flex flex-wrap items-center gap-3">
              <label className="flex items-center gap-1.5 font-medium text-fg-2">
                <input
                  type="checkbox"
                  checked={sched.enabled}
                  onChange={(e) => setSched({ ...sched, enabled: e.target.checked })}
                />
                Auto Audit
              </label>
              <label className="flex items-center gap-1.5 font-medium text-fg-2">
                <input
                  type="checkbox"
                  checked={sched.alert_on_mismatch}
                  onChange={(e) => setSched({ ...sched, alert_on_mismatch: e.target.checked })}
                />
                Alert on Mismatch
              </label>
              <label className="flex items-center gap-1.5 text-fg-2">
                <Clock className="w-3.5 h-3.5" />
                <input
                  type="text"
                  value={timesText}
                  onChange={(e) => setTimesText(e.target.value)}
                  placeholder="09:15, 11:15, 13:45"
                  className="rounded border border-line bg-card px-2 py-1 font-mono-num text-fg w-52"
                />
              </label>
            </div>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                disabled={busy !== null}
                onClick={saveSchedule}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-accent text-on-accent font-medium hover:bg-accent/90 disabled:opacity-50 cursor-pointer"
              >
                <Save className="w-3.5 h-3.5" /> Save
              </button>
              <button
                type="button"
                disabled={busy !== null}
                onClick={runAuditNow}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-line bg-card text-fg-2 hover:bg-subtle disabled:opacity-50 cursor-pointer"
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
                <div className="rounded-lg border border-line p-2 bg-card">
                  <div className="text-[11px] text-fg-muted">Spooler Printed (307)</div>
                  <div className="text-sm font-bold font-mono-num text-fg">
                    {audit.spooler_pages_printed}p ({audit.spooler_event_count} jobs)
                  </div>
                </div>
                <div className="rounded-lg border border-line p-2 bg-card">
                  <div className="text-[11px] text-fg-muted">In PRINTED\</div>
                  <div className="text-sm font-bold font-mono-num text-success">
                    {audit.printed_pages}p ({audit.printed_files} files)
                  </div>
                </div>
                <div className="rounded-lg border border-line p-2 bg-card">
                  <div className="text-[11px] text-fg-muted">Pending TO_PRINT\</div>
                  <div className="text-sm font-bold font-mono-num text-warning">
                    {audit.to_print_pages}p ({audit.to_print_files} files)
                  </div>
                </div>
                <div className="rounded-lg border border-line p-2 bg-card">
                  <div className="text-[11px] text-fg-muted">OMS vs PDF Orders</div>
                  <div className="text-sm font-bold font-mono-num text-fg">
                    {audit.pdf_order_count ?? 0} / {audit.oms_packed_orders ?? 0}
                  </div>
                </div>
                <div className="rounded-lg border border-line p-2 bg-card flex items-center justify-between gap-2">
                  <div>
                    <div className="text-[11px] text-fg-muted">Mismatches</div>
                    <div className={`text-sm font-bold font-mono-num ${activeMismatchCount ? 'text-danger' : 'text-success'}`}>
                      {activeMismatchCount}
                      {isMismatchAcked && audit.mismatches.length > 0 && (
                        <span className="ml-1 text-[11px] font-normal text-fg-muted">(ack&apos;d)</span>
                      )}
                    </div>
                  </div>
                  {activeMismatchCount > 0 && (
                    <button
                      type="button"
                      onClick={acknowledgeMismatch}
                      className="px-2 py-1 rounded border border-warning/45 bg-warning-soft text-warning text-[11px] font-semibold hover:bg-warning-soft cursor-pointer"
                    >
                      Ack
                    </button>
                  )}
                </div>
              </div>
              {audit.missing_from_pdfs && audit.missing_from_pdfs.length > 0 && (
                <div className="rounded-lg border border-warning/35 bg-warning-soft p-2 text-[11px] text-warning">
                  <strong>Missing from PDFs:</strong>{' '}
                  <span className="font-mono">{audit.missing_from_pdfs.slice(0, 12).join(', ')}</span>
                </div>
              )}
            </div>
          )}
          </div>

          {/* Order Print Lookup (Label & Invoice separately) */}
          <div className="rounded-lg border border-line bg-subtle/70 p-2.5 space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <FileText className="w-3.5 h-3.5 text-fg-muted shrink-0" />
              <span className="font-semibold text-fg-2">Check Order Print Status (Label &amp; Invoice):</span>
              <input
                type="text"
                value={orderLookup}
                onChange={(e) => setOrderLookup(e.target.value)}
                placeholder="Search Order ID…"
                className="rounded border border-line bg-card px-2.5 py-1 font-mono text-fg w-56 text-xs"
              />
              {orderLookup && (
                <button
                  type="button"
                  onClick={() => setOrderLookup('')}
                  className="text-[11px] text-fg-muted hover:text-fg cursor-pointer"
                >
                  Clear
                </button>
              )}
            </div>
            {orderPrintMatches && (
              <div className="space-y-2">
                <div className="flex flex-wrap items-center gap-2 text-[11px]">
                  <span className="font-semibold text-fg-2">Print Tab ID:</span>
                  {orderPrintMatches.matchedPrintIds.length > 0 ? (
                    orderPrintMatches.matchedPrintIds.map((pid) => (
                      <span
                        key={pid}
                        className="px-2 py-0.5 rounded bg-accent-soft text-accent-text border border-accent/35 font-mono font-bold"
                      >
                        {pid}
                      </span>
                    ))
                  ) : (
                    <span className="text-fg-muted">Not printed via Print Tab</span>
                  )}
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-[11px]">
                <div className={`rounded-md border p-2 ${orderPrintMatches.labels.length ? 'bg-success-soft border-success/35' : 'bg-card border-line'}`}>
                  <div className="font-bold text-fg mb-0.5">
                    Label: {orderPrintMatches.labels.length ? <span className="text-success">✓ Printed ({orderPrintMatches.labels.length} job{orderPrintMatches.labels.length === 1 ? '' : 's'})</span> : <span className="text-danger">✗ Not found in logs</span>}
                  </div>
                  {orderPrintMatches.labels.map((m, i) => (
                    <div key={`lbl-${i}`} className="font-mono text-[11px] text-fg-2">
                      <div className="truncate font-semibold">
                        {formatIstTime(m.ts)} · {m.batch}
                        {m.files.length > 1 ? ` (${m.files.length} bundled PDFs)` : ''}
                      </div>
                      <div className="truncate opacity-80">{m.files.join(', ')}</div>
                    </div>
                  ))}
                </div>
                <div className={`rounded-md border p-2 ${orderPrintMatches.invoices.length ? 'bg-success-soft border-success/35' : 'bg-card border-line'}`}>
                  <div className="font-bold text-fg mb-0.5">
                    Invoice: {orderPrintMatches.invoices.length ? <span className="text-success">✓ Printed ({orderPrintMatches.invoices.length} job{orderPrintMatches.invoices.length === 1 ? '' : 's'})</span> : <span className="text-danger">✗ Not found in logs</span>}
                  </div>
                  {orderPrintMatches.invoices.map((m, i) => (
                    <div key={`inv-${i}`} className="font-mono text-[11px] text-fg-2">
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
            <div className="text-center text-fg-muted py-4 border border-dashed border-line rounded-lg">
              No print log entries yet for {todayIst}.
            </div>
          ) : (
            <div className="border border-line rounded-lg overflow-x-auto">
              <table className="w-full text-left">
                <thead className="bg-subtle text-[11px] text-fg-2">
                  <tr>
                    <th className="px-2.5 py-2">Print ID</th>
                    <th className="px-2.5 py-2">Time</th>
                    <th className="px-2.5 py-2">Action</th>
                    <th className="px-2.5 py-2">Batches</th>
                    <th className="px-2.5 py-2">Pages</th>
                    <th className="px-2.5 py-2">Order IDs</th>
                    <th className="px-2.5 py-2">By</th>
                    <th className="px-2.5 py-2 text-right">Reprint</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {logs.map((entry) => {
                    const rowBatches = (entry.batch_ids && entry.batch_ids.length > 0)
                      ? entry.batch_ids
                      : Array.from(new Set((entry.files || []).map((f) => {
                          const m = f.match(/_([A-Za-z0-9]+)\.pdf$/i);
                          return m ? m[1] : f;
                        })));
                    const isOpen = expandedReprintId === entry.id;
                    const filesUp = (entry.files || []).map((f) => f.toUpperCase());
                    const hasDoc = filesUp.length === 0
                      ? { shipping_label: true, invoice: true, small_mrp: true, large_mrp: true }
                      : {
                          shipping_label: filesUp.some((f) => f.includes('LABEL') || f.includes('LBL')),
                          invoice: filesUp.some((f) => f.includes('INVOICE') || f.includes('INV')),
                          small_mrp: filesUp.some((f) => f.includes('MRP') && !f.includes('MRPA5')),
                          large_mrp: filesUp.some((f) => f.includes('MRPA5')),
                        };
                    const activeDocs = (['shipping_label', 'invoice', 'small_mrp', 'large_mrp'] as const).filter(
                      (k) => inlineDocTypes[k] && hasDoc[k]
                    );
                    const docLabels: Record<'shipping_label' | 'invoice' | 'small_mrp' | 'large_mrp', string> = {
                      shipping_label: 'Shipping Label',
                      invoice: 'Invoice',
                      small_mrp: 'Small MRP (50×25) [DF]',
                      large_mrp: 'Large MRP (A5) [DF]',
                    };
                    return (
                      <React.Fragment key={entry.id}>
                        <tr
                          onClick={() => setSelected(entry)}
                          className="hover:bg-subtle cursor-pointer"
                        >
                          <td className="px-2.5 py-1.5 font-mono text-[11px] whitespace-nowrap">
                            {entry.print_id ? (
                              <span className="px-1.5 py-0.5 rounded bg-subtle border border-line font-semibold text-fg">
                                {entry.print_id}
                              </span>
                            ) : (
                              <span className="text-fg-muted">—</span>
                            )}
                          </td>
                          <td className="px-2.5 py-1.5 font-mono-num whitespace-nowrap text-fg-2">
                            {formatIstTime(entry.ts)}
                          </td>
                          <td className="px-2.5 py-1.5 font-semibold uppercase text-[11px] text-fg">
                            {entry.action}
                          </td>
                          <td className="px-2.5 py-1.5 font-mono text-fg-2">
                            {(entry.batch_ids || []).length > 0 ? (
                              <div className="flex flex-wrap gap-1 max-w-md">
                                {entry.batch_ids!.map((bid) => (
                                  <span
                                    key={bid}
                                    onClick={(e) => e.stopPropagation()}
                                    className="px-1.5 py-0.5 rounded bg-subtle border border-line text-[11px] font-semibold text-fg select-all whitespace-nowrap"
                                  >
                                    {bid}
                                  </span>
                                ))}
                              </div>
                            ) : (
                              `${(entry.files || []).length} file(s)`
                            )}
                          </td>
                          <td className="px-2.5 py-1.5 font-mono-num text-fg">{entry.pages || 0}</td>
                          <td className="px-2.5 py-1.5 text-info font-medium">
                            {(entry.order_ids || []).length > 0
                              ? `${entry.order_ids!.length} order(s) — view`
                              : 'View files'}
                          </td>
                          <td className="px-2.5 py-1.5 text-fg-muted">{entry.user || '—'}</td>
                          <td className="px-2.5 py-1.5 text-right" onClick={(e) => e.stopPropagation()}>
                            <button
                              type="button"
                              onClick={() => {
                                if (isOpen) {
                                  setExpandedReprintId(null);
                                } else {
                                  setExpandedReprintId(entry.id);
                                  setInlineBatches(rowBatches);
                                  setInlineStatus('');
                                }
                              }}
                              className="inline-flex items-center gap-1 px-2 py-0.5 rounded border border-warning/40 bg-warning-soft text-warning text-[11px] font-semibold hover:opacity-90 cursor-pointer"
                            >
                              <Printer className="w-3 h-3" />
                              {isOpen ? 'Close' : 'Reprint'}
                            </button>
                          </td>
                        </tr>
                        {isOpen && (
                          <tr className="bg-subtle/60">
                            <td colSpan={8} className="px-3 py-2.5 space-y-2 border-t border-line">
                              <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                                <span className="font-semibold text-fg">
                                  Reprint from {entry.print_id || formatIstTime(entry.ts)} ({rowBatches.length} batch(es))
                                </span>
                                <div className="flex gap-2">
                                  <button
                                    type="button"
                                    onClick={() => setInlineBatches(rowBatches)}
                                    className="text-brand hover:underline cursor-pointer"
                                  >
                                    Select All
                                  </button>
                                  <button
                                    type="button"
                                    onClick={() => setInlineBatches([])}
                                    className="text-fg-muted hover:underline cursor-pointer"
                                  >
                                    Clear
                                  </button>
                                </div>
                              </div>
                              <div className="flex flex-wrap gap-1.5">
                                {rowBatches.map((b) => {
                                  const checked = inlineBatches.includes(b);
                                  const bUp = b.toUpperCase();
                                  const matchedFile = (entry.files || []).find((f) => f.toUpperCase().includes(bUp)) || '';
                                  const chMatch = matchedFile.match(/^(FLEX|DF|FK|FC)_/i);
                                  const portal = chMatch
                                    ? chMatch[1].toUpperCase()
                                    : /^P\d+/i.test(b)
                                    ? 'FLEX'
                                    : /^B\d+/i.test(b)
                                    ? 'DF'
                                    : /^\d{6,}$/.test(b)
                                    ? 'FK'
                                    : '';
                                  return (
                                    <label
                                      key={b}
                                      className={`inline-flex items-center gap-1.5 px-2 py-1 rounded border text-[11px] font-mono cursor-pointer ${
                                        checked
                                          ? 'bg-brand-soft border-brand text-brand font-semibold'
                                          : 'bg-card border-line text-fg-2'
                                      }`}
                                    >
                                      <input
                                        type="checkbox"
                                        checked={checked}
                                        onChange={() =>
                                          setInlineBatches((prev) =>
                                            prev.includes(b) ? prev.filter((x) => x !== b) : [...prev, b]
                                          )
                                        }
                                      />
                                      {portal && (
                                        <span className="px-1 py-0.2 rounded bg-subtle border border-line text-[9px] font-bold text-fg-2">
                                          {portal}
                                        </span>
                                      )}
                                      <span>{b}</span>
                                    </label>
                                  );
                                })}
                              </div>
                              <div className="flex flex-wrap gap-2">
                                {(['shipping_label', 'invoice', 'small_mrp', 'large_mrp'] as const).map((dt) => {
                                  const disabled = !hasDoc[dt];
                                  return (
                                    <label
                                      key={dt}
                                      className={`inline-flex items-center gap-1.5 px-2 py-1 rounded border text-[11px] ${
                                        disabled
                                          ? 'opacity-45 border-line bg-subtle text-fg-muted cursor-not-allowed'
                                          : 'border-line bg-card text-fg cursor-pointer'
                                      }`}
                                    >
                                      <input
                                        type="checkbox"
                                        disabled={disabled}
                                        checked={inlineDocTypes[dt] && !disabled}
                                        onChange={(e) =>
                                          setInlineDocTypes((prev) => ({ ...prev, [dt]: e.target.checked }))
                                        }
                                      />
                                      {docLabels[dt]}
                                    </label>
                                  );
                                })}
                              </div>
                              <div className="flex flex-wrap items-center justify-between gap-2 pt-1 text-[11px]">
                                <span className="text-fg-2">
                                  {inlineBatches.length > 0 && activeDocs.length > 0
                                    ? `${inlineBatches.length} batch(es) · ${activeDocs.map((d) => docLabels[d]).join(', ')}`
                                    : 'Select at least 1 batch and 1 available doc type.'}
                                  {inlineStatus && <span className="ml-2 font-semibold text-brand">{inlineStatus}</span>}
                                </span>
                                <button
                                  type="button"
                                  disabled={inlineBusy || inlineBatches.length === 0 || activeDocs.length === 0}
                                  onClick={async () => {
                                    if (!session?.access_token) return;
                                    setInlineBusy(true);
                                    setInlineStatus('');
                                    try {
                                      const resp = await fetch('/api/order-actions', {
                                        method: 'POST',
                                        headers: {
                                          'Content-Type': 'application/json',
                                          Authorization: `Bearer ${session.access_token}`,
                                        },
                                        body: JSON.stringify({
                                          action: 'print_queue',
                                          print_action: 'reprint_batches',
                                          date: todayIst,
                                          print_id: entry.print_id || '',
                                          batch_ids: inlineBatches,
                                          doc_types: activeDocs,
                                        }),
                                      });
                                      if (resp.ok) {
                                        setInlineStatus('Queued to print lane.');
                                      } else {
                                        setInlineStatus(`Failed (HTTP ${resp.status})`);
                                      }
                                    } catch {
                                      setInlineStatus('Request failed');
                                    } finally {
                                      setInlineBusy(false);
                                    }
                                  }}
                                  className="px-3 py-1 rounded bg-warning hover:bg-amber-700 text-on-accent font-bold disabled:opacity-40 cursor-pointer"
                                >
                                  {inlineBusy ? 'Queuing…' : 'Print Selected'}
                                </button>
                              </div>
                            </td>
                          </tr>
                        )}
                      </React.Fragment>
                    );
                  })}
                </tbody>
              </table>
              {hasMore && (
                <div className="px-3 py-2 border-t border-line bg-subtle/40 flex justify-center">
                  <button
                    type="button"
                    disabled={loadingMore}
                    onClick={() => load({ offset: logs.length, append: true })}
                    className="px-3 py-1 rounded-lg border border-line bg-card hover:bg-subtle text-xs font-semibold text-fg-2 cursor-pointer disabled:opacity-50"
                  >
                    {loadingMore
                      ? 'Loading…'
                      : `Load more (${logs.length}${totalLogs > 0 ? ` / ${totalLogs}` : ''})`}
                  </button>
                </div>
              )}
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
            className="bg-card rounded-xl border border-line max-w-lg w-full max-h-[80vh] overflow-y-auto p-4 space-y-3 shadow-xl text-xs"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2">
                <FileText className="w-4 h-4 text-info" />
                <h4 className="text-sm font-semibold text-fg">
                  Print Log · {selected.action.toUpperCase()} ({formatIstTime(selected.ts)})
                </h4>
              </div>
              <button type="button" onClick={() => setSelected(null)} className="p-1 rounded hover:bg-subtle">
                <X className="w-4 h-4 text-fg-muted" />
              </button>
            </div>
            <div className="grid grid-cols-2 gap-2 text-[11px]">
              <div><span className="text-fg-muted">By:</span> <strong className="text-fg">{selected.user || '—'}</strong></div>
              <div><span className="text-fg-muted">Pages:</span> <strong className="text-fg">{selected.pages || 0}</strong></div>
              {selected.label_printer && (
                <div><span className="text-fg-muted">Label Printer:</span> <strong className="text-fg">{selected.label_printer} ({selected.paper_label})</strong></div>
              )}
              {selected.invoice_printer && (
                <div><span className="text-fg-muted">Invoice Printer:</span> <strong className="text-fg">{selected.invoice_printer} ({selected.paper_invoice})</strong></div>
              )}
            </div>
            <div>
              <div className="font-semibold text-fg-2 mb-1">Batch IDs ({(selected.batch_ids || []).length})</div>
              {(selected.batch_ids || []).length === 0 ? (
                <div className="text-fg-muted">No batch IDs recorded for this action.</div>
              ) : (
                <div className="flex flex-wrap gap-1.5 bg-subtle border border-line rounded-lg p-2">
                  {selected.batch_ids!.map((bid) => (
                    <span key={bid} className="font-mono text-[11px] px-1.5 py-0.5 rounded bg-card border border-line text-fg font-semibold">
                      {bid}
                    </span>
                  ))}
                </div>
              )}
            </div>
            <div>
              <div className="font-semibold text-fg-2 mb-1">Files ({(selected.files || []).length})</div>
              <ul className="space-y-1 font-mono text-[11px] bg-subtle border border-line rounded-lg p-2">
                {(selected.files || []).map((f) => (
                  <li key={f} className="text-fg break-all">{f}</li>
                ))}
              </ul>
            </div>
            <div>
              <div className="font-semibold text-fg-2 mb-1">Order IDs ({(selected.order_ids || []).length})</div>
              {(selected.order_ids || []).length === 0 ? (
                <div className="text-fg-muted">No text Order IDs parsed for this action.</div>
              ) : (
                <div className="flex flex-wrap gap-1.5 bg-subtle border border-line rounded-lg p-2">
                  {selected.order_ids!.map((oid) => (
                    <span key={oid} className="font-mono text-[11px] px-1.5 py-0.5 rounded bg-card border border-line text-fg">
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

export const OrdersPrintLogs = React.memo(OrdersPrintLogsInner);
