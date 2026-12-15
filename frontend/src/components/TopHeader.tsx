import React, { useRef } from 'react';
import {
  Calendar,
  Upload,
  LogOut,
  RefreshCw,
  ShoppingBag,
  Filter,
} from 'lucide-react';
import type { DateRangePreset, StatusFilterMode } from '../types';
import { formatRelativeTime, getNextSyncLabel, shortChannelLabel } from '../lib/formatters';

interface ChannelOption {
  name: string;
  count: number;
}

interface TopHeaderProps {
  lastSyncedAt: string | null;
  datePreset: DateRangePreset;
  onDatePresetChange: (preset: DateRangePreset) => void;
  customStart: string;
  customEnd: string;
  onCustomStartChange: (val: string) => void;
  onCustomEndChange: (val: string) => void;
  channels: ChannelOption[];
  selectedChannel: string;
  onSelectChannel: (ch: string) => void;
  totalChannelOrders: number;
  brands?: string[];
  selectedBrand?: string;
  onSelectBrand?: (b: string) => void;
  statusMode: StatusFilterMode;
  onStatusModeChange: (mode: StatusFilterMode) => void;
  onUploadFile: (file: File) => void;
  isDemoMode: boolean;
  onRefresh?: () => void;
  onSignOut?: () => void;
  isLoading: boolean;
}

