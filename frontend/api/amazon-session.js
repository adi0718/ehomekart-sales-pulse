import { BUCKET_NAME, getSupabaseEnv, readBucketJson, verifyAuthorizedUser } from './_auth.js';

const GITHUB_REPO = 'adi0718/ehomekart-sales-pulse';

const SERVICE_CONFIG = {
  amazon: {
    objectName: 'amazon_session_slim.json',
    domainMatch: 'amazon.',
    accountName: 'ehomekart AMS',
    label: 'Phone Cookie Sync',
    requiredCookies: ['at-acbin', 'sess-at-acbin', 'session-token'],
    errorMsg:
      'Missing Amazon auth cookies (at-acbin / sess-at-acbin / session-token). Make sure you exported while logged into advertising.amazon.in.',
  },
  omsguru: {
    objectName: 'oms_session_slim.json',
    domainMatch: 'omsguru',
    accountName: 'OMSGuru',
    label: 'Phone OMSGuru Cookie Sync',
    requiredCookies: [],
    errorMsg: 'Missing OMSGuru cookies. Make sure you exported while logged into client.omsguru.com.',
  },
  sellerflex: {
    objectName: 'sellerflex_session_slim.json',
    domainMatch: 'amazon.',
    accountName: 'Seller Flex QNMP',
    label: 'Phone Seller Flex Cookie Sync',
    requiredCookies: ['at-acbin', 'sess-at-acbin', 'session-token'],
    errorMsg:
      'Missing Seller Flex auth cookies (at-acbin / sess-at-acbin / session-token). Export while logged into sellerflex.amazon.in.',
  },
  amazon_df: {
    objectName: 'amazon_df_session_slim.json',
    domainMatch: 'amazon.',
    accountName: 'Amazon DF',
    label: 'Phone Amazon DF Cookie Sync',
    requiredCookies: ['at-acbin', 'sess-at-acbin', 'session-token'],
    errorMsg:
      'Missing Amazon DF auth cookies (at-acbin / sess-at-acbin / session-token). Export while logged into your Amazon DF account.',
  },
  firstcry: {
    objectName: 'firstcry_session_slim.json',
    domainMatch: 'firstcry',
    accountName: 'FirstCry Vendor',
    label: 'Phone FirstCry Cookie Sync',
    requiredCookies: [],
    errorMsg: 'Missing FirstCry cookies. Make sure you exported while logged into vendor.firstcry.com.',
  },
  flipkart: {
    objectName: 'flipkart_session_slim.json',
    domainMatch: 'flipkart',
    accountName: 'Flipkart Seller',
    label: 'Phone Flipkart Cookie Sync',
    requiredCookies: [],
    errorMsg: 'Missing Flipkart cookies. Make sure you exported while logged into seller.flipkart.com.',
  },
};

function normalizeSameSite(val) {
  const s = String(val || '').trim().toLowerCase();
  if (s === 'strict') return 'Strict';
  if (s === 'none' || s === 'no_restriction') return 'None';
  return 'Lax';
}

