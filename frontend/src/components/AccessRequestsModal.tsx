import React, { useState } from 'react';
import { Check, Loader2, Shield, Trash2, UserPlus, X } from 'lucide-react';
import { supabase } from '../lib/supabase';

export interface AccessRequestEntry {
  name: string;
  email: string;
  note?: string;
  status: 'pending' | 'approved' | 'rejected';
  requestedAt: string;
}

interface AccessRequestsModalProps {
  open: boolean;
  onClose: () => void;
  requests: AccessRequestEntry[];
  allowedEmails: string[];
  onRefresh: () => void;
}

export const AccessRequestsModal: React.FC<AccessRequestsModalProps> = ({
  open,
  onClose,
  requests,
  allowedEmails,
  onRefresh,
}) => {
  const [busyEmail, setBusyEmail] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);

  if (!open) return null;

  const handleDecision = async (email: string, decision: 'approve' | 'reject' | 'revoke') => {
    if (!supabase) return;
    setBusyEmail(email);
    setMsg(null);
    try {
      const { data } = await supabase.auth.getSession();
      const token = data.session?.access_token;
      if (!token) return;
      const resp = await fetch('/api/access-request', {
        method: 'PATCH',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({ email, decision }),
      });
      const resData = await resp.json().catch(() => ({}));
      setMsg(resData.message || resData.error || 'Updated.');
      onRefresh();
    } finally {
      setBusyEmail(null);
    }
  };

  const pending = requests.filter((r) => r.status === 'pending');

  return (
    <div
      className="fixed inset-0 z-50 bg-slate-900/60 backdrop-blur-xs flex items-end sm:items-center justify-center p-0 sm:p-4"
      onClick={onClose}
    >
      <div
        className="w-full sm:max-w-md bg-white rounded-t-2xl sm:rounded-2xl border border-slate-200 shadow-xl overflow-hidden max-h-[85vh] flex flex-col"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-4 py-3 border-b border-slate-100 flex items-center justify-between">
          <div className="flex items-center gap-2">
            <span className="h-8 w-8 rounded-lg bg-blue-50 text-blue-600 flex items-center justify-center">
              <Shield className="w-4 h-4" />
            </span>
            <div>
              <h3 className="text-sm font-bold text-slate-900">Access &amp; Invites</h3>
              <p className="text-[11px] text-slate-500">Only approved emails can view Sales Pulse</p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="p-1.5 rounded-lg text-slate-400 hover:text-slate-700 hover:bg-slate-100 cursor-pointer"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-4 space-y-4 overflow-y-auto text-xs">
          <div>
            <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-500 mb-2">
              Pending Invite Requests ({pending.length})
            </div>
            {pending.length === 0 ? (
              <div className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2.5 text-slate-500">
                No pending access requests right now.
              </div>
            ) : (
              <div className="space-y-2">
                {pending.map((req) => (
                  <div
                    key={req.email}
                    className="rounded-xl border border-amber-200 bg-amber-50/60 p-3 flex items-center justify-between gap-2"
                  >
                    <div className="min-w-0">
                      <div className="font-bold text-slate-900 truncate">{req.name}</div>
                      <div className="font-mono text-[11px] text-slate-700 truncate">{req.email}</div>
                      {req.note && <div className="text-[11px] text-slate-500 truncate">{req.note}</div>}
                    </div>
                    <div className="flex items-center gap-1.5 shrink-0">
                      <button
                        type="button"
                        disabled={busyEmail === req.email}
                        onClick={() => handleDecision(req.email, 'approve')}
                        className="px-2.5 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white font-semibold flex items-center gap-1 cursor-pointer"
                      >
                        {busyEmail === req.email ? (
                          <Loader2 className="w-3 h-3 animate-spin" />
                        ) : (
                          <UserPlus className="w-3 h-3" />
                        )}
                        Approve
                      </button>
                      <button
                        type="button"
                        disabled={busyEmail === req.email}
                        onClick={() => handleDecision(req.email, 'reject')}
                        className="p-1.5 rounded-lg border border-rose-200 text-rose-600 hover:bg-rose-50 cursor-pointer"
                        title="Decline"
                      >
                        <X className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div>
            <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-500 mb-2">
              Approved Emails ({allowedEmails.length})
            </div>
            <div className="divide-y divide-slate-100 rounded-xl border border-slate-200">
              {allowedEmails.map((em) => (
                <div key={em} className="px-3 py-2 flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 min-w-0">
                    <Check className="w-3.5 h-3.5 text-emerald-600 shrink-0" />
                    <span className="font-mono text-[11px] text-slate-800 truncate">{em}</span>
                  </div>
                  {em === 'adi0723@gmail.com' ? (
                    <span className="text-[10px] font-bold px-2 py-0.5 rounded-full bg-blue-50 text-blue-700">
                      Owner
                    </span>
                  ) : (
                    <button
                      type="button"
                      disabled={busyEmail === em}
                      onClick={() => handleDecision(em, 'revoke')}
                      className="p-1 rounded text-rose-600 hover:bg-rose-50 cursor-pointer"
                      title="Revoke access"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  )}
                </div>
              ))}
            </div>
          </div>

          {msg && (
            <div className="rounded-lg border border-blue-200 bg-blue-50 px-3 py-2 text-[11px] text-blue-800">
              {msg}
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