export const TopHeader: React.FC<TopHeaderProps> = ({
  lastSyncedAt,
  datePreset,
  onDatePresetChange,
  customStart,
  customEnd,
  onCustomStartChange,
  onCustomEndChange,
  channels,
  selectedChannel,
  onSelectChannel,
  totalChannelOrders,
  brands = [],
  selectedBrand = 'ALL',
  onSelectBrand,
  statusMode,
  onStatusModeChange,
  onUploadFile,
  isDemoMode,
  onRefresh,
  onSignOut,
  isLoading,
}) => {
  const fileInputRef = useRef<HTMLInputElement>(null);

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (file) {
      onUploadFile(file);
      e.target.value = '';
    }
  };

  return (
    <header className="bg-white border-b border-slate-200 sticky top-0 z-30">
      <div className="max-w-[1440px] mx-auto px-4 sm:px-6">
        {/* Top Row: Brand, Sync Status, Date Range, Actions */}
        <div className="min-h-16 py-2.5 flex flex-wrap items-center justify-between gap-3">
          {/* Brand */}
          <div className="flex items-center gap-3">
            <div className="h-9 w-9 rounded-lg bg-blue-600 flex items-center justify-center text-white shadow-sm">
              <ShoppingBag className="w-5 h-5" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h1 className="text-base font-bold text-slate-900 tracking-tight">
                  eHomeKart
                </h1>
                <span className="text-xs font-medium text-slate-500 border-l border-slate-200 pl-2">
                  Sales Pulse
                </span>
              </div>
              <p className="text-[11px] text-slate-400">
                {isDemoMode ? 'Local CSV / Demo Mode' : 'Supabase Live Warehouse'}
              </p>
            </div>
          </div>

          {/* Right Controls */}
          <div className="flex flex-wrap items-center gap-2.5">
            {/* Sync Status Pill */}
            <div className="inline-flex items-center gap-2 px-3 py-1.5 rounded-full bg-emerald-50 border border-emerald-200 text-emerald-700 text-xs font-medium">
              <span className="w-2 h-2 rounded-full bg-emerald-500 animate-pulse" />
              <span>{formatRelativeTime(lastSyncedAt)}</span>
              <span className="text-emerald-600/80 border-l border-emerald-200 pl-2">
                {getNextSyncLabel()}
              </span>
              <span className="text-emerald-600/65 hidden xl:inline">• 5m Day / 2h Night</span>
            </div>

            {/* Date Range Selector */}
            <div className="flex items-center gap-1.5 bg-slate-50 border border-slate-200 rounded-lg px-2.5 py-1.5">
              <Calendar className="w-3.5 h-3.5 text-slate-500" />
              <select
                value={datePreset}
                onChange={(e) => onDatePresetChange(e.target.value as DateRangePreset)}
                aria-label="Date Range"
                className="bg-transparent text-xs font-medium text-slate-700 focus:outline-none cursor-pointer"
              >
                <option value="all">All Loaded Dates</option>
                <option value="today">Today</option>
                <option value="yesterday">Yesterday</option>
                <option value="7d">Last 7 Days</option>
                <option value="30d">Last 30 Days</option>
                <option value="custom">Custom Range</option>
              </select>
            </div>

            {datePreset === 'custom' && (
              <div className="flex items-center gap-1.5 text-xs">
                <input
                  type="date"
                  value={customStart}
                  onChange={(e) => onCustomStartChange(e.target.value)}
                  className="border border-slate-200 rounded-lg px-2 py-1 text-xs text-slate-700 bg-white"
                />
                <span className="text-slate-400">to</span>
                <input
                  type="date"
                  value={customEnd}
                  onChange={(e) => onCustomEndChange(e.target.value)}
                  className="border border-slate-200 rounded-lg px-2 py-1 text-xs text-slate-700 bg-white"
                />
              </div>
            )}

            {/* Order Status Toggle */}
            <div className="inline-flex rounded-lg bg-slate-100 p-0.5 border border-slate-200">
              <button
                type="button"
                onClick={() => onStatusModeChange('active')}
                className={`px-2.5 py-1 text-xs font-medium rounded-md transition-colors cursor-pointer ${
                  statusMode === 'active'
                    ? 'bg-white text-slate-900 shadow-xs'
                    : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                Active Orders
              </button>
              <button
                type="button"
                onClick={() => onStatusModeChange('all')}
                className={`px-2.5 py-1 text-xs font-medium rounded-md transition-colors cursor-pointer ${
                  statusMode === 'all'
                    ? 'bg-white text-slate-900 shadow-xs'
                    : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                All incl. Cancelled
              </button>
            </div>

            {/* Upload CSV/ZIP Button */}
            <input
              ref={fileInputRef}
              type="file"
              accept=".csv,.zip"
              onChange={handleFileChange}
              className="hidden"
            />
            <button
              type="button"
              onClick={() => fileInputRef.current?.click()}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-700 text-white text-xs font-medium shadow-xs transition-colors cursor-pointer"
            >
              <Upload className="w-3.5 h-3.5" />
              <span>Upload CSV/ZIP</span>
            </button>

            {onRefresh && (
              <button
                type="button"
                onClick={onRefresh}
                disabled={isLoading}
                title="Refresh data"
                className="p-1.5 rounded-lg border border-slate-200 text-slate-600 hover:bg-slate-50 transition-colors cursor-pointer disabled:opacity-50"
              >
                <RefreshCw className={`w-4 h-4 ${isLoading ? 'animate-spin' : ''}`} />
              </button>
            )}

            {onSignOut && (
              <button
                type="button"
                onClick={onSignOut}
                title="Sign Out"
                className="p-1.5 rounded-lg border border-slate-200 text-slate-600 hover:bg-slate-50 transition-colors cursor-pointer"
              >
                <LogOut className="w-4 h-4" />
              </button>
            )}
          </div>
        </div>

        {/* Second Row: Channel Filter Pills */}
        <div className="py-2.5 border-t border-slate-100 flex items-center gap-2 overflow-x-auto">
          <span className="inline-flex items-center gap-1 text-[11px] font-medium text-slate-400 mr-1 shrink-0">
            <Filter className="w-3 h-3" />
            Channels:
          </span>
          <button
            type="button"
            onClick={() => onSelectChannel('ALL')}
            className={`px-3 py-1 rounded-full text-xs font-medium border transition-colors shrink-0 cursor-pointer ${
              selectedChannel === 'ALL'
                ? 'bg-blue-50 text-blue-700 border-blue-300'
                : 'bg-white text-slate-600 border-slate-200 hover:bg-slate-50'
            }`}
          >
            All Channels ({totalChannelOrders})
          </button>

          {channels.map((ch) => (
            <button
              key={ch.name}
              type="button"
              onClick={() => onSelectChannel(ch.name)}
              className={`px-3 py-1 rounded-full text-xs font-medium border transition-colors shrink-0 cursor-pointer ${
                selectedChannel === ch.name
                  ? 'bg-blue-50 text-blue-700 border-blue-300'
                  : 'bg-white text-slate-600 border-slate-200 hover:bg-slate-50'
              }`}
            >
              {shortChannelLabel(ch.name)} ({ch.count})
            </button>
          ))}
        </div>

        {/* Third Row: Brand Filter Pills */}
        {brands.length > 0 && onSelectBrand && (
          <div className="py-2 border-t border-slate-100 flex items-center gap-2 overflow-x-auto">
            <span className="text-[11px] font-medium text-slate-400 mr-1 shrink-0">
              Brands:
            </span>
            <button
              type="button"
              onClick={() => onSelectBrand('ALL')}
              className={`px-2.5 py-0.5 rounded-full text-[11px] font-medium border transition-colors shrink-0 cursor-pointer ${
                selectedBrand === 'ALL'
                  ? 'bg-indigo-50 text-indigo-700 border-indigo-300'
                  : 'bg-white text-slate-600 border-slate-200 hover:bg-slate-50'
              }`}
            >
              All Brands
            </button>
            {brands.map((b) => (
              <button
                key={b}
                type="button"
                onClick={() => onSelectBrand(b)}
                className={`px-2.5 py-0.5 rounded-full text-[11px] font-medium border transition-colors shrink-0 cursor-pointer ${
                  selectedBrand === b
                    ? 'bg-indigo-50 text-indigo-700 border-indigo-300'
                    : 'bg-white text-slate-600 border-slate-200 hover:bg-slate-50'
                }`}
              >
                {b}
              </button>
            ))}
          </div>
        )}
      </div>
    </header>
  );
};
