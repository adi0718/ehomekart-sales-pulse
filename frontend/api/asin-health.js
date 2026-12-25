import { getSupabaseEnv, verifyAuthorizedUser } from './_auth.js';

const DEFAULT_PINCODES = [
  { label: 'Delhi', pin: '110008' },
  { label: 'Mumbai', pin: '400001' },
  { label: 'Bangalore', pin: '560001' },
];
const DEFAULT_SELLERS = ['ARK Traders', 'eHomeKart', 'RK World Infocom Pvt Ltd'];
const STORAGE_BUCKET = 'bot-sessions';
const PREV_SNAPSHOTS_OBJECT = 'asin_health_prev_snapshots.json';
const ADS_CONFIG_OBJECT = 'ads_bot_config.json';

const STORAGE_CACHE_TTL_MS = 5 * 60 * 1000;
const AVG30D_CACHE_TTL_MS = 15 * 60 * 1000;
const _storageCache = new Map();
let _avg30dCache = { ts: 0, url: '', map: new Map() };

async function readStorageJson(supabaseUrl, serviceKey, objectName) {
  const key = `${supabaseUrl}|${objectName}`;
  const hit = _storageCache.get(key);
  if (hit && Date.now() - hit.ts < STORAGE_CACHE_TTL_MS) return hit.data;
  try {
    const r = await fetch(
      `${supabaseUrl}/storage/v1/object/${STORAGE_BUCKET}/${encodeURIComponent(objectName)}`,
      { headers: { apikey: serviceKey, Authorization: `Bearer ${serviceKey}` }, cache: 'no-store' }
    );
    if (!r.ok) return null;
    const data = await r.json();
    _storageCache.set(key, { ts: Date.now(), data });
    return data;
  } catch {
    return null;
  }
}

function buildAdsMatchTokens(adsCfg) {
  const tokens = new Set();
  if (!adsCfg || typeof adsCfg !== 'object') return tokens;
  const collect = (val) => {
    if (!val) return;
    if (typeof val === 'string') {
      const upper = val.toUpperCase();
      for (const m of upper.match(/\bB0[A-Z0-9]{8}\b/g) || []) tokens.add(m);
      const trimmed = upper.trim();
      if (trimmed.length >= 4 && trimmed.length <= 40) tokens.add(trimmed);
    } else if (Array.isArray(val)) {
      for (const item of val) collect(item);
    } else if (typeof val === 'object') {
      if (val.enabled === false) return;
      for (const v of Object.values(val)) collect(v);
    }
  };
  collect(adsCfg.rules || adsCfg.campaigns || adsCfg.asins || adsCfg.skus || adsCfg);
  return tokens;
}

