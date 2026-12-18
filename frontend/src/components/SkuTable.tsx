import React, { useMemo, useState } from 'react';
import {
  Search,
  ArrowUpDown,
  ChevronDown,
  ChevronRight,
  Pencil,
  Truck,
  MapPin,
  AlertCircle,
  Copy,
  Check,
} from 'lucide-react';
import type { OmsOrder, SkuCatalogItem } from '../types';
import {
  formatINR,
  getChannelColor,
  getPlaceholderThumb,
  isCancelledOrReturned,
  shortChannelLabel,
} from '../lib/formatters';
import { resolveOrderLineProfit, type PortalProfitsData } from '../lib/portalProfit';

function SkuPlatformBreakdownDrawer({
  skuCode,
  orders,
  skuCatalog,
}: {
  skuCode: string;
  orders: OmsOrder[];
  skuCatalog: Record<string, SkuCatalogItem>;
}) {
  const [expandedVariantKey, setExpandedVariantKey] = useState<string | null>(null);

  const variantGroups = useMemo(() => {
    const map = new Map<
      string,
      {
        key: string;
        channelName: string;
        channelLabel: string;
        channelColor: string;
        platformSku: string;
        totalQty: number;
        cancelledQty: number;
        totalSales: number;
        items: OmsOrder[];
      }
    >();

    for (const ord of orders) {
      const chName = ord.channel_name || 'Unknown';
      const platformSku = (ord.channel_sku_raw || ord.listing_sku_code || ord.product_sku_code || 'UNKNOWN').trim();
      const key = `${chName}:::${platformSku}`;
      const existing = map.get(key) || {
        key,
        channelName: chName,
        channelLabel: shortChannelLabel(chName),
        channelColor: getChannelColor(chName),
        platformSku,
        totalQty: 0,
        cancelledQty: 0,
        totalSales: 0,
        items: [],
      };
      const q = ord.qty || 1;
      if (isCancelledOrReturned(ord.order_status)) {
        existing.cancelledQty += q;
      } else {
        existing.totalQty += q;
      }
      existing.totalSales += ord.total || 0;
      existing.items.push(ord);
      map.set(key, existing);
    }

    return Array.from(map.values()).sort(
      (a, b) => (b.totalQty + b.cancelledQty) - (a.totalQty + a.cancelledQty) || b.totalSales - a.totalSales
    );
  }, [orders]);

  const maxQty = Math.max(...variantGroups.map((v) => v.totalQty + v.cancelledQty), 1);

  return (
    <div className="bg-white rounded-lg border border-slate-200 overflow-hidden">
      <div className="px-3.5 sm:px-4 py-2 bg-slate-50 border-b border-slate-200 flex flex-wrap items-center justify-between gap-2 text-[11px] font-semibold text-slate-600">
        <span>
          Platform SKU Breakdown for <span className="font-mono text-slate-900">{skuCode}</span> ({variantGroups.length} variant{variantGroups.length === 1 ? '' : 's'})
        </span>
        <span className="text-[10px] font-normal text-slate-400">Click any variant to view Order IDs</span>
      </div>

      <div className="divide-y divide-slate-100">
        {variantGroups.map((vg) => {
          const isOpen = expandedVariantKey === vg.key;
          const displayQty = vg.totalQty + vg.cancelledQty;
          const barPct = Math.max(8, Math.round((displayQty / maxQty) * 100));
          const varCat = skuCatalog[vg.platformSku];
          const varThumb =
            varCat?.image_url && !varCat.image_url.includes('placehold.co') ? varCat.image_url : '';

          return (
            <div key={vg.key}>
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  setExpandedVariantKey(isOpen ? null : vg.key);
                }}
                style={{ borderLeftColor: vg.channelColor }}
                className={`w-full text-left border-l-4 px-3.5 sm:px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 text-xs transition-colors cursor-pointer ${
                  isOpen ? 'bg-blue-50/35' : 'hover:bg-slate-50/80'
                }`}
              >
                <div className="flex items-center gap-2 min-w-0 flex-1">
                  <span className="text-slate-400 shrink-0">
                    {isOpen ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
                  </span>

                  <span
                    className="px-2 py-0.5 rounded-full text-[10px] font-bold shrink-0"
                    style={{ backgroundColor: `${vg.channelColor}18`, color: vg.channelColor }}
                  >
                    {vg.channelLabel}
                  </span>

                  {varThumb && (
                    <img
                      src={varThumb}
                      alt={vg.platformSku}
                      className="w-6 h-6 rounded object-cover border border-slate-200 shrink-0"
                    />
                  )}

                  <span className="font-mono font-bold text-slate-900 truncate">{vg.platformSku}</span>
                </div>

                <div className="flex items-center gap-3 shrink-0 ml-auto">
                  <div className="hidden sm:block w-24 h-1.5 bg-slate-100 rounded-full overflow-hidden">
                    <div
                      className="h-full rounded-full"
                      style={{ width: `${barPct}%`, backgroundColor: vg.channelColor }}
                    />
                  </div>
                  <span className="px-2 py-0.5 rounded bg-slate-100 text-slate-900 font-mono-num font-extrabold text-xs">
                    × {displayQty}
                  </span>
                  <span className="font-mono-num font-semibold text-slate-700 w-20 text-right">
                    {formatINR(vg.totalSales)}
                  </span>
                </div>
              </button>

              {/* Level 2: Individual Order IDs for this Channel + Platform SKU */}
              {isOpen && (
                <div className="bg-slate-50/75 border-t border-slate-100 max-h-60 overflow-y-auto divide-y divide-slate-100 pl-6 sm:pl-9 pr-3.5 sm:pr-4">
                  {vg.items.map((ord) => {
                    const cancelled = isCancelledOrReturned(ord.order_status);
                    return (
                      <div
                        key={ord.channel_sub_order_id}
                        className="py-2 flex flex-wrap items-center justify-between gap-2 text-xs"
                      >
                        <div>
                          <div className="flex items-center gap-2">
                            <span className="font-mono font-medium text-slate-800">
                              {ord.channel_order_id || ord.channel_sub_order_id}
                            </span>
                            <span
                              className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${
                                cancelled ? 'bg-rose-50 text-rose-700' : 'bg-emerald-50 text-emerald-700'
                              }`}
                            >
                              {ord.order_status}
                            </span>
                          </div>
                          <p className="text-[11px] text-slate-400">
                            {ord.order_date
                              ? new Date(ord.order_date).toLocaleString('en-IN', {
                                  timeZone: 'Asia/Kolkata',
                                  dateStyle: 'medium',
                                  timeStyle: 'short',
                                })
                              : '—'}
                          </p>
                        </div>

                        <div className="flex items-center gap-3 text-[11px] text-slate-500">
                          <span className="inline-flex items-center gap-1">
                            <MapPin className="w-3 h-3" />
                            {[ord.buyer_city, ord.buyer_state].filter(Boolean).join(', ') || '—'}
                          </span>
                          <span className="hidden sm:inline-flex items-center gap-1">
                            <Truck className="w-3 h-3" />
                            {ord.shipping_company || 'Unassigned'}
                          </span>
                        </div>

                        {(ord.return_reason || ord.return_sub_reason) && (
                          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-amber-50 text-amber-800 text-[11px]">
                            <AlertCircle className="w-3 h-3" />
                            {[ord.return_reason, ord.return_sub_reason].filter(Boolean).join(' / ')}
                          </span>
                        )}

                        <span className="font-mono-num font-semibold text-slate-900">
                          {formatINR(ord.total)} ×{ord.qty}
                        </span>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

const FIXED_CHANNEL_LANES = [
  { key: 'flex', label: 'Flex', fullName: 'Amazon Flex', color: '#F97316', match: (n: string) => n.toLowerCase().includes('amazon flex') },
  { key: 'fk', label: 'FK', fullName: 'Flipkart', color: '#2563EB', match: (n: string) => n.toLowerCase().includes('flipkart') },
  { key: 'df', label: 'DF', fullName: 'Amazon DF', color: '#F59E0B', match: (n: string) => { const l = n.toLowerCase(); return l.includes('direct fulfillment') || l.includes('amazon df') || l.includes('rk world'); } },
  { key: 'fc', label: 'FC', fullName: 'FirstCry', color: '#EC4899', match: (n: string) => n.toLowerCase().includes('firstcry') },
] as const;

function mapChannelCountsToLanes(counts: Record<string, number>) {
  const laneCounts: Record<string, number> = { flex: 0, fk: 0, df: 0, fc: 0 };
  for (const [chName, count] of Object.entries(counts)) {
    const lane = FIXED_CHANNEL_LANES.find((l) => l.match(chName));
    if (lane) laneCounts[lane.key] += count;
  }
  const maxLane = Math.max(...Object.values(laneCounts), 1);
  return { laneCounts, maxLane };
}

function VerticalChannelUnitsStack({ counts }: { counts: Record<string, number> }) {
  const { laneCounts, maxLane } = mapChannelCountsToLanes(counts);
  return (
    <div className="space-y-1 min-w-[175px] max-w-[230px]">
      {FIXED_CHANNEL_LANES.map((lane) => {
        const val = laneCounts[lane.key] || 0;
        const barPct = val > 0 ? Math.max(8, Math.round((val / maxLane) * 100)) : 0;
        return (
          <div
            key={lane.key}
            title={`${lane.fullName}: ${val} units`}
            className="grid grid-cols-[32px_1fr_24px] items-center gap-2 text-[11px] font-mono-num leading-none"
          >
            <span className="text-slate-600 font-medium">{lane.label}</span>
            <div className="w-full h-2 rounded-full bg-slate-100 overflow-hidden">
              {val > 0 && (
                <div
                  className="h-full rounded-full transition-all"
                  style={{ width: `${barPct}%`, backgroundColor: lane.color }}
                />
              )}
            </div>
            <span className={`text-right ${val > 0 ? 'font-bold text-slate-900' : 'text-slate-300'}`}>
              {val > 0 ? val : '–'}
            </span>
          </div>
        );
      })}
    </div>
  );
}

interface SkuTableProps {
  orders: OmsOrder[];
  skuCatalog: Record<string, SkuCatalogItem>;
  portalProfits?: PortalProfitsData | null;
  showProfit?: boolean;
  onEditSku?: (sku: SkuCatalogItem) => void;
  externalCategory?: string;
  onClearExternalCategory?: () => void;
  unmappedOnly: boolean;
  onToggleUnmappedOnly: (val: boolean) => void;
}

type SortKey = 'sku' | 'brand' | 'units' | 'pieces' | 'cancelled' | 'profit' | 'sales';

interface AggregatedSkuRow {
  skuCode: string;
  catalog: SkuCatalogItem;
  category: string;
  brand: string;
  packQty: number;
  unitsSold: number;
  basePiecesSold: number;
  cancelledUnits: number;
  approxProfit: number;
  grossSales: number;
  channelCounts: Record<string, number>;
  rawSkus: string[];
  orders: OmsOrder[];
}

export const SkuTable: React.FC<SkuTableProps> = ({
  orders,
  skuCatalog,
  portalProfits = null,
  showProfit = true,
  onEditSku,
  externalCategory = 'ALL',
  onClearExternalCategory,
  unmappedOnly,
  onToggleUnmappedOnly,
}) => {
  const [search, setSearch] = useState('');
  const [selectedCategory, setSelectedCategory] = useState('ALL');
  const [sortKey, setSortKey] = useState<SortKey>('sales');
  const [sortAsc, setSortAsc] = useState(false);
  const [expandedSku, setExpandedSku] = useState<string | null>(null);
  const [copiedDigest, setCopiedDigest] = useState(false);

  const effectiveCategory = externalCategory !== 'ALL' ? externalCategory : selectedCategory;

  const { rows, categories, unmappedRowCount } = useMemo(() => {
    const map = new Map<string, AggregatedSkuRow>();
    const catSet = new Set<string>();
    let unmappedCnt = 0;

    for (const o of orders) {
      const skuCode = o.product_sku_code || 'UNKNOWN_SKU';
      const baseCode = skuCode.split(' | ')[0];
      const catalogItem: SkuCatalogItem = skuCatalog[skuCode] || skuCatalog[baseCode] || {
        product_sku_code: skuCode,
        display_name: o.product_name || skuCode,
        category_name: o.category_name || 'MISC',
        image_url: getPlaceholderThumb(skuCode),
        unit_cogs: 0,
        updated_at: o.synced_at,
      };
      const category = catalogItem.category_name || o.category_name || 'MISC';
      catSet.add(category);

      let entry = map.get(skuCode);
      if (!entry) {
        if (skuCode.startsWith('UNMAPPED')) unmappedCnt += 1;
        entry = {
          skuCode,
          catalog: catalogItem,
          category,
          brand: o.brand || '',
          packQty: o.pack_qty || 1,
          unitsSold: 0,
          basePiecesSold: 0,
          cancelledUnits: 0,
          approxProfit: 0,
          grossSales: 0,
          channelCounts: {},
          rawSkus: [],
          orders: [],
        };
        map.set(skuCode, entry);
      }

      const qty = o.qty || 0;
      const pack = o.pack_qty || 1;
      if (isCancelledOrReturned(o.order_status)) {
        entry.cancelledUnits += qty;
      } else {
        entry.unitsSold += qty;
        entry.basePiecesSold += qty * pack;
        entry.approxProfit += resolveOrderLineProfit(o, portalProfits, skuCatalog).lineProfit;
      }
      if (o.channel_sku_raw && !entry.rawSkus.includes(o.channel_sku_raw)) {
        entry.rawSkus.push(o.channel_sku_raw);
      }
      entry.grossSales += o.total || 0;

      const ch = o.channel_name || 'Unknown';
      entry.channelCounts[ch] = (entry.channelCounts[ch] || 0) + qty;
      entry.orders.push(o);
    }

    return {
      rows: Array.from(map.values()),
      categories: Array.from(catSet).sort(),
      unmappedRowCount: unmappedCnt,
    };
  }, [orders, skuCatalog, portalProfits]);

  const filteredAndSorted = useMemo(() => {
    const q = search.trim().toLowerCase();
    const filtered = rows.filter((r) => {
      if (unmappedOnly && !r.skuCode.startsWith('UNMAPPED')) return false;
      if (effectiveCategory !== 'ALL' && r.category !== effectiveCategory) return false;
      if (!q) return true;
      return (
        r.skuCode.toLowerCase().includes(q) ||
        r.catalog.display_name.toLowerCase().includes(q) ||
        r.category.toLowerCase().includes(q) ||
        r.brand.toLowerCase().includes(q)
      );
    });

    filtered.sort((a, b) => {
      let cmp = 0;
      if (sortKey === 'sku') cmp = a.skuCode.localeCompare(b.skuCode);
      else if (sortKey === 'brand') cmp = a.brand.localeCompare(b.brand);
      else if (sortKey === 'units') cmp = a.unitsSold - b.unitsSold;
      else if (sortKey === 'pieces') cmp = a.basePiecesSold - b.basePiecesSold;
      else if (sortKey === 'cancelled') cmp = a.cancelledUnits - b.cancelledUnits;
      else if (sortKey === 'profit') cmp = a.approxProfit - b.approxProfit;
      else cmp = a.grossSales - b.grossSales;
      return sortAsc ? cmp : -cmp;
    });

    return filtered;
  }, [rows, search, effectiveCategory, unmappedOnly, sortKey, sortAsc]);

  const handleSort = (key: SortKey) => {
    if (sortKey === key) setSortAsc(!sortAsc);
    else {
      setSortKey(key);
      setSortAsc(false);
    }
  };

  const handleCopyWhatsApp = async () => {
    const totalSales = orders.reduce((s, o) => s + (o.total || 0), 0);
    const chTotals: Record<string, number> = {};
    for (const o of orders) {
      const lbl = shortChannelLabel(o.channel_name);
      chTotals[lbl] = (chTotals[lbl] || 0) + 1;
    }
    const chStr = Object.entries(chTotals)
      .sort((a, b) => b[1] - a[1])
      .map(([k, v]) => `${k}: ${v}`)
      .join(' | ');
    const top3 = filteredAndSorted
      .slice(0, 3)
      .map((r, i) => `${i + 1}. ${r.skuCode} (${r.unitsSold} packs, ${formatINR(r.grossSales)})`)
      .join('\n');

    const text = `*eHomeKart Sales Pulse*\nOrders: ${orders.length} | GMV: ${formatINR(totalSales)}\nChannels: ${chStr}\nTop SKUs:\n${top3}`;
    try {
      await navigator.clipboard.writeText(text);
      setCopiedDigest(true);
      setTimeout(() => setCopiedDigest(false), 2000);
    } catch {
      // Ignore clipboard failures in restricted contexts
    }
  };

  return (
    <section className="bg-white rounded-xl border border-slate-200 shadow-2xs overflow-hidden">
      <div className="px-4 py-3 border-b border-slate-200 flex flex-wrap items-center justify-between gap-2.5">
        <div>
          <h2 className="text-sm font-semibold text-slate-900">Product Sales by Mapped EK-SKU</h2>
          <p className="text-[11px] text-slate-400">
            {filteredAndSorted.length} mapped EK-SKUs • {orders.length.toLocaleString('en-IN')} orders
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="relative">
            <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-1/2 -translate-y-1/2" />
            <input
              type="text"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search SKU, Brand..."
              className="pl-8 pr-2.5 py-1 text-xs border border-slate-200 rounded-lg bg-slate-50 focus:bg-white focus:outline-none focus:ring-2 focus:ring-blue-500/20 w-44"
            />
          </div>

          <select
            value={effectiveCategory}
            onChange={(e) => {
              if (onClearExternalCategory) onClearExternalCategory();
              setSelectedCategory(e.target.value);
            }}
            aria-label="Filter Category"
            className="px-2 py-1 text-xs border border-slate-200 rounded-lg bg-white text-slate-700 focus:outline-none cursor-pointer"
          >
            <option value="ALL">All Categories</option>
            {categories.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>

          <button
            type="button"
            onClick={() => onToggleUnmappedOnly(!unmappedOnly)}
            className={`px-2.5 py-1 text-[11px] font-medium rounded-lg border cursor-pointer transition-colors ${
              unmappedOnly
                ? 'bg-amber-50 border-amber-300 text-amber-800'
                : 'bg-white border-slate-200 text-slate-600 hover:bg-slate-50'
            }`}
          >
            Unmapped ({unmappedRowCount})
          </button>

          <button
            type="button"
            onClick={handleCopyWhatsApp}
            className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium rounded-lg bg-slate-100 hover:bg-slate-200 text-slate-700 cursor-pointer transition-colors"
          >
            {copiedDigest ? <Check className="w-3 h-3 text-emerald-600" /> : <Copy className="w-3 h-3" />}
            <span>{copiedDigest ? 'Copied!' : 'WhatsApp Digest'}</span>
          </button>
        </div>
      </div>

      {/* Mobile Visual Card List (Always shows full SKU photo + Channel Split Chart cleanly) */}
      <div className="md:hidden divide-y divide-slate-100">
        {filteredAndSorted.length === 0 ? (
          <div className="py-10 text-center text-xs text-slate-400">
            No SKUs found for the selected filters.
          </div>
        ) : (
          filteredAndSorted.map((row, idx) => {
            const isExpanded = expandedSku === row.skuCode;
            const thumbUrl = row.catalog.image_url || getPlaceholderThumb(row.skuCode);
            const isMultiPack = row.basePiecesSold > row.unitsSold;
            const maxSales = Math.max(...filteredAndSorted.map((r) => r.grossSales), 1);
            const revShareBar = Math.max(4, Math.round((row.grossSales / maxSales) * 100));

            return (
              <div key={row.skuCode} className="bg-white">
                <div
                  onClick={() => setExpandedSku(isExpanded ? null : row.skuCode)}
                  className={`p-3 space-y-2.5 cursor-pointer transition-colors ${
                    isExpanded ? 'bg-blue-50/30' : 'active:bg-slate-50'
                  }`}
                >
                  <div className="flex items-start gap-3">
                    <button
                      type="button"
                      disabled={!onEditSku}
                      onClick={(e) => {
                        e.stopPropagation();
                        onEditSku?.(row.catalog);
                      }}
                      className={`relative w-12 h-12 rounded-xl border border-slate-200 bg-slate-50 overflow-hidden shrink-0 ${
                        onEditSku ? 'cursor-pointer' : 'cursor-default'
                      }`}
                    >
                      <img src={thumbUrl} alt={row.skuCode} className="w-full h-full object-cover" />
                      {idx < 3 && (
                        <span className="absolute top-0 left-0 px-1 py-0.2 bg-amber-500 text-white text-[9px] font-bold rounded-br-md">
                          #{idx + 1}
                        </span>
                      )}
                    </button>

                    <div className="flex-1 min-w-0">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-mono font-bold text-xs text-slate-900 truncate">
                          {row.skuCode}
                        </span>
                        <span className="font-mono-num font-extrabold text-sm text-slate-900 shrink-0">
                          {formatINR(row.grossSales)}
                        </span>
                      </div>

                      <p className="text-[11px] text-slate-400 truncate mt-0.5">
                        {row.catalog.display_name}
                      </p>

                      <div className="flex items-center justify-between gap-2 mt-1.5 flex-wrap">
                        <div className="flex items-center gap-1.5 flex-wrap">
                          {row.brand && (
                            <span className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-700 text-[10px] font-semibold border border-slate-200">
                              {row.brand}
                            </span>
                          )}
                          <span className="text-[10px] text-slate-500 font-medium">{row.category}</span>
                        </div>

                        <div className="flex items-center gap-1.5 text-[11px] font-mono-num">
                          {showProfit && (
                            <span className="px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-700 font-bold">
                              +{formatINR(row.approxProfit)}
                            </span>
                          )}
                          <span className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-800 font-bold">
                            {row.unitsSold} pk{row.unitsSold === 1 ? '' : 's'}
                            {isMultiPack ? ` (${row.basePiecesSold} pcs)` : ''}
                          </span>
                          {row.cancelledUnits > 0 && (
                            <span className="px-1.5 py-0.5 rounded-full bg-rose-50 text-rose-600 font-semibold text-[10px]">
                              -{row.cancelledUnits}
                            </span>
                          )}
                        </div>
                      </div>
                    </div>
                  </div>

                  {/* Fixed 4-Lane Channel Units (Vertical Stacked Bars on Mobile matching Desktop) */}
                  <div className="space-y-1.5 pt-0.5">
                    <VerticalChannelUnitsStack counts={row.channelCounts} />
                    <div className="w-full h-1 bg-slate-100 rounded-full overflow-hidden">
                      <div
                        className="h-full bg-indigo-500/70 rounded-full"
                        style={{ width: `${revShareBar}%` }}
                      />
                    </div>
                  </div>
                </div>

                {isExpanded && (
                  <div className="px-3 pb-3 bg-slate-50/70 border-t border-slate-100 pt-2">
                    <SkuPlatformBreakdownDrawer
                      skuCode={row.skuCode}
                      orders={row.orders}
                      skuCatalog={skuCatalog}
                    />
                  </div>
                )}
              </div>
            );
          })
        )}
      </div>

      {/* Desktop Visual Table */}
      <div className="hidden md:block overflow-x-auto">
        <table className="w-full text-left border-collapse">
          <thead>
            <tr className="bg-slate-50/90 border-b border-slate-200 text-[10px] font-semibold text-slate-500 uppercase tracking-wider">
              <th className="py-2.5 pl-4 pr-2">
                <button type="button" onClick={() => handleSort('sku')} className="inline-flex items-center gap-1 cursor-pointer">
                  <span>SKU / Product Details</span>
                  <ArrowUpDown className="w-3 h-3" />
                </button>
              </th>
              <th className="py-2.5 px-2">
                <button type="button" onClick={() => handleSort('brand')} className="inline-flex items-center gap-1 cursor-pointer">
                  <span>Brand</span>
                  <ArrowUpDown className="w-3 h-3" />
                </button>
              </th>
              <th className="py-2.5 px-2">Channel Units</th>
              <th className="py-2.5 px-2 text-right">
                <button type="button" onClick={() => handleSort('units')} className="inline-flex items-center gap-1 cursor-pointer">
                  <span>Packs</span>
                  <ArrowUpDown className="w-3 h-3" />
                </button>
              </th>
              <th className="py-2.5 px-2 text-right">
                <button type="button" onClick={() => handleSort('pieces')} className="inline-flex items-center gap-1 cursor-pointer">
                  <span>Base Pcs</span>
                  <ArrowUpDown className="w-3 h-3" />
                </button>
              </th>
              <th className="py-2.5 px-2 text-right">
                <button type="button" onClick={() => handleSort('cancelled')} className="inline-flex items-center gap-1 cursor-pointer">
                  <span>Cancel</span>
                  <ArrowUpDown className="w-3 h-3" />
                </button>
              </th>
              {showProfit && (
                <th className="py-2.5 px-2 text-right">
                  <button type="button" onClick={() => handleSort('profit')} className="inline-flex items-center gap-1 cursor-pointer">
                    <span>Approx Profit</span>
                    <ArrowUpDown className="w-3 h-3" />
                  </button>
                </th>
              )}
              <th className="py-2.5 pl-2 pr-4 text-right">
                <button type="button" onClick={() => handleSort('sales')} className="inline-flex items-center gap-1 cursor-pointer">
                  <span>Gross Sales</span>
                  <ArrowUpDown className="w-3 h-3" />
                </button>
              </th>
            </tr>
          </thead>

          <tbody className="divide-y divide-slate-100 text-xs">
            {filteredAndSorted.length === 0 ? (
              <tr>
                <td colSpan={showProfit ? 8 : 7} className="py-10 text-center text-slate-400">
                  No SKUs found for the selected filters.
                </td>
              </tr>
            ) : (
              filteredAndSorted.map((row, idx) => {
                const isExpanded = expandedSku === row.skuCode;
                const thumbUrl = row.catalog.image_url || getPlaceholderThumb(row.skuCode);
                const isMultiPack = row.basePiecesSold > row.unitsSold;
                const maxSales = Math.max(...filteredAndSorted.map((r) => r.grossSales), 1);
                const revShareBar = Math.max(4, Math.round((row.grossSales / maxSales) * 100));

                return (
                  <React.Fragment key={row.skuCode}>
                    <tr
                      onClick={() => setExpandedSku(isExpanded ? null : row.skuCode)}
                      className={`hover:bg-slate-50/90 transition-colors cursor-pointer ${
                        isExpanded ? 'bg-blue-50/30' : ''
                      }`}
                    >
                      <td className="py-2.5 pl-4 pr-2">
                        <div className="flex items-center gap-2.5">
                          <span className="text-slate-400 shrink-0">
                            {isExpanded ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
                          </span>
                          <button
                            type="button"
                            disabled={!onEditSku}
                            onClick={(e) => {
                              e.stopPropagation();
                              onEditSku?.(row.catalog);
                            }}
                            title={onEditSku ? 'Click to update SKU image or COGS' : row.skuCode}
                            className={`relative group w-11 h-11 rounded-xl border border-slate-200 bg-slate-50 overflow-hidden shrink-0 ${
                              onEditSku ? 'cursor-pointer' : 'cursor-default'
                            }`}
                          >
                            <img src={thumbUrl} alt={row.skuCode} className="w-full h-full object-cover" />
                            {idx < 3 && (
                              <span className="absolute top-0 left-0 px-1 bg-amber-500 text-white text-[9px] font-bold rounded-br-md">
                                #{idx + 1}
                              </span>
                            )}
                            {onEditSku && (
                              <span className="absolute inset-0 bg-slate-900/45 opacity-0 group-hover:opacity-100 transition-opacity flex items-center justify-center text-white">
                                <Pencil className="w-3 h-3" />
                              </span>
                            )}
                          </button>
                          <div className="min-w-0">
                            <div className="font-mono font-bold text-slate-900 text-xs">{row.skuCode}</div>
                            <p className="text-[11px] text-slate-400 truncate max-w-[220px]" title={row.catalog.display_name}>
                              {row.catalog.display_name}
                            </p>
                          </div>
                        </div>
                      </td>

                      <td className="py-2.5 px-2">
                        <div className="flex flex-col items-start gap-0.5">
                          {row.brand && (
                            <span className="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-slate-100 text-slate-700 border border-slate-200">
                              {row.brand}
                            </span>
                          )}
                          <span className="text-[10px] text-slate-400">{row.category}</span>
                        </div>
                      </td>

                      <td className="py-2.5 px-2">
                        <VerticalChannelUnitsStack counts={row.channelCounts} />
                      </td>

                      <td className="py-2.5 px-2 text-right font-mono-num font-semibold text-slate-900 tabular-nums">
                        {row.unitsSold.toLocaleString('en-IN')}
                      </td>

                      <td className="py-2.5 px-2 text-right font-mono-num tabular-nums">
                        {isMultiPack ? (
                          <span className="px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-700 font-semibold text-[11px]">
                            {row.basePiecesSold.toLocaleString('en-IN')}
                          </span>
                        ) : (
                          <span className="text-slate-400">{row.basePiecesSold.toLocaleString('en-IN')}</span>
                        )}
                      </td>

                      <td className="py-2.5 px-2 text-right font-mono-num tabular-nums">
                        {row.cancelledUnits > 0 ? (
                          <span className="px-1.5 py-0.5 rounded-full bg-rose-50 text-rose-600 font-semibold text-[10px]">
                            {row.cancelledUnits}
                          </span>
                        ) : (
                          <span className="text-slate-300">0</span>
                        )}
                      </td>

                      {showProfit && (
                        <td className="py-2.5 px-2 text-right font-mono-num tabular-nums">
                          <div className={`font-bold ${row.approxProfit >= 0 ? 'text-emerald-700' : 'text-rose-600'}`}>
                            {formatINR(row.approxProfit)}
                          </div>
                          <div className="text-[10px] text-slate-500">
                            {row.grossSales > 0 ? `${Math.round((row.approxProfit / row.grossSales) * 1000) / 10}%` : '–'}
                          </div>
                        </td>
                      )}

                      <td className="py-2.5 pl-2 pr-4 text-right font-mono-num font-semibold text-slate-900 tabular-nums">
                        <div>{formatINR(row.grossSales)}</div>
                        <div className="w-20 h-1 bg-slate-100 rounded-full overflow-hidden ml-auto mt-1">
                          <div
                            className="h-full bg-indigo-500/75 rounded-full"
                            style={{ width: `${revShareBar}%` }}
                          />
                        </div>
                      </td>
                    </tr>

                    {isExpanded && (
                      <tr className="bg-slate-50/70">
                        <td colSpan={8} className="px-5 py-3">
                          <SkuPlatformBreakdownDrawer
                            skuCode={row.skuCode}
                            orders={row.orders}
                            skuCatalog={skuCatalog}
                          />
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
    </section>
  );
};
