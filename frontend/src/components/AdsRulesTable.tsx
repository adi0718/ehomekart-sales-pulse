import React, { useCallback, useEffect, useState } from 'react';
import type { Session } from '@supabase/supabase-js';
import { Loader2, Plus, Save, SlidersHorizontal, Trash2 } from 'lucide-react';

export interface AdsBoostRule {
  from: string;
  to: string;
  pct: number;
  label: string;
  enabled: boolean;
}

export interface AdsBotConfig {
  reset_budget: number;
  reset_window_start: string;
  reset_window_end: string;
  portfolio_inc: number;
  portfolio_interval_hrs: number;
  cooldown_min: number;
  boost_rules: AdsBoostRule[];
  updated_at?: string;
  updated_by?: string;
}

interface AdsRulesTableProps {
  session: Session | null;
  isOwner: boolean;
  onConfigChange?: (cfg: AdsBotConfig) => void;
}

const DEFAULT_CFG: AdsBotConfig = {
  reset_budget: 100,
  reset_window_start: '00:00',
  reset_window_end: '00:45',
  portfolio_inc: 300,
  portfolio_interval_hrs: 2,
  cooldown_min: 25,
  boost_rules: [
    { from: '00:45', to: '14:00', pct: 10, label: 'Pre-2PM Boost', enabled: true },
    { from: '14:00', to: '23:59', pct: 6, label: 'Post-2PM Boost', enabled: true },
  ],
};