function isSlowDeliveryRow(s) {
  const vals = [s?.delivery_pin_1_days, s?.delivery_pin_2_days, s?.delivery_pin_3_days].filter(
    (v) => typeof v === 'number' && !Number.isNaN(v)
  );
  return vals.some((d) => d > 4);
}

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
      const wantBadge = req.query?.badge === '1' || String(req.url || '').includes('badge=1');
      if (wantBadge) {
        const bResp = await fetch(
          `${supabaseUrl}/rest/v1/asin_health_snapshots?select=asin&is_hero=eq.true&status=in.(suppressed,inactive)&limit=500`,
          { headers: sbHeaders(serviceKey), cache: 'no-store' }
        );
        if (!bResp.ok) {
          const txt = await bResp.text().catch(() => '');
          if (isMissingTableError(bResp.status, txt)) {
            return res.status(200).json({ ok: true, hero_suppressed_count: 0, migration_required: true });
          }
          return res.status(502).json({ ok: false, error: txt || 'Badge query failed.' });
        }
        const rows = await bResp.json().catch(() => []);
        return res.status(200).json({
          ok: true,
          hero_suppressed_count: Array.isArray(rows) ? rows.length : 0,
        });
      }
      const [cfgResp, snapResp, runResp, jobResp, prevSnapMapRaw, adsCfgRaw] = await Promise.all([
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
        readStorageJson(supabaseUrl, serviceKey, PREV_SNAPSHOTS_OBJECT),
        readStorageJson(supabaseUrl, serviceKey, ADS_CONFIG_OBJECT),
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
      const prevMap = prevSnapMapRaw && typeof prevSnapMapRaw === 'object' ? prevSnapMapRaw : {};
      const adsTokens = buildAdsMatchTokens(adsCfgRaw);

      // Compute 30-day average selling price per ASIN/SKU from oms_orders (15m cached to cut egress)
      let avg30dMap = _avg30dCache.url === supabaseUrl && Date.now() - _avg30dCache.ts < AVG30D_CACHE_TTL_MS
        ? _avg30dCache.map
        : null;
      if (!avg30dMap) {
        avg30dMap = new Map();
        try {
          const sinceIso = new Date(Date.now() - 30 * 86400 * 1000).toISOString();
          const oResp = await fetch(
            `${supabaseUrl}/rest/v1/oms_orders?select=listing_sku_code,product_sku_code,selling_price_per_item,total,qty,channel_name,order_status&order_date=gte.${encodeURIComponent(sinceIso)}&limit=5000`,
            { headers: sbHeaders(serviceKey), cache: 'no-store' }
          );
          if (oResp.ok) {
            const oRows = await oResp.json().catch(() => []);
            const sums = new Map();
            for (const o of Array.isArray(oRows) ? oRows : []) {
              const ch = String(o?.channel_name || '').toLowerCase();
              if (!ch.includes('amazon') && !ch.includes('amz') && !ch.includes('sellerflex')) continue;
              const st = String(o?.order_status || '').toLowerCase();
              if (st.includes('cancel') || st.includes('return')) continue;
              const unitP = Number(o?.selling_price_per_item) || ((Number(o?.total) || 0) / Math.max(1, Number(o?.qty) || 1));
              if (!(unitP > 0)) continue;
              for (const keyRaw of [o?.listing_sku_code, o?.product_sku_code]) {
                const k = String(keyRaw || '').trim().toUpperCase();
                if (!k) continue;
                const cur = sums.get(k) || { sum: 0, count: 0 };
                cur.sum += unitP;
                cur.count += 1;
                sums.set(k, cur);
              }
            }
            for (const [k, v] of sums.entries()) {
              if (v.count > 0) avg30dMap.set(k, Math.round(v.sum / v.count));
            }
            _avg30dCache = { ts: Date.now(), url: supabaseUrl, map: avg30dMap };
          }
        } catch {
          // non-fatal
        }
      }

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

      const rawSnapList = Array.isArray(snapshots) ? snapshots : [];
      const snapList = rawSnapList.map((s) => {
        const asinKey = String(s?.asin || '').trim().toUpperCase();
        const skuKey = String(s?.sku || '').trim().toUpperCase();
        const prev = prevMap[asinKey] || null;
        const currPrice = typeof s?.buy_box_price === 'number' && !Number.isNaN(s.buy_box_price) ? s.buy_box_price : null;
        const prevPrice = prev && typeof prev.buy_box_price === 'number' && !Number.isNaN(prev.buy_box_price) ? prev.buy_box_price : null;
        const priceDelta = currPrice !== null && prevPrice !== null ? Math.round(currPrice - prevPrice) : null;
        const avg30dPrice = avg30dMap.get(asinKey) ?? (skuKey ? avg30dMap.get(skuKey) ?? null : null);

        const pinDelta = (curr, prevVal) =>
          typeof curr === 'number' && typeof prevVal === 'number' ? curr - prevVal : null;
        const statusLow = String(s?.status || '').toLowerCase();
        const sellerNorm = String(s?.buy_box_seller || '').trim();
        const isAtRiskStatus = statusLow === 'out_of_stock' || statusLow === 'suppressed' || statusLow === 'inactive';
        const matchedAds =
          adsTokens.has(asinKey) || (skuKey && adsTokens.has(skuKey));
        const wastingAds = Boolean(s?.is_hero && isAtRiskStatus && matchedAds);

        return {
          ...s,
          buy_box_seller:
            !sellerNorm || /learn more about the seller/i.test(sellerNorm) ? 'Unknown Seller' : sellerNorm,
          prev_price: prevPrice,
          price_delta: priceDelta,
          avg_30d_price: avg30dPrice,
          prev_pin_1_days: prev && typeof prev.delivery_pin_1_days === 'number' ? prev.delivery_pin_1_days : null,
          prev_pin_2_days: prev && typeof prev.delivery_pin_2_days === 'number' ? prev.delivery_pin_2_days : null,
          prev_pin_3_days: prev && typeof prev.delivery_pin_3_days === 'number' ? prev.delivery_pin_3_days : null,
          pin_1_delta: pinDelta(s?.delivery_pin_1_days, prev?.delivery_pin_1_days),
          pin_2_delta: pinDelta(s?.delivery_pin_2_days, prev?.delivery_pin_2_days),
          pin_3_delta: pinDelta(s?.delivery_pin_3_days, prev?.delivery_pin_3_days),
          wasting_ads: wastingAds,
          wasting_ads_reason: wastingAds ? `Hero ${statusLow} with active Ads rule` : '',
        };
      });

      const runList = Array.isArray(runs) ? runs : [];
      const currSuppressed = snapList.filter((s) => s?.status === 'suppressed' || s?.status === 'inactive').length;
      const currLostBb = snapList.filter((s) => s?.buy_box_ours === false).length;
      const currSlow = snapList.filter((s) => isSlowDeliveryRow(s)).length;

      let kpiDeltas = { suppressed: null, lost_bb: null, slow_delivery: null };
      const prevRun = runList.length >= 2 ? runList[1] : null;
      if (prevRun) {
        kpiDeltas.suppressed = currSuppressed - Number(prevRun.suppressed_count || 0);
        kpiDeltas.lost_bb = currLostBb - Number(prevRun.lost_bb_count || 0);
      }
      const prevValues = Object.values(prevMap);
      if (prevValues.length > 0) {
        const prevSlow = prevValues.filter((p) => isSlowDeliveryRow(p)).length;
        kpiDeltas.slow_delivery = currSlow - prevSlow;
      }

      const heroSuppressedCount = snapList.filter(
        (s) => s?.is_hero && (s?.status === 'suppressed' || s?.status === 'inactive')
      ).length;

      return res.status(200).json({
        ok: true,
        config,
        snapshots: snapList,
        latest_run: runList[0] || null,
        runs: runList,
        active_job: Array.isArray(activeJobs) && activeJobs[0] ? activeJobs[0] : null,
        hero_suppressed_count: heroSuppressedCount,
        kpi_deltas: kpiDeltas,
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
