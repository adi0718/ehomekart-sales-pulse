import React, { useMemo, useState } from 'react';
import { RotateCcw, TrendingUp, TrendingDown } from 'lucide-react';
import { ChannelLogo, normalizeChannelLogoKey } from './ChannelLogo';
import type { OmsOrder, SkuCatalogItem } from '../types';
import { formatINR, getChannelColor, shortChannelLabel } from '../lib/formatters';
import { resolveOrderLineProfit, type PortalProfitsData } from '../lib/portalProfit';

interface ChannelHeroProps {
  /** Orders filtered by Date + Status (used in View by Brand & View by Channel share calculation) */
  orders: OmsOrder[];
  previousOrders?: OmsOrder[];
  comparisonLabel?: string;
  selectedChannel: string;
  selectedBrand: string;
  onSelectChannel: (ch: string) => void;
  onSelectBrand: (brand: string) => void;
  portalProfits?: PortalProfitsData | null;
  skuCatalog?: Record<string, SkuCatalogItem>;
  showProfit?: boolean;
}

export function DeltaBadge({
  current,
  previous,
  suffix = '',
  titlePrefix = 'Previous',
}: {
  current: number;
  previous: number | null;
  suffix?: string;
  titlePrefix?: string;
}) {
  if (previous === null) return null;
  if (previous <= 0) {
    if (current <= 0) return null;
    return (
      <span
        title={`${titlePrefix}: ₹0`}
        className="inline-flex items-center gap-0.5 text-[11px] font-bold px-2 py-0.5 rounded-full bg-success-soft text-success font-mono-num shrink-0"
      >
        NEW{suffix ? ` ${suffix}` : ''}
      </span>
    );
  }
  const pct = Math.round(((current - previous) / previous) * 1000) / 10;
  const isUp = pct >= 0;
  const Icon = isUp ? TrendingUp : TrendingDown;
  return (
    <span
      title={`${titlePrefix}: ${formatINR(previous)}`}
      className={`inline-flex items-center gap-0.5 text-[11px] font-bold px-2 py-0.5 rounded-full font-mono-num shrink-0 ${
        isUp ? 'bg-success-soft text-success' : 'bg-danger-soft text-danger'
      }`}
    >
      <Icon className="w-3 h-3 shrink-0" />
      {isUp ? '+' : ''}
      {pct}%{suffix ? ` ${suffix}` : ''}
    </span>
  );
}

const BRAND_COLORS: Record<string, string> = {
  PLAYGRO: '#6366F1',
  FUNRIDE: '#0EA5E9',
  'OK-PLAY': '#10B981',
  MISC: '#8B5CF6',
};

function getBrandColor(brand: string): string {
  return BRAND_COLORS[brand.toUpperCase()] || '#64748B';
}

const CHANNEL_LANES = [
  { key: 'flex', label: 'Flex', color: '#F97316', match: (n: string) => n.toLowerCase().includes('amazon flex') },
  { key: 'fk', label: 'FK', color: '#2563EB', match: (n: string) => n.toLowerCase().includes('flipkart') },
  { key: 'df', label: 'DF', color: '#F59E0B', match: (n: string) => { const l = n.toLowerCase(); return l.includes('direct fulfillment') || l.includes('amazon df') || l.includes('rk world'); } },
  { key: 'fc', label: 'FC', color: '#EC4899', match: (n: string) => n.toLowerCase().includes('firstcry') },
] as const;

function formatCompactINR(n: number): string {
  if (n <= 0) return '–';
  if (n >= 100000) return `₹${(n / 100000).toFixed(2).replace(/\.00$/, '')}L`;
  if (n >= 1000) return `₹${(n / 1000).toFixed(1).replace(/\.0$/, '')}k`;
  return `₹${Math.round(n)}`;
}

