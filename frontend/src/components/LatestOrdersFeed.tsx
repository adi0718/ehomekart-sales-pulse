import React, { useMemo, useState } from 'react';
import { Sparkles, ChevronDown, ChevronRight } from 'lucide-react';
import { ChannelLogo, normalizeChannelLogoKey } from './ChannelLogo';
import type { OmsOrder, SkuCatalogItem } from '../types';
import {
  formatINR,
  getChannelColor,
  getPlaceholderThumb,
  isCancelledOrReturned,
  shortChannelLabel,
} from '../lib/formatters';
import { getIstDateStr } from '../lib/logFilters';

interface LatestOrdersFeedProps {
  orders: OmsOrder[];
  skuCatalog: Record<string, SkuCatalogItem>;
}

type FeedWindow = '2h' | '6h' | 'today';

interface GroupedOrderRow {
  key: string;
  channelName: string;
  channelLabel: string;
  channelColor: string;
  skuCode: string;
  rawSku: string;
  brand: string;
  status: string;
  cancelled: boolean;
  latestDate: string | null;
  totalAmount: number;
  totalQty: number;
  items: OmsOrder[];
}

export const LatestOrdersFeed: React.FC<LatestOrdersFeedProps> = ({ orders, skuCatalog }) => {
  const [windowMode, setWindowMode] = useState<FeedWindow>('2h');
  const [localChannel, setLocalChannel] = useState<string>('ALL');
  const [expandedKey, setExpandedKey] = useState<string | null>(null);

  const { groups, channelStrip, totalWindowOrders, totalWindowValue, visibleOrdersCount, visibleOrdersValue } =
    useMemo(() => {
      const now = Date.now();
      const todayIst = getIstDateStr(new Date(now));
      const cutoff =
        windowMode === '2h'
          ? now - 2 * 3600 * 1000
          : windowMode === '6h'
          ? now - 6 * 3600 * 1000
          : 0;

      const sorted = orders
        .filter((o) => {
          if (!o.order_date) return false;
          const dt = new Date(o.order_date);
          const ts = dt.getTime();
          if (Number.isNaN(ts)) return false;
          if (windowMode === 'today') {
            return getIstDateStr(dt) === todayIst;
          }
          return ts >= cutoff;
        })
        .sort((a, b) => {
          const ta = a.order_date ? new Date(a.order_date).getTime() : 0;
          const tb = b.order_date ? new Date(b.order_date).getTime() : 0;
          return tb - ta;
        });

      // Channel strip totals across this time window
      const chMap = new Map<
        string,
        { name: string; label: string; color: string; count: number; sales: number }
      >();
      let allSales = 0;
      for (const o of sorted) {
        const ch = o.channel_name || 'Unknown';
        const ex = chMap.get(ch) || {
          name: ch,
          label: shortChannelLabel(ch),
          color: getChannelColor(ch),
          count: 0,
          sales: 0,
        };
        ex.count += 1;
        ex.sales += o.total || 0;
        allSales += o.total || 0;
        chMap.set(ch, ex);
      }

      const filteredByLocalChannel =
        localChannel === 'ALL'
          ? sorted
          : sorted.filter((o) => (o.channel_name || 'Unknown') === localChannel);

      // Group consecutive identical (channel_name + product_sku_code) orders cleanly
      const grouped: GroupedOrderRow[] = [];
      for (const o of filteredByLocalChannel.slice(0, 60)) {
        const ch = o.channel_name || 'Unknown';
        const sku = o.product_sku_code || 'UNKNOWN';
        const prev = grouped[grouped.length - 1];
        if (prev && prev.channelName === ch && prev.skuCode === sku) {
          prev.totalAmount += o.total || 0;
          prev.totalQty += o.qty || 1;
          prev.items.push(o);
        } else {
          grouped.push({
            key: o.channel_sub_order_id,
            channelName: ch,
            channelLabel: shortChannelLabel(ch),
            channelColor: getChannelColor(ch),
            skuCode: sku,
            rawSku: o.channel_sku_raw || '',
            brand: o.brand || '',
            status: o.order_status || 'Pending',
            cancelled: isCancelledOrReturned(o.order_status),
            latestDate: o.order_date,
            totalAmount: o.total || 0,
            totalQty: o.qty || 1,
            items: [o],
          });
        }
      }

      const visVal = filteredByLocalChannel.reduce((s, o) => s + (o.total || 0), 0);
      return {
        groups: grouped.slice(0, 25),
        channelStrip: Array.from(chMap.values()).sort((a, b) => b.sales - a.sales),
        totalWindowOrders: sorted.length,
        totalWindowValue: allSales,
        visibleOrdersCount: filteredByLocalChannel.length,
        visibleOrdersValue: visVal,
      };
    }, [orders, windowMode, localChannel]);

  const ROW_GRID =
    'grid items-center gap-x-3 px-3 sm:px-4 py-2 grid-cols-[54px_1fr_auto] sm:grid-cols-[100px_112px_minmax(0,1fr)_90px_92px]';

  return (
    <section className="bg-card rounded-xl border border-line shadow-2xs overflow-hidden">
      <div className="px-3.5 sm:px-4 py-2.5 border-b border-line flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 flex-wrap">
          <h2 className="text-sm font-semibold text-fg flex items-center gap-1.5">
            <Sparkles className="w-3.5 h-3.5 text-warning" />
            Latest Orders ({windowMode === '2h' ? '2h' : windowMode === '6h' ? '6h' : 'Today'})
          </h2>
          <span className="inline-flex items-center gap-1.5 text-[11px] font-semibold px-2 py-0.5 rounded-full bg-success-soft text-success font-mono-num">
            <span className="w-1.5 h-1.5 rounded-full bg-success animate-pulse" />
            {visibleOrdersCount} live · {formatINR(visibleOrdersValue)}
          </span>
        </div>

        <div className="inline-flex rounded-lg bg-subtle p-0.5 border border-line text-xs font-medium">
          {(
            [
              ['2h', '2H'],
              ['6h', '6H'],
              ['today', 'Today'],
            ] as [FeedWindow, string][]
          ).map(([key, label]) => (
            <button
              key={key}
              type="button"
              onClick={() => setWindowMode(key)}
              className={`min-h-[34px] px-3 py-1 rounded-md transition-colors cursor-pointer ${
                windowMode === key
                  ? 'bg-accent text-on-accent shadow-xs'
                  : 'text-fg-2 hover:text-fg'
              }`}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {/* Interactive Clickable Channel Filter Strip (All + Each Channel) */}
      {totalWindowOrders > 0 && (
        <div className="px-3.5 sm:px-4 py-2 bg-subtle/70 border-b border-line flex items-center gap-1.5 overflow-x-auto no-scrollbar">
          <button
            type="button"
            onClick={() => setLocalChannel('ALL')}
            className={`inline-flex items-center gap-1.5 min-h-[32px] px-3 py-1 rounded-full border text-[11px] font-mono-num shrink-0 cursor-pointer transition-colors ${
              localChannel === 'ALL'
                ? 'bg-accent text-on-accent border-accent shadow-xs'
                : 'bg-card text-fg-2 border-line hover:bg-subtle'
            }`}
          >
            <span className="font-bold">All</span>
            <span>{totalWindowOrders}</span>
            <span className="opacity-60">·</span>
            <span className="font-bold">{formatINR(totalWindowValue)}</span>
          </button>

          {channelStrip.map((c) => {
            const isSel = localChannel === c.name;
            return (
              <button
                key={c.name}
                type="button"
                onClick={() => setLocalChannel(isSel ? 'ALL' : c.name)}
                style={
                  isSel
                    ? {
                        borderColor: c.color,
                        backgroundColor: `${c.color}18`,
                      }
                    : undefined
                }
                className={`inline-flex items-center gap-1.5 min-h-[32px] px-2.5 py-1 rounded-full border text-[11px] font-mono-num shrink-0 cursor-pointer transition-colors ${
                  isSel
                    ? 'font-bold ring-1 ring-line-strong'
                    : 'bg-card border-line hover:bg-subtle'
                }`}
              >
                {normalizeChannelLogoKey(c.name) !== 'other' ? (
                  <ChannelLogo channel={c.name} showLabel={false} />
                ) : (
                  <span className="w-2 h-2 rounded-full shrink-0" style={{ backgroundColor: c.color }} />
                )}
                <span className="font-semibold text-fg">{c.label}</span>
                <span className="font-bold text-fg">{c.count}</span>
                <span className="text-fg-muted">·</span>
                <span className="font-bold text-fg">{formatINR(c.sales)}</span>
              </button>
            );
          })}
        </div>
      )}

      {groups.length === 0 ? (
        <div className="py-5 text-center text-xs text-fg-muted">
          No orders recorded in this time window for the selected channel.
        </div>
      ) : (
        <div className="max-h-[420px] overflow-y-auto overscroll-contain">
          {/* Desktop Sticky Header */}
          <div
            className={`hidden sm:grid sticky top-0 z-10 ${ROW_GRID} bg-subtle border-b border-line text-[11px] font-semibold uppercase tracking-wide text-fg-muted`}
          >
            <span>Time</span>
            <span>Channel</span>
            <span>Mapped EK-SKU</span>
            <span>Status</span>
            <span className="text-right">Amount</span>
          </div>

          <ul className="divide-y divide-line">
            {groups.map((g) => {
              const dt = g.latestDate ? new Date(g.latestDate) : null;
              const minsAgo = dt ? Math.max(1, Math.round((Date.now() - dt.getTime()) / 60000)) : 0;
              const agoShort =
                minsAgo < 60 ? `${minsAgo}m` : `${Math.floor(minsAgo / 60)}h ${minsAgo % 60}m`;
              const istTime = dt
                ? dt.toLocaleTimeString('en-IN', {
                    timeZone: 'Asia/Kolkata',
                    hour: '2-digit',
                    minute: '2-digit',
                    hour12: true,
                  })
                : '';

              const baseKey = g.skuCode.split(' | ')[0];
              const rawCat = g.rawSku ? skuCatalog[g.rawSku] : undefined;
              const cat = skuCatalog[g.skuCode] || skuCatalog[baseKey];
              const thumb =
                (rawCat?.image_url && !rawCat.image_url.includes('placehold.co')
                  ? rawCat.image_url
                  : '') ||
                cat?.image_url ||
                getPlaceholderThumb(g.skuCode);

              const isMulti = g.items.length > 1;
              const isExpanded = expandedKey === g.key;
              const isNew = g.status.toLowerCase() === 'new' || minsAgo <= 15;

              return (
                <li key={g.key}>
                  <div
                    onClick={() => isMulti && setExpandedKey(isExpanded ? null : g.key)}
                    style={{ borderLeftColor: g.channelColor }}
                    className={`${ROW_GRID} border-l-4 min-h-[54px] text-xs transition-colors ${
                      isMulti ? 'cursor-pointer hover:bg-subtle/90' : 'hover:bg-subtle/70'
                    }`}
                  >
                    <div className="leading-tight font-mono-num">
                      <div className="text-xs font-bold text-fg tabular-nums">{agoShort}</div>
                      <div className="hidden sm:block text-[11px] text-fg-muted">{istTime}</div>
                    </div>

                    <span
                      className="hidden sm:inline-flex items-center gap-1 w-fit px-2 py-0.5 rounded-full text-[11px] font-semibold truncate"
                      style={{ backgroundColor: `${g.channelColor}18`, color: g.channelColor }}
                    >
                      {normalizeChannelLogoKey(g.channelName) !== 'other' && (
                        <ChannelLogo channel={g.channelName} showLabel={false} />
                      )}
                      {g.channelLabel}
                    </span>

                    <div className="flex items-center gap-2.5 min-w-0">
                      <img
                        src={thumb}
                        alt={g.skuCode}
                        className="w-9 h-9 rounded-lg object-cover border border-line bg-subtle shrink-0"
                      />
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-1.5">
                          <span className="font-mono font-bold text-xs sm:text-[13px] text-fg truncate">
                            {g.skuCode}
                          </span>
                          {(isMulti || g.totalQty > 1) && (
                            <span className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-subtle border border-line text-fg text-[11px] font-bold font-mono-num shrink-0">
                              ×{isMulti ? g.items.length : g.totalQty}
                              {isMulti &&
                                (isExpanded ? (
                                  <ChevronDown className="w-2.5 h-2.5" />
                                ) : (
                                  <ChevronRight className="w-2.5 h-2.5" />
                                ))}
                            </span>
                          )}
                          {g.brand && (
                            <span className="hidden sm:inline px-1.5 py-0.5 rounded bg-subtle text-fg-2 text-[11px] font-semibold shrink-0">
                              {g.brand}
                            </span>
                          )}
                        </div>
                        <div className="sm:hidden flex items-center gap-1 text-[11px] text-fg-muted truncate mt-0.5">
                          {normalizeChannelLogoKey(g.channelName) !== 'other' && (
                            <ChannelLogo channel={g.channelName} showLabel={false} />
                          )}
                          <span className="font-semibold" style={{ color: g.channelColor }}>
                            {g.channelLabel}
                          </span>
                          <span className="truncate">{g.brand ? ` · ${g.brand}` : ''} · {g.status}</span>
                        </div>
                      </div>
                    </div>

                    <span className="hidden sm:inline-flex items-center gap-1.5 text-xs font-medium text-fg-2 truncate">
                      <span
                        className={`w-2 h-2 rounded-full shrink-0 ${
                          g.cancelled
                            ? 'bg-danger'
                            : isNew
                            ? 'bg-success'
                            : 'bg-warning'
                        }`}
                      />
                      {g.status}
                    </span>

                    <span className="text-right font-mono-num font-extrabold text-xs sm:text-sm text-fg tabular-nums shrink-0">
                      {formatINR(g.totalAmount)}
                    </span>
                  </div>

                  {isMulti && isExpanded && (
                    <div className="bg-subtle/70 border-t border-line px-4 py-2 space-y-1">
                      {g.items.map((ord) => {
                        const oTime = ord.order_date
                          ? new Date(ord.order_date).toLocaleTimeString('en-IN', {
                              timeZone: 'Asia/Kolkata',
                              hour: '2-digit',
                              minute: '2-digit',
                              hour12: true,
                            })
                          : '';
                        return (
                          <div
                            key={ord.channel_sub_order_id}
                            className="flex items-center justify-between text-[11px] text-fg-2 font-mono-num"
                          >
                            <span>
                              {oTime} · #{ord.channel_order_id || ord.channel_sub_order_id} · {ord.order_status}
                            </span>
                            <span className="font-bold text-fg">{formatINR(ord.total)}</span>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </section>
  );
};
