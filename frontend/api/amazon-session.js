const GITHUB_REPO = 'adi0718/ehomekart-sales-pulse';
const BUCKET_NAME = 'bot-sessions';
const OBJECT_NAME = 'amazon_session_slim.json';

function normalizeSameSite(val) {
  const s = String(val || '').trim().toLowerCase();
  if (s === 'strict') return 'Strict';
  if (s === 'none' || s === 'no_restriction') return 'None';
  return 'Lax';
}

function slimAmazonCookies(parsed) {
  const inputCookies = Array.isArray(parsed)
    ? parsed
    : Array.isArray(parsed?.cookies)
    ? parsed.cookies
    : [];

  const cleaned = [];
  for (const c of inputCookies) {
    if (!c || typeof c !== 'object') continue;
    const domain = String(c.domain || '');
    if (!domain.toLowerCase().includes('amazon.')) continue;
    const name = String(c.name || '');
    if (!name) continue;
    const expRaw = c.expires ?? c.expirationDate;
    const expires = typeof expRaw === 'number' && expRaw > 0 ? expRaw : -1;
    cleaned.push({
      name,
      value: String(c.value || ''),
      domain,
      path: String(c.path || '/'),
      expires,
      httpOnly: Boolean(c.httpOnly),
      secure: c.secure !== undefined ? Boolean(c.secure) : true,
      sameSite: normalizeSameSite(c.sameSite),
    });
  }
  return cleaned;
}

function getIstDateStr(date = new Date()) {
  return new Date(date.getTime() + 5.5 * 3600 * 1000).toISOString().slice(0, 10);
}

async function verifySupabaseUser(supabaseUrl, anonOrServiceKey, authHeader) {
  if (!authHeader || !authHeader.startsWith('Bearer ')) return null;
  const resp = await fetch(`${supabaseUrl}/auth/v1/user`, {
    headers: {
      apikey: anonOrServiceKey,
      Authorization: authHeader,
    },
  });
  if (!resp.ok) return null;
  return await resp.json();
}

