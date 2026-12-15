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
  ReferenceLine,
} from 'recharts';
import type { DateRangePreset, OmsOrder } from '../types';
import { formatINR } from '../lib/formatters';

interface AnalyticsRowProps {
  orders: OmsOrder[];
  datePreset: DateRangePreset;
}

export const AnalyticsRow: React.FC<AnalyticsRowProps> = ({ orders, datePreset }) => {
  const { hourlyData, currentHourLabel, peakLabel } = useMemo(() => {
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

    let peakBucket = buckets[0];
    for (const b of buckets) {
      if ((b.sales || 0) > (peakBucket?.sales || 0)) peakBucket = b;
    }
    const peak =
      peakBucket && (peakBucket.sales || 0) > 0
        ? `${formatINR(peakBucket.sales || 0)} · ${peakBucket.label}`
        : '';

    return { hourlyData: buckets, currentHourLabel: isToday ? nowLabel : '', peakLabel: peak };
  }, [orders, datePreset]);

  return (
    <section className="bg-white rounded-xl border border-slate-200 p-3.5 shadow-2xs">
      <div className="flex flex-wrap items-center justify-between gap-2 mb-1.5">
        <div className="flex items-center gap-2">
          <h2 className="text-sm font-semibold text-slate-900">Hourly Sales & Velocity</h2>
          {peakLabel && (
            <span className="px-2 py-0.5 rounded-full bg-indigo-50 text-indigo-700 text-[10px] font-bold font-mono-num">
              Peak: {peakLabel}
            </span>
          )}
        </div>
        <div className="flex items-center gap-3 text-[11px] text-slate-500">
          <span className="inline-flex items-center gap-1">
            <span className="w-2 h-2 rounded-xs bg-indigo-500 inline-block" /> Sales (₹)
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="w-2.5 h-0.5 bg-emerald-500 inline-block" /> Orders/hr
          </span>
        </div>
      </div>

      <div className="h-36 sm:h-40 w-full">
        <ResponsiveContainer width="100%" height="100%">
          <ComposedChart data={hourlyData} margin={{ top: 8, right: 4, left: -14, bottom: 0 }}>
            <CartesianGrid strokeDasharray="3 3" stroke="#F1F5F9" vertical={false} />
            <XAxis
              dataKey="label"
              tick={{ fontSize: 10, fill: '#64748B' }}
              axisLine={{ stroke: '#E2E8F0' }}
              tickLine={false}
              interval={2}
            />
            <YAxis
              yAxisId="left"
              tickCount={4}
              tick={{ fontSize: 10, fill: '#64748B' }}
              axisLine={false}
              tickLine={false}
              tickFormatter={(v: number) => (v >= 1000 ? `₹${Math.round(v / 1000)}k` : `₹${v}`)}
            />
            <YAxis
              yAxisId="right"
              orientation="right"
              tickCount={4}
              tick={{ fontSize: 10, fill: '#10B981' }}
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
              fill="#6366F1"
              fillOpacity={0.8}
              radius={[3, 3, 0, 0]}
              maxBarSize={18}
            />
            <Line
              yAxisId="right"
              type="monotone"
              dataKey="orders"
              stroke="#10B981"
              strokeWidth={1.75}
              dot={false}
              activeDot={{ r: 4 }}
              connectNulls={false}
            />
          </ComposedChart>
        </ResponsiveContainer>
      </div>
    </section>
  );
};
