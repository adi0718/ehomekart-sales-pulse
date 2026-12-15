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
} from 'lucide-react';
import type { OmsOrder, SkuCatalogItem } from '../types';
import {
  channelBadgeCode,
  formatINR,
  getPlaceholderThumb,
  isCancelledOrReturned,
  shortChannelLabel,
} from '../lib/formatters';

interface SkuTableProps {
  orders: OmsOrder[];
  skuCatalog: Record<string, SkuCatalogItem>;
  onEditSku: (sku: SkuCatalogItem) => void;
}

type SortKey = 'sku' | 'category' | 'units' | 'cancelled' | 'sales';

interface AggregatedSkuRow {
  skuCode: string;
  catalog: SkuCatalogItem;
  category: string;
  brand: string;
  packQty: number;
  unitsSold: number;
  basePiecesSold: number;
  cancelledUnits: number;
  grossSales: number;
  channelCounts: Record<string, number>;
  rawSkus: string[];
  orders: OmsOrder[];
}

export const SkuTable: React.FC<SkuTableProps> = ({ orders, skuCatalog, onEditSku }) => {
  const [search, setSearch] = useState('');
  const [selectedCategory, setSelectedCategory] = useState('ALL');
  const [sortKey, setSortKey] = useState<SortKey>('sales');
  const [sortAsc, setSortAsc] = useState(false);
  const [expandedSku, setExpandedSku] = useState<string | null>(null);

  const { rows, categories } = useMemo(() => {
    const map = new Map<string, AggregatedSkuRow>();
    const catSet = new Set<string>();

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
        entry = {
          skuCode,
          catalog: catalogItem,
          category,
          brand: o.brand || '',
          packQty: o.pack_qty || 1,
          unitsSold: 0,
          basePiecesSold: 0,
          cancelledUnits: 0,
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
    };
  }, [orders, skuCatalog]);

  const filteredAndSorted = useMemo(() => {
    const q = search.trim().toLowerCase();
    const filtered = rows.filter((r) => {
      if (selectedCategory !== 'ALL' && r.category !== selectedCategory) return false;
      if (!q) return true;
      return (
        r.skuCode.toLowerCase().includes(q) ||
        r.catalog.display_name.toLowerCase().includes(q) ||
        r.category.toLowerCase().includes(q)
      );
    });

    filtered.sort((a, b) => {
      let cmp = 0;
      if (sortKey === 'sku') cmp = a.skuCode.localeCompare(b.skuCode);
      else if (sortKey === 'category') cmp = a.category.localeCompare(b.category);
      else if (sortKey === 'units') cmp = a.unitsSold - b.unitsSold;
      else if (sortKey === 'cancelled') cmp = a.cancelledUnits - b.cancelledUnits;
      else cmp = a.grossSales - b.grossSales;
      return sortAsc ? cmp : -cmp;
    });

    return filtered;
  }, [rows, search, selectedCategory, sortKey, sortAsc]);

  const handleSort = (key: SortKey) => {
    if (sortKey === key) setSortAsc(!sortAsc);
    else {
      setSortKey(key);
      setSortAsc(false);
    }
  };

  const getCategoryStyle = (cat: string) => {
    const upper = cat.toUpperCase();
    if (upper.includes('SLIDE')) return 'bg-indigo-50 text-indigo-700 border-indigo-200';
    if (upper.includes('SCOOTER')) return 'bg-amber-50 text-amber-700 border-amber-200';
    if (upper.includes('SWING')) return 'bg-emerald-50 text-emerald-700 border-emerald-200';
    if (upper.includes('TRICYCLE') || upper.includes('RIDE')) return 'bg-sky-50 text-sky-700 border-sky-200';
    return 'bg-slate-100 text-slate-700 border-slate-200';
  };

  return (
    <section className="bg-white rounded-xl border border-slate-200 shadow-2xs overflow-hidden">
      {/* Table Header & Controls */}
      <div className="px-5 py-4 border-b border-slate-200 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold text-slate-900">Product Sales by Mapped EK-SKU</h2>
          <p className="text-xs text-slate-400">
            Showing {filteredAndSorted.length} mapped EK-SKUs across {orders.length.toLocaleString('en-IN')} orders • Click thumbnail to edit image/COGS, or click row to inspect orders
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <div className="relative">
            <Search className="w-3.5 h-3.5 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
            <input
              type="text"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search SKU or product..."
              className="pl-8 pr-3 py-1.5 text-xs border border-slate-200 rounded-lg bg-slate-50 focus:bg-white focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500 w-56"
            />
          </div>

          <select
            value={selectedCategory}
            onChange={(e) => setSelectedCategory(e.target.value)}
            aria-label="Filter Category"
            className="px-2.5 py-1.5 text-xs border border-slate-200 rounded-lg bg-white text-slate-700 focus:outline-none cursor-pointer"
          >
            <option value="ALL">All Categories</option>
            {categories.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>
        </div>
      </div>

      {/* Table */}
      <div className="overflow-x-auto">
        <table className="w-full text-left border-collapse">
          <thead>
            <tr className="bg-slate-50/80 border-b border-slate-200 text-[11px] font-semibold text-slate-500 uppercase tracking-wider">
              <th className="py-3 pl-5 pr-3">
                <button
                  type="button"
                  onClick={() => handleSort('sku')}
                  className="inline-flex items-center gap-1 hover:text-slate-900 cursor-pointer"
                >
                  <span>SKU Photo & Code</span>
                  <ArrowUpDown className="w-3 h-3" />
                </button>
              </th>
              <th className="py-3 px-3">Product Title</th>
              <th className="py-3 px-3">
                <button
                  type="button"
                  onClick={() => handleSort('category')}
                  className="inline-flex items-center gap-1 hover:text-slate-900 cursor-pointer"
                >
                  <span>Category</span>
                  <ArrowUpDown className="w-3 h-3" />
                </button>
              </th>
              <th className="py-3 px-3">Channel Breakdown</th>
              <th className="py-3 px-3 text-right">
                <button
                  type="button"
                  onClick={() => handleSort('units')}
                  className="inline-flex items-center gap-1 hover:text-slate-900 cursor-pointer"
                >
                  <span>Units Sold</span>
                  <ArrowUpDown className="w-3 h-3" />
                </button>
              </th>
              <th className="py-3 px-3 text-right">
                <button
                  type="button"
                  onClick={() => handleSort('cancelled')}
                  className="inline-flex items-center gap-1 hover:text-slate-900 cursor-pointer"
                >
                  <span>Cancelled</span>
                  <ArrowUpDown className="w-3 h-3" />
                </button>
              </th>
              <th className="py-3 pl-3 pr-5 text-right">
                <button
                  type="button"
                  onClick={() => handleSort('sales')}
                  className="inline-flex items-center gap-1 hover:text-slate-900 cursor-pointer"
                >
                  <span>Gross Sales (₹)</span>
                  <ArrowUpDown className="w-3 h-3" />
                </button>
              </th>
            </tr>
          </thead>

          <tbody className="divide-y divide-slate-100 text-xs">
            {filteredAndSorted.length === 0 ? (
              <tr>
                <td colSpan={7} className="py-12 text-center text-slate-400">
                  No SKUs found for the selected filters.
                </td>
              </tr>
            ) : (
              filteredAndSorted.map((row) => {
                const isExpanded = expandedSku === row.skuCode;
                const thumbUrl = row.catalog.image_url || getPlaceholderThumb(row.skuCode);

                return (
                  <React.Fragment key={row.skuCode}>
                    <tr
                      onClick={() => setExpandedSku(isExpanded ? null : row.skuCode)}
                      className={`hover:bg-slate-50/90 transition-colors cursor-pointer ${
                        isExpanded ? 'bg-blue-50/30' : ''
                      }`}
                    >
                      {/* Thumbnail + EK-SKU Code */}
                      <td className="py-3 pl-5 pr-3">
                        <div className="flex items-center gap-3">
                          <span className="text-slate-400">
                            {isExpanded ? (
                              <ChevronDown className="w-4 h-4" />
                            ) : (
                              <ChevronRight className="w-4 h-4" />
                            )}
                          </span>
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              onEditSku(row.catalog);
                            }}
                            title="Click to update SKU image or COGS"
                            className="relative group w-11 h-11 rounded-lg border border-slate-200 bg-slate-50 overflow-hidden shrink-0 cursor-pointer"
                          >
                            <img
                              src={thumbUrl}
                              alt={row.skuCode}
                              className="w-full h-full object-cover"
                            />
                            <span className="absolute inset-0 bg-slate-900/45 opacity-0 group-hover:opacity-100 transition-opacity flex items-center justify-center text-white">
                              <Pencil className="w-3.5 h-3.5" />
                            </span>
                          </button>
                          <div>
                            <span className="font-mono font-semibold text-slate-900 text-xs">
                              {row.skuCode}
                            </span>
                            {row.catalog.unit_cogs > 0 && (
                              <p className="text-[10px] text-slate-400 font-mono-num">
                                COGS: {formatINR(row.catalog.unit_cogs)}
                              </p>
                            )}
                          </div>
                        </div>
                      </td>

                      {/* Product Title */}
                      <td className="py-3 px-3 max-w-xs">
                        <p className="text-slate-700 font-medium truncate" title={row.catalog.display_name}>
                          {row.catalog.display_name}
                        </p>
                      </td>

                      {/* Category & Brand Badge */}
                      <td className="py-3 px-3">
                        <div className="flex flex-wrap items-center gap-1">
                          <span
                            className={`inline-flex items-center px-2 py-0.5 rounded-md text-[11px] font-medium border ${getCategoryStyle(
                              row.category
                            )}`}
                          >
                            {row.category}
                          </span>
                          {row.brand && (
                            <span className="inline-flex items-center px-1.5 py-0.5 rounded text-[10px] font-semibold bg-slate-100 text-slate-600 border border-slate-200">
                              {row.brand}
                            </span>
                          )}
                        </div>
                      </td>

                      {/* Channel Breakdown Pills */}
                      <td className="py-3 px-3">
                        <div className="flex flex-wrap items-center gap-1.5">
                          {Object.entries(row.channelCounts).map(([chName, count]) => {
                            const badge = channelBadgeCode(chName);
                            return (
                              <span
                                key={chName}
                                title={chName}
                                className={`inline-flex items-center gap-1 px-2 py-0.5 rounded text-[11px] font-medium border ${badge.colorClass}`}
                              >
                                <span>{badge.code}</span>
                                <span className="font-mono-num font-bold">{count}</span>
                              </span>
                            );
                          })}
                        </div>
                      </td>

                      {/* Units Sold */}
                      <td className="py-3 px-3 text-right font-mono-num font-semibold text-slate-900">
                        <div>{row.unitsSold.toLocaleString('en-IN')}</div>
                        {row.basePiecesSold !== row.unitsSold && (
                          <div className="text-[10px] font-normal text-slate-400">
                            {row.basePiecesSold.toLocaleString('en-IN')} pcs
                          </div>
                        )}
                      </td>

                      {/* Cancelled Units */}
                      <td className="py-3 px-3 text-right font-mono-num">
                        {row.cancelledUnits > 0 ? (
                          <span className="inline-flex items-center px-2 py-0.5 rounded-full bg-rose-50 text-rose-600 font-semibold text-[11px]">
                            {row.cancelledUnits}
                          </span>
                        ) : (
                          <span className="text-slate-300">0</span>
                        )}
                      </td>

                      {/* Gross Sales */}
                      <td className="py-3 pl-3 pr-5 text-right font-mono-num font-semibold text-slate-900">
                        {formatINR(row.grossSales)}
                      </td>
                    </tr>

                    {/* Expandable Inline Drawer */}
                    {isExpanded && (
                      <tr className="bg-slate-50/70">
                        <td colSpan={7} className="px-6 py-4">
                          <div className="bg-white rounded-lg border border-slate-200 overflow-hidden">
                            <div className="px-4 py-2.5 bg-slate-50 border-b border-slate-200 flex items-center justify-between text-[11px] font-semibold text-slate-600">
                              <span>
                                Individual Orders for {row.skuCode} ({row.orders.length})
                              </span>
                              <span className="text-slate-400 font-normal">
                                Showing courier, geography & cancellation reasons
                              </span>
                            </div>
                            <div className="max-h-72 overflow-y-auto divide-y divide-slate-100">
                              {row.orders.map((ord) => {
                                const cancelled = isCancelledOrReturned(ord.order_status);
                                return (
                                  <div
                                    key={ord.channel_sub_order_id}
                                    className="px-4 py-2.5 flex flex-wrap items-center justify-between gap-3 text-xs hover:bg-slate-50/60"
                                  >
                                    <div className="min-w-[200px]">
                                      <div className="flex items-center gap-2">
                                        <span className="font-mono font-medium text-slate-800">
                                          {ord.channel_order_id || ord.channel_sub_order_id}
                                        </span>
                                        <span
                                          className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${
                                            cancelled
                                              ? 'bg-rose-50 text-rose-700'
                                              : 'bg-emerald-50 text-emerald-700'
                                          }`}
                                        >
                                          {ord.order_status}
                                        </span>
                                        <span className="text-[10px] text-slate-400">
                                          {ord.order_type}
                                        </span>
                                      </div>
                                      <p className="text-[11px] text-slate-400 mt-0.5">
                                        {shortChannelLabel(ord.channel_name)} •{' '}
                                        {ord.order_date
                                          ? new Date(ord.order_date).toLocaleString('en-IN', {
                                              timeZone: 'Asia/Kolkata',
                                              dateStyle: 'medium',
                                              timeStyle: 'short',
                                            })
                                          : '—'}
                                      </p>
                                    </div>

                                    <div className="flex items-center gap-4 text-[11px] text-slate-600">
                                      <span className="inline-flex items-center gap-1">
                                        <MapPin className="w-3 h-3 text-slate-400" />
                                        {[ord.buyer_city, ord.buyer_state].filter(Boolean).join(', ') || '—'}
                                      </span>
                                      <span className="inline-flex items-center gap-1">
                                        <Truck className="w-3 h-3 text-slate-400" />
                                        {ord.shipping_company || 'Unassigned'}
                                        {ord.shipment_tracker ? ` (${ord.shipment_tracker})` : ''}
                                      </span>
                                    </div>

                                    {(ord.return_reason || ord.return_sub_reason) && (
                                      <div className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-amber-50 border border-amber-200 text-amber-800 text-[11px]">
                                        <AlertCircle className="w-3 h-3" />
                                        <span>
                                          {[ord.return_reason, ord.return_sub_reason]
                                            .filter(Boolean)
                                            .join(' / ')}
                                        </span>
                                      </div>
                                    )}

                                    <div className="text-right font-mono-num">
                                      <span className="font-semibold text-slate-900">
                                        {formatINR(ord.total)}
                                      </span>
                                      <span className="text-slate-400 ml-1.5">×{ord.qty}</span>
                                    </div>
                                  </div>
                                );
                              })}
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
    </section>
  );
};
