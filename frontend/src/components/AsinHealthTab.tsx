import React, { useCallback, useEffect, useMemo, useState } from 'react';
import type { Session } from '@supabase/supabase-js';
import {
  AlertTriangle,
  ArrowUpDown,
  ExternalLink,
  MapPin,
  RefreshCw,
  Save,
  Search,
  ShieldAlert,
  Sparkles,
  Truck,
} from 'lucide-react';
import { formatRelativeTime } from '../lib/formatters';

interface PincodeConfig {
  label: string;
  pin: string;
}

interface AsinHealthConfig {
  pincodes: PincodeConfig[];
  hero_count: number;
  hero_schedule: string;
  full_schedule: string;
  our_seller_names: string[];
  updated_at?: string | null;
}

interface AsinHealthSnapshot {
  asin: string;
  sku: string;
  title: string;
  is_hero: boolean;
  hero_rank: number | null;
  status: 'active' | 'suppressed' | 'inactive' | 'out_of_stock' | 'error' | string;
  suppression_reason: string;
  buy_box_price: number | null;
  buy_box_seller: string;
  buy_box_ours: boolean | null;
  delivery_pin_1_days: number | null;
  delivery_pin_1_text: string;
  delivery_pin_2_days: number | null;
  delivery_pin_2_text: string;
  delivery_pin_3_days: number | null;
  delivery_pin_3_text: string;
  scan_type: string;
  scanned_at: string;
}

interface AsinHealthRun {
  run_id: string;
  scan_type: string;
  status: string;
  total_asins: number;
  suppressed_count: number;
  hero_suppressed_count: number;
  lost_bb_count: number;
  started_at: string;
  finished_at: string | null;
  error_message?: string;
}

interface ActiveScanJob {
  id: number;
  status: string;
  params?: { scan_type?: string };
}

type FilterMode = 'all' | 'hero' | 'suppressed' | 'hero_suppressed' | 'lost_bb' | 'slow_delivery';
type SortKey = 'hero_rank' | 'asin' | 'status' | 'buy_box_price' | 'pin1' | 'pin2' | 'pin3';

interface AsinHealthTabProps {
  session: Session | null;
  isDemoMode: boolean;
  onHeroSuppressedCountChange?: (count: number) => void;
}

const DEFAULT_PINCODES: PincodeConfig[] = [
  { label: 'Delhi', pin: '110008' },
  { label: 'Mumbai', pin: '400001' },
  { label: 'Bangalore', pin: '560001' },
];

function isSuppressedLike(status: string): boolean {
  const s = String(status || '').toLowerCase();
  return s === 'suppressed' || s === 'inactive';
}

function isSlowDelivery(row: AsinHealthSnapshot): boolean {
  const vals = [row.delivery_pin_1_days, row.delivery_pin_2_days, row.delivery_pin_3_days].filter(
    (v): v is number => typeof v === 'number' && !Number.isNaN(v)
  );
  return vals.some((d) => d > 4);
}

function deliveryBadgeCls(days: number | null): string {
  if (days === null || days === undefined || Number.isNaN(days)) {
    return 'bg-slate-100 text-slate-500 border-slate-200';
  }
  if (days <= 3) return 'bg-emerald-50 text-emerald-700 border-emerald-200';
  if (days <= 5) return 'bg-amber-50 text-amber-800 border-amber-200';
  return 'bg-rose-50 text-rose-700 border-rose-200';
}

function statusBadgeCls(status: string): string {
  const s = String(status || '').toLowerCase();
  if (s === 'active') return 'bg-emerald-50 text-emerald-700 border-emerald-200';
  if (s === 'suppressed') return 'bg-rose-50 text-rose-700 border-rose-200';
  if (s === 'inactive') return 'bg-amber-50 text-amber-800 border-amber-200';
  if (s === 'out_of_stock') return 'bg-orange-50 text-orange-700 border-orange-200';
  return 'bg-slate-100 text-slate-600 border-slate-200';
}