async function triggerGithubWorkflow(githubPat, workflowFile, inputs = {}) {
  const resp = await fetch(
    `https://api.github.com/repos/${GITHUB_REPO}/actions/workflows/${workflowFile}/dispatches`,
    {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${githubPat}`,
        Accept: 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ ref: 'main', ...(Object.keys(inputs).length ? { inputs } : {}) }),
    }
  );
  return resp.status === 204 || resp.ok;
}

export default async function handler(req, res) {
  if (req.method === 'OPTIONS') {
    return res.status(204).end();
  }
  if (req.method !== 'POST') {
    return res.status(405).json({ error: 'Method not allowed' });
  }

  const supabaseUrl = (process.env.SUPABASE_URL || process.env.VITE_SUPABASE_URL || '').trim();
  const serviceKey = (process.env.SUPABASE_SERVICE_ROLE_KEY || '').trim();
  const githubPat = (process.env.GITHUB_PAT || '').trim();

  if (!supabaseUrl || !serviceKey) {
    return res.status(503).json({
      error: 'MISSING_VERCEL_ENV',
      message: 'Add SUPABASE_SERVICE_ROLE_KEY (and optionally GITHUB_PAT) in Vercel Project Settings -> Environment Variables.',
      hasServiceKey: Boolean(serviceKey),
      hasGithubPat: Boolean(githubPat),
    });
  }

  const user = await verifySupabaseUser(supabaseUrl, serviceKey, req.headers.authorization || '');
  if (!user) {
    return res.status(401).json({ error: 'Unauthorized. Sign in to Sales Pulse first.' });
  }

  const body = typeof req.body === 'string' ? JSON.parse(req.body || '{}') : req.body || {};
  const action = body.action;

  if (action === 'capabilities') {
    return res.status(200).json({
      hasServiceKey: true,
      hasGithubPat: Boolean(githubPat),
    });
  }

  if (action === 'start_cloud_relogin') {
    if (!githubPat) {
      return res.status(503).json({
        error: 'MISSING_GITHUB_PAT',
        message: 'Add GITHUB_PAT in Vercel env vars for 1-tap start, or run "eHomeKart Amazon Phone Re-Login" from GitHub Actions app.',
      });
    }
    const ok = await triggerGithubWorkflow(githubPat, 'amazon_relogin.yml');
    if (!ok) {
      return res.status(502).json({ error: 'Failed to trigger GitHub Actions amazon_relogin.yml workflow.' });
    }
    return res.status(200).json({
      ok: true,
      message: 'Cloud Re-Login browser starting (~25s). Watch for the "Open Amazon Login" button right below!',
    });
  }

  if (action === 'upload_cookies') {
    let parsed;
    try {
      parsed = typeof body.rawJson === 'string' ? JSON.parse(body.rawJson) : body.rawJson;
    } catch {
      return res.status(400).json({ error: 'Invalid JSON. Export full JSON from Cookie-Editor or save_amazon_session.py.' });
    }

    const cookies = slimAmazonCookies(parsed);
    const cookieNames = new Set(cookies.map((c) => c.name));
    const hasAuthCookie =
      cookieNames.has('at-acbin') || cookieNames.has('sess-at-acbin') || cookieNames.has('session-token');

    if (cookies.length < 4 || !hasAuthCookie) {
      return res.status(400).json({
        error:
          'Missing Amazon auth cookies (at-acbin / sess-at-acbin / session-token). Make sure you exported while logged into advertising.amazon.in (Cookie-Editor includes HttpOnly cookies).',
      });
    }

    const payloadText = JSON.stringify({ cookies, origins: [] });

    // Ensure bucket exists, then upsert slim session JSON
    await fetch(`${supabaseUrl}/storage/v1/bucket`, {
      method: 'POST',
      headers: {
        apikey: serviceKey,
        Authorization: `Bearer ${serviceKey}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ id: BUCKET_NAME, name: BUCKET_NAME, public: false }),
    }).catch(() => {});

    const uploadResp = await fetch(
      `${supabaseUrl}/storage/v1/object/${BUCKET_NAME}/${OBJECT_NAME}`,
      {
        method: 'POST',
        headers: {
          apikey: serviceKey,
          Authorization: `Bearer ${serviceKey}`,
          'Content-Type': 'application/json',
          'x-upsert': 'true',
        },
        body: payloadText,
      }
    );

    if (!uploadResp.ok) {
      const errText = await uploadResp.text();
      return res.status(502).json({ error: `Supabase storage upload failed: ${errText}` });
    }

    await fetch(`${supabaseUrl}/rest/v1/ads_budget_logs`, {
      method: 'POST',
      headers: {
        apikey: serviceKey,
        Authorization: `Bearer ${serviceKey}`,
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({
        run_at: new Date().toISOString(),
        run_date_ist: getIstDateStr(),
        account_name: 'ehomekart AMS',
        mode: 'relogin',
        rule_label: 'Phone Cookie Sync',
        budget_action: `Synced ${cookies.length} cookies`,
        campaigns_count: 0,
        status: 'success',
        message: `Phone session uploaded (${payloadText.length} bytes).`,
        dry_run: false,
      }),
    });

    let triggered = false;
    if (githubPat) {
      triggered = await triggerGithubWorkflow(githubPat, 'amazon_ads_budget.yml', { mode: 'boost' });
      await triggerGithubWorkflow(githubPat, 'oms_sync.yml', { days: '1' }).catch(() => {});
    }

    return res.status(200).json({
      ok: true,
      cookiesCount: cookies.length,
      bytes: payloadText.length,
      triggeredWorkflows: triggered,
      message: triggered
        ? `Saved ${cookies.length} Amazon cookies & triggered Ads Bot + Order Sync!`
        : `Saved ${cookies.length} Amazon cookies! Next scheduled run (<=30m) will pick them up automatically.`,
    });
  }

  return res.status(400).json({ error: 'Unknown action.' });
}
