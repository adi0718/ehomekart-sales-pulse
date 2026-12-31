import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { isOrdersTabJob, isOrdersTabRun } from '../config/contracts';
import type { Session } from '@supabase/supabase-js';
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Loader2,
  Package,
  Play,
  RefreshCw,
  Server,
  ShieldAlert,
  ShieldCheck,
  Smartphone,
  X,
  ZoomIn,
} from 'lucide-react';
import type {
  AdsBudgetLog,
  OmsOrder,
  OpsAttentionItem,
  OpsJob,
  OpsRun,
  OpsScheduleRow,
  OpsWorker,
} from '../types';
import { FULL_WORKER_LANES, OMS_ONLY_MODE, OMS_ONLY_WORKER_LANES } from '../config/features';
import {
  fetchLastSyncOkByChannel,
  fetchLatestOrderSyncTime,
  fetchOpsAttentionFromSupabase,
  fetchOpsJobsForOrdersTab,
  fetchOpsRunsForOrdersTab,
  fetchOpsSchedulesFromSupabase,
  fetchOpsWorkersFromSupabase,
  isPrintQueueJob,
  isPrintQueueRun,
  supabase,
} from '../lib/supabase';
import { LiveRunnerBanner, type ActiveTriggerHint } from './LiveRunnerBanner';
const LazyLiveRunPanel = React.lazy(() =>
  import('./LiveRunPanel').then((m) => ({ default: m.LiveRunPanel }))
);
import { readSwrCache, writeSwrCache } from '../lib/swrCache';
import type { PortalReloginTarget } from './AmazonSessionModal';
import { OrdersNeedsAttention } from './OrdersNeedsAttention';
import { OrdersScheduleEditor, getSlotTime } from './OrdersScheduleEditor';
import type { OpsTimeSlot } from '../types';
import { OrdersJobHistory } from './OrdersJobHistory';
import { ChannelLogo } from './ChannelLogo';
import { formatIstTime, getIstDateStr, getIstHourMinute } from '../lib/logFilters';

export type ChannelKey = 'flex' | 'fc' | 'df' | 'flipkart';

function normalizeOrderChannelKey(raw: string | null | undefined): string {
  const c = (raw || '').trim().toLowerCase();
  if (!c) return '';
  if (c === 'sellerflex' || c === 'seller flex' || c === 'seller_flex') return 'sellerflex';
  if (c === 'flex' || c.includes('amazon flex') || c.includes('flex')) return 'flex';
  if (c === 'df' || c.includes('direct fulfillment') || c.includes('amazon df')) return 'df';
  if (c === 'fc' || c.includes('firstcry') || c.includes('first cry')) return 'fc';
  if (c === 'flipkart' || c === 'fk') return 'flipkart';
  return c;
}

function mergeNonSyncAndSync<T>(
  items: T[],
  isSync: (item: T) => boolean,
  sortFn: (a: T, b: T) => number,
  nonSyncLimit = 30,
  syncLimit = 15
): T[] {
  const sorted = [...items].sort(sortFn);
  const nonSync = sorted.filter((x) => !isSync(x)).slice(0, nonSyncLimit);
  const sync = sorted.filter((x) => isSync(x)).slice(0, syncLimit);
  return [...nonSync, ...sync].sort(sortFn);
}

interface DateSelection {
  today: boolean;
  tomorrow: boolean;
  future: boolean;
  future_date: string;
}

interface ChannelScheduleCfg {
  enabled: boolean;
  times: OpsTimeSlot[];
  dates: DateSelection;
}

interface OrderAutomationConfig {
  sellerflex_dates: DateSelection;
  channels: Record<ChannelKey, ChannelScheduleCfg>;
  kpi_snapshot: {
    updated_at: string | null;
    sellerflex?: {
      updated_at?: string;
      today?: number;
      tomorrow?: number;
      future?: number;
      prepull?: number;
      total?: number;
      future_dates?: { title: string; toBePicked: number; available: number }[];
    };
    oms_new?: Record<
      string,
      {
        total?: number;
        today?: number;
        tomorrow?: number;
        future?: number;
        unknown?: number;
        batches?: number;
      }
    >;
  };
  last_ran_slots?: Record<string, string>;
}

interface OrderProcessingTabProps {
  logs: AdsBudgetLog[];
  orders?: OmsOrder[];
  isLoading: boolean;
  isDemoMode: boolean;
  session: Session | null;
  onOpenPhoneLogin: (service?: PortalReloginTarget) => void;
  onRefreshLogs: () => void;
  onWorkflowDispatched?: () => void;
}

const CHANNEL_META: {
  key: ChannelKey;
  title: string;
  short: string;
  topBorder: string;
  pillCls: string;
  btnCls: string;
}[] = [
  {
    key: 'flex',
    title: 'Amazon Flex',
    short: 'Flex',
    topBorder: 'border-t-orange-500',
    pillCls: 'bg-accent-soft text-accent-text',
    btnCls: 'bg-accent hover:bg-orange-700 text-on-accent',
  },
  {
    key: 'df',
    title: 'Amazon DF',
    short: 'Amazon DF',
    topBorder: 'border-t-amber-500',
    pillCls: 'bg-warning-soft text-warning',
    btnCls: 'bg-warning hover:bg-amber-700 text-on-accent',
  },
  {
    key: 'fc',
    title: 'FirstCry (FC)',
    short: 'FirstCry',
    topBorder: 'border-t-pink-500',
    pillCls: 'bg-danger-soft text-danger',
    btnCls: 'bg-pink-600 hover:bg-pink-700 text-white',
  },
  {
    key: 'flipkart',
    title: 'Flipkart',
    short: 'Flipkart',
    topBorder: 'border-t-blue-500',
    pillCls: 'bg-accent-soft text-accent-text',
    btnCls: 'bg-accent hover:bg-accent/90 text-on-accent',
  },
];

function createDefaultConfig(): OrderAutomationConfig {
  return {
    sellerflex_dates: { today: true, tomorrow: false, future: false, future_date: '' },
    channels: {
      flex: {
        enabled: false,
        times: ['09:00', '11:00', '13:00', '13:45', '14:15', '14:45', '15:30', '15:45'],
        dates: { today: true, tomorrow: false, future: false, future_date: '' },
      },
      fc: {
        enabled: false,
        times: ['09:05'],
        dates: { today: true, tomorrow: true, future: false, future_date: '' },
      },
      df: {
        enabled: false,
        times: ['09:10', '13:00', '13:45'],
        dates: { today: true, tomorrow: true, future: false, future_date: '' },
      },
      flipkart: {
        enabled: false,
        times: ['09:15', '11:30', '13:45'],
        dates: { today: true, tomorrow: true, future: false, future_date: '' },
      },
    },
    kpi_snapshot: { updated_at: null, sellerflex: {}, oms_new: {} },
  };
}

function format12h(hhmm: string): string {
  const parts = hhmm.split(':');
  if (parts.length !== 2) return hhmm;
  let h = parseInt(parts[0], 10);
  const m = parts[1];
  if (Number.isNaN(h)) return hhmm;
  const ampm = h >= 12 ? 'PM' : 'AM';
  h = h % 12 || 12;
  return `${h}:${m} ${ampm}`;
}

function formatRelativeAge(iso: string | null | undefined, nowMs: number): string {
  if (!iso) return 'Never';
  const ms = new Date(iso).getTime();
  if (Number.isNaN(ms)) return 'Never';
  const mins = Math.max(0, Math.floor((nowMs - ms) / 60000));
  if (mins < 1) return 'just now';
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  const rem = mins % 60;
  return rem > 0 ? `${hrs}h ${rem}m ago` : `${hrs}h ago`;
}

function getNextSlotCountdown(
  times: OpsTimeSlot[],
  enabled: boolean,
  istHour: number,
  istMin: number
): { text: string; paused: boolean } {
  if (!enabled) return { text: 'Schedule paused', paused: true };
  if (!times || times.length === 0) return { text: 'No slots set', paused: false };
  const sorted = times.map((slot) => getSlotTime(slot)).filter(Boolean).sort();
  if (sorted.length === 0) return { text: 'No slots set', paused: false };
  const nowMin = istHour * 60 + istMin;
  const nowHm = `${String(istHour).padStart(2, '0')}:${String(istMin).padStart(2, '0')}`;
  const upcoming = sorted.find((t) => t > nowHm);
  if (!upcoming) return { text: `Next: ${format12h(sorted[0])} (Tmr)`, paused: false };
  const [uh, um] = upcoming.split(':').map((n) => parseInt(n, 10));
  const diffMin = Math.max(1, uh * 60 + um - nowMin);
  const dur =
    diffMin >= 60
      ? `${Math.floor(diffMin / 60)}h ${diffMin % 60}m`
      : `${diffMin}m`;
  return { text: `Next: ${format12h(upcoming)} · in ${dur}`, paused: false };
}

function describeSelectedDates(d: DateSelection): string {
  const parts: string[] = [];
  if (d.today) parts.push('Today');
  if (d.tomorrow) parts.push('Tomorrow');
  if (d.future) parts.push(d.future_date ? `Future (${d.future_date})` : 'Any Future Date');
  return parts.length > 0 ? parts.join(' + ') : 'None selected';
}

type ProofCropConfig = {
  /** Horizontal zoom relative to thumbnail width (1 = fit full width). */
  scale: number;
  /** Left offset in % of rendered image width (0 = left edge). */
  x: number;
  /** Top offset in % of rendered image height (0 = top edge). */
  y: number;
  /** Optional visible height slice in % of rendered image height (clips lower bands). */
  clipHeightPct?: number;
};

const PROOF_CROP_PRESETS: Record<ChannelKey, ProofCropConfig> = {
  // Left/upper Shipout time, Pending, New & Assigned columns
  flex: { scale: 1.85, x: 0, y: 26 },
  // Top DF - TODAY band only (NEW ORDERS, LABEL PRINTED / PACKED, SHIPPED, CANCELLED)
  df: { scale: 1.85, x: 0, y: 0, clipHeightPct: 34 },
  // Orange Pending Orders [ B2C : X & B2B : Y ] header + Scan Order ID strip
  fc: { scale: 1.62, x: 0, y: 0, clipHeightPct: 44 },
  // Both To Accept and To Pack count cards fit cleanly inside the frame (wide strip)
  flipkart: { scale: 3.0, x: 0, y: 0 },
};

function renderProofCrop(
  src: string,
  alt: string,
  crop: ProofCropConfig
): React.ReactNode {
  const hasClip = crop.clipHeightPct !== undefined && crop.clipHeightPct < 100;
  const imgStyle: React.CSSProperties = hasClip
    ? {
        position: 'absolute',
        left: 0,
        top: '50%',
        width: `${crop.scale * 100}%`,
        maxWidth: 'none',
        height: 'auto',
        display: 'block',
        transform: `translate(-${crop.x}%, -${(crop.clipHeightPct as number) / 2}%)`,
        clipPath: `inset(0 0 ${100 - (crop.clipHeightPct as number)}% 0)`,
      }
    : crop.y > 0
    ? {
        position: 'absolute',
        left: 0,
        top: 0,
        width: `${crop.scale * 100}%`,
        maxWidth: 'none',
        height: 'auto',
        display: 'block',
        transform: `translate(-${crop.x}%, -${crop.y}%)`,
      }
    : {
        width: `${crop.scale * 100}%`,
        maxWidth: 'none',
        height: 'auto',
        display: 'block',
        transform: `translate(-${crop.x}%, 0%)`,
      };

  return (
    <div className="w-full h-full flex items-center justify-start overflow-hidden relative bg-card">
      <img src={src} alt={alt} style={imgStyle} />
    </div>
  );
}

