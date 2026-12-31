import crypto from 'node:crypto';
import {
  ACCESS_REQUESTS_OBJECT,
  ALLOWED_EMAILS_OBJECT,
  FULL_OPS_EMAILS,
  OWNER_EMAIL,
  getAllowedEmails,
  getSupabaseEnv,
  readBucketJson,
  verifySupabaseJwt,
  writeBucketJson,
} from './_auth.js';

function escHtml(val) {
  return String(val ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function signApprovalToken(email, secret) {
  const exp = Date.now() + 24 * 3600 * 1000;
  const nonce = crypto.randomBytes(12).toString('hex');
  const payload = Buffer.from(JSON.stringify({ email, exp, nonce })).toString('base64url');
  const sig = crypto.createHmac('sha256', secret).update(payload).digest('base64url');
  return `${payload}.${sig}`;
}

function verifyApprovalToken(token, secret) {
  const parts = String(token || '').split('.');
  if (parts.length !== 2) return null;
  const [payload, sig] = parts;
  const expected = crypto.createHmac('sha256', secret).update(payload).digest('base64url');
  if (sig.length !== expected.length || !crypto.timingSafeEqual(Buffer.from(sig), Buffer.from(expected))) {
    return null;
  }
  const parsed = JSON.parse(Buffer.from(payload, 'base64url').toString('utf8'));
  if (!parsed?.email || !parsed?.exp || Date.now() > parsed.exp) return null;
  return String(parsed.email).trim().toLowerCase();
}

async function syncAllowedUserDb(supabaseUrl, serviceKey, email, allow) {
  try {
    const norm = String(email || '').trim().toLowerCase();
    if (!norm) return;
    if (allow) {
      await fetch(`${supabaseUrl}/rest/v1/allowed_users`, {
        method: 'POST',
        headers: {
          apikey: serviceKey,
          Authorization: `Bearer ${serviceKey}`,
          'Content-Type': 'application/json',
          Prefer: 'resolution=merge-duplicates',
        },
        body: JSON.stringify({ email: norm, role: norm === OWNER_EMAIL ? 'owner' : 'member' }),
      });
    } else {
      await fetch(`${supabaseUrl}/rest/v1/allowed_users?email=eq.${encodeURIComponent(norm)}`, {
        method: 'DELETE',
        headers: {
          apikey: serviceKey,
          Authorization: `Bearer ${serviceKey}`,
        },
      });
    }
  } catch {
    // Table may not be migrated yet; bucket allowlist still applies
  }
}

async function approveAndInviteEmail(supabaseUrl, serviceKey, targetEmail) {
  const norm = String(targetEmail || '').trim().toLowerCase();
  const allowed = await getAllowedEmails(supabaseUrl, serviceKey);
  if (!allowed.includes(norm)) {
    allowed.push(norm);
    await writeBucketJson(supabaseUrl, serviceKey, ALLOWED_EMAILS_OBJECT, {
      emails: allowed,
      updatedAt: new Date().toISOString(),
    });
  }
  await syncAllowedUserDb(supabaseUrl, serviceKey, norm, true);

  // Send official Supabase Admin invite email so user sets their password
  let invited = false;
  let inviteNote = '';
  const invResp = await fetch(`${supabaseUrl}/auth/v1/invite`, {
    method: 'POST',
    headers: {
      apikey: serviceKey,
      Authorization: `Bearer ${serviceKey}`,
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({
      email: norm,
      redirect_to: 'https://ehomekart-sales-pulse.vercel.app/',
    }),
  });
  if (invResp.ok) {
    invited = true;
    inviteNote = `Invite email sent to ${norm}.`;
  } else {
    const errTxt = await invResp.text();
    inviteNote = `Allowlisted ${norm} (Supabase invite note: ${errTxt.slice(0, 140)}).`;
  }

  const reqData = await readBucketJson(supabaseUrl, serviceKey, ACCESS_REQUESTS_OBJECT, { requests: [] });
  const list = Array.isArray(reqData?.requests) ? reqData.requests : [];
  const updated = list.map((r) =>
    String(r.email || '').toLowerCase() === norm
      ? { ...r, status: 'approved', reviewedAt: new Date().toISOString() }
      : r
  );
  await writeBucketJson(supabaseUrl, serviceKey, ACCESS_REQUESTS_OBJECT, { requests: updated });
  return { invited, inviteNote };
}

async function sendOwnerNotificationEmail({ name, email, note, approveUrl }) {
  const resendKey = (process.env.RESEND_API_KEY || '').trim();
  if (!resendKey) return false;
  const resp = await fetch('https://api.resend.com/emails', {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${resendKey}`,
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({
      from: 'Sales Pulse Security <onboarding@resend.dev>',
      to: [OWNER_EMAIL],
      subject: `Sales Pulse Access Request: ${name} (${email})`,
      html: `
        <p><strong>${escHtml(name)}</strong> (<code>${escHtml(email)}</code>) requested access to <strong>eHomeKart Sales Pulse</strong>.</p>
        ${note ? `<p>Note: ${escHtml(note)}</p>` : ''}
        <p><a href="${escHtml(approveUrl)}" style="display:inline-block;padding:10px 16px;background:#2563eb;color:#fff;border-radius:8px;text-decoration:none;font-weight:bold;">Approve & Send Invite</a></p>
        <p>Or approve directly inside the Sales Pulse dashboard header.</p>
      `,
    }),
  });
  return resp.ok;
}

export default async function handler(req, res) {
  if (req.method === 'OPTIONS') return res.status(204).end();

  const { supabaseUrl, serviceKey } = getSupabaseEnv();
  if (!supabaseUrl || !serviceKey) {
    return res.status(503).json({ error: 'Server missing SUPABASE_SERVICE_ROLE_KEY.' });
  }

  const hmacSecret = (process.env.APPROVAL_HMAC_SECRET || '').trim() || serviceKey;

  // 1. One-click HMAC email approval confirmation form (POST required so email scanners cannot auto-approve via GET)
  if (req.method === 'GET' && req.query?.approve) {
    const rawToken = String(req.query.approve || '').trim();
    const email = verifyApprovalToken(rawToken, hmacSecret);
    if (!email) {
      return res.status(400).send('<h3>Invalid or expired approval link.</h3>');
    }
    return res.status(200).send(
      `<div style="font-family:sans-serif;max-width:480px;margin:40px auto;padding:24px;border:1px solid #e2e8f0;border-radius:12px;">
        <h2 style="color:#1e293b;margin-top:0;">Confirm Access Approval</h2>
        <p>Approve dashboard access and send invite email to <strong>${escHtml(email)}</strong>?</p>
        <form method="POST" action="/api/access-request">
          <input type="hidden" name="approve_token" value="${escHtml(rawToken)}" />
          <button type="submit" style="padding:10px 18px;background:#059669;color:#fff;border:0;border-radius:8px;font-weight:bold;cursor:pointer;">Confirm &amp; Send Invite</button>
        </form>
      </div>`
    );
  }

  // 2. Authenticated allowlist check OR Owner list
  if (req.method === 'GET') {
    const user = await verifySupabaseJwt(supabaseUrl, serviceKey, req.headers.authorization || '');
    if (!user || !user.email) {
      return res.status(401).json({ error: 'Unauthorized' });
    }
    if (!user.email_confirmed_at) {
      return res.status(403).json({ error: 'Email verification is required.' });
    }
    const callerEmail = String(user.email).trim().toLowerCase();
    const allowed = await getAllowedEmails(supabaseUrl, serviceKey);
    const isAllowed = allowed.includes(callerEmail);
    const isOwner = callerEmail === OWNER_EMAIL;
    const hasFullOpsAccess = isAllowed && FULL_OPS_EMAILS.includes(callerEmail);

    if (req.query?.action === 'check') {
      return res.status(200).json({ allowed: isAllowed, isOwner, hasFullOpsAccess, email: callerEmail });
    }
    if (!hasFullOpsAccess) {
      return res.status(403).json({ error: `Restricted to owner and full-access ops.` });
    }
    const reqData = await readBucketJson(supabaseUrl, serviceKey, ACCESS_REQUESTS_OBJECT, { requests: [] });
    return res.status(200).json({
      allowedEmails: allowed,
      requests: Array.isArray(reqData?.requests) ? reqData.requests : [],
    });
  }

  // 3. Public POST: Confirm HMAC approval OR Submit an invite request
  if (req.method === 'POST') {
    let body = {};
    if (typeof req.body === 'string') {
      const s = req.body.trim();
      if (s.startsWith('{')) {
        body = JSON.parse(s || '{}');
      } else {
        body = Object.fromEntries(new URLSearchParams(s).entries());
      }
    } else if (req.body && typeof req.body === 'object') {
      body = req.body;
    }

    if (body.approve_token) {
      const emailApproved = verifyApprovalToken(String(body.approve_token), hmacSecret);
      if (!emailApproved) {
        return res.status(400).send('<h3>Invalid or expired approval link.</h3>');
      }
      const { inviteNote } = await approveAndInviteEmail(supabaseUrl, serviceKey, emailApproved);
      return res.status(200).send(
        `<div style="font-family:sans-serif;max-width:480px;margin:40px auto;padding:24px;border:1px solid #e2e8f0;border-radius:12px;">
          <h2 style="color:#059669;margin-top:0;">Access Approved</h2>
          <p><strong>${escHtml(emailApproved)}</strong> has been allowlisted on eHomeKart Sales Pulse.</p>
          <p style="color:#475569;font-size:14px;">${escHtml(inviteNote)}</p>
          <a href="https://ehomekart-sales-pulse.vercel.app/" style="display:inline-block;margin-top:12px;color:#2563eb;">Return to Sales Pulse</a>
        </div>`
      );
    }

    const email = String(body.email || '').trim().toLowerCase();
    const name = String(body.name || '').trim().slice(0, 80);
    const note = String(body.note || '').trim().slice(0, 200);

    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email) || !name) {
      return res.status(400).json({ error: 'Please enter both your name and a valid email address.' });
    }

    const allowed = await getAllowedEmails(supabaseUrl, serviceKey);
    if (allowed.includes(email)) {
      return res.status(200).json({
        ok: true,
        message: `${email} is already approved! Use Sign In or check your email for your invite link.`,
      });
    }

    const reqData = await readBucketJson(supabaseUrl, serviceKey, ACCESS_REQUESTS_OBJECT, { requests: [] });
    const list = Array.isArray(reqData?.requests) ? reqData.requests : [];
    const oneHourAgo = Date.now() - 60 * 60 * 1000;
    const clientIp = String(req.headers['x-forwarded-for'] || req.headers['x-real-ip'] || '').split(',')[0].trim() || 'unknown';
    const ipRecentCount = list.filter(
      (r) =>
        r.status === 'pending' &&
        r.ip === clientIp &&
        clientIp !== 'unknown' &&
        r.requestedAt &&
        new Date(r.requestedAt).getTime() >= oneHourAgo
    ).length;
    if (ipRecentCount >= 3) {
      return res.status(429).json({ error: 'Too many access requests from this network. Try again later.' });
    }
    const recentPendingCount = list.filter(
      (r) =>
        r.status === 'pending' &&
        r.requestedAt &&
        new Date(r.requestedAt).getTime() >= oneHourAgo
    ).length;
    if (recentPendingCount >= 10) {
      return res.status(429).json({ error: 'Too many access requests. Try again later.' });
    }
    const recentSame = list.find(
      (r) =>
        String(r.email || '').toLowerCase() === email &&
        r.status === 'pending' &&
        r.requestedAt &&
        Date.now() - new Date(r.requestedAt).getTime() < 5 * 60 * 1000
    );
    if (recentSame) {
      return res.status(200).json({
        ok: true,
        emailed: false,
        message: `Access request for ${email} was already sent recently to ${OWNER_EMAIL}.`,
      });
    }

    const filtered = list.filter((r) => String(r.email || '').toLowerCase() !== email).slice(0, 49);
    filtered.unshift({
      name,
      email,
      note,
      ip: clientIp,
      status: 'pending',
      requestedAt: new Date().toISOString(),
    });
    await writeBucketJson(supabaseUrl, serviceKey, ACCESS_REQUESTS_OBJECT, { requests: filtered });

    const token = signApprovalToken(email, hmacSecret);
    const approveUrl = `https://ehomekart-sales-pulse.vercel.app/api/access-request?approve=${encodeURIComponent(token)}`;
    const emailed = await sendOwnerNotificationEmail({ name, email, note, approveUrl }).catch(() => false);

    return res.status(200).json({
      ok: true,
      emailed,
      message: `Access request submitted to ${OWNER_EMAIL}. Once approved, you'll receive an invite email to sign in.`,
    });
  }

  // 4. Owner or Full-Ops PATCH: Approve / Reject / Revoke (owner account remains immutable)
  if (req.method === 'PATCH') {
    const user = await verifySupabaseJwt(supabaseUrl, serviceKey, req.headers.authorization || '');
    const callerEmail = String(user?.email || '').trim().toLowerCase();
    const allowedCheck = await getAllowedEmails(supabaseUrl, serviceKey);
    if (!user || !user.email_confirmed_at || !allowedCheck.includes(callerEmail) || !FULL_OPS_EMAILS.includes(callerEmail)) {
      return res.status(403).json({ error: 'Restricted to owner and full-access ops.' });
    }

    const body = typeof req.body === 'string' ? JSON.parse(req.body || '{}') : req.body || {};
    const targetEmail = String(body.email || '').trim().toLowerCase();
    const decision = String(body.decision || '');

    if (!targetEmail) return res.status(400).json({ error: 'Email is required.' });

    if (decision === 'approve') {
      const { inviteNote } = await approveAndInviteEmail(supabaseUrl, serviceKey, targetEmail);
      return res.status(200).json({ ok: true, message: inviteNote });
    }

    if (decision === 'reject') {
      const reqData = await readBucketJson(supabaseUrl, serviceKey, ACCESS_REQUESTS_OBJECT, { requests: [] });
      const list = Array.isArray(reqData?.requests) ? reqData.requests : [];
      const updated = list.map((r) =>
        String(r.email || '').toLowerCase() === targetEmail
          ? { ...r, status: 'rejected', reviewedAt: new Date().toISOString() }
          : r
      );
      await writeBucketJson(supabaseUrl, serviceKey, ACCESS_REQUESTS_OBJECT, { requests: updated });
      return res.status(200).json({ ok: true, message: `Declined access for ${targetEmail}.` });
    }

    if (decision === 'revoke') {
      if (targetEmail === OWNER_EMAIL) {
        return res.status(400).json({ error: 'Cannot revoke owner account.' });
      }
      const allowed = await getAllowedEmails(supabaseUrl, serviceKey);
      const next = allowed.filter((e) => e !== targetEmail);
      await writeBucketJson(supabaseUrl, serviceKey, ALLOWED_EMAILS_OBJECT, {
        emails: next,
        updatedAt: new Date().toISOString(),
      });
      await syncAllowedUserDb(supabaseUrl, serviceKey, targetEmail, false);
      return res.status(200).json({ ok: true, message: `Revoked dashboard access for ${targetEmail}.` });
    }

    return res.status(400).json({ error: 'Invalid decision.' });
  }

  return res.status(405).json({ error: 'Method not allowed' });
}
