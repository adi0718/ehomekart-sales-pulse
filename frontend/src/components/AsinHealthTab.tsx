import React, { useCallback, useEffect, useMemo, useState } from 'react';
import type { Session } from '@supabase/supabase-js';
import {
  AlertTriangle,
  ArrowUpDown,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  ExternalLink,
  MapPin,
  RefreshCw,
  Save,
  Search,
  Settings2,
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
  prev_price?: number | null;
  price_delta?: number | null;
  avg_30d_price?: number | null;
  prev_pin_1_days?: number | null;
  prev_pin_2_days?: number | null;
  prev_pin_3_days?: number | null;
  pin_1_delta?: number | null;
  pin_2_delta?: number | null;
  pin_3_delta?: number | null;
  wasting_ads?: boolean;
  wasting_ads_reason?: string;
}

interface KpiDeltas {
  suppressed: number | null;
  lost_bb: number | null;
  slow_delivery: number | null;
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

type FilterMode = 'all' | 'hero' | 'suppressed' | 'hero_suppressed' | 'lost_bb' | 'slow_delivery' | 'ads_at_risk';
type SortKey = 'hero_rank' | 'sku' | 'status' | 'buy_box_price' | 'pin1' | 'pin2' | 'pin3';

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

function toneStyle(tone: 'success' | 'warning' | 'danger' | 'accent' | 'muted'): React.CSSProperties {
  if (tone === 'success') {
    return {
      backgroundColor: 'var(--success-soft, rgba(16, 185, 129, 0.16))',
      color: 'var(--success, #34d399)',
      borderColor: 'color-mix(in srgb, var(--success, #34d399) 38%, transparent)',
    };
  }
  if (tone === 'warning') {
    return {
      backgroundColor: 'var(--warning-soft, rgba(245, 158, 11, 0.18))',
      color: 'var(--warning, #fbbf24)',
      borderColor: 'color-mix(in srgb, var(--warning, #fbbf24) 38%, transparent)',
    };
  }
  if (tone === 'danger') {
    return {
      backgroundColor: 'var(--danger-soft, rgba(244, 63, 94, 0.16))',
      color: 'var(--danger, #fb7185)',
      borderColor: 'color-mix(in srgb, var(--danger, #fb7185) 38%, transparent)',
    };
  }
  if (tone === 'accent') {
    return {
      backgroundColor: 'var(--accent-soft, rgba(245, 158, 11, 0.16))',
      color: 'var(--accent-text, var(--accent, #fbbf24))',
      borderColor: 'color-mix(in srgb, var(--accent, #fbbf24) 38%, transparent)',
    };
  }
  return {
    backgroundColor: 'var(--bg-subtle, rgba(148, 163, 184, 0.12))',
    color: 'var(--text-muted, #94a3b8)',
    borderColor: 'var(--border-card, rgba(148, 163, 184, 0.28))',
  };
}

function deliveryChipTone(days: number | null): 'success' | 'warning' | 'danger' | 'muted' {
  if (days === null || days === undefined || Number.isNaN(days)) return 'muted';
  if (days <= 3) return 'success';
  if (days <= 5) return 'warning';
  return 'danger';
}

function statusPillTone(status: string): 'success' | 'warning' | 'danger' | 'muted' {
  const s = String(status || '').toLowerCase();
  if (s === 'active') return 'success';
  if (s === 'suppressed') return 'danger';
  if (s === 'inactive' || s === 'out_of_stock') return 'warning';
  return 'muted';
}

function deliveryChipCls(days: number | null): string {
  if (days === null || days === undefined || Number.isNaN(days)) {
    return 'bg-subtle text-fg-muted border-line';
  }
  if (days <= 3) return 'bg-success-soft text-success border-success/35';
  if (days <= 5) return 'bg-warning-soft text-warning border-warning/35';
  return 'bg-danger-soft text-danger border-danger/35';
}

function statusPillCls(status: string): string {
  const s = String(status || '').toLowerCase();
  if (s === 'active') return 'bg-success-soft text-success border-success/35';
  if (s === 'suppressed') return 'bg-danger-soft text-danger border-danger/35';
  if (s === 'inactive') return 'bg-warning-soft text-warning border-warning/35';
  if (s === 'out_of_stock') return 'bg-accent-soft text-accent-text border-accent/35';
  return 'bg-subtle text-fg-2 border-line';
}

function formatInr(val: number | null | undefined): string {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return '—';
  return `₹${Number(val).toLocaleString('en-IN', { maximumFractionDigits: 0 })}`;
}

function formatCompactInr(val: number): string {
  if (val >= 100000) return `₹${(val / 100000).toFixed(1)}L`;
  if (val >= 1000) return `₹${(val / 1000).toFixed(1)}k`;
  return `₹${Math.round(val).toLocaleString('en-IN')}`;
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
  const [editorOpen, setEditorOpen] = useState(false);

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
  const [expandedAsin, setExpandedAsin] = useState<string | null>(null);
  const [kpiDeltas, setKpiDeltas] = useState<KpiDeltas>({
    suppressed: null,
    lost_bb: null,
    slow_delivery: null,
  });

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
      if (data.kpi_deltas && typeof data.kpi_deltas === 'object') {
        setKpiDeltas({
          suppressed: typeof data.kpi_deltas.suppressed === 'number' ? data.kpi_deltas.suppressed : null,
          lost_bb: typeof data.kpi_deltas.lost_bb === 'number' ? data.kpi_deltas.lost_bb : null,
          slow_delivery: typeof data.kpi_deltas.slow_delivery === 'number' ? data.kpi_deltas.slow_delivery : null,
        });
      }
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
    const intervalMs = activeJob ? 45000 : 120000;
    const timer = window.setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return;
      loadData();
    }, intervalMs);
    return () => window.clearInterval(timer);
  }, [loadData, activeJob]);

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
      setEditorOpen(false);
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
    let lostBbPriceExposure = 0;
    let slowDelivery = 0;
    let lastScannedAt: string | null = latestRun?.finished_at || latestRun?.started_at || null;
    const heroReasons = new Map<string, number>();

    let priceSum = 0;
    let priceCount = 0;
    let adsAtRisk = 0;

    for (const s of snapshots) {
      if (s.wasting_ads) adsAtRisk++;
      if (typeof s.buy_box_price === 'number' && !Number.isNaN(s.buy_box_price) && s.buy_box_price > 0) {
        priceSum += s.buy_box_price;
        priceCount++;
      }
      if (isSuppressedLike(s.status)) {
        suppressed++;
        if (s.is_hero) {
          heroSuppressed++;
          const reason = String(s.suppression_reason || '').trim() || 'Reason unspecified';
          heroReasons.set(reason, (heroReasons.get(reason) || 0) + 1);
        }
      }
      if (s.buy_box_ours === false) {
        lostBb++;
        if (typeof s.buy_box_price === 'number' && !Number.isNaN(s.buy_box_price)) {
          lostBbPriceExposure += s.buy_box_price;
        }
      }
      if (isSlowDelivery(s)) slowDelivery++;
      if (s.scanned_at && (!lastScannedAt || s.scanned_at > lastScannedAt)) {
        lastScannedAt = s.scanned_at;
      }
    }

    const avgBuyBoxPrice = priceCount > 0 ? priceSum / priceCount : null;
    const heroReasonTags = Array.from(heroReasons.entries())
      .sort((a, b) => b[1] - a[1])
      .slice(0, 5);

    return {
      suppressed,
      heroSuppressed,
      heroReasonTags,
      lostBb,
      lostBbPriceExposure,
      avgBuyBoxPrice,
      slowDelivery,
      adsAtRisk,
      lastScannedAt,
    };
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
      if (filterMode === 'ads_at_risk' && !row.wasting_ads) return false;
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
      if (sortKey === 'sku') return String(a.sku || a.asin).localeCompare(String(b.sku || b.asin)) * dir;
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
    <div className="space-y-2.5">
      {/* Executive Hero Alert Strip (ONLY when Hero Top 100 ASINs are suppressed) */}
      {kpis.heroSuppressed > 0 && (
        <div className="rounded-xl border border-danger/45 bg-danger-soft px-4 py-2.5 flex flex-wrap items-center justify-between gap-2.5">
          <div className="flex flex-wrap items-center gap-2 min-w-0">
            <div className="flex items-center gap-2 text-danger text-sm font-bold shrink-0">
              <ShieldAlert className="w-4 h-4 shrink-0 text-danger" />
              <span>
                {kpis.heroSuppressed} Hero ASIN{kpis.heroSuppressed === 1 ? '' : 's'} Suppressed
              </span>
            </div>
            <div className="flex flex-wrap items-center gap-1">
              {kpis.heroReasonTags.map(([reason, count]) => (
                <button
                  key={reason}
                  type="button"
                  onClick={() => {
                    setFilterMode('hero_suppressed');
                    if (reason !== 'Reason unspecified') setSearchQuery(reason);
                  }}
                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full border border-danger/35 bg-card text-danger text-[11px] font-semibold cursor-pointer hover:opacity-85 transition-opacity"
                  title={`Filter Hero suppressed by: ${reason}`}
                >
                  <span className="max-w-[160px] truncate">{reason}</span>
                  <span className="font-mono-num opacity-80">({count})</span>
                </button>
              ))}
            </div>
          </div>
          <button
            type="button"
            onClick={() => {
              setFilterMode('hero_suppressed');
              setSearchQuery('');
            }}
            className="px-3 py-1.5 rounded-lg bg-danger hover:bg-danger/90 text-on-accent text-xs font-semibold cursor-pointer transition-colors shrink-0"
          >
            Isolate Hero Alerts
          </button>
        </div>
      )}

      {migrationRequired && (
        <div className="rounded-xl border border-warning/45 bg-warning-soft px-4 py-2.5 text-xs text-warning">
          Database tables missing. Run{' '}
          <code className="font-mono-num font-semibold">supabase/migrations/013_asin_health.sql</code>{' '}
          in Supabase SQL Editor to enable ASIN Health storage.
        </div>
      )}

      {errorMsg && !migrationRequired && (
        <div className="rounded-xl border border-danger/35 bg-danger-soft px-4 py-2 text-xs text-danger flex items-center justify-between gap-2">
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
        <div className="rounded-xl border border-success/35 bg-success-soft px-4 py-2 text-xs text-success flex items-center justify-between gap-2">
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

      {/* Command Center KPI Strip + Scan Controls */}
      <div className="grid grid-cols-2 lg:grid-cols-6 gap-2">
        <button
          type="button"
          onClick={() => setFilterMode('suppressed')}
          className="text-left rounded-xl border px-3 py-2.5 transition-colors cursor-pointer"
          style={{ backgroundColor: 'var(--bg-card)', borderColor: 'var(--border-card)' }}
        >
          <div className="text-[11px] uppercase tracking-wide font-semibold" style={{ color: 'var(--text-muted)' }}>
            Suppressed
          </div>
          <div className="flex flex-wrap items-center gap-1.5 mt-0.5">
            <span
              className="text-xl font-bold font-mono-num"
              style={{ color: kpis.suppressed > 0 ? 'var(--danger, #fb7185)' : 'var(--success, #34d399)' }}
            >
              {kpis.suppressed}
            </span>
            <span className="text-[11px] font-mono-num whitespace-nowrap" style={{ color: 'var(--text-muted)' }}>
              ({kpis.heroSuppressed} hero)
            </span>
            {kpiDeltas.suppressed !== null && kpiDeltas.suppressed !== 0 && (
              <span
                className="text-[10px] font-mono-num font-semibold px-1.5 py-0.5 rounded border whitespace-nowrap shrink-0"
                style={toneStyle(kpiDeltas.suppressed > 0 ? 'danger' : 'success')}
              >
                {kpiDeltas.suppressed > 0 ? `+${kpiDeltas.suppressed}` : kpiDeltas.suppressed} vs prev
              </span>
            )}
          </div>
        </button>

        <button
          type="button"
          onClick={() => setFilterMode('lost_bb')}
          className="text-left rounded-xl border px-3 py-2.5 transition-colors cursor-pointer"
          style={{ backgroundColor: 'var(--bg-card)', borderColor: 'var(--border-card)' }}
        >
          <div className="text-[11px] uppercase tracking-wide font-semibold" style={{ color: 'var(--text-muted)' }}>
            Lost Buy Box
          </div>
          <div className="flex flex-wrap items-center gap-1.5 mt-0.5">
            <span
              className="text-xl font-bold font-mono-num shrink-0"
              style={{ color: kpis.lostBb > 0 ? 'var(--warning, #fbbf24)' : 'var(--success, #34d399)' }}
            >
              {kpis.lostBb}
            </span>
            {kpiDeltas.lost_bb !== null && kpiDeltas.lost_bb !== 0 && (
              <span
                className="text-[10px] font-mono-num font-semibold px-1.5 py-0.5 rounded border whitespace-nowrap shrink-0"
                style={toneStyle(kpiDeltas.lost_bb > 0 ? 'danger' : 'success')}
              >
                {kpiDeltas.lost_bb > 0 ? `+${kpiDeltas.lost_bb}` : kpiDeltas.lost_bb} vs prev
              </span>
            )}
            {kpis.lostBbPriceExposure > 0 && (
              <span
                className="text-[10px] font-mono-num font-semibold px-1.5 py-0.5 rounded border whitespace-nowrap shrink-0"
                style={toneStyle('danger')}
                title={`Sum of Buy Box unit prices across ${kpis.lostBb} Lost Buy Box listing(s)`}
              >
                {formatCompactInr(kpis.lostBbPriceExposure)} at risk
              </span>
            )}
          </div>
        </button>

        <button
          type="button"
          onClick={() => setFilterMode('slow_delivery')}
          className="text-left rounded-xl border px-3 py-2.5 transition-colors cursor-pointer"
          style={{ backgroundColor: 'var(--bg-card)', borderColor: 'var(--border-card)' }}
        >
          <div className="text-[11px] uppercase tracking-wide font-semibold" style={{ color: 'var(--text-muted)' }}>
            Slow Delivery (&gt;4d)
          </div>
          <div className="flex flex-wrap items-center gap-1.5 mt-0.5">
            <span
              className="text-xl font-bold font-mono-num"
              style={{ color: kpis.slowDelivery > 0 ? 'var(--warning, #fbbf24)' : 'var(--success, #34d399)' }}
            >
              {kpis.slowDelivery}
            </span>
            <span className="text-[11px] whitespace-nowrap" style={{ color: 'var(--text-muted)' }}>
              across 3 pins
            </span>
            {kpiDeltas.slow_delivery !== null && kpiDeltas.slow_delivery !== 0 && (
              <span
                className="text-[10px] font-mono-num font-semibold px-1.5 py-0.5 rounded border whitespace-nowrap shrink-0"
                style={toneStyle(kpiDeltas.slow_delivery > 0 ? 'warning' : 'success')}
              >
                {kpiDeltas.slow_delivery > 0 ? `+${kpiDeltas.slow_delivery}` : kpiDeltas.slow_delivery} vs prev
              </span>
            )}
          </div>
        </button>

        <div
          className="rounded-xl border px-3 py-2.5"
          style={{ backgroundColor: 'var(--bg-card)', borderColor: 'var(--border-card)' }}
        >
          <div className="text-[11px] uppercase tracking-wide font-semibold" style={{ color: 'var(--text-muted)' }}>
            Last Scan
          </div>
          <div
            className="text-sm font-bold font-mono-num mt-1"
            style={{ color: 'var(--text-primary)' }}
          >
            {kpis.lastScannedAt ? formatRelativeTime(kpis.lastScannedAt) : 'Never'}
          </div>
          <div className="text-[11px] font-mono-num" style={{ color: 'var(--text-muted)' }}>
            {snapshots.length} ASINs tracked
          </div>
        </div>

        <div
          className="col-span-2 rounded-xl border px-3 py-2 flex flex-wrap items-center justify-between gap-2"
          style={{ backgroundColor: 'var(--bg-card)', borderColor: 'var(--border-card)' }}
        >
          <div className="min-w-0">
            <div className="text-[11px] font-semibold" style={{ color: 'var(--text-primary)' }}>
              Amazon.in Scan Queue
            </div>
            <div className="text-[11px] truncate" style={{ color: 'var(--text-muted)' }}>
              {activeJob
                ? `Job #${activeJob.id} (${activeJob.params?.scan_type || 'hero'}) ${activeJob.status}`
                : (() => {
                    const istNow = new Date(Date.now() + 5.5 * 3600 * 1000);
                    const nextDt = new Date(istNow.getTime());
                    if (istNow.getUTCHours() >= 2) nextDt.setUTCDate(nextDt.getUTCDate() + 1);
                    const wd = nextDt.getUTCDay(); // 0=Sun,1=Mon..6=Sat
                    const nextLbl =
                      wd === 0 ? 'Sun Full (Pin 1)' : wd === 1 || wd === 3 || wd === 5 ? 'Hero 1–50' : 'Hero 51–100';
                    return `02:00 IST: M/W/F 1–50 • T/T/S 51–100 • Sun Full • Next: ${nextLbl}`;
                  })()}
            </div>
          </div>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              disabled={Boolean(activeJob) || triggeringType !== null}
              onClick={() => handleTriggerScan('hero')}
              className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-accent hover:bg-accent/90 text-on-accent text-[11px] font-semibold cursor-pointer disabled:opacity-50"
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

      {/* Collapsible Pins & Sellers Bar (keeps table dominant on first paint) */}
      <div
        className="rounded-xl border overflow-hidden"
        style={{ backgroundColor: 'var(--bg-card)', borderColor: 'var(--border-card)' }}
      >
        <button
          type="button"
          onClick={() => setEditorOpen((v) => !v)}
          className="w-full px-3 py-2 flex flex-wrap items-center justify-between gap-2 text-left cursor-pointer hover:bg-subtle/70 transition-colors"
        >
          <div className="flex flex-wrap items-center gap-2 text-[11px]" style={{ color: 'var(--text-secondary)' }}>
            <span className="inline-flex items-center gap-1 font-semibold" style={{ color: 'var(--text-primary)' }}>
              <MapPin className="w-3.5 h-3.5" style={{ color: 'var(--accent)' }} />
              <span>Pins &amp; Sellers</span>
            </span>
            <div className="flex flex-wrap items-center gap-1">
              {config.pincodes.map((p, i) => (
                <span
                  key={i}
                  className="px-2 py-0.5 rounded-full border font-mono-num text-[11px]"
                  style={{
                    backgroundColor: 'var(--bg-subtle)',
                    borderColor: 'var(--border-card)',
                    color: 'var(--text-secondary)',
                  }}
                >
                  {p.label} {p.pin}
                </span>
              ))}
              <span
                className="px-2 py-0.5 rounded-full border text-[11px]"
                style={{
                  backgroundColor: 'var(--accent-soft)',
                  borderColor: 'var(--border-card)',
                  color: 'var(--text-primary)',
                }}
              >
                {config.our_seller_names.length} seller{config.our_seller_names.length === 1 ? '' : 's'}
              </span>
            </div>
          </div>
          <span
            className="inline-flex items-center gap-1 text-[11px] font-semibold"
            style={{ color: 'var(--accent)' }}
          >
            <Settings2 className="w-3 h-3" />
            <span>{editorOpen ? 'Hide' : 'Edit'}</span>
            {editorOpen ? <ChevronUp className="w-3.5 h-3.5" /> : <ChevronDown className="w-3.5 h-3.5" />}
          </span>
        </button>

        {editorOpen && (
          <div
            className="px-3 py-2.5 border-t flex flex-wrap items-end gap-2.5"
            style={{ borderColor: 'var(--border-card)', backgroundColor: 'var(--bg-subtle)' }}
          >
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
                    backgroundColor: 'var(--bg-card)',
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
                    backgroundColor: 'var(--bg-card)',
                    borderColor: 'var(--border-card)',
                    color: 'var(--text-primary)',
                  }}
                />
              </div>
            ))}

            <div className="flex-1 min-w-[180px]">
              <label
                className="block text-[11px] font-medium mb-0.5"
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
                  backgroundColor: 'var(--bg-card)',
                  borderColor: 'var(--border-card)',
                  color: 'var(--text-primary)',
                }}
              />
            </div>

            <button
              type="button"
              onClick={handleSaveConfig}
              disabled={savingConfig}
              className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-accent hover:bg-accent/90 text-on-accent text-xs font-semibold cursor-pointer disabled:opacity-50"
            >
              <Save className="w-3.5 h-3.5" />
              <span>{savingConfig ? 'Saving...' : 'Save'}</span>
            </button>
          </div>
        )}
      </div>

      {/* Main Command Center Table */}
      <div
        className="rounded-xl border overflow-hidden"
        style={{ backgroundColor: 'var(--bg-card)', borderColor: 'var(--border-card)' }}
      >
        <div
          className="px-3 py-2 border-b flex flex-wrap items-center justify-between gap-2"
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
                ...(kpis.adsAtRisk > 0 ? ([['ads_at_risk', `Ads at Risk (${kpis.adsAtRisk})`]] as Array<[FilterMode, string]>) : []),
              ] as Array<[FilterMode, string]>
            ).map(([mode, label]) => (
              <button
                key={mode}
                type="button"
                onClick={() => setFilterMode(mode)}
                className="px-2.5 py-1 rounded-full text-xs font-medium border cursor-pointer transition-colors whitespace-nowrap"
                style={
                  filterMode === mode
                    ? toneStyle('accent')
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
                onClick={() => {
                  setFilterMode('all');
                  setSearchQuery('');
                }}
                className="px-2.5 py-1 rounded-full text-xs font-medium border bg-danger-soft text-danger border-danger/45 cursor-pointer"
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
              placeholder="Search SKU, ASIN, Seller, Reason..."
              className="w-full rounded-lg border pl-8 pr-2.5 py-1 text-xs"
              style={{
                backgroundColor: 'var(--bg-subtle)',
                borderColor: 'var(--border-card)',
                color: 'var(--text-primary)',
              }}
            />
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead>
              <tr
                className="border-b text-left text-[11px]"
                style={{
                  backgroundColor: 'var(--bg-subtle)',
                  borderColor: 'var(--border-card)',
                  color: 'var(--text-secondary)',
                }}
              >
                <th className="w-7 px-2 py-2" />
                <th className="px-3 py-2 font-semibold">
                  <button
                    type="button"
                    onClick={() => toggleSort('sku')}
                    className="inline-flex items-center gap-1 cursor-pointer"
                  >
                    <span>SKU / ASIN</span>
                    <ArrowUpDown className="w-3 h-3" />
                  </button>
                </th>
                <th className="px-3 py-2 font-semibold">
                  <button
                    type="button"
                    onClick={() => toggleSort('status')}
                    className="inline-flex items-center gap-1 cursor-pointer"
                  >
                    <span>Status &amp; Reason</span>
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
                {[0, 1, 2].map((i) => {
                  const key = (`pin${i + 1}`) as SortKey;
                  return (
                    <th key={key} className="px-2.5 py-2 font-semibold text-center whitespace-nowrap">
                      <button
                        type="button"
                        onClick={() => toggleSort(key)}
                        className="inline-flex items-center gap-1 cursor-pointer"
                      >
                        <span>{config.pincodes[i]?.label || `Pin ${i + 1}`}</span>
                        <ArrowUpDown className="w-3 h-3" />
                      </button>
                      <div className="text-[11px] font-mono-num font-normal" style={{ color: 'var(--text-muted)' }}>
                        {config.pincodes[i]?.pin || '—'}
                      </div>
                    </th>
                  );
                })}
              </tr>
            </thead>
            <tbody className="divide-y" style={{ borderColor: 'var(--border-card)' }}>
              {filteredRows.length === 0 ? (
                <tr>
                  <td
                    colSpan={7}
                    className="px-4 py-10 text-center text-xs"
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
                filteredRows.map((row) => {
                  const isExpanded = expandedAsin === row.asin;

                  const pinEntries: Array<{
                    label: string;
                    pin: string;
                    days: number | null;
                    text: string;
                  }> = [
                    {
                      label: config.pincodes[0]?.label || 'Pin 1',
                      pin: config.pincodes[0]?.pin || '',
                      days: row.delivery_pin_1_days,
                      text: row.delivery_pin_1_text,
                    },
                    {
                      label: config.pincodes[1]?.label || 'Pin 2',
                      pin: config.pincodes[1]?.pin || '',
                      days: row.delivery_pin_2_days,
                      text: row.delivery_pin_2_text,
                    },
                    {
                      label: config.pincodes[2]?.label || 'Pin 3',
                      pin: config.pincodes[2]?.pin || '',
                      days: row.delivery_pin_3_days,
                      text: row.delivery_pin_3_text,
                    },
                  ];

                  return (
                    <React.Fragment key={row.asin}>
                      <tr
                        onClick={() => setExpandedAsin(isExpanded ? null : row.asin)}
                        className="cursor-pointer hover:bg-subtle/70 transition-colors"
                        style={{
                          borderColor: 'var(--border-card)',
                          backgroundColor: isExpanded ? 'var(--bg-subtle)' : undefined,
                        }}
                      >
                        <td className="px-2 py-2.5 align-middle text-center" style={{ color: 'var(--text-muted)' }}>
                          {isExpanded ? (
                            <ChevronDown className="w-3.5 h-3.5 inline-block" />
                          ) : (
                            <ChevronRight className="w-3.5 h-3.5 inline-block" />
                          )}
                        </td>

                        {/* 2-line: SKU (line 1) / ASIN + HERO badge (line 2) */}
                        <td className="px-3 py-2 align-middle">
                          <div
                            className="font-mono-num font-semibold text-xs truncate max-w-[220px]"
                            style={{ color: 'var(--text-primary)' }}
                            title={row.title || row.sku}
                          >
                            {row.sku || row.asin}
                          </div>
                          <div className="flex items-center gap-1.5 mt-0.5 flex-wrap">
                            <a
                              href={`https://www.amazon.in/dp/${row.asin}`}
                              target="_blank"
                              rel="noreferrer"
                              onClick={(e) => e.stopPropagation()}
                              className="font-mono-num text-[11px] text-accent-text hover:underline inline-flex items-center gap-0.5"
                            >
                              {row.asin}
                              <ExternalLink className="w-2.5 h-2.5" />
                            </a>
                            {row.is_hero && (
                              <span
                                className="px-1.5 py-0.5 rounded border text-[10px] font-bold whitespace-nowrap"
                                style={toneStyle('warning')}
                              >
                                HERO{row.hero_rank ? ` #${row.hero_rank}` : ''}
                              </span>
                            )}
                          </div>
                        </td>

                        {/* 2-line: Status pill (line 1) / Suppression reason (line 2) */}
                        <td className="px-3 py-2 align-middle">
                          <div>
                            <span
                              className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full border text-[11px] font-semibold capitalize whitespace-nowrap"
                              style={toneStyle(statusPillTone(row.status))}
                            >
                              {isSuppressedLike(row.status) && <AlertTriangle className="w-2.5 h-2.5" />}
                              {row.status.replace(/_/g, ' ')}
                            </span>
                          </div>
                          <div
                            className={`text-[11px] mt-0.5 max-w-[180px] truncate ${
                              row.suppression_reason ? 'text-danger' : ''
                            }`}
                            style={!row.suppression_reason ? { color: 'var(--text-muted)' } : undefined}
                            title={row.suppression_reason || 'Healthy'}
                          >
                            {row.suppression_reason || (row.status === 'active' ? 'No issues' : '—')}
                          </div>
                        </td>

                        {/* 2-line: Price + prev delta / 30d avg (line 1) / Seller name + Ours/Other badge (line 2) */}
                        <td className="px-3 py-2 align-middle">
                          <div className="flex items-baseline gap-1.5 flex-wrap">
                            <span
                              className="font-mono-num font-bold text-xs"
                              style={{ color: 'var(--text-primary)' }}
                            >
                              {formatInr(row.buy_box_price)}
                            </span>
                            {typeof row.price_delta === 'number' && row.price_delta !== 0 && (
                              <span
                                className="font-mono-num text-[10px] font-semibold px-1 py-0.5 rounded border whitespace-nowrap"
                                style={toneStyle(row.price_delta < 0 ? 'success' : 'danger')}
                                title={`Change vs previous snapshot (${formatInr(row.prev_price)})`}
                              >
                                {row.price_delta > 0
                                  ? `+₹${row.price_delta.toLocaleString('en-IN')}`
                                  : `-₹${Math.abs(row.price_delta).toLocaleString('en-IN')}`}
                              </span>
                            )}
                            {typeof row.avg_30d_price === 'number' && row.avg_30d_price > 0 && (
                              <span
                                className="font-mono-num text-[10px]"
                                style={{ color: 'var(--text-muted)' }}
                                title="30-day average selling price from oms_orders"
                              >
                                30d {formatInr(row.avg_30d_price)}
                              </span>
                            )}
                          </div>
                          <div className="flex items-center gap-1 mt-0.5 flex-wrap">
                            <span
                              className="text-[11px] truncate max-w-[150px]"
                              style={{ color: 'var(--text-secondary)' }}
                              title={row.buy_box_seller || 'Unknown seller'}
                            >
                              {row.buy_box_seller || '—'}
                            </span>
                            {row.buy_box_ours === true && (
                              <span
                                className="px-1.5 py-0.5 rounded border text-[10px] font-semibold whitespace-nowrap"
                                style={toneStyle('success')}
                              >
                                Ours
                              </span>
                            )}
                            {row.buy_box_ours === false && (
                              <span
                                className="px-1.5 py-0.5 rounded border text-[10px] font-semibold whitespace-nowrap"
                                style={toneStyle('danger')}
                              >
                                Lost
                              </span>
                            )}
                            {row.wasting_ads && (
                              <span
                                className="px-1.5 py-0.5 rounded border text-[10px] font-bold whitespace-nowrap"
                                style={toneStyle('danger')}
                                title={row.wasting_ads_reason || 'Active Ads rule on OOS/suppressed Hero listing'}
                              >
                                Wasting Ads
                              </span>
                            )}
                            <a
                              href={
                                String(row.status || '').toLowerCase() === 'suppressed'
                                  ? `https://sellercentral.amazon.in/fixyourproducts/dashboard?search=${encodeURIComponent(row.asin)}`
                                  : `https://sellercentral.amazon.in/inventory?search=${encodeURIComponent(row.asin)}`
                              }
                              target="_blank"
                              rel="noreferrer"
                              onClick={(e) => e.stopPropagation()}
                              title={
                                String(row.status || '').toLowerCase() === 'suppressed'
                                  ? `Fix Suppressed in Seller Central (${row.asin})`
                                  : `Open in Seller Central (${row.asin})`
                              }
                              className="inline-flex items-center gap-0.5 text-[10px] font-semibold text-accent-text hover:underline ml-0.5"
                            >
                              <span>{String(row.status || '').toLowerCase() === 'suppressed' ? 'Fix SC' : 'SC'}</span>
                              <ExternalLink className="w-2.5 h-2.5" />
                            </a>
                          </div>
                        </td>

                        {/* Color-coded 3-pincode day chips with regression deltas & hover tooltips */}
                        {pinEntries.map((pe, idx) => {
                          const pinDelta =
                            idx === 0 ? row.pin_1_delta : idx === 1 ? row.pin_2_delta : row.pin_3_delta;
                          const isSkippedFull =
                            idx > 0 && row.scan_type === 'full' && (pe.days === null || pe.days === undefined);
                          return (
                            <td key={idx} className="px-2.5 py-2 align-middle text-center">
                              <div className="inline-flex flex-col items-center gap-0.5">
                                <span
                                  className="inline-flex items-center justify-center min-w-[38px] px-2 py-0.5 rounded-full border font-mono-num text-[11px] font-semibold whitespace-nowrap"
                                  style={toneStyle(deliveryChipTone(pe.days))}
                                  title={
                                    isSkippedFull
                                      ? `${pe.label} (${pe.pin}): skipped (full scan)`
                                      : `${pe.label} (${pe.pin}): ${pe.text || (typeof pe.days === 'number' ? `${pe.days} day(s)` : 'No delivery quote')}`
                                  }
                                >
                                  {isSkippedFull ? 'skip' : typeof pe.days === 'number' ? `${pe.days}d` : '—'}
                                </span>
                                {typeof pinDelta === 'number' && pinDelta !== 0 && (
                                  <span
                                    className="font-mono-num text-[9px] font-semibold whitespace-nowrap"
                                    style={{ color: pinDelta > 0 ? 'var(--danger, #fb7185)' : 'var(--success, #34d399)' }}
                                    title={`Delivery change vs previous snapshot (${pinDelta > 0 ? `+${pinDelta}d slower` : `${pinDelta}d faster`})`}
                                  >
                                    {pinDelta > 0 ? `+${pinDelta}d` : `${pinDelta}d`}
                                  </span>
                                )}
                              </div>
                            </td>
                          );
                        })}
                      </tr>

                      {/* Click-to-expand Row Detail Drawer */}
                      {isExpanded && (
                        <tr style={{ backgroundColor: 'var(--bg-subtle)' }}>
                          <td colSpan={7} className="px-4 py-3 border-t" style={{ borderColor: 'var(--border-card)' }}>
                            <div className="grid grid-cols-1 md:grid-cols-3 gap-3 text-xs">
                              <div className="space-y-1">
                                <div className="text-[11px] uppercase tracking-wide font-semibold" style={{ color: 'var(--text-muted)' }}>
                                  Listing Details
                                </div>
                                <div className="font-semibold" style={{ color: 'var(--text-primary)' }}>
                                  {row.title || 'No product title captured'}
                                </div>
                                <div className="text-[11px] font-mono-num" style={{ color: 'var(--text-secondary)' }}>
                                  SKU: {row.sku || '—'} • ASIN: {row.asin}
                                </div>
                                <div className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
                                  Scan: {row.scan_type || 'hero'} • Updated {formatRelativeTime(row.scanned_at)}
                                </div>
                                <a
                                  href={`https://www.amazon.in/dp/${row.asin}`}
                                  target="_blank"
                                  rel="noreferrer"
                                  className="inline-flex items-center gap-1 text-[11px] font-semibold text-accent-text hover:underline pt-0.5"
                                >
                                  Open on Amazon.in
                                  <ExternalLink className="w-3 h-3" />
                                </a>
                              </div>

                              <div className="space-y-1">
                                <div className="text-[11px] uppercase tracking-wide font-semibold" style={{ color: 'var(--text-muted)' }}>
                                  Buy Box &amp; Health
                                </div>
                                <div style={{ color: 'var(--text-primary)' }}>
                                  Winner:{' '}
                                  <span className="font-semibold">{row.buy_box_seller || 'Unknown'}</span>{' '}
                                  ({formatInr(row.buy_box_price)})
                                </div>
                                <div style={{ color: 'var(--text-secondary)' }}>
                                  Ownership:{' '}
                                  <span className="font-semibold">
                                    {row.buy_box_ours === true
                                      ? 'Ours'
                                      : row.buy_box_ours === false
                                      ? 'Competitor'
                                      : 'Unknown'}
                                  </span>
                                </div>
                                {row.suppression_reason && (
                                  <div className="text-[11px] text-danger font-medium">
                                    Suppression: {row.suppression_reason}
                                  </div>
                                )}
                              </div>

                              <div className="space-y-1.5">
                                <div className="text-[11px] uppercase tracking-wide font-semibold" style={{ color: 'var(--text-muted)' }}>
                                  3-Pincode Delivery Quotes
                                </div>
                                {pinEntries.map((pe, i) => (
                                  <div key={i} className="flex items-start justify-between gap-2 text-[11px]">
                                    <div className="min-w-0">
                                      <span className="font-semibold" style={{ color: 'var(--text-primary)' }}>
                                        {pe.label} ({pe.pin})
                                      </span>
                                      <div className="text-[11px] truncate max-w-[210px]" style={{ color: 'var(--text-muted)' }} title={pe.text}>
                                        {pe.text || 'No promise captured'}
                                      </div>
                                    </div>
                                    <span
                                      className="inline-flex px-2 py-0.5 rounded-full border font-mono-num text-[11px] font-semibold shrink-0 whitespace-nowrap"
                                      style={toneStyle(deliveryChipTone(pe.days))}
                                    >
                                      {typeof pe.days === 'number' ? `${pe.days}d` : '—'}
                                    </span>
                                  </div>
                                ))}
                              </div>
                            </div>
                          </td>
                        </tr>
                      )}
                    </React.Fragment>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
};
