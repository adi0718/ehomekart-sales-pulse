import { getSupabaseEnv, verifyAuthorizedUser } from './_auth.js';

const DEFAULT_PINCODES = [
  { label: 'Delhi', pin: '110008' },
  { label: 'Mumbai', pin: '400001' },
  { label: 'Bangalore', pin: '560001' },
];
const DEFAULT_SELLERS = ['ARK Traders', 'eHomeKart'];

function sbHeaders(serviceKey, extra = {}) {
  return {
    apikey: serviceKey,
    Authorization: `Bearer ${serviceKey}`,
    'Content-Type': 'application/json',
    ...extra,
  };
}

function isMissingTableError(status, bodyText) {
  if (
    status === 404 &&
    /asin_health_config|asin_health_snapshots|asin_health_runs|PGRST205/i.test(bodyText || '')
  ) {
    return true;
  }
  return /PGRST205|does not exist|Could not find the table/i.test(bodyText || '');
}

function normalizePincodes(raw) {
  const out = [];
  if (Array.isArray(raw)) {
    for (let i = 0; i < Math.min(raw.length, 3); i++) {
      const item = raw[i];
      const pin = String(item?.pin || '').replace(/\D/g, '').slice(0, 6);
      const label = String(item?.label || '').trim().slice(0, 32) || DEFAULT_PINCODES[i].label;
      if (!/^\d{6}$/.test(pin)) {
        return { ok: false, error: `Pincode ${i + 1} must be a valid 6-digit number.` };
      }
      out.push({ label, pin });
    }
  }
  while (out.length < 3) {
    out.push({ ...DEFAULT_PINCODES[out.length] });
  }
  return { ok: true, pincodes: out.slice(0, 3) };
}

function normalizeSellerNames(raw) {
  if (Array.isArray(raw)) {
    const list = raw.map((x) => String(x || '').trim()).filter(Boolean).slice(0, 20);
    return list.length > 0 ? list : [...DEFAULT_SELLERS];
  }
  if (typeof raw === 'string' && raw.trim()) {
    const list = raw.split(',').map((x) => x.trim()).filter(Boolean).slice(0, 20);
    return list.length > 0 ? list : [...DEFAULT_SELLERS];
  }
  return [...DEFAULT_SELLERS];
}

