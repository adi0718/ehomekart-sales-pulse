import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { Session } from '@supabase/supabase-js';
import { ChannelLogo } from './ChannelLogo';
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  Check,
  ChevronDown,
  ChevronRight,
  Clock,
  Copy,
  Download,
  ExternalLink,
  Layers,
  List,
  Loader2,
  Play,
  RefreshCw,
  Search,
  ShieldAlert,
  X,
} from 'lucide-react';
import { formatIstTime } from '../lib/logFilters';

export interface CptOrderLine {
  sub_order_id: string;
  sku: string;
  product_name?: string;
  qty: number;
  unit_price?: number;
  total?: number;
  status?: string;
}

export interface CptOrderItem {
  order_id: string;
  sub_order_id: string;
  channel: string;
  channel_name: string;
  sku: string;
  qty: number;
  line_count?: number;
  order_total?: number;
  order_type?: string;
  buyer_city?: string;
  buyer_state?: string;
  shipment_tracker?: string;
  portal_url?: string;
  lines?: CptOrderLine[];
  oms_status: string;
  platform_status: string;
  pulse_id?: string;
  print_id?: string;
  picklist_id: string;
  invoice_number: string;
  order_date: string;
  cpt_at: string;
  cpt_slot_key?: string;
  cpt_slot_label?: string;
  mins_left: number | null;
  sla_pending?: boolean;
  urgent: boolean;
  warning: boolean;
  is_completed?: boolean;
}

export interface CptFeed {
  updated_at: string | null;
  total: number;
  urgent_count: number;
  warning_count: number;
  orders: CptOrderItem[];
  recent_orders?: CptOrderItem[];
}

interface AllOrdersCptTabProps {
  session: Session | null;
}

type SortCol = 'channel' | 'order_id' | 'picklist_id' | 'sku' | 'cpt_at' | 'platform_status' | 'oms_status' | 'order_total';
type SortDir = 'asc' | 'desc';

const CH_BADGE: Record<string, string> = {
  FLEX: 'bg-accent-soft text-accent-text border-accent/35',
  DF: 'bg-accent-soft text-accent-text border-accent/35',
  FC: 'bg-danger-soft text-danger border-pink-200',
  FK: 'bg-warning-soft text-warning border-warning/35',
  OTHER: 'bg-subtle text-fg-2 border-line',
};

const PORTAL_URLS: Record<string, string> = {
  FLEX: 'https://sellerflex.amazon.in/fulfillment/orders',
  DF: 'https://sellercentral.amazon.in/orders-v3/fba/pending',
  FC: 'https://vendor.firstcry.com/',
  FK: 'https://seller.flipkart.com/index.html#dashboard/active-orders',
};

function formatCptDateTime(isoStr: string): string {
  if (!isoStr) return '';
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return isoStr;
  return d.toLocaleString('en-IN', {
    timeZone: 'Asia/Kolkata',
    day: 'numeric',
    month: 'short',
    hour: 'numeric',
    minute: '2-digit',
    hour12: true,
  });
}

function formatInr(val: number): string {
  return `₹${Math.round(val).toLocaleString('en-IN')}`;
}

function getFlipkartIstDay(o: CptOrderItem): Date | null {
  if (String(o.channel || '').toUpperCase() !== 'FK' || !o.cpt_at) return null;
  const d = new Date(o.cpt_at);
  if (Number.isNaN(d.getTime())) return null;
  return new Date(d.getTime() + 5.5 * 3600 * 1000);
}

function getSlotKey(o: CptOrderItem): string {
  const fkIst = getFlipkartIstDay(o);
  if (fkIst) return `${fkIst.toISOString().slice(0, 10)}T14:00`;
  if (o.cpt_slot_key) return o.cpt_slot_key;
  if (!o.cpt_at) return 'pending';
  return o.cpt_at.slice(0, 16);
}

function getSlotLabel(o: CptOrderItem): string {
  const fkIst = getFlipkartIstDay(o);
  if (fkIst) {
    const dLbl = fkIst.toLocaleDateString('en-IN', { day: 'numeric', month: 'short', timeZone: 'UTC' });
    return `${dLbl} · 2:00 PM`;
  }
  if (o.cpt_slot_label) return o.cpt_slot_label;
  if (!o.cpt_at) return 'Pending SLA';
  return formatCptDateTime(o.cpt_at);
}

/** Group by order_id client-side as well so even pre-upgrade feeds render 1 row per Order ID. */
function groupFeedOrders(raw: CptOrderItem[]): CptOrderItem[] {
  const map = new Map<string, CptOrderItem>();
  for (const o of raw) {
    const oid = o.order_id;
    const existing = map.get(oid);
    const incomingLines: CptOrderLine[] = Array.isArray(o.lines) && o.lines.length > 0
      ? o.lines
      : [{ sub_order_id: o.sub_order_id, sku: o.sku, qty: o.qty, total: o.order_total || 0, status: o.oms_status }];
    if (!existing) {
      map.set(oid, {
        ...o,
        lines: [...incomingLines],
        line_count: incomingLines.length,
        qty: incomingLines.reduce((s, l) => s + (Number(l.qty) || 0), 0),
        portal_url: o.portal_url || PORTAL_URLS[o.channel] || '',
      });
    } else {
      const mergedLines = [...(existing.lines || [])];
      for (const ln of incomingLines) {
        if (!mergedLines.some((m) => m.sub_order_id === ln.sub_order_id)) {
          mergedLines.push(ln);
        }
      }
      existing.lines = mergedLines;
      existing.line_count = mergedLines.length;
      existing.qty = mergedLines.reduce((s, l) => s + (Number(l.qty) || 0), 0);
      if ((o.order_total || 0) > (existing.order_total || 0)) existing.order_total = o.order_total;
      if (!existing.cpt_at && o.cpt_at) {
        existing.cpt_at = o.cpt_at;
        existing.cpt_slot_key = o.cpt_slot_key;
        existing.cpt_slot_label = o.cpt_slot_label;
        existing.mins_left = o.mins_left;
        existing.sla_pending = false;
        existing.urgent = o.urgent;
        existing.warning = o.warning;
      }
      if (!existing.picklist_id && o.picklist_id) existing.picklist_id = o.picklist_id;
      if (!existing.invoice_number && o.invoice_number) existing.invoice_number = o.invoice_number;
    }
  }
  return Array.from(map.values());
}

