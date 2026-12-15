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
} from 'recharts';
import type { OmsOrder } from '../types';
import { formatINR, getChannelColor, shortChannelLabel } from '../lib/formatters';

interface AnalyticsRowProps {
  orders: OmsOrder[];
}

export const AnalyticsRow: React.FC<AnalyticsRowProps> = ({ orders }) => {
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

  const hourlyData = useMemo(() => {
    const buckets: { hour: number; label: string; orders: number; sales: number }[] = [];
    for (let h = 0; h <= 23; h++) {
      const ampm = h >= 12 ? 'PM' : 'AM';
      const hr12 = h % 12 === 0 ? 12 : h % 12;
      buckets.push({
        hour: h,
        label: `${String(hr12).padStart(2, '0')} ${ampm}`,
        orders: 0,
        sales: 0,
      });
    }

    for (const o of orders) {
      if (!o.order_date) continue;
      const dt = new Date(o.order_date);
      if (Number.isNaN(dt.getTime())) continue;
      const istMs = dt.getTime() + 5.5 * 3600 * 1000;
      const istHour = new Date(istMs).getUTCHours();
      if (istHour >= 0 && istHour < buckets.length) {
        buckets[istHour].orders += 1;
        buckets[istHour].sales += o.total || 0;
      }
    }

    return buckets;
  }, [orders]);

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

    return Array.from(map.values())
      .sort((a, b) => b.sales - a.sales)
      .slice(0, 5)
      .map((item) => {
        const topBrand = Object.entries(item.brands).sort((a, b) => b[1] - a[1])[0]?.[0] || '';
        return {
          ...item,
          sharePct: totalSales > 0 ? Math.round((item.sales / totalSales) * 100) : 0,
          topBrand,
        };
      });
  }, [orders]);

  const catColors = ['#6366F1', '#0EA5E9', '#10B981', '#F59E0B', '#8B5CF6'];

  return (
    <section className="grid grid-cols-1 lg:grid-cols-3 gap-4">
      {/* Col 1: Channel Revenue & Order Share (Donut) */}
      <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-2xs flex flex-col justify-between">
        <div className="mb-3">
          <h2 className="text-sm font-semibold text-slate-900">Channel Revenue & Order Share</h2>
        </div>

        {channelStats.length === 0 ? (
          <div className="h-44 flex items-center justify-center text-xs text-slate-400">
            No orders match the current filter.
          </div>
        ) : (
          <div className="flex items-center gap-4">
            <div className="relative w-36 h-36 shrink-0">
              <ResponsiveContainer width="100%" height="100%">
                <PieChart>
                  <Pie
                    data={channelStats}
                    dataKey="sales"
                    nameKey="label"
                    innerRadius={42}
                    outerRadius={64}
                    paddingAngle={2}
                  >
                    {channelStats.map((entry) => (
                      <Cell key={entry.name} fill={entry.color} />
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

            <div className="flex-1 min-w-0 space-y-2">
              {channelStats.map((ch) => (
                <div key={ch.name} className="flex items-center justify-between text-[11px] gap-1.5">
                  <div className="flex items-center gap-1.5 min-w-0">
                    <span
                      className="w-2 h-2 rounded-full shrink-0"
                      style={{ backgroundColor: ch.color }}
                    />
                    <span className="font-medium text-slate-700 truncate">{ch.label}</span>
                  </div>
                  <div className="shrink-0 font-mono-num text-right">
                    <span className="text-slate-500 mr-1">{ch.sharePct}%</span>
                    <span className="font-semibold text-slate-900">{formatINR(ch.sales)}</span>
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>

      {/* Col 2: Dual-Axis Hourly Sales & Order Velocity */}
      <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-2xs flex flex-col">
        <div className="flex items-center justify-between mb-2">
          <h2 className="text-sm font-semibold text-slate-900">Dual-Axis Hourly Sales & Velocity</h2>
          <div className="flex items-center gap-2.5 text-[10px] text-slate-500">
            <span className="inline-flex items-center gap-1">
              <span className="w-2 h-2 rounded-xs bg-indigo-500 inline-block" /> Sales (₹)
            </span>
            <span className="inline-flex items-center gap-1">
              <span className="w-2.5 h-0.5 bg-emerald-500 inline-block" /> Orders/hr
            </span>
          </div>
        </div>

        <div className="h-44 w-full">
          <ResponsiveContainer width="100%" height="100%">
            <ComposedChart data={hourlyData} margin={{ top: 6, right: 4, left: -14, bottom: 0 }}>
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
                radius={[3, 3, 0, 0]}
                maxBarSize={14}
              />
              <Line
                yAxisId="right"
                type="monotone"
                dataKey="orders"
                stroke="#10B981"
                strokeWidth={2}
                dot={{ r: 2, fill: '#10B981' }}
              />
            </ComposedChart>
          </ResponsiveContainer>
        </div>
      </div>

      {/* Col 3: Category Performance & Product Mix */}
      <div className="bg-white rounded-xl border border-slate-200 p-4 shadow-2xs flex flex-col justify-between">
        <div className="flex items-center justify-between mb-3">
          <h2 className="text-sm font-semibold text-slate-900">Category Performance & Mix</h2>
          <span className="text-[11px] text-slate-400">{categoryMix.length} top categories</span>
        </div>

        {categoryMix.length === 0 ? (
          <div className="h-44 flex items-center justify-center text-xs text-slate-400">
            No category data available.
          </div>
        ) : (
          <div className="space-y-2.5">
            {categoryMix.map((c, idx) => (
              <div key={c.category} className="space-y-1">
                <div className="flex items-center justify-between text-[11px]">
                  <span className="font-medium text-slate-700 truncate">
                    {c.category}: <strong className="font-mono-num">{c.sharePct}%</strong>
                  </span>
                  <span className="text-[10px] font-semibold text-slate-500">
                    {c.topBrand} • {formatINR(c.sales)}
                  </span>
                </div>
                <div className="w-full h-2.5 bg-slate-100 rounded-md overflow-hidden">
                  <div
                    className="h-full rounded-md"
                    style={{
                      width: `${Math.max(4, c.sharePct)}%`,
                      backgroundColor: catColors[idx % catColors.length],
                    }}
                  />
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </section>
  );
};