export default async function handler(req, res) {
  try {
    if (req.method === 'OPTIONS') return res.status(204).end();
    if (req.method !== 'GET' && req.method !== 'POST') {
      return res.status(405).json({ error: 'Method not allowed' });
    }
    res.setHeader('Cache-Control', 'no-store, no-cache, must-revalidate');

    const { supabaseUrl, serviceKey } = getSupabaseEnv();
    if (!supabaseUrl || !serviceKey) {
      return res.status(503).json({
        error: 'MISSING_VERCEL_ENV',
        message: 'SUPABASE_SERVICE_ROLE_KEY is missing in Vercel Environment Variables.',
      });
    }

    const auth = await verifyAuthorizedUser(req, supabaseUrl, serviceKey);
    if (!auth.ok) {
      return res.status(auth.status).json({ error: auth.error });
    }

    if (req.method === 'GET') {
      const [cfgResp, snapResp, runResp, jobResp] = await Promise.all([
        fetch(`${supabaseUrl}/rest/v1/asin_health_config?id=eq.1&select=*&limit=1`, {
          headers: sbHeaders(serviceKey),
          cache: 'no-store',
        }),
        fetch(
          `${supabaseUrl}/rest/v1/asin_health_snapshots?select=*&order=is_hero.desc,hero_rank.asc.nullslast,asin.asc&limit=3000`,
          { headers: sbHeaders(serviceKey), cache: 'no-store' }
        ),
        fetch(
          `${supabaseUrl}/rest/v1/asin_health_runs?select=*&order=started_at.desc&limit=10`,
          { headers: sbHeaders(serviceKey), cache: 'no-store' }
        ),
        fetch(
          `${supabaseUrl}/rest/v1/ops_jobs?type=eq.scan&channel=eq.asin_health_scan&status=in.(queued,running)&order=id.desc&limit=1`,
          { headers: sbHeaders(serviceKey), cache: 'no-store' }
        ),
      ]);

      for (const r of [cfgResp, snapResp, runResp]) {
        if (!r.ok) {
          const txt = await r.text().catch(() => '');
          if (isMissingTableError(r.status, txt)) {
            return res.status(503).json({
              ok: false,
              code: 'MIGRATION_REQUIRED',
              error: 'Run supabase/migrations/013_asin_health.sql in Supabase SQL Editor first.',
            });
          }
          return res.status(502).json({ ok: false, error: txt || 'Failed loading ASIN health data.' });
        }
      }

      const cfgRows = await cfgResp.json().catch(() => []);
      const snapshots = await snapResp.json().catch(() => []);
      const runs = await runResp.json().catch(() => []);
      const activeJobs = jobResp.ok ? await jobResp.json().catch(() => []) : [];

      const cfgRow = Array.isArray(cfgRows) && cfgRows[0] ? cfgRows[0] : null;
      const config = {
        pincodes:
          Array.isArray(cfgRow?.pincodes) && cfgRow.pincodes.length === 3
            ? cfgRow.pincodes
            : DEFAULT_PINCODES,
        hero_count: Number(cfgRow?.hero_count) || 100,
        hero_schedule: String(cfgRow?.hero_schedule || 'alternate_days'),
        full_schedule: String(cfgRow?.full_schedule || 'sunday'),
        our_seller_names:
          Array.isArray(cfgRow?.our_seller_names) && cfgRow.our_seller_names.length > 0
            ? cfgRow.our_seller_names
            : DEFAULT_SELLERS,
        updated_at: cfgRow?.updated_at || null,
      };

      const snapList = Array.isArray(snapshots) ? snapshots : [];
      const heroSuppressedCount = snapList.filter(
        (s) => s?.is_hero && (s?.status === 'suppressed' || s?.status === 'inactive')
      ).length;

      return res.status(200).json({
        ok: true,
        config,
        snapshots: snapList,
        latest_run: Array.isArray(runs) && runs[0] ? runs[0] : null,
        runs: Array.isArray(runs) ? runs : [],
        active_job: Array.isArray(activeJobs) && activeJobs[0] ? activeJobs[0] : null,
        hero_suppressed_count: heroSuppressedCount,
      });
    }

    // POST
    const body = typeof req.body === 'string' ? JSON.parse(req.body || '{}') : req.body || {};
    const action = String(body.action || '').trim().toLowerCase();

    if (action === 'save_config') {
      const pinCheck = normalizePincodes(body.pincodes);
      if (!pinCheck.ok) {
        return res.status(400).json({ ok: false, error: pinCheck.error });
      }
      const ourSellers = normalizeSellerNames(body.our_seller_names);
      const payload = {
        id: 1,
        pincodes: pinCheck.pincodes,
        our_seller_names: ourSellers,
        updated_at: new Date().toISOString(),
      };
      const upResp = await fetch(
        `${supabaseUrl}/rest/v1/asin_health_config?on_conflict=id`,
        {
          method: 'POST',
          headers: sbHeaders(serviceKey, { Prefer: 'resolution=merge-duplicates,return=representation' }),
          body: JSON.stringify(payload),
        }
      );
      if (!upResp.ok) {
        const txt = await upResp.text().catch(() => '');
        return res.status(isMissingTableError(upResp.status, txt) ? 503 : 502).json({
          ok: false,
          code: isMissingTableError(upResp.status, txt) ? 'MIGRATION_REQUIRED' : 'DB_ERROR',
          error: isMissingTableError(upResp.status, txt)
            ? 'Run supabase/migrations/013_asin_health.sql in Supabase SQL Editor first.'
            : txt || 'Failed saving ASIN health config.',
        });
      }
      const savedRows = await upResp.json().catch(() => [payload]);
      return res.status(200).json({
        ok: true,
        config: Array.isArray(savedRows) && savedRows[0] ? savedRows[0] : payload,
      });
    }

    if (action === 'trigger_scan') {
      const scanType = String(body.scan_type || 'hero').trim().toLowerCase() === 'full' ? 'full' : 'hero';

      // Prevent duplicate concurrent manual scans
      const chkResp = await fetch(
        `${supabaseUrl}/rest/v1/ops_jobs?type=eq.scan&channel=eq.asin_health_scan&status=in.(queued,running)&select=id,status,params&limit=1`,
        { headers: sbHeaders(serviceKey), cache: 'no-store' }
      );
      if (chkResp.ok) {
        const existing = await chkResp.json().catch(() => []);
        if (Array.isArray(existing) && existing[0]) {
          return res.status(409).json({
            ok: false,
            error: `An ASIN Health scan (#${existing[0].id}) is already ${existing[0].status}.`,
            active_job: existing[0],
          });
        }
      }

      const jobPayload = {
        type: 'scan',
        channel: 'asin_health_scan',
        params: { scan_type: scanType },
        source: 'manual',
        priority: 5,
        status: 'queued',
        requested_by: auth.email || 'dashboard',
      };
      const insResp = await fetch(`${supabaseUrl}/rest/v1/ops_jobs`, {
        method: 'POST',
        headers: sbHeaders(serviceKey, { Prefer: 'return=representation' }),
        body: JSON.stringify(jobPayload),
      });
      if (!insResp.ok) {
        const txt = await insResp.text().catch(() => '');
        return res.status(502).json({ ok: false, error: txt || 'Failed enqueueing ASIN health scan.' });
      }
      const rows = await insResp.json().catch(() => []);
      return res.status(200).json({
        ok: true,
        job: Array.isArray(rows) && rows[0] ? rows[0] : jobPayload,
        message: `Queued ${scanType === 'full' ? 'Full ASIN' : 'Hero Top 100'} scan at lowest queue priority.`,
      });
    }

    return res.status(400).json({
      ok: false,
      error: "Invalid action. Expected 'save_config' or 'trigger_scan'.",
    });
  } catch (err) {
    return res.status(500).json({
      ok: false,
      error: err?.message || 'Unexpected error in asin-health API.',
    });
  }
}
