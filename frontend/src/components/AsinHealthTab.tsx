import React, { useCallback, useEffect, useMemo, useState } from 'react';
import type { Session } from '@supabase/supabase-js';
import {
  AlertTriangle,
  ArrowUpDown,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  ExternalLink,
  MapPin,
  Package,
  RefreshCw,
  Save,
  Search,
  Settings2,
  ShieldAlert,
  Sparkles,
  Truck,
} from 'lucide-react';
import { ChannelLogo } from './ChannelLogo';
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
  image_url?: string;
  scanned?: boolean;
  is_hero: boolean;
  hero_rank: number | null;
  channel_tag?: 'flex' | 'df' | 'both' | string;
  revenue_30d?: number;
  flex_revenue_30d?: number;
  df_revenue_30d?: number;
  units_30d?: number;
  orders_30d?: number;
  status: 'active' | 'suppressed' | 'inactive' | 'out_of_stock' | 'unscanned' | 'error' | string;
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
  scanned_at: string | null;
  prev_price?: number | null;
  price_delta?: number | null;
  avg_30d_price?: number | null;
  pin_1_delta?: number | null;
  pin_2_delta?: number | null;
  pin_3_delta?: number | null;
}

interface HeroCoverage {
  total: number;
  scanned: number;
  pending: number;
  flex: number;
  df: number;
  both: number;
  orders_scanned?: number;
  sku_mappings_loaded?: number;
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
  params?: { scan_type?: string; cohort?: string };
}

interface ActiveRunProgress {
  id: number;
  status: string;
  current_step?: string;
  heartbeat_at?: string;
  progress_json?: {
    asins_done?: number;
    asins_total?: number;
    checks_done?: number;
    checks_total?: number;
    pin_idx?: number;
    total_passes?: number;
    pin_label?: string;
  };
}

type FilterMode = 'needs_action' | 'out_of_stock' | 'suppressed' | 'lost_bb' | 'slow_delivery' | 'unscanned' | 'hero' | 'all';
type ChannelFilter = 'all' | 'flex' | 'df' | 'both';
type SortKey = 'revenue_30d' | 'hero_rank' | 'sku' | 'status' | 'buy_box_price' | 'pin1';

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

function isOos(status: string): boolean {
  return String(status || '').toLowerCase() === 'out_of_stock';
}

function isSlowDelivery(row: AsinHealthSnapshot): boolean {
  const vals = [row.delivery_pin_1_days, row.delivery_pin_2_days, row.delivery_pin_3_days].filter(
    (v): v is number => typeof v === 'number' && !Number.isNaN(v)
  );
  return vals.some((d) => d > 4);
}

