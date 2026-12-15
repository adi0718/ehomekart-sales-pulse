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
        sharePct: totalSales > 0 ? Math.round((item.sales / totalSales) * 100) : 0,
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
      // Convert UTC timestamp to IST (UTC+5:30)
      const istMs = dt.getTime() + 5.5 * 3600 * 1000;
      const istHour = new Date(istMs).getUTCHours();
      if (istHour >= 0 && istHour < buckets.length) {
        buckets[istHour].orders += 1;
        buckets[istHour].sales += o.total || 0;
      }
    }

    return buckets;
  }, [orders]);

  return (
    <section className="grid grid-cols-1 lg:grid-cols-2 gap-4">
      {/* Left: Channel-Wise Sales Breakdown */}
      <div className="bg-white rounded-xl border border-slate-200 p-5 shadow-2xs flex flex-col justify-between">
        <div className="flex items-center justify-between mb-4">
          <div>
            <h2 className="text-sm font-semibold text-slate-900">Channel-Wise Sales Breakdown</h2>
            <p className="text-xs text-slate-400">Gross sales (₹), order count & % share</p>
          </div>
          <span className="text-xs font-medium text-slate-500">
            {channelStats.length} Marketplace{channelStats.length === 1 ? '' : 's'}
          </span>
        </div>

        {channelStats.length === 0 ? (
          <div className="h-48 flex items-center justify-center text-xs text-slate-400">
            No orders match the current filter.
          </div>
        ) : (
          <div className="flex flex-col sm:flex-row items-center gap-5">
            <div className="relative w-44 h-44 shrink-0">
              <ResponsiveContainer width="100%" height="100%">
                <PieChart>
                  <Pie
                    data={channelStats}
                    dataKey="sales"
                    nameKey="label"
                    innerRadius={52}
                    outerRadius={76}
                    paddingAngle={2}
                  >
                    {channelStats.map((entry) => (
                      <Cell key={entry.name} fill={entry.color} />
                    ))}
                  </Pie>
                  <Tooltip
                    formatter={(value: number) => [formatINR(value), 'Gross Sales']}
                  />
                </PieChart>
              </ResponsiveContainer>
              <div className="absolute inset-0 flex flex-col items-center justify-center pointer-events-none">
                <span className="text-sm font-bold text-slate-900 font-mono-num">
                  {formatINR(totalChannelSales)}
                </span>
                <span className="text-[11px] text-slate-400">
                  {totalChannelOrders.toLocaleString('en-IN')} Orders
                </span>
              </div>
            </div>

            <div className="flex-1 w-full space-y-2.5">
              {channelStats.map((ch) => (
                <div key={ch.name} className="flex items-center justify-between text-xs gap-2">
                  <div className="flex items-center gap-2 min-w-0">
                    <span
                      className="w-2.5 h-2.5 rounded-full shrink-0"
                      style={{ backgroundColor: ch.color }}
                    />
                    <span className="font-medium text-slate-800 truncate">{ch.label}</span>
                  </div>
                  <div className="flex items-center gap-2 shrink-0 font-mono-num">
                    <span className="text-slate-500">{ch.sharePct}%</span>
                    <span className="font-semibold text-slate-900">
                      {formatINR(ch.sales)}
                    </span>
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>

      {/* Right: Intraday Hourly Order Velocity */}
      <div className="bg-white rounded-xl border border-slate-200 p-5 shadow-2xs flex flex-col">
        <div className="flex items-center justify-between mb-3">
          <div>
            <h2 className="text-sm font-semibold text-slate-900">Intraday Hourly Order Velocity</h2>
            <p className="text-xs text-slate-400">Order volume & ₹ sales by IST hour (12:00 AM – 11:00 PM)</p>
          </div>
          <div className="flex items-center gap-3 text-[11px] text-slate-500">
            <span className="inline-flex items-center gap-1">
              <span className="w-2.5 h-2.5 rounded-xs bg-blue-500 inline-block" /> Orders
            </span>
            <span className="inline-flex items-center gap-1">
              <span className="w-3 h-0.5 bg-emerald-500 inline-block" /> ₹ Sales
            </span>
          </div>
        </div>

        <div className="h-56 w-full">
          <ResponsiveContainer width="100%" height="100%">
            <ComposedChart data={hourlyData} margin={{ top: 8, right: 8, left: -16, bottom: 0 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#F1F5F9" vertical={false} />
              <XAxis
                dataKey="label"
                tick={{ fontSize: 10, fill: '#64748B' }}
                axisLine={{ stroke: '#E2E8F0' }}
                tickLine={false}
                interval={1}
              />
              <YAxis
                yAxisId="left"
                tick={{ fontSize: 10, fill: '#64748B' }}
                axisLine={false}
                tickLine={false}
                allowDecimals={false}
              />
              <YAxis
                yAxisId="right"
                orientation="right"
                hide
              />
              <Tooltip
                contentStyle={{
                  backgroundColor: '#FFFFFF',
                  borderColor: '#E2E8F0',
                  borderRadius: '0.5rem',
                  fontSize: '12px',
                  boxShadow: '0 4px 6px -1px rgb(0 0 0 / 0.1)',
                }}
                formatter={(value: number, name: string) => {
                  if (name === 'sales') return [formatINR(value), 'Gross Sales'];
                  return [value, 'Orders'];
                }}
              />
              <Bar
                yAxisId="left"
                dataKey="orders"
                fill="#60A5FA"
                radius={[4, 4, 0, 0]}
                maxBarSize={24}
              />
              <Line
                yAxisId="right"
                type="monotone"
                dataKey="sales"
                stroke="#10B981"
                strokeWidth={2}
                dot={false}
              />
            </ComposedChart>
          </ResponsiveContainer>
        </div>
      </div>
    </section>
  );
};
