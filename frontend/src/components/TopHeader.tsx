import React, { useRef } from 'react';
import {
  Calendar,
  Upload,
  LogOut,
  RefreshCw,
  Palette,
  BarChart3,
  Zap,
} from 'lucide-react';
import type { DashboardTab, DateRangePreset, StatusFilterMode } from '../types';
import { formatRelativeTime, getNextSyncLabel, shortChannelLabel } from '../lib/formatters';

export type DashboardTheme = 'cloud' | 'midnight' | 'emerald' | 'ivory';

interface ChannelOption {
  name: string;
  count: number;
}

interface TopHeaderProps {
  activeTab: DashboardTab;
  onTabChange: (tab: DashboardTab) => void;
  adsLogsTodayCount?: number;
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
  theme: DashboardTheme;
  onThemeChange: (t: DashboardTheme) => void;
  onUploadFile: (file: File) => void;
  isDemoMode: boolean;
  onRefresh?: () => void;
  onSignOut?: () => void;
  isLoading: boolean;
}

export const TopHeader: React.FC<TopHeaderProps> = ({
  activeTab,
  onTabChange,
  adsLogsTodayCount = 0,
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
  theme,
  onThemeChange,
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
    <header className="bg-white/95 backdrop-blur border-b border-slate-200 sticky top-0 z-30">
      <div className="max-w-[1440px] mx-auto px-4 sm:px-6">
        {/* Row 1: Brand, Sync Status, Controls, Theme Switcher */}
        <div className="min-h-12 py-1.5 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2.5 flex-wrap">
            <img
              src="/ehomekart-logo.png"
              alt="eHomeKart"
              className="h-7 sm:h-8 w-auto object-contain shrink-0"
            />
            <div className="flex items-baseline gap-1.5">
              <span className="text-xs sm:text-sm font-bold text-slate-700 tracking-tight">Sales Pulse</span>
              <span className="hidden lg:inline text-[11px] text-slate-400">
                • {isDemoMode ? 'Demo Mode' : 'Supabase Live'}
              </span>
            </div>

            <div className="inline-flex rounded-lg bg-slate-100 p-0.5 border border-slate-200 ml-1">
              <button
                type="button"
                onClick={() => onTabChange('sales')}
                className={`inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-semibold rounded-md transition-colors cursor-pointer ${
                  activeTab === 'sales'
                    ? 'bg-white text-slate-900 shadow-xs'
                    : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                <BarChart3 className="w-3 h-3" />
                <span>Sales</span>
              </button>
              <button
                type="button"
                onClick={() => onTabChange('ads')}
                className={`inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-semibold rounded-md transition-colors cursor-pointer ${
                  activeTab === 'ads'
                    ? 'bg-white text-slate-900 shadow-xs'
                    : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                <Zap className="w-3 h-3 text-orange-500" />
                <span>Ads Bot</span>
                {adsLogsTodayCount > 0 && (
                  <span className="px-1.5 py-0.2 rounded-full bg-orange-100 text-orange-700 text-[9px] font-mono-num">
                    {adsLogsTodayCount}
                  </span>
                )}
              </button>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <div className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-emerald-50 border border-emerald-200 text-emerald-700 text-[11px] font-medium">
              <span className="w-1.5 h-1.5 rounded-full bg-emerald-500 animate-pulse" />
              <span>{formatRelativeTime(lastSyncedAt)}</span>
              <span className="text-emerald-600/80 border-l border-emerald-200 pl-1.5">
                {getNextSyncLabel()}
              </span>
            </div>

            <div className="flex items-center gap-1 bg-slate-50 border border-slate-200 rounded-lg px-2 py-1">
              <Calendar className="w-3.5 h-3.5 text-slate-500" />
              <select
                value={datePreset}
                onChange={(e) => onDatePresetChange(e.target.value as DateRangePreset)}
                aria-label="Date Range"
                className="bg-transparent text-xs font-medium text-slate-700 focus:outline-none cursor-pointer"
              >
                <option value="today">Today</option>
                <option value="yesterday">Yesterday</option>
                <option value="7d">Last 7 Days</option>
                <option value="30d">Last 30 Days</option>
                <option value="all">All Loaded Dates</option>
                <option value="custom">Custom Range</option>
              </select>
            </div>

            {datePreset === 'custom' && (
              <div className="flex items-center gap-1 text-xs">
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

            <div className="inline-flex rounded-lg bg-slate-100 p-0.5 border border-slate-200">
              <button
                type="button"
                onClick={() => onStatusModeChange('active')}
                className={`px-2 py-0.5 text-[11px] font-medium rounded-md transition-colors cursor-pointer ${
                  statusMode === 'active'
                    ? 'bg-white text-slate-900 shadow-xs'
                    : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                Active
              </button>
              <button
                type="button"
                onClick={() => onStatusModeChange('all')}
                className={`px-2 py-0.5 text-[11px] font-medium rounded-md transition-colors cursor-pointer ${
                  statusMode === 'all'
                    ? 'bg-white text-slate-900 shadow-xs'
                    : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                All
              </button>
            </div>

            {/* 4-Theme Selector */}
            <div className="flex items-center gap-1 bg-slate-50 border border-slate-200 rounded-lg px-2 py-1" title="Dashboard Theme">
              <Palette className="w-3.5 h-3.5 text-slate-500" />
              <select
                value={theme}
                onChange={(e) => onThemeChange(e.target.value as DashboardTheme)}
                aria-label="Theme"
                className="bg-transparent text-[11px] font-medium text-slate-700 focus:outline-none cursor-pointer"
              >
                <option value="cloud">Cloud Light</option>
                <option value="midnight">Midnight Slate</option>
                <option value="emerald">Emerald Ledger</option>
                <option value="ivory">Warm Ivory</option>
              </select>
            </div>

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
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-blue-600 hover:bg-blue-700 text-white text-[11px] font-medium shadow-xs transition-colors cursor-pointer"
            >
              <Upload className="w-3 h-3" />
              <span>CSV/ZIP</span>
            </button>

            {onRefresh && (
              <button
                type="button"
                onClick={onRefresh}
                disabled={isLoading}
                title="Refresh data"
                className="p-1.5 rounded-lg border border-slate-200 text-slate-600 hover:bg-slate-50 transition-colors cursor-pointer disabled:opacity-50"
              >
                <RefreshCw className={`w-3.5 h-3.5 ${isLoading ? 'animate-spin' : ''}`} />
              </button>
            )}

            {onSignOut && (
              <button
                type="button"
                onClick={onSignOut}
                title="Sign Out"
                className="p-1.5 rounded-lg border border-slate-200 text-slate-600 hover:bg-slate-50 transition-colors cursor-pointer"
              >
                <LogOut className="w-3.5 h-3.5" />
              </button>
            )}
          </div>
        </div>

        {/* Row 2: Merged Channels + Brands Single Compact Filter Bar (Sales tab only) */}
        {activeTab === 'sales' && (
        <div className="py-1.5 border-t border-slate-100 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-1.5 overflow-x-auto">
            <span className="text-[11px] font-medium text-slate-400 shrink-0">Channels:</span>
            <button
              type="button"
              onClick={() => onSelectChannel('ALL')}
              className={`px-2.5 py-0.5 rounded-full text-[11px] font-medium border transition-colors shrink-0 cursor-pointer ${
                selectedChannel === 'ALL'
                  ? 'bg-blue-50 text-blue-700 border-blue-300'
                  : 'bg-white text-slate-600 border-slate-200 hover:bg-slate-50'
              }`}
            >
              All ({totalChannelOrders})
            </button>
            {channels.map((ch) => (
              <button
                key={ch.name}
                type="button"
                onClick={() => onSelectChannel(selectedChannel === ch.name ? 'ALL' : ch.name)}
                className={`px-2.5 py-0.5 rounded-full text-[11px] font-medium border transition-colors shrink-0 cursor-pointer ${
                  selectedChannel === ch.name
                    ? 'bg-blue-50 text-blue-700 border-blue-300'
                    : 'bg-white text-slate-600 border-slate-200 hover:bg-slate-50'
                }`}
              >
                {shortChannelLabel(ch.name)} ({ch.count})
              </button>
            ))}
          </div>

          {brands.length > 0 && onSelectBrand && (
            <>
              <div className="hidden xl:block h-4 w-px bg-slate-200" />
              <div className="flex items-center gap-1.5 overflow-x-auto">
                <span className="text-[11px] font-medium text-slate-400 shrink-0">Brands:</span>
                <button
                  type="button"
                  onClick={() => onSelectBrand('ALL')}
                  className={`px-2.5 py-0.5 rounded-full text-[11px] font-medium border transition-colors shrink-0 cursor-pointer ${
                    selectedBrand === 'ALL'
                      ? 'bg-indigo-50 text-indigo-700 border-indigo-300'
                      : 'bg-white text-slate-600 border-slate-200 hover:bg-slate-50'
                  }`}
                >
                  All
                </button>
                {brands.map((b) => (
                  <button
                    key={b}
                    type="button"
                    onClick={() => onSelectBrand(selectedBrand === b ? 'ALL' : b)}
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
            </>
          )}
        </div>
        )}
      </div>
    </header>
  );
};
