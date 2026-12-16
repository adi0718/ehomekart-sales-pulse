import crypto from 'node:crypto';
import {
  ACCESS_REQUESTS_OBJECT,
  ALLOWED_EMAILS_OBJECT,
  OWNER_EMAIL,
  getAllowedEmails,
  getSupabaseEnv,
  readBucketJson,
  verifySupabaseJwt,
  writeBucketJson,
} from './_auth.js';

function signApprovalToken(email, secret) {
  const exp = Date.now() + 7 * 24 * 3600 * 1000;
  const payload = Buffer.from(JSON.stringify({ email, exp })).toString('base64url');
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
        <p><strong>${name}</strong> (<code>${email}</code>) requested access to <strong>eHomeKart Sales Pulse</strong>.</p>
        ${note ? `<p>Note: ${note}</p>` : ''}
        <p><a href="${approveUrl}" style="display:inline-block;padding:10px 16px;background:#2563eb;color:#fff;border-radius:8px;text-decoration:none;font-weight:bold;">Approve & Send Invite</a></p>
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

  // 1. One-click HMAC email approval link
  if (req.method === 'GET' && req.query?.approve) {
    const email = verifyApprovalToken(req.query.approve, serviceKey);
    if (!email) {
      return res.status(400).send('<h3>Invalid or expired approval link.</h3>');
    }
    const { inviteNote } = await approveAndInviteEmail(supabaseUrl, serviceKey, email);
    return res.status(200).send(
      `<div style="font-family:sans-serif;max-width:480px;margin:40px auto;padding:24px;border:1px solid #e2e8f0;border-radius:12px;">
        <h2 style="color:#059669;margin-top:0;">Access Approved</h2>
        <p><strong>${email}</strong> has been allowlisted on eHomeKart Sales Pulse.</p>
        <p style="color:#475569;font-size:14px;">${inviteNote}</p>
        <a href="https://ehomekart-sales-pulse.vercel.app/" style="display:inline-block;margin-top:12px;color:#2563eb;">Return to Sales Pulse</a>
      </div>`
    );
  }

  // 2. Authenticated allowlist check OR Owner list
  if (req.method === 'GET') {
    const user = await verifySupabaseJwt(supabaseUrl, serviceKey, req.headers.authorization || '');
    if (!user || !user.email) {
      return res.status(401).json({ error: 'Unauthorized' });
    }
    const callerEmail = String(user.email).trim().toLowerCase();
    const allowed = await getAllowedEmails(supabaseUrl, serviceKey);
    const isAllowed = allowed.includes(callerEmail);
    const isOwner = callerEmail === OWNER_EMAIL;

    if (req.query?.action === 'check') {
      return res.status(200).json({ allowed: isAllowed, isOwner, email: callerEmail });
    }
    if (!isOwner) {
      return res.status(403).json({ error: `Only ${OWNER_EMAIL} can view access requests.` });
    }
    const reqData = await readBucketJson(supabaseUrl, serviceKey, ACCESS_REQUESTS_OBJECT, { requests: [] });
    return res.status(200).json({
      allowedEmails: allowed,
      requests: Array.isArray(reqData?.requests) ? reqData.requests : [],
    });
  }

  // 3. Public POST: Submit an invite request (NO signup!)
  if (req.method === 'POST') {
    const body = typeof req.body === 'string' ? JSON.parse(req.body || '{}') : req.body || {};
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
    const filtered = list.filter((r) => String(r.email || '').toLowerCase() !== email).slice(0, 49);
    filtered.unshift({
      name,
      email,
      note,
      status: 'pending',
      requestedAt: new Date().toISOString(),
    });
    await writeBucketJson(supabaseUrl, serviceKey, ACCESS_REQUESTS_OBJECT, { requests: filtered });

    const token = signApprovalToken(email, serviceKey);
    const approveUrl = `https://ehomekart-sales-pulse.vercel.app/api/access-request?approve=${encodeURIComponent(token)}`;
    const emailed = await sendOwnerNotificationEmail({ name, email, note, approveUrl }).catch(() => false);

    return res.status(200).json({
      ok: true,
      emailed,
      message: `Access request submitted to ${OWNER_EMAIL}. Once approved, you'll receive an invite email to sign in.`,
    });
  }

  // 4. Owner PATCH: Approve / Reject / Revoke
  if (req.method === 'PATCH') {
    const user = await verifySupabaseJwt(supabaseUrl, serviceKey, req.headers.authorization || '');
    if (!user || String(user.email || '').trim().toLowerCase() !== OWNER_EMAIL) {
      return res.status(403).json({ error: `Only ${OWNER_EMAIL} can approve or revoke access.` });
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
      return res.status(200).json({ ok: true, message: `Revoked dashboard access for ${targetEmail}.` });
    }

    return res.status(400).json({ error: 'Invalid decision.' });
  }

  return res.status(405).json({ error: 'Method not allowed' });
}