export const ChannelHero: React.FC<ChannelHeroProps> = ({
  orders,
  previousOrders,
  comparisonLabel = 'vs yest',
  selectedChannel,
  selectedBrand,
  onSelectChannel,
  onSelectBrand,
  portalProfits = null,
  skuCatalog = {},
  showProfit = true,
}) => {
  const [viewBy, setViewBy] = useState<'channel' | 'brand'>('channel');
  const [heroMetric, setHeroMetric] = useState<'sales' | 'profit'>('sales');
  const isProfitHero = showProfit && heroMetric === 'profit';

  const {
    channelStats,
    brandStats,
    totalSales,
    totalProfit,
    totalOrders,
    totalPrevSales,
    totalPrevProfit,
    totalPrevOrders,
    hasPrevData,
  } = useMemo(() => {
    const chInput =
      selectedBrand === 'ALL' ? orders : orders.filter((o) => (o.brand || 'MISC') === selectedBrand);
    const chPrevInput =
      selectedBrand === 'ALL'
        ? previousOrders || []
        : (previousOrders || []).filter((o) => (o.brand || 'MISC') === selectedBrand);

    const chMap = new Map<
      string,
      { name: string; label: string; sales: number; profit: number; matchedProfitCnt: number; count: number; color: string }
    >();
    let chTotSales = 0;
    let chTotProfit = 0;
    for (const o of chInput) {
      const name = o.channel_name || 'Unknown';
      const ex = chMap.get(name) || {
        name,
        label: shortChannelLabel(name),
        sales: 0,
        profit: 0,
        matchedProfitCnt: 0,
        count: 0,
        color: getChannelColor(name),
      };
      ex.sales += o.total || 0;
      const { lineProfit, matchedSheet } = resolveOrderLineProfit(o, portalProfits, skuCatalog);
      ex.profit += lineProfit;
      if (matchedSheet) ex.matchedProfitCnt += 1;
      ex.count += 1;
      chTotSales += o.total || 0;
      chTotProfit += lineProfit;
      chMap.set(name, ex);
    }

    const chPrevMap = new Map<string, { sales: number; profit: number; count: number }>();
    let chPrevTot = 0;
    let chPrevProfTot = 0;
    let chPrevCnt = 0;
    for (const o of chPrevInput) {
      const name = o.channel_name || 'Unknown';
      const ex = chPrevMap.get(name) || { sales: 0, profit: 0, count: 0 };
      const { lineProfit } = resolveOrderLineProfit(o, portalProfits, skuCatalog);
      ex.sales += o.total || 0;
      ex.profit += lineProfit;
      ex.count += 1;
      chPrevTot += o.total || 0;
      chPrevProfTot += lineProfit;
      chPrevCnt += 1;
      chPrevMap.set(name, ex);
    }

    const prevChAvail = chPrevInput.length > 0;
    const denomCh = isProfitHero ? Math.max(chTotProfit, 1) : chTotSales;
    const computedChannels = Array.from(chMap.values())
      .sort((a, b) => (isProfitHero ? b.profit - a.profit : b.sales - a.sales))
      .map((item) => {
        const p = chPrevMap.get(item.name);
        const val = isProfitHero ? item.profit : item.sales;
        return {
          ...item,
          sharePct: denomCh > 0 ? Math.max(0, Math.round((val / denomCh) * 1000) / 10) : 0,
          prevSales: prevChAvail ? p?.sales || 0 : null,
          prevProfit: prevChAvail ? p?.profit || 0 : null,
          prevCount: prevChAvail ? p?.count || 0 : null,
        };
      });

    // 2. Brand aggregation (respecting selectedChannel filter if set), each brand split into 4 channels
    const brInput =
      selectedChannel === 'ALL' ? orders : orders.filter((o) => o.channel_name === selectedChannel);
    const brPrevInput =
      selectedChannel === 'ALL'
        ? previousOrders || []
        : (previousOrders || []).filter((o) => o.channel_name === selectedChannel);

    const brMap = new Map<
      string,
      {
        name: string;
        sales: number;
        profit: number;
        count: number;
        color: string;
        laneSales: Record<string, number>;
        laneProfit: Record<string, number>;
        laneRawName: Record<string, string>;
      }
    >();
    let brTotSales = 0;
    let brTotProfit = 0;
    for (const o of brInput) {
      const brand = (o.brand || 'MISC').trim();
      const ex = brMap.get(brand) || {
        name: brand,
        sales: 0,
        profit: 0,
        count: 0,
        color: getBrandColor(brand),
        laneSales: { flex: 0, fk: 0, df: 0, fc: 0 },
        laneProfit: { flex: 0, fk: 0, df: 0, fc: 0 },
        laneRawName: {},
      };
      const { lineProfit } = resolveOrderLineProfit(o, portalProfits, skuCatalog);
      ex.sales += o.total || 0;
      ex.profit += lineProfit;
      ex.count += 1;
      brTotSales += o.total || 0;
      brTotProfit += lineProfit;

      const chName = o.channel_name || '';
      const lane = CHANNEL_LANES.find((l) => l.match(chName));
      if (lane) {
        ex.laneSales[lane.key] += o.total || 0;
        ex.laneProfit[lane.key] += lineProfit;
        if (!ex.laneRawName[lane.key]) ex.laneRawName[lane.key] = chName;
      }
      brMap.set(brand, ex);
    }

    const brPrevMap = new Map<string, { sales: number; profit: number; count: number }>();
    let brPrevTot = 0;
    let brPrevProfTot = 0;
    let brPrevCnt = 0;
    for (const o of brPrevInput) {
      const brand = (o.brand || 'MISC').trim();
      const ex = brPrevMap.get(brand) || { sales: 0, profit: 0, count: 0 };
      const { lineProfit } = resolveOrderLineProfit(o, portalProfits, skuCatalog);
      ex.sales += o.total || 0;
      ex.profit += lineProfit;
      ex.count += 1;
      brPrevTot += o.total || 0;
      brPrevProfTot += lineProfit;
      brPrevCnt += 1;
      brPrevMap.set(brand, ex);
    }

    const prevBrAvail = brPrevInput.length > 0;
    const denomBr = isProfitHero ? Math.max(brTotProfit, 1) : brTotSales;
    const computedBrands = Array.from(brMap.values())
      .sort((a, b) => (isProfitHero ? b.profit - a.profit : b.sales - a.sales))
      .map((item) => {
        const p = brPrevMap.get(item.name);
        const val = isProfitHero ? item.profit : item.sales;
        return {
          ...item,
          sharePct: denomBr > 0 ? Math.max(0, Math.round((val / denomBr) * 1000) / 10) : 0,
          prevSales: prevBrAvail ? p?.sales || 0 : null,
          prevProfit: prevBrAvail ? p?.profit || 0 : null,
          prevCount: prevBrAvail ? p?.count || 0 : null,
        };
      });

    const isChView = viewBy === 'channel';
    const totS = isChView ? chTotSales : brTotSales;
    const totP = isChView ? chTotProfit : brTotProfit;
    const totO = isChView ? chInput.length : brInput.length;
    const prevS = isChView ? (prevChAvail ? chPrevTot : null) : prevBrAvail ? brPrevTot : null;
    const prevP = isChView ? (prevChAvail ? chPrevProfTot : null) : prevBrAvail ? brPrevProfTot : null;
    const prevO = isChView ? (prevChAvail ? chPrevCnt : null) : prevBrAvail ? brPrevCnt : null;

    return {
      channelStats: computedChannels,
      brandStats: computedBrands,
      totalSales: totS,
      totalProfit: totP,
      totalOrders: totO,
      totalPrevSales: prevS,
      totalPrevProfit: prevP,
      totalPrevOrders: prevO,
      hasPrevData: isChView ? prevChAvail : prevBrAvail,
    };
  }, [orders, previousOrders, selectedChannel, selectedBrand, viewBy, isProfitHero, portalProfits, skuCatalog]);

  const activeChStat =
    viewBy === 'channel' && selectedChannel !== 'ALL'
      ? channelStats.find((c) => c.name === selectedChannel) || null
      : null;
  const activeBrStat =
    viewBy === 'brand' && selectedBrand !== 'ALL'
      ? brandStats.find((b) => b.name === selectedBrand) || null
      : null;

  const activeStat = activeChStat || activeBrStat;
  const displaySales = activeStat ? activeStat.sales : totalSales;
  const displayProfit = activeStat ? activeStat.profit : totalProfit;
  const displayMetric = isProfitHero ? displayProfit : displaySales;
  const displayOrders = activeStat ? activeStat.count : totalOrders;
  const displayPrevSales = activeStat ? activeStat.prevSales : totalPrevSales;
  const displayPrevProfit = activeStat ? activeStat.prevProfit : totalPrevProfit;
  const displayPrevMetric = isProfitHero ? displayPrevProfit : displayPrevSales;
  const displayPrevOrders = activeStat ? activeStat.prevCount : totalPrevOrders;

  const hasFilter = selectedChannel !== 'ALL' || selectedBrand !== 'ALL';

  return (
    <section className="bg-card rounded-2xl border border-line p-4 sm:p-5 shadow-xs">
      {/* Top Hero Headline + View By Toggle + Highlighted Yesterday Pill */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-wider text-fg-muted">
            {activeChStat
              ? `${activeChStat.label} · ${isProfitHero ? 'Approx Profit' : 'Gross Sales'}`
              : activeBrStat
              ? `${activeBrStat.name} · ${isProfitHero ? 'Approx Profit' : 'Gross Sales'}`
              : viewBy === 'channel'
              ? `${isProfitHero ? 'Approx Portal Profit' : 'Gross Sales'} · By Channel`
              : `${isProfitHero ? 'Approx Portal Profit' : 'Gross Sales'} · By Brand`}
          </p>
          <div className="mt-1 flex flex-wrap items-center gap-2.5">
            <span
              className={`font-mono-num text-3xl sm:text-5xl font-extrabold tracking-tight leading-none ${
                isProfitHero ? 'text-success' : 'text-fg'
              }`}
            >
              {formatINR(displayMetric)}
            </span>
            <DeltaBadge
              current={displayMetric}
              previous={displayPrevMetric}
              titlePrefix={comparisonLabel}
            />
            {hasPrevData && displayPrevMetric !== null && (
              <span className="inline-flex items-center gap-1.5 rounded-full bg-subtle border border-line px-2.5 py-1 text-xs font-semibold text-fg-2 font-mono-num">
                {comparisonLabel === 'vs yest' ? 'Yesterday' : 'Previous'}: {formatINR(displayPrevMetric)}
                {displayPrevOrders !== null ? ` · ${displayPrevOrders} ord` : ''}
              </span>
            )}
          </div>
          <p className="mt-1.5 text-xs sm:text-sm font-medium text-fg-2">
            <span className="font-mono-num font-bold text-fg">
              {displayOrders.toLocaleString('en-IN')} orders
            </span>{' '}
            {isProfitHero
              ? `· ${displaySales > 0 ? Math.round((displayProfit / displaySales) * 1000) / 10 : 0}% net margin on ${formatINR(displaySales)}`
              : viewBy === 'channel'
              ? `across ${channelStats.length} marketplace${channelStats.length === 1 ? '' : 's'}`
              : `across ${brandStats.length} brand${brandStats.length === 1 ? '' : 's'} — each split by channel`}
          </p>
        </div>

        <div className="flex items-center gap-2 flex-wrap">
          {hasFilter && (
            <button
              type="button"
              onClick={() => {
                onSelectChannel('ALL');
                onSelectBrand('ALL');
              }}
              className="inline-flex items-center gap-1.5 min-h-[34px] rounded-full bg-accent-soft border border-accent/35 text-accent-text px-3 py-1 text-xs font-semibold hover:bg-accent-soft cursor-pointer transition-colors"
            >
              <RotateCcw className="w-3.5 h-3.5" />
              Reset
            </button>
          )}

          {/* Metric Toggle: Sales | Profit (Owner only) */}
          {showProfit && (
            <div className="inline-flex rounded-lg bg-subtle p-0.5 border border-line">
              <button
                type="button"
                onClick={() => setHeroMetric('sales')}
                className={`min-h-[32px] px-2.5 py-1 rounded-md text-xs font-semibold transition-colors cursor-pointer ${
                  heroMetric === 'sales'
                    ? 'bg-card text-fg ring-1 ring-line-strong shadow-xs'
                    : 'text-fg-2 hover:text-fg'
                }`}
              >
                Sales ₹
              </button>
              <button
                type="button"
                onClick={() => setHeroMetric('profit')}
                className={`min-h-[32px] px-2.5 py-1 rounded-md text-xs font-semibold transition-colors cursor-pointer ${
                  heroMetric === 'profit'
                    ? 'bg-success text-on-accent shadow-xs'
                    : 'text-fg-2 hover:text-fg'
                }`}
              >
                Profit ₹
              </button>
            </div>
          )}

          {/* View By Channel | Brand Toggle */}
          <div className="inline-flex rounded-lg bg-subtle p-0.5 border border-line">
            <button
              type="button"
              onClick={() => setViewBy('channel')}
              className={`min-h-[32px] px-3 py-1 rounded-md text-xs font-semibold transition-colors cursor-pointer ${
                viewBy === 'channel'
                  ? 'bg-card text-fg ring-1 ring-line-strong shadow-xs'
                  : 'text-fg-2 hover:text-fg'
              }`}
            >
              By Channel
            </button>
            <button
              type="button"
              onClick={() => setViewBy('brand')}
              className={`min-h-[32px] px-3 py-1 rounded-md text-xs font-semibold transition-colors cursor-pointer ${
                viewBy === 'brand'
                  ? 'bg-card text-fg ring-1 ring-line-strong shadow-xs'
                  : 'text-fg-2 hover:text-fg'
              }`}
            >
              By Brand
            </button>
          </div>
        </div>
      </div>

      {viewBy === 'channel' ? (
        channelStats.length === 0 ? (
          <div className="h-28 flex items-center justify-center text-sm text-fg-muted">
            No orders match the current date or brand filter.
          </div>
        ) : (
          <>
            <div
              className="mt-4 flex h-3.5 w-full gap-0.5 overflow-hidden rounded-full bg-subtle"
              role="img"
              aria-label="Revenue share by channel"
            >
              {channelStats.map((ch) => {
                const isDimmed = selectedChannel !== 'ALL' && selectedChannel !== ch.name;
                return (
                  <button
                    key={ch.name}
                    type="button"
                    onClick={() => onSelectChannel(selectedChannel === ch.name ? 'ALL' : ch.name)}
                    title={`${ch.label}: ${ch.sharePct}% (${formatINR(ch.sales)})`}
                    style={{ width: `${Math.max(2, ch.sharePct)}%`, backgroundColor: ch.color }}
                    className={`h-full cursor-pointer transition-opacity duration-200 ${
                      isDimmed ? 'opacity-25 hover:opacity-70' : 'opacity-100'
                    }`}
                  />
                );
              })}
            </div>

            <div className="mt-3.5 grid grid-cols-2 lg:grid-cols-4 gap-2.5 sm:gap-3">
              {channelStats.map((ch) => {
                const isSelected = selectedChannel === ch.name;
                const isDimmed = selectedChannel !== 'ALL' && !isSelected;

                return (
                  <button
                    key={ch.name}
                    type="button"
                    onClick={() => onSelectChannel(isSelected ? 'ALL' : ch.name)}
                    style={{
                      borderLeftColor: ch.color,
                      backgroundColor: isSelected ? `${ch.color}10` : undefined,
                    }}
                    className={`min-h-[96px] rounded-xl border border-line border-l-4 p-3 text-left transition-all cursor-pointer active:scale-[0.98] ${
                      isSelected
                        ? 'ring-1 ring-accent/40 shadow-2xs'
                        : 'bg-card hover:bg-subtle/70'
                    } ${isDimmed ? 'opacity-50 hover:opacity-85' : 'opacity-100'}`}
                  >
                    <div className="flex items-center justify-between gap-1">
                      <span className="inline-flex items-center gap-1.5 min-w-0 truncate text-xs font-bold text-fg">
                        {normalizeChannelLogoKey(ch.name) !== 'other' && (
                          <ChannelLogo channel={ch.name} showLabel={false} />
                        )}
                        <span className="truncate">{ch.label}</span>
                      </span>
                      <span className="text-xs font-bold font-mono-num shrink-0" style={{ color: ch.color }}>
                        {ch.sharePct}%
                      </span>
                    </div>

                    <div className="mt-1 font-mono-num text-lg sm:text-xl font-extrabold text-fg leading-tight">
                      {formatINR(isProfitHero ? ch.profit : ch.sales)}
                    </div>

                    <div className="mt-1.5 flex items-center justify-between gap-1 flex-wrap">
                      <span className="text-xs font-medium text-fg-2 font-mono-num">
                        {ch.count} ord
                      </span>
                      <DeltaBadge
                        current={isProfitHero ? ch.profit : ch.sales}
                        previous={isProfitHero ? ch.prevProfit : ch.prevSales}
                        titlePrefix={comparisonLabel}
                      />
                    </div>

                    {showProfit && (
                      <div className="mt-1 flex items-center justify-between gap-1 text-[11px] font-mono-num">
                        <span className="text-success font-bold truncate">
                          {isProfitHero ? `Sales ${formatINR(ch.sales)}` : `Profit ${formatINR(ch.profit)}`}
                        </span>
                        <span className="text-success font-semibold shrink-0">
                          {ch.sales > 0 ? `${Math.round((ch.profit / ch.sales) * 1000) / 10}%` : '–'}
                        </span>
                      </div>
                    )}

                    {hasPrevData && ch.prevSales !== null && (
                      <div className="mt-1 text-[11px] font-medium text-fg-2 font-mono-num truncate">
                        {comparisonLabel === 'vs yest' ? 'yest' : 'prev'}{' '}
                        {formatINR(isProfitHero ? (ch.prevProfit || 0) : ch.prevSales)}
                        {ch.prevCount !== null ? ` · ${ch.prevCount} ord` : ''}
                      </div>
                    )}
                  </button>
                );
              })}
            </div>
          </>
        )
      ) : brandStats.length === 0 ? (
        <div className="h-28 flex items-center justify-center text-sm text-fg-muted">
          No orders match the current date or channel filter.
        </div>
      ) : (
        <>
          {/* 100% Proportional Brand Share Bar */}
          <div
            className="mt-4 flex h-3.5 w-full gap-0.5 overflow-hidden rounded-full bg-subtle"
            role="img"
            aria-label="Revenue share by brand"
          >
            {brandStats.map((br) => {
              const isDimmed = selectedBrand !== 'ALL' && selectedBrand !== br.name;
              return (
                <button
                  key={br.name}
                  type="button"
                  onClick={() => onSelectBrand(selectedBrand === br.name ? 'ALL' : br.name)}
                  title={`${br.name}: ${br.sharePct}% (${formatINR(br.sales)})`}
                  style={{ width: `${Math.max(2, br.sharePct)}%`, backgroundColor: br.color }}
                  className={`h-full cursor-pointer transition-opacity duration-200 ${
                    isDimmed ? 'opacity-25 hover:opacity-70' : 'opacity-100'
                  }`}
                />
              );
            })}
          </div>

          {/* Option A: 4 Brand Tiles with Mini Channel Split inside each Brand */}
          <div className="mt-3.5 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2.5 sm:gap-3">
            {brandStats.map((br) => {
              const isSelected = selectedBrand === br.name;
              const isDimmed = selectedBrand !== 'ALL' && !isSelected;
              const brSalesSafe = br.sales || 1;

              return (
                <div
                  key={br.name}
                  onClick={() => onSelectBrand(isSelected ? 'ALL' : br.name)}
                  style={{
                    borderLeftColor: br.color,
                    backgroundColor: isSelected ? `${br.color}10` : undefined,
                  }}
                  className={`rounded-xl border border-line border-l-4 p-3 text-left transition-all cursor-pointer active:scale-[0.99] ${
                    isSelected
                      ? 'ring-1 ring-accent/40 shadow-2xs'
                      : 'bg-card hover:bg-subtle/70'
                  } ${isDimmed ? 'opacity-50 hover:opacity-85' : 'opacity-100'}`}
                >
                  <div className="flex items-center justify-between gap-1">
                    <span className="truncate text-xs font-bold text-fg">{br.name}</span>
                    <span className="text-xs font-bold font-mono-num shrink-0" style={{ color: br.color }}>
                      {br.sharePct}%
                    </span>
                  </div>

                  <div className="mt-1 font-mono-num text-lg sm:text-xl font-extrabold text-fg leading-tight">
                    {formatINR(isProfitHero ? br.profit : br.sales)}
                  </div>

                  <div className="mt-1.5 flex items-center justify-between gap-1 flex-wrap">
                    <span className="text-xs font-medium text-fg-2 font-mono-num">
                      {br.count} ord
                    </span>
                    <DeltaBadge
                      current={isProfitHero ? br.profit : br.sales}
                      previous={isProfitHero ? br.prevProfit : br.prevSales}
                      titlePrefix={comparisonLabel}
                    />
                  </div>

                  {showProfit && (
                    <div className="mt-1 flex items-center justify-between gap-1 text-[11px] font-mono-num">
                      <span className="text-success font-bold truncate">
                        {isProfitHero ? `Sales ${formatINR(br.sales)}` : `Profit ${formatINR(br.profit)}`}
                      </span>
                      <span className="text-success font-semibold shrink-0">
                        {br.sales > 0 ? `${Math.round((br.profit / br.sales) * 1000) / 10}%` : '–'}
                      </span>
                    </div>
                  )}

                  {hasPrevData && br.prevSales !== null && (
                    <div className="mt-1 text-[11px] font-medium text-fg-2 font-mono-num truncate">
                      {comparisonLabel === 'vs yest' ? 'yest' : 'prev'}{' '}
                      {formatINR(isProfitHero ? (br.prevProfit || 0) : br.prevSales)}
                      {br.prevCount !== null ? ` · ${br.prevCount} ord` : ''}
                    </div>
                  )}

                  {/* Mini 4-color Channel Split inside each Brand Card */}
                  <div className="mt-2.5 pt-2 border-t border-line space-y-1.5">
                    <div className="flex h-1.5 w-full gap-0.5 overflow-hidden rounded-full bg-subtle">
                      {CHANNEL_LANES.map((lane) => {
                        const val = isProfitHero ? br.laneProfit[lane.key] || 0 : br.laneSales[lane.key] || 0;
                        const denomLane = isProfitHero ? Math.max(br.profit, 1) : brSalesSafe;
                        if (val <= 0) return null;
                        const pct = Math.max(4, Math.round((val / denomLane) * 100));
                        return (
                          <div
                            key={lane.key}
                            title={`${lane.label}: ${formatINR(val)} (${pct}%)`}
                            style={{ width: `${pct}%`, backgroundColor: lane.color }}
                            className="h-full"
                          />
                        );
                      })}
                    </div>

                    <div className="grid grid-cols-2 gap-x-2 gap-y-1 text-[11px] font-mono-num">
                      {CHANNEL_LANES.map((lane) => {
                        const val = isProfitHero ? br.laneProfit[lane.key] || 0 : br.laneSales[lane.key] || 0;
                        const rawCh = br.laneRawName[lane.key];
                        return (
                          <button
                            key={lane.key}
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              if (!rawCh) return;
                              onSelectBrand(br.name);
                              onSelectChannel(selectedChannel === rawCh && isSelected ? 'ALL' : rawCh);
                            }}
                            disabled={!rawCh}
                            className={`flex items-center justify-between rounded px-1 py-0.5 text-left transition-colors ${
                              rawCh ? 'hover:bg-subtle cursor-pointer' : 'opacity-45 cursor-default'
                            }`}
                          >
                            <span className="inline-flex items-center gap-1 text-fg-2 font-semibold">
                              <span
                                className="w-1.5 h-1.5 rounded-full shrink-0"
                                style={{ backgroundColor: lane.color }}
                              />
                              {lane.label}
                            </span>
                            <span className="font-bold text-fg">{formatCompactINR(val)}</span>
                          </button>
                        );
                      })}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </>
      )}
    </section>
  );
};