export const OrderProcessingTab: React.FC<OrderProcessingTabProps> = ({
  logs,
  orders = [],
  isLoading: _isLoading,
  isDemoMode,
  session,
  onOpenPhoneLogin,
  onRefreshLogs,
  onWorkflowDispatched,
}) => {
  const [config, setConfig] = useState<OrderAutomationConfig>(createDefaultConfig);
  const [hasGithubPat, setHasGithubPat] = useState<boolean>(true);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [autoPaused, setAutoPaused] = useState<boolean>(false);

  useEffect(() => {
    if (isDemoMode || !session?.access_token) return;
    fetch('/api/order-actions', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${session.access_token}`,
      },
      body: JSON.stringify({ action: 'get_auto_paused' }),
    })
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (d && typeof d.paused === 'boolean') setAutoPaused(d.paused);
      })
      .catch(() => {});
  }, [isDemoMode, session?.access_token]);
  const [pendingAction, setPendingAction] = useState<string | null>(null);
  const [pendingBaselineId, setPendingBaselineId] = useState<number>(0);
  const [dirtySchedule, setDirtySchedule] = useState<boolean>(false);
  const [cptDayView, setCptDayView] = useState<'today' | 'tomorrow'>('today');
  const [cptModal, setCptModal] = useState<{
    channelTitle: string;
    cptLabel: string;
    kind: 'New' | 'Done' | 'Cancelled' | 'All';
    orders: OmsOrder[];
  } | null>(null);
  const [copiedOid, setCopiedOid] = useState<string | null>(null);
  const [actionBanner, setActionBanner] = useState<{ tone: 'ok' | 'err'; text: string } | null>(null);
  const [activeTrigger, setActiveTrigger] = useState<ActiveTriggerHint | null>(null);
  const [opsRuns, setOpsRuns] = useState<OpsRun[]>([]);
  const [opsJobs, setOpsJobs] = useState<OpsJob[]>([]);
  const [opsWorkers, setOpsWorkers] = useState<OpsWorker[]>([]);
  const [attentionItems, setAttentionItems] = useState<OpsAttentionItem[]>([]);
  const [opsSchedules, setOpsSchedules] = useState<OpsScheduleRow[]>([]);
  const [lastOrderSyncAt, setLastOrderSyncAt] = useState<string | null>(null);
  const [syncOkByChannel, setSyncOkByChannel] = useState<Record<string, string | null>>({});
  const [portalAudit, setPortalAudit] = useState<{
    updated_at?: string | null;
    portals?: {
      flex?: {
        status?: string;
        updated_at?: string;
        proof_updated_at?: string;
        new_orders?: number;
        assigned_picklist?: number;
        missed_count?: number;
        unshipped_count?: number;
        note?: string;
        slots?: Array<{
          slot: string;
          countdown?: string;
          missed?: boolean;
          pending?: number;
          new?: number;
          assigned?: number;
          sidelined?: number;
          packed?: number;
          shipped?: number;
          cancelled?: number;
          total?: number;
        }>;
      };
      df?: {
        status?: string;
        updated_at?: string;
        proof_updated_at?: string;
        due_today?: number;
        due_tomorrow?: number;
        new_all?: number;
        all_new?: number;
        total_unshipped?: number;
        unshipped_count?: number;
        filtered_today?: boolean;
        note?: string;
      };
      flipkart?: {
        status?: string;
        updated_at?: string;
        proof_updated_at?: string;
        to_accept?: number;
        to_pack?: number;
        to_dispatch?: number;
        unshipped_count?: number;
        note?: string;
      };
      fc?: {
        status?: string;
        updated_at?: string;
        proof_updated_at?: string;
        pending?: number;
        b2c_count?: number;
        b2b_count?: number;
        b2b?: number;
        total?: number;
        unshipped_count?: number;
        note?: string;
      };
    };
  } | null>(null);
  const [realtimeStatus, setRealtimeStatus] = useState<string>('SUBSCRIBED');
  const [opsSnapshotStatus, setOpsSnapshotStatus] = useState<'loading' | 'ready' | 'error'>('loading');
  const [opsSnapshotError, setOpsSnapshotError] = useState<string | null>(null);
  const [opsSnapshotUpdatedAt, setOpsSnapshotUpdatedAt] = useState<number | null>(null);
  const opsFetchSeqRef = useRef<number>(0);
  const [nowTickMs, setNowTickMs] = useState<number>(() => Date.now());
  const [trackedJobId, setTrackedJobId] = useState<number | null>(null);
  const [busyCancelId, setBusyCancelId] = useState<number | null>(null);
  const [busyAttentionId, setBusyAttentionId] = useState<number | null>(null);
  const [loadingMoreJobs, setLoadingMoreJobs] = useState<boolean>(false);
  const [hasOlderJobs, setHasOlderJobs] = useState<boolean>(true);
  const [ordersOnly, setOrdersOnly] = useState<boolean>(false);
  const [busyOrdersOnly, setBusyOrdersOnly] = useState<boolean>(false);
  const [selectedOpsRunId, setSelectedOpsRunId] = useState<number | null>(null);
  const [pendingConfirm, setPendingConfirm] = useState<
    null | { kind: 'activate_sf' } | { kind: 'activate_chain' } | { kind: 'process_ch'; channel: ChannelKey }
  >(null);
  const configRevRef = useRef<number>(0);
  const saveInFlightRef = useRef<number>(0);
  const saveChainRef = useRef<Promise<void>>(Promise.resolve());
  const pendingMetaRef = useRef<{ mode: string; accountKw?: string } | null>(null);

  const loadConfig = useCallback(async () => {
    if (isDemoMode || !session?.access_token) return;
    if (saveInFlightRef.current > 0) return;
    const revAtStart = configRevRef.current;
    try {
      const resp = await fetch('/api/order-actions', {
        headers: { Authorization: `Bearer ${session.access_token}` },
      });
      if (!resp.ok) return;
      const data = await resp.json();
      if (typeof data?.ordersOnly === 'boolean') {
        setOrdersOnly(data.ordersOnly);
      }
      if (data?.config && revAtStart === configRevRef.current && saveInFlightRef.current === 0) {
        setConfig(data.config);
        setDirtySchedule(false);
        writeSwrCache('orders_config', {
          config: data.config,
          ordersOnly: Boolean(data?.ordersOnly),
          hasGithubPat: Boolean(data?.hasGithubPat),
        });
      }
      if (typeof data?.hasGithubPat === 'boolean') setHasGithubPat(data.hasGithubPat);
    } catch {
      // ignore blip
    }
  }, [isDemoMode, session]);

  const [proofUrls, setProofUrls] = useState<Record<string, string>>({});
  const [proofModal, setProofModal] = useState<{ ch: string; title: string; ts: string; url: string } | null>(null);
  const lastProofTsRef = useRef<Record<string, string>>({});

  useEffect(() => {
    if (isDemoMode || !session?.access_token || !portalAudit?.portals) return;
    let cancelled = false;
    const targets: Array<{ ch: 'flex' | 'df' | 'flipkart' | 'fc'; ts?: string }> = [
      { ch: 'flex', ts: portalAudit.portals.flex?.proof_updated_at },
      { ch: 'df', ts: portalAudit.portals.df?.proof_updated_at },
      { ch: 'flipkart', ts: portalAudit.portals.flipkart?.proof_updated_at },
      { ch: 'fc', ts: portalAudit.portals.fc?.proof_updated_at || portalAudit.portals.fc?.updated_at },
    ];
    for (const t of targets) {
      if (!t.ts || lastProofTsRef.current[t.ch] === t.ts) continue;
      lastProofTsRef.current[t.ch] = t.ts;
      fetch(`/api/order-actions?portal_proof=${t.ch}&t=${encodeURIComponent(t.ts)}`, {
        headers: { Authorization: `Bearer ${session.access_token}` },
      })
        .then((r) => (r.ok ? r.blob() : null))
        .then((blob) => {
          if (cancelled || !blob) return;
          const nextUrl = URL.createObjectURL(blob);
          setProofUrls((prev) => {
            if (prev[t.ch]) URL.revokeObjectURL(prev[t.ch]);
            return { ...prev, [t.ch]: nextUrl };
          });
        })
        .catch(() => {
          delete lastProofTsRef.current[t.ch];
        });
    }
    return () => {
      cancelled = true;
    };
  }, [isDemoMode, session?.access_token, portalAudit]);

  const loadPortalAudit = useCallback(async () => {
    if (isDemoMode || !session?.access_token) return;
    try {
      const resp = await fetch('/api/order-actions?portal_audit=1', {
        headers: { Authorization: `Bearer ${session.access_token}` },
      });
      if (!resp.ok) return;
      const data = await resp.json();
      if (data?.audit) {
        setPortalAudit(data.audit);
        writeSwrCache('orders_portal_audit', data.audit);
      }
    } catch {
      // ignore blip
    }
  }, [isDemoMode, session]);

  useEffect(() => {
    const cachedCfg = readSwrCache<{ config: typeof config; ordersOnly?: boolean; hasGithubPat?: boolean }>('orders_config');
    if (cachedCfg?.config && saveInFlightRef.current === 0) {
      setConfig(cachedCfg.config);
      if (typeof cachedCfg.ordersOnly === 'boolean') setOrdersOnly(cachedCfg.ordersOnly);
      if (typeof cachedCfg.hasGithubPat === 'boolean') setHasGithubPat(cachedCfg.hasGithubPat);
    }
    const cachedAudit = readSwrCache<typeof portalAudit>('orders_portal_audit');
    if (cachedAudit) setPortalAudit(cachedAudit);
    loadConfig();
    loadPortalAudit();
  }, [loadConfig, loadPortalAudit]);

  useEffect(() => {
    const id = setInterval(() => setNowTickMs(Date.now()), 15000);
    return () => clearInterval(id);
  }, []);

  useEffect(() => {
    if (isDemoMode || !session || !supabase) return;
    let mounted = true;
    const cachedSnap = readSwrCache<{
      runs: OpsRun[];
      jobs: OpsJob[];
      workers: OpsWorker[];
      attn: OpsAttentionItem[];
      scheds: OpsScheduleRow[];
      syncAt: string | null;
      byCh: Record<string, string | null>;
    }>('orders_snapshot');
    if (cachedSnap) {
      setOpsRuns(cachedSnap.runs);
      setOpsJobs(cachedSnap.jobs);
      setOpsWorkers(cachedSnap.workers);
      setAttentionItems(cachedSnap.attn);
      setOpsSchedules(cachedSnap.scheds);
      setLastOrderSyncAt(cachedSnap.syncAt);
      setSyncOkByChannel(cachedSnap.byCh);
      setOpsSnapshotStatus('ready');
    }

    const refetchOpsSnapshot = () => {
      const seq = ++opsFetchSeqRef.current;
      Promise.all([
        fetchOpsRunsForOrdersTab(30, 15, 48),
        fetchOpsJobsForOrdersTab(30, 15, 48),
        fetchOpsWorkersFromSupabase({ throwOnError: true }),
        fetchOpsAttentionFromSupabase('active_and_resolved', 40),
        fetchOpsSchedulesFromSupabase(),
        fetchLatestOrderSyncTime(),
        fetchLastSyncOkByChannel({ throwOnError: true }),
      ])
        .then(([runs, jobs, workers, attn, scheds, syncAt, byCh]) => {
          if (!mounted || seq !== opsFetchSeqRef.current) return;
          setOpsRuns(runs);
          setOpsJobs(jobs);
          setOpsWorkers(workers);
          setAttentionItems(attn);
          setOpsSchedules(scheds);
          setLastOrderSyncAt(syncAt);
          setSyncOkByChannel(byCh);
          setOpsSnapshotStatus('ready');
          setOpsSnapshotError(null);
          setOpsSnapshotUpdatedAt(Date.now());
          writeSwrCache('orders_snapshot', { runs, jobs, workers, attn, scheds, syncAt, byCh });
        })
        .catch((err: unknown) => {
          if (!mounted || seq !== opsFetchSeqRef.current) return;
          setOpsSnapshotStatus('error');
          setOpsSnapshotError(err instanceof Error ? err.message : 'Failed to load worker snapshot');
        });
    };

    refetchOpsSnapshot();

    const onVisChange = () => {
      if (document.visibilityState === 'visible') {
        refetchOpsSnapshot();
      }
    };
    document.addEventListener('visibilitychange', onVisChange);

    const channel = supabase
      .channel('live-ops-dashboard-orders')
      .on(
        'postgres_changes',
        { event: '*', schema: 'public', table: 'ops_runs' },
        (payload) => {
          const row = payload.new as OpsRun | undefined;
          if (!row?.id || isPrintQueueRun(row) || !isOrdersTabRun(row)) return;
          setOpsRuns((prev) =>
            mergeNonSyncAndSync(
              [row, ...prev.filter((r) => r.id !== row.id)],
              (r) => r.job_type === 'sync',
              (a, b) => new Date(b.started_at).getTime() - new Date(a.started_at).getTime(),
              30,
              15
            )
          );
          if (row.status === 'ok' || row.status === 'partial' || row.status === 'error') {
            if (saveInFlightRef.current === 0) loadConfig();
            if (row.channel === 'portal_audit' || row.job_type === 'sync') loadPortalAudit();
            onRefreshLogs();
            if (row.job_type === 'sync') {
              fetchLatestOrderSyncTime().then((ts) => {
                if (mounted && ts) setLastOrderSyncAt(ts);
              });
              fetchLastSyncOkByChannel().then((byCh) => {
                if (mounted) setSyncOkByChannel(byCh);
              });
            }
          }
        }
      )
      .on(
        'postgres_changes',
        { event: '*', schema: 'public', table: 'ops_jobs' },
        (payload) => {
          const row = payload.new as OpsJob | undefined;
          if (!row?.id || isPrintQueueJob(row) || !isOrdersTabJob(row)) return;
          setOpsJobs((prev) =>
            mergeNonSyncAndSync(
              [row, ...prev.filter((j) => j.id !== row.id)],
              (j) => j.type === 'sync',
              (a, b) => b.id - a.id,
              30,
              15
            )
          );
        }
      )
      .on(
        'postgres_changes',
        { event: '*', schema: 'public', table: 'ops_workers' },
        (payload) => {
          const row = payload.new as OpsWorker | undefined;
          if (!row?.host) return;
          setOpsWorkers((prev) => {
            const rest = prev.filter((w) => w.host !== row.host);
            return [row, ...rest].sort((a, b) => a.host.localeCompare(b.host));
          });
        }
      )
      .on(
        'postgres_changes',
        { event: '*', schema: 'public', table: 'ops_attention' },
        (payload) => {
          const row = payload.new as OpsAttentionItem | undefined;
          const oldRow = payload.old as { id?: number } | undefined;
          if (payload.eventType === 'DELETE' && oldRow?.id) {
            setAttentionItems((prev) => prev.filter((a) => a.id !== oldRow.id));
            return;
          }
          if (!row?.id) return;
          setAttentionItems((prev) => {
            const rest = prev.filter((a) => a.id !== row.id);
            const isAutoResolved =
              row.status === 'handled' && String(row.handled_by || '').startsWith('auto_resolved');
            if (row.status !== 'open' && row.status !== 'retrying' && !isAutoResolved) return rest;
            return [row, ...rest].sort((a, b) => b.id - a.id).slice(0, 45);
          });
        }
      )
      .on(
        'postgres_changes',
        { event: '*', schema: 'public', table: 'ops_schedule' },
        (payload) => {
          const row = payload.new as OpsScheduleRow | undefined;
          if (!row?.channel) return;
          setOpsSchedules((prev) => {
            const rest = prev.filter((s) => s.channel !== row.channel);
            return [...rest, row];
          });
          if (
            saveInFlightRef.current === 0 &&
            (row.channel === 'flex' || row.channel === 'fc' || row.channel === 'df' || row.channel === 'flipkart')
          ) {
            const chKey = row.channel as ChannelKey;
            setConfig((prev) => ({
              ...prev,
              channels: {
                ...prev.channels,
                [chKey]: {
                  enabled: Boolean(row.enabled),
                  times: Array.isArray(row.time_slots) ? row.time_slots : prev.channels[chKey].times,
                  dates: row.date_filter || prev.channels[chKey].dates,
                },
              },
            }));
          }
        }
      )
      .subscribe((status) => {
        if (!mounted) return;
        setRealtimeStatus(status);
        if (status === 'SUBSCRIBED') {
          refetchOpsSnapshot();
        }
      });
    return () => {
      mounted = false;
      document.removeEventListener('visibilitychange', onVisChange);
      supabase?.removeChannel(channel);
    };
  }, [isDemoMode, session, loadConfig, loadPortalAudit, onRefreshLogs]);

  const latestLogId = logs[0]?.id || 0;
  useEffect(() => {
    // Keep KPI cards synced whenever a new Realtime log row lands (only if no local save is in-flight)
    if (latestLogId > 0 && saveInFlightRef.current === 0) {
      loadConfig();
    }
    if (!pendingAction) return;
    const expected = pendingMetaRef.current;
    const newer = logs.find((l) => {
      if (l.id <= pendingBaselineId) return false;
      if (!expected) return true;
      if (l.mode !== expected.mode) return false;
      if (expected.accountKw) {
        return String(l.account_name || '').toLowerCase().includes(expected.accountKw);
      }
      return true;
    });
    if (newer) {
      setPendingAction(null);
      pendingMetaRef.current = null;
      setActionBanner({
        tone: newer.status === 'error' ? 'err' : 'ok',
        text: `Completed: ${newer.account_name} — ${newer.message || newer.budget_action}`,
      });
    }
  }, [latestLogId, logs, pendingAction, pendingBaselineId, loadConfig]);

  useEffect(() => {
    if (trackedJobId === null) return;
    const job = opsJobs.find((j) => j.id === trackedJobId);
    if (!job) return;
    if (['ok', 'partial', 'error', 'cancelled', 'missed'].includes(job.status)) {
      setTrackedJobId(null);
      setPendingAction(null);
      pendingMetaRef.current = null;
      onRefreshLogs();
      loadConfig();
    }
  }, [trackedJobId, opsJobs, onRefreshLogs, loadConfig]);

  const callOrderApi = async (
    actionKey: string,
    payload: Record<string, unknown>,
    opts?: { silentBanner?: boolean }
  ) => {
    if (isDemoMode || !session?.access_token) {
      setActionBanner({ tone: 'err', text: 'Sign in with live Supabase mode to trigger Office PC actions.' });
      return;
    }
    const maxIdBefore = logs.reduce((m, l) => Math.max(m, l.id || 0), 0);
    setBusyAction(actionKey);
    if (!opts?.silentBanner) setActionBanner(null);

    const guessWorkflow = (key: string) => {
      if (key.startsWith('sellerflex')) return 'sellerflex_pick.yml';
      if (key === 'oms_sync') return 'oms_sync.yml';
      return 'oms_order_process.yml';
    };
    const friendlyLabel = (key: string, p: Record<string, unknown>) => {
      if (key === 'sellerflex_inspect') return 'Sync Seller Flex Panel';
      if (key === 'sellerflex_activate') return 'Activate Seller Flex Picklist';
      if (key === 'flex_chain') return 'Activate & Process Seller Flex';
      if (key === 'scan_oms') return 'Refresh OMS Counts';
      if (key === 'refresh_counts') return 'Refresh Available Counts';
      if (key === 'oms_sync') return 'Sync Portals & Sales';
      const ch = String(p.channel || '').toUpperCase();
      return p.dry_run ? `Dry-Run Test (${ch})` : `Process ${ch} Orders`;
    };
    const startedNow = Date.now();
    if (actionKey !== 'save_config') {
      setActiveTrigger({
        key: actionKey,
        label: friendlyLabel(actionKey, payload),
        workflow: guessWorkflow(actionKey),
        startedAt: startedNow,
      });
    }

    try {
      const resp = await fetch('/api/order-actions', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${session.access_token}`,
        },
        body: JSON.stringify(payload),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        if (actionKey !== 'save_config') setActiveTrigger(null);
        setActionBanner({
          tone: 'err',
          text: data?.message || data?.error || `Request failed (HTTP ${resp.status})`,
        });
        return;
      }
      if (actionKey !== 'save_config' && (data?.workflow || data?.mode === 'queue')) {
        setActiveTrigger({
          key: actionKey,
          label: friendlyLabel(actionKey, payload),
          workflow: data?.workflow ? String(data.workflow) : undefined,
          mode: data?.mode === 'queue' ? 'queue' : 'github',
          jobId: typeof data?.jobId === 'number' ? data.jobId : undefined,
          startedAt: startedNow,
        });
      }
      if (data?.config) {
        setConfig(data.config);
        setDirtySchedule(false);
      }
      if (!opts?.silentBanner && data?.message) {
        setActionBanner({ tone: 'ok', text: data.message });
      }
      if (actionKey !== 'save_config') {
        const ch = String(payload.channel || '').toLowerCase();
        const chKw =
          ch === 'fc' || ch === 'firstcry'
            ? 'firstcry'
            : ch === 'df'
            ? 'df'
            : ch === 'flipkart' || ch === 'fk'
            ? 'flipkart'
            : ch === 'flex'
            ? 'flex'
            : undefined;
        pendingMetaRef.current = {
          mode: actionKey.startsWith('sellerflex') ? 'sellerflex_pick' : 'oms_process',
          accountKw: chKw,
        };
        setPendingBaselineId(maxIdBefore);
        setPendingAction(actionKey);
        if (typeof data?.jobId === 'number') {
          setTrackedJobId(data.jobId);
        }
      }
    } catch (err: unknown) {
      if (actionKey !== 'save_config') setActiveTrigger(null);
      setActionBanner({
        tone: 'err',
        text: err instanceof Error ? err.message : 'Network error.',
      });
    } finally {
      setBusyAction(null);
    }
  };

  const persistConfig = (
    nextCfg: OrderAutomationConfig,
    toastText?: string,
    opts?: { datesOnly?: boolean; changedChannel?: ChannelKey }
  ) => {
    const rev = ++configRevRef.current;
    setConfig(nextCfg);
    saveInFlightRef.current += 1;

    saveChainRef.current = saveChainRef.current
      .then(async () => {
        if (isDemoMode || !session?.access_token) return;
        const payloadBody: Record<string, unknown> = {
          action: 'save_config',
          sellerflex_dates: nextCfg.sellerflex_dates,
        };
        if (!opts?.datesOnly) {
          payloadBody.channels = opts?.changedChannel
            ? { [opts.changedChannel]: nextCfg.channels[opts.changedChannel] }
            : nextCfg.channels;
        }
        const resp = await fetch('/api/order-actions', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            Authorization: `Bearer ${session.access_token}`,
          },
          body: JSON.stringify(payloadBody),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) {
          setActionBanner({
            tone: 'err',
            text: data?.message || data?.error || `Save failed (HTTP ${resp.status})`,
          });
          return;
        }
        if (data?.config && rev === configRevRef.current) {
          setConfig(data.config);
          setDirtySchedule(false);
          if (toastText) setActionBanner({ tone: 'ok', text: toastText });
        }
      })
      .catch((err: unknown) => {
        setActionBanner({
          tone: 'err',
          text: err instanceof Error ? err.message : 'Network error saving config.',
        });
      })
      .finally(() => {
        saveInFlightRef.current = Math.max(0, saveInFlightRef.current - 1);
      });
  };

  const triggerSyncFlexPanel = () => {
    callOrderApi('sellerflex_inspect', {
      action: 'sellerflex_inspect',
      sellerflex_dates: {
        today: true,
        tomorrow: true,
        future: true,
        future_date: config.sellerflex_dates.future_date || '',
      },
    });
    onWorkflowDispatched?.();
  };

  const handleAttentionAction = async (
    attentionId: number,
    operation: 'mark_handled' | 'retry'
  ) => {
    if (isDemoMode || !session?.access_token) return;
    setBusyAttentionId(attentionId);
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
          operation,
        }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        setActionBanner({
          tone: 'err',
          text: data?.message || data?.error || `Attention action failed (HTTP ${resp.status})`,
        });
        return;
      }
      setAttentionItems((prev) => prev.filter((a) => a.id !== attentionId));
      setActionBanner({
        tone: 'ok',
        text: data?.message || (operation === 'retry' ? 'Retry queued.' : 'Marked as handled.'),
      });
      if (operation === 'retry' && data?.mode === 'queue') {
        setActiveTrigger({
          key: 'attention_retry',
          label: 'Attention Retry',
          mode: 'queue',
          jobId: typeof data?.jobId === 'number' ? data.jobId : undefined,
          startedAt: Date.now(),
        });
      }
    } catch (err: unknown) {
      setActionBanner({
        tone: 'err',
        text: err instanceof Error ? err.message : 'Network error.',
      });
    } finally {
      setBusyAttentionId(null);
    }
  };

  const handleToggleOrdersOnly = async () => {
    if (!session?.access_token) return;
    const nextVal = !ordersOnly;
    setBusyOrdersOnly(true);
    try {
      const resp = await fetch('/api/order-actions', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${session.access_token}`,
        },
        body: JSON.stringify({ action: 'set_orders_only', enabled: nextVal }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        setActionBanner({
          tone: 'err',
          text: data?.error || `Failed toggling Orders Only mode (HTTP ${resp.status})`,
        });
      } else {
        setOrdersOnly(Boolean(data?.ordersOnly));
        setActionBanner({
          tone: 'ok',
          text: data?.message || (nextVal ? 'Orders Only ON.' : 'Orders Only OFF.'),
        });
      }
    } catch (err: unknown) {
      setActionBanner({
        tone: 'err',
        text: err instanceof Error ? err.message : 'Network error.',
      });
    } finally {
      setBusyOrdersOnly(false);
    }
  };

  const handleCancelJob = async (jobId: number, restart = false) => {
    if (!session?.access_token) return;
    const msg = restart
      ? `Cancel job #${jobId} right now (even if running) and immediately start a fresh run?`
      : `Cancel job #${jobId} right now (even if running)?`;
    if (!window.confirm(msg)) return;
    setBusyCancelId(jobId);
    try {
      const resp = await fetch('/api/order-actions', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${session.access_token}`,
        },
        body: JSON.stringify({ action: 'cancel_job', job_id: jobId, ...(restart ? { restart: true } : {}) }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        setActionBanner({
          tone: 'err',
          text: data?.error || `Cancel failed (HTTP ${resp.status})`,
        });
      } else {
        const nowIso = new Date().toISOString();
        setActionBanner({
          tone: 'ok',
          text: data?.message || (restart ? `Cancelled job #${jobId} and queued restart.` : `Cancelled job #${jobId}.`),
        });
        setOpsJobs((prev) =>
          prev.map((j) => (j.id === jobId ? { ...j, status: 'cancelled', finished_at: nowIso } : j))
        );
        setOpsRuns((prev) =>
          prev.map((r) =>
            r.job_id === jobId && (r.status === 'queued' || r.status === 'running')
              ? { ...r, status: 'cancelled', current_step: 'cancelled by user', finished_at: nowIso }
              : r
          )
        );
        if (restart && typeof data?.restartedJobId === 'number') {
          setActiveTrigger({
            key: `restart_${data.restartedJobId}`,
            label: `Restarted #${data.restartedJobId}`,
            mode: 'queue',
            jobId: data.restartedJobId,
            startedAt: Date.now(),
          });
        }
      }
    } catch (err: unknown) {
      setActionBanner({
        tone: 'err',
        text: err instanceof Error ? err.message : 'Network error.',
      });
    } finally {
      setBusyCancelId(null);
    }
  };

  const now = new Date(nowTickMs);
  const todayIst = getIstDateStr(now);
  const { hour: istHour, minute: istMin } = getIstHourMinute(now);
  const nowHm = `${String(istHour).padStart(2, '0')}:${String(istMin).padStart(2, '0')}`;

  const sfSnap = config.kpi_snapshot?.sellerflex || {};
  const omsSnap = config.kpi_snapshot?.oms_new || {};

  const sfToday = sfSnap.today ?? 0;
  const sfTomorrow = sfSnap.tomorrow ?? 0;
  const sfFuture = sfSnap.future ?? 0;
  const sfTotal = sfSnap.total ?? sfToday + sfTomorrow + sfFuture;
  const sfUpdatedIso = sfSnap.updated_at || config.kpi_snapshot?.updated_at || null;

  const sfCheckedCount =
    (config.sellerflex_dates.today ? sfToday : 0) +
    (config.sellerflex_dates.tomorrow ? sfTomorrow : 0) +
    (config.sellerflex_dates.future ? sfFuture : 0);

  const onlineWorkers = useMemo(
    () =>
      opsWorkers.filter((w) => {
        const ms = new Date(w.last_heartbeat_at).getTime();
        return !Number.isNaN(ms) && nowTickMs - ms < 120000;
      }),
    [opsWorkers, nowTickMs]
  );

  const queuedWaitingJobs = useMemo(
    () =>
      opsJobs
        .filter((j) => j.status === 'queued')
        .slice()
        .sort((a, b) => b.priority - a.priority || a.id - b.id),
    [opsJobs]
  );

  const activeJobs = useMemo(
    () => opsJobs.filter((j) => j.status === 'queued' || j.status === 'running'),
    [opsJobs]
  );

  const canDispatch = onlineWorkers.length > 0 || hasGithubPat;

  const syncAgeInfo = useMemo(() => {
    const requiredChannels = OMS_ONLY_MODE ? ['oms'] : ['oms', 'flipkart', 'amazon_sc'];
    const chLabels: Record<string, string> = { oms: 'OMS', flipkart: 'Flipkart', amazon_sc: 'Amazon SC' };
    const ages: { ch: string; ms: number; ageMin: number }[] = [];
    for (const ch of requiredChannels) {
      const ts = syncOkByChannel[ch];
      const ms = ts ? new Date(ts).getTime() : 0;
      if (ms > 0 && !Number.isNaN(ms)) {
        ages.push({ ch, ms, ageMin: Math.max(0, Math.floor((nowTickMs - ms) / 60000)) });
      }
    }
    if (ages.length === 0) {
      if (opsSnapshotStatus === 'loading') {
        return {
          label: 'Checking sync...',
          title: 'Loading per-channel sync timestamps',
          cls: 'bg-subtle text-fg-2 border-line',
          dot: 'bg-fg-muted',
        };
      }
      if (opsSnapshotStatus === 'error') {
        return {
          label: 'Sync check error',
          title: opsSnapshotError || 'Failed to read sync status',
          cls: 'bg-warning-soft text-warning border-warning/35',
          dot: 'bg-warning',
        };
      }
    }
    const fmtAge = (m: number) => (m < 1 ? 'just now' : m < 60 ? `${m}m ago` : `${Math.floor(m / 60)}h ${m % 60}m ago`);
    const title = ages.length > 0
      ? ages.map((a) => `${chLabels[a.ch]}: ${fmtAge(a.ageMin)}`).join(' · ')
      : 'No per-channel sync runs recorded yet';

    let worstMs = 0;
    if (ages.length > 0) {
      worstMs = Math.min(...ages.map((a) => a.ms));
    } else {
      const latestSyncRun = opsRuns.find((r) => r.job_type === 'sync' && r.status === 'ok' && r.finished_at);
      const msA = lastOrderSyncAt ? new Date(lastOrderSyncAt).getTime() : 0;
      const msB = latestSyncRun?.finished_at ? new Date(latestSyncRun.finished_at).getTime() : 0;
      worstMs = Math.max(Number.isNaN(msA) ? 0 : msA, Number.isNaN(msB) ? 0 : msB);
    }
    if (!worstMs) {
      return {
        label: 'Never synced',
        title,
        cls: 'bg-danger-soft text-danger border-danger/35',
        dot: 'bg-danger',
      };
    }
    const isDayIst = istHour >= 8 && istHour < 22;
    const cadenceMap: Record<string, number> = isDayIst
      ? { oms: 30, flipkart: 45, amazon_sc: 60 }
      : { oms: 120, flipkart: 120, amazon_sc: 120 };
    const missingAny = ages.length < requiredChannels.length;
    const worstRatio = ages.reduce((mx, a) => {
      const cad = cadenceMap[a.ch] || 60;
      return Math.max(mx, a.ageMin / cad);
    }, 0);
    const worstAgeMin = ages.length > 0 ? Math.max(...ages.map((a) => a.ageMin)) : 0;
    const ageText = fmtAge(worstAgeMin);
    if (missingAny || worstRatio >= 2.2) {
      return {
        label: missingAny && ages.length === 0 ? 'Never synced' : `Stale sync (${missingAny ? 'missing channel' : ageText})`,
        title,
        cls: 'bg-danger-soft text-danger border-danger/35',
        dot: 'bg-danger',
      };
    }
    if (worstRatio < 1.3) {
      return {
        label: `Synced ${ageText}`,
        title,
        cls: 'bg-success-soft text-success border-success/35',
        dot: 'bg-success',
      };
    }
    return {
      label: `Synced ${ageText}`,
      title,
      cls: 'bg-warning-soft text-warning border-warning/35',
      dot: 'bg-warning',
    };
  }, [syncOkByChannel, lastOrderSyncAt, opsRuns, nowTickMs, istHour, opsSnapshotStatus, opsSnapshotError]);

  const portalSessionChips = useMemo(() => {
    const sixHoursMs = 6 * 3600 * 1000;
    const checkPortal = (
      label: string,
      attnChannels: string[],
      acctPrefixes: string[],
      runChannels: string[],
      reloginTarget: PortalReloginTarget | null
    ) => {
      const openAttn = attentionItems.find(
        (a) =>
          a.status === 'open' &&
          a.kind === 'session_expired' &&
          attnChannels.includes(String(a.channel || '').trim().toLowerCase())
      );
      const recentWaitLog = logs.find((l) => {
        const ms = new Date(l.run_at).getTime();
        if (Number.isNaN(ms) || nowTickMs - ms > sixHoursMs) return false;
        const acct = String(l.account_name || '').trim().toLowerCase();
        const msg = String(l.message || '').toLowerCase();
        return (
          (l.status === 'waiting_login' || msg.includes('session expired')) &&
          acctPrefixes.some((p) => acct.startsWith(p))
        );
      });
      const latestOkRun = opsRuns.find((r) => {
        if (r.status !== 'ok' || !r.finished_at) return false;
        const rch = String(r.channel || '').trim().toLowerCase();
        return runChannels.includes(rch);
      });
      const newerOkRun =
        latestOkRun &&
        (!recentWaitLog ||
          new Date(latestOkRun.finished_at!).getTime() > new Date(recentWaitLog.run_at).getTime());
      const bad = Boolean(openAttn) || (Boolean(recentWaitLog) && !newerOkRun);
      const verifiedLabel = latestOkRun?.finished_at
        ? `verified ${formatRelativeAge(latestOkRun.finished_at, nowTickMs)}`
        : undefined;
      return { label, bad, reloginTarget, verifiedLabel };
    };
    return [
      checkPortal('OMSGuru', ['omsguru', 'oms'], ['omsguru', 'oms'], ['omsguru', 'oms', 'df', 'fc', 'flex'], 'omsguru'),
      checkPortal('Seller Flex', ['sellerflex', 'seller flex'], ['seller flex', 'sellerflex', 'qnmp'], ['sellerflex'], 'sellerflex'),
      checkPortal('Amazon', ['amazon', 'amazon_ads', 'amazon_sc', 'ads'], ['amazon', 'ehomekart'], ['amazon_sc', 'amazon_ads'], 'amazon'),
      checkPortal('Flipkart (Local session)', ['flipkart'], ['flipkart'], ['flipkart'], null),
    ];
  }, [attentionItems, logs, opsRuns, nowTickMs]);

  const scheduleMeta = useMemo(() => {
    let bestAt: string | null = null;
    let bestBy: string | null = null;
    let bestMs = 0;
    for (const s of opsSchedules) {
      if (!s.updated_at) continue;
      const ms = new Date(s.updated_at).getTime();
      if (!Number.isNaN(ms) && ms >= bestMs) {
        bestMs = ms;
        bestAt = s.updated_at;
        bestBy = s.updated_by || null;
      }
    }
    return { updatedAt: bestAt, updatedBy: bestBy };
  }, [opsSchedules]);

  const todayLogs = useMemo(
    () => logs.filter((l) => l.run_date_ist === todayIst),
    [logs, todayIst]
  );

  const getPackedTodayCount = (needle: string) =>
    todayLogs
      .filter(
        (l) =>
          l.mode === 'oms_process' &&
          !l.dry_run &&
          l.status === 'success' &&
          String(l.account_name || '').toLowerCase().includes(needle)
      )
      .reduce((s, l) => s + (l.campaigns_count || 0), 0);

  const findActiveJobFor = (types: string[], channelKey: string): OpsJob | null =>
    activeJobs.find(
      (j) => types.includes(j.type) && normalizeOrderChannelKey(j.channel) === channelKey
    ) || null;

  const activeSfJob = findActiveJobFor(['pick', 'scan'], 'sellerflex') || findActiveJobFor(['pick'], 'flex');

  const getChannelLiveInfo = (channelKey: ChannelKey) => {
    const activeJob = findActiveJobFor(['process', 'scan'], channelKey);
    const activeRun = activeJob
      ? opsRuns.find((r) => r.job_id === activeJob.id) || null
      : opsRuns.find(
          (r) =>
            (r.status === 'running' || r.status === 'queued') &&
            r.job_type === 'process' &&
            normalizeOrderChannelKey(r.channel) === channelKey
        ) || null;

    const lastFinishedRun =
      opsRuns.find(
        (r) =>
          (r.status === 'ok' || r.status === 'partial' || r.status === 'error') &&
          r.job_type === 'process' &&
          normalizeOrderChannelKey(r.channel) === channelKey
      ) || null;

    let stateLabel = 'Idle';
    let stateCls = 'bg-subtle text-fg-2 border-line';
    let clickRun: OpsRun | null = lastFinishedRun;

    if (activeJob?.status === 'running' || activeRun?.status === 'running') {
      const stepTxt = activeRun?.current_step ? `: ${activeRun.current_step}` : '';
      stateLabel = `Running${stepTxt}`;
      stateCls = 'bg-accent-soft text-accent-text border-accent/35';
      clickRun = activeRun || lastFinishedRun;
    } else if (activeJob?.status === 'queued') {
      const pos = queuedWaitingJobs.findIndex((q) => q.id === activeJob.id) + 1;
      stateLabel = pos > 0 ? `Queued #${pos}` : 'Queued';
      stateCls = 'bg-warning-soft text-warning border-warning/35';
      clickRun = activeRun || lastFinishedRun;
    } else if (lastFinishedRun) {
      if (lastFinishedRun.status === 'ok') {
        stateLabel = 'Done';
        stateCls = 'bg-success-soft text-success border-success/35';
      } else if (lastFinishedRun.status === 'partial') {
        stateLabel = 'Partial';
        stateCls = 'bg-warning-soft text-warning border-warning/35';
      } else {
        stateLabel = 'Failed';
        stateCls = 'bg-danger-soft text-danger border-danger/35';
      }
    }

    let lastResultText = 'No runs yet';
    if (lastFinishedRun) {
      const hm = formatIstTime(lastFinishedRun.finished_at || lastFinishedRun.started_at);
      const pj = lastFinishedRun.progress_json || {};
      if (lastFinishedRun.status === 'error') {
        lastResultText = `${hm} · Failed`;
      } else if (lastFinishedRun.status === 'partial') {
        const packed = typeof pj.packed === 'number' ? pj.packed : null;
        const expected = typeof pj.expected === 'number' ? pj.expected : null;
        const newCnt = typeof pj.new === 'number' ? pj.new : 0;
        if (packed !== null && expected !== null) {
          lastResultText = `${hm} · ${packed} of ${expected}${newCnt > 0 ? ` · ${newCnt} stuck` : ''}`;
        } else {
          lastResultText = `${hm} · Partial`;
        }
      } else {
        const pjAny = pj as Record<string, unknown>;
        const lbls =
          typeof pjAny.processed_orders === 'number'
            ? pjAny.processed_orders
            : typeof pjAny.orders === 'number'
            ? pjAny.orders
            : typeof pj.label_pages === 'number'
            ? pj.label_pages
            : typeof pj.packed === 'number'
            ? pj.packed
            : typeof pjAny.matched === 'number'
            ? pjAny.matched
            : typeof pjAny.ready === 'number'
            ? pjAny.ready
            : null;
        lastResultText =
          lbls !== null
            ? lastFinishedRun.channel === 'flex'
              ? `${hm} · ${lbls} orders done ✓`
              : `${hm} · ${lbls} labels ✓`
            : lastFinishedRun.channel === 'flex'
            ? `${hm} · 0 orders done ✓`
            : `${hm} · Done ✓`;
      }
    } else {
      const chLog = logs.find((l) => {
        if (l.mode !== 'oms_process') return false;
        const acct = String(l.account_name || '').toLowerCase();
        if (channelKey === 'fc') return acct.includes('firstcry');
        if (channelKey === 'df') return acct.includes('df') || acct.includes('direct');
        return acct.includes(channelKey);
      });
      if (chLog) {
        lastResultText = `${formatIstTime(chLog.run_at)} · ${chLog.campaigns_count} ord`;
      }
    }

    return { activeJob, activeRun, lastFinishedRun, clickRun, stateLabel, stateCls, lastResultText };
  };

  const cptByChannel = useMemo(() => {
    const nowIstMs = Date.now() + 5.5 * 3600 * 1000;
    const todayStr = new Date(nowIstMs).toISOString().slice(0, 10);
    const tmrStr = new Date(nowIstMs + 24 * 3600 * 1000).toISOString().slice(0, 10);
    const targetDay = cptDayView === 'today' ? todayStr : tmrStr;
    const nowMinIst = new Date(nowIstMs).getUTCHours() * 60 + new Date(nowIstMs).getUTCMinutes();

    type CptRow = {
      key: string;
      label: string;
      sortMin: number;
      newCnt: number;
      doneCnt: number;
      cancelCnt: number;
      total: number;
      alert: boolean;
      newOrders: OmsOrder[];
      doneOrders: OmsOrder[];
      cancelOrders: OmsOrder[];
      allOrders: OmsOrder[];
    };
    const buckets: Record<ChannelKey, Map<string, CptRow>> = {
      flex: new Map(),
      df: new Map(),
      fc: new Map(),
      flipkart: new Map(),
    };

    const mapCh = (chName: string): ChannelKey | null => {
      const low = (chName || '').toLowerCase();
      if (low.includes('flex')) return 'flex';
      if (low.includes('direct') || low.includes(' df')) return 'df';
      if (low.includes('firstcry') || low.includes('first cry')) return 'fc';
      if (low.includes('flipkart')) return 'flipkart';
      return null;
    };

    const staleCutoffMs = 90 * 60 * 1000;
    const latestSyncByCh: Record<ChannelKey, number> = { flex: 0, df: 0, fc: 0, flipkart: 0 };
    for (const o of orders) {
      const ch = mapCh(o.channel_name);
      if (!ch || !o.synced_at) continue;
      const syMs = Date.parse(o.synced_at);
      if (!Number.isNaN(syMs) && syMs > latestSyncByCh[ch]) latestSyncByCh[ch] = syMs;
    }

    for (const o of orders) {
      if (!o.sla_date) continue;
      const ch = mapCh(o.channel_name);
      if (!ch) continue;
      const ms = Date.parse(o.sla_date);
      if (Number.isNaN(ms)) continue;
      const istDt = new Date(ms + 5.5 * 3600 * 1000);
      const dayStr = istDt.toISOString().slice(0, 10);
      if (dayStr !== targetDay) continue;

      const hr = istDt.getUTCHours();
      const mn = istDt.getUTCMinutes();
      const mins = hr * 60 + mn;

      let key: string;
      let label: string;
      let sortMin: number;
      if (ch === 'fc') {
        if (hr < 14) {
          key = 'fc_am';
          label = 'Before 2 PM';
          sortMin = 840;
        } else if (hr < 18) {
          key = 'fc_pm';
          label = '2–6 PM';
          sortMin = 1080;
        } else {
          key = 'fc_eve';
          label = 'After 6 PM';
          sortMin = 1439;
        }
      } else if (ch === 'flipkart') {
        // Flipkart has a single daily 2:00 PM CPT — merge any 2:00/2:05 PM jitter together.
        key = '14:00';
        label = '2:00 PM';
        sortMin = 840;
      } else {
        const hh12 = hr % 12 === 0 ? 12 : hr % 12;
        const ampm = hr >= 12 ? 'PM' : 'AM';
        key = `${String(hr).padStart(2, '0')}:${String(mn).padStart(2, '0')}`;
        label = `${hh12}:${String(mn).padStart(2, '0')} ${ampm}`;
        sortMin = mins;
      }

      const map = buckets[ch];
      let row = map.get(key);
      if (!row) {
        row = {
          key,
          label,
          sortMin,
          newCnt: 0,
          doneCnt: 0,
          cancelCnt: 0,
          total: 0,
          alert: false,
          newOrders: [],
          doneOrders: [],
          cancelOrders: [],
          allOrders: [],
        };
        map.set(key, row);
      }
      row.total += 1;
      row.allOrders.push(o);
      const st = (o.order_status || '').toLowerCase();
      if (st.includes('cancel')) {
        row.cancelCnt += 1;
        row.cancelOrders.push(o);
      } else if (st === 'new' || st === 'pending' || st === 'unfulfillable') {
        // Ignore stale 'New' rows left over from older order_date ranges not refreshed in the latest sync
        const syMs = o.synced_at ? Date.parse(o.synced_at) : 0;
        const isStale = latestSyncByCh[ch] > 0 && (!syMs || latestSyncByCh[ch] - syMs > staleCutoffMs);
        if (isStale) {
          row.doneCnt += 1;
          row.doneOrders.push(o);
        } else {
          row.newCnt += 1;
          row.newOrders.push(o);
        }
      } else {
        row.doneCnt += 1;
        row.doneOrders.push(o);
      }
      const liveChSnap = omsSnap?.[ch] || {};
      const liveDayNew = cptDayView === 'today' ? liveChSnap.today : liveChSnap.tomorrow;
      const liveConfirmsNew = typeof liveDayNew === 'number' ? liveDayNew > 0 : true;
      row.alert = cptDayView === 'today' && row.newCnt > 0 && liveConfirmsNew && row.sortMin <= nowMinIst + 20;
    }

    const out: Record<ChannelKey, CptRow[]> = { flex: [], df: [], fc: [], flipkart: [] };
    (['flex', 'df', 'fc', 'flipkart'] as ChannelKey[]).forEach((k) => {
      out[k] = Array.from(buckets[k].values()).sort((a, b) => a.sortMin - b.sortMin);
    });
    return out;
  }, [orders, cptDayView, omsSnap]);

  return (
    <div className="space-y-3">
      {/* 1. COMPACT SINGLE-ROW TOP SECTION — 4 CHANNEL CPT CARDS + RIGHT SYNC SIDEBAR */}
      <div className="grid grid-cols-1 xl:grid-cols-[minmax(0,1fr)_235px] gap-2.5 items-start">
        <div className="min-w-0">
      {/* 4. STEP 2 — PER-CHANNEL CARDS */}
      <section className="space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2 px-0.5">
          <div className="min-w-0">
            <h2 className="text-[11px] font-bold text-fg uppercase tracking-wide flex flex-wrap items-center gap-1.5">
              <Package className="w-3.5 h-3.5 text-accent-text shrink-0" />
              <span>Channel Orders &amp; CPT</span>
              <span className="inline-flex items-center px-1.5 py-0.5 rounded bg-subtle text-fg-2 font-mono-num text-[11px] font-semibold normal-case">
                TO_PRINT/{' '}
                {(() => {
                  const baseMs = nowTickMs + (istHour >= 16 ? 86400000 : 0);
                  const dStr = new Intl.DateTimeFormat('en-CA', {
                    timeZone: 'Asia/Kolkata',
                    year: 'numeric',
                    month: '2-digit',
                    day: '2-digit',
                  }).format(new Date(baseMs));
                  return istHour >= 16 ? `${dStr} (Tmr)` : `${dStr} (Today)`;
                })()}
              </span>
            </h2>
          </div>
          <div className="flex items-center gap-2 flex-wrap">
            <div className="inline-flex rounded-lg border border-line bg-card overflow-hidden text-[11px]">
              <button
                type="button"
                onClick={() => setCptDayView('today')}
                className={`px-2 py-0.5 font-semibold cursor-pointer ${
                  cptDayView === 'today' ? 'bg-accent text-on-accent' : 'text-fg-2 hover:bg-subtle'
                }`}
              >
                CPT Today
              </button>
              <button
                type="button"
                onClick={() => setCptDayView('tomorrow')}
                className={`px-2 py-0.5 font-semibold cursor-pointer ${
                  cptDayView === 'tomorrow' ? 'bg-accent text-on-accent' : 'text-fg-2 hover:bg-subtle'
                }`}
              >
                CPT Tmr
              </button>
            </div>
            {omsSnap && config.kpi_snapshot?.updated_at && (
              <span className="text-[11px] font-mono-num text-fg-muted">
                {formatIstTime(config.kpi_snapshot.updated_at)} ({formatRelativeAge(config.kpi_snapshot.updated_at, nowTickMs)})
              </span>
            )}
          </div>
        </div>

        <div className="flex flex-col gap-2.5">
          {CHANNEL_META.map((meta) => {
            const chCfg = config.channels[meta.key];
            const snap = omsSnap[meta.key] || {};
            const countdown = getNextSlotCountdown(chCfg.times, chCfg.enabled, istHour, istMin);
            const liveInfo = getChannelLiveInfo(meta.key);
            const procBusyKey = `oms_process_${meta.key}`;
            const isChBusy = liveInfo.activeJob !== null || busyAction !== null || !canDispatch;
            const isFailed = liveInfo.stateLabel.toLowerCase().includes('fail') || liveInfo.stateLabel.toLowerCase().includes('err');
            const packedToday =
              meta.key === 'df'
                ? getPackedTodayCount('df') + getPackedTodayCount('direct')
                : meta.key === 'fc'
                ? getPackedTodayCount('firstcry')
                : getPackedTodayCount(meta.key);

            const fl = portalAudit?.portals?.flex;
            const df = portalAudit?.portals?.df;
            const fk = portalAudit?.portals?.flipkart;
            const fc = portalAudit?.portals?.fc;

            const proofUrl = proofUrls[meta.key] || '';
            const proofTs =
              meta.key === 'flex'
                ? fl?.proof_updated_at || fl?.updated_at || portalAudit?.updated_at || ''
                : meta.key === 'df'
                ? df?.proof_updated_at || df?.updated_at || portalAudit?.updated_at || ''
                : meta.key === 'flipkart'
                ? fk?.proof_updated_at || fk?.updated_at || portalAudit?.updated_at || ''
                : meta.key === 'fc'
                ? fc?.proof_updated_at || fc?.updated_at || portalAudit?.updated_at || ''
                : '';

            const truthCells: { label: string; value: number; alert?: boolean }[] = OMS_ONLY_MODE
              ? (() => {
                  const omsToday = snap.today ?? 0;
                  const omsTomorrow = snap.tomorrow ?? 0;
                  const omsAll = snap.total ?? omsToday + omsTomorrow + (snap.future ?? 0);
                  return [
                    { label: 'Today', value: omsToday, alert: omsToday > 0 },
                    { label: 'Tomorrow', value: omsTomorrow, alert: omsTomorrow > 0 },
                    { label: 'All', value: omsAll, alert: omsAll > 0 },
                  ];
                })()
              : meta.key === 'flex'
                ? [
                    { label: 'New', value: fl?.new_orders ?? 0, alert: (fl?.new_orders ?? 0) > 0 },
                    { label: 'Assigned', value: fl?.assigned_picklist ?? 0, alert: (fl?.assigned_picklist ?? 0) > 0 },
                    { label: 'Packed', value: packedToday },
                  ]
                : meta.key === 'df'
                ? (() => {
                    const dfDueToday = df?.due_today ?? 0;
                    const dfDueTomorrow = df?.due_tomorrow ?? 0;
                    const dfNewAll = df?.new_all ?? df?.all_new ?? snap.total ?? 0;
                    return [
                      { label: 'Today', value: dfDueToday, alert: dfDueToday > 0 },
                      { label: 'Tomorrow', value: dfDueTomorrow, alert: dfDueTomorrow > 0 },
                      { label: 'All', value: dfNewAll, alert: dfNewAll > 0 },
                    ];
                  })()
                : meta.key === 'fc'
                ? (() => {
                    const fcB2c = fc?.b2c_count ?? fc?.pending ?? 0;
                    const fcB2b = fc?.b2b_count ?? fc?.b2b ?? 0;
                    const fcTotal = fc?.unshipped_count ?? fc?.total ?? fcB2c + fcB2b;
                    return [
                      { label: 'Pending B2C', value: fcB2c, alert: fcB2c > 0 },
                      { label: 'B2B', value: fcB2b, alert: fcB2b > 0 },
                      { label: 'Total', value: fcTotal },
                    ];
                  })()
                : [
                    { label: 'Accepted', value: fk?.to_accept ?? 0, alert: (fk?.to_accept ?? 0) > 0 },
                    { label: 'Packed', value: fk?.to_pack ?? 0, alert: (fk?.to_pack ?? 0) > 0 },
                    { label: 'Dispatch', value: fk?.to_dispatch ?? 0 },
                  ];

            const flexTotal =
              (fl?.new_orders ?? 0) + (fl?.assigned_picklist ?? 0) + packedToday;
            const lastProcessedText = liveInfo.lastResultText || 'No run yet';
            const statusLabel = liveInfo.activeJob
              ? liveInfo.stateLabel
              : proofTs
              ? `${isFailed ? 'FAILED' : 'DONE'} · ${formatIstTime(proofTs)} IST`
              : liveInfo.stateLabel;

            return (
              <div
                key={meta.key}
                className={`rounded-xl border border-line bg-card px-3.5 py-3 shadow-2xs grid grid-cols-1 ${
                  OMS_ONLY_MODE
                    ? 'lg:grid-cols-[165px_minmax(0,1.4fr)_minmax(0,1fr)_150px]'
                    : 'lg:grid-cols-[165px_230px_minmax(0,1.2fr)_minmax(0,0.95fr)_150px]'
                } gap-3 items-center min-w-0`}
              >
                {/* 1. Channel Logo + Status Pill */}
                <div className="flex flex-col items-start gap-2 min-w-0">
                  <ChannelLogo channel={meta.key} />
                  <button
                    type="button"
                    disabled={!liveInfo.clickRun}
                    onClick={() => liveInfo.clickRun && setSelectedOpsRunId(liveInfo.clickRun.id)}
                    title={liveInfo.clickRun ? 'Open Live Run Panel' : 'No run recorded yet'}
                    className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full border text-[11px] font-bold max-w-full truncate ${
                      isFailed
                        ? 'bg-danger-soft text-danger border-danger/35'
                        : liveInfo.activeJob
                        ? 'bg-accent-soft text-accent-text border-accent/35'
                        : 'bg-success-soft text-success border-success/35'
                    } ${liveInfo.clickRun ? 'cursor-pointer hover:opacity-85' : 'cursor-default'}`}
                  >
                    {liveInfo.activeJob?.status === 'running' && (
                      <Loader2 className="w-2.5 h-2.5 animate-spin shrink-0" />
                    )}
                    <span className="truncate font-mono-num">{statusLabel}</span>
                  </button>
                  {liveInfo.activeJob && (
                    <div className="text-[11px] text-accent-text truncate max-w-full">
                      Checking OMS · {liveInfo.activeRun?.current_step || 'processing...'}
                    </div>
                  )}
                </div>

                {/* 2. Centered Portal Proof Thumbnail */}
                {!OMS_ONLY_MODE && (
                  <div className="relative rounded-lg border border-line bg-subtle overflow-hidden w-full">
                    <div className="px-2 py-1 border-b border-line text-[11px] font-semibold text-fg-2 flex items-center justify-between gap-1">
                      <span className="truncate">
                        Portal Proof{proofTs ? ` · ${formatIstTime(proofTs)} IST` : ''}
                      </span>
                      <button
                        type="button"
                        disabled={busyAction !== null || !canDispatch}
                        onClick={(e) => {
                          e.stopPropagation();
                          callOrderApi(`portal_audit_${meta.key}`, {
                            action: 'portal_audit',
                            channels: [meta.key],
                          });
                        }}
                        title={`Refresh ${meta.title} portal audit only`}
                        className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded border border-line bg-card hover:bg-accent-soft text-[10px] font-semibold text-fg-2 hover:text-accent-text cursor-pointer disabled:opacity-50 shrink-0"
                      >
                        <RefreshCw className={`w-2.5 h-2.5 ${busyAction === `portal_audit_${meta.key}` ? 'animate-spin' : ''}`} />
                        Audit
                      </button>
                    </div>
                    <button
                      type="button"
                      disabled={!proofUrl}
                      onClick={() =>
                        proofUrl &&
                        setProofModal({
                          ch: meta.key,
                          title: `${meta.title} · Portal Proof`,
                          ts: proofTs,
                          url: proofUrl,
                        })
                      }
                      className="group w-full text-left hover:border-accent/50 transition-colors cursor-pointer disabled:cursor-default"
                    >
                      <div className="bg-card h-[84px] flex items-center justify-center overflow-hidden relative">
                        {proofUrl ? (
                          renderProofCrop(
                            proofUrl,
                            `${meta.title} portal proof`,
                            PROOF_CROP_PRESETS[meta.key]
                          )
                        ) : (
                          <span className="text-[11px] text-fg-muted px-2 text-center">
                            No screenshot yet
                          </span>
                        )}
                      </div>
                      {proofUrl && (
                        <div className="px-2 py-1 border-t border-line bg-subtle/80 flex items-center justify-end">
                          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-card border border-line text-[10px] font-semibold text-fg shadow-2xs group-hover:bg-accent group-hover:text-on-accent group-hover:border-accent transition-colors">
                            <ZoomIn className="w-3 h-3" />
                            View Full Proof
                          </span>
                        </div>
                      )}
                    </button>
                  </div>
                )}

                {/* 3. OMS Counts / Today's Portal Truth */}
                <div className="min-w-0 space-y-1.5">
                  <div className="text-[11px] font-bold text-fg-2">
                    {OMS_ONLY_MODE ? 'OMS Counts' : "Today's Portal Truth"}
                  </div>
                  <div
                    className={`grid gap-1.5 ${
                      truthCells.length === 2 ? 'grid-cols-2' : 'grid-cols-3'
                    }`}
                  >
                    {truthCells.map((cell) => (
                      <div
                        key={cell.label}
                        className={`rounded-lg border px-2 py-1.5 min-w-0 ${
                          cell.alert
                            ? 'border-danger/35 bg-danger-soft/50'
                            : 'border-line bg-subtle/60'
                        }`}
                      >
                        <div className="text-[10.5px] font-medium text-fg-muted truncate">
                          {cell.label}
                        </div>
                        <div
                          className={`text-lg font-extrabold font-mono-num leading-tight mt-0.5 ${
                            cell.alert ? 'text-danger' : 'text-fg'
                          }`}
                        >
                          {cell.value}
                        </div>
                      </div>
                    ))}
                  </div>
                  {!OMS_ONLY_MODE && meta.key === 'flex' && (
                    <div className="text-[11px] font-mono-num text-fg-muted">
                      Today&apos;s Total: <b className="text-fg">{flexTotal}</b>
                    </div>
                  )}
                </div>

                {/* 4. Process Timeline */}
                <div className="min-w-0 space-y-2 text-[11px]">
                  <div className="text-[11px] font-bold text-fg-2">Process Timeline</div>
                  {(() => {
                    const chFinRuns = opsRuns.filter(
                      (r) =>
                        r.job_type === 'process' &&
                        r.status === 'ok' &&
                        r.finished_at &&
                        (r.channel || '').toLowerCase() === meta.key
                    );
                    const chMatch = meta.key === 'fc' ? 'firstcry' : meta.key;
                    const chOrds = orders.filter((o) =>
                      String(o.channel_name || '').toLowerCase().includes(chMatch) && o.order_date
                    );
                    let sumMin = 0;
                    let cntMin = 0;
                    for (const o of chOrds.slice(0, 40)) {
                      const od = new Date(o.order_date!).getTime();
                      if (!Number.isFinite(od)) continue;
                      const matchRun = chFinRuns.find((r) => {
                        const fin = new Date(r.finished_at!).getTime();
                        return Number.isFinite(fin) && fin >= od && fin - od <= 24 * 3600 * 1000;
                      });
                      if (matchRun) {
                        sumMin += (new Date(matchRun.finished_at!).getTime() - od) / 60000;
                        cntMin += 1;
                      }
                    }
                    const avgLabel = cntMin > 0 ? `${Math.round(sumMin / cntMin)}m` : '—';
                    return (
                      <div className="text-[10px] font-mono-num text-fg-muted truncate">
                        Avg Order → Print: <b className="text-fg">{avgLabel}</b>
                      </div>
                    );
                  })()}
                  <div className="flex items-start gap-1.5 text-fg-2 min-w-0">
                    <Clock className="w-3.5 h-3.5 text-fg-muted shrink-0 mt-0.5" />
                    <div className="min-w-0">
                      <div className="font-semibold text-fg">
                        {isFailed ? 'Last Failed:' : 'Last processed:'}
                      </div>
                      <div
                        className="font-mono-num text-fg-muted truncate"
                        title={lastProcessedText}
                      >
                        {lastProcessedText}
                      </div>
                    </div>
                  </div>
                  <div className="flex items-start gap-1.5 text-fg-2 min-w-0">
                    <CheckCircle2 className="w-3.5 h-3.5 text-fg-muted shrink-0 mt-0.5" />
                    <div className="min-w-0">
                      <div className="font-semibold text-fg">Next Run:</div>
                      <div
                        className={`font-mono-num truncate ${
                          countdown.paused ? 'text-warning' : 'text-fg-muted'
                        }`}
                      >
                        {countdown.text}
                      </div>
                    </div>
                  </div>
                </div>

                {/* 5. Actions */}
                <div className="flex flex-col gap-1.5 min-w-0">
                  <div className="text-[11px] font-bold text-fg-2 hidden lg:block">Actions</div>
                  {(() => {
                    const dryRun = opsRuns.find(
                      (r) =>
                        r.job_type === 'process' &&
                        (r.channel || '').toLowerCase() === meta.key &&
                        Boolean((r.progress_json as Record<string, unknown> | undefined)?.dry_run)
                    );
                    const pj = (dryRun?.progress_json || {}) as Record<string, unknown>;
                    const wouldPack = Number(pj.matched ?? pj.would_pack ?? pj.ready ?? 0);
                    const skipped = Number(pj.skipped ?? pj.missing_dims ?? 0);
                    if (!dryRun || (wouldPack === 0 && skipped === 0)) return null;
                    return (
                      <div className="px-2 py-0.5 rounded-md border border-line bg-subtle text-[10px] font-mono-num text-fg-2 truncate">
                        Would pack: <b>{wouldPack}</b>{skipped > 0 ? <> | Skip: <b>{skipped}</b></> : null}
                      </div>
                    );
                  })()}
                  <button
                    type="button"
                    disabled={isChBusy}
                    onClick={() => setPendingConfirm({ kind: 'process_ch', channel: meta.key })}
                    className={`w-full min-h-[34px] rounded-lg px-2.5 py-1.5 text-[11.5px] font-bold cursor-pointer disabled:opacity-50 transition-colors truncate touch-manipulation ${
                      isFailed
                        ? 'bg-pink-600 hover:bg-pink-700 text-white'
                        : meta.btnCls
                    }`}
                  >
                    {liveInfo.activeJob
                      ? liveInfo.stateLabel
                      : busyAction === procBusyKey
                      ? 'Queuing...'
                      : isFailed
                      ? 'Retry Processing Today'
                      : 'Process Today'}
                  </button>
                  <button
                    type="button"
                    disabled={isChBusy}
                    onClick={() =>
                      callOrderApi(`${procBusyKey}_dry`, {
                        action: 'oms_process',
                        channel: meta.key,
                        dates: { today: true, tomorrow: false, future: false, future_date: '' },
                        dry_run: true,
                      })
                    }
                    className="w-full min-h-[32px] px-2.5 py-1 rounded-lg border border-line bg-subtle hover:bg-card disabled:opacity-50 text-[11.5px] font-semibold text-fg-2 cursor-pointer transition-colors touch-manipulation"
                  >
                    Dry Run
                  </button>
                  {liveInfo.activeJob && (
                    <div className="grid grid-cols-2 gap-1">
                      <button
                        type="button"
                        disabled={busyCancelId === liveInfo.activeJob.id}
                        onClick={() => handleCancelJob(liveInfo.activeJob!.id, false)}
                        title="Cancel this active run"
                        className="min-h-[28px] px-1.5 py-0.5 rounded-lg border border-danger/35 bg-danger-soft hover:opacity-90 disabled:opacity-50 text-[11px] font-semibold text-danger cursor-pointer transition-colors touch-manipulation"
                      >
                        {busyCancelId === liveInfo.activeJob.id ? '...' : 'Cancel'}
                      </button>
                      <button
                        type="button"
                        disabled={busyCancelId === liveInfo.activeJob.id}
                        onClick={() => handleCancelJob(liveInfo.activeJob!.id, true)}
                        title="Cancel this run and immediately start again"
                        className="min-h-[28px] px-1.5 py-0.5 rounded-lg border border-warning/35 bg-warning-soft hover:opacity-90 disabled:opacity-50 text-[11px] font-semibold text-warning cursor-pointer transition-colors touch-manipulation"
                      >
                        Restart
                      </button>
                    </div>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </section>
        </div>
        {/* RIGHT: ULTRA-COMPACT SYNC & WORKERS RAIL (responsive horizontal bar on mobile) */}
        <div className="space-y-2.5 min-w-0 xl:sticky xl:top-20">
        <aside className="bg-card rounded-xl border border-line p-2.5 shadow-2xs space-y-2 text-xs">
          <div className="flex items-center justify-between gap-2 pb-1.5 border-b border-line">
            <span className="font-bold text-fg text-[11.5px]">Sync &amp; Workers</span>
            {opsSnapshotStatus === 'loading' && opsWorkers.length === 0 ? (
              <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full border border-line bg-subtle text-fg-2 text-[11px] font-semibold">
                <Server className="w-2.5 h-2.5" /> Checking...
              </span>
            ) : opsSnapshotStatus === 'error' && opsWorkers.length === 0 ? (
              <span
                title={opsSnapshotError || 'Snapshot error'}
                className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full border border-warning/35 bg-warning-soft text-warning text-[11px] font-semibold"
              >
                <AlertTriangle className="w-2.5 h-2.5" /> Error
              </span>
            ) : onlineWorkers.length > 0 ? (
              <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full border border-success/35 bg-success-soft text-success text-[11px] font-semibold">
                <span className="w-1.5 h-1.5 rounded-full bg-success animate-pulse" />
                {onlineWorkers.some((w) => w.active_job_id !== null) ? 'Working' : 'Online'}
              </span>
            ) : (
              <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full border border-danger/35 bg-danger-soft text-danger text-[11px] font-semibold">
                Offline
              </span>
            )}
          </div>

          <div className="space-y-1">
            <div
              title={syncAgeInfo.title}
              className={`w-full inline-flex items-center justify-between gap-1.5 px-2 py-1 rounded-lg border text-[11px] font-semibold font-mono-num ${syncAgeInfo.cls}`}
            >
              <span className="inline-flex items-center gap-1.5 truncate">
                <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${syncAgeInfo.dot}`} />
                <span className="truncate">{syncAgeInfo.label}</span>
              </span>
              <span className="text-[11px] opacity-85 shrink-0">
                {config.kpi_snapshot?.updated_at ? formatIstTime(config.kpi_snapshot.updated_at) : ''}
              </span>
            </div>
            <button
              type="button"
              disabled={busyOrdersOnly || !canDispatch}
              onClick={handleToggleOrdersOnly}
              title="Pause background syncs, portal audits & ads so Orders and Print run immediately without waiting"
              className={`w-full flex items-center justify-between gap-1.5 px-2 py-1.5 rounded-lg border text-[11px] font-bold cursor-pointer disabled:opacity-50 transition-colors ${
                ordersOnly
                  ? 'border-warning/50 bg-warning-soft text-warning'
                  : 'border-line bg-subtle text-fg-2 hover:bg-card'
              }`}
            >
              <span>Orders Only Mode</span>
              <span
                className={`px-1.5 py-0.5 rounded text-[10px] font-extrabold ${
                  ordersOnly ? 'bg-warning text-white' : 'bg-card border border-line text-fg-muted'
                }`}
              >
                {busyOrdersOnly ? '...' : ordersOnly ? 'ON' : 'OFF'}
              </span>
            </button>
            {realtimeStatus !== 'SUBSCRIBED' && (
              <div className="text-[11px] text-warning bg-warning-soft border border-warning/35 rounded-md px-2 py-0.5 font-semibold">
                Realtime: {realtimeStatus}
              </div>
            )}
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 xl:grid-cols-1 gap-1">
            {portalSessionChips.map((chip) => {
              const syncKey =
                chip.label === 'OMSGuru'
                  ? 'oms'
                  : chip.label.startsWith('Flipkart')
                  ? 'flipkart'
                  : chip.label === 'Amazon'
                  ? 'amazon_sc'
                  : '';
              const exactIso = syncKey ? syncOkByChannel[syncKey] : '';
              return (
                <div
                  key={chip.label}
                  className={`flex items-center justify-between gap-1 px-2 py-1 rounded-lg border text-[11px] ${
                    chip.bad
                      ? 'bg-danger-soft text-danger border-danger/35'
                      : 'bg-subtle text-fg-2 border-line'
                  }`}
                >
                  <span className="inline-flex items-center gap-1 font-semibold truncate">
                    {chip.bad ? (
                      <ShieldAlert className="w-2.5 h-2.5 text-danger shrink-0" />
                    ) : (
                      <ShieldCheck className="w-2.5 h-2.5 text-success shrink-0" />
                    )}
                    <span className="truncate">{chip.label.replace(' (Local session)', '')}</span>
                  </span>
                  <span className="text-[11px] font-mono-num opacity-85 whitespace-nowrap">
                    {chip.bad && chip.reloginTarget ? (
                      <button
                        type="button"
                        onClick={() => onOpenPhoneLogin(chip.reloginTarget!)}
                        className="underline font-bold text-danger cursor-pointer"
                      >
                        Fix
                      </button>
                    ) : exactIso ? (
                      formatIstTime(exactIso)
                    ) : (
                      chip.verifiedLabel || '—'
                    )}
                  </span>
                </div>
              );
            })}
          </div>

          <div className="pt-1.5 border-t border-line grid grid-cols-2 xl:grid-cols-1 gap-1">
            {!OMS_ONLY_MODE && (
              <button
                type="button"
                disabled={busyAction !== null || !canDispatch}
                onClick={() => callOrderApi('portal_audit', { action: 'portal_audit', channels: ['flex', 'df', 'flipkart', 'fc'] })}
                className="w-full min-h-[34px] inline-flex items-center justify-center gap-1 px-2 py-1 rounded-lg bg-success-soft hover:bg-success-soft border border-success/35 text-[11px] font-semibold text-success cursor-pointer disabled:opacity-50 touch-manipulation"
              >
                <RefreshCw className={`w-3 h-3 shrink-0 ${busyAction === 'portal_audit' ? 'animate-spin' : ''}`} />
                <span className="truncate">{busyAction === 'portal_audit' ? 'Auditing' : 'Audit Portals'}</span>
              </button>
            )}
            <button
              type="button"
              disabled={busyAction !== null || !canDispatch}
              onClick={async () => {
                if (OMS_ONLY_MODE) {
                  if (
                    !window.confirm(
                      'Sync OMS counts & process all channels together?\n\n' +
                        '• OMS count sync (Today + new orders)\n' +
                        '• Flex (OMS User 1)\n' +
                        '• DF, FirstCry, Flipkart (OMS User 2)\n\n' +
                        'Channels with 0 orders due finish cleanly.'
                    )
                  ) {
                    return;
                  }
                  await callOrderApi('oms_sync', { action: 'oms_sync' });
                  const allChannels: ChannelKey[] = ['flex', 'df', 'fc', 'flipkart'];
                  for (const ch of allChannels) {
                    await callOrderApi(`oms_process_${ch}`, {
                      action: 'oms_process',
                      channel: ch,
                      dates: config.channels[ch].dates,
                    });
                  }
                  setActionBanner({
                    tone: 'ok',
                    text: 'Queued OMS count sync + Process All (Flex, DF, FirstCry, Flipkart).',
                  });
                  return;
                }
                const dueChannels: ChannelKey[] = [];
                if ((portalAudit?.portals?.flex?.new_orders ?? 0) > 0) dueChannels.push('flex');
                if ((portalAudit?.portals?.df?.due_today ?? 0) > 0) dueChannels.push('df');
                if (((portalAudit?.portals?.flipkart?.to_accept ?? 0) + (portalAudit?.portals?.flipkart?.to_pack ?? 0)) > 0) dueChannels.push('flipkart');
                if ((portalAudit?.portals?.fc?.b2c_count ?? portalAudit?.portals?.fc?.pending ?? 0) > 0) dueChannels.push('fc');
                if (dueChannels.length === 0) {
                  setActionBanner({ tone: 'ok', text: 'All channels show 0 pending orders in Portal Truth.' });
                  return;
                }
                if (!window.confirm(`Process all due channels now?\n\nChannels: ${dueChannels.map((c) => c.toUpperCase()).join(', ')}`)) {
                  return;
                }
                dueChannels.forEach((ch) => {
                  callOrderApi(`oms_process_${ch}`, {
                    action: 'oms_process',
                    channel: ch,
                    dates: config.channels[ch].dates,
                  });
                });
              }}
              className="w-full min-h-[34px] inline-flex items-center justify-center gap-1 px-2 py-1 rounded-lg bg-success-soft hover:bg-success-soft border border-success/35 text-[11px] font-semibold text-success cursor-pointer disabled:opacity-50 touch-manipulation"
              title={
                OMS_ONLY_MODE
                  ? 'Sync OMS counts and process Flex, DF, FirstCry & Flipkart together (0-due channels finish cleanly)'
                  : 'Queue oms_process only for channels with > 0 pending orders in Portal Truth'
              }
            >
              <CheckCircle2 className="w-3 h-3 shrink-0" />
              <span className="truncate">{OMS_ONLY_MODE ? 'Process All' : 'Process All Due'}</span>
            </button>
            <button
              type="button"
              disabled={busyAction !== null || !canDispatch}
              onClick={() => callOrderApi('oms_sync', { action: 'oms_sync' })}
              className="w-full min-h-[34px] inline-flex items-center justify-center gap-1 px-2 py-1 rounded-lg bg-accent-soft hover:bg-accent-soft border border-accent/35 text-[11px] font-semibold text-accent-text cursor-pointer disabled:opacity-50 touch-manipulation"
            >
              <RefreshCw className={`w-3 h-3 shrink-0 ${busyAction === 'oms_sync' ? 'animate-spin' : ''}`} />
              <span className="truncate">{busyAction === 'oms_sync' ? 'Syncing' : 'Sync All'}</span>
            </button>
            <button
              type="button"
              onClick={() => onOpenPhoneLogin('amazon')}
              className="w-full min-h-[34px] inline-flex items-center justify-center gap-1 px-2 py-1 rounded-lg bg-accent-soft hover:bg-accent-soft border border-accent/35 text-[11px] font-semibold text-accent-text cursor-pointer touch-manipulation"
            >
              <Smartphone className="w-3 h-3 shrink-0" />
              <span className="truncate">Re-Login</span>
            </button>
            <button
              type="button"
              disabled={busyAction !== null || !canDispatch}
              onClick={() => callOrderApi('health_check', { action: 'health_check' })}
              className="w-full min-h-[32px] inline-flex items-center justify-center gap-1 px-2 py-1 rounded-lg bg-subtle hover:bg-card border border-line text-[11px] font-semibold text-fg-2 cursor-pointer disabled:opacity-50 touch-manipulation"
              title="Fast zero-browser check: 8 lanes, locks, free RAM, Google Drive"
            >
              <Server className={`w-3 h-3 shrink-0 ${busyAction === 'health_check' ? 'animate-pulse' : ''}`} />
              <span className="truncate">Health Check</span>
            </button>
            <button
              type="button"
              disabled={busyAction !== null || !canDispatch}
              onClick={() => callOrderApi('clear_locks', { action: 'clear_locks' })}
              className="w-full min-h-[32px] inline-flex items-center justify-center gap-1 px-2 py-1 rounded-lg bg-subtle hover:bg-card border border-line text-[11px] font-semibold text-fg-2 cursor-pointer disabled:opacity-50 touch-manipulation"
              title="Remove stale unlocked .lock files (never breaks active jobs)"
            >
              <ShieldCheck className="w-3 h-3 shrink-0" />
              <span className="truncate">Clear Locks</span>
            </button>
            <button
              type="button"
              disabled={busyAction !== null || !canDispatch}
              onClick={async () => {
                const act = autoPaused ? 'resume_auto' : 'pause_auto';
                await callOrderApi(act, { action: act });
                setAutoPaused(!autoPaused);
              }}
              className={`w-full min-h-[32px] inline-flex items-center justify-center gap-1 px-2 py-1 rounded-lg border text-[11px] font-semibold cursor-pointer disabled:opacity-50 touch-manipulation ${
                autoPaused
                  ? 'bg-danger-soft border-danger/40 text-danger'
                  : 'bg-subtle hover:bg-card border-line text-fg-2'
              }`}
              title="Pause/resume scheduled orders & sync waves (print & manual stay live)"
            >
              <Clock className="w-3 h-3 shrink-0" />
              <span className="truncate">{autoPaused ? 'Resume Auto' : 'Pause Auto'}</span>
            </button>
            <button
              type="button"
              disabled={busyAction !== null || !canDispatch}
              onClick={() => {
                const count = (OMS_ONLY_MODE ? OMS_ONLY_WORKER_LANES : FULL_WORKER_LANES).length;
                if (window.confirm(`Restart all ${count} worker lanes on office-pc now? (No UAC / PowerShell needed.)`)) {
                  callOrderApi('restart_workers', { action: 'restart_workers' });
                }
              }}
              className="w-full min-h-[32px] inline-flex items-center justify-center gap-1 px-2 py-1 rounded-lg bg-warning-soft hover:bg-warning-soft border border-warning/35 text-[11px] font-semibold text-warning cursor-pointer disabled:opacity-50 touch-manipulation"
              title={`Remote zero-UAC restart of all ${(OMS_ONLY_MODE ? OMS_ONLY_WORKER_LANES : FULL_WORKER_LANES).length} lanes via restart_ops_worker_now.ps1`}
            >
              <RefreshCw className={`w-3 h-3 shrink-0 ${busyAction === 'restart_workers' ? 'animate-spin' : ''}`} />
              <span className="truncate">Restart Workers</span>
            </button>
          </div>

          {(() => {
            const laneNames = OMS_ONLY_MODE ? OMS_ONLY_WORKER_LANES : FULL_WORKER_LANES;
            const laneRows = laneNames.map(({ id, label }) => {
              const wk = opsWorkers.find((w) => w.host.endsWith(`:${id}`));
              const hb = wk?.last_heartbeat_at ? new Date(wk.last_heartbeat_at).getTime() : 0;
              const isOnline = Boolean(wk && hb > 0 && Date.now() - hb <= 120 * 1000 && wk.status !== 'offline');
              const state = !isOnline ? 'offline' : wk?.status === 'busy' || wk?.active_job_id ? 'busy' : 'idle';
              return { id, label, wk, state };
            });
            if (!laneRows.some((r) => r.wk)) return null;
            return (
              <div className="pt-1.5 border-t border-line space-y-1">
                <div className="flex items-center justify-between gap-1 px-0.5">
                  <div className="text-[10.5px] font-semibold text-fg-muted uppercase tracking-wide">
                    Worker Lanes ({laneNames.length})
                  </div>
                  {(() => {
                    const ramWk = opsWorkers.find(
                      (w) => typeof (w as unknown as { meta_json?: { ram_free_mb?: number } }).meta_json?.ram_free_mb === 'number'
                    );
                    const mb = ramWk
                      ? Number((ramWk as unknown as { meta_json?: { ram_free_mb?: number } }).meta_json?.ram_free_mb)
                      : NaN;
                    return (
                      <span className="text-[10px] font-mono-num text-fg-muted">
                        RAM: {Number.isFinite(mb) ? `${(mb / 1024).toFixed(1)} GB` : '—'}
                      </span>
                    );
                  })()}
                </div>
                {(() => {
                  const activeLaneSet = new Set<string>(
                    (OMS_ONLY_MODE ? OMS_ONLY_WORKER_LANES : FULL_WORKER_LANES).map((l) => l.id)
                  );
                  if (OMS_ONLY_MODE) activeLaneSet.add('background');
                  const anyActiveNeedsReload = opsWorkers.some((w) => {
                    const hb = w.last_heartbeat_at ? new Date(w.last_heartbeat_at).getTime() : 0;
                    if (!hb || nowTickMs - hb > 120_000 || w.status === 'offline') return false;
                    const lane = String(w.host || '').split(':')[1] || '';
                    if (OMS_ONLY_MODE && lane && !activeLaneSet.has(lane)) return false;
                    return Boolean(
                      (w as unknown as { meta_json?: { reload_recommended?: boolean } }).meta_json?.reload_recommended
                    );
                  });
                  return anyActiveNeedsReload ? (
                    <div
                      className="mb-1.5 px-2 py-1 rounded-md border text-[10px] font-semibold"
                      style={{
                        backgroundColor: 'var(--warning-soft, rgba(245,158,11,0.16))',
                        borderColor: 'color-mix(in srgb, var(--warning, #f59e0b) 40%, transparent)',
                        color: 'var(--warning, #b45309)',
                      }}
                    >
                      Code updated on disk — reload workers to activate latest fixes.
                    </div>
                  ) : null;
                })()}
                <div className="grid grid-cols-2 sm:grid-cols-4 xl:grid-cols-1 gap-1">
                  {laneRows.map(({ id, label, state }) => (
                    <div
                      key={id}
                      className="flex items-center justify-between gap-1 px-2 py-0.5 rounded-md border border-line bg-subtle text-[10.5px]"
                    >
                      <span className="font-semibold text-fg-2 capitalize truncate">{label}</span>
                      <span
                        className={`inline-flex items-center gap-1 font-mono-num font-semibold shrink-0 ${
                          state === 'busy'
                            ? 'text-warning'
                            : state === 'idle'
                            ? 'text-success'
                            : 'text-danger'
                        }`}
                      >
                        <span
                          className={`w-1.5 h-1.5 rounded-full ${
                            state === 'busy'
                              ? 'bg-warning animate-pulse'
                              : state === 'idle'
                              ? 'bg-success'
                              : 'bg-danger'
                          }`}
                        />
                        {state}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            );
          })()}
        </aside>
        </div>
      </div>

      {actionBanner && (
        <div
          className={`rounded-xl border px-4 py-2.5 text-xs flex items-center justify-between gap-2 ${
            actionBanner.tone === 'ok'
              ? 'bg-success-soft border-success/35 text-success'
              : 'bg-danger-soft border-danger/35 text-danger'
          }`}
        >
          <span>{actionBanner.text}</span>
          <button
            type="button"
            onClick={() => setActionBanner(null)}
            className="font-semibold underline cursor-pointer shrink-0"
          >
            Dismiss
          </button>
        </div>
      )}

      {/* 2. NEEDS ATTENTION BANNER (HIDDEN WHEN EMPTY) */}
      <OrdersNeedsAttention
        items={attentionItems}
        busyId={busyAttentionId}
        onAction={handleAttentionAction}
        onRelogin={(target) => onOpenPhoneLogin(target)}
      />

      {/* 5. COLLAPSED-BY-DEFAULT SCHEDULE EDITOR */}
      <OrdersScheduleEditor
        channels={config.channels}
        channelMeta={CHANNEL_META}
        nowHm={nowHm}
        hasActiveJob={activeJobs.length > 0}
        busy={busyAction !== null}
        dirty={dirtySchedule}
        updatedAt={scheduleMeta.updatedAt}
        updatedBy={scheduleMeta.updatedBy}
        onUpdateChannels={(nextChannels, toast) => {
          const changed = (['flex', 'df', 'fc', 'flipkart'] as ChannelKey[]).find(
            (k) => JSON.stringify(nextChannels[k]) !== JSON.stringify(config.channels[k])
          );
          persistConfig({ ...config, channels: nextChannels }, toast, changed ? { changedChannel: changed } : undefined);
        }}
        onSaveClick={() =>
          persistConfig(config, 'Saved channel schedules & date filters to Supabase.')
        }
      />

      {/* 6. WORKER STATUS & JOB HISTORY (grouped neatly below Schedule Editor) */}
      <LiveRunnerBanner
        session={session}
        isDemoMode={isDemoMode}
        category="orders"
        activeTrigger={activeTrigger}
        latestLog={logs[0] || null}
        opsRuns={opsRuns}
        opsJobs={opsJobs}
        opsWorkers={opsWorkers}
        onSelectOpsRun={(r) => setSelectedOpsRunId(r.id)}
        busyCancelId={busyCancelId}
        onCancelJob={handleCancelJob}
        onRunSettled={() => {
          onRefreshLogs();
          loadConfig();
        }}
        onClearTrigger={() => setActiveTrigger(null)}
      />

      {(() => {
        // Only show active in-flight Activate & Process chains; completed ones belong in Job History.
        const chainedPick = opsJobs.find((j) => {
          if (j.type !== 'pick' || !j.params?.chain_process) return false;
          if (!['queued', 'running', 'ok', 'partial'].includes(j.status)) return false;
          const child = opsJobs.find((c) => Number(c.params?.parent_job_id) === j.id);
          if (child) return child.status === 'queued' || child.status === 'running';
          return j.status === 'queued' || j.status === 'running';
        });
        if (!chainedPick) return null;
        const childFlex = opsJobs.find((j) => Number(j.params?.parent_job_id) === chainedPick.id);
        const phaseLabel =
          chainedPick.status === 'queued' || chainedPick.status === 'running'
            ? 'Activating in Seller Flex'
            : childFlex?.status === 'queued'
            ? 'Waiting for OMSGuru'
            : 'Processing in OMSGuru';
        return (
          <div className="rounded-xl border border-info/35 bg-info-soft px-3.5 py-2 text-xs text-info flex flex-wrap items-center justify-between gap-2">
            <span className="font-semibold">
              Activate &amp; Process #{chainedPick.id}{childFlex ? ` → #${childFlex.id}` : ''}:{' '}
              <span className="font-normal">{phaseLabel}</span>
            </span>
          </div>
        );
      })()}

      {/* 6. JOB HISTORY TABLE (REPLACES OLD RAW LOG TABLE) */}
      <OrdersJobHistory
        jobs={opsJobs}
        runs={opsRuns}
        onSelectRun={(r) => setSelectedOpsRunId(r.id)}
        busyCancelId={busyCancelId}
        onCancelJob={handleCancelJob}
        hasMore={hasOlderJobs}
        loadingMore={loadingMoreJobs}
        onLoadMore={async () => {
          if (loadingMoreJobs || isDemoMode || !session) return;
          setLoadingMoreJobs(true);
          try {
            const [olderRuns, olderJobs] = await Promise.all([
              fetchOpsRunsForOrdersTab(90, 45, null),
              fetchOpsJobsForOrdersTab(90, 45, null),
            ]);
            setOpsRuns((prev) => {
              const map = new Map<number, OpsRun>();
              for (const r of [...prev, ...olderRuns]) map.set(r.id, r);
              return Array.from(map.values()).sort(
                (a, b) => new Date(b.started_at).getTime() - new Date(a.started_at).getTime()
              );
            });
            setOpsJobs((prev) => {
              const map = new Map<number, OpsJob>();
              for (const j of [...prev, ...olderJobs]) map.set(j.id, j);
              return Array.from(map.values()).sort((a, b) => b.id - a.id);
            });
            setHasOlderJobs(olderJobs.length >= 90);
          } finally {
            setLoadingMoreJobs(false);
          }
        }}
      />

      {/* CONFIRMATION SHEET / MODAL FOR LIVE PACK & PICKLIST ACTIVATION */}
      {pendingConfirm && (
        <div className="fixed inset-0 z-50 bg-slate-900/50 backdrop-blur-[1px] flex items-end sm:items-center justify-center p-0 sm:p-4">
          <div className="w-full sm:max-w-md bg-card rounded-t-2xl sm:rounded-2xl border border-line shadow-xl p-4 sm:p-5 space-y-4">
            <div className="flex items-start justify-between gap-2">
              <div>
                <h3 className="text-sm font-bold text-fg">
                  {pendingConfirm.kind === 'activate_sf'
                    ? 'Confirm Seller Flex Picklist Activation'
                    : pendingConfirm.kind === 'activate_chain'
                    ? 'Confirm Activate & Process (Seller Flex → OMSGuru)'
                    : `Confirm ${
                        CHANNEL_META.find((m) => m.key === pendingConfirm.channel)?.title
                      } Processing`}
                </h3>
                <p className="text-xs text-fg-muted mt-0.5">
                  Review date tiles &amp; order counts before queueing a live run on the Office PC.
                </p>
              </div>
              <button
                type="button"
                onClick={() => setPendingConfirm(null)}
                className="p-1.5 rounded-lg text-fg-muted hover:text-fg-2 hover:bg-subtle cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {pendingConfirm.kind === 'activate_sf' || pendingConfirm.kind === 'activate_chain' ? (
              <div className="rounded-xl bg-accent-soft border border-accent/35 p-3 space-y-2 text-xs">
                <div className="font-bold text-accent-text">
                  Seller Flex Tiles Selected ({sfCheckedCount} orders):
                </div>
                <div className="flex flex-wrap gap-1.5 font-mono-num">
                  {config.sellerflex_dates.today && (
                    <span className="px-2 py-0.5 rounded bg-card border border-accent/35 text-accent-text font-semibold">
                      Today: {sfToday} ord
                    </span>
                  )}
                  {config.sellerflex_dates.tomorrow && (
                    <span className="px-2 py-0.5 rounded bg-card border border-accent/35 text-accent-text font-semibold">
                      Tomorrow: {sfTomorrow} ord
                    </span>
                  )}
                  {config.sellerflex_dates.future && (
                    <span className="px-2 py-0.5 rounded bg-card border border-accent/35 text-accent-text font-semibold">
                      {config.sellerflex_dates.future_date
                        ? `Future (${config.sellerflex_dates.future_date})`
                        : 'Any Future'}
                      : {sfFuture} ord
                    </span>
                  )}
                </div>
                <p className="text-[11px] text-accent-text">
                  Activates in Seller Flex now. OMSGuru can take 5–45+ min to show the batches. Processing waits briefly, then retries automatically for up to 90 min.
                </p>
              </div>
            ) : (
              (() => {
                const chKey = pendingConfirm.channel;
                const chCfg = config.channels[chKey];
                const snap = omsSnap[chKey] || {};
                const selectedCount =
                  (chCfg.dates.today ? snap.today ?? 0 : 0) +
                  (chCfg.dates.tomorrow ? snap.tomorrow ?? 0 : 0) +
                  (chCfg.dates.future ? snap.future ?? 0 : 0);
                return (
                  <div className="rounded-xl bg-accent-soft border border-accent/35 p-3 space-y-2 text-xs">
                    <div className="font-bold text-accent-text">
                      Matching OMSGuru SLA Buckets (~{selectedCount} new orders):
                    </div>
                    <div className="flex flex-wrap gap-1.5 font-mono-num">
                      {chCfg.dates.today && (
                        <span className="px-2 py-0.5 rounded bg-card border border-accent/35 text-accent-text font-semibold">
                          Today: {snap.today ?? 0}
                        </span>
                      )}
                      {chCfg.dates.tomorrow && (
                        <span className="px-2 py-0.5 rounded bg-card border border-accent/35 text-accent-text font-semibold">
                          Tomorrow: {snap.tomorrow ?? 0}
                        </span>
                      )}
                      {chCfg.dates.future && (
                        <span className="px-2 py-0.5 rounded bg-card border border-accent/35 text-accent-text font-semibold">
                          Future: {snap.future ?? 0}
                        </span>
                      )}
                    </div>
                    <p className="text-[11px] text-accent-text">
                      Selected Orders will be packed &amp; dispatched in OMSGuru and emitted to Drive{' '}
                      <span className="font-mono-num font-semibold">TO_PRINT/</span>.
                    </p>
                  </div>
                );
              })()
            )}

            <div className="flex items-center justify-end gap-2 pt-1">
              <button
                type="button"
                onClick={() => setPendingConfirm(null)}
                className="min-h-[42px] px-4 py-2 rounded-xl border border-line bg-card hover:bg-subtle text-xs font-semibold text-fg-2 cursor-pointer"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={() => {
                  const current = pendingConfirm;
                  setPendingConfirm(null);
                  if (current.kind === 'activate_sf') {
                    callOrderApi('sellerflex_activate', {
                      action: 'sellerflex_activate',
                      sellerflex_dates: config.sellerflex_dates,
                    });
                    onWorkflowDispatched?.();
                  } else if (current.kind === 'activate_chain') {
                    callOrderApi('flex_chain', {
                      action: 'flex_chain',
                      sellerflex_dates: config.sellerflex_dates,
                    });
                    onWorkflowDispatched?.();
                  } else {
                    const chKey = current.channel;
                    if (chKey === 'flex') {
                      callOrderApi('oms_process_flex', {
                        action: 'flex_chain',
                        sellerflex_dates: config.channels.flex.dates,
                      });
                    } else {
                      callOrderApi(`oms_process_${chKey}`, {
                        action: 'oms_process',
                        channel: chKey,
                        dates: config.channels[chKey].dates,
                        dry_run: false,
                      });
                    }
                    onWorkflowDispatched?.();
                  }
                }}
                className="min-h-[42px] px-5 py-2 rounded-xl bg-accent hover:bg-accent/90 text-on-accent text-xs font-bold shadow-xs cursor-pointer"
              >
                Confirm &amp; Run Now
              </button>
            </div>
          </div>
        </div>
      )}

      {cptModal && (
        <div
          className="fixed inset-0 z-50 bg-black/60 backdrop-blur-[1px] flex items-center justify-center p-3"
          onClick={() => setCptModal(null)}
        >
          <div
            className="w-full max-w-xl max-h-[85vh] rounded-2xl bg-card border border-line shadow-2xl overflow-hidden flex flex-col"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="px-4 py-3 border-b border-line flex items-center justify-between gap-2">
              <div>
                <h3 className="text-sm font-bold text-fg">
                  {cptModal.channelTitle} · {cptModal.cptLabel} CPT · {cptModal.kind} ({cptModal.orders.length})
                </h3>
                <p className="text-[11px] text-fg-muted">
                  {cptDayView === 'today' ? 'Today' : 'Tomorrow'} orders · exact last sync time shown per order
                </p>
              </div>
              <button
                type="button"
                onClick={() => setCptModal(null)}
                className="p-1.5 rounded-lg hover:bg-subtle text-fg-muted cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="p-3 overflow-y-auto space-y-2 text-xs">
              {cptModal.orders.map((o) => {
                const oid = o.channel_order_id || o.channel_sub_order_id;
                return (
                  <div
                    key={o.channel_sub_order_id}
                    className="rounded-lg border border-line bg-subtle p-2.5 space-y-1"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-mono-num font-bold text-fg">{oid}</span>
                      <div className="flex items-center gap-1.5">
                        <span className="px-1.5 py-0.5 rounded bg-accent-soft text-accent-text border border-accent/35 text-[11px] font-semibold">
                          {o.order_status}
                        </span>
                        <button
                          type="button"
                          onClick={() => {
                            navigator.clipboard?.writeText(oid).catch(() => {});
                            setCopiedOid(oid);
                            window.setTimeout(() => setCopiedOid(null), 1200);
                          }}
                          className="px-2 py-0.5 rounded border border-line bg-card text-[11px] font-semibold text-fg-2 hover:bg-subtle cursor-pointer"
                        >
                          {copiedOid === oid ? 'Copied' : 'Copy ID'}
                        </button>
                      </div>
                    </div>
                    <div className="text-[11px] text-fg-2">
                      SKU: <b className="font-mono-num">{o.product_sku_code || o.listing_sku_code || '—'}</b> · Qty{' '}
                      <b>{o.qty}</b> · ₹{Number(o.total || 0).toLocaleString('en-IN')}
                    </div>
                    <div className="flex flex-wrap items-center gap-x-2.5 gap-y-0.5 text-[11px] font-mono-num text-fg-muted">
                      <span>Ordered: {o.order_date ? formatIstTime(o.order_date) : '—'}</span>
                      <span>· SLA: {o.sla_date ? formatIstTime(o.sla_date) : '—'}</span>
                      <span>· Synced: {o.synced_at ? formatIstTime(o.synced_at) : '—'}</span>
                      {o.invoice_number && <span>· Inv: {o.invoice_number}</span>}
                      {o.shipment_tracker && <span>· AWB: {o.shipment_tracker}</span>}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      )}

      {!OMS_ONLY_MODE && proofModal && (
        <div
          className="fixed inset-0 z-50 bg-black/70 backdrop-blur-xs flex items-center justify-center p-4"
          onClick={() => setProofModal(null)}
        >
          <div
            className="bg-card rounded-xl border border-line shadow-2xl max-w-5xl w-full overflow-hidden"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between px-4 py-2.5 border-b border-line">
              <div className="text-sm font-bold text-fg">
                {proofModal.title} — Portal Proof{' '}
                {proofModal.ts && (
                  <span className="ml-2 text-xs font-mono-num font-normal text-fg-muted">
                    {formatIstTime(proofModal.ts)} IST
                  </span>
                )}
              </div>
              <button
                type="button"
                onClick={() => setProofModal(null)}
                className="px-2.5 py-1 rounded-lg border border-line text-xs font-semibold text-fg-2 hover:bg-subtle cursor-pointer"
              >
                Close
              </button>
            </div>
            <div className="p-2 bg-subtle max-h-[80vh] overflow-auto">
              <img
                src={proofModal.url}
                alt={`${proofModal.title} portal proof full view`}
                className="w-full h-auto rounded border border-line"
              />
            </div>
          </div>
        </div>
      )}

      {selectedOpsRunId !== null && (
        <React.Suspense fallback={null}>
          <LazyLiveRunPanel
            run={opsRuns.find((r) => r.id === selectedOpsRunId) || null}
            orders={orders}
            onClose={() => setSelectedOpsRunId(null)}
          />
        </React.Suspense>
      )}
    </div>
  );
};
