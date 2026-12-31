import React, { useEffect, useState } from 'react';
import {
  CheckCircle2,
  ClipboardPaste,
  Cloud,
  ExternalLink,
  KeyRound,
  Loader2,
  Smartphone,
  X,
  AlertTriangle,
} from 'lucide-react';
import { supabase } from '../lib/supabase';
import type { AdsBudgetLog } from '../types';

export type PortalReloginTarget =
  | 'amazon'
  | 'sellerflex'
  | 'amazon_df'
  | 'firstcry'
  | 'flipkart'
  | 'omsguru';

interface AmazonSessionModalProps {
  open: boolean;
  onClose: () => void;
  activeWaitingLog: AdsBudgetLog | null;
  latestReloginError?: AdsBudgetLog | null;
  initialService?: PortalReloginTarget;
  onSessionUpdated: () => void;
}

type ModalMode = 'cloud' | 'cookie';
type ServiceTarget = PortalReloginTarget;

const GITHUB_RELOGIN_WORKFLOW_URL =
  'https://github.com/adi0718/ehomekart-sales-pulse/actions/workflows/amazon_relogin.yml';

export const AmazonSessionModal: React.FC<AmazonSessionModalProps> = ({
  open,
  onClose,
  activeWaitingLog,
  latestReloginError,
  initialService,
  onSessionUpdated,
}) => {
  const [mode, setMode] = useState<ModalMode>('cloud');
  const [service, setService] = useState<ServiceTarget>(initialService || 'amazon');
  const [rawJson, setRawJson] = useState('');
  const [busy, setBusy] = useState(false);
  const [bootingSince, setBootingSince] = useState<number | null>(null);
  const [elapsedSec, setElapsedSec] = useState(0);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [needsVercelSetup, setNeedsVercelSetup] = useState(false);
  const [reloginLink, setReloginLink] = useState<{
    active: boolean;
    vncUrl: string | null;
    vncPass: string | null;
    expiresAt: string | null;
  } | null>(null);

  useEffect(() => {
    if (open && initialService) {
      setService(initialService);
    }
    if (!open) {
      setRawJson('');
      setNeedsVercelSetup(false);
      setStatusMsg(null);
      setErrorMsg(null);
      setBootingSince(null);
      setElapsedSec(0);
      setReloginLink(null);
    }
  }, [open, initialService]);

  useEffect(() => {
    setRawJson('');
    setNeedsVercelSetup(false);
    setStatusMsg(null);
    setErrorMsg(null);
    setBootingSince(null);
    setElapsedSec(0);
    setReloginLink(null);
  }, [service]);

  const safeVncUrl = (() => {
    if (!reloginLink?.vncUrl) return null;
    try {
      const u = new URL(reloginLink.vncUrl);
      return u.protocol === 'https:' || u.protocol === 'http:' ? u.toString() : null;
    } catch {
      return null;
    }
  })();

  // Auto-stop spinner once owner-only relogin link arrives from private Storage
  useEffect(() => {
    if (reloginLink?.active && reloginLink.vncUrl && bootingSince) {
      setBootingSince(null);
      setStatusMsg('Remote login screen is ready below! Tap Open Remote Login Screen.');
    }
  }, [reloginLink, bootingSince]);

  // Stop spinner immediately if cloud workflow logged an error after we started booting
  useEffect(() => {
    if (latestReloginError && bootingSince) {
      const errMs = new Date(latestReloginError.run_at).getTime();
      if (errMs >= bootingSince - 5000) {
        setBootingSince(null);
        setErrorMsg(latestReloginError.message || 'Could not start remote browser. Please retry or use Cookie Paste.');
      }
    }
  }, [latestReloginError, bootingSince]);

  // Keep latest callback ref so parent re-renders never restart polling loops
  const onSessionUpdatedRef = React.useRef(onSessionUpdated);
  useEffect(() => {
    onSessionUpdatedRef.current = onSessionUpdated;
  }, [onSessionUpdated]);

  // Poll owner-only relogin link ONLY while actively waiting in cloud mode (never in Cookie Paste mode).
  useEffect(() => {
    const isAwaitingCloud = mode === 'cloud' && Boolean(bootingSince || activeWaitingLog);
    if (!open || !isAwaitingCloud) return;
    let cancelled = false;
    let tickCount = 0;
    const pollLink = async () => {
      if (typeof document !== 'undefined' && document.hidden) return;
      tickCount += 1;
      // Refresh lightweight logs at most every 10s (every 4th 2.5s tick)
      if (tickCount % 4 === 1) {
        onSessionUpdatedRef.current();
      }
      if (!supabase) return;
      try {
        const { data: sData } = await supabase.auth.getSession();
        const token = sData.session?.access_token;
        if (!token) return;
        const resp = await fetch('/api/amazon-session', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            Authorization: `Bearer ${token}`,
          },
          body: JSON.stringify({ action: 'get_relogin_link', service }),
        });
        if (!resp.ok || cancelled) return;
        const linkData = await resp.json().catch(() => null);
        if (!cancelled && linkData) {
          setReloginLink(linkData.active && linkData.vncUrl ? linkData : null);
        }
      } catch {
        // ignore transient poll errors
      }
    };
    pollLink();
    const pollId = setInterval(pollLink, 2500);
    return () => {
      cancelled = true;
      clearInterval(pollId);
    };
  }, [open, mode, service, bootingSince, activeWaitingLog]);

  // 1s live timer while waiting for GitHub Actions + cloudflared tunnel to boot (~45-60s)
  useEffect(() => {
    if (!open || !bootingSince) return;
    const tick = setInterval(() => {
      const secs = Math.floor((Date.now() - bootingSince) / 1000);
      setElapsedSec(secs);
      if (secs > 150) {
        setBootingSince(null);
        setErrorMsg('Cloud browser took too long to post link. Tap Start again or use Browser Cookie Paste.');
      }
    }, 1000);
    return () => clearInterval(tick);
  }, [open, bootingSince]);

  if (!open) return null;

  const getAuthToken = async (): Promise<string | null> => {
    if (!supabase) return null;
    const { data } = await supabase.auth.getSession();
    return data.session?.access_token || null;
  };

  const handleStartCloudRelogin = async () => {
    setBusy(true);
    setErrorMsg(null);
    setStatusMsg(null);
    setNeedsVercelSetup(false);
    try {
      const token = await getAuthToken();
      if (!token) {
        setErrorMsg('Please sign in to Sales Pulse first.');
        return;
      }
      const resp = await fetch('/api/amazon-session', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({ action: 'start_cloud_relogin', service }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        if (data.error === 'MISSING_VERCEL_ENV' || data.error === 'MISSING_GITHUB_PAT' || resp.status === 404) {
          setNeedsVercelSetup(true);
        }
        setErrorMsg(data.message || data.error || 'Could not start cloud browser automatically.');
        return;
      }
      setBootingSince(Date.now());
      setElapsedSec(0);
      setStatusMsg('Cloud browser triggered (~15–25s to boot). Auto-checking every 2.5s...');
      onSessionUpdated();
    } catch (err: unknown) {
      setNeedsVercelSetup(true);
      setErrorMsg(err instanceof Error ? err.message : 'Network error calling /api/amazon-session.');
    } finally {
      setBusy(false);
    }
  };

  const handleUploadCookies = async () => {
    if (!rawJson.trim()) {
      setErrorMsg('Paste the Cookie-Editor JSON export first.');
      return;
    }
    setBusy(true);
    setErrorMsg(null);
    setStatusMsg(null);
    setNeedsVercelSetup(false);
    try {
      const token = await getAuthToken();
      if (!token) {
        setErrorMsg('Please sign in to Sales Pulse first.');
        return;
      }
      const resp = await fetch('/api/amazon-session', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({ action: 'upload_cookies', service, rawJson }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        if (data.error === 'MISSING_VERCEL_ENV' || resp.status === 404) {
          setNeedsVercelSetup(true);
        }
        setErrorMsg(data.message || data.error || 'Failed to save session cookies.');
        return;
      }
      setStatusMsg(data.message || 'Amazon session saved to cloud!');
      setRawJson('');
      onSessionUpdated();
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : 'Network error saving cookies.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 bg-slate-900/60 backdrop-blur-xs flex items-end sm:items-center justify-center p-0 sm:p-4"
      onClick={onClose}
    >
      <div
        className="w-full sm:max-w-lg bg-card rounded-t-2xl sm:rounded-2xl border border-line shadow-xl overflow-hidden max-h-[90vh] flex flex-col"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-4 py-3 border-b border-line flex items-center justify-between">
          <div className="flex items-center gap-2">
            <span className="h-8 w-8 rounded-lg bg-accent-soft text-accent-text flex items-center justify-center">
              <Smartphone className="w-4 h-4" />
            </span>
            <div>
              <h3 className="text-sm font-bold text-fg">Remote Re-Login (Phone &amp; Web)</h3>
              <p className="text-[11px] text-fg-muted">
                Save or refresh credentials for all channels (separate DF &amp; FirstCry logins)
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="p-1.5 rounded-lg text-fg-muted hover:text-fg-2 hover:bg-subtle cursor-pointer"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="px-4 pt-3 space-y-2">
          <div className="grid grid-cols-3 gap-1.5 bg-subtle p-1 rounded-xl text-[11px] font-semibold">
            <button
              type="button"
              onClick={() => setService('amazon')}
              className={`py-1.5 px-2 rounded-lg cursor-pointer transition-colors ${
                service === 'amazon' ? 'bg-accent text-on-accent shadow-2xs' : 'text-fg-2'
              }`}
            >
              Amazon Ads/SC
            </button>
            <button
              type="button"
              onClick={() => setService('sellerflex')}
              className={`py-1.5 px-2 rounded-lg cursor-pointer transition-colors ${
                service === 'sellerflex' ? 'bg-accent text-on-accent shadow-2xs' : 'text-fg-2'
              }`}
            >
              Seller Flex
            </button>
            <button
              type="button"
              onClick={() => setService('amazon_df')}
              className={`py-1.5 px-2 rounded-lg cursor-pointer transition-colors ${
                service === 'amazon_df' ? 'bg-accent text-on-accent shadow-2xs' : 'text-fg-2'
              }`}
            >
              Amazon DF
            </button>
            <button
              type="button"
              onClick={() => setService('firstcry')}
              className={`py-1.5 px-2 rounded-lg cursor-pointer transition-colors ${
                service === 'firstcry' ? 'bg-pink-600 text-white shadow-2xs' : 'text-fg-2'
              }`}
            >
              FirstCry
            </button>
            <button
              type="button"
              onClick={() => setService('flipkart')}
              className={`py-1.5 px-2 rounded-lg cursor-pointer transition-colors ${
                service === 'flipkart' ? 'bg-warning text-on-accent shadow-2xs' : 'text-fg-2'
              }`}
            >
              Flipkart
            </button>
            <button
              type="button"
              onClick={() => setService('omsguru')}
              className={`py-1.5 px-2 rounded-lg cursor-pointer transition-colors ${
                service === 'omsguru' ? 'bg-accent text-on-accent shadow-2xs' : 'text-fg-2'
              }`}
            >
              OMSGuru
            </button>
          </div>

          <div className="grid grid-cols-2 gap-1.5 bg-subtle p-1 rounded-xl text-xs font-semibold">
            <button
              type="button"
              onClick={() => {
                setMode('cloud');
                setErrorMsg(null);
                setStatusMsg(null);
              }}
              className={`py-2 px-2 rounded-lg flex items-center justify-center gap-1.5 cursor-pointer transition-colors ${
                mode === 'cloud' ? 'bg-card text-fg shadow-2xs' : 'text-fg-2'
              }`}
            >
              <Cloud className="w-3.5 h-3.5 text-accent-text" />
              Cloud Browser (Phone / Web)
            </button>
            <button
              type="button"
              onClick={() => {
                setMode('cookie');
                setErrorMsg(null);
                setStatusMsg(null);
              }}
              className={`py-2 px-2 rounded-lg flex items-center justify-center gap-1.5 cursor-pointer transition-colors ${
                mode === 'cookie' ? 'bg-card text-fg shadow-2xs' : 'text-fg-2'
              }`}
            >
              <ClipboardPaste className="w-3.5 h-3.5 text-accent-text" />
              Cookie Paste (Instant &lt;5s)
            </button>
          </div>
        </div>

        <div className="p-4 space-y-3 overflow-y-auto text-xs">
          {reloginLink?.active && reloginLink.vncUrl ? (
            <div className="rounded-xl border border-success/45 bg-success-soft p-3 space-y-2">
              <div className="flex items-center justify-between gap-2">
                <span className="font-bold text-success flex items-center gap-1.5">
                  <KeyRound className="w-4 h-4 text-success" />
                  Remote Login Screen Ready!
                </span>
                <span className="text-[11px] font-semibold px-2 py-0.5 rounded-full bg-emerald-200/80 text-success">
                  4-min window
                </span>
              </div>
              <p className="text-[11px] text-success">
                Owner-only private session ready
                {reloginLink.vncPass ? ` · Code: ${reloginLink.vncPass}` : ''}.
              </p>
              {safeVncUrl ? (
                <a
                  href={safeVncUrl}
                  target="_blank"
                  rel="noreferrer"
                  className="w-full py-2.5 px-3 rounded-lg bg-success hover:bg-success/90 text-on-accent font-bold flex items-center justify-center gap-2 shadow-xs"
                >
                  <ExternalLink className="w-4 h-4" />
                  Open Remote Login Screen (Phone / Web)
                </a>
              ) : (
                <p className="text-[11px] text-danger">Invalid remote login URL received.</p>
              )}
            </div>
          ) : activeWaitingLog ? (
            <div className="rounded-xl border border-success/35 bg-success-soft px-3 py-2 text-[11px] text-success">
              Cloud login browser is starting — fetching your owner-only link...
            </div>
          ) : null}

          {mode === 'cloud' ? (
            <div className="space-y-3">
              <div className="rounded-xl border border-line bg-subtle p-3 space-y-1.5 text-fg-2">
                <div className="font-semibold text-fg">
                  Zero-Extension Method (Works on Phone &amp; Desktop Web)
                </div>
                <ol className="list-decimal list-inside space-y-1 text-[11px] text-fg-2">
                  <li>Tap <strong>Start 4-Min Cloud Login</strong> below (boots cached Chrome in ~15–25s).</li>
                  <li>A green <strong>Open Remote Login Screen</strong> button pops up automatically.</li>
                  <li>Sign in with your {service === 'omsguru' ? 'OMSGuru' : service === 'sellerflex' ? 'Seller Flex (QNMP)' : 'Amazon'} credentials (click page &amp; type on Web, or use top bar on Phone) — cookies auto-save!</li>
                </ol>
              </div>

              <button
                type="button"
                disabled={busy || Boolean(bootingSince)}
                onClick={handleStartCloudRelogin}
                className="w-full py-2.5 px-4 rounded-xl bg-accent hover:bg-accent/90 disabled:opacity-60 text-on-accent font-bold flex items-center justify-center gap-2 cursor-pointer"
              >
                {busy || bootingSince ? (
                  <Loader2 className="w-4 h-4 animate-spin" />
                ) : (
                  <Cloud className="w-4 h-4" />
                )}
                {busy
                  ? 'Starting Cloud Browser...'
                  : bootingSince
                  ? `Booting Cloud Browser (${elapsedSec}s / ~20s)...`
                  : 'Start 4-Min Cloud Login'}
              </button>

              {needsVercelSetup && (
                <div className="rounded-xl border border-warning/35 bg-warning-soft p-3 space-y-2 text-[11px] text-warning">
                  <div className="font-semibold">
                    Quick Mobile Fallback (Zero Vercel Config Needed):
                  </div>
                  <p>
                    Open the workflow below on your phone and tap <strong>Run workflow</strong>. Once started, return here — the login button will pop up automatically!
                  </p>
                  <a
                    href={GITHUB_RELOGIN_WORKFLOW_URL}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-warning text-on-accent font-semibold"
                  >
                    <ExternalLink className="w-3.5 h-3.5" />
                    Open GitHub Phone Re-Login Workflow
                  </a>
                </div>
              )}
            </div>
          ) : (
            <div className="space-y-3">
              <div className="rounded-xl border border-line bg-subtle p-3 space-y-1.5 text-fg-2">
                <div className="font-semibold text-fg">
                  Instant Browser Paste (Zero Cloud Wait — Desktop Web &amp; Mobile)
                </div>
                <ol className="list-decimal list-inside space-y-1 text-[11px] text-fg-2">
                  <li>
                    Use <strong>Chrome / Edge Desktop</strong> or <strong>Mises / Orion Mobile</strong> with the free <strong>Cookie-Editor</strong> extension.
                  </li>
                  <li>
                    Sign in to <strong>{service === 'omsguru' ? 'client.omsguru.com' : service === 'sellerflex' ? 'sellerflex.amazon.in' : 'advertising.amazon.in'}</strong> inside that browser.
                  </li>
                  <li>
                    Tap <strong>Cookie-Editor → Export → Export as JSON</strong>, paste below &amp; hit Save.
                  </li>
                </ol>
              </div>

              <textarea
                rows={4}
                value={rawJson}
                onChange={(e) => setRawJson(e.target.value)}
                placeholder={
                  service === 'omsguru'
                    ? 'Paste Cookie-Editor JSON from client.omsguru.com'
                    : 'Paste Cookie-Editor JSON here: [{"name":"at-acbin",...}]'
                }
                className="w-full rounded-xl border border-line-strong px-3 py-2 text-[11px] font-mono text-fg focus:outline-none focus:ring-2 focus:ring-orange-400"
              />

              <button
                type="button"
                disabled={busy}
                onClick={handleUploadCookies}
                className="w-full py-2.5 px-4 rounded-xl bg-accent hover:bg-orange-700 disabled:opacity-60 text-on-accent font-bold flex items-center justify-center gap-2 cursor-pointer"
              >
                {busy ? <Loader2 className="w-4 h-4 animate-spin" /> : <KeyRound className="w-4 h-4" />}
                {busy ? 'Saving Cookies...' : 'Save Session & Trigger Bots'}
              </button>
            </div>
          )}

          {statusMsg && (
            <div className="rounded-xl border border-success/35 bg-success-soft px-3 py-2 text-[11px] text-success flex items-start gap-2">
              <CheckCircle2 className="w-4 h-4 text-success shrink-0 mt-0.5" />
              <span>{statusMsg}</span>
            </div>
          )}

          {errorMsg && (
            <div className="rounded-xl border border-danger/35 bg-danger-soft px-3 py-2 text-[11px] text-danger flex items-start gap-2">
              <AlertTriangle className="w-4 h-4 text-danger shrink-0 mt-0.5" />
              <span>{errorMsg}</span>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
