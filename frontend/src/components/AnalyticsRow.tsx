import React, { useMemo } from 'react';
import {
  ResponsiveContainer,
  ComposedChart,
  Bar,
  Line,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  PieChart,
  Pie,
  Cell,
  ReferenceLine,
} from 'recharts';
import type { DateRangePreset, OmsOrder } from '../types';
import { formatINR, getChannelColor, shortChannelLabel } from '../lib/formatters';

interface AnalyticsRowProps {
  orders: OmsOrder[];
  datePreset: DateRangePreset;
  selectedChannel: string;
  onSelectChannel: (ch: string) => void;
  onSelectCategory?: (cat: string) => void;
}

export const AnalyticsRow: React.FC<AnalyticsRowProps> = ({
  orders,
  datePreset,
  selectedChannel,
  onSelectChannel,
  onSelectCategory,
}) => {
  const channelStats = useMemo(() => {
    const map = new Map<string, { name: string; label: string; sales: number; count: number; color: string }>();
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

    return Array.from(map.values())
      .sort((a, b) => b.sales - a.sales)
      .map((item) => ({
        ...item,
        sharePct: totalSales > 0 ? Math.round((item.sales / totalSales) * 1000) / 10 : 0,
      }));
  }, [orders]);

  const totalChannelSales = channelStats.reduce((s, c) => s + c.sales, 0);
  const totalChannelOrders = channelStats.reduce((s, c) => s + c.count, 0);

  const { hourlyData, currentHourLabel } = useMemo(() => {
    const nowIstMs = Date.now() + 5.5 * 3600 * 1000;
    const nowIstHour = new Date(nowIstMs).getUTCHours();
    const isToday = datePreset === 'today';

    const buckets: {
      hour: number;
      label: string;
      orders: number | null;
      sales: number | null;
    }[] = [];

    let nowLabel = '';
    for (let h = 0; h <= 23; h++) {
      const ampm = h >= 12 ? 'PM' : 'AM';
      const hr12 = h % 12 === 0 ? 12 : h % 12;
      const label = `${String(hr12).padStart(2, '0')} ${ampm}`;
      if (h === nowIstHour) nowLabel = label;
      const isFuture = isToday && h > nowIstHour;
      buckets.push({
        hour: h,
        label,
        orders: isFuture ? null : 0,
        sales: isFuture ? null : 0,
      });
    }

    for (const o of orders) {
      if (!o.order_date) continue;
      const dt = new Date(o.order_date);
      if (Number.isNaN(dt.getTime())) continue;
      const istMs = dt.getTime() + 5.5 * 3600 * 1000;
      const istHour = new Date(istMs).getUTCHours();
      if (istHour >= 0 && istHour < buckets.length && buckets[istHour].orders !== null) {
        buckets[istHour].orders = (buckets[istHour].orders || 0) + 1;
        buckets[istHour].sales = (buckets[istHour].sales || 0) + (o.total || 0);
      }
    }

    return { hourlyData: buckets, currentHourLabel: isToday ? nowLabel : '' };
  }, [orders, datePreset]);

  const categoryMix = useMemo(() => {
    const map = new Map<string, { category: string; sales: number; count: number; brands: Record<string, number> }>();
    let totalSales = 0;
    for (const o of orders) {
      const cat = (o.category_name || 'MISC').trim();
      const brand = (o.brand || 'EHOMEKART').trim();
      const entry = map.get(cat) || { category: cat, sales: 0, count: 0, brands: {} };
      entry.sales += o.total || 0;
      entry.count += 1;
      entry.brands[brand] = (entry.brands[brand] || 0) + (o.total || 0);
      totalSales += o.total || 0;
      map.set(cat, entry);
    }

    const sorted = Array.from(map.values()).sort((a, b) => b.sales - a.sales);
    const top4 = sorted.slice(0, 4);
    const rest = sorted.slice(4);
    if (rest.length > 0) {
      const otherSales = rest.reduce((s, r) => s + r.sales, 0);
      const otherCount = rest.reduce((s, r) => s + r.count, 0);
      top4.push({ category: 'Other', sales: otherSales, count: otherCount, brands: {} });
    }

    return top4.map((item) => {
      const topBrand = Object.entries(item.brands).sort((a, b) => b[1] - a[1])[0]?.[0] || '';
      return {
        ...item,
        sharePct: totalSales > 0 ? Math.round((item.sales / totalSales) * 100) : 0,
        topBrand,
      };
    });
  }, [orders]);

  const catColors = ['#6366F1', '#0EA5E9', '#10B981', '#F59E0B', '#94A3B8'];

  return (
    <section className="grid grid-cols-1 lg:grid-cols-3 gap-3">
      {/* Col 1: Channel Revenue & Order Share (Interactive Semantic Donut) */}
      <div className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-2xs flex flex-col justify-between">
        <div className="flex items-center justify-between mb-2">
          <h2 className="text-sm font-semibold text-slate-900">Channel Revenue & Order Share</h2>
          {selectedChannel !== 'ALL' && (
            <button
              type="button"
              onClick={() => onSelectChannel('ALL')}
              className="text-[11px] text-blue-600 hover:underline cursor-pointer"
            >
              Reset
            </button>
          )}
        </div>

        {channelStats.length === 0 ? (
          <div className="h-40 flex items-center justify-center text-xs text-slate-400">
            No orders match the current filter.
          </div>
        ) : (
          <div className="flex items-center gap-3.5">
            <div className="relative w-32 h-32 shrink-0">
              <ResponsiveContainer width="100%" height="100%">
                <PieChart>
                  <Pie
                    data={channelStats}
                    dataKey="sales"
                    nameKey="label"
                    innerRadius={38}
                    outerRadius={58}
                    paddingAngle={2}
                    onClick={(entry) => {
                      if (entry?.name) {
                        onSelectChannel(selectedChannel === entry.name ? 'ALL' : entry.name);
                      }
                    }}
                  >
                    {channelStats.map((entry) => (
                      <Cell key={entry.name} fill={entry.color} className="cursor-pointer" />
                    ))}
                  </Pie>
                  <Tooltip formatter={(value: number) => [formatINR(value), 'Gross Sales']} />
                </PieChart>
              </ResponsiveContainer>
              <div className="absolute inset-0 flex flex-col items-center justify-center pointer-events-none">
                <span className="text-xs font-bold text-slate-900 font-mono-num">
                  {formatINR(totalChannelSales)}
                </span>
                <span className="text-[10px] text-slate-400">
                  {totalChannelOrders.toLocaleString('en-IN')} Orders
                </span>
              </div>
            </div>

            <div className="flex-1 min-w-0 space-y-1.5">
              {channelStats.map((ch) => (
                <button
                  key={ch.name}
                  type="button"
                  onClick={() => onSelectChannel(selectedChannel === ch.name ? 'ALL' : ch.name)}
                  className={`w-full flex items-center justify-between text-[11px] gap-1.5 rounded px-1 py-0.5 transition-colors cursor-pointer ${
                    selectedChannel === ch.name ? 'bg-blue-50' : 'hover:bg-slate-50'
                  }`}
                >
                  <div className="flex items-center gap-1.5 min-w-0">
                    <span
                      className="w-2 h-2 rounded-full shrink-0"
                      style={{ backgroundColor: ch.color }}
                    />
                    <span className="font-medium text-slate-700 truncate">{ch.label}</span>
                  </div>
                  <div className="shrink-0 font-mono-num text-right">
                    <span className="text-slate-400 mr-1">
                      {ch.sharePct}% · {ch.count}
                    </span>
                    <span className="font-semibold text-slate-900">{formatINR(ch.sales)}</span>
                  </div>
                </button>
              ))}
            </div>
          </div>
        )}
      </div>

      {/* Col 2: Dual-Axis Hourly Sales & Velocity (Stops cleanly at Now) */}
      <div className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-2xs flex flex-col">
        <div className="flex items-center justify-between mb-1.5">
          <h2 className="text-sm font-semibold text-slate-900">Hourly Sales & Velocity</h2>
          <div className="flex items-center gap-2 text-[10px] text-slate-500">
            <span className="inline-flex items-center gap-1">
              <span className="w-2 h-2 rounded-xs bg-indigo-500 inline-block" /> Sales
            </span>
            <span className="inline-flex items-center gap-1">
              <span className="w-2.5 h-0.5 bg-emerald-500 inline-block" /> Orders/hr
            </span>
          </div>
        </div>

        <div className="h-40 w-full">
          <ResponsiveContainer width="100%" height="100%">
            <ComposedChart data={hourlyData} margin={{ top: 10, right: 4, left: -14, bottom: 0 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#F1F5F9" vertical={false} />
              <XAxis
                dataKey="label"
                tick={{ fontSize: 9, fill: '#64748B' }}
                axisLine={{ stroke: '#E2E8F0' }}
                tickLine={false}
                interval={3}
              />
              <YAxis
                yAxisId="left"
                tick={{ fontSize: 9, fill: '#64748B' }}
                axisLine={false}
                tickLine={false}
                tickFormatter={(v: number) => (v >= 1000 ? `₹${Math.round(v / 1000)}k` : `₹${v}`)}
              />
              <YAxis
                yAxisId="right"
                orientation="right"
                tick={{ fontSize: 9, fill: '#10B981' }}
                axisLine={false}
                tickLine={false}
                allowDecimals={false}
              />
              {currentHourLabel && (
                <ReferenceLine
                  x={currentHourLabel}
                  yAxisId="right"
                  stroke="#94A3B8"
                  strokeDasharray="3 3"
                  label={{ value: 'Now', position: 'top', fontSize: 9, fill: '#64748B' }}
                />
              )}
              <Tooltip
                contentStyle={{
                  backgroundColor: '#FFFFFF',
                  borderColor: '#E2E8F0',
                  borderRadius: '0.5rem',
                  fontSize: '11px',
                }}
                formatter={(value: number, name: string) => {
                  if (name === 'sales') return [formatINR(value), 'Sales'];
                  return [value, 'Orders'];
                }}
              />
              <Bar
                yAxisId="left"
                dataKey="sales"
                fill="#818CF8"
                fillOpacity={0.85}
                radius={[3, 3, 0, 0]}
                maxBarSize={14}
              />
              <Line
                yAxisId="right"
                type="monotone"
                dataKey="orders"
                stroke="#10B981"
                strokeWidth={2}
                dot={false}
                activeDot={{ r: 4 }}
                connectNulls={false}
              />
            </ComposedChart>
          </ResponsiveContainer>
        </div>
      </div>

      {/* Col 3: Clickable Category Performance & Mix */}
      <div className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-2xs flex flex-col justify-between">
        <div className="flex items-center justify-between mb-2">
          <h2 className="text-sm font-semibold text-slate-900">Category Performance & Mix</h2>
          <span className="text-[11px] text-slate-400">Click bar to filter</span>
        </div>

        {categoryMix.length === 0 ? (
          <div className="h-40 flex items-center justify-center text-xs text-slate-400">
            No category data available.
          </div>
        ) : (
          <div className="space-y-2">
            {categoryMix.map((c, idx) => (
              <button
                key={c.category}
                type="button"
                onClick={() =>
                  c.category !== 'Other' && onSelectCategory && onSelectCategory(c.category)
                }
                className="w-full text-left space-y-1 hover:opacity-85 transition-opacity cursor-pointer"
              >
                <div className="flex items-center justify-between text-[11px]">
                  <span className="font-medium text-slate-700 truncate">
                    {c.category}: <strong className="font-mono-num">{c.sharePct}%</strong>
                  </span>
                  <span className="text-[10px] font-semibold text-slate-500">
                    {c.topBrand ? `${c.topBrand} • ` : ''}
                    {formatINR(c.sales)}
                  </span>
                </div>
                <div className="w-full h-2 bg-slate-100 rounded-full overflow-hidden">
                  <div
                    className="h-full rounded-full"
                    style={{
                      width: `${Math.max(4, c.sharePct)}%`,
                      backgroundColor: catColors[idx % catColors.length],
                    }}
                  />
                </div>
              </button>
            ))}
          </div>
        )}
      </div>
    </section>
  );
};
