import React, { useEffect, useRef, useState } from 'react';
import {
  Calendar,
  Upload,
  LogOut,
  RefreshCw,
  Palette,
  BarChart3,
  Clock,
  PackageCheck,
  Printer,
  FileSpreadsheet,
  Zap,
  MoreHorizontal,
  ShieldCheck,
  ShieldAlert,
} from 'lucide-react';
import type { DashboardTab, DateRangePreset, StatusFilterMode } from '../types';
import { formatRelativeTime, getNextSyncLabel, shortChannelLabel } from '../lib/formatters';
import { OMS_ONLY_MODE } from '../config/features';

export type DashboardTheme =
  | 'ivory'
  | 'clay'
  | 'olive'
  | 'espresso'
  | 'kiln-light'
  | 'kiln-dark'
  | 'olive-light'
  | 'olive-dark'
  | 'indigo-light'
  | 'indigo-dark'
  | 'teal-light'
  | 'teal-dark';

const VALID_THEMES = new Set<DashboardTheme>([
  'ivory',
  'clay',
  'olive',
  'espresso',
  'kiln-light',
  'kiln-dark',
  'olive-light',
  'olive-dark',
  'indigo-light',
  'indigo-dark',
  'teal-light',
  'teal-dark',
]);

const LEGACY_THEME_MAP: Record<string, DashboardTheme> = {
  cloud: 'indigo-light',
  midnight: 'indigo-dark',
  emerald: 'teal-light',
};

export const THEME_GROUPS: { family: string; options: { id: DashboardTheme; label: string }[] }[] = [
  {
    family: 'Original Themes',
    options: [
      { id: 'ivory', label: 'Warm Ivory' },
      { id: 'clay', label: 'Terracotta Clay' },
      { id: 'olive', label: 'Forest Olive' },
      { id: 'espresso', label: 'Dark Espresso' },
    ],
  },
  {
    family: 'Terracotta Kiln',
    options: [
      { id: 'kiln-light', label: 'Terracotta Kiln, Light' },
      { id: 'kiln-dark', label: 'Terracotta Kiln, Dark' },
    ],
  },
  {
    family: 'Olive Grove',
    options: [
      { id: 'olive-light', label: 'Olive Grove, Light' },
      { id: 'olive-dark', label: 'Olive Grove, Dark' },
    ],
  },
  {
    family: 'Indigo Slate',
    options: [
      { id: 'indigo-light', label: 'Indigo Slate, Light' },
      { id: 'indigo-dark', label: 'Indigo Slate, Dark' },
    ],
  },
  {
    family: 'Marigold and Teal',
    options: [
      { id: 'teal-light', label: 'Marigold and Teal, Light' },
      { id: 'teal-dark', label: 'Marigold and Teal, Dark' },
    ],
  },
];

export function normalizeDashboardTheme(saved: string | null | undefined): DashboardTheme {
  if (!saved) return 'kiln-light';
  if (VALID_THEMES.has(saved as DashboardTheme)) return saved as DashboardTheme;
  if (saved in LEGACY_THEME_MAP) return LEGACY_THEME_MAP[saved];
  return 'kiln-light';
}
const SHOW_ACCOUNTING_CSV_TAB = import.meta.env.VITE_SHOW_ACCOUNTING_CSV === 'true';

interface ChannelOption {
  name: string;
  count: number;
}

interface TopHeaderProps {
  activeTab: DashboardTab;
  onTabChange: (tab: DashboardTab) => void;
  orderLogsTodayCount?: number;
  cptUrgentCount?: number;
  printQueueCount?: number;
  adsLogsTodayCount?: number;
  heroSuppressedCount?: number;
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
  pendingAccessCount?: number;
  onOpenAccessModal?: () => void;
  onToggleProfitLock?: () => void;
}