function isActionable(row: AsinHealthSnapshot): boolean {
  return isSuppressedLike(row.status) || isOos(row.status) || row.buy_box_ours === false || isSlowDelivery(row);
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

function statusMeta(status: string): { label: string; tone: 'success' | 'warning' | 'danger' | 'accent' | 'muted' } {
  const s = String(status || '').toLowerCase();
  if (s === 'active') return { label: 'Active', tone: 'success' };
  if (s === 'suppressed') return { label: 'Suppressed', tone: 'danger' };
  if (s === 'inactive') return { label: 'Inactive', tone: 'danger' };
  if (s === 'out_of_stock') return { label: 'OOS', tone: 'warning' };
  if (s === 'unscanned') return { label: 'Pending Scan', tone: 'muted' };
  if (s === 'error') return { label: 'Scan Error', tone: 'danger' };
  return { label: s.replace(/_/g, ' ') || 'Unknown', tone: 'muted' };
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

function shortPinLabel(label: string | undefined, idx: number): string {
  const s = String(label || '').trim().toUpperCase();
  if (s.startsWith('DEL')) return 'DEL';
  if (s.startsWith('MUM') || s.startsWith('BOM')) return 'BOM';
  if (s.startsWith('BAN') || s.startsWith('BLR') || s.startsWith('BEN')) return 'BLR';
  return s ? s.slice(0, 3) : `P${idx + 1}`;
}

const ProductThumb: React.FC<{ src?: string; alt: string; size?: 'sm' | 'md' }> = ({ src, alt, size = 'md' }) => {
  const dim = size === 'sm' ? 'w-10 h-10' : 'w-11 h-11';
  if (src) {
    return (
      <img
        src={src}
        alt={alt}
        loading="lazy"
        className={`${dim} rounded-lg object-cover border shrink-0 bg-white`}
        style={{ borderColor: 'var(--border-card)' }}
      />
    );
  }
  return (
    <div
      className={`${dim} rounded-lg border flex items-center justify-center shrink-0`}
      style={{
        backgroundColor: 'var(--bg-subtle)',
        borderColor: 'var(--border-card)',
        color: 'var(--text-muted)',
      }}
    >
      <Package className="w-4 h-4 opacity-70" />
    </div>
  );
};

const ChannelBadges: React.FC<{ tag?: string }> = ({ tag }) => {
  if (tag === 'both') {
    return (
      <span className="inline-flex items-center gap-0.5 shrink-0">
        <ChannelLogo channel="flex" showLabel={false} />
        <ChannelLogo channel="df" showLabel={false} />
      </span>
    );
  }
  if (tag === 'flex') return <ChannelLogo channel="flex" showLabel={false} />;
  return <ChannelLogo channel="df" showLabel={false} />;
};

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
    our_seller_names: ['ARK Traders', 'eHomeKart', 'RK World Infocom Pvt Ltd'],
  });
  const [editPins, setEditPins] = useState<PincodeConfig[]>(DEFAULT_PINCODES);
  const [editSellers, setEditSellers] = useState('ARK Traders, eHomeKart, RK World Infocom Pvt Ltd');
  const [editorOpen, setEditorOpen] = useState(false);

  const [snapshots, setSnapshots] = useState<AsinHealthSnapshot[]>([]);
  const [latestRun, setLatestRun] = useState<AsinHealthRun | null>(null);
  const [activeJob, setActiveJob] = useState<ActiveScanJob | null>(null);
  const [activeProgress, setActiveProgress] = useState<ActiveRunProgress | null>(null);
  const [coverage, setCoverage] = useState<HeroCoverage | null>(null);
  const [loading, setLoading] = useState(false);
  const [savingConfig, setSavingConfig] = useState(false);
  const [triggeringType, setTriggeringType] = useState<'hero' | 'full' | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [noticeMsg, setNoticeMsg] = useState<string | null>(null);
  const [migrationRequired, setMigrationRequired] = useState(false);

  const [filterMode, setFilterMode] = useState<FilterMode>('needs_action');
  const [channelFilter, setChannelFilter] = useState<ChannelFilter>('all');
  const [searchQuery, setSearchQuery] = useState('');
  const [sortKey, setSortKey] = useState<SortKey>('revenue_30d');
  const [sortAsc, setSortAsc] = useState(false);
  const [expandedAsin, setExpandedAsin] = useState<string | null>(null);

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
        if (data?.code === 'MIGRATION_REQUIRED') setMigrationRequired(true);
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
          : ['ARK Traders', 'eHomeKart', 'RK World Infocom Pvt Ltd'];
        setConfig({ ...data.config, pincodes: pins, our_seller_names: sellers });
        setEditPins(pins.map((p: PincodeConfig) => ({ label: p.label, pin: p.pin })));
        setEditSellers(sellers.join(', '));
      }
      const snapList = Array.isArray(data.snapshots) ? data.snapshots : [];
      setSnapshots(snapList);
      setLatestRun(data.latest_run || null);
      setActiveJob(data.active_job || null);
      setActiveProgress(data.active_run_progress || null);
      setCoverage(data.hero_coverage || null);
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

  const activeJobId = activeJob?.id ?? null;
  useEffect(() => {
    loadData();
    const intervalMs = activeJobId !== null ? 45000 : 120000;
    const timer = window.setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return;
      loadData();
    }, intervalMs);
    return () => window.clearInterval(timer);
  }, [loadData, activeJobId]);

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
          our_seller_names: editSellers.split(',').map((s) => s.trim()).filter(Boolean),
        }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        setErrorMsg(data?.error || 'Failed to save configuration.');
        return;
      }
      if (data.config) setConfig(data.config);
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
      setNoticeMsg(data.message || `Queued ${scanType === 'full' ? 'Scan All' : 'Scan Hero 100'} at lowest priority.`);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Failed triggering scan');
    } finally {
      setTriggeringType(null);
    }
  };

  const kpis = useMemo(() => {
    let suppressed = 0;
    let suppressedRev = 0;
    let oos = 0;
    let oosRev = 0;
    let lostBb = 0;
    let lostBbRev = 0;
    let slowDelivery = 0;
    let slowRev = 0;
    let unscanned = 0;
    let needsAction = 0;
    let lastScannedAt: string | null = latestRun?.finished_at || latestRun?.started_at || null;

    for (const s of snapshots) {
      const rev = Number(s.revenue_30d) || 0;
      if (!s.scanned || s.status === 'unscanned') {
        unscanned++;
        continue;
      }
      if (isSuppressedLike(s.status)) {
        suppressed++;
        suppressedRev += rev;
      }
      if (isOos(s.status)) {
        oos++;
        oosRev += rev;
      }
      if (s.buy_box_ours === false) {
        lostBb++;
        lostBbRev += rev;
      }
      if (isSlowDelivery(s)) {
        slowDelivery++;
        slowRev += rev;
      }
      if (isActionable(s)) needsAction++;
      if (s.scanned_at && (!lastScannedAt || s.scanned_at > lastScannedAt)) {
        lastScannedAt = s.scanned_at;
      }
    }

    return {
      suppressed,
      suppressedRev,
      oos,
      oosRev,
      lostBb,
      lostBbRev,
      slowDelivery,
      slowRev,
      unscanned,
      needsAction,
      lastScannedAt,
    };
  }, [snapshots, latestRun]);

  // If zero actionable rows, default seamlessly to Hero Top 100 instead of showing an empty screen
  useEffect(() => {
    if (snapshots.length > 0 && kpis.needsAction === 0 && filterMode === 'needs_action') {
      setFilterMode('hero');
      setSortKey('hero_rank');
      setSortAsc(true);
    }
  }, [snapshots.length, kpis.needsAction, filterMode]);

  const filteredRows = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    const list = snapshots.filter((row) => {
      if (channelFilter !== 'all') {
        if (channelFilter === 'flex' && row.channel_tag !== 'flex' && row.channel_tag !== 'both') return false;
        if (channelFilter === 'df' && row.channel_tag !== 'df' && row.channel_tag !== 'both') return false;
        if (channelFilter === 'both' && row.channel_tag !== 'both') return false;
      }
      if (filterMode === 'needs_action' && (!row.scanned || !isActionable(row))) return false;
      if (filterMode === 'out_of_stock' && !isOos(row.status)) return false;
      if (filterMode === 'suppressed' && !isSuppressedLike(row.status)) return false;
      if (filterMode === 'lost_bb' && row.buy_box_ours !== false) return false;
      if (filterMode === 'slow_delivery' && !isSlowDelivery(row)) return false;
      if (filterMode === 'unscanned' && row.scanned) return false;
      if (filterMode === 'hero' && !row.is_hero) return false;
      if (q) {
        const hay = `${row.asin} ${row.sku} ${row.title} ${row.buy_box_seller} ${row.suppression_reason}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    const dir = sortAsc ? 1 : -1;
    return [...list].sort((a, b) => {
      if (sortKey === 'revenue_30d') {
        const d = ((a.revenue_30d || 0) - (b.revenue_30d || 0)) * dir;
        return d !== 0 ? d : (a.hero_rank ?? 999999) - (b.hero_rank ?? 999999);
      }
      if (sortKey === 'hero_rank') {
        const ra = a.hero_rank ?? 999999;
        const rb = b.hero_rank ?? 999999;
        return ra !== rb ? (ra - rb) * dir : a.asin.localeCompare(b.asin) * dir;
      }
      if (sortKey === 'sku') return String(a.sku || a.asin).localeCompare(String(b.sku || b.asin)) * dir;
      if (sortKey === 'status') return String(a.status).localeCompare(String(b.status)) * dir;
      if (sortKey === 'buy_box_price') return ((a.buy_box_price ?? 9999999) - (b.buy_box_price ?? 9999999)) * dir;
      return ((a.delivery_pin_1_days ?? 999) - (b.delivery_pin_1_days ?? 999)) * dir;
    });
  }, [snapshots, filterMode, channelFilter, searchQuery, sortKey, sortAsc]);

  const toggleSort = (key: SortKey) => {
    if (sortKey === key) setSortAsc((v) => !v);
    else {
      setSortKey(key);
      setSortAsc(key === 'revenue_30d' ? false : true);
    }
  };

  const nextScheduleLabel = useMemo(() => {
    const istNow = new Date(Date.now() + 5.5 * 3600 * 1000);
    const nextDt = new Date(istNow.getTime());
    if (istNow.getUTCHours() >= 2) nextDt.setUTCDate(nextDt.getUTCDate() + 1);
    const wd = nextDt.getUTCDay();
    return wd === 0 ? 'Sun Full (Pin 1)' : wd === 1 || wd === 3 || wd === 5 ? 'Hero 1–50' : 'Hero 51–100';
  }, []);

  if (isDemoMode) {
    return (
      <div
        className="rounded-xl border p-6 text-sm"
        style={{ backgroundColor: 'var(--bg-card)', borderColor: 'var(--border-card)', color: 'var(--text-secondary)' }}
      >
        Sign in to live Supabase mode to view and scan Amazon.in ASIN Health, Buy Box, and 3-Pincode delivery data.
      </div>
    );
  }

  const prog = activeProgress?.progress_json;
  const pctDone =
    prog && typeof prog.checks_done === 'number' && typeof prog.checks_total === 'number' && prog.checks_total > 0
      ? Math.min(100, Math.round((prog.checks_done / prog.checks_total) * 100))
      : null;

  const scUrl = (row: AsinHealthSnapshot) =>
    String(row.status || '').toLowerCase() === 'suppressed'
      ? `https://sellercentral.amazon.in/fixyourproducts/dashboard?search=${encodeURIComponent(row.asin)}`
      : `https://sellercentral.amazon.in/inventory?search=${encodeURIComponent(row.asin)}`;

  return (
    <div className="space-y-3">
      {migrationRequired && (
        <div className="rounded-xl border border-warning/45 bg-warning-soft px-4 py-2.5 text-xs text-warning">
          Database tables missing. Run <code className="font-mono-num font-semibold">supabase/migrations/013_asin_health.sql</code> in Supabase SQL Editor.
        </div>
      )}
      {errorMsg && !migrationRequired && (
        <div className="rounded-xl border border-danger/35 bg-danger-soft px-4 py-2 text-xs text-danger flex items-center justify-between gap-2">
          <span>{errorMsg}</span>
          <button type="button" onClick={() => setErrorMsg(null)} className="font-semibold underline cursor-pointer">Dismiss</button>
        </div>
      )}
      {noticeMsg && (
        <div className="rounded-xl border border-success/35 bg-success-soft px-4 py-2 text-xs text-success flex items-center justify-between gap-2">
          <span>{noticeMsg}</span>
          <button type="button" onClick={() => setNoticeMsg(null)} className="font-semibold underline cursor-pointer">Dismiss</button>
        </div>
      )}

      {/* 4 Honest KPI Triage Cards */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-2">
        <button
          type="button"
          onClick={() => { setFilterMode('suppressed'); setSortKey('revenue_30d'); setSortAsc(false); }}
          className="text-left rounded-xl border px-3 py-2.5 cursor-pointer transition-all hover:opacity-95"
          style={{
            backgroundColor: 'var(--bg-card)',
            borderColor: filterMode === 'suppressed' ? 'var(--danger, #fb7185)' : 'var(--border-card)',
          }}
        >
          <div className="flex items-center justify-between text-[10.5px] uppercase tracking-wide font-semibold" style={{ color: 'var(--text-muted)' }}>
            <span>Suppressed</span>
            <ShieldAlert className="w-3.5 h-3.5" style={{ color: kpis.suppressed > 0 ? 'var(--danger, #fb7185)' : 'var(--success, #34d399)' }} />
          </div>
          <div className="flex items-baseline gap-2 mt-1">
            <span className="text-2xl font-bold font-mono-num leading-none" style={{ color: kpis.suppressed > 0 ? 'var(--danger, #fb7185)' : 'var(--success, #34d399)' }}>
              {kpis.suppressed}
            </span>
            <span className="text-[11px] font-mono-num truncate" style={{ color: 'var(--text-secondary)' }}>
              {kpis.suppressedRev > 0 ? `${formatCompactInr(kpis.suppressedRev)}/30d` : 'Policy clear'}
            </span>
          </div>
        </button>

        <button
          type="button"
          onClick={() => { setFilterMode('out_of_stock'); setSortKey('revenue_30d'); setSortAsc(false); }}
          className="text-left rounded-xl border px-3 py-2.5 cursor-pointer transition-all hover:opacity-95"
          style={{
            backgroundColor: 'var(--bg-card)',
            borderColor: filterMode === 'out_of_stock' ? 'var(--warning, #fbbf24)' : 'var(--border-card)',
          }}
        >
          <div className="flex items-center justify-between text-[10.5px] uppercase tracking-wide font-semibold" style={{ color: 'var(--text-muted)' }}>
            <span>Out of Stock</span>
            <Package className="w-3.5 h-3.5" style={{ color: kpis.oos > 0 ? 'var(--warning, #fbbf24)' : 'var(--success, #34d399)' }} />
          </div>
          <div className="flex items-baseline gap-2 mt-1">
            <span className="text-2xl font-bold font-mono-num leading-none" style={{ color: kpis.oos > 0 ? 'var(--warning, #fbbf24)' : 'var(--success, #34d399)' }}>
              {kpis.oos}
            </span>
            <span className="text-[11px] font-mono-num truncate" style={{ color: 'var(--text-secondary)' }}>
              {kpis.oosRev > 0 ? `${formatCompactInr(kpis.oosRev)}/30d` : 'In stock'}
            </span>
          </div>
        </button>

        <button
          type="button"
          onClick={() => { setFilterMode('lost_bb'); setSortKey('revenue_30d'); setSortAsc(false); }}
          className="text-left rounded-xl border px-3 py-2.5 cursor-pointer transition-all hover:opacity-95"
          style={{
            backgroundColor: 'var(--bg-card)',
            borderColor: filterMode === 'lost_bb' ? 'var(--danger, #fb7185)' : 'var(--border-card)',
          }}
        >
          <div className="flex items-center justify-between text-[10.5px] uppercase tracking-wide font-semibold" style={{ color: 'var(--text-muted)' }}>
            <span>Lost Buy Box</span>
            <AlertTriangle className="w-3.5 h-3.5" style={{ color: kpis.lostBb > 0 ? 'var(--danger, #fb7185)' : 'var(--success, #34d399)' }} />
          </div>
          <div className="flex items-baseline gap-2 mt-1">
            <span className="text-2xl font-bold font-mono-num leading-none" style={{ color: kpis.lostBb > 0 ? 'var(--danger, #fb7185)' : 'var(--success, #34d399)' }}>
              {kpis.lostBb}
            </span>
            <span className="text-[11px] font-mono-num truncate" style={{ color: 'var(--text-secondary)' }}>
              {kpis.lostBbRev > 0 ? `${formatCompactInr(kpis.lostBbRev)}/30d` : 'All ours'}
            </span>
          </div>
        </button>

        <button
          type="button"
          onClick={() => { setFilterMode('slow_delivery'); setSortKey('revenue_30d'); setSortAsc(false); }}
          className="text-left rounded-xl border px-3 py-2.5 cursor-pointer transition-all hover:opacity-95"
          style={{
            backgroundColor: 'var(--bg-card)',
            borderColor: filterMode === 'slow_delivery' ? 'var(--warning, #fbbf24)' : 'var(--border-card)',
          }}
        >
          <div className="flex items-center justify-between text-[10.5px] uppercase tracking-wide font-semibold" style={{ color: 'var(--text-muted)' }}>
            <span>Slow (&gt;4d)</span>
            <Truck className="w-3.5 h-3.5" style={{ color: kpis.slowDelivery > 0 ? 'var(--warning, #fbbf24)' : 'var(--success, #34d399)' }} />
          </div>
          <div className="flex items-baseline gap-2 mt-1">
            <span className="text-2xl font-bold font-mono-num leading-none" style={{ color: kpis.slowDelivery > 0 ? 'var(--warning, #fbbf24)' : 'var(--success, #34d399)' }}>
              {kpis.slowDelivery}
            </span>
            <span className="text-[11px] font-mono-num truncate" style={{ color: 'var(--text-secondary)' }}>
              {kpis.slowRev > 0 ? `${formatCompactInr(kpis.slowRev)}/30d` : 'Fast delivery'}
            </span>
          </div>
        </button>
      </div>

      {/* Coverage, Live Progress & Scan Controls */}
      <div
        className="rounded-xl border px-3.5 py-2.5 space-y-2"
        style={{ backgroundColor: 'var(--bg-card)', borderColor: 'var(--border-card)' }}
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="min-w-0 space-y-0.5">
            <div className="flex flex-wrap items-center gap-2 text-xs font-semibold" style={{ color: 'var(--text-primary)' }}>
              <span>
                Hero Coverage:{' '}
                <span className="font-mono-num">
                  {coverage ? `${coverage.scanned}/${coverage.total}` : `${snapshots.length}`}
                </span>{' '}
                scanned
              </span>
              {coverage && (
                <span className="inline-flex items-center gap-1.5 text-[11px] font-normal" style={{ color: 'var(--text-secondary)' }}>
                  <span className="inline-flex items-center gap-1">
                    <ChannelLogo channel="flex" showLabel={false} />
                    <b className="font-mono-num">{coverage.flex + coverage.both}</b>
                  </span>
                  <span className="inline-flex items-center gap-1">
                    <ChannelLogo channel="df" showLabel={false} />
                    <b className="font-mono-num">{coverage.df + coverage.both}</b>
                  </span>
                  {coverage.pending > 0 && (
                    <button
                      type="button"
                      onClick={() => { setFilterMode('unscanned'); setSortKey('hero_rank'); setSortAsc(true); }}
                      className="px-1.5 py-0.5 rounded border text-[10px] font-semibold cursor-pointer whitespace-nowrap"
                      style={toneStyle('warning')}
                    >
                      {coverage.pending} pending scan
                    </button>
                  )}
                </span>
              )}
            </div>
            <div className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
              {activeJob
                ? `Job #${activeJob.id} (${activeJob.params?.cohort || activeJob.params?.scan_type || 'hero'}) · ${activeProgress?.current_step || activeJob.status}`
                : `Last scan ${kpis.lastScannedAt ? formatRelativeTime(kpis.lastScannedAt) : 'never'} · 02:00 IST M/W/F 1–50 · T/T/S 51–100 · Sun Full · Next: ${nextScheduleLabel}`}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              disabled={Boolean(activeJob) || triggeringType !== null}
              onClick={() => handleTriggerScan('hero')}
              className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-accent hover:bg-accent/90 text-on-accent text-[11px] font-semibold cursor-pointer disabled:opacity-50 whitespace-nowrap"
            >
              <Sparkles className="w-3 h-3" />
              <span>{triggeringType === 'hero' ? 'Queuing...' : 'Scan Hero 100'}</span>
            </button>
            <button
              type="button"
              disabled={Boolean(activeJob) || triggeringType !== null}
              onClick={() => handleTriggerScan('full')}
              className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border text-[11px] font-semibold cursor-pointer disabled:opacity-50 whitespace-nowrap"
              style={{ backgroundColor: 'var(--bg-subtle)', borderColor: 'var(--border-card)', color: 'var(--text-primary)' }}
            >
              <Truck className="w-3 h-3" />
              <span>{triggeringType === 'full' ? 'Queuing...' : 'Scan All'}</span>
            </button>
            <button
              type="button"
              onClick={() => setEditorOpen((v) => !v)}
              className="inline-flex items-center gap-1 px-2 py-1.5 rounded-lg border text-[11px] font-semibold cursor-pointer whitespace-nowrap"
              style={{ backgroundColor: 'var(--bg-subtle)', borderColor: 'var(--border-card)', color: 'var(--text-secondary)' }}
              title="Edit 3 pincodes & seller names"
            >
              <Settings2 className="w-3.5 h-3.5" />
              {editorOpen ? <ChevronUp className="w-3 h-3" /> : <ChevronDown className="w-3 h-3" />}
            </button>
            <button
              type="button"
              onClick={loadData}
              disabled={loading}
              title="Refresh"
              className="p-1.5 rounded-lg border cursor-pointer disabled:opacity-50"
              style={{ backgroundColor: 'var(--bg-subtle)', borderColor: 'var(--border-card)', color: 'var(--text-secondary)' }}
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            </button>
          </div>
        </div>

        {/* Live Scan Progress Bar */}
        {activeJob && pctDone !== null && (
          <div className="space-y-1 pt-1">
            <div className="flex items-center justify-between text-[10.5px] font-mono-num" style={{ color: 'var(--text-secondary)' }}>
              <span>
                Pass {prog?.pin_idx || 1}/{prog?.total_passes || 3}
                {prog?.pin_label ? ` (${prog.pin_label})` : ''}: {prog?.asins_done ?? 0}/{prog?.asins_total ?? 0} ASINs
              </span>
              <span>{pctDone}% ({prog?.checks_done ?? 0}/{prog?.checks_total ?? 0} checks)</span>
            </div>
            <div className="h-1.5 rounded-full overflow-hidden" style={{ backgroundColor: 'var(--bg-subtle)' }}>
              <div className="h-full rounded-full bg-accent transition-all duration-500" style={{ width: `${pctDone}%` }} />
            </div>
          </div>
        )}

        {/* Collapsible Pins & Sellers Editor */}
        {editorOpen && (
          <div className="pt-2.5 border-t flex flex-wrap items-end gap-2" style={{ borderColor: 'var(--border-card)' }}>
            <div className="flex items-center gap-1 text-[11px] font-semibold w-full" style={{ color: 'var(--text-muted)' }}>
              <MapPin className="w-3 h-3" />
              <span>3-Pincode Delivery Checkpoints &amp; Our Seller Names</span>
            </div>
            {editPins.map((pinObj, idx) => (
              <div key={idx} className="flex items-center gap-1">
                <input
                  type="text"
                  value={pinObj.label}
                  onChange={(e) => setEditPins((prev) => prev.map((p, i) => (i === idx ? { ...p, label: e.target.value } : p)))}
                  placeholder={`City ${idx + 1}`}
                  className="w-24 rounded-lg border px-2 py-1 text-xs"
                  style={{ backgroundColor: 'var(--bg-subtle)', borderColor: 'var(--border-card)', color: 'var(--text-primary)' }}
                />
                <input
                  type="text"
                  value={pinObj.pin}
                  maxLength={6}
                  onChange={(e) => setEditPins((prev) => prev.map((p, i) => (i === idx ? { ...p, pin: e.target.value.replace(/\D/g, '').slice(0, 6) } : p)))}
                  placeholder="110008"
                  className="w-20 rounded-lg border px-2 py-1 text-xs font-mono-num"
                  style={{ backgroundColor: 'var(--bg-subtle)', borderColor: 'var(--border-card)', color: 'var(--text-primary)' }}
                />
              </div>
            ))}
            <input
              type="text"
              value={editSellers}
              onChange={(e) => setEditSellers(e.target.value)}
              placeholder="eHomeKart, RK World Infocom Pvt Ltd"
              className="flex-1 min-w-[200px] rounded-lg border px-2 py-1 text-xs"
              style={{ backgroundColor: 'var(--bg-subtle)', borderColor: 'var(--border-card)', color: 'var(--text-primary)' }}
            />
            <button
              type="button"
              onClick={handleSaveConfig}
              disabled={savingConfig}
              className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-accent text-on-accent text-xs font-semibold cursor-pointer disabled:opacity-50"
            >
              <Save className="w-3.5 h-3.5" />
              <span>{savingConfig ? 'Saving...' : 'Save'}</span>
            </button>
          </div>
        )}
      </div>

      {/* Filters & Search Bar */}
      <div
        className="rounded-xl border overflow-hidden"
        style={{ backgroundColor: 'var(--bg-card)', borderColor: 'var(--border-card)' }}
      >
        <div className="px-3 py-2.5 border-b space-y-2" style={{ borderColor: 'var(--border-card)' }}>
          <div className="flex flex-wrap items-center gap-1.5">
            {(
              [
                ['needs_action', `Needs Action (${kpis.needsAction})`],
                ['out_of_stock', `OOS (${kpis.oos})`],
                ['suppressed', `Suppressed (${kpis.suppressed})`],
                ['lost_bb', `Lost BB (${kpis.lostBb})`],
                ['slow_delivery', `Slow >4d (${kpis.slowDelivery})`],
                ['unscanned', `Pending (${kpis.unscanned})`],
                ['hero', `Hero ${config.hero_count}`],
                ['all', `All (${snapshots.length})`],
              ] as Array<[FilterMode, string]>
            ).map(([mode, label]) => (
              <button
                key={mode}
                type="button"
                onClick={() => setFilterMode(mode)}
                className="px-2.5 py-1 rounded-full text-[11px] font-semibold border cursor-pointer whitespace-nowrap transition-colors"
                style={
                  filterMode === mode
                    ? toneStyle(mode === 'suppressed' || mode === 'lost_bb' ? 'danger' : mode === 'out_of_stock' || mode === 'slow_delivery' ? 'warning' : 'accent')
                    : { backgroundColor: 'var(--bg-subtle)', borderColor: 'var(--border-card)', color: 'var(--text-secondary)' }
                }
              >
                {label}
              </button>
            ))}
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2">
            {/* Channel Pills */}
            <div className="inline-flex items-center gap-1 rounded-lg border p-0.5" style={{ backgroundColor: 'var(--bg-subtle)', borderColor: 'var(--border-card)' }}>
              {(['all', 'flex', 'df'] as ChannelFilter[]).map((ch) => (
                <button
                  key={ch}
                  type="button"
                  onClick={() => setChannelFilter(ch)}
                  className="inline-flex items-center gap-1 px-2 py-1 rounded-md text-[11px] font-semibold cursor-pointer transition-colors"
                  style={
                    channelFilter === ch
                      ? { backgroundColor: 'var(--bg-card)', color: 'var(--text-primary)', boxShadow: '0 1px 2px rgba(0,0,0,0.12)' }
                      : { color: 'var(--text-secondary)' }
                  }
                >
                  {ch === 'all' ? 'All Ch' : <ChannelLogo channel={ch} showLabel={false} />}
                </button>
              ))}
            </div>

            <div className="relative flex-1 min-w-[180px] sm:max-w-[280px]">
              <Search className="w-3.5 h-3.5 absolute left-2.5 top-1/2 -translate-y-1/2" style={{ color: 'var(--text-muted)' }} />
              <input
                type="text"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="Search SKU, ASIN, product, seller..."
                className="w-full rounded-lg border pl-8 pr-2.5 py-1 text-xs"
                style={{ backgroundColor: 'var(--bg-subtle)', borderColor: 'var(--border-card)', color: 'var(--text-primary)' }}
              />
            </div>
          </div>
        </div>

        {/* Empty State */}
        {filteredRows.length === 0 ? (
          <div className="px-4 py-10 text-center text-xs space-y-1.5" style={{ color: 'var(--text-muted)' }}>
            {loading ? (
              <div>Loading ASIN health...</div>
            ) : filterMode === 'needs_action' && snapshots.length > 0 ? (
              <>
                <CheckCircle2 className="w-6 h-6 mx-auto" style={{ color: 'var(--success, #34d399)' }} />
                <div className="font-semibold" style={{ color: 'var(--text-primary)' }}>No actionable issues in scanned ASINs</div>
                <div>Switch to <b>Hero {config.hero_count}</b> or <b>Pending</b> to review unscanned Seller Central / DF listings.</div>
              </>
            ) : (
              <div>No listings match the current filter.</div>
            )}
          </div>
        ) : (
          <>
            {/* Mobile Card List (zero horizontal scroll!) */}
            <div className="md:hidden divide-y" style={{ borderColor: 'var(--border-card)' }}>
              {filteredRows.map((row) => {
                const st = statusMeta(row.status);
                const isExp = expandedAsin === row.asin;
                return (
                  <div
                    key={row.asin}
                    onClick={() => setExpandedAsin(isExp ? null : row.asin)}
                    className="p-3 space-y-2 cursor-pointer"
                    style={{ backgroundColor: isExp ? 'var(--bg-subtle)' : undefined }}
                  >
                    <div className="flex items-start gap-2.5">
                      <ProductThumb src={row.image_url} alt={row.sku} size="sm" />
                      <div className="min-w-0 flex-1 space-y-0.5">
                        <div className="flex items-center justify-between gap-2">
                          <div className="flex items-center gap-1.5 min-w-0">
                            <span className="font-mono-num font-bold text-xs truncate" style={{ color: 'var(--text-primary)' }}>
                              {row.sku}
                            </span>
                            <ChannelBadges tag={row.channel_tag} />
                          </div>
                          <span className="px-2 py-0.5 rounded-full border text-[10px] font-bold whitespace-nowrap shrink-0" style={toneStyle(st.tone)}>
                            {st.label}
                          </span>
                        </div>
                        {row.title && (
                          <div className="text-[11px] truncate" style={{ color: 'var(--text-secondary)' }}>
                            {row.title}
                          </div>
                        )}
                        <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[10.5px]" style={{ color: 'var(--text-muted)' }}>
                          {row.hero_rank && (
                            <span className="px-1.5 py-[1px] rounded border font-bold" style={toneStyle('warning')}>
                              #{row.hero_rank}
                            </span>
                          )}
                          <span className="font-mono-num">{row.asin}</span>
                          {(row.revenue_30d || 0) > 0 && (
                            <span className="font-mono-num font-semibold" style={{ color: 'var(--text-primary)' }}>
                              {formatCompactInr(row.revenue_30d || 0)} · {row.units_30d || 0}u
                            </span>
                          )}
                        </div>
                      </div>
                    </div>

                    {/* Row 2: Price + Seller + 3-Pin Chips */}
                    <div className="flex flex-wrap items-center justify-between gap-2 pl-[50px]">
                      <div className="flex items-center gap-1.5 text-[11px] min-w-0">
                        <span className="font-mono-num font-bold" style={{ color: 'var(--text-primary)' }}>
                          {row.scanned ? formatInr(row.buy_box_price) : formatInr(row.avg_30d_price)}
                        </span>
                        {row.avg_30d_price && row.scanned && (
                          <span className="font-mono-num text-[10px]" style={{ color: 'var(--text-muted)' }}>
                            avg {formatCompactInr(row.avg_30d_price)}
                          </span>
                        )}
                        {row.buy_box_ours === true && (
                          <span className="px-1.5 py-[1px] rounded border text-[9.5px] font-bold" style={toneStyle('success')}>Ours</span>
                        )}
                        {row.buy_box_ours === false && (
                          <span className="px-1.5 py-[1px] rounded border text-[9.5px] font-bold" style={toneStyle('danger')}>Lost</span>
                        )}
                      </div>

                      {row.scanned && (
                        <div className="flex items-center gap-1">
                          {[row.delivery_pin_1_days, row.delivery_pin_2_days, row.delivery_pin_3_days].map((d, i) => (
                            <span
                              key={i}
                              className="px-1.5 py-0.5 rounded border font-mono-num text-[10px] font-semibold whitespace-nowrap"
                              style={toneStyle(deliveryChipTone(d))}
                            >
                              {shortPinLabel(config.pincodes[i]?.label, i)} {typeof d === 'number' ? `${d}d` : '—'}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>

                    {isExp && (
                      <div className="pt-2 pl-[50px] space-y-1.5 text-[11px] border-t" style={{ borderColor: 'var(--border-card)' }}>
                        {row.buy_box_seller && (
                          <div style={{ color: 'var(--text-secondary)' }}>
                            Buy Box Seller: <b style={{ color: 'var(--text-primary)' }}>{row.buy_box_seller}</b>
                          </div>
                        )}
                        {row.suppression_reason && (
                          <div className="text-danger font-medium">{row.suppression_reason}</div>
                        )}
                        <div className="flex flex-wrap items-center gap-2 pt-0.5">
                          <a
                            href={`https://www.amazon.in/dp/${row.asin}`}
                            target="_blank"
                            rel="noreferrer"
                            onClick={(e) => e.stopPropagation()}
                            className="inline-flex items-center gap-1 px-2 py-1 rounded border text-[11px] font-semibold text-accent-text"
                            style={{ borderColor: 'var(--border-card)', backgroundColor: 'var(--bg-card)' }}
                          >
                            Amazon <ExternalLink className="w-2.5 h-2.5" />
                          </a>
                          <a
                            href={scUrl(row)}
                            target="_blank"
                            rel="noreferrer"
                            onClick={(e) => e.stopPropagation()}
                            className="inline-flex items-center gap-1 px-2 py-1 rounded border text-[11px] font-semibold"
                            style={toneStyle('accent')}
                          >
                            {row.status === 'suppressed' ? 'Fix in SC' : 'Seller Central'} <ExternalLink className="w-2.5 h-2.5" />
                          </a>
                          {row.scanned_at && (
                            <span style={{ color: 'var(--text-muted)' }}>Scanned {formatRelativeTime(row.scanned_at)}</span>
                          )}
                        </div>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>

            {/* Streamlined Desktop Table */}
            <div className="hidden md:block overflow-x-auto">
              <table className="w-full text-xs">
                <thead>
                  <tr
                    className="border-b text-left text-[11px]"
                    style={{ backgroundColor: 'var(--bg-subtle)', borderColor: 'var(--border-card)', color: 'var(--text-secondary)' }}
                  >
                    <th className="w-7 px-2 py-2" />
                    <th className="px-2 py-2 font-semibold">
                      <button type="button" onClick={() => toggleSort('sku')} className="inline-flex items-center gap-1 cursor-pointer">
                        <span>Product / SKU</span>
                        <ArrowUpDown className="w-3 h-3" />
                      </button>
                    </th>
                    <th className="px-2.5 py-2 font-semibold text-right whitespace-nowrap">
                      <button type="button" onClick={() => toggleSort('revenue_30d')} className="inline-flex items-center gap-1 cursor-pointer">
                        <span>30d Sales</span>
                        <ArrowUpDown className="w-3 h-3" />
                      </button>
                    </th>
                    <th className="px-2.5 py-2 font-semibold">
                      <button type="button" onClick={() => toggleSort('status')} className="inline-flex items-center gap-1 cursor-pointer">
                        <span>Health</span>
                        <ArrowUpDown className="w-3 h-3" />
                      </button>
                    </th>
                    <th className="px-2.5 py-2 font-semibold">
                      <button type="button" onClick={() => toggleSort('buy_box_price')} className="inline-flex items-center gap-1 cursor-pointer">
                        <span>Buy Box &amp; 30d Avg</span>
                        <ArrowUpDown className="w-3 h-3" />
                      </button>
                    </th>
                    <th className="px-2.5 py-2 font-semibold text-center whitespace-nowrap">
                      <button type="button" onClick={() => toggleSort('pin1')} className="inline-flex items-center gap-1 cursor-pointer">
                        <span>Delivery (DEL · BOM · BLR)</span>
                        <ArrowUpDown className="w-3 h-3" />
                      </button>
                    </th>
                    <th className="px-3 py-2 font-semibold text-right">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y" style={{ borderColor: 'var(--border-card)' }}>
                  {filteredRows.map((row) => {
                    const isExp = expandedAsin === row.asin;
                    const st = statusMeta(row.status);
                    const pins = [row.delivery_pin_1_days, row.delivery_pin_2_days, row.delivery_pin_3_days];
                    const pinTexts = [row.delivery_pin_1_text, row.delivery_pin_2_text, row.delivery_pin_3_text];
                    return (
                      <React.Fragment key={row.asin}>
                        <tr
                          onClick={() => setExpandedAsin(isExp ? null : row.asin)}
                          className="cursor-pointer hover:bg-subtle/60 transition-colors"
                          style={{ backgroundColor: isExp ? 'var(--bg-subtle)' : undefined }}
                        >
                          <td className="px-2 py-2.5 text-center" style={{ color: 'var(--text-muted)' }}>
                            {isExp ? <ChevronDown className="w-3.5 h-3.5 inline" /> : <ChevronRight className="w-3.5 h-3.5 inline" />}
                          </td>
                          <td className="px-2 py-2">
                            <div className="flex items-center gap-2.5 min-w-0">
                              <ProductThumb src={row.image_url} alt={row.sku} />
                              <div className="min-w-0">
                                <div className="flex items-center gap-1.5">
                                  <span className="font-mono-num font-bold text-xs truncate max-w-[180px]" style={{ color: 'var(--text-primary)' }}>
                                    {row.sku}
                                  </span>
                                  <ChannelBadges tag={row.channel_tag} />
                                  {row.hero_rank && (
                                    <span className="px-1.5 py-[1px] rounded border text-[9.5px] font-bold whitespace-nowrap" style={toneStyle('warning')}>
                                      #{row.hero_rank}
                                    </span>
                                  )}
                                </div>
                                <div className="text-[11px] truncate max-w-[260px]" style={{ color: 'var(--text-secondary)' }} title={row.title}>
                                  {row.title || row.asin}
                                </div>
                                <div className="font-mono-num text-[10px]" style={{ color: 'var(--text-muted)' }}>{row.asin}</div>
                              </div>
                            </div>
                          </td>
                          <td className="px-2.5 py-2 text-right whitespace-nowrap font-mono-num">
                            <div className="font-bold text-xs" style={{ color: 'var(--text-primary)' }}>
                              {(row.revenue_30d || 0) > 0 ? formatCompactInr(row.revenue_30d || 0) : '—'}
                            </div>
                            <div className="text-[10.5px]" style={{ color: 'var(--text-muted)' }}>
                              {(row.units_30d || 0) > 0 ? `${row.units_30d} units` : 'no 30d ord'}
                            </div>
                          </td>
                          <td className="px-2.5 py-2 whitespace-nowrap">
                            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full border text-[10.5px] font-semibold" style={toneStyle(st.tone)}>
                              {isSuppressedLike(row.status) && <AlertTriangle className="w-2.5 h-2.5" />}
                              {st.label}
                            </span>
                            {row.suppression_reason && (
                              <div className="text-[10.5px] text-danger max-w-[160px] truncate mt-0.5" title={row.suppression_reason}>
                                {row.suppression_reason}
                              </div>
                            )}
                          </td>
                          <td className="px-2.5 py-2">
                            <div className="flex items-baseline gap-1.5 flex-wrap">
                              <span className="font-mono-num font-bold text-xs" style={{ color: 'var(--text-primary)' }}>
                                {row.scanned ? formatInr(row.buy_box_price) : '—'}
                              </span>
                              {row.avg_30d_price && (
                                <span className="font-mono-num text-[10.5px]" style={{ color: 'var(--text-muted)' }}>
                                  30d {formatInr(row.avg_30d_price)}
                                </span>
                              )}
                            </div>
                            {row.scanned && (
                              <div className="flex items-center gap-1 mt-0.5">
                                <span className="text-[10.5px] truncate max-w-[140px]" style={{ color: 'var(--text-secondary)' }} title={row.buy_box_seller}>
                                  {row.buy_box_seller || 'Unknown'}
                                </span>
                                {row.buy_box_ours === true && (
                                  <span className="px-1.5 py-[1px] rounded border text-[9.5px] font-bold" style={toneStyle('success')}>Ours</span>
                                )}
                                {row.buy_box_ours === false && (
                                  <span className="px-1.5 py-[1px] rounded border text-[9.5px] font-bold" style={toneStyle('danger')}>Lost</span>
                                )}
                              </div>
                            )}
                          </td>
                          <td className="px-2.5 py-2 text-center whitespace-nowrap">
                            {row.scanned ? (
                              <div className="inline-flex items-center gap-1">
                                {pins.map((d, idx) => (
                                  <span
                                    key={idx}
                                    className="px-2 py-0.5 rounded-full border font-mono-num text-[10.5px] font-semibold"
                                    style={toneStyle(deliveryChipTone(d))}
                                    title={`${config.pincodes[idx]?.label || `Pin ${idx + 1}`}: ${pinTexts[idx] || (typeof d === 'number' ? `${d}d` : '—')}`}
                                  >
                                    {shortPinLabel(config.pincodes[idx]?.label, idx)} {typeof d === 'number' ? `${d}d` : '—'}
                                  </span>
                                ))}
                              </div>
                            ) : (
                              <span className="text-[11px]" style={{ color: 'var(--text-muted)' }}>Awaiting scan</span>
                            )}
                          </td>
                          <td className="px-3 py-2 text-right whitespace-nowrap">
                            <div className="inline-flex items-center gap-1.5" onClick={(e) => e.stopPropagation()}>
                              <a
                                href={`https://www.amazon.in/dp/${row.asin}`}
                                target="_blank"
                                rel="noreferrer"
                                className="px-2 py-1 rounded border text-[10.5px] font-semibold text-accent-text hover:opacity-80"
                                style={{ borderColor: 'var(--border-card)', backgroundColor: 'var(--bg-subtle)' }}
                              >
                                Amz
                              </a>
                              <a
                                href={scUrl(row)}
                                target="_blank"
                                rel="noreferrer"
                                className="inline-flex items-center gap-0.5 px-2 py-1 rounded border text-[10.5px] font-semibold hover:opacity-85"
                                style={toneStyle(row.status === 'suppressed' ? 'danger' : 'accent')}
                              >
                                {row.status === 'suppressed' ? 'Fix SC' : 'SC'}
                                <ExternalLink className="w-2.5 h-2.5" />
                              </a>
                            </div>
                          </td>
                        </tr>

                        {isExp && (
                          <tr style={{ backgroundColor: 'var(--bg-subtle)' }}>
                            <td colSpan={7} className="px-4 py-3 border-t" style={{ borderColor: 'var(--border-card)' }}>
                              <div className="grid grid-cols-3 gap-4 text-xs">
                                <div className="space-y-1">
                                  <div className="text-[10.5px] uppercase font-semibold" style={{ color: 'var(--text-muted)' }}>Channel Split (30d)</div>
                                  <div className="flex items-center gap-2 font-mono-num" style={{ color: 'var(--text-primary)' }}>
                                    <span className="inline-flex items-center gap-1">
                                      <ChannelLogo channel="flex" showLabel={false} />
                                      {formatCompactInr(row.flex_revenue_30d || 0)}
                                    </span>
                                    <span className="inline-flex items-center gap-1">
                                      <ChannelLogo channel="df" showLabel={false} />
                                      {formatCompactInr(row.df_revenue_30d || 0)}
                                    </span>
                                  </div>
                                  <div className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
                                    {row.orders_30d || 0} orders · {row.units_30d || 0} units
                                    {row.scanned_at ? ` · Scanned ${formatRelativeTime(row.scanned_at)}` : ''}
                                  </div>
                                </div>
                                <div className="space-y-1">
                                  <div className="text-[10.5px] uppercase font-semibold" style={{ color: 'var(--text-muted)' }}>Buy Box &amp; Price</div>
                                  <div style={{ color: 'var(--text-primary)' }}>
                                    Seller: <b>{row.buy_box_seller || 'Not scanned'}</b>
                                  </div>
                                  <div className="text-[11px] font-mono-num" style={{ color: 'var(--text-secondary)' }}>
                                    Live {formatInr(row.buy_box_price)} · 30d Avg {formatInr(row.avg_30d_price)}
                                    {typeof row.price_delta === 'number' && row.price_delta !== 0
                                      ? ` · Prev Δ ${row.price_delta > 0 ? '+' : ''}₹${row.price_delta}`
                                      : ''}
                                  </div>
                                </div>
                                <div className="space-y-1">
                                  <div className="text-[10.5px] uppercase font-semibold" style={{ color: 'var(--text-muted)' }}>Delivery Promises</div>
                                  {config.pincodes.map((pc, i) => (
                                    <div key={i} className="text-[11px] flex justify-between gap-2" style={{ color: 'var(--text-secondary)' }}>
                                      <span className="truncate">{pc.label} ({pc.pin}): {pinTexts[i] || '—'}</span>
                                      <span className="font-mono-num font-bold shrink-0" style={{ color: 'var(--text-primary)' }}>
                                        {typeof pins[i] === 'number' ? `${pins[i]}d` : '—'}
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
                  })}
                </tbody>
              </table>
            </div>
          </>
        )}
      </div>
    </div>
  );
};
