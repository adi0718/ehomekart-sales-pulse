import React, { useMemo } from 'react';
import { ResponsiveContainer, PieChart, Pie, Cell, Tooltip } from 'recharts';
import { BarChart3, RotateCcw, TrendingUp, TrendingDown } from 'lucide-react';
import type { OmsOrder } from '../types';
import { formatINR, getChannelColor, shortChannelLabel } from '../lib/formatters';

interface ChannelHeroProps {
  orders: OmsOrder[];
  previousOrders?: OmsOrder[];
  comparisonLabel?: string;
  selectedChannel: string;
  onSelectChannel: (ch: string) => void;
}

function DeltaBadge({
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
        className="inline-flex items-center gap-0.5 text-[10px] sm:text-[11px] font-bold px-1.5 py-0.5 rounded-full bg-emerald-50 text-emerald-700 font-mono-num shrink-0"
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
      className={`inline-flex items-center gap-0.5 text-[10px] sm:text-[11px] font-bold px-1.5 py-0.5 rounded-full font-mono-num shrink-0 ${
        isUp ? 'bg-emerald-50 text-emerald-700' : 'bg-rose-50 text-rose-700'
      }`}
    >
      <Icon className="w-2.5 h-2.5 shrink-0" />
      {isUp ? '+' : ''}
      {pct}%{suffix ? ` ${suffix}` : ''}
    </span>
  );
}