export const TopHeader: React.FC<TopHeaderProps> = ({
  activeTab,
  onTabChange,
  orderLogsTodayCount = 0,
  cptUrgentCount = 0,
  printQueueCount = 0,
  adsLogsTodayCount = 0,
  heroSuppressedCount = 0,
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
  pendingAccessCount = 0,
  onOpenAccessModal,
  onToggleProfitLock,
}) => {
  const fileInputRef = useRef<HTMLInputElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const tapTimesRef = useRef<number[]>([]);
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);

  const handleBrandTap = () => {
    const now = Date.now();
    const recent = tapTimesRef.current.filter((t) => now - t < 900);
    recent.push(now);
    if (recent.length >= 3) {
      tapTimesRef.current = [];
      onToggleProfitLock?.();
    } else {
      tapTimesRef.current = recent;
    }
  };

  useEffect(() => {
    const onDocClick = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        setMobileMenuOpen(false);
      }
    };
    document.addEventListener('mousedown', onDocClick);
    return () => document.removeEventListener('mousedown', onDocClick);
  }, []);

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (file) {
      onUploadFile(file);
      e.target.value = '';
    }
  };

  return (
    <>
    <header className="bg-header backdrop-blur border-b border-line sticky top-0 z-30">
      <div className="max-w-[1440px] mx-auto px-3 sm:px-6">
        {/* Row 1: Logo, Tabs, Always-Visible Sync Clock, Controls + Mobile More Menu */}
        <div className="py-2 flex flex-wrap items-center justify-between gap-2">
          {/* Left: Transparent eHomeKart Logo + View Tabs */}
          <div className="flex flex-wrap sm:flex-nowrap items-center gap-2 sm:gap-2.5 min-w-0 w-full sm:w-auto">
            <button
              type="button"
              onClick={handleBrandTap}
              className="brand-logo-wrap shrink-0 inline-flex items-center gap-2 bg-transparent border-0 px-1 py-0.5 rounded-lg cursor-pointer select-none touch-manipulation"
            >
              <img
                src="/ehomekart-logo.png"
                alt="eHomeKart"
                className="h-7 sm:h-8 w-auto object-contain shrink-0"
              />
              <span className="hidden sm:inline text-xs font-bold text-fg-2 tracking-tight">
                Sales Pulse
              </span>
            </button>

            <div className="inline-flex max-w-full overflow-x-auto rounded-lg bg-subtle p-0.5 border border-line">
              <button
                type="button"
                onClick={() => onTabChange('sales')}
                className={`inline-flex items-center gap-1 min-h-[32px] px-2.5 py-1 text-[11px] font-semibold rounded-md transition-colors cursor-pointer ${
                  activeTab === 'sales'
                    ? 'bg-card text-fg ring-1 ring-line-strong shadow-xs'
                    : 'text-fg-2 hover:text-fg'
                }`}
              >
                <BarChart3 className="w-3 h-3" />
                <span>Sales</span>
              </button>
              <button
                type="button"
                onClick={() => onTabChange('orders')}
                className={`inline-flex items-center gap-1 min-h-[32px] px-2 sm:px-2.5 py-1 text-[11px] font-semibold rounded-md transition-colors cursor-pointer ${
                  activeTab === 'orders'
                    ? 'bg-card text-fg ring-1 ring-line-strong shadow-xs'
                    : 'text-fg-2 hover:text-fg'
                }`}
              >
                <PackageCheck className="w-3 h-3 text-success" />
                <span>Orders</span>
                {orderLogsTodayCount > 0 && (
                  <span className="px-1.5 py-0.2 rounded-full bg-success-soft text-success text-[11px] font-mono-num">
                    {orderLogsTodayCount}
                  </span>
                )}
              </button>
              <button
                type="button"
                onClick={() => onTabChange('cpt')}
                className={`inline-flex items-center gap-1 min-h-[32px] px-2 sm:px-2.5 py-1 text-[11px] font-semibold rounded-md transition-colors cursor-pointer ${
                  activeTab === 'cpt'
                    ? 'bg-card text-fg ring-1 ring-line-strong shadow-xs'
                    : 'text-fg-2 hover:text-fg'
                }`}
              >
                <Clock className={`w-3 h-3 ${cptUrgentCount > 0 ? 'text-danger animate-pulse' : 'text-danger'}`} />
                <span>CPT</span>
                {cptUrgentCount > 0 && (
                  <span className="px-1.5 py-0.2 rounded-full bg-danger text-on-accent text-[11px] font-mono-num animate-pulse">
                    {cptUrgentCount}
                  </span>
                )}
              </button>
              <button
                type="button"
                onClick={() => onTabChange('print')}
                className={`inline-flex items-center gap-1 min-h-[32px] px-2 sm:px-2.5 py-1 text-[11px] font-semibold rounded-md transition-colors cursor-pointer ${
                  activeTab === 'print'
                    ? 'bg-card text-fg ring-1 ring-line-strong shadow-xs'
                    : 'text-fg-2 hover:text-fg'
                }`}
              >
                <Printer className="w-3 h-3 text-info" />
                <span>Print</span>
                {printQueueCount > 0 && (
                  <span className="px-1.5 py-0.2 rounded-full bg-info-soft text-info text-[11px] font-mono-num">
                    {printQueueCount}
                  </span>
                )}
              </button>
              {SHOW_ACCOUNTING_CSV_TAB && (
                <button
                  type="button"
                  onClick={() => onTabChange('accounting')}
                  className={`inline-flex items-center gap-1 min-h-[32px] px-2 sm:px-2.5 py-1 text-[11px] font-semibold rounded-md transition-colors cursor-pointer ${
                    activeTab === 'accounting'
                      ? 'bg-card text-fg ring-1 ring-line-strong shadow-xs'
                      : 'text-fg-2 hover:text-fg'
                  }`}
                >
                  <FileSpreadsheet className="w-3 h-3 text-success" />
                  <span>Accounting CSV</span>
                </button>
              )}
              {!OMS_ONLY_MODE && (
                <>
                  <button
                    type="button"
                    onClick={() => onTabChange('ads')}
                    className={`inline-flex items-center gap-1 min-h-[32px] px-2 sm:px-2.5 py-1 text-[11px] font-semibold rounded-md transition-colors cursor-pointer ${
                      activeTab === 'ads'
                        ? 'bg-card text-fg ring-1 ring-line-strong shadow-xs'
                        : 'text-fg-2 hover:text-fg'
                    }`}
                  >
                    <Zap className="w-3 h-3 text-accent-text" />
                    <span>Ads Bot</span>
                    {adsLogsTodayCount > 0 && (
                      <span className="px-1.5 py-0.2 rounded-full bg-accent-soft text-accent-text text-[11px] font-mono-num">
                        {adsLogsTodayCount}
                      </span>
                    )}
                  </button>
                  <button
                    type="button"
                    onClick={() => onTabChange('asin_health')}
                    className={`inline-flex items-center gap-1 min-h-[32px] px-2 sm:px-2.5 py-1 text-[11px] font-semibold rounded-md transition-colors cursor-pointer ${
                      activeTab === 'asin_health'
                        ? 'bg-card text-fg ring-1 ring-line-strong shadow-xs'
                        : 'text-fg-2 hover:text-fg'
                    }`}
                  >
                    <ShieldAlert className={`w-3 h-3 ${heroSuppressedCount > 0 ? 'text-danger' : 'text-warning'}`} />
                    <span>ASIN Health</span>
                    {heroSuppressedCount > 0 && (
                      <span className="px-1.5 py-0.2 rounded-full bg-danger text-on-accent text-[11px] font-mono-num">
                        {heroSuppressedCount}
                      </span>
                    )}
                  </button>
                </>
              )}
            </div>
          </div>

          {/* Right: Sync Info + Today + Active/All + Desktop Controls / Mobile '...' Menu */}
          <div className="flex items-center gap-1.5 sm:gap-2 flex-wrap justify-end">
            {/* Compact Always-Visible Last Sync + Next Sync Badge */}
            {(() => {
              const nowMs = Date.now();
              const istHour = new Date(nowMs + 5.5 * 3600 * 1000).getUTCHours();
              const isDaytime = istHour >= 8 && istHour < 22;
              const freshLimit = isDaytime ? 35 : 130;
              const warnLimit = isDaytime ? 75 : 180;
              const ageMin = lastSyncedAt
                ? Math.max(0, (nowMs - new Date(lastSyncedAt).getTime()) / 60000)
                : null;
              const isFresh = isDemoMode || (ageMin !== null && ageMin < freshLimit);
              const isWarn = !isDemoMode && ageMin !== null && ageMin >= freshLimit && ageMin <= warnLimit;
              const pillCls = isFresh
                ? 'bg-success-soft border-success/35 text-success'
                : isWarn
                ? 'bg-warning-soft border-warning/35 text-warning'
                : 'bg-danger-soft border-danger/35 text-danger';
              const dotCls = isFresh
                ? 'bg-success animate-pulse'
                : isWarn
                ? 'bg-warning'
                : 'bg-danger';
              const divCls = isFresh
                ? 'text-success border-success/35'
                : isWarn
                ? 'text-warning border-warning/35'
                : 'text-danger border-danger/35';
              return (
                <div
                  className={`inline-flex items-center gap-1.5 px-2 py-1 rounded-full border text-[11px] sm:text-[11px] font-medium ${pillCls}`}
                  title={isDemoMode ? 'Demo CSV Mode' : 'Supabase Live Realtime (Worker 30m Day / 2h Night Sync)'}
                >
                  <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${dotCls}`} />
                  <span className="font-mono-num whitespace-nowrap">{formatRelativeTime(lastSyncedAt)}</span>
                  <span className={`border-l pl-1.5 font-mono-num whitespace-nowrap ${divCls}`}>
                    {getNextSyncLabel()}
                  </span>
                </div>
              );
            })()}

            {/* Desktop Secondary Controls (md+) */}
            <div className="hidden md:flex items-center gap-1.5">
              <div className="flex items-center gap-1 bg-subtle border border-line rounded-lg px-2 py-1" title="Dashboard Theme">
                <Palette className="w-3.5 h-3.5 text-fg-muted" />
                <select
                  value={theme}
                  onChange={(e) => onThemeChange(normalizeDashboardTheme(e.target.value))}
                  aria-label="Theme"
                  className="bg-transparent text-[11px] font-medium text-fg-2 focus:outline-none cursor-pointer"
                >
                  {THEME_GROUPS.map((g) => (
                    <optgroup key={g.family} label={g.family}>
                      {g.options.map((opt) => (
                        <option key={opt.id} value={opt.id}>
                          {opt.label}
                        </option>
                      ))}
                    </optgroup>
                  ))}
                </select>
              </div>

              <button
                type="button"
                onClick={() => fileInputRef.current?.click()}
                className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-accent hover:bg-accent/90 text-on-accent text-[11px] font-medium shadow-xs transition-colors cursor-pointer"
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
                  className="p-1.5 rounded-lg border border-line text-fg-2 hover:bg-subtle transition-colors cursor-pointer disabled:opacity-50"
                >
                  <RefreshCw className={`w-3.5 h-3.5 ${isLoading ? 'animate-spin' : ''}`} />
                </button>
              )}

              {onOpenAccessModal && (
                <button
                  type="button"
                  onClick={onOpenAccessModal}
                  title="Manage Approved Access & Invite Requests"
                  className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-line bg-subtle hover:bg-subtle text-fg-2 text-[11px] font-semibold transition-colors cursor-pointer"
                >
                  <ShieldCheck className="w-3.5 h-3.5 text-success" />
                  <span>Access</span>
                  {pendingAccessCount > 0 && (
                    <span className="px-1.5 py-0.2 rounded-full bg-warning text-on-accent text-[11px] font-mono-num">
                      {pendingAccessCount}
                    </span>
                  )}
                </button>
              )}

              {onSignOut && (
                <button
                  type="button"
                  onClick={onSignOut}
                  title="Sign Out"
                  className="p-1.5 rounded-lg border border-line text-fg-2 hover:bg-subtle transition-colors cursor-pointer"
                >
                  <LogOut className="w-3.5 h-3.5" />
                </button>
              )}
            </div>

            {/* Mobile '...' Overflow Menu (<md) */}
            <div ref={menuRef} className="relative md:hidden">
              <button
                type="button"
                onClick={() => setMobileMenuOpen((v) => !v)}
                aria-label="More options"
                className="inline-flex items-center justify-center min-h-[34px] min-w-[34px] rounded-lg border border-line bg-subtle text-fg-2 hover:bg-subtle cursor-pointer"
              >
                <MoreHorizontal className="w-4 h-4" />
              </button>

              {mobileMenuOpen && (
                <div className="absolute right-0 mt-1.5 w-52 rounded-xl border border-line bg-card shadow-lg p-2 space-y-2 z-50">
                  <div>
                    <label className="block text-[11px] font-semibold uppercase tracking-wider text-fg-muted mb-1 px-1">
                      Theme
                    </label>
                    <select
                      value={theme}
                      onChange={(e) => {
                        onThemeChange(normalizeDashboardTheme(e.target.value));
                        setMobileMenuOpen(false);
                      }}
                      className="w-full rounded-lg border border-line bg-subtle px-2.5 py-2 text-xs font-medium text-fg"
                    >
                      {THEME_GROUPS.map((g) => (
                        <optgroup key={g.family} label={g.family}>
                          {g.options.map((opt) => (
                            <option key={opt.id} value={opt.id}>
                              {opt.label}
                            </option>
                          ))}
                        </optgroup>
                      ))}
                    </select>
                  </div>

                  <button
                    type="button"
                    onClick={() => {
                      fileInputRef.current?.click();
                      setMobileMenuOpen(false);
                    }}
                    className="w-full flex items-center gap-2 px-2.5 py-2 rounded-lg text-xs font-medium text-fg-2 hover:bg-subtle cursor-pointer"
                  >
                    <Upload className="w-3.5 h-3.5 text-accent-text" />
                    <span>Upload CSV / ZIP</span>
                  </button>

                  {onRefresh && (
                    <button
                      type="button"
                      onClick={() => {
                        onRefresh();
                        setMobileMenuOpen(false);
                      }}
                      disabled={isLoading}
                      className="w-full flex items-center gap-2 px-2.5 py-2 rounded-lg text-xs font-medium text-fg-2 hover:bg-subtle cursor-pointer disabled:opacity-50"
                    >
                      <RefreshCw className={`w-3.5 h-3.5 text-fg-2 ${isLoading ? 'animate-spin' : ''}`} />
                      <span>Refresh Data</span>
                    </button>
                  )}

                  {onOpenAccessModal && (
                    <button
                      type="button"
                      onClick={() => {
                        onOpenAccessModal();
                        setMobileMenuOpen(false);
                      }}
                      className="w-full flex items-center justify-between px-2.5 py-2 rounded-lg text-xs font-medium text-fg-2 hover:bg-subtle cursor-pointer"
                    >
                      <span className="flex items-center gap-2">
                        <ShieldCheck className="w-3.5 h-3.5 text-success" />
                        <span>Access &amp; Invites</span>
                      </span>
                      {pendingAccessCount > 0 && (
                        <span className="px-1.5 py-0.5 rounded-full bg-warning text-on-accent text-[11px] font-bold font-mono-num">
                          {pendingAccessCount}
                        </span>
                      )}
                    </button>
                  )}

                  {onSignOut && (
                    <button
                      type="button"
                      onClick={() => {
                        onSignOut();
                        setMobileMenuOpen(false);
                      }}
                      className="w-full flex items-center gap-2 px-2.5 py-2 rounded-lg text-xs font-medium text-danger hover:bg-danger-soft cursor-pointer"
                    >
                      <LogOut className="w-3.5 h-3.5" />
                      <span>Sign Out</span>
                    </button>
                  )}
                </div>
              )}
            </div>

            <input
              ref={fileInputRef}
              type="file"
              accept=".csv,.zip"
              onChange={handleFileChange}
              className="hidden"
            />
          </div>
        </div>

        {activeTab === 'sales' && datePreset === 'custom' && (
          <div className="pb-2 flex items-center gap-1.5 text-xs">
            <input
              type="date"
              value={customStart}
              onChange={(e) => onCustomStartChange(e.target.value)}
              className="border border-line rounded-lg px-2 py-1 text-xs text-fg-2 bg-card"
            />
            <span className="text-fg-muted">to</span>
            <input
              type="date"
              value={customEnd}
              onChange={(e) => onCustomEndChange(e.target.value)}
              className="border border-line rounded-lg px-2 py-1 text-xs text-fg-2 bg-card"
            />
          </div>
        )}

        {/* Row 2: Sales Date/Status + Channels & Brands — keeps Row 1 identical across all tabs */}
        {activeTab === 'sales' && (
          <div className="py-1.5 border-t border-line flex flex-col lg:flex-row lg:items-center lg:justify-between gap-1.5">
            <div className="flex items-center gap-1.5 overflow-x-auto no-scrollbar snap-x -mx-3 px-3 sm:mx-0 sm:px-0">
              <div className="flex items-center gap-1 bg-subtle border border-line rounded-lg px-2 min-h-[32px] shrink-0">
                <Calendar className="w-3.5 h-3.5 text-fg-muted shrink-0" />
                <select
                  value={datePreset}
                  onChange={(e) => onDatePresetChange(e.target.value as DateRangePreset)}
                  aria-label="Date Range"
                  className="bg-transparent text-xs font-semibold text-fg-2 focus:outline-none cursor-pointer"
                >
                  <option value="today">Today</option>
                  <option value="yesterday">Yesterday</option>
                  <option value="7d">7 Days</option>
                  <option value="15d">15 Days</option>
                  <option value="30d">30 Days</option>
                  <option value="all">All Dates</option>
                  <option value="custom">Custom</option>
                </select>
              </div>
              <div className="inline-flex rounded-lg bg-subtle p-0.5 border border-line shrink-0">
                <button
                  type="button"
                  onClick={() => onStatusModeChange('active')}
                  className={`min-h-[26px] px-2 text-[11px] font-semibold rounded-md transition-colors cursor-pointer ${
                    statusMode === 'active'
                      ? 'bg-card text-fg ring-1 ring-line-strong shadow-xs'
                      : 'text-fg-2 hover:text-fg'
                  }`}
                >
                  Active
                </button>
                <button
                  type="button"
                  onClick={() => onStatusModeChange('all')}
                  className={`min-h-[26px] px-2 text-[11px] font-semibold rounded-md transition-colors cursor-pointer ${
                    statusMode === 'all'
                      ? 'bg-card text-fg ring-1 ring-line-strong shadow-xs'
                      : 'text-fg-2 hover:text-fg'
                  }`}
                >
                  All
                </button>
              </div>
              <span className="h-4 w-px bg-subtle shrink-0 mx-0.5" />
              <span className="text-[11px] font-medium text-fg-muted shrink-0">Channels:</span>
              <button
                type="button"
                onClick={() => onSelectChannel('ALL')}
                className={`min-h-[34px] px-3 py-1 rounded-full text-xs font-medium border transition-colors shrink-0 snap-start cursor-pointer ${
                  selectedChannel === 'ALL'
                    ? 'bg-accent-soft text-accent-text border-accent/45'
                    : 'bg-card text-fg-2 border-line hover:bg-subtle'
                }`}
              >
                All ({totalChannelOrders})
              </button>
              {channels.map((ch) => (
                <button
                  key={ch.name}
                  type="button"
                  onClick={() => onSelectChannel(selectedChannel === ch.name ? 'ALL' : ch.name)}
                  className={`min-h-[34px] px-3 py-1 rounded-full text-xs font-medium border transition-colors shrink-0 snap-start cursor-pointer ${
                    selectedChannel === ch.name
                      ? 'bg-accent-soft text-accent-text border-accent/45'
                      : 'bg-card text-fg-2 border-line hover:bg-subtle'
                  }`}
                >
                  {shortChannelLabel(ch.name)} ({ch.count})
                </button>
              ))}
            </div>

            {brands.length > 0 && onSelectBrand && (
              <div className="flex items-center gap-1.5 overflow-x-auto no-scrollbar snap-x -mx-3 px-3 sm:mx-0 sm:px-0">
                <span className="text-[11px] font-medium text-fg-muted shrink-0">Brands:</span>
                <button
                  type="button"
                  onClick={() => onSelectBrand('ALL')}
                  className={`min-h-[34px] px-3 py-1 rounded-full text-xs font-medium border transition-colors shrink-0 snap-start cursor-pointer ${
                    selectedBrand === 'ALL'
                      ? 'bg-info-soft text-info border-info/45'
                      : 'bg-card text-fg-2 border-line hover:bg-subtle'
                  }`}
                >
                  All
                </button>
                {brands.map((b) => (
                  <button
                    key={b}
                    type="button"
                    onClick={() => onSelectBrand(selectedBrand === b ? 'ALL' : b)}
                    className={`min-h-[34px] px-3 py-1 rounded-full text-xs font-medium border transition-colors shrink-0 snap-start cursor-pointer ${
                      selectedBrand === b
                        ? 'bg-info-soft text-info border-info/45'
                        : 'bg-card text-fg-2 border-line hover:bg-subtle'
                    }`}
                  >
                    {b}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
    </header>
    </>
  );
};
