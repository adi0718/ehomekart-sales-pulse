import React, { useState } from 'react';
import { Lock, Mail, Sparkles, ArrowRight, Database, ShieldCheck, User } from 'lucide-react';
import { supabase } from '../lib/supabase';

interface AuthGateProps {
  onEnterDemoMode: () => void;
  externalError?: string | null;
}

export const AuthGate: React.FC<AuthGateProps> = ({ onEnterDemoMode, externalError = null }) => {
  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [note, setNote] = useState('');
  const [requestMode, setRequestMode] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(externalError);
  const [message, setMessage] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setLoading(true);
    setError(null);
    setMessage(null);

    try {
      if (requestMode) {
        const resp = await fetch('/api/access-request', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name, email, note }),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) {
          throw new Error(data.error || 'Could not submit access request');
        }
        setMessage(
          data.message ||
            'Access request sent to adi0723@gmail.com. Once approved, check your inbox for an invite link.'
        );
        setName('');
        setNote('');
      } else {
        if (!supabase) return;
        const { error: err } = await supabase.auth.signInWithPassword({ email, password });
        if (err) throw err;
      }
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Authentication failed');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="min-h-screen bg-[#F8FAFC] flex items-center justify-center p-4">
      <div className="w-full max-w-md bg-card rounded-2xl border border-line shadow-sm p-8">
        <div className="flex items-center justify-between gap-3 mb-6">
          <div className="flex items-center gap-3">
            <img src="/ehomekart-logo.png" alt="eHomeKart" className="h-9 w-auto object-contain" />
            <div>
              <h1 className="text-lg font-bold text-fg leading-tight">eHomeKart Sales Pulse</h1>
              <p className="text-xs text-fg-muted">Invite-Only Operations Portal</p>
            </div>
          </div>
          <span className="inline-flex items-center gap-1 px-2 py-1 rounded-full bg-success-soft text-success text-[11px] font-semibold">
            <ShieldCheck className="w-3 h-3" />
            Protected
          </span>
        </div>

        <form onSubmit={handleSubmit} className="space-y-4">
          {requestMode && (
            <div>
              <label className="block text-xs font-medium text-fg-2 mb-1.5">Full Name</label>
              <div className="relative">
                <User className="w-4 h-4 text-fg-muted absolute left-3 top-1/2 -translate-y-1/2" />
                <input
                  type="text"
                  required
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="Your name"
                  className="w-full pl-9 pr-3 py-2 text-sm border border-line rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-accent"
                />
              </div>
            </div>
          )}

          <div>
            <label className="block text-xs font-medium text-fg-2 mb-1.5">Email Address</label>
            <div className="relative">
              <Mail className="w-4 h-4 text-fg-muted absolute left-3 top-1/2 -translate-y-1/2" />
              <input
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="you@domain.com"
                className="w-full pl-9 pr-3 py-2 text-sm border border-line rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-accent"
              />
            </div>
          </div>

          {!requestMode ? (
            <div>
              <label className="block text-xs font-medium text-fg-2 mb-1.5">Password</label>
              <div className="relative">
                <Lock className="w-4 h-4 text-fg-muted absolute left-3 top-1/2 -translate-y-1/2" />
                <input
                  type="password"
                  required
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="••••••••"
                  className="w-full pl-9 pr-3 py-2 text-sm border border-line rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-accent"
                />
              </div>
            </div>
          ) : (
            <div>
              <label className="block text-xs font-medium text-fg-2 mb-1.5">
                Reason / Role (Optional)
              </label>
              <input
                type="text"
                value={note}
                onChange={(e) => setNote(e.target.value)}
                placeholder="e.g., Warehouse Ops / Accounts"
                className="w-full px-3 py-2 text-sm border border-line rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-accent"
              />
            </div>
          )}

          {(error || externalError) && !message && (
            <div className="text-xs text-danger bg-danger-soft border border-danger/35 rounded-lg px-3 py-2">
              {error || externalError}
            </div>
          )}
          {message && (
            <div className="text-xs text-success bg-success-soft border border-success/35 rounded-lg px-3 py-2">
              {message}
            </div>
          )}

          <button
            type="submit"
            disabled={loading}
            className="w-full py-2.5 px-4 bg-accent hover:bg-accent/90 disabled:opacity-60 text-on-accent text-sm font-medium rounded-lg flex items-center justify-center gap-2 transition-colors cursor-pointer"
          >
            {loading
              ? requestMode
                ? 'Sending Request...'
                : 'Signing in...'
              : requestMode
              ? 'Request Invite from Admin'
              : 'Sign In to Dashboard'}
            <ArrowRight className="w-4 h-4" />
          </button>
        </form>

        <div className="mt-4 text-center">
          <button
            type="button"
            onClick={() => {
              setRequestMode(!requestMode);
              setError(null);
              setMessage(null);
            }}
            className="text-xs text-fg-muted hover:text-blue-600 transition-colors cursor-pointer"
          >
            {requestMode
              ? 'Already approved? Back to Sign in'
              : 'Need access? Ask adi0723@gmail.com for an invite'}
          </button>
        </div>

        <div className="mt-6 pt-5 border-t border-line">
          <button
            type="button"
            onClick={onEnterDemoMode}
            className="w-full py-2 px-3 bg-subtle hover:bg-subtle border border-line text-fg-2 text-xs font-medium rounded-lg flex items-center justify-center gap-2 transition-colors cursor-pointer"
          >
            <Sparkles className="w-3.5 h-3.5 text-accent-text" />
            <span>Preview in Local CSV / Demo Mode</span>
            <Database className="w-3.5 h-3.5 text-fg-muted" />
          </button>
        </div>
      </div>
    </div>
  );
};