export const ChannelHero: React.FC<ChannelHeroProps> = ({
  orders,
  previousOrders,
  comparisonLabel = 'vs yesterday',
  selectedChannel,
  onSelectChannel,
}) => {
  const { channelStats, totalPrevSales, hasPrevData } = useMemo(() => {
    const map = new Map<
      string,
      { name: string; label: string; sales: number; count: number; units: number; color: string }
    >();
    let totalSales = 0;

    for (const o of orders) {
      const name = o.channel_name || 'Unknown';
      const existing = map.get(name) || {
        name,
        label: shortChannelLabel(name),
        sales: 0,
        count: 0,
        units: 0,
        color: getChannelColor(name),
      };
      existing.sales += o.total || 0;
      existing.count += 1;
      existing.units += o.qty || 1;
      totalSales += o.total || 0;
      map.set(name, existing);
    }

    const prevMap = new Map<string, { sales: number; count: number }>();
    let prevTotal = 0;
    const prevAvailable = Boolean(previousOrders && previousOrders.length > 0);
    if (previousOrders) {
      for (const o of previousOrders) {
        const name = o.channel_name || 'Unknown';
        const prev = prevMap.get(name) || { sales: 0, count: 0 };
        prev.sales += o.total || 0;
        prev.count += 1;
        prevTotal += o.total || 0;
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
      hasPrevData: prevAvailable,
    };
  }, [orders, previousOrders]);

  const totalSales = channelStats.reduce((s, c) => s + c.sales, 0);
  const totalOrders = channelStats.reduce((s, c) => s + c.count, 0);
  const maxChannelSales = channelStats[0]?.sales || 1;
  const activeChannelStat =
    selectedChannel === 'ALL' ? null : channelStats.find((c) => c.name === selectedChannel) || null;

  return (
    <section className="bg-white rounded-2xl border border-slate-200 p-4 sm:p-5 shadow-xs">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-2 mb-4">
        <div className="flex items-center gap-2.5 flex-wrap">
          <div className="w-8 h-8 rounded-lg bg-slate-100 flex items-center justify-center shrink-0">
            <BarChart3 className="w-4 h-4 text-slate-700" />
          </div>
          <div>
            <h2 className="text-base sm:text-lg font-bold text-slate-900 leading-tight">
              Channel Revenue & Order Share
            </h2>
            <p className="text-[11px] sm:text-xs text-slate-500">
              {channelStats.length} active marketplace{channelStats.length === 1 ? '' : 's'} · Tap any channel bar to filter
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2.5">
          {selectedChannel !== 'ALL' && (
            <button
              type="button"
              onClick={() => onSelectChannel('ALL')}
              className="inline-flex items-center gap-1 rounded-full bg-blue-50 border border-blue-200 text-blue-700 px-3 py-1 text-xs font-semibold hover:bg-blue-100 cursor-pointer transition-colors"
            >
              <RotateCcw className="w-3 h-3" />
              Reset ({shortChannelLabel(selectedChannel)})
            </button>
          )}
          <div className="text-right">
            <div className="flex items-center justify-end gap-2">
              <DeltaBadge
                current={activeChannelStat ? activeChannelStat.sales : totalSales}
                previous={activeChannelStat ? activeChannelStat.prevSales : totalPrevSales}
                suffix={comparisonLabel}
                titlePrefix={comparisonLabel}
              />
              <span className="text-base sm:text-xl font-extrabold text-slate-900 font-mono-num leading-none">
                {formatINR(activeChannelStat ? activeChannelStat.sales : totalSales)}
              </span>
            </div>
            <div className="text-[11px] text-slate-500 mt-0.5 font-mono-num">
              {(activeChannelStat ? activeChannelStat.count : totalOrders).toLocaleString('en-IN')} Orders
              {hasPrevData && (activeChannelStat ? activeChannelStat.prevSales : totalPrevSales) !== null && (
                <span className="text-slate-400">
                  {' '}· {comparisonLabel === 'vs yest' ? 'yest' : 'prev'} {formatINR((activeChannelStat ? activeChannelStat.prevSales : totalPrevSales) || 0)}
                </span>
              )}
            </div>
          </div>
        </div>
      </div>

      {channelStats.length === 0 ? (
        <div className="h-44 flex items-center justify-center text-sm text-slate-400">
          No orders match the current date or brand filter.
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-12 gap-5 items-center">
          {/* Big Donut Summary */}
          <div className="md:col-span-4 flex flex-col items-center justify-center">
            <div className="relative w-44 h-44 sm:w-52 sm:h-52">
              <ResponsiveContainer width="100%" height="100%">
                <PieChart>
                  <Pie
                    data={channelStats}
                    dataKey="sales"
                    nameKey="name"
                    innerRadius="60%"
                    outerRadius="90%"
                    paddingAngle={2.5}
                    onClick={(entry) => {
                      if (entry?.name) {
                        onSelectChannel(selectedChannel === entry.name ? 'ALL' : entry.name);
                      }
                    }}
                  >
                    {channelStats.map((entry) => {
                      const dimmed = selectedChannel !== 'ALL' && selectedChannel !== entry.name;
                      return (
                        <Cell
                          key={entry.name}
                          fill={entry.color}
                          fillOpacity={dimmed ? 0.28 : 1}
                          stroke={selectedChannel === entry.name ? '#0F172A' : '#FFFFFF'}
                          strokeWidth={selectedChannel === entry.name ? 2 : 1.5}
                          className="cursor-pointer transition-opacity duration-200"
                        />
                      );
                    })}
                  </Pie>
                  <Tooltip
                    formatter={(value: number, _name: string, item: { payload?: { label?: string; count?: number; sharePct?: number } }) => [
                      `${formatINR(value)} (${item?.payload?.sharePct ?? 0}% · ${item?.payload?.count ?? 0} orders)`,
                      item?.payload?.label || 'Channel',
                    ]}
                  />
                </PieChart>
              </ResponsiveContainer>
              <div className="absolute inset-0 flex flex-col items-center justify-center pointer-events-none px-4 text-center">
                <span className="text-[10px] uppercase tracking-wider font-semibold text-slate-400">
                  {activeChannelStat ? activeChannelStat.label : 'Total Sales'}
                </span>
                <span className="text-lg sm:text-xl font-extrabold text-slate-900 font-mono-num leading-tight mt-0.5">
                  {formatINR(activeChannelStat ? activeChannelStat.sales : totalSales)}
                </span>
                <span className="text-xs font-medium text-slate-500 mt-0.5">
                  {(activeChannelStat ? activeChannelStat.count : totalOrders).toLocaleString('en-IN')} Orders
                </span>
              </div>
            </div>
          </div>

          {/* Dedicated Bar for Every Channel (Mobile + Desktop Friendly) */}
          <div className="md:col-span-8 space-y-2.5">
            {channelStats.map((ch) => {
              const isSelected = selectedChannel === ch.name;
              const isDimmed = selectedChannel !== 'ALL' && !isSelected;
              const barWidthPct = Math.max(4, Math.round((ch.sales / maxChannelSales) * 100));

              return (
                <button
                  key={ch.name}
                  type="button"
                  onClick={() => onSelectChannel(isSelected ? 'ALL' : ch.name)}
                  className={`w-full text-left rounded-xl border p-2.5 sm:p-3 transition-all cursor-pointer ${
                    isSelected
                      ? 'border-blue-500 bg-blue-50/40 ring-1 ring-blue-500/40 shadow-2xs'
                      : 'border-slate-200 hover:border-slate-300 hover:bg-slate-50/70'
                  } ${isDimmed ? 'opacity-50 hover:opacity-85' : 'opacity-100'}`}
                >
                  <div className="flex items-center justify-between gap-2 flex-wrap">
                    <div className="flex items-center gap-2 min-w-0">
                      <span
                        className="w-3 h-3 rounded-full shrink-0"
                        style={{ backgroundColor: ch.color }}
                      />
                      <span className="text-sm sm:text-[15px] font-bold text-slate-900 truncate">
                        {ch.label}
                      </span>
                      <span
                        className="text-[11px] font-bold px-2 py-0.5 rounded-full font-mono-num shrink-0"
                        style={{
                          backgroundColor: `${ch.color}18`,
                          color: ch.color,
                        }}
                      >
                        {ch.sharePct}%
                      </span>
                    </div>

                    <div className="flex flex-col items-end shrink-0 ml-auto font-mono-num">
                      <div className="flex items-center gap-2 flex-wrap justify-end">
                        <span className="text-xs sm:text-sm font-medium text-slate-500">
                          {ch.count.toLocaleString('en-IN')} {ch.count === 1 ? 'order' : 'orders'}
                        </span>
                        <span className="text-sm sm:text-base font-extrabold text-slate-900">
                          {formatINR(ch.sales)}
                        </span>
                        <DeltaBadge
                          current={ch.sales}
                          previous={ch.prevSales}
                          titlePrefix={comparisonLabel}
                        />
                      </div>
                      {hasPrevData && ch.prevSales !== null && (
                        <div className="text-[11px] text-slate-400 leading-tight mt-0.5">
                          {comparisonLabel === 'vs yest' ? 'yest' : 'prev'} {formatINR(ch.prevSales)}
                          {ch.prevCount !== null ? ` · ${ch.prevCount.toLocaleString('en-IN')} ord` : ''}
                        </div>
                      )}
                    </div>
                  </div>

                  {/* Full-width proportional bar */}
                  <div className="mt-2 w-full h-3 sm:h-3.5 bg-slate-100 rounded-full overflow-hidden">
                    <div
                      className="h-full rounded-full transition-all duration-500 ease-out"
                      style={{
                        width: `${barWidthPct}%`,
                        backgroundColor: ch.color,
                      }}
                    />
                  </div>
                </button>
              );
            })}
          </div>
        </div>
      )}
    </section>
  );
};