export const AdsRulesTable: React.FC<AdsRulesTableProps> = ({ session, isOwner, onConfigChange }) => {
  const [open, setOpen] = useState(false);
  const [cfg, setCfg] = useState<AdsBotConfig>(DEFAULT_CFG);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);

  const load = useCallback(async () => {
    if (!session?.access_token) return;
    setLoading(true);
    try {
      const resp = await fetch('/api/order-actions?ads_config=1', {
        headers: { Authorization: `Bearer ${session.access_token}` },
        cache: 'no-store',
      });
      if (!resp.ok) return;
      const data = await resp.json();
      if (data?.adsConfig) {
        const merged = { ...DEFAULT_CFG, ...data.adsConfig };
        setCfg(merged);
        onConfigChange?.(merged);
      }
    } catch {
      // ignore transient error
    } finally {
      setLoading(false);
    }
  }, [session?.access_token, onConfigChange]);

  useEffect(() => {
    load();
  }, [load]);

  const handleSave = async () => {
    if (!session?.access_token || !isOwner) return;
    setSaving(true);
    setMsg(null);
    try {
      const resp = await fetch('/api/order-actions', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${session.access_token}`,
        },
        body: JSON.stringify({ action: 'save_ads_config', ads_config: cfg }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || !data?.ok) {
        setMsg({ kind: 'err', text: data?.error || 'Failed to save Ads Bot rules.' });
        return;
      }
      if (data.adsConfig) {
        setCfg(data.adsConfig);
        onConfigChange?.(data.adsConfig);
      }
      setMsg({ kind: 'ok', text: 'Saved! Takes effect on the next Ads Bot run.' });
    } catch (err) {
      setMsg({ kind: 'err', text: err instanceof Error ? err.message : 'Save failed' });
    } finally {
      setSaving(false);
    }
  };

  const updateRule = (idx: number, patch: Partial<AdsBoostRule>) => {
    setCfg((prev) => ({
      ...prev,
      boost_rules: prev.boost_rules.map((r, i) => (i === idx ? { ...r, ...patch } : r)),
    }));
  };

  return (
    <section className="bg-white rounded-xl border border-slate-200 shadow-2xs overflow-hidden">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="w-full px-4 py-3 flex items-center justify-between text-left hover:bg-slate-50 transition-colors cursor-pointer"
      >
        <div className="flex items-center gap-2">
          <SlidersHorizontal className="w-4 h-4 text-amber-600" />
          <span className="text-sm font-semibold text-slate-900">Editable Ads Bot Rules</span>
          <span className="text-[11px] text-slate-500 font-mono-num">
            Reset ₹{cfg.reset_budget} · Portfolio +₹{cfg.portfolio_inc}/{cfg.portfolio_interval_hrs}h · Cooldown {cfg.cooldown_min}m
          </span>
        </div>
        <span className="text-xs font-medium text-slate-500">{open ? 'Hide' : 'Edit'}</span>
      </button>

      {open && (
        <div className="px-4 pb-4 pt-2 border-t border-slate-100 space-y-3 text-xs">
          {loading && (
            <div className="flex items-center gap-1.5 text-slate-500">
              <Loader2 className="w-3.5 h-3.5 animate-spin" /> Loading rules…
            </div>
          )}

          {msg && (
            <div
              className={`px-3 py-1.5 rounded-lg border ${
                msg.kind === 'ok'
                  ? 'bg-emerald-50 border-emerald-200 text-emerald-800'
                  : 'bg-rose-50 border-rose-200 text-rose-800'
              }`}
            >
              {msg.text}
            </div>
          )}

          {/* Core numeric parameters */}
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2.5">
            <label className="space-y-1">
              <span className="text-[11px] font-medium text-slate-600">Reset Budget (₹)</span>
              <input
                type="number"
                disabled={!isOwner}
                value={cfg.reset_budget}
                onChange={(e) => setCfg({ ...cfg, reset_budget: Number(e.target.value) || 100 })}
                className="w-full rounded-lg border border-slate-200 bg-white px-2 py-1 text-slate-900 font-mono-num disabled:opacity-60"
              />
            </label>
            <label className="space-y-1">
              <span className="text-[11px] font-medium text-slate-600">Reset From (IST)</span>
              <input
                type="time"
                disabled={!isOwner}
                value={cfg.reset_window_start}
                onChange={(e) => setCfg({ ...cfg, reset_window_start: e.target.value })}
                className="w-full rounded-lg border border-slate-200 bg-white px-2 py-1 text-slate-900 font-mono-num disabled:opacity-60"
              />
            </label>
            <label className="space-y-1">
              <span className="text-[11px] font-medium text-slate-600">Reset Until (IST)</span>
              <input
                type="time"
                disabled={!isOwner}
                value={cfg.reset_window_end}
                onChange={(e) => setCfg({ ...cfg, reset_window_end: e.target.value })}
                className="w-full rounded-lg border border-slate-200 bg-white px-2 py-1 text-slate-900 font-mono-num disabled:opacity-60"
              />
            </label>
            <label className="space-y-1">
              <span className="text-[11px] font-medium text-slate-600">Portfolio Inc (₹)</span>
              <input
                type="number"
                disabled={!isOwner}
                value={cfg.portfolio_inc}
                onChange={(e) => setCfg({ ...cfg, portfolio_inc: Number(e.target.value) || 300 })}
                className="w-full rounded-lg border border-slate-200 bg-white px-2 py-1 text-slate-900 font-mono-num disabled:opacity-60"
              />
            </label>
            <label className="space-y-1">
              <span className="text-[11px] font-medium text-slate-600">Portfolio Every (h)</span>
              <input
                type="number"
                step="0.5"
                disabled={!isOwner}
                value={cfg.portfolio_interval_hrs}
                onChange={(e) =>
                  setCfg({ ...cfg, portfolio_interval_hrs: Number(e.target.value) || 2 })
                }
                className="w-full rounded-lg border border-slate-200 bg-white px-2 py-1 text-slate-900 font-mono-num disabled:opacity-60"
              />
            </label>
            <label className="space-y-1">
              <span className="text-[11px] font-medium text-slate-600">Cooldown (min)</span>
              <input
                type="number"
                disabled={!isOwner}
                value={cfg.cooldown_min}
                onChange={(e) => setCfg({ ...cfg, cooldown_min: Math.max(0, Number(e.target.value) || 0) })}
                className="w-full rounded-lg border border-slate-200 bg-white px-2 py-1 text-slate-900 font-mono-num disabled:opacity-60"
              />
            </label>
          </div>

          {/* Time-band Boost % table */}
          <div className="border border-slate-200 rounded-lg overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-50 text-slate-600 text-[11px]">
                <tr>
                  <th className="px-2.5 py-2">On</th>
                  <th className="px-2.5 py-2">Rule Label</th>
                  <th className="px-2.5 py-2">From (IST)</th>
                  <th className="px-2.5 py-2">To (IST)</th>
                  <th className="px-2.5 py-2">Boost (%)</th>
                  <th className="px-2.5 py-2 text-right">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {cfg.boost_rules.map((rule, idx) => (
                  <tr key={idx}>
                    <td className="px-2.5 py-1.5">
                      <input
                        type="checkbox"
                        disabled={!isOwner}
                        checked={rule.enabled}
                        onChange={(e) => updateRule(idx, { enabled: e.target.checked })}
                        className="rounded border-slate-300"
                      />
                    </td>
                    <td className="px-2.5 py-1.5">
                      <input
                        type="text"
                        disabled={!isOwner}
                        value={rule.label}
                        onChange={(e) => updateRule(idx, { label: e.target.value })}
                        className="w-full min-w-[120px] rounded border border-slate-200 bg-white px-2 py-1 text-slate-900 disabled:opacity-60"
                      />
                    </td>
                    <td className="px-2.5 py-1.5">
                      <input
                        type="time"
                        disabled={!isOwner}
                        value={rule.from}
                        onChange={(e) => updateRule(idx, { from: e.target.value })}
                        className="rounded border border-slate-200 bg-white px-1.5 py-1 text-slate-900 font-mono-num disabled:opacity-60"
                      />
                    </td>
                    <td className="px-2.5 py-1.5">
                      <input
                        type="time"
                        disabled={!isOwner}
                        value={rule.to}
                        onChange={(e) => updateRule(idx, { to: e.target.value })}
                        className="rounded border border-slate-200 bg-white px-1.5 py-1 text-slate-900 font-mono-num disabled:opacity-60"
                      />
                    </td>
                    <td className="px-2.5 py-1.5">
                      <input
                        type="number"
                        step="0.5"
                        disabled={!isOwner}
                        value={rule.pct}
                        onChange={(e) => updateRule(idx, { pct: Number(e.target.value) || 1 })}
                        className="w-20 rounded border border-slate-200 bg-white px-2 py-1 text-slate-900 font-mono-num disabled:opacity-60"
                      />
                    </td>
                    <td className="px-2.5 py-1.5 text-right">
                      {isOwner && cfg.boost_rules.length > 1 && (
                        <button
                          type="button"
                          onClick={() =>
                            setCfg((prev) => ({
                              ...prev,
                              boost_rules: prev.boost_rules.filter((_, i) => i !== idx),
                            }))
                          }
                          className="p-1 text-rose-600 hover:bg-rose-50 rounded cursor-pointer"
                          title="Delete rule"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {isOwner && (
            <div className="flex flex-wrap items-center justify-between gap-2">
              <button
                type="button"
                onClick={() =>
                  setCfg((prev) => ({
                    ...prev,
                    boost_rules: [
                      ...prev.boost_rules,
                      { from: '16:00', to: '23:59', pct: 4, label: 'Evening Boost', enabled: true },
                    ],
                  }))
                }
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-slate-200 text-slate-700 hover:bg-slate-50 cursor-pointer"
              >
                <Plus className="w-3.5 h-3.5" /> Add Time Band
              </button>

              <button
                type="button"
                disabled={saving}
                onClick={handleSave}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-slate-900 text-white font-semibold hover:bg-slate-800 disabled:opacity-50 cursor-pointer"
              >
                {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Save className="w-3.5 h-3.5" />}
                Save Rules
              </button>
            </div>
          )}
        </div>
      )}
    </section>
  );
};