function slimDomainCookies(parsed, domainMatch) {
  const inputCookies = Array.isArray(parsed)
    ? parsed
    : Array.isArray(parsed?.cookies)
    ? parsed.cookies
    : [];

  const cleaned = [];
  for (const c of inputCookies) {
    if (!c || typeof c !== 'object') continue;
    const domain = String(c.domain || '');
    if (!domain.toLowerCase().includes(domainMatch)) continue;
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
  if (req.method === 'OPTIONS') return res.status(204).end();
  if (req.method !== 'POST') return res.status(405).json({ error: 'Method not allowed' });

  const { supabaseUrl, serviceKey, githubPat } = getSupabaseEnv();
  if (!supabaseUrl || !serviceKey) {
    return res.status(503).json({
      error: 'MISSING_VERCEL_ENV',
      message: 'Add SUPABASE_SERVICE_ROLE_KEY (and optionally GITHUB_PAT) in Vercel Environment Variables.',
      hasServiceKey: Boolean(serviceKey),
      hasGithubPat: Boolean(githubPat),
    });
  }

  const auth = await verifyAuthorizedUser(req, supabaseUrl, serviceKey);
  if (!auth.ok) {
    return res.status(auth.status).json({ error: auth.error });
  }

  const body = typeof req.body === 'string' ? JSON.parse(req.body || '{}') : req.body || {};
  const action = body.action;
  const service = SERVICE_CONFIG[body.service] ? body.service : 'amazon';
  const cfg = SERVICE_CONFIG[service];

  if (action === 'capabilities') {
    return res.status(200).json({
      hasServiceKey: true,
      hasGithubPat: Boolean(githubPat),
      isOwner: Boolean(auth.isOwner),
    });
  }

  if (action === 'get_relogin_link') {
    if (!auth.hasFullOpsAccess) {
      return res.status(403).json({ error: 'Restricted to owner and office ops.' });
    }
    const data = await readBucketJson(supabaseUrl, serviceKey, `relogin_active_${service}.json`, null);
    const expiresMs = data?.expires_at ? new Date(data.expires_at).getTime() : 0;
    const isUnexpired = Boolean(data?.expires_at) && !Number.isNaN(expiresMs) && expiresMs > Date.now();
    const notConsumed = data?.consumed !== true;
    const active = Boolean(data?.active && data?.vnc_url && isUnexpired && notConsumed);
    if (active && body?.consume === true) {
      await writeBucketJson(supabaseUrl, serviceKey, `relogin_active_${service}.json`, {
        ...data,
        consumed: true,
        consumed_at: new Date().toISOString(),
      });
    }
    return res.status(200).json({
      active,
      service,
      vncUrl: active ? String(data.vnc_url) : null,
      vncPass: active ? String(data.vnc_pass || '') : null,
      expiresAt: active ? data.expires_at || null : null,
    });
  }

  if (action === 'start_cloud_relogin') {
    if (!auth.hasFullOpsAccess) {
      return res.status(403).json({ error: 'Only the owner or office ops can start a cloud re-login browser.' });
    }
    if (!githubPat) {
      return res.status(503).json({
        error: 'MISSING_GITHUB_PAT',
        message: 'Add GITHUB_PAT in Vercel env vars for 1-tap start, or run "eHomeKart Amazon Phone Re-Login" from GitHub Actions app.',
      });
    }
    const ok = await triggerGithubWorkflow(githubPat, 'amazon_relogin.yml', { service });
    if (!ok) {
      return res.status(502).json({ error: 'Failed to trigger GitHub Actions cloud re-login workflow.' });
    }
    return res.status(200).json({
      ok: true,
      service,
      message: `Cloud ${cfg.accountName} browser starting (~45–60s). Auto-checking every 2.5s...`,
    });
  }

  if (action === 'upload_cookies') {
    if (!auth.hasFullOpsAccess) {
      return res.status(403).json({ error: 'Only the owner or office ops can upload session cookies.' });
    }
    let parsed;
    try {
      parsed = typeof body.rawJson === 'string' ? JSON.parse(body.rawJson) : body.rawJson;
    } catch {
      return res.status(400).json({ error: 'Invalid JSON. Export full JSON from Cookie-Editor.' });
    }

    const cookies = slimDomainCookies(parsed, cfg.domainMatch);
    const cookieNames = new Set(cookies.map((c) => c.name));
    const hasRequired =
      cfg.requiredCookies.length === 0 || cfg.requiredCookies.some((reqName) => cookieNames.has(reqName));

    if (cookies.length < 1 || !hasRequired) {
      return res.status(400).json({ error: cfg.errorMsg });
    }

    const payloadText = JSON.stringify({
      cookies,
      origins: [],
      source: 'manual_relogin',
      manual_relogin_ts: Math.floor(Date.now() / 1000),
    });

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
      `${supabaseUrl}/storage/v1/object/${BUCKET_NAME}/${cfg.objectName}`,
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
        account_name: cfg.accountName,
        mode: 'relogin',
        rule_label: cfg.label,
        budget_action: `Synced ${cookies.length} cookies`,
        campaigns_count: 0,
        status: 'success',
        message: `${service} phone session uploaded (${payloadText.length} bytes).`,
        dry_run: false,
      }),
    });

    let triggered = false;
    if (githubPat) {
      if (service === 'amazon') {
        triggered = await triggerGithubWorkflow(githubPat, 'amazon_ads_budget.yml', {
          mode: 'auto',
          dry_run: 'true',
        });
      } else if (service === 'sellerflex') {
        triggered = await triggerGithubWorkflow(githubPat, 'sellerflex_pick.yml', { dry_run: 'true' });
      } else {
        triggered = await triggerGithubWorkflow(githubPat, 'oms_sync.yml', { days: '1' }).catch(() => false);
      }
    }

    return res.status(200).json({
      ok: true,
      cookiesCount: cookies.length,
      bytes: payloadText.length,
      triggeredWorkflows: triggered,
      message: triggered
        ? `Saved ${cookies.length} ${service} cookies & triggered cloud sync!`
        : `Saved ${cookies.length} ${service} cookies! Next scheduled run will pick them up automatically.`,
    });
  }

  return res.status(400).json({ error: 'Unknown action.' });
}
