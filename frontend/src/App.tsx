import React, { Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { Session } from '@supabase/supabase-js';
import type { AdsBudgetLog, DashboardTab, DateRangePreset, OmsOrder, SkuCatalogItem, StatusFilterMode } from './types';
import {
  fetchAdsBudgetLogsFromSupabase,
  fetchOrdersFromSupabase,
  fetchSkuCatalogFromSupabase,
  isSupabaseConfigured,
  supabase,
  upsertSkuCatalogItem,
} from './lib/supabase';
import { parseOmsFile, SEEDED_SKUS } from './lib/omsParser';
import { isCancelledOrReturned } from './lib/formatters';
import { clearSwrCache } from './lib/swrCache';
import { AuthGate } from './components/AuthGate';
import { TopHeader, normalizeDashboardTheme, type DashboardTheme } from './components/TopHeader';
import { ChannelHero } from './components/ChannelHero';
import { KpiRow } from './components/KpiRow';
import { AnalyticsRow } from './components/AnalyticsRow';
import { SummaryStrip } from './components/SummaryStrip';
import { LatestOrdersFeed } from './components/LatestOrdersFeed';
import { SkuTable } from './components/SkuTable';
import { SkuModal } from './components/SkuModal';
const AdsBudgetLogTab = React.lazy(() =>
  import('./components/AdsBudgetLogTab').then((m) => ({ default: m.AdsBudgetLogTab }))
);
const OrderProcessingTab = React.lazy(() =>
  import('./components/OrderProcessingTab').then((m) => ({ default: m.OrderProcessingTab }))
);
const AllOrdersCptTab = React.lazy(() =>
  import('./components/AllOrdersCptTab').then((m) => ({ default: m.AllOrdersCptTab }))
);
import { OrdersPrintLogs } from './components/OrdersPrintLogs';
import { LiveRunnerBanner } from './components/LiveRunnerBanner';
const AccountingCsvTab = React.lazy(() =>
  import('./components/AccountingCsvTab').then((m) => ({ default: m.AccountingCsvTab }))
);
const AsinHealthTab = React.lazy(() =>
  import('./components/AsinHealthTab').then((m) => ({ default: m.AsinHealthTab }))
);

function mergeOrdersBySubId(prev: OmsOrder[], incoming: OmsOrder[], keepDays = 30): OmsOrder[] {
  const cutoffMs = Date.now() - keepDays * 86400 * 1000;
  const byId = new Map<string, OmsOrder>();
  const upsertFresher = (row: OmsOrder) => {
    const key = row?.channel_sub_order_id;
    if (!key) return;
    const existing = byId.get(key);
    if (!existing) {
      byId.set(key, row);
      return;
    }
    const existingSync = existing.synced_at ? new Date(existing.synced_at).getTime() : 0;
    const incomingSync = row.synced_at ? new Date(row.synced_at).getTime() : 0;
    if (!Number.isFinite(existingSync) || (Number.isFinite(incomingSync) && incomingSync >= existingSync)) {
      byId.set(key, row);
    }
  };
  for (const row of prev) upsertFresher(row);
  for (const row of incoming) upsertFresher(row);
  const out: OmsOrder[] = [];
  for (const row of byId.values()) {
    const t = row.order_date ? new Date(row.order_date).getTime() : NaN;
    if (Number.isFinite(t) && t < cutoffMs) continue;
    out.push(row);
  }
  out.sort((a, b) => {
    const ta = a.order_date ? new Date(a.order_date).getTime() : 0;
    const tb = b.order_date ? new Date(b.order_date).getTime() : 0;
    return tb - ta;
  });
  return out;
}

const SHOW_ACCOUNTING_CSV_TAB = import.meta.env.VITE_SHOW_ACCOUNTING_CSV === 'true';
import { OMS_ONLY_MODE, SHOW_ADS_TAB } from './config/features';
import { OrdersPrintQueue } from './components/OrdersPrintQueue';
import { isOrderProcessingLog } from './lib/logFilters';
import { AmazonSessionModal, type PortalReloginTarget } from './components/AmazonSessionModal';
import { AccessRequestsModal, type AccessRequestEntry } from './components/AccessRequestsModal';
import type { PortalProfitsData } from './lib/portalProfit';

function getIstDateString(date: Date): string {
  const istMs = date.getTime() + 5.5 * 3600 * 1000;
  return new Date(istMs).toISOString().slice(0, 10);
}

export function App() {
  const [session, setSession] = useState<Session | null>(null);
  const [authChecked, setAuthChecked] = useState(!isSupabaseConfigured);
  const [demoMode, setDemoMode] = useState(!isSupabaseConfigured);

  const [orders, setOrders] = useState<OmsOrder[]>([]);
  const [adsLogs, setAdsLogs] = useState<AdsBudgetLog[]>([]);
  const [activeTab, setActiveTab] = useState<DashboardTab>('sales');
  const [printQueueCount, setPrintQueueCount] = useState<number>(0);
  const [cptUrgentCount, setCptUrgentCount] = useState<number>(0);
  const [heroSuppressedCount, setHeroSuppressedCount] = useState<number>(0);
  const lastAutoOpenedUrgentKeyRef = useRef<string>('');
  const [profitUnlocked, setProfitUnlocked] = useState<boolean>(() => {
    try {
      return sessionStorage.getItem('ehk_profit_unlocked') === 'true';
    } catch {
      return false;
    }
  });
  const [skuCatalog, setSkuCatalog] = useState<Record<string, SkuCatalogItem>>(SEEDED_SKUS);
  const [isLoading, setIsLoading] = useState(true);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);

  const [datePreset, setDatePreset] = useState<DateRangePreset>(
    isSupabaseConfigured ? 'today' : 'all'
  );
  const [customStart, setCustomStart] = useState(() => getIstDateString(new Date()));
  const [customEnd, setCustomEnd] = useState(() => getIstDateString(new Date()));
  const [selectedChannel, setSelectedChannel] = useState<string>('ALL');
  const [selectedBrand, setSelectedBrand] = useState<string>('ALL');
  const [selectedCategory, setSelectedCategory] = useState<string>('ALL');
  const [unmappedOnly, setUnmappedOnly] = useState(false);
  const [statusMode, setStatusMode] = useState<StatusFilterMode>('active');
  const [theme, setTheme] = useState<DashboardTheme>(() =>
    normalizeDashboardTheme(localStorage.getItem('ehomekart_theme'))
  );
  const [editingSku, setEditingSku] = useState<SkuCatalogItem | null>(null);
  const [phoneLoginOpen, setPhoneLoginOpen] = useState(false);
  const [phoneLoginService, setPhoneLoginService] = useState<PortalReloginTarget>('amazon');
  const [accessModalOpen, setAccessModalOpen] = useState(false);
  const [authError, setAuthError] = useState<string | null>(null);
  const [isOwner, setIsOwner] = useState(false);
  const [hasFullOpsAccess, setHasFullOpsAccess] = useState(false);
  const [accessRequests, setAccessRequests] = useState<AccessRequestEntry[]>([]);
  const [allowedEmails, setAllowedEmails] = useState<string[]>([]);
  const [portalProfits, setPortalProfits] = useState<PortalProfitsData | null>(null);

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
    localStorage.setItem('ehomekart_theme', theme);
  }, [theme]);

  useEffect(() => {
    if (!supabase) return;
    supabase.auth.getSession().then(({ data }) => {
      setSession(data.session);
      setAuthChecked(true);
    });
    const { data: listener } = supabase.auth.onAuthStateChange((_event, newSession) => {
      setSession(newSession);
    });
    return () => listener.subscription.unsubscribe();
  }, []);

  const loadSampleZip = useCallback(async () => {
    setIsLoading(true);
    setErrorBanner(null);
    try {
      const resp = await fetch('/sample_orders.csv.zip');
      if (!resp.ok) {
        setIsLoading(false);
        return;
      }
      const blob = await resp.blob();
      const { orders: parsedOrders, skuCatalog: parsedSkus } = await parseOmsFile(
        blob,
        'sample_orders.csv.zip'
      );
      setOrders(parsedOrders);
      setSkuCatalog((prev) => ({ ...parsedSkus, ...prev }));
    } catch (err: unknown) {
      setErrorBanner(err instanceof Error ? err.message : 'Failed to load sample dataset');
    } finally {
      setIsLoading(false);
    }
  }, []);

  const refreshAdsLogsOnly = useCallback(async (limit = 20) => {
    if (!supabase || demoMode || !session) return;
    try {
      const fetchedAdsLogs = await fetchAdsBudgetLogsFromSupabase(limit);
      setAdsLogs((prev) => {
        if (limit >= 500 || prev.length === 0) return fetchedAdsLogs;
        const byId = new Map<number, AdsBudgetLog>();
        for (const row of [...fetchedAdsLogs, ...prev]) {
          if (row?.id && !byId.has(row.id)) byId.set(row.id, row);
        }
        return Array.from(byId.values())
          .sort((a, b) => new Date(b.run_at).getTime() - new Date(a.run_at).getTime())
          .slice(0, 500);
      });
    } catch {
      // Keep polling silently without flashing error banner
    }
  }, [demoMode, session]);

  const loadFromSupabase = useCallback(async () => {
    if (!supabase) return;
    const SKU_CACHE_KEY = 'ehk_sku_cache_v1';
    const ORDERS_CACHE_KEY = 'ehk_orders_fast_v1';

    // Paint instantly from cached SKUs + recent orders when available
    let usedCache = false;
    try {
      const cachedSkus = localStorage.getItem(SKU_CACHE_KEY);
      if (cachedSkus) {
        const parsed = JSON.parse(cachedSkus) as SkuCatalogItem[];
        if (Array.isArray(parsed) && parsed.length > 0) {
          const skuMap: Record<string, SkuCatalogItem> = { ...SEEDED_SKUS };
          for (const s of parsed) skuMap[s.product_sku_code] = s;
          setSkuCatalog(skuMap);
        }
      }
      const cachedOrders = localStorage.getItem(ORDERS_CACHE_KEY);
      if (cachedOrders) {
        const parsed = JSON.parse(cachedOrders) as OmsOrder[];
        if (Array.isArray(parsed) && parsed.length > 0) {
          setOrders(parsed);
          usedCache = true;
        }
      }
    } catch {
      // ignore cache errors
    }

    if (!usedCache) setIsLoading(true);
    setErrorBanner(null);

    try {
      // Stage 1: Fast boot (last 2 days + trimmed logs) so Today / Orders render in ~1s
      const [recentOrders, fetchedSkus, fastAdsLogs] = await Promise.all([
        fetchOrdersFromSupabase(2),
        fetchSkuCatalogFromSupabase(),
        fetchAdsBudgetLogsFromSupabase(120),
      ]);
      setOrders(recentOrders);
      setAdsLogs(fastAdsLogs);
      const skuMap: Record<string, SkuCatalogItem> = { ...SEEDED_SKUS };
      for (const s of fetchedSkus) {
        skuMap[s.product_sku_code] = s;
      }
      setSkuCatalog(skuMap);
      try {
        localStorage.setItem(SKU_CACHE_KEY, JSON.stringify(fetchedSkus));
        localStorage.setItem(ORDERS_CACHE_KEY, JSON.stringify(recentOrders.slice(0, 400)));
      } catch {
        // ignore quota errors
      }
      setIsLoading(false);

      // Stage 2: Backfill full 30d order history & 500 logs silently in background
      Promise.all([
        fetchOrdersFromSupabase(30),
        fetchAdsBudgetLogsFromSupabase(500),
      ])
        .then(([fullOrders, fullLogs]) => {
          setOrders((prev) => mergeOrdersBySubId(prev, fullOrders, 30));
          setAdsLogs(fullLogs);
        })
        .catch(() => {
          // Keep Stage 1 data live if background backfill hits a transient blip
        });
    } catch (err: unknown) {
      setErrorBanner(err instanceof Error ? err.message : 'Failed to fetch from Supabase');
      setIsLoading(false);
    }
  }, []);

  const refreshRecentOrdersOnly = useCallback(async () => {
    try {
      const recent = await fetchOrdersFromSupabase(1);
      setOrders((prev) => mergeOrdersBySubId(prev, recent, 30));
    } catch {
      // Keep existing 30d orders intact on transient realtime error
    }
  }, []);

  useEffect(() => {
    if (!authChecked) return;
    if (demoMode) {
      loadSampleZip();
    } else if (session) {
      loadFromSupabase();
    } else {
      setIsLoading(false);
    }
  }, [authChecked, demoMode, session, loadSampleZip, loadFromSupabase]);

  useEffect(() => {
    if (demoMode || !supabase || !session) return;
    let ordersDebounceTimer: ReturnType<typeof setTimeout> | null = null;
    let logsDebounceTimer: ReturnType<typeof setTimeout> | null = null;
    const channel = supabase
      .channel('live-oms-orders')
      .on(
        'postgres_changes',
        { event: '*', schema: 'public', table: 'oms_orders' },
        () => {
          if (typeof document !== 'undefined' && document.hidden) return;
          if (ordersDebounceTimer) clearTimeout(ordersDebounceTimer);
          ordersDebounceTimer = setTimeout(() => {
            refreshRecentOrdersOnly();
          }, 5000);
        }
      )
      .on(
        'postgres_changes',
        { event: '*', schema: 'public', table: 'ads_budget_logs' },
        () => {
          if (typeof document !== 'undefined' && document.hidden) return;
          if (logsDebounceTimer) clearTimeout(logsDebounceTimer);
          logsDebounceTimer = setTimeout(() => {
            refreshAdsLogsOnly(20);
          }, 3000);
        }
      )
      .subscribe();

    return () => {
      if (ordersDebounceTimer) clearTimeout(ordersDebounceTimer);
      if (logsDebounceTimer) clearTimeout(logsDebounceTimer);
      supabase?.removeChannel(channel);
    };
  }, [demoMode, session, refreshRecentOrdersOnly, refreshAdsLogsOnly]);

  const handleUploadFile = async (file: File) => {
    setIsLoading(true);
    setErrorBanner(null);
    try {
      const { orders: parsedOrders, skuCatalog: parsedSkus } = await parseOmsFile(file, file.name);
      setOrders(parsedOrders);
      setSkuCatalog((prev) => ({ ...parsedSkus, ...prev }));
      setDatePreset('all');
      setSelectedChannel('ALL');
    } catch (err: unknown) {
      setErrorBanner(err instanceof Error ? err.message : 'Failed to parse uploaded file');
    } finally {
      setIsLoading(false);
    }
  };

  const handleSaveSku = async (updated: SkuCatalogItem) => {
    if (!demoMode && supabase && session) {
      await upsertSkuCatalogItem(updated);
    }
    setSkuCatalog((prev) => ({
      ...prev,
      [updated.product_sku_code]: updated,
    }));
  };

  const lastSyncedAt = useMemo(() => {
    let maxTs: string | null = null;
    for (const o of orders) {
      if (o.synced_at && (!maxTs || o.synced_at > maxTs)) {
        maxTs = o.synced_at;
      }
    }
    return maxTs;
  }, [orders]);

  const activeWaitingLoginLog = useMemo(() => {
    const nowMs = Date.now();
    return (
      adsLogs.find(
        (l) =>
          l.mode === 'relogin' &&
          l.status === 'waiting_login' &&
          nowMs - new Date(l.run_at).getTime() < 5 * 60 * 1000
      ) || null
    );
  }, [adsLogs]);

  const latestReloginError = useMemo(() => {
    return (
      adsLogs.find((l) => l.mode === 'relogin' && l.status === 'error') || null
    );
  }, [adsLogs]);

  const onlyAdsLogs = useMemo(
    () => adsLogs.filter((l) => !isOrderProcessingLog(l)),
    [adsLogs]
  );

  const orderProcessLogs = useMemo(
    () => adsLogs.filter(isOrderProcessingLog),
    [adsLogs]
  );

  const amazonSessionNeedsRefresh = useMemo(() => {
    const latest = onlyAdsLogs.find((l) => !l.dry_run);
    if (!latest || latest.status !== 'error') return false;
    const msg = (latest.message || '').toLowerCase();
    return msg.includes('expired') || msg.includes('sign in') || msg.includes('session');
  }, [onlyAdsLogs]);

  const omsSessionNeedsRefresh = useMemo(() => {
    const latestOmsAlert = adsLogs.find((l) => l.mode === 'oms_alert');
    if (!latestOmsAlert || latestOmsAlert.status !== 'error') return false;
    const latestOmsLogin = adsLogs.find(
      (l) => l.mode === 'relogin' && l.status === 'success' && (l.account_name === 'OMSGuru' || l.rule_label.includes('OMSGuru'))
    );
    if (latestOmsLogin && latestOmsLogin.run_at > latestOmsAlert.run_at) return false;
    return Date.now() - new Date(latestOmsAlert.run_at).getTime() < 12 * 3600 * 1000;
  }, [adsLogs]);

  const dateFilteredOrders = useMemo(() => {
    const cleanOrders = orders.filter((o) => !/^S\d{2}-/i.test((o.channel_order_id || '').trim()));
    if (datePreset === 'all') return cleanOrders;

    const now = new Date();
    const todayStr = getIstDateString(now);
    const yesterdayStr = getIstDateString(new Date(now.getTime() - 86400000));
    const sevenDaysAgoStr = getIstDateString(new Date(now.getTime() - 6 * 86400000));
    const fifteenDaysAgoStr = getIstDateString(new Date(now.getTime() - 14 * 86400000));
    const thirtyDaysAgoStr = getIstDateString(new Date(now.getTime() - 29 * 86400000));

    return cleanOrders.filter((o) => {
      if (!o.order_date) return false;
      const ordDateStr = getIstDateString(new Date(o.order_date));
      if (datePreset === 'today') return ordDateStr === todayStr;
      if (datePreset === 'yesterday') return ordDateStr === yesterdayStr;
      if (datePreset === '7d') return ordDateStr >= sevenDaysAgoStr && ordDateStr <= todayStr;
      if (datePreset === '15d') return ordDateStr >= fifteenDaysAgoStr && ordDateStr <= todayStr;
      if (datePreset === '30d') return ordDateStr >= thirtyDaysAgoStr && ordDateStr <= todayStr;
      if (datePreset === 'custom') {
        return ordDateStr >= customStart && ordDateStr <= customEnd;
      }
      return true;
    });
  }, [orders, datePreset, customStart, customEnd]);

  const adsLogsTodayCount = useMemo(() => {
    const todayStr = getIstDateString(new Date());
    return onlyAdsLogs.filter((l) => l.run_date_ist === todayStr && !l.dry_run && l.status === 'success').length;
  }, [onlyAdsLogs]);

  const orderLogsTodayCount = useMemo(() => {
    const todayStr = getIstDateString(new Date());
    return orderProcessLogs.filter((l) => l.run_date_ist === todayStr && !l.dry_run && l.status === 'success').length;
  }, [orderProcessLogs]);

  const channelOptions = useMemo(() => {
    const base =
      statusMode === 'active'
        ? dateFilteredOrders.filter((o) => !isCancelledOrReturned(o.order_status))
        : dateFilteredOrders;
    const map = new Map<string, number>();
    for (const o of base) {
      const ch = o.channel_name || 'Unknown';
      map.set(ch, (map.get(ch) || 0) + 1);
    }
    return {
      total: base.length,
      list: Array.from(map.entries())
        .map(([name, count]) => ({ name, count }))
        .sort((a, b) => b.count - a.count),
    };
  }, [dateFilteredOrders, statusMode]);

  const brandOptions = useMemo(() => {
    const set = new Set<string>();
    for (const o of dateFilteredOrders) {
      if (o.brand) set.add(o.brand);
    }
    return Array.from(set).sort();
  }, [dateFilteredOrders]);

  const channelFilteredOrders = useMemo(() => {
    return dateFilteredOrders.filter((o) => {
      if (selectedChannel !== 'ALL' && o.channel_name !== selectedChannel) return false;
      if (selectedBrand !== 'ALL' && (o.brand || '') !== selectedBrand) return false;
      return true;
    });
  }, [dateFilteredOrders, selectedChannel, selectedBrand]);

  const dateStatusOrders = useMemo(() => {
    if (statusMode === 'all') return dateFilteredOrders;
    return dateFilteredOrders.filter((o) => !isCancelledOrReturned(o.order_status));
  }, [dateFilteredOrders, statusMode]);

  const { previousHeroOrders, comparisonLabel } = useMemo(() => {
    if (datePreset === 'all' || datePreset === 'custom') {
      return { previousHeroOrders: [] as OmsOrder[], comparisonLabel: '' };
    }
    const now = new Date();
    const matchStatus = (o: OmsOrder) => {
      if (/^S\d{2}-/i.test((o.channel_order_id || '').trim())) return false;
      if (statusMode === 'active' && isCancelledOrReturned(o.order_status)) return false;
      return true;
    };

    if (datePreset === 'today') {
      const yestStr = getIstDateString(new Date(now.getTime() - 86400000));
      return {
        previousHeroOrders: orders.filter(
          (o) => o.order_date && getIstDateString(new Date(o.order_date)) === yestStr && matchStatus(o)
        ),
        comparisonLabel: 'vs yest',
      };
    }
    if (datePreset === 'yesterday') {
      const prevDayStr = getIstDateString(new Date(now.getTime() - 2 * 86400000));
      return {
        previousHeroOrders: orders.filter(
          (o) => o.order_date && getIstDateString(new Date(o.order_date)) === prevDayStr && matchStatus(o)
        ),
        comparisonLabel: 'vs prev day',
      };
    }
    if (datePreset === '7d') {
      const start = getIstDateString(new Date(now.getTime() - 13 * 86400000));
      const end = getIstDateString(new Date(now.getTime() - 7 * 86400000));
      return {
        previousHeroOrders: orders.filter((o) => {
          if (!o.order_date) return false;
          const d = getIstDateString(new Date(o.order_date));
          return d >= start && d <= end && matchStatus(o);
        }),
        comparisonLabel: 'vs prev 7d',
      };
    }
    if (datePreset === '15d') {
      const start = getIstDateString(new Date(now.getTime() - 29 * 86400000));
      const end = getIstDateString(new Date(now.getTime() - 15 * 86400000));
      return {
        previousHeroOrders: orders.filter((o) => {
          if (!o.order_date) return false;
          const d = getIstDateString(new Date(o.order_date));
          return d >= start && d <= end && matchStatus(o);
        }),
        comparisonLabel: 'vs prev 15d',
      };
    }
    if (datePreset === '30d') {
      const start = getIstDateString(new Date(now.getTime() - 59 * 86400000));
      const end = getIstDateString(new Date(now.getTime() - 30 * 86400000));
      return {
        previousHeroOrders: orders.filter((o) => {
          if (!o.order_date) return false;
          const d = getIstDateString(new Date(o.order_date));
          return d >= start && d <= end && matchStatus(o);
        }),
        comparisonLabel: 'vs prev 30d',
      };
    }
    return { previousHeroOrders: [] as OmsOrder[], comparisonLabel: '' };
  }, [orders, datePreset, statusMode]);

  const previousFilteredKpiOrders = useMemo(() => {
    return previousHeroOrders.filter((o) => {
      if (selectedChannel !== 'ALL' && o.channel_name !== selectedChannel) return false;
      if (selectedBrand !== 'ALL' && (o.brand || '') !== selectedBrand) return false;
      return true;
    });
  }, [previousHeroOrders, selectedChannel, selectedBrand]);

  const historyFilteredOrders = useMemo(() => {
    return orders.filter((o) => {
      if (/^S\d{2}-/i.test((o.channel_order_id || '').trim())) return false;
      if (selectedChannel !== 'ALL' && o.channel_name !== selectedChannel) return false;
      if (selectedBrand !== 'ALL' && (o.brand || '') !== selectedBrand) return false;
      if (statusMode === 'active' && isCancelledOrReturned(o.order_status)) return false;
      return true;
    });
  }, [orders, selectedChannel, selectedBrand, statusMode]);

  const finalOrders = useMemo(() => {
    if (statusMode === 'all') return channelFilteredOrders;
    return channelFilteredOrders.filter((o) => !isCancelledOrReturned(o.order_status));
  }, [channelFilteredOrders, statusMode]);

  const fetchAccessAndProfits = useCallback(async (activeSession: Session | null) => {
    if (!activeSession?.access_token) return;
    const headers = { Authorization: `Bearer ${activeSession.access_token}` };
    try {
      const chk = await fetch('/api/access-request?action=check', { headers });
      if (chk.ok) {
        const chkData = await chk.json();
        if (!chkData.allowed) {
          setAuthError(`Access for ${chkData.email || 'this account'} is pending approval from adi0723@gmail.com.`);
          await supabase?.auth.signOut();
          return;
        }
        setAuthError(null);
        const ownerFlag = Boolean(chkData.isOwner);
        const fullOpsFlag = ownerFlag || Boolean(chkData.hasFullOpsAccess);
        setIsOwner(ownerFlag);
        setHasFullOpsAccess(fullOpsFlag);
        if (fullOpsFlag) {
          fetch('/api/access-request', { headers })
            .then((r) => (r.ok ? r.json() : null))
            .then((d) => {
              if (d) {
                setAccessRequests(Array.isArray(d.requests) ? d.requests : []);
                setAllowedEmails(Array.isArray(d.allowedEmails) ? d.allowedEmails : []);
              }
            })
            .catch(() => {});
        }
        // Profit data stays STRICTLY owner-only (adi0723@gmail.com).
        if (ownerFlag) {
          if (profitUnlocked) {
            fetch('/api/portal-profits', { headers })
              .then((r) => (r.ok ? r.json() : null))
              .then((d) => {
                if (d && d.portals) setPortalProfits(d as PortalProfitsData);
              })
              .catch(() => {});
          } else {
            setPortalProfits(null);
          }
        } else {
          setPortalProfits(null);
        }
      }
    } catch {
      // ignore network blips
    }
  }, [profitUnlocked]);

  const toggleProfitUnlocked = useCallback(() => {
    setProfitUnlocked((prev) => {
      const next = !prev;
      try {
        if (next) sessionStorage.setItem('ehk_profit_unlocked', 'true');
        else sessionStorage.removeItem('ehk_profit_unlocked');
      } catch {}
      if (!next) {
        setPortalProfits(null);
        setEditingSku(null);
      }
      return next;
    });
  }, []);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.altKey && e.shiftKey && e.key.toLowerCase() === 'p') {
        e.preventDefault();
        toggleProfitUnlocked();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [toggleProfitUnlocked]);

  useEffect(() => {
    if (!profitUnlocked && String(activeTab).toLowerCase().includes('profit')) {
      setActiveTab('sales');
    }
  }, [profitUnlocked, activeTab]);

  useEffect(() => {
    if (session && !demoMode) {
      fetchAccessAndProfits(session);
    }
  }, [session, demoMode, fetchAccessAndProfits]);

  useEffect(() => {
    if (OMS_ONLY_MODE || demoMode || !session?.access_token) return;
    let cancelled = false;
    const fetchPrintCount = async () => {
      if (typeof document !== 'undefined' && document.hidden) return;
      try {
        const todayStr = getIstDateString(new Date());
        const resp = await fetch(
          `/api/order-actions?print_queue=1&date=${encodeURIComponent(todayStr)}`,
          { headers: { Authorization: `Bearer ${session.access_token}` }, cache: 'no-store' }
        );
        if (!resp.ok || cancelled) return;
        const data = await resp.json();
        if (!cancelled) {
          setPrintQueueCount(Number(data?.manifest?.summary?.item_count ?? 0));
        }
      } catch {
        // ignore transient errors on badge poll
      }
    };
    fetchPrintCount();
    const timer = window.setInterval(fetchPrintCount, 120000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [demoMode, session?.access_token]);

  useEffect(() => {
    if (OMS_ONLY_MODE || demoMode || !session?.access_token) return;
    let cancelled = false;
    const fetchCptUrgent = async () => {
      if (typeof document !== 'undefined' && document.hidden) return;
      try {
        const resp = await fetch('/api/order-actions?cpt_badge=1', {
          headers: { Authorization: `Bearer ${session.access_token}` },
          cache: 'no-store',
        });
        if (!resp.ok || cancelled) return;
        const data = await resp.json();
        const urgentIds: string[] = Array.isArray(data?.urgent_order_ids)
          ? data.urgent_order_ids.map(String).filter(Boolean)
          : [];
        const cnt = typeof data?.urgent_count === 'number' ? data.urgent_count : urgentIds.length;
        if (!cancelled) {
          setCptUrgentCount(cnt);
          if (cnt > 0) {
            const key = urgentIds.slice(0, 5).sort().join(',');
            if (key && key !== lastAutoOpenedUrgentKeyRef.current) {
              lastAutoOpenedUrgentKeyRef.current = key;
              setActiveTab('cpt');
            }
          }
        }
      } catch {
        // ignore transient poll error
      }
    };
    fetchCptUrgent();
    const timer = window.setInterval(fetchCptUrgent, 60000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [demoMode, session?.access_token]);

  useEffect(() => {
    if (OMS_ONLY_MODE || demoMode || !session?.access_token) return;
    let cancelled = false;
    const fetchHeroSuppressed = async () => {
      if (typeof document !== 'undefined' && document.hidden) return;
      try {
        const resp = await fetch('/api/asin-health?badge=1', {
          headers: { Authorization: `Bearer ${session.access_token}` },
          cache: 'no-store',
        });
        if (!resp.ok || cancelled) return;
        const data = await resp.json();
        if (!cancelled && typeof data?.hero_suppressed_count === 'number') {
          setHeroSuppressedCount(data.hero_suppressed_count);
        }
      } catch {
        // ignore transient errors on badge poll
      }
    };
    fetchHeroSuppressed();
    const timer = window.setInterval(fetchHeroSuppressed, 180000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [demoMode, session?.access_token]);

  const touchStartRef = useRef<{ x: number; y: number; ignored: boolean } | null>(null);
  const visibleTabs = useMemo<DashboardTab[]>(() => {
    const base: DashboardTab[] = OMS_ONLY_MODE
      ? SHOW_ADS_TAB
        ? ['sales', 'orders', 'cpt', 'print', 'ads']
        : ['sales', 'orders', 'cpt', 'print']
      : ['sales', 'orders', 'cpt', 'print', 'ads', 'asin_health'];
    if (SHOW_ACCOUNTING_CSV_TAB) base.splice(3, 0, 'accounting');
    return base;
  }, []);

  useEffect(() => {
    if (OMS_ONLY_MODE && ((activeTab === 'ads' && !SHOW_ADS_TAB) || activeTab === 'asin_health')) {
      setActiveTab('sales');
    }
  }, [activeTab]);

  const handleMainTouchStart = useCallback((e: React.TouchEvent<HTMLElement>) => {
    if (e.touches.length !== 1) {
      touchStartRef.current = null;
      return;
    }
    const target = e.target as HTMLElement | null;
    let ignored = false;
    let el = target;
    while (el && el !== e.currentTarget) {
      const tag = el.tagName;
      if (
        tag === 'INPUT' ||
        tag === 'TEXTAREA' ||
        tag === 'SELECT' ||
        tag === 'BUTTON' ||
        el.getAttribute('role') === 'slider' ||
        el.classList.contains('recharts-wrapper') ||
        (el.scrollWidth > el.clientWidth + 4 &&
          ['auto', 'scroll'].includes(window.getComputedStyle(el).overflowX))
      ) {
        ignored = true;
        break;
      }
      el = el.parentElement;
    }
    touchStartRef.current = {
      x: e.touches[0].clientX,
      y: e.touches[0].clientY,
      ignored,
    };
  }, []);

  const handleMainTouchEnd = useCallback(
    (e: React.TouchEvent<HTMLElement>) => {
      const start = touchStartRef.current;
      touchStartRef.current = null;
      if (!start || start.ignored || e.changedTouches.length !== 1) return;
      const dx = e.changedTouches[0].clientX - start.x;
      const dy = e.changedTouches[0].clientY - start.y;
      if (Math.abs(dx) < 65) return;
      if (Math.abs(dy) > Math.abs(dx) * 0.7) return;
      const idx = visibleTabs.indexOf(activeTab);
      if (idx === -1) return;
      const nextIdx = dx < 0 ? idx + 1 : idx - 1;
      if (nextIdx >= 0 && nextIdx < visibleTabs.length) {
        setActiveTab(visibleTabs[nextIdx]);
      }
    },
    [activeTab, visibleTabs]
  );

  if (!authChecked) {
    return (
      <div className="min-h-screen flex items-center justify-center text-xs text-fg-muted">
        Initializing eHomeKart Sales Pulse...
      </div>
    );
  }

  if (!demoMode && isSupabaseConfigured && !session) {
    return <AuthGate onEnterDemoMode={() => setDemoMode(true)} externalError={authError} />;
  }

  const pendingAccessCount = accessRequests.filter((r) => r.status === 'pending').length;
  const canViewProfit = (demoMode || isOwner) && profitUnlocked;

  return (
    <div className="min-h-screen flex flex-col">
      <TopHeader
        activeTab={activeTab}
        onTabChange={setActiveTab}
        onToggleProfitLock={toggleProfitUnlocked}
        orderLogsTodayCount={orderLogsTodayCount}
        cptUrgentCount={cptUrgentCount}
        printQueueCount={printQueueCount}
        adsLogsTodayCount={adsLogsTodayCount}
        heroSuppressedCount={heroSuppressedCount}
        lastSyncedAt={lastSyncedAt}
        datePreset={datePreset}
        onDatePresetChange={setDatePreset}
        customStart={customStart}
        customEnd={customEnd}
        onCustomStartChange={setCustomStart}
        onCustomEndChange={setCustomEnd}
        channels={channelOptions.list}
        selectedChannel={selectedChannel}
        onSelectChannel={setSelectedChannel}
        totalChannelOrders={channelOptions.total}
        brands={brandOptions}
        selectedBrand={selectedBrand}
        onSelectBrand={setSelectedBrand}
        statusMode={statusMode}
        onStatusModeChange={setStatusMode}
        theme={theme}
        onThemeChange={setTheme}
        onUploadFile={handleUploadFile}
        isDemoMode={demoMode}
        onRefresh={demoMode ? loadSampleZip : loadFromSupabase}
        onSignOut={
          !demoMode && supabase
            ? () => {
                clearSwrCache();
                try {
                  localStorage.removeItem('ehk_sku_cache_v1');
                  localStorage.removeItem('ehk_orders_fast_v1');
                  sessionStorage.removeItem('ehk_profit_unlocked');
                } catch {
                  // ignore storage errors
                }
                setOrders([]);
                setAdsLogs([]);
                setPortalProfits(null);
                setIsOwner(false);
                setHasFullOpsAccess(false);
                setAccessRequests([]);
                setAllowedEmails([]);
                setProfitUnlocked(false);
                setEditingSku(null);
                supabase?.auth.signOut();
              }
            : undefined
        }
        pendingAccessCount={pendingAccessCount}
        onOpenAccessModal={hasFullOpsAccess ? () => setAccessModalOpen(true) : undefined}
        isLoading={isLoading}
      />

      <main
        onTouchStart={handleMainTouchStart}
        onTouchEnd={handleMainTouchEnd}
        className="flex-1 max-w-[1440px] w-full mx-auto px-4 sm:px-6 py-3 space-y-3"
      >
        {errorBanner && (
          <div className="bg-danger-soft border border-danger/35 text-danger text-xs rounded-xl px-4 py-2.5 flex items-center justify-between">
            <span>{errorBanner}</span>
            <button
              type="button"
              onClick={() => setErrorBanner(null)}
              className="font-semibold underline cursor-pointer"
            >
              Dismiss
            </button>
          </div>
        )}

        {activeTab === 'sales' && ((!OMS_ONLY_MODE && amazonSessionNeedsRefresh) || omsSessionNeedsRefresh || activeWaitingLoginLog) && (
          <div className="bg-warning-soft border border-warning/45 text-warning text-xs rounded-xl px-4 py-2 flex flex-wrap items-center justify-between gap-2">
            <span>
              {activeWaitingLoginLog
                ? 'Cloud Login browser is ready — tap to finish signing in on your phone.'
                : omsSessionNeedsRefresh
                ? 'OMSGuru session expired (DF / FirstCry / Flipkart OMS paused until re-login).'
                : 'Amazon session expired (Ads Bot & Seller Central paused until re-login).'}
            </span>
            <button
              type="button"
              onClick={() => setPhoneLoginOpen(true)}
              className="px-3 py-1 rounded-lg bg-warning hover:bg-amber-700 text-on-accent font-bold cursor-pointer"
            >
              {activeWaitingLoginLog ? 'Open Login Link' : 'Re-Login (Phone / Web)'}
            </button>
          </div>
        )}

        {activeTab === 'orders' ? (
          <Suspense fallback={<div className="p-6 text-center text-xs text-fg-muted">Loading Orders…</div>}>
            <OrderProcessingTab
              logs={orderProcessLogs}
              orders={orders}
              isLoading={isLoading}
              isDemoMode={demoMode}
              session={session}
              onOpenPhoneLogin={(svc) => {
                setPhoneLoginService(svc || 'amazon');
                setPhoneLoginOpen(true);
              }}
              onRefreshLogs={refreshAdsLogsOnly}
            />
          </Suspense>
        ) : activeTab === 'cpt' ? (
          <Suspense fallback={<div className="p-6 text-center text-xs text-fg-muted">Loading CPT…</div>}>
            <AllOrdersCptTab session={session} />
          </Suspense>
        ) : activeTab === 'print' ? (
          <div className="space-y-3">
            <LiveRunnerBanner
              session={session}
              isDemoMode={demoMode}
              category="print"
              activeTrigger={null}
              latestLog={null}
            />
            <OrdersPrintQueue
              session={session}
              onCountChange={setPrintQueueCount}
            />
            <OrdersPrintLogs session={session} />
          </div>
        ) : SHOW_ACCOUNTING_CSV_TAB && activeTab === 'accounting' ? (
          <Suspense fallback={<div className="p-6 text-center text-xs text-fg-muted">Loading Accounting…</div>}>
            <AccountingCsvTab session={session} isDemoMode={demoMode} />
          </Suspense>
        ) : SHOW_ADS_TAB && activeTab === 'ads' ? (
          <Suspense fallback={<div className="p-6 text-center text-xs text-fg-muted">Loading Ads Bot…</div>}>
            <AdsBudgetLogTab
              logs={onlyAdsLogs}
              isLoading={isLoading}
              isDemoMode={demoMode}
              session={session}
              onOpenPhoneLogin={() => setPhoneLoginOpen(true)}
              onRefreshLogs={refreshAdsLogsOnly}
            />
          </Suspense>
        ) : !OMS_ONLY_MODE && activeTab === 'asin_health' ? (
          <Suspense fallback={<div className="p-6 text-center text-xs text-fg-muted">Loading ASIN Health…</div>}>
            <AsinHealthTab
              session={session}
              isDemoMode={demoMode}
              onHeroSuppressedCountChange={setHeroSuppressedCount}
            />
          </Suspense>
        ) : (
          <>
            <ChannelHero
              orders={dateStatusOrders}
              previousOrders={previousHeroOrders}
              comparisonLabel={comparisonLabel}
              selectedChannel={selectedChannel}
              selectedBrand={selectedBrand}
              onSelectChannel={setSelectedChannel}
              onSelectBrand={setSelectedBrand}
              portalProfits={canViewProfit ? portalProfits : null}
              skuCatalog={skuCatalog}
              showProfit={canViewProfit}
            />

            <KpiRow
              filteredOrders={finalOrders}
              allDateChannelOrders={channelFilteredOrders}
              previousOrders={previousFilteredKpiOrders}
              skuCatalog={skuCatalog}
              portalProfits={canViewProfit ? portalProfits : null}
              showProfit={canViewProfit}
            />

            <AnalyticsRow
              orders={finalOrders}
              previousOrders={previousFilteredKpiOrders}
              historyOrders={historyFilteredOrders}
              datePreset={datePreset}
              portalProfits={canViewProfit ? portalProfits : null}
              skuCatalog={skuCatalog}
              showProfit={canViewProfit}
            />

            <LatestOrdersFeed orders={finalOrders} skuCatalog={skuCatalog} />

            <SummaryStrip
              orders={finalOrders}
              onSelectCategory={(cat) => setSelectedCategory(cat)}
              onFilterUnmapped={() => setUnmappedOnly(true)}
            />

            <SkuTable
              orders={finalOrders}
              skuCatalog={skuCatalog}
              portalProfits={canViewProfit ? portalProfits : null}
              showProfit={canViewProfit}
              onEditSku={canViewProfit ? (sku) => setEditingSku(sku) : undefined}
              externalCategory={selectedCategory}
              onClearExternalCategory={() => setSelectedCategory('ALL')}
              unmappedOnly={unmappedOnly}
              onToggleUnmappedOnly={setUnmappedOnly}
            />
          </>
        )}
      </main>

      {editingSku && canViewProfit && (
        <SkuModal
          sku={editingSku}
          onClose={() => setEditingSku(null)}
          onSave={handleSaveSku}
        />
      )}

      <AmazonSessionModal
        open={phoneLoginOpen}
        onClose={() => setPhoneLoginOpen(false)}
        activeWaitingLog={activeWaitingLoginLog}
        latestReloginError={latestReloginError}
        initialService={phoneLoginService}
        onSessionUpdated={refreshAdsLogsOnly}
      />

      {hasFullOpsAccess && (
        <AccessRequestsModal
          open={accessModalOpen}
          onClose={() => setAccessModalOpen(false)}
          requests={accessRequests}
          allowedEmails={allowedEmails}
          onRefresh={() => fetchAccessAndProfits(session)}
        />
      )}
    </div>
  );
}

export default App;
