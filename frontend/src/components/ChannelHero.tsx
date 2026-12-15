import React, { useMemo } from 'react';
import { RotateCcw, TrendingUp, TrendingDown } from 'lucide-react';
import type { OmsOrder } from '../types';
import { formatINR, getChannelColor, shortChannelLabel } from '../lib/formatters';

interface ChannelHeroProps {
  orders: OmsOrder[];
  previousOrders?: OmsOrder[];
  comparisonLabel?: string;
  selectedChannel: string;
  onSelectChannel: (ch: string) => void;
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
        className="inline-flex items-center gap-0.5 text-[11px] font-bold px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 font-mono-num shrink-0"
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
        isUp ? 'bg-emerald-50 text-emerald-700' : 'bg-rose-50 text-rose-700'
      }`}
    >
      <Icon className="w-3 h-3 shrink-0" />
      {isUp ? '+' : ''}
      {pct}%{suffix ? ` ${suffix}` : ''}
    </span>
  );
}

export const ChannelHero: React.FC<ChannelHeroProps> = ({
  orders,
  previousOrders,
  comparisonLabel = 'vs yest',
  selectedChannel,
  onSelectChannel,
}) => {
  const { channelStats, totalPrevSales, totalPrevOrders, hasPrevData } = useMemo(() => {
    const map = new Map<
      string,
      { name: string; label: string; sales: number; count: number; color: string }
    >();
    let totalSales = 0;

    for (const o of orders) {
      const name = o.channel_name || 'Unknown';
      const existing = map.get(name) || {
        name,
        label: shortChannelLabel(name),
        sales: 0,
        count: 0,
        color: getChannelColor(name),
      };
      existing.sales += o.total || 0;
      existing.count += 1;
      totalSales += o.total || 0;
      map.set(name, existing);
    }

    const prevMap = new Map<string, { sales: number; count: number }>();
    let prevTotal = 0;
    let prevCnt = 0;
    const prevAvailable = Boolean(previousOrders && previousOrders.length > 0);
    if (previousOrders) {
      for (const o of previousOrders) {
        const name = o.channel_name || 'Unknown';
        const prev = prevMap.get(name) || { sales: 0, count: 0 };
        prev.sales += o.total || 0;
        prev.count += 1;
        prevTotal += o.total || 0;
        prevCnt += 1;
        prevMap.set(name, prev);
      }
    }

    const stats = Array.from(map.values())
      .sort((a, b) => b.sales - a.sales)
      .map((item) => {
        const prevItem = prevMap.get(item.name);
        return {
          ...item,
          sharePct: totalSales > 0 ? Math.round((item.sales / totalSales) * 1000) / 10 : 0,
          prevSales: prevAvailable ? prevItem?.sales || 0 : null,
          prevCount: prevAvailable ? prevItem?.count || 0 : null,
        };
      });

    return {
      channelStats: stats,
      totalPrevSales: prevAvailable ? prevTotal : null,
      totalPrevOrders: prevAvailable ? prevCnt : null,
      hasPrevData: prevAvailable,
    };
  }, [orders, previousOrders]);

  const totalSales = channelStats.reduce((s, c) => s + c.sales, 0);
  const totalOrders = channelStats.reduce((s, c) => s + c.count, 0);
  const activeStat =
    selectedChannel === 'ALL' ? null : channelStats.find((c) => c.name === selectedChannel) || null;

  const displaySales = activeStat ? activeStat.sales : totalSales;
  const displayOrders = activeStat ? activeStat.count : totalOrders;
  const displayPrevSales = activeStat ? activeStat.prevSales : totalPrevSales;
  const displayPrevOrders = activeStat ? activeStat.prevCount : totalPrevOrders;

  return (
    <section className="bg-white rounded-2xl border border-slate-200 p-4 sm:p-5 shadow-xs">
      {/* Top Hero Headline + Highlighted Yesterday Pill */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">
            {activeStat ? `${activeStat.label} · Gross Sales` : 'Gross Sales & Channel Share'}
          </p>
          <div className="mt-1 flex flex-wrap items-center gap-2.5">
            <span className="font-mono-num text-3xl sm:text-5xl font-extrabold text-slate-900 tracking-tight leading-none">
              {formatINR(displaySales)}
            </span>
            <DeltaBadge
              current={displaySales}
              previous={displayPrevSales}
              titlePrefix={comparisonLabel}
            />
            {hasPrevData && displayPrevSales !== null && (
              <span className="inline-flex items-center gap-1.5 rounded-full bg-slate-100 border border-slate-200 px-2.5 py-1 text-xs font-semibold text-slate-700 font-mono-num">
                {comparisonLabel === 'vs yest' ? 'Yesterday' : 'Previous'}: {formatINR(displayPrevSales)}
                {displayPrevOrders !== null ? ` · ${displayPrevOrders} ord` : ''}
              </span>
            )}
          </div>
          <p className="mt-1.5 text-xs sm:text-sm font-medium text-slate-600">
            <span className="font-mono-num font-bold text-slate-800">
              {displayOrders.toLocaleString('en-IN')} orders
            </span>{' '}
            across {channelStats.length} marketplace{channelStats.length === 1 ? '' : 's'}
            <span className="hidden sm:inline text-slate-400"> · Tap any segment or tile to filter</span>
          </p>
        </div>

        {selectedChannel !== 'ALL' && (
          <button
            type="button"
            onClick={() => onSelectChannel('ALL')}
            className="inline-flex items-center gap-1.5 min-h-[36px] rounded-full bg-blue-50 border border-blue-200 text-blue-700 px-3 py-1 text-xs font-semibold hover:bg-blue-100 cursor-pointer transition-colors"
          >
            <RotateCcw className="w-3.5 h-3.5" />
            Reset Filter
          </button>
        )}
      </div>

      {channelStats.length === 0 ? (
        <div className="h-28 flex items-center justify-center text-sm text-slate-400">
          No orders match the current date or brand filter.
        </div>
      ) : (
        <>
          {/* Single 100% Proportional Stacked Share Bar */}
          <div
            className="mt-4 flex h-3.5 w-full gap-0.5 overflow-hidden rounded-full bg-slate-100"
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
                  style={{
                    width: `${Math.max(2, ch.sharePct)}%`,
                    backgroundColor: ch.color,
                  }}
                  className={`h-full cursor-pointer transition-opacity duration-200 ${
                    isDimmed ? 'opacity-25 hover:opacity-70' : 'opacity-100'
                  }`}
                />
              );
            })}
          </div>

          {/* 4 Channel Tiles (2x2 Mobile, 4x1 Desktop) */}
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
                  className={`min-h-[96px] rounded-xl border border-slate-200 border-l-4 p-3 text-left transition-all cursor-pointer active:scale-[0.98] ${
                    isSelected
                      ? 'ring-1 ring-blue-500/40 shadow-2xs'
                      : 'bg-white hover:bg-slate-50/70'
                  } ${isDimmed ? 'opacity-50 hover:opacity-85' : 'opacity-100'}`}
                >
                  <div className="flex items-center justify-between gap-1">
                    <span className="truncate text-xs font-bold text-slate-800">{ch.label}</span>
                    <span
                      className="text-xs font-bold font-mono-num shrink-0"
                      style={{ color: ch.color }}
                    >
                      {ch.sharePct}%
                    </span>
                  </div>

                  <div className="mt-1 font-mono-num text-lg sm:text-xl font-extrabold text-slate-900 leading-tight">
                    {formatINR(ch.sales)}
                  </div>

                  <div className="mt-1.5 flex items-center justify-between gap-1 flex-wrap">
                    <span className="text-xs font-medium text-slate-600 font-mono-num">
                      {ch.count} ord
                    </span>
                    <DeltaBadge
                      current={ch.sales}
                      previous={ch.prevSales}
                      titlePrefix={comparisonLabel}
                    />
                  </div>

                  {hasPrevData && ch.prevSales !== null && (
                    <div className="mt-1 text-[11px] font-medium text-slate-600 font-mono-num truncate">
                      {comparisonLabel === 'vs yest' ? 'yest' : 'prev'} {formatINR(ch.prevSales)}
                      {ch.prevCount !== null ? ` · ${ch.prevCount} ord` : ''}
                    </div>
                  )}
                </button>
              );
            })}
          </div>
        </>
      )}
    </section>
  );
};