function formatInr(val: number | null | undefined): string {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return '—';
  return `₹${Number(val).toLocaleString('en-IN', { maximumFractionDigits: 0 })}`;
}

export const AsinHealthTab: React.FC<AsinHealthTabProps> = ({
  session,
  isDemoMode,
  onHeroSuppressedCountChange,
}) => {
  const [config, setConfig] = useState<AsinHealthConfig>({
    pincodes: DEFAULT_PINCODES,
    hero_count: 100,
    hero_schedule: 'alternate_days',
    full_schedule: 'sunday',
    our_seller_names: ['ARK Traders', 'eHomeKart'],
  });
  const [editPins, setEditPins] = useState<PincodeConfig[]>(DEFAULT_PINCODES);
  const [editSellers, setEditSellers] = useState('ARK Traders, eHomeKart');
  const [snapshots, setSnapshots] = useState<AsinHealthSnapshot[]>([]);
  const [latestRun, setLatestRun] = useState<AsinHealthRun | null>(null);
  const [activeJob, setActiveJob] = useState<ActiveScanJob | null>(null);
  const [loading, setLoading] = useState(false);
  const [savingConfig, setSavingConfig] = useState(false);
  const [triggeringType, setTriggeringType] = useState<'hero' | 'full' | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [noticeMsg, setNoticeMsg] = useState<string | null>(null);
  const [migrationRequired, setMigrationRequired] = useState(false);

  const [filterMode, setFilterMode] = useState<FilterMode>('all');
  const [searchQuery, setSearchQuery] = useState('');
  const [sortKey, setSortKey] = useState<SortKey>('hero_rank');
  const [sortAsc, setSortAsc] = useState(true);

  const loadData = useCallback(async () => {
    if (isDemoMode || !session?.access_token) return;
    setLoading(true);
    setErrorMsg(null);
    try {
      const resp = await fetch('/api/asin-health', {
        headers: { Authorization: `Bearer ${session.access_token}` },
        cache: 'no-store',
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        if (data?.code === 'MIGRATION_REQUIRED') {
          setMigrationRequired(true);
        }
        setErrorMsg(data?.error || `Failed to load ASIN Health (${resp.status})`);
        return;
      }
      setMigrationRequired(false);
      if (data.config) {
        const pins =
          Array.isArray(data.config.pincodes) && data.config.pincodes.length === 3
            ? data.config.pincodes
            : DEFAULT_PINCODES;
        const sellers = Array.isArray(data.config.our_seller_names)
          ? data.config.our_seller_names
          : ['ARK Traders', 'eHomeKart'];
        setConfig({ ...data.config, pincodes: pins, our_seller_names: sellers });
        setEditPins(pins.map((p: PincodeConfig) => ({ label: p.label, pin: p.pin })));
        setEditSellers(sellers.join(', '));
      }
      const snapList = Array.isArray(data.snapshots) ? data.snapshots : [];
      setSnapshots(snapList);
      setLatestRun(data.latest_run || null);
      setActiveJob(data.active_job || null);
      const heroSup = Number(
        data.hero_suppressed_count ??
          snapList.filter((s: AsinHealthSnapshot) => s.is_hero && isSuppressedLike(s.status)).length
      );
      onHeroSuppressedCountChange?.(heroSup);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Network error loading ASIN Health');
    } finally {
      setLoading(false);
    }
  }, [isDemoMode, session?.access_token, onHeroSuppressedCountChange]);

  useEffect(() => {
    loadData();
    const timer = window.setInterval(loadData, 45000);
    return () => window.clearInterval(timer);
  }, [loadData]);

  const handleSaveConfig = async () => {
    if (!session?.access_token) return;
    for (let i = 0; i < 3; i++) {
      if (!/^\d{6}$/.test(String(editPins[i]?.pin || '').trim())) {
        setErrorMsg(`Pin ${i + 1} must be a valid 6-digit pincode.`);
        return;
      }
    }
    setSavingConfig(true);
    setErrorMsg(null);
    setNoticeMsg(null);
    try {
      const resp = await fetch('/api/asin-health', {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${session.access_token}`,
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({
          action: 'save_config',
          pincodes: editPins.map((p) => ({ label: p.label.trim(), pin: p.pin.trim() })),
          our_seller_names: editSellers
            .split(',')
            .map((s) => s.trim())
            .filter(Boolean),
        }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        setErrorMsg(data?.error || 'Failed to save configuration.');
        return;
      }
      if (data.config) {
        setConfig(data.config);
      }
      setNoticeMsg('Saved 3-pincode config and seller names. Next scan will use these values.');
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Failed saving config');
    } finally {
      setSavingConfig(false);
    }
  };

  const handleTriggerScan = async (scanType: 'hero' | 'full') => {
    if (!session?.access_token) return;
    setTriggeringType(scanType);
    setErrorMsg(null);
    setNoticeMsg(null);
    try {
      const resp = await fetch('/api/asin-health', {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${session.access_token}`,
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({ action: 'trigger_scan', scan_type: scanType }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        setErrorMsg(data?.error || 'Could not queue scan.');
        if (data?.active_job) setActiveJob(data.active_job);
        return;
      }
      setActiveJob(data.job || null);
      setNoticeMsg(
        data.message ||
          `Queued ${scanType === 'full' ? 'Scan All' : 'Scan Hero 100'} at lowest priority.`
      );
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Failed triggering scan');
    } finally {
      setTriggeringType(null);
    }
  };

  const kpis = useMemo(() => {
    let suppressed = 0;
    let heroSuppressed = 0;
    let lostBb = 0;
    let slowDelivery = 0;
    let lastScannedAt: string | null = latestRun?.finished_at || latestRun?.started_at || null;
    for (const s of snapshots) {
      if (isSuppressedLike(s.status)) {
        suppressed++;
        if (s.is_hero) heroSuppressed++;
      }
      if (s.buy_box_ours === false) lostBb++;
      if (isSlowDelivery(s)) slowDelivery++;
      if (s.scanned_at && (!lastScannedAt || s.scanned_at > lastScannedAt)) {
        lastScannedAt = s.scanned_at;
      }
    }
    return { suppressed, heroSuppressed, lostBb, slowDelivery, lastScannedAt };
  }, [snapshots, latestRun]);

  const filteredRows = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    const list = snapshots.filter((row) => {
      if (filterMode === 'hero' && !row.is_hero) return false;
      if (filterMode === 'suppressed' && !isSuppressedLike(row.status)) return false;
      if (filterMode === 'hero_suppressed' && !(row.is_hero && isSuppressedLike(row.status))) {
        return false;
      }
      if (filterMode === 'lost_bb' && row.buy_box_ours !== false) return false;
      if (filterMode === 'slow_delivery' && !isSlowDelivery(row)) return false;
      if (q) {
        const hay = `${row.asin} ${row.sku} ${row.title} ${row.buy_box_seller} ${row.suppression_reason}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    const dir = sortAsc ? 1 : -1;
    return [...list].sort((a, b) => {
      if (sortKey === 'hero_rank') {
        const ra = a.hero_rank ?? 999999;
        const rb = b.hero_rank ?? 999999;
        if (ra !== rb) return (ra - rb) * dir;
        return a.asin.localeCompare(b.asin) * dir;
      }
      if (sortKey === 'asin') return a.asin.localeCompare(b.asin) * dir;
      if (sortKey === 'status') return String(a.status).localeCompare(String(b.status)) * dir;
      if (sortKey === 'buy_box_price') {
        return ((a.buy_box_price ?? 9999999) - (b.buy_box_price ?? 9999999)) * dir;
      }
      if (sortKey === 'pin1') {
        return ((a.delivery_pin_1_days ?? 999) - (b.delivery_pin_1_days ?? 999)) * dir;
      }
      if (sortKey === 'pin2') {
        return ((a.delivery_pin_2_days ?? 999) - (b.delivery_pin_2_days ?? 999)) * dir;
      }
      return ((a.delivery_pin_3_days ?? 999) - (b.delivery_pin_3_days ?? 999)) * dir;
    });
  }, [snapshots, filterMode, searchQuery, sortKey, sortAsc]);

  const toggleSort = (key: SortKey) => {
    if (sortKey === key) setSortAsc((v) => !v);
    else {
      setSortKey(key);
      setSortAsc(true);
    }
  };

  if (isDemoMode) {
    return (
      <div
        className="rounded-xl border p-6 text-sm"
        style={{
          backgroundColor: 'var(--bg-card)',
          borderColor: 'var(--border-card)',
          color: 'var(--text-secondary)',
        }}
      >
        Sign in to live Supabase mode to view and scan Amazon.in ASIN Health, Buy Box, and 3-Pincode delivery data.
      </div>
    );
  }

  return (
    <div className="space-y-3">
      {/* Top Alert Banner ONLY when any Hero Top 100 ASIN is suppressed */}
      {kpis.heroSuppressed > 0 && (
        <div className="rounded-xl border border-rose-300 bg-rose-50 px-4 py-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-rose-800 text-sm font-semibold">
            <ShieldAlert className="w-5 h-5 shrink-0 text-rose-600" />
            <span>
              {kpis.heroSuppressed} Hero ASIN{kpis.heroSuppressed === 1 ? '' : 's'} Suppressed
            </span>
          </div>
          <button
            type="button"
            onClick={() => setFilterMode('hero_suppressed')}
            className="px-3 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-700 text-white text-xs font-semibold cursor-pointer transition-colors"
          >
            View Suppressed Hero ASINs
          </button>
        </div>
      )}

      {migrationRequired && (
        <div className="rounded-xl border border-amber-300 bg-amber-50 px-4 py-3 text-xs text-amber-900">
          Database tables missing. Run{' '}
          <code className="font-mono-num font-semibold">supabase/migrations/013_asin_health.sql</code>{' '}
          in Supabase SQL Editor to enable ASIN Health storage.
        </div>
      )}

      {errorMsg && !migrationRequired && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-2.5 text-xs text-rose-700 flex items-center justify-between gap-2">
          <span>{errorMsg}</span>
          <button
            type="button"
            onClick={() => setErrorMsg(null)}
            className="font-semibold underline cursor-pointer"
          >
            Dismiss
          </button>
        </div>
      )}

      {noticeMsg && (
        <div className="rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-xs text-emerald-800 flex items-center justify-between gap-2">
          <span>{noticeMsg}</span>
          <button
            type="button"
            onClick={() => setNoticeMsg(null)}
            className="font-semibold underline cursor-pointer"
          >
            Dismiss
          </button>
        </div>
      )}

      {/* Summary KPI Bar + Manual Scan Buttons */}
      <div className="grid grid-cols-2 lg:grid-cols-6 gap-2.5">
        <button
          type="button"
          onClick={() => setFilterMode('suppressed')}
          className="text-left rounded-xl border p-3 transition-colors cursor-pointer"
          style={{ backgroundColor: 'var(--bg-card)', borderColor: 'var(--border-card)' }}
        >
          <div className="text-[11px] font-medium" style={{ color: 'var(--text-muted)' }}>
            Suppressed
          </div>
          <div
            className={`text-xl font-bold font-mono-num mt-0.5 ${
              kpis.suppressed > 0 ? 'text-rose-600' : 'text-emerald-600'
            }`}
          >
            {kpis.suppressed}
          </div>
        </button>

        <button
          type="button"
          onClick={() => setFilterMode('lost_bb')}
          className="text-left rounded-xl border p-3 transition-colors cursor-pointer"
          style={{ backgroundColor: 'var(--bg-card)', borderColor: 'var(--border-card)' }}
        >
          <div className="text-[11px] font-medium" style={{ color: 'var(--text-muted)' }}>
            Lost Buy Box
          </div>
          <div
            className={`text-xl font-bold font-mono-num mt-0.5 ${
              kpis.lostBb > 0 ? 'text-amber-700' : 'text-emerald-600'
            }`}
          >
            {kpis.lostBb}
          </div>
        </button>

        <button
          type="button"
          onClick={() => setFilterMode('slow_delivery')}
          className="text-left rounded-xl border p-3 transition-colors cursor-pointer"
          style={{ backgroundColor: 'var(--bg-card)', borderColor: 'var(--border-card)' }}
        >
          <div className="text-[11px] font-medium" style={{ color: 'var(--text-muted)' }}>
            Slow Delivery (&gt;4d)
          </div>
          <div
            className={`text-xl font-bold font-mono-num mt-0.5 ${
              kpis.slowDelivery > 0 ? 'text-orange-600' : 'text-emerald-600'
            }`}
          >
            {kpis.slowDelivery}
          </div>
        </button>

        <div
          className="rounded-xl border p-3"
          style={{ backgroundColor: 'var(--bg-card)', borderColor: 'var(--border-card)' }}
        >
          <div className="text-[11px] font-medium" style={{ color: 'var(--text-muted)' }}>
            Last Scan
          </div>
          <div
            className="text-sm font-semibold font-mono-num mt-1"
            style={{ color: 'var(--text-primary)' }}
          >
            {kpis.lastScannedAt ? formatRelativeTime(kpis.lastScannedAt) : 'Never'}
          </div>
          <div className="text-[10px] mt-0.5" style={{ color: 'var(--text-muted)' }}>
            {snapshots.length} ASINs tracked
          </div>
        </div>

        <div
          className="col-span-2 rounded-xl border p-3 flex flex-wrap items-center justify-between gap-2"
          style={{ backgroundColor: 'var(--bg-card)', borderColor: 'var(--border-card)' }}
        >
          <div className="text-[11px]" style={{ color: 'var(--text-secondary)' }}>
            <div className="font-semibold" style={{ color: 'var(--text-primary)' }}>
              Amazon.in Scan Queue
            </div>
            <div className="text-[10px]" style={{ color: 'var(--text-muted)' }}>
              {activeJob
                ? `Job #${activeJob.id} (${activeJob.params?.scan_type || 'hero'}) ${activeJob.status}`
                : 'Hero alt-days 06:00 IST • All Sun 04:00 IST'}
            </div>
          </div>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              disabled={Boolean(activeJob) || triggeringType !== null}
              onClick={() => handleTriggerScan('hero')}
              className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white text-[11px] font-semibold cursor-pointer disabled:opacity-50"
            >
              <Sparkles className="w-3 h-3" />
              <span>{triggeringType === 'hero' ? 'Queuing...' : 'Scan Hero 100'}</span>
            </button>
            <button
              type="button"
              disabled={Boolean(activeJob) || triggeringType !== null}
              onClick={() => handleTriggerScan('full')}
              className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border text-[11px] font-semibold cursor-pointer disabled:opacity-50"
              style={{
                backgroundColor: 'var(--bg-subtle)',
                borderColor: 'var(--border-card)',
                color: 'var(--text-primary)',
              }}
            >
              <Truck className="w-3 h-3" />
              <span>{triggeringType === 'full' ? 'Queuing...' : 'Scan All'}</span>
            </button>
            <button
              type="button"
              onClick={loadData}
              disabled={loading}
              title="Refresh snapshots"
              className="p-1.5 rounded-lg border cursor-pointer disabled:opacity-50"
              style={{
                backgroundColor: 'var(--bg-subtle)',
                borderColor: 'var(--border-card)',
                color: 'var(--text-secondary)',
              }}
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            </button>
          </div>
        </div>
      </div>

      {/* Editable 3-Pincode & Seller Names Bar */}
      <div
        className="rounded-xl border p-3 flex flex-wrap items-end gap-2.5"
        style={{ backgroundColor: 'var(--bg-card)', borderColor: 'var(--border-card)' }}
      >
        <div className="flex items-center gap-1 text-xs font-semibold mr-1 self-center" style={{ color: 'var(--text-secondary)' }}>
          <MapPin className="w-3.5 h-3.5" style={{ color: 'var(--accent)' }} />
          <span>Delivery Pincodes</span>
        </div>

        {editPins.map((pinObj, idx) => (
          <div key={idx} className="flex items-center gap-1">
            <input
              type="text"
              value={pinObj.label}
              onChange={(e) =>
                setEditPins((prev) =>
                  prev.map((p, i) => (i === idx ? { ...p, label: e.target.value } : p))
                )
              }
              placeholder={`City ${idx + 1}`}
              aria-label={`Pin ${idx + 1} label`}
              className="w-24 rounded-lg border px-2 py-1 text-xs"
              style={{
                backgroundColor: 'var(--bg-subtle)',
                borderColor: 'var(--border-card)',
                color: 'var(--text-primary)',
              }}
            />
            <input
              type="text"
              value={pinObj.pin}
              maxLength={6}
              onChange={(e) =>
                setEditPins((prev) =>
                  prev.map((p, i) =>
                    i === idx ? { ...p, pin: e.target.value.replace(/\D/g, '').slice(0, 6) } : p
                  )
                )
              }
              placeholder="110008"
              aria-label={`Pin ${idx + 1} code`}
              className="w-20 rounded-lg border px-2 py-1 text-xs font-mono-num"
              style={{
                backgroundColor: 'var(--bg-subtle)',
                borderColor: 'var(--border-card)',
                color: 'var(--text-primary)',
              }}
            />
          </div>
        ))}

        <div className="flex-1 min-w-[180px]">
          <label
            className="block text-[10px] font-medium mb-0.5"
            style={{ color: 'var(--text-muted)' }}
          >
            Our Seller Names (comma-separated)
          </label>
          <input
            type="text"
            value={editSellers}
            onChange={(e) => setEditSellers(e.target.value)}
            placeholder="ARK Traders, eHomeKart"
            className="w-full rounded-lg border px-2 py-1 text-xs"
            style={{
              backgroundColor: 'var(--bg-subtle)',
              borderColor: 'var(--border-card)',
              color: 'var(--text-primary)',
            }}
          />
        </div>

        <button
          type="button"
          onClick={handleSaveConfig}
          disabled={savingConfig}
          className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white text-xs font-semibold cursor-pointer disabled:opacity-50"
        >
          <Save className="w-3.5 h-3.5" />
          <span>{savingConfig ? 'Saving...' : 'Save'}</span>
        </button>
      </div>

      {/* Filters & Search */}
      <div
        className="rounded-xl border overflow-hidden"
        style={{ backgroundColor: 'var(--bg-card)', borderColor: 'var(--border-card)' }}
      >
        <div
          className="p-3 border-b flex flex-wrap items-center justify-between gap-2"
          style={{ borderColor: 'var(--border-card)' }}
        >
          <div className="flex flex-wrap items-center gap-1.5">
            {(
              [
                ['all', `All (${snapshots.length})`],
                ['hero', `Hero Top ${config.hero_count}`],
                ['suppressed', `Suppressed (${kpis.suppressed})`],
                ['lost_bb', `Lost Buy Box (${kpis.lostBb})`],
                ['slow_delivery', `Slow Delivery (${kpis.slowDelivery})`],
              ] as Array<[FilterMode, string]>
            ).map(([mode, label]) => (
              <button
                key={mode}
                type="button"
                onClick={() => setFilterMode(mode)}
                className={`px-2.5 py-1 rounded-full text-xs font-medium border cursor-pointer transition-colors ${
                  filterMode === mode
                    ? 'bg-blue-50 text-blue-700 border-blue-300'
                    : ''
                }`}
                style={
                  filterMode === mode
                    ? undefined
                    : {
                        backgroundColor: 'var(--bg-subtle)',
                        borderColor: 'var(--border-card)',
                        color: 'var(--text-secondary)',
                      }
                }
              >
                {label}
              </button>
            ))}
            {filterMode === 'hero_suppressed' && (
              <button
                type="button"
                onClick={() => setFilterMode('all')}
                className="px-2.5 py-1 rounded-full text-xs font-medium border bg-rose-50 text-rose-700 border-rose-300 cursor-pointer"
              >
                Hero Suppressed ({kpis.heroSuppressed}) ×
              </button>
            )}
          </div>

          <div className="relative w-full sm:w-64">
            <Search
              className="w-3.5 h-3.5 absolute left-2.5 top-1/2 -translate-y-1/2"
              style={{ color: 'var(--text-muted)' }}
            />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search ASIN, SKU, Seller..."
              className="w-full rounded-lg border pl-8 pr-2.5 py-1 text-xs"
              style={{
                backgroundColor: 'var(--bg-subtle)',
                borderColor: 'var(--border-card)',
                color: 'var(--text-primary)',
              }}
            />
          </div>
        </div>

        {/* Table */}
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead>
              <tr
                className="border-b text-left"
                style={{
                  backgroundColor: 'var(--bg-subtle)',
                  borderColor: 'var(--border-card)',
                  color: 'var(--text-secondary)',
                }}
              >
                <th className="px-3 py-2 font-semibold">
                  <button
                    type="button"
                    onClick={() => toggleSort('hero_rank')}
                    className="inline-flex items-center gap-1 cursor-pointer"
                  >
                    <span>ASIN / SKU</span>
                    <ArrowUpDown className="w-3 h-3" />
                  </button>
                </th>
                <th className="px-3 py-2 font-semibold">
                  <button
                    type="button"
                    onClick={() => toggleSort('status')}
                    className="inline-flex items-center gap-1 cursor-pointer"
                  >
                    <span>Status</span>
                    <ArrowUpDown className="w-3 h-3" />
                  </button>
                </th>
                <th className="px-3 py-2 font-semibold">
                  <button
                    type="button"
                    onClick={() => toggleSort('buy_box_price')}
                    className="inline-flex items-center gap-1 cursor-pointer"
                  >
                    <span>Buy Box</span>
                    <ArrowUpDown className="w-3 h-3" />
                  </button>
                </th>
                <th className="px-3 py-2 font-semibold">
                  <button
                    type="button"
                    onClick={() => toggleSort('pin1')}
                    className="inline-flex items-center gap-1 cursor-pointer"
                  >
                    <span>
                      {config.pincodes[0]?.label || 'Pin 1'} ({config.pincodes[0]?.pin || '—'})
                    </span>
                    <ArrowUpDown className="w-3 h-3" />
                  </button>
                </th>
                <th className="px-3 py-2 font-semibold">
                  <button
                    type="button"
                    onClick={() => toggleSort('pin2')}
                    className="inline-flex items-center gap-1 cursor-pointer"
                  >
                    <span>
                      {config.pincodes[1]?.label || 'Pin 2'} ({config.pincodes[1]?.pin || '—'})
                    </span>
                    <ArrowUpDown className="w-3 h-3" />
                  </button>
                </th>
                <th className="px-3 py-2 font-semibold">
                  <button
                    type="button"
                    onClick={() => toggleSort('pin3')}
                    className="inline-flex items-center gap-1 cursor-pointer"
                  >
                    <span>
                      {config.pincodes[2]?.label || 'Pin 3'} ({config.pincodes[2]?.pin || '—'})
                    </span>
                    <ArrowUpDown className="w-3 h-3" />
                  </button>
                </th>
              </tr>
            </thead>
            <tbody className="divide-y" style={{ borderColor: 'var(--border-card)' }}>
              {filteredRows.length === 0 ? (
                <tr>
                  <td
                    colSpan={6}
                    className="px-4 py-8 text-center text-xs"
                    style={{ color: 'var(--text-muted)' }}
                  >
                    {loading
                      ? 'Loading ASIN health snapshots...'
                      : snapshots.length === 0
                      ? 'No ASIN health snapshots yet. Click "Scan Hero 100" to queue the first scan.'
                      : 'No ASINs match the current filter.'}
                  </td>
                </tr>
              ) : (
                filteredRows.map((row) => (
                  <tr
                    key={row.asin}
                    className="hover:bg-slate-50/70 transition-colors"
                    style={{ borderColor: 'var(--border-card)' }}
                  >
                    <td className="px-3 py-2 align-top">
                      <div className="flex items-center gap-1.5 flex-wrap">
                        <a
                          href={`https://www.amazon.in/dp/${row.asin}`}
                          target="_blank"
                          rel="noreferrer"
                          className="font-mono-num font-semibold text-blue-600 hover:underline inline-flex items-center gap-0.5"
                        >
                          {row.asin}
                          <ExternalLink className="w-2.5 h-2.5" />
                        </a>
                        {row.is_hero && (
                          <span className="px-1.5 py-0.2 rounded bg-amber-100 text-amber-800 border border-amber-200 text-[9px] font-bold">
                            Hero{row.hero_rank ? ` #${row.hero_rank}` : ''}
                          </span>
                        )}
                      </div>
                      <div
                        className="text-[11px] font-mono-num mt-0.5"
                        style={{ color: 'var(--text-secondary)' }}
                      >
                        {row.sku || '—'}
                      </div>
                      {row.title && (
                        <div
                          className="text-[10px] truncate max-w-[260px]"
                          style={{ color: 'var(--text-muted)' }}
                          title={row.title}
                        >
                          {row.title}
                        </div>
                      )}
                    </td>

                    <td className="px-3 py-2 align-top">
                      <span
                        className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full border text-[10px] font-semibold capitalize ${statusBadgeCls(
                          row.status
                        )}`}
                      >
                        {isSuppressedLike(row.status) && <AlertTriangle className="w-2.5 h-2.5" />}
                        {row.status.replace(/_/g, ' ')}
                      </span>
                      {row.suppression_reason && (
                        <div
                          className="text-[10px] mt-0.5 max-w-[160px] truncate text-rose-600"
                          title={row.suppression_reason}
                        >
                          {row.suppression_reason}
                        </div>
                      )}
                    </td>

                    <td className="px-3 py-2 align-top">
                      <div
                        className="font-mono-num font-semibold"
                        style={{ color: 'var(--text-primary)' }}
                      >
                        {formatInr(row.buy_box_price)}
                      </div>
                      <div className="flex items-center gap-1 mt-0.5 flex-wrap">
                        <span
                          className="text-[10px] truncate max-w-[140px]"
                          style={{ color: 'var(--text-secondary)' }}
                          title={row.buy_box_seller || 'Unknown'}
                        >
                          {row.buy_box_seller || '—'}
                        </span>
                        {row.buy_box_ours === true && (
                          <span className="px-1.5 py-0.2 rounded bg-emerald-50 text-emerald-700 border border-emerald-200 text-[9px] font-semibold">
                            Ours
                          </span>
                        )}
                        {row.buy_box_ours === false && (
                          <span className="px-1.5 py-0.2 rounded bg-rose-50 text-rose-700 border border-rose-200 text-[9px] font-semibold">
                            Other
                          </span>
                        )}
                      </div>
                    </td>

                    {[
                      [row.delivery_pin_1_days, row.delivery_pin_1_text],
                      [row.delivery_pin_2_days, row.delivery_pin_2_text],
                      [row.delivery_pin_3_days, row.delivery_pin_3_text],
                    ].map(([dDays, dText], idx) => (
                      <td key={idx} className="px-3 py-2 align-top">
                        <span
                          className={`inline-flex px-2 py-0.5 rounded-full border font-mono-num text-[10px] font-semibold ${deliveryBadgeCls(
                            dDays as number | null
                          )}`}
                        >
                          {typeof dDays === 'number' ? `${dDays}d` : '—'}
                        </span>
                        {dText && (
                          <div
                            className="text-[10px] mt-0.5 max-w-[130px] truncate"
                            style={{ color: 'var(--text-muted)' }}
                            title={String(dText)}
                          >
                            {String(dText)}
                          </div>
                        )}
                      </td>
                    ))}
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
};
