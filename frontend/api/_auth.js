export const OWNER_EMAIL = 'adi0723@gmail.com';
export const FULL_OPS_EMAILS = [OWNER_EMAIL, 'arktraders1@gmail.com'];
export const BUCKET_NAME = 'bot-sessions';
export const ALLOWED_EMAILS_OBJECT = 'allowed_emails.json';
export const ACCESS_REQUESTS_OBJECT = 'access_requests.json';

export function getSupabaseEnv() {
  const supabaseUrl = (process.env.SUPABASE_URL || process.env.VITE_SUPABASE_URL || '').trim();
  const serviceKey = (process.env.SUPABASE_SERVICE_ROLE_KEY || '').trim();
  const githubPat = (process.env.GITHUB_PAT || '').trim();
  return { supabaseUrl, serviceKey, githubPat };
}

export async function readBucketJson(supabaseUrl, serviceKey, objectName, fallback) {
  const sep = objectName.includes('?') ? '&' : '?';
  const resp = await fetch(
    `${supabaseUrl}/storage/v1/object/${BUCKET_NAME}/${objectName}${sep}t=${Date.now()}`,
    {
      cache: 'no-store',
      headers: {
        apikey: serviceKey,
        Authorization: `Bearer ${serviceKey}`,
        'Cache-Control': 'no-cache',
      },
    }
  );
  if (resp.status === 404) return fallback;
  if (!resp.ok) {
    const errText = await resp.text().catch(() => '');
    // Supabase Storage returns HTTP 400 {"statusCode":"404","error":"not_found"} for missing objects.
    if (resp.status === 400 && /not.?found|404/i.test(errText)) {
      return fallback;
    }
    throw new Error(`Storage read failed for ${objectName} (HTTP ${resp.status}): ${errText.slice(0, 200)}`);
  }
  return await resp.json();
}

export async function writeBucketJson(supabaseUrl, serviceKey, objectName, data) {
  await fetch(`${supabaseUrl}/storage/v1/bucket`, {
    method: 'POST',
    headers: {
      apikey: serviceKey,
      Authorization: `Bearer ${serviceKey}`,
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ id: BUCKET_NAME, name: BUCKET_NAME, public: false }),
  }).catch(() => {});

  const resp = await fetch(`${supabaseUrl}/storage/v1/object/${BUCKET_NAME}/${objectName}`, {
    method: 'POST',
    headers: {
      apikey: serviceKey,
      Authorization: `Bearer ${serviceKey}`,
      'Content-Type': 'application/json',
      'x-upsert': 'true',
    },
    body: JSON.stringify(data),
  });
  if (!resp.ok) {
    const txt = await resp.text();
    throw new Error(`Storage write failed for ${objectName}: ${txt}`);
  }
}

export async function getAllowedEmails(supabaseUrl, serviceKey) {
  const stored = await readBucketJson(supabaseUrl, serviceKey, ALLOWED_EMAILS_OBJECT, {
    emails: [OWNER_EMAIL],
  });
  const set = new Set([OWNER_EMAIL]);
  for (const e of Array.isArray(stored?.emails) ? stored.emails : []) {
    const norm = String(e || '').trim().toLowerCase();
    if (norm) set.add(norm);
  }
  return Array.from(set);
}

export async function verifySupabaseJwt(supabaseUrl, serviceKey, authHeader) {
  if (!authHeader || !authHeader.startsWith('Bearer ')) return null;
  const resp = await fetch(`${supabaseUrl}/auth/v1/user`, {
    headers: {
      apikey: serviceKey,
      Authorization: authHeader,
    },
  });
  if (!resp.ok) return null;
  return await resp.json();
}

export async function verifyAuthorizedUser(req, supabaseUrl, serviceKey, { requireOwner = false } = {}) {
  const user = await verifySupabaseJwt(supabaseUrl, serviceKey, req.headers.authorization || '');
  if (!user || !user.email) {
    return { ok: false, status: 401, error: 'Unauthorized. Sign in to Sales Pulse first.' };
  }
  if (!user.email_confirmed_at) {
    return { ok: false, status: 403, error: 'Please confirm your email address first.' };
  }
  const email = String(user.email).trim().toLowerCase();
  if (requireOwner && email !== OWNER_EMAIL) {
    return { ok: false, status: 403, error: `Restricted to owner (${OWNER_EMAIL}).` };
  }
  const allowed = await getAllowedEmails(supabaseUrl, serviceKey);
  if (!allowed.includes(email)) {
    return {
      ok: false,
      status: 403,
      error: `Access denied for ${email}. Request an invite from ${OWNER_EMAIL}.`,
    };
  }
  return {
    ok: true,
    user,
    email,
    isOwner: email === OWNER_EMAIL,
    hasFullOpsAccess: FULL_OPS_EMAILS.includes(email),
    allowed,
  };
}