export const AllOrdersCptTab: React.FC<AllOrdersCptTabProps> = ({ session }) => {
  const [feed, setFeed] = useState<CptFeed | null>(null);
  const [loading, setLoading] = useState(false);
  const [viewMode, setViewMode] = useState<'waves' | 'table'>('waves');
  const [expandedWaves, setExpandedWaves] = useState<Record<string, boolean>>({});
  const [selected, setSelected] = useState<string[]>([]);
  const [modalOrder, setModalOrder] = useState<CptOrderItem | null>(null);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [toast, setToast] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);

  // Per-column filters + global search + sort
  const [dayScope, setDayScope] = useState<'today' | 'tomorrow' | 'future' | 'all' | 'recent' | 'manual'>('today');
  const [manualOrders, setManualOrders] = useState<Record<string, string>>(() => {
    try {
      const raw = localStorage.getItem('ehk_manual_orders_v1');
      return raw ? (JSON.parse(raw) as Record<string, string>) : {};
    } catch {
      return {};
    }
  });
  const toggleManualOrder = useCallback((orderId: string) => {
    setManualOrders((prev) => {
      const next = { ...prev };
      if (next[orderId]) {
        delete next[orderId];
      } else {
        next[orderId] = new Date().toISOString();
      }
      try {
        localStorage.setItem('ehk_manual_orders_v1', JSON.stringify(next));
      } catch {
        // ignore storage errors
      }
      return next;
    });
  }, []);
  const [handledUrgentIds, setHandledUrgentIds] = useState<Record<string, string>>(() => {
    try {
      const raw = localStorage.getItem('ehk_cpt_handled_v1');
      return raw ? (JSON.parse(raw) as Record<string, string>) : {};
    } catch {
      return {};
    }
  });
  const markOrdersHandled = useCallback((ids: string[]) => {
    if (!ids.length) return;
    setHandledUrgentIds((prev) => {
      const next = { ...prev };
      const nowIso = new Date().toISOString();
      for (const id of ids) {
        if (id) next[id] = nowIso;
      }
      try {
        localStorage.setItem('ehk_cpt_handled_v1', JSON.stringify(next));
      } catch {
        // ignore storage errors
      }
      return next;
    });
  }, []);
  const [readyOnly, setReadyOnly] = useState<boolean>(false);
  const [chFilter, setChFilter] = useState<string>('ALL');
  const [slotFilter, setSlotFilter] = useState<string>('ALL');
  const [selectedSlotKeys, setSelectedSlotKeys] = useState<string[]>([]);
  const [picklistFilter, setPicklistFilter] = useState<string>('ALL');
  const [platformFilter, setPlatformFilter] = useState<string>('ALL');
  const [omsFilter, setOmsFilter] = useState<string>('ALL');
  const [orderIdQuery, setOrderIdQuery] = useState('');
  const [skuQuery, setSkuQuery] = useState('');
  const [globalQuery, setGlobalQuery] = useState('');
  const [sortCol, setSortCol] = useState<SortCol>('cpt_at');
  const [sortDir, setSortDir] = useState<SortDir>('asc');

  const lastUpdatedAtRef = useRef<string>('');
  const load = useCallback(async (force = false) => {
    if (!session?.access_token) return;
    if (!force && typeof document !== 'undefined' && document.hidden) return;
    setLoading(true);
    try {
      const sinceQs =
        !force && lastUpdatedAtRef.current
          ? `&since=${encodeURIComponent(lastUpdatedAtRef.current)}`
          : '';
      const resp = await fetch(`/api/order-actions?cpt_feed=1${sinceQs}`, {
        headers: { Authorization: `Bearer ${session.access_token}` },
        cache: 'no-store',
      });
      if (!resp.ok) return;
      const data = await resp.json();
      if (data?.unchanged) return;
      if (data?.feed) {
        if (data.feed.updated_at) lastUpdatedAtRef.current = String(data.feed.updated_at);
        setFeed(data.feed);
      }
    } catch {
      // ignore transient error
    } finally {
      setLoading(false);
    }
  }, [session?.access_token]);

  useEffect(() => {
    load(true);
    const t = window.setInterval(() => load(false), 60000);
    return () => window.clearInterval(t);
  }, [load]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setModalOrder(null);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  const allOrders = useMemo(() => groupFeedOrders(feed?.orders || []), [feed?.orders]);
  const recentProcessedOrders = useMemo(
    () => groupFeedOrders(feed?.recent_orders || []),
    [feed?.recent_orders]
  );
  const searchablePool = useMemo(() => {
    const activeIds = new Set(allOrders.map((o) => o.order_id));
    return [...allOrders, ...recentProcessedOrders.filter((o) => !activeIds.has(o.order_id))];
  }, [allOrders, recentProcessedOrders]);

  const { todayIstStr, tomorrowIstStr } = useMemo(() => {
    const nowIst = Date.now() + 5.5 * 3600 * 1000;
    return {
      todayIstStr: new Date(nowIst).toISOString().slice(0, 10),
      tomorrowIstStr: new Date(nowIst + 86400000).toISOString().slice(0, 10),
    };
  }, []);

  const getOrderDayBucket = useCallback(
    (o: CptOrderItem): 'today' | 'tomorrow' | 'future' => {
      if (!o.cpt_at) return 'future';
      const d = new Date(o.cpt_at);
      if (Number.isNaN(d.getTime())) return 'future';
      const dStr = new Date(d.getTime() + 5.5 * 3600 * 1000).toISOString().slice(0, 10);
      if (dStr <= todayIstStr) return 'today';
      if (dStr === tomorrowIstStr) return 'tomorrow';
      return 'future';
    },
    [todayIstStr, tomorrowIstStr]
  );

  const isChannelReadyOrder = useCallback((o: CptOrderItem): boolean => {
    const ps = String(o.platform_status || '').trim().toLowerCase();
    if (o.picklist_id) return true;
    return ps !== '' && ps !== 'oms only' && ps !== 'pending' && ps !== 'unknown' && ps !== '-';
  }, []);

  const dayCounts = useMemo(() => {
    const c = { today: 0, tomorrow: 0, future: 0, all: allOrders.length, recent: recentProcessedOrders.length };
    for (const o of allOrders) {
      c[getOrderDayBucket(o)] += 1;
    }
    return c;
  }, [allOrders, recentProcessedOrders.length, getOrderDayBucket]);

  const scopedForFacets = useMemo(() => {
    if (dayScope === 'recent') return recentProcessedOrders;
    if (dayScope === 'all') return allOrders;
    return allOrders.filter((o) => getOrderDayBucket(o) === dayScope);
  }, [allOrders, recentProcessedOrders, dayScope, getOrderDayBucket]);

  // Distinct dropdown values & CPT wave chips
  const facetOptions = useMemo(() => {
    const picklists = new Set<string>();
    const platforms = new Set<string>();
    const omsStatuses = new Set<string>();
    const slots = new Map<string, { key: string; label: string; count: number; minMins: number | null; urgent: boolean }>();

    for (const o of scopedForFacets) {
      if (o.picklist_id) picklists.add(o.picklist_id);
      if (o.platform_status) platforms.add(o.platform_status);
      if (o.oms_status) omsStatuses.add(o.oms_status);
      const sk = getSlotKey(o);
      const sl = getSlotLabel(o);
      const cur = slots.get(sk);
      if (!cur) {
        slots.set(sk, { key: sk, label: sl, count: 1, minMins: o.mins_left, urgent: o.urgent });
      } else {
        cur.count += 1;
        if (o.urgent) cur.urgent = true;
        if (o.mins_left !== null && (cur.minMins === null || o.mins_left < cur.minMins)) {
          cur.minMins = o.mins_left;
        }
      }
    }

    const sortedSlots = Array.from(slots.values()).sort((a, b) => {
      if (a.key === 'pending') return 1;
      if (b.key === 'pending') return -1;
      return a.key.localeCompare(b.key);
    });

    return {
      picklists: Array.from(picklists).sort(),
      platforms: Array.from(platforms).sort(),
      omsStatuses: Array.from(omsStatuses).sort(),
      slots: sortedSlots,
    };
  }, [scopedForFacets]);

  const urgentOrders = useMemo(
    () => allOrders.filter((o) => o.urgent && !handledUrgentIds[o.order_id]),
    [allOrders, handledUrgentIds]
  );
  const soon60Count = useMemo(
    () => allOrders.filter((o) => o.mins_left !== null && o.mins_left <= 60).length,
    [allOrders]
  );

  const filtered = useMemo(() => {
    const gq = globalQuery.trim().toLowerCase();
    const oq = orderIdQuery.trim().toLowerCase();
    const sq = skuQuery.trim().toLowerCase();
    const isSearchingOrder = Boolean(gq || oq);
    // Searching always scans active + last 3 days of processed orders so you can look up any recent order!
    const sourceList = isSearchingOrder
      ? searchablePool
      : dayScope === 'recent'
      ? recentProcessedOrders
      : allOrders;

    const list = sourceList.filter((o) => {
      // Searching an Order ID always searches across ALL dates so you can check any order's status.
      if (!isSearchingOrder && dayScope !== 'all' && dayScope !== 'recent' && getOrderDayBucket(o) !== dayScope) return false;
      if (!isSearchingOrder && readyOnly && !isChannelReadyOrder(o)) return false;
      if (chFilter !== 'ALL' && String(o.channel || '').toUpperCase() !== chFilter) return false;
      if (selectedSlotKeys.length > 0 && !selectedSlotKeys.includes(getSlotKey(o))) return false;
      if (slotFilter === 'URGENT' && !o.urgent) return false;
      else if (slotFilter === 'SOON15' && !(o.urgent || o.warning)) return false;
      else if (slotFilter === 'SOON60' && !(o.mins_left !== null && o.mins_left <= 60)) return false;
      else if (slotFilter !== 'ALL' && slotFilter !== 'URGENT' && slotFilter !== 'SOON15' && slotFilter !== 'SOON60') {
        if (getSlotKey(o) !== slotFilter) return false;
      }
      if (picklistFilter === 'NONE' && o.picklist_id) return false;
      else if (picklistFilter !== 'ALL' && picklistFilter !== 'NONE' && o.picklist_id !== picklistFilter) return false;
      if (platformFilter !== 'ALL' && o.platform_status !== platformFilter) return false;
      if (omsFilter !== 'ALL' && o.oms_status !== omsFilter) return false;
      if (oq && !o.order_id.toLowerCase().includes(oq) && !(o.invoice_number || '').toLowerCase().includes(oq)) return false;
      if (sq) {
        const lineSkus = (o.lines || []).map((l) => `${l.sku} ${l.product_name || ''}`).join(' ').toLowerCase();
        if (!lineSkus.includes(sq) && !o.sku.toLowerCase().includes(sq)) return false;
      }
      if (gq) {
        const lineSkus = (o.lines || []).map((l) => `${l.sku} ${l.product_name || ''}`).join(' ');
        const hay = `${o.order_id} ${o.invoice_number} ${o.picklist_id} ${o.pulse_id || ''} ${o.print_id || ''} ${o.sku} ${lineSkus} ${o.channel_name} ${o.buyer_city || ''} ${o.buyer_state || ''}`.toLowerCase();
        if (!hay.includes(gq)) return false;
      }
      return true;
    });

    const mult = sortDir === 'asc' ? 1 : -1;
    list.sort((a, b) => {
      if (sortCol === 'cpt_at') {
        const av = a.cpt_at || '';
        const bv = b.cpt_at || '';
        if (!av && !bv) return a.order_id.localeCompare(b.order_id);
        if (!av) return 1; // Pending SLA always last
        if (!bv) return -1;
        return av.localeCompare(bv) * mult;
      }
      if (sortCol === 'order_total') {
        return ((a.order_total || 0) - (b.order_total || 0)) * mult;
      }
      const av = String(a[sortCol] || '');
      const bv = String(b[sortCol] || '');
      return av.localeCompare(bv) * mult;
    });
    return list;
  }, [allOrders, recentProcessedOrders, searchablePool, dayScope, readyOnly, getOrderDayBucket, isChannelReadyOrder, chFilter, slotFilter, selectedSlotKeys, picklistFilter, platformFilter, omsFilter, orderIdQuery, skuQuery, globalQuery, sortCol, sortDir]);

  // Grouped waves for Option B view
  const waves = useMemo(() => {
    const map = new Map<string, { key: string; label: string; orders: CptOrderItem[]; minMins: number | null; urgent: boolean; totalValue: number; chCounts: Record<string, number> }>();
    for (const o of filtered) {
      const key = getSlotKey(o);
      const label = getSlotLabel(o);
      let w = map.get(key);
      if (!w) {
        w = { key, label, orders: [], minMins: o.mins_left, urgent: o.urgent, totalValue: 0, chCounts: {} };
        map.set(key, w);
      }
      w.orders.push(o);
      w.totalValue += o.order_total || 0;
      w.chCounts[o.channel] = (w.chCounts[o.channel] || 0) + 1;
      if (o.urgent) w.urgent = true;
      if (o.mins_left !== null && (w.minMins === null || o.mins_left < w.minMins)) w.minMins = o.mins_left;
    }
    return Array.from(map.values()).sort((a, b) => {
      if (a.key === 'pending') return 1;
      if (b.key === 'pending') return -1;
      return sortCol === 'cpt_at' && sortDir === 'desc' ? b.key.localeCompare(a.key) : a.key.localeCompare(b.key);
    });
  }, [filtered, sortCol, sortDir]);

  const hasActiveFilter =
    chFilter !== 'ALL' ||
    slotFilter !== 'ALL' ||
    selectedSlotKeys.length > 0 ||
    picklistFilter !== 'ALL' ||
    platformFilter !== 'ALL' ||
    omsFilter !== 'ALL' ||
    orderIdQuery !== '' ||
    skuQuery !== '' ||
    globalQuery !== '';

  const clearFilters = () => {
    setChFilter('ALL');
    setSlotFilter('ALL');
    setSelectedSlotKeys([]);
    setPicklistFilter('ALL');
    setPlatformFilter('ALL');
    setOmsFilter('ALL');
    setOrderIdQuery('');
    setSkuQuery('');
    setGlobalQuery('');
  };

  const toggleSort = (col: SortCol) => {
    if (sortCol === col) {
      setSortDir((d) => (d === 'asc' ? 'desc' : 'asc'));
    } else {
      setSortCol(col);
      setSortDir('asc');
    }
  };

  const selectedOrders = useMemo(
    () => allOrders.filter((o) => selected.includes(o.order_id)),
    [allOrders, selected]
  );
  const selectedTotalValue = useMemo(
    () => selectedOrders.reduce((s, o) => s + (o.order_total || 0), 0),
    [selectedOrders]
  );
  const selectedTotalQty = useMemo(
    () => selectedOrders.reduce((s, o) => s + (o.qty || 0), 0),
    [selectedOrders]
  );
  const selectedChBreakdown = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const o of selectedOrders) counts[o.channel] = (counts[o.channel] || 0) + 1;
    return counts;
  }, [selectedOrders]);

  const allFilteredSelected =
    filtered.length > 0 && filtered.every((o) => selected.includes(o.order_id));

  const toggleSelectAllFiltered = () => {
    const visIds = filtered.map((o) => o.order_id);
    if (allFilteredSelected) {
      setSelected((prev) => prev.filter((id) => !visIds.includes(id)));
    } else {
      setSelected((prev) => Array.from(new Set([...prev, ...visIds])));
    }
  };

  const selectSlot = (slotKey: string) => {
    const ids = allOrders.filter((o) => getSlotKey(o) === slotKey).map((o) => o.order_id);
    const isCurrentlyActive = selectedSlotKeys.includes(slotKey);
    if (isCurrentlyActive) {
      setSelectedSlotKeys((prev) => prev.filter((k) => k !== slotKey));
      setSelected((prev) => prev.filter((id) => !ids.includes(id)));
    } else {
      setSlotFilter('ALL');
      setSelectedSlotKeys((prev) => [...prev, slotKey]);
      setSelected((prev) => Array.from(new Set([...prev, ...ids])));
      setExpandedWaves((prev) => ({ ...prev, [slotKey]: true }));
    }
  };

  const copyText = (text: string, key: string) => {
    navigator.clipboard?.writeText(text).catch(() => {});
    setCopiedKey(key);
    window.setTimeout(() => setCopiedKey(null), 1500);
  };

  const exportCsv = (rows: CptOrderItem[]) => {
    const header = ['Channel', 'Order ID', 'Picklist', 'SKU', 'Qty', 'Order Value', 'CPT (IST)', 'Platform', 'OMS Status', 'Invoice', 'Buyer City', 'Buyer State'];
    const lines = rows.map((o) => [
      o.channel,
      o.order_id,
      o.picklist_id || '',
      (o.lines || []).map((l) => `${l.sku} x${l.qty}`).join('; ') || `${o.sku} x${o.qty}`,
      o.qty,
      o.order_total || 0,
      o.cpt_at ? formatCptDateTime(o.cpt_at) : 'Pending SLA',
      o.platform_status,
      o.oms_status,
      o.invoice_number || '',
      o.buyer_city || '',
      o.buyer_state || '',
    ].map((c) => `"${String(c).replace(/"/g, '""')}"`).join(','));
    const blob = new Blob([[header.join(','), ...lines].join('\n')], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `ehomekart_cpt_orders_${new Date().toISOString().slice(0, 10)}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const triggerProcessOrders = async (orders: CptOrderItem[], dryRun: boolean) => {
    if (!session?.access_token || orders.length === 0) return;
    const byChannel: Record<string, CptOrderItem[]> = {};
    for (const o of orders) {
      (byChannel[o.channel] ||= []).push(o);
    }
    setBusy(dryRun ? 'dry' : 'proc');
    setToast(null);
    const msgs: string[] = [];
    let hadErr = false;
    try {
      for (const [ch, chOrders] of Object.entries(byChannel)) {
        const apiCh = ch === 'FK' ? 'flipkart' : ch.toLowerCase();
        const picklistIds = Array.from(new Set(chOrders.map((o) => o.picklist_id).filter(Boolean)));
        const orderIds = Array.from(new Set(chOrders.map((o) => o.order_id).filter(Boolean)));
        const todayIstStr = new Date(Date.now() + 5.5 * 3600 * 1000).toISOString().slice(0, 10);
        let needToday = false;
        let needTomorrow = false;
        for (const o of chOrders) {
          const refIso = o.cpt_at || o.order_date;
          if (!refIso) {
            needToday = true;
            needTomorrow = true;
            continue;
          }
          const dStr = new Date(new Date(refIso).getTime() + 5.5 * 3600 * 1000).toISOString().slice(0, 10);
          if (dStr <= todayIstStr) needToday = true;
          else needTomorrow = true;
        }
        if (!needToday && !needTomorrow) {
          needToday = true;
          needTomorrow = true;
        }
        const dateFlags = { today: needToday, tomorrow: needTomorrow, future: false };
        const resp = await fetch('/api/order-actions', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${session.access_token}` },
          body: JSON.stringify({
            action: apiCh === 'flex' ? 'flex_chain' : 'oms_process',
            channel: apiCh,
            dates: dateFlags,
            sellerflex_dates: dateFlags,
            batch_name: picklistIds[0] || undefined,
            order_ids: orderIds,
            dry_run: dryRun,
          }),
        });
        const data = await resp.json().catch(() => ({}));
        if (resp.ok) {
          msgs.push(`${ch} (${orderIds.length} ord)${dryRun ? ' [DRY]' : ''}`);
        } else {
          hadErr = true;
          msgs.push(`${ch}: ${data?.error || 'failed'}`);
        }
      }
      setToast({
        kind: hadErr ? 'err' : 'ok',
        text: hadErr ? `Some queues failed — ${msgs.join(' · ')}` : `Queued ${dryRun ? 'dry-run' : 'processing'}: ${msgs.join(' · ')}`,
      });
    } finally {
      setBusy(null);
    }
  };

  const triggerFallback = async (orders: CptOrderItem[]) => {
    if (!session?.access_token || orders.length === 0) return;
    setBusy('fallback');
    setToast(null);
    try {
      const ch = orders[0].channel.toLowerCase();
      const orderIds = Array.from(new Set(orders.map((o) => o.order_id).filter(Boolean)));
      const resp = await fetch('/api/order-actions', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${session.access_token}` },
        body: JSON.stringify({
          action: 'platform_fallback',
          channel: ch,
          batch_name: orders[0].picklist_id || '',
          order_ids: orderIds,
          error_reason: 'manual_urgent_fallback',
        }),
      });
      const data = await resp.json().catch(() => ({}));
      setToast({
        kind: resp.ok ? 'ok' : 'err',
        text: resp.ok ? data?.message || `Fallback queued for ${orders[0].channel}.` : data?.error || 'Fallback failed.',
      });
    } finally {
      setBusy(null);
    }
  };

  const renderSortIcon = (col: SortCol) => {
    if (sortCol !== col) return <ArrowUpDown className="w-3 h-3 opacity-40 inline ml-0.5" />;
    return sortDir === 'asc'
      ? <ArrowUp className="w-3 h-3 inline ml-0.5 text-warning" />
      : <ArrowDown className="w-3 h-3 inline ml-0.5 text-warning" />;
  };

  const renderOrderRow = (o: CptOrderItem) => {
    const checked = selected.includes(o.order_id);
    const badge = CH_BADGE[o.channel] || CH_BADGE.OTHER;
    const showMins = o.mins_left !== null && o.mins_left < 60;
    const multiCount = o.line_count || (o.lines?.length ?? 1);
    return (
      <tr
        key={o.order_id}
        className={
          o.urgent
            ? 'bg-danger-soft'
            : o.warning
            ? 'bg-warning-soft'
            : checked
            ? 'bg-warning-soft'
            : 'hover:bg-subtle'
        }
      >
        <td className="px-2.5 py-2">
          <input
            type="checkbox"
            checked={checked}
            onChange={() =>
              setSelected((prev) =>
                checked ? prev.filter((x) => x !== o.order_id) : [...prev, o.order_id]
              )
            }
          />
        </td>
        <td className="px-2.5 py-2 whitespace-nowrap">
          <span className={`inline-flex items-center px-1.5 py-0.5 rounded border text-[11px] font-bold ${badge}`}>
            <ChannelLogo channel={o.channel} />
          </span>
        </td>
        <td className="px-2.5 py-2 whitespace-nowrap">
          <button
            type="button"
            onClick={() => setModalOrder(o)}
            className="font-mono font-semibold text-info hover:underline cursor-pointer"
          >
            {o.order_id}
          </button>
          {o.invoice_number && (
            <span className="ml-1.5 text-[11px] text-fg-muted font-mono">{o.invoice_number}</span>
          )}
        </td>
        <td className="px-2.5 py-2 font-mono text-[11px] text-fg-2 whitespace-nowrap">
          {o.picklist_id || '—'}
        </td>
        <td className="px-2.5 py-2 text-fg-2 font-mono-num whitespace-nowrap">
          <span>{o.sku}</span>
          <span className="ml-1 text-fg-muted">×{o.qty}</span>
          {multiCount > 1 && (
            <span className="ml-1.5 px-1 py-0.2 rounded bg-info-soft text-info border border-info/35 text-[11px] font-bold">
              {multiCount} SKUs
            </span>
          )}
        </td>
        <td className="px-2.5 py-2 font-mono-num whitespace-nowrap text-right text-fg-2">
          {o.order_total ? formatInr(o.order_total) : '—'}
        </td>
        <td className="px-2.5 py-2 font-mono-num whitespace-nowrap">
          {o.cpt_at ? (
            <div className="inline-flex items-center gap-1.5">
              <Clock
                className={`w-3 h-3 shrink-0 ${
                  o.urgent ? 'text-danger' : o.warning ? 'text-warning' : 'text-fg-muted'
                }`}
              />
              <span
                className={
                  o.urgent
                    ? 'font-semibold text-danger'
                    : o.warning
                    ? 'font-semibold text-warning'
                    : 'text-fg'
                }
              >
                {String(o.channel || '').toUpperCase() === 'FK'
                  ? getSlotLabel(o).replace(' · ', ', ').replace('AM', 'am').replace('PM', 'pm')
                  : formatCptDateTime(o.cpt_at)}
              </span>
              {showMins && (
                <span
                  className={`px-1.5 py-0.2 rounded text-[11px] font-bold ${
                    o.urgent
                      ? 'bg-danger-soft text-danger'
                      : o.warning
                      ? 'bg-warning-soft text-warning'
                      : 'bg-subtle text-fg-2'
                  }`}
                >
                  {o.mins_left! <= 0 ? 'DUE' : `${o.mins_left}m left`}
                </span>
              )}
            </div>
          ) : (
            <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-subtle text-fg-2 text-[11px] font-medium">
              Pending
            </span>
          )}
        </td>
        <td className="px-2.5 py-2 whitespace-nowrap">
          {(() => {
            const st = String(o.platform_status || 'OMS only');
            const low = st.toLowerCase();
            const cls =
              low.includes('accept') || low === 'new' || low.includes('new order') || low.includes('ready to pick')
                ? 'bg-warning-soft text-warning border-warning/35 font-semibold'
                : low.includes('to pack') || low.includes('ready to pack') || low.includes('assigned') || low.includes('label')
                ? 'bg-accent-soft text-accent-text border-accent/35 font-semibold'
                : low.includes('upcoming') || low.includes('handover') || low.includes('placed') || low.includes('waiting')
                ? 'bg-info-soft text-info border-info/35 font-medium'
                : low.includes('cancel') || low.includes('sidelin')
                ? 'bg-danger-soft text-danger border-danger/35 font-semibold'
                : low === 'oms only'
                ? 'text-fg-muted border-transparent'
                : 'bg-success-soft text-success border-success/35 font-medium';
            return low === 'oms only' ? (
              <span className="text-fg-muted">{st}</span>
            ) : (
              <span className={`inline-block px-1.5 py-0.5 rounded border text-[11px] ${cls}`}>{st}</span>
            );
          })()}
        </td>
        <td className="px-2.5 py-2 font-medium text-fg whitespace-nowrap">{o.oms_status}</td>
        <td className="px-2.5 py-2 whitespace-nowrap">
          <div className="flex flex-col gap-0.5 text-[11px] font-mono">
            {o.pulse_id ? (
              <span className="inline-block w-fit px-1.5 py-0.2 rounded bg-success-soft text-success border border-success/35 font-bold" title="Processed through Sales Pulse">
                Proc: {o.pulse_id}
              </span>
            ) : o.is_completed ? (
              <span className="text-fg-muted font-sans">Proc: Direct</span>
            ) : (
              <span className="text-fg-muted">—</span>
            )}
            {o.print_id ? (
              <span className="inline-block w-fit px-1.5 py-0.2 rounded bg-accent-soft text-accent-text border border-accent/35 font-bold" title="Printed through Sales Pulse Print Tab">
                Prn: {o.print_id}
              </span>
            ) : o.is_completed ? (
              <span className="text-fg-muted font-sans">Prn: Direct</span>
            ) : null}
          </div>
        </td>
      </tr>
    );
  };

  const renderSharedColGroup = () => (
    <colgroup>
      <col style={{ width: '36px' }} />
      <col style={{ width: '74px' }} />
      <col style={{ width: '185px' }} />
      <col style={{ width: '100px' }} />
      <col style={{ width: '160px' }} />
      <col style={{ width: '88px' }} />
      <col style={{ width: '145px' }} />
      <col style={{ width: '125px' }} />
      <col style={{ width: '100px' }} />
      <col style={{ width: '185px' }} />
    </colgroup>
  );

  const renderTableHeaderWithFilters = (showMasterCheckbox: boolean) => (
    <thead className="bg-subtle text-[11px] text-fg-2 border-b border-line">
      <tr>
        <th className="px-2.5 py-2 w-8">
          {showMasterCheckbox && (
            <input
              type="checkbox"
              checked={allFilteredSelected}
              onChange={toggleSelectAllFiltered}
              title="Select all visible orders"
            />
          )}
        </th>
        <th className="px-2.5 py-2 cursor-pointer select-none whitespace-nowrap" onClick={() => toggleSort('channel')}>
          Channel {renderSortIcon('channel')}
        </th>
        <th className="px-2.5 py-2 cursor-pointer select-none whitespace-nowrap" onClick={() => toggleSort('order_id')}>
          Order ID {renderSortIcon('order_id')}
        </th>
        <th className="px-2.5 py-2 cursor-pointer select-none whitespace-nowrap" onClick={() => toggleSort('picklist_id')}>
          Picklist {renderSortIcon('picklist_id')}
        </th>
        <th className="px-2.5 py-2 cursor-pointer select-none whitespace-nowrap" onClick={() => toggleSort('sku')}>
          SKU · Qty {renderSortIcon('sku')}
        </th>
        <th className="px-2.5 py-2 text-right cursor-pointer select-none whitespace-nowrap" onClick={() => toggleSort('order_total')}>
          Value {renderSortIcon('order_total')}
        </th>
        <th className="px-2.5 py-2 cursor-pointer select-none whitespace-nowrap" onClick={() => toggleSort('cpt_at')}>
          CPT / SLA {renderSortIcon('cpt_at')}
        </th>
        <th className="px-2.5 py-2 cursor-pointer select-none whitespace-nowrap" onClick={() => toggleSort('platform_status')}>
          Channel Status {renderSortIcon('platform_status')}
        </th>
        <th className="px-2.5 py-2 cursor-pointer select-none whitespace-nowrap" onClick={() => toggleSort('oms_status')}>
          OMS Status {renderSortIcon('oms_status')}
        </th>
        <th className="px-2.5 py-2 whitespace-nowrap">App ID (Proc / Prn)</th>
      </tr>
      <tr className="border-t border-line bg-card/90 text-[11px]">
        <th className="px-2 py-1"></th>
        <th className="px-1.5 py-1">
          <select
            value={chFilter}
            onChange={(e) => setChFilter(e.target.value)}
            className="w-full rounded border border-line bg-card px-1 py-0.5 text-fg"
          >
            <option value="ALL">All</option>
            <option value="FLEX">FLEX</option>
            <option value="DF">DF</option>
            <option value="FC">FC</option>
            <option value="FK">FK</option>
          </select>
        </th>
        <th className="px-1.5 py-1">
          <input
            type="text"
            value={orderIdQuery}
            onChange={(e) => setOrderIdQuery(e.target.value)}
            placeholder="Order / Inv…"
            className="w-full rounded border border-line bg-card px-1.5 py-0.5 text-fg"
          />
        </th>
        <th className="px-1.5 py-1">
          <select
            value={picklistFilter}
            onChange={(e) => setPicklistFilter(e.target.value)}
            className="w-full rounded border border-line bg-card px-1 py-0.5 text-fg"
          >
            <option value="ALL">Any</option>
            <option value="NONE">None (—)</option>
            {facetOptions.picklists.map((p) => (
              <option key={p} value={p}>{p}</option>
            ))}
          </select>
        </th>
        <th className="px-1.5 py-1">
          <input
            type="text"
            value={skuQuery}
            onChange={(e) => setSkuQuery(e.target.value)}
            placeholder="Filter SKU…"
            className="w-full rounded border border-line bg-card px-1.5 py-0.5 text-fg"
          />
        </th>
        <th className="px-1.5 py-1"></th>
        <th className="px-1.5 py-1">
          <select
            value={slotFilter}
            onChange={(e) => {
              setSelectedSlotKeys([]);
              setSlotFilter(e.target.value);
            }}
            className="w-full rounded border border-line bg-card px-1 py-0.5 text-fg"
          >
            <option value="ALL">All CPTs</option>
            <option value="URGENT">≤10m Urgent</option>
            <option value="SOON15">≤15m Warn</option>
            <option value="SOON60">≤60m Soon</option>
            {facetOptions.slots.map((s) => (
              <option key={s.key} value={s.key}>{s.label} ({s.count})</option>
            ))}
          </select>
        </th>
        <th className="px-1.5 py-1">
          <select
            value={platformFilter}
            onChange={(e) => setPlatformFilter(e.target.value)}
            className="w-full rounded border border-line bg-card px-1 py-0.5 text-fg"
          >
            <option value="ALL">All</option>
            {facetOptions.platforms.map((p) => (
              <option key={p} value={p}>{p}</option>
            ))}
          </select>
        </th>
        <th className="px-1.5 py-1">
          <select
            value={omsFilter}
            onChange={(e) => setOmsFilter(e.target.value)}
            className="w-full rounded border border-line bg-card px-1 py-0.5 text-fg"
          >
            <option value="ALL">All</option>
            {facetOptions.omsStatuses.map((s) => (
              <option key={s} value={s}>{s}</option>
            ))}
          </select>
        </th>
        <th className="px-1.5 py-1"></th>
      </tr>
    </thead>
  );

  const filteredValue = useMemo(
    () => filtered.reduce((s, o) => s + (o.order_total || 0), 0),
    [filtered]
  );

  return (
    <div className="space-y-3">
      {/* Urgent <=10m SLA Banner */}
      {urgentOrders.length > 0 && (
        <section className="rounded-xl border-2 border-rose-500 bg-danger-soft p-3.5 space-y-2 shadow-sm">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-danger font-bold text-sm">
              <ShieldAlert className="w-5 h-5 animate-pulse" />
              URGENT SLA: {urgentOrders.length} order(s) with ≤ 10 min left!
            </div>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                disabled={busy !== null}
                onClick={() => triggerProcessOrders(urgentOrders, false)}
                className="px-2.5 py-1 rounded-lg bg-danger text-on-accent text-xs font-semibold hover:bg-danger/90 cursor-pointer"
              >
                Process Urgent Now
              </button>
              <button
                type="button"
                disabled={busy !== null}
                onClick={() => triggerFallback(urgentOrders)}
                className="px-2.5 py-1 rounded-lg border border-danger/45 bg-card text-danger text-xs font-semibold hover:bg-danger-soft cursor-pointer"
              >
                Platform Fallback
              </button>
              <button
                type="button"
                onClick={() => markOrdersHandled(urgentOrders.map((o) => o.order_id))}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-success/45 bg-card text-success text-xs font-semibold hover:bg-success-soft cursor-pointer"
                title="Dismiss these urgent SLA orders as already handled"
              >
                <Check className="w-3.5 h-3.5" />
                Mark Handled
              </button>
            </div>
          </div>
          <div className="text-xs text-danger flex flex-wrap gap-2">
            {urgentOrders.slice(0, 6).map((o) => (
              <span
                key={o.order_id}
                className="inline-flex items-center gap-1 font-mono px-2 py-0.5 rounded bg-card border border-danger/35"
              >
                <button
                  type="button"
                  onClick={() => setModalOrder(o)}
                  className="hover:underline cursor-pointer"
                >
                  {o.channel} · {o.order_id} · {o.mins_left! <= 0 ? 'DUE' : `${o.mins_left}m`}
                </button>
                <button
                  type="button"
                  onClick={() => markOrdersHandled([o.order_id])}
                  title={`Mark ${o.order_id} handled`}
                  className="ml-0.5 text-fg-muted hover:text-success cursor-pointer"
                >
                  ×
                </button>
              </span>
            ))}
          </div>
        </section>
      )}

      {/* Command Desk + CPT Waves Container */}
      <section className="bg-card rounded-xl border border-line p-3.5 space-y-3 shadow-2xs">
        {/* Header Row */}
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold text-fg">
              All Orders · CPT &amp; SLA Queue{' '}
              <span className="font-mono-num text-fg-muted">
                ({filtered.length} order{filtered.length === 1 ? '' : 's'}
                {filteredValue > 0 ? ` · ${formatInr(filteredValue)}` : ''})
              </span>
            </h2>
            <p className="text-[11px] text-fg-muted">
              Click any Order ID for full details ·{' '}
              {feed?.updated_at ? `Updated ${formatIstTime(feed.updated_at)} IST` : 'Waiting for sync…'}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            <div className="inline-flex rounded-lg bg-subtle p-0.5 border border-line text-[11px]">
              <button
                type="button"
                onClick={() => setViewMode('waves')}
                className={`inline-flex items-center gap-1 px-2 py-1 rounded-md font-medium cursor-pointer ${
                  viewMode === 'waves' ? 'bg-card text-fg ring-1 ring-line-strong shadow-xs' : 'text-fg-2'
                }`}
              >
                <Layers className="w-3 h-3" /> Waves
              </button>
              <button
                type="button"
                onClick={() => setViewMode('table')}
                className={`inline-flex items-center gap-1 px-2 py-1 rounded-md font-medium cursor-pointer ${
                  viewMode === 'table' ? 'bg-card text-fg ring-1 ring-line-strong shadow-xs' : 'text-fg-2'
                }`}
              >
                <List className="w-3 h-3" /> Table
              </button>
            </div>
            <button
              type="button"
              onClick={() => exportCsv(filtered)}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-line text-xs text-fg-2 hover:bg-subtle cursor-pointer"
              title="Export visible orders to CSV"
            >
              <Download className="w-3.5 h-3.5" /> CSV
            </button>
            <button
              type="button"
              onClick={() => load(true)}
              disabled={loading}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-line text-xs text-fg-2 hover:bg-subtle cursor-pointer"
            >
              {loading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RefreshCw className="w-3.5 h-3.5" />}
              Refresh
            </button>
          </div>
        </div>

        {toast && (
          <div
            className={`text-xs px-3 py-1.5 rounded-lg border flex items-center justify-between gap-2 ${
              toast.kind === 'ok'
                ? 'bg-success-soft border-success/35 text-success'
                : 'bg-danger-soft border-danger/35 text-danger'
            }`}
          >
            <span>{toast.text}</span>
            <button type="button" onClick={() => setToast(null)} className="cursor-pointer opacity-70 hover:opacity-100">
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
        )}

        {/* Day Scope + Channel-Ready Toggle (keeps CPT tab uncluttered; search always scans all dates) */}
        <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
          <div className="flex flex-wrap items-center gap-1">
            {([
              ['today', `Today (${dayCounts.today})`],
              ['tomorrow', `Tomorrow (${dayCounts.tomorrow})`],
              ['future', `Future (${dayCounts.future})`],
              ['all', `All Active (${dayCounts.all})`],
              ['recent', `Processed 3d (${dayCounts.recent})`],
              ['manual', `Manual (${Object.keys(manualOrders).length})`],
            ] as const).map(([k, lbl]) => (
              <button
                key={k}
                type="button"
                onClick={() => {
                  setDayScope(k);
                  setSlotFilter('ALL');
                  setSelectedSlotKeys([]);
                }}
                className={`px-2.5 py-1 rounded-lg border font-semibold cursor-pointer transition-colors ${
                  dayScope === k
                    ? 'bg-accent text-on-accent border-accent'
                    : 'bg-card text-fg-2 border-line hover:bg-subtle'
                }`}
              >
                {lbl}
              </button>
            ))}
          </div>
          <label className="inline-flex items-center gap-1.5 font-medium text-fg-2 cursor-pointer select-none">
            <input
              type="checkbox"
              checked={readyOnly}
              onChange={(e) => setReadyOnly(e.target.checked)}
            />
            Channel-ready only (hide OMS-only)
          </label>
        </div>

        {/* Option A/B Shared CPT Slot Chips (1-click filter & select exact deadline) */}
        <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
          <span className="font-semibold text-fg-muted mr-0.5">CPT Slots:</span>
          <button
            type="button"
            onClick={() => {
              setSlotFilter('ALL');
              setSelectedSlotKeys([]);
            }}
            className={`px-2 py-0.5 rounded-full border font-semibold cursor-pointer ${
              slotFilter === 'ALL' && selectedSlotKeys.length === 0
                ? 'bg-accent text-on-accent border-accent'
                : 'bg-card text-fg-2 border-line hover:bg-subtle'
            }`}
          >
            All ({scopedForFacets.length})
          </button>
          <button
            type="button"
            onClick={() => {
              setSelectedSlotKeys([]);
              setSlotFilter(slotFilter === 'SOON60' ? 'ALL' : 'SOON60');
            }}
            className={`px-2 py-0.5 rounded-full border font-semibold cursor-pointer ${
              slotFilter === 'SOON60'
                ? 'bg-danger text-on-accent border-rose-600'
                : 'bg-danger-soft text-danger border-danger/35 hover:bg-danger-soft'
            }`}
          >
            ≤60m ({soon60Count})
          </button>
          {facetOptions.slots.map((s) => {
            const active = selectedSlotKeys.includes(s.key) || slotFilter === s.key;
            return (
              <button
                key={s.key}
                type="button"
                onClick={() => selectSlot(s.key)}
                title="Click to toggle this CPT wave (select multiple waves together)"
                className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full border font-semibold cursor-pointer ${
                  active
                    ? 'bg-warning text-on-accent border-amber-600'
                    : s.urgent
                    ? 'bg-danger-soft text-danger border-danger/35 hover:bg-danger-soft'
                    : s.key === 'pending'
                    ? 'bg-subtle text-fg-2 border-line hover:bg-subtle'
                    : 'bg-warning-soft text-warning border-warning/35 hover:bg-warning-soft'
                }`}
              >
                {active && <Check className="w-3 h-3" />}
                {s.label} ({s.count})
              </button>
            );
          })}
        </div>

        {/* Global Search + Quick Channel Filter + Clear */}
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <div className="inline-flex rounded-lg bg-subtle p-0.5 border border-line">
            {['ALL', 'FLEX', 'DF', 'FC', 'FK'].map((c) => (
              <button
                key={c}
                type="button"
                onClick={() => setChFilter(c)}
                className={`inline-flex items-center gap-1 px-2 py-1 rounded-md font-medium cursor-pointer ${
                  chFilter === c ? 'bg-card text-fg ring-1 ring-line-strong shadow-xs' : 'text-fg-2'
                }`}
              >
                {c !== 'ALL' ? <ChannelLogo channel={c} showLabel={true} /> : 'ALL'}
              </button>
            ))}
          </div>
          <div className="relative flex-1 min-w-[200px]">
            <Search className="w-3.5 h-3.5 absolute left-2.5 top-2 text-fg-muted" />
            <input
              type="text"
              value={globalQuery}
              onChange={(e) => setGlobalQuery(e.target.value)}
              placeholder="Search Order ID, SKU, Product, Invoice, Picklist, City…"
              className="w-full pl-8 pr-2.5 py-1.5 rounded-lg border border-line bg-card text-fg text-xs"
            />
          </div>
          {hasActiveFilter && (
            <button
              type="button"
              onClick={clearFilters}
              className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-line text-[11px] font-medium text-fg-2 hover:bg-subtle cursor-pointer"
            >
              <X className="w-3 h-3" /> Clear Filters
            </button>
          )}
        </div>

        {/* Sticky Bulk Action Bar */}
        {selectedOrders.length > 0 && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-warning-soft border border-warning/35 px-3 py-2 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-bold text-warning">
                {selectedOrders.length} selected · {selectedTotalQty} units
                {selectedTotalValue > 0 ? ` · ${formatInr(selectedTotalValue)}` : ''}
              </span>
              {Object.entries(selectedChBreakdown).map(([ch, cnt]) => (
                <span key={ch} className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded border text-[11px] font-bold ${CH_BADGE[ch] || CH_BADGE.OTHER}`}>
                  <ChannelLogo channel={ch} /> <span>{cnt}</span>
                </span>
              ))}
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              <button
                type="button"
                disabled={busy !== null}
                onClick={() => triggerProcessOrders(selectedOrders, false)}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-accent text-on-accent font-semibold cursor-pointer disabled:opacity-50"
              >
                <Play className="w-3 h-3" /> Process Selected
              </button>
              <button
                type="button"
                disabled={busy !== null}
                onClick={() => triggerProcessOrders(selectedOrders, true)}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-line bg-card text-fg-2 font-medium cursor-pointer disabled:opacity-50"
              >
                Dry Run
              </button>
              <button
                type="button"
                disabled={busy !== null}
                onClick={() => triggerFallback(selectedOrders)}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-warning/45 bg-card text-warning font-medium cursor-pointer disabled:opacity-50"
              >
                <AlertTriangle className="w-3 h-3" /> Fallback
              </button>
              <button
                type="button"
                onClick={() => copyText(selectedOrders.map((o) => o.order_id).join('\n'), 'bulk')}
                className="inline-flex items-center gap-1 px-2 py-1 rounded-lg border border-line bg-card text-fg-2 font-medium cursor-pointer"
              >
                {copiedKey === 'bulk' ? <Check className="w-3 h-3 text-success" /> : <Copy className="w-3 h-3" />}
                Copy IDs
              </button>
              <button
                type="button"
                onClick={() => setSelected([])}
                className="px-2 py-1 text-[11px] font-medium text-fg-muted hover:text-fg cursor-pointer"
              >
                Clear
              </button>
            </div>
          </div>
        )}

        {/* Option B: Collapsible CPT Waves OR Option A: Single Flat Excel-Style Table */}
        {viewMode === 'waves' ? (
          <div className="space-y-2">
            {/* Global column-filter strip above waves */}
            <div className="border border-line rounded-lg overflow-x-auto">
              <table className="w-full min-w-[1198px] table-fixed text-left text-xs">
                {renderSharedColGroup()}
                {renderTableHeaderWithFilters(true)}
              </table>
            </div>

            {waves.length === 0 ? (
              <div className="text-center text-xs text-fg-muted py-8 border border-dashed border-line rounded-lg">
                No active orders match these filters.
              </div>
            ) : (
              waves.map((w) => {
                const isOpen = expandedWaves[w.key] !== undefined ? expandedWaves[w.key] : w.key !== 'pending';
                const waveIds = w.orders.map((o) => o.order_id);
                const allWaveChecked = waveIds.length > 0 && waveIds.every((id) => selected.includes(id));
                const showWaveMins = w.minMins !== null && w.minMins < 60;
                return (
                  <div
                    key={w.key}
                    className={`border rounded-xl overflow-hidden ${
                      w.urgent ? 'border-danger/45' : 'border-line'
                    }`}
                  >
                    <div
                      className={`px-3 py-2 flex flex-wrap items-center justify-between gap-2 text-xs cursor-pointer ${
                        w.urgent ? 'bg-danger-soft' : w.key === 'pending' ? 'bg-subtle' : 'bg-subtle/80'
                      }`}
                      onClick={() => setExpandedWaves((prev) => ({ ...prev, [w.key]: !isOpen }))}
                    >
                      <div className="flex flex-wrap items-center gap-2">
                        {isOpen ? <ChevronDown className="w-4 h-4 text-fg-muted" /> : <ChevronRight className="w-4 h-4 text-fg-muted" />}
                        <span className={`font-bold ${w.urgent ? 'text-danger' : 'text-fg'}`}>
                          {w.label}
                        </span>
                        {showWaveMins && (
                          <span className={`px-1.5 py-0.2 rounded text-[11px] font-bold ${w.urgent ? 'bg-danger text-on-accent' : 'bg-warning-soft text-warning'}`}>
                            {w.minMins! <= 0 ? 'DUE' : `${w.minMins}m left`}
                          </span>
                        )}
                        <span className="text-fg-muted font-mono-num">
                          {w.orders.length} order{w.orders.length === 1 ? '' : 's'}
                          {w.totalValue > 0 ? ` · ${formatInr(w.totalValue)}` : ''}
                        </span>
                        {Object.entries(w.chCounts).map(([ch, cnt]) => (
                          <span key={ch} className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded border text-[11px] font-bold ${CH_BADGE[ch] || CH_BADGE.OTHER}`}>
                            <ChannelLogo channel={ch} /> <span>{cnt}</span>
                          </span>
                        ))}
                      </div>
                      <div className="flex flex-wrap items-center gap-1.5" onClick={(e) => e.stopPropagation()}>
                        <button
                          type="button"
                          onClick={() => {
                            if (allWaveChecked) {
                              setSelected((prev) => prev.filter((id) => !waveIds.includes(id)));
                            } else {
                              setSelected((prev) => Array.from(new Set([...prev, ...waveIds])));
                            }
                          }}
                          className="px-2 py-0.5 rounded border border-line bg-card text-[11px] font-medium text-fg-2 hover:bg-subtle cursor-pointer"
                        >
                          {allWaveChecked ? 'Deselect Wave' : 'Select Wave'}
                        </button>
                        <button
                          type="button"
                          disabled={busy !== null}
                          onClick={() => triggerProcessOrders(w.orders, true)}
                          className="px-2 py-0.5 rounded border border-line bg-card text-[11px] font-medium text-fg-2 hover:bg-subtle cursor-pointer"
                        >
                          Dry Run
                        </button>
                        <button
                          type="button"
                          disabled={busy !== null}
                          onClick={() => triggerProcessOrders(w.orders, false)}
                          className={`inline-flex items-center gap-1 px-2.5 py-0.5 rounded text-[11px] font-semibold text-on-accent cursor-pointer ${
                            w.urgent ? 'bg-danger hover:bg-danger/90' : 'bg-accent hover:bg-accent/90'
                          }`}
                        >
                          <Play className="w-3 h-3" /> Process Wave
                        </button>
                      </div>
                    </div>

                    {isOpen && (
                      <div className="overflow-x-auto border-t border-line">
                        <table className="w-full min-w-[1198px] table-fixed text-left text-xs">
                          {renderSharedColGroup()}
                          <tbody className="divide-y divide-line">
                            {w.orders.map(renderOrderRow)}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>
        ) : (
          <div className="border border-line rounded-lg overflow-x-auto">
            <table className="w-full min-w-[1198px] table-fixed text-left text-xs">
              {renderSharedColGroup()}
              {renderTableHeaderWithFilters(true)}
              <tbody className="divide-y divide-line">
                {filtered.length === 0 ? (
                  <tr>
                    <td colSpan={10} className="px-3 py-6 text-center text-fg-muted">
                      No active orders match these filters.
                    </td>
                  </tr>
                ) : (
                  filtered.map(renderOrderRow)
                )}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* Rich Order Detail Modal */}
      {modalOrder && (
        <div
          className="fixed inset-0 z-50 bg-slate-950/60 flex items-center justify-center p-4"
          onClick={() => setModalOrder(null)}
        >
          <div
            className="bg-card rounded-xl border border-line max-w-2xl w-full max-h-[85vh] overflow-y-auto p-4 space-y-3 shadow-xl text-xs"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start justify-between gap-2">
              <div className="space-y-0.5">
                <div className="flex flex-wrap items-center gap-2">
                  <span className={`inline-flex items-center px-1.5 py-0.5 rounded border text-[11px] font-bold ${CH_BADGE[modalOrder.channel] || CH_BADGE.OTHER}`}>
                    <ChannelLogo channel={modalOrder.channel} />
                  </span>
                  <h4 className="text-sm font-bold font-mono text-fg">{modalOrder.order_id}</h4>
                  <button
                    type="button"
                    onClick={() => copyText(modalOrder.order_id, 'modal_oid')}
                    className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded border border-line text-[11px] text-fg-2 hover:bg-subtle cursor-pointer"
                  >
                    {copiedKey === 'modal_oid' ? <Check className="w-3 h-3 text-success" /> : <Copy className="w-3 h-3" />}
                    {copiedKey === 'modal_oid' ? 'Copied' : 'Copy'}
                  </button>
                </div>
                <div className="text-[11px] text-fg-muted">
                  {modalOrder.channel_name}
                  {modalOrder.order_date ? ` · Placed ${formatCptDateTime(modalOrder.order_date)}` : ''}
                </div>
              </div>
              <button
                type="button"
                onClick={() => setModalOrder(null)}
                className="p-1 rounded hover:bg-subtle cursor-pointer"
              >
                <X className="w-4 h-4 text-fg-muted" />
              </button>
            </div>

            {/* 4 Key Tiles */}
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
              <div className="rounded-lg border border-line bg-subtle p-2">
                <div className="text-[11px] text-fg-muted">CPT / SLA</div>
                <div className={`font-semibold mt-0.5 ${modalOrder.urgent ? 'text-danger' : 'text-fg'}`}>
                  {modalOrder.cpt_at ? formatCptDateTime(modalOrder.cpt_at) : 'Pending SLA'}
                </div>
                {modalOrder.mins_left !== null && modalOrder.mins_left < 60 && (
                  <div className="text-[11px] font-bold text-danger">
                    {modalOrder.mins_left <= 0 ? 'DUE' : `${modalOrder.mins_left}m left`}
                  </div>
                )}
              </div>
              <div className="rounded-lg border border-line bg-subtle p-2">
                <div className="text-[11px] text-fg-muted">OMS / Platform</div>
                <div className="font-semibold text-fg mt-0.5">{modalOrder.oms_status}</div>
                <div className="text-[11px] text-fg-muted">{modalOrder.platform_status}</div>
              </div>
              <div className="rounded-lg border border-line bg-subtle p-2">
                <div className="text-[11px] text-fg-muted">Order Value</div>
                <div className="font-semibold font-mono-num text-fg mt-0.5">
                  {modalOrder.order_total ? formatInr(modalOrder.order_total) : '—'}
                </div>
                <div className="text-[11px] text-fg-muted">{modalOrder.order_type || '—'}</div>
              </div>
              <div className="rounded-lg border border-line bg-subtle p-2">
                <div className="text-[11px] text-fg-muted">Buyer Location</div>
                <div className="font-semibold text-fg mt-0.5">
                  {[modalOrder.buyer_city, modalOrder.buyer_state].filter(Boolean).join(', ') || '—'}
                </div>
                <div className="text-[11px] font-mono text-fg-muted truncate">
                  {modalOrder.invoice_number ? `Inv: ${modalOrder.invoice_number}` : ''}
                </div>
              </div>
            </div>

            {/* Picklist & Tracker */}
            {(modalOrder.picklist_id || modalOrder.shipment_tracker) && (
              <div className="flex flex-wrap gap-3 text-[11px] px-2.5 py-1.5 rounded-lg bg-subtle border border-line">
                {modalOrder.picklist_id && (
                  <span>
                    <span className="text-fg-muted">Picklist / Batch:</span>{' '}
                    <strong className="font-mono text-fg">{modalOrder.picklist_id}</strong>
                  </span>
                )}
                {modalOrder.shipment_tracker && (
                  <span>
                    <span className="text-fg-muted">Tracker / AWB:</span>{' '}
                    <strong className="font-mono text-fg">{modalOrder.shipment_tracker}</strong>
                  </span>
                )}
              </div>
            )}

            {/* Grouped Line Items Table */}
            <div>
              <div className="font-semibold text-fg-2 mb-1">
                Line Items ({modalOrder.lines?.length || 1} · Total Qty {modalOrder.qty})
              </div>
              <div className="border border-line rounded-lg overflow-x-auto">
                <table className="w-full text-left text-[11px]">
                  <thead className="bg-subtle text-fg-2">
                    <tr>
                      <th className="px-2.5 py-1.5">SKU</th>
                      <th className="px-2.5 py-1.5">Product</th>
                      <th className="px-2.5 py-1.5 text-right">Qty</th>
                      <th className="px-2.5 py-1.5 text-right">Total</th>
                      <th className="px-2.5 py-1.5">Sub-Order ID</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-line">
                    {(modalOrder.lines || []).map((ln) => (
                      <tr key={ln.sub_order_id}>
                        <td className="px-2.5 py-1.5 font-mono font-semibold text-fg whitespace-nowrap">{ln.sku}</td>
                        <td className="px-2.5 py-1.5 text-fg-2 max-w-[200px] truncate" title={ln.product_name || ''}>
                          {ln.product_name || '—'}
                        </td>
                        <td className="px-2.5 py-1.5 text-right font-mono-num">{ln.qty}</td>
                        <td className="px-2.5 py-1.5 text-right font-mono-num">
                          {ln.total ? formatInr(ln.total) : '—'}
                        </td>
                        <td className="px-2.5 py-1.5 font-mono text-[11px] text-fg-muted">{ln.sub_order_id}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>

            {/* Modal Actions */}
            <div className="flex flex-wrap items-center justify-between gap-2 pt-1 border-t border-line">
              <div className="flex flex-wrap gap-1.5">
                <button
                  type="button"
                  disabled={busy !== null}
                  onClick={() => triggerProcessOrders([modalOrder], false)}
                  className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-accent text-on-accent font-semibold hover:bg-accent/90 cursor-pointer disabled:opacity-50"
                >
                  <Play className="w-3 h-3" /> Process Order
                </button>
                <button
                  type="button"
                  disabled={busy !== null}
                  onClick={() => triggerProcessOrders([modalOrder], true)}
                  className="px-2.5 py-1.5 rounded-lg border border-line bg-card text-fg-2 font-medium hover:bg-subtle cursor-pointer"
                >
                  Dry Run
                </button>
                <button
                  type="button"
                  disabled={busy !== null}
                  onClick={() => triggerFallback([modalOrder])}
                  className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-warning/45 bg-warning-soft text-warning font-medium cursor-pointer"
                >
                  <AlertTriangle className="w-3 h-3" /> Platform Fallback
                </button>
              </div>
              {(modalOrder.portal_url || PORTAL_URLS[modalOrder.channel]) && (
                <a
                  href={modalOrder.portal_url || PORTAL_URLS[modalOrder.channel]}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-line text-info font-medium hover:bg-subtle"
                >
                  Open Portal <ExternalLink className="w-3 h-3" />
                </a>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
