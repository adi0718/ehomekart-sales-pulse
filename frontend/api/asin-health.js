import { getSupabaseEnv, verifyAuthorizedUser } from './_auth.js';

const DEFAULT_PINCODES = [
  { label: 'Delhi', pin: '110008' },
  { label: 'Mumbai', pin: '400001' },
  { label: 'Bangalore', pin: '560001' },
];
const DEFAULT_SELLERS = ['ARK Traders', 'eHomeKart', 'RK World Infocom Pvt Ltd'];
const STORAGE_BUCKET = 'bot-sessions';
const PREV_SNAPSHOTS_OBJECT = 'asin_health_prev_snapshots.json';
const ASIN_RE = /\b(B0[A-Z0-9]{8})\b/i;

const STORAGE_CACHE_TTL_MS = 5 * 60 * 1000;
const CATALOG_CACHE_TTL_MS = 15 * 60 * 1000;
const _storageCache = new Map();
let _enrichmentCache = { ts: 0, url: '', data: null };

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

function isRealImageUrl(url) {
  const s = String(url || '').trim();
  return Boolean(s && /^https?:\/\//i.test(s) && !s.includes('placehold.co'));
}

async function fetchEnrichment(supabaseUrl, serviceKey, heroCount) {
  if (_enrichmentCache.url === supabaseUrl && _enrichmentCache.data && Date.now() - _enrichmentCache.ts < CATALOG_CACHE_TTL_MS) {
    return _enrichmentCache.data;
  }

  const hdr = sbHeaders(serviceKey);
  const sinceIso = new Date(Date.now() - 30 * 86400 * 1000).toISOString();

  // Fetch sku_mapping (974 rows), sku_catalog (358 rows), and paginated 30d oms_orders (~3.3k rows)
  const [smResp, catResp] = await Promise.all([
    fetch(`${supabaseUrl}/rest/v1/sku_mapping?select=channel_sku,fsn,base_ek_sku&limit=3000`, {
      headers: hdr,
      cache: 'no-store',
    }).catch(() => null),
    fetch(`${supabaseUrl}/rest/v1/sku_catalog?select=product_sku_code,display_name,image_url&limit=2000`, {
      headers: hdr,
      cache: 'no-store',
    }).catch(() => null),
  ]);

  const skuToAsin = new Map();
  if (smResp && smResp.ok) {
    const smRows = await smResp.json().catch(() => []);
    for (const r of Array.isArray(smRows) ? smRows : []) {
      const fsn = String(r?.fsn || '').trim().toUpperCase();
      const csku = String(r?.channel_sku || '').trim().toUpperCase();
      if (ASIN_RE.test(fsn) && csku) skuToAsin.set(csku, fsn);
    }
  }

  const catalogBySku = new Map();
  if (catResp && catResp.ok) {
    const catRows = await catResp.json().catch(() => []);
    for (const r of Array.isArray(catRows) ? catRows : []) {
      const k = String(r?.product_sku_code || '').trim().toUpperCase();
      if (!k) continue;
      catalogBySku.set(k, {
        display_name: String(r?.display_name || '').trim(),
        image_url: isRealImageUrl(r?.image_url) ? String(r.image_url).trim() : '',
      });
    }
  }

  // Paginate ALL 30d oms_orders (PostgREST caps each call at 1000 rows)
  const allOrders = [];
  for (let offset = 0; offset < 6000; offset += 1000) {
    const r = await fetch(
      `${supabaseUrl}/rest/v1/oms_orders?select=channel_name,order_status,order_date,product_sku_code,listing_sku_code,channel_sku_raw,product_name,qty,pack_qty,selling_price_per_item,total&order_date=gte.${encodeURIComponent(sinceIso)}&order=order_date.desc&limit=1000&offset=${offset}`,
      { headers: hdr, cache: 'no-store' }
    ).catch(() => null);
    if (!r || !r.ok) break;
    const chunk = await r.json().catch(() => []);
    if (!Array.isArray(chunk) || chunk.length === 0) break;
    allOrders.push(...chunk);
    if (chunk.length < 1000) break;
  }

  const byAsin = new Map();
  const avgBySku = new Map();

  for (const o of allOrders) {
    const ch = String(o?.channel_name || '').toLowerCase();
    if (!ch.includes('amazon') && !ch.includes('amz') && !ch.includes('sellerflex') && !ch.includes('seller flex')) {
      continue;
    }
    const st = String(o?.order_status || '').toLowerCase();
    if (st.includes('cancel') || st.includes('return') || st.includes('rto') || st.includes('refund')) {
      continue;
    }
    const isDf = ch.includes('direct') || /\bdf\b/.test(ch);
    const ls = String(o?.listing_sku_code || '').trim().toUpperCase();
    const raw = String(o?.channel_sku_raw || '').trim().toUpperCase();
    const ps = String(o?.product_sku_code || '').trim().toUpperCase();
    const baseSku = ps.includes('|') ? ps.split('|')[0].trim() : ps;

    const unitQty = Math.max(0, Number(o?.qty) || 0);
    const packQty = Math.max(1, Number(o?.pack_qty) || 1);
    const lineTotal = Number(o?.total) || 0;
    const unitPrice = Number(o?.selling_price_per_item) || (unitQty > 0 ? lineTotal / unitQty : 0);

    if (unitPrice > 0) {
      for (const k of [baseSku, ls]) {
        if (!k) continue;
        const cur = avgBySku.get(k) || { sum: 0, count: 0 };
        cur.sum += unitPrice;
        cur.count += 1;
        avgBySku.set(k, cur);
      }
    }

    const lsAsin = ASIN_RE.exec(ls)?.[1]?.toUpperCase();
    const rawAsin = ASIN_RE.exec(raw)?.[1]?.toUpperCase();
    const asin = lsAsin || rawAsin || skuToAsin.get(ls) || skuToAsin.get(raw) || skuToAsin.get(ps) || '';
    if (!asin) continue;

    let entry = byAsin.get(asin);
    if (!entry) {
      entry = {
        asin,
        sku: baseSku || ls || '',
        title: String(o?.product_name || '').trim(),
        revenue_30d: 0,
        flex_revenue_30d: 0,
        df_revenue_30d: 0,
        units_30d: 0,
        orders_30d: 0,
        flex_orders: 0,
        df_orders: 0,
        price_sum: 0,
        price_count: 0,
      };
      byAsin.set(asin, entry);
    }
    entry.revenue_30d += lineTotal;
    if (isDf) {
      entry.df_revenue_30d += lineTotal;
      entry.df_orders += 1;
    } else {
      entry.flex_revenue_30d += lineTotal;
      entry.flex_orders += 1;
    }
    entry.units_30d += unitQty * packQty > 0 ? unitQty : 0;
    entry.orders_30d += 1;
    if (unitPrice > 0) {
      entry.price_sum += unitPrice;
      entry.price_count += 1;
    }
    if (!entry.sku && (baseSku || ls)) entry.sku = baseSku || ls;
    if (!entry.title && o?.product_name) entry.title = String(o.product_name).trim();
  }

  // Rank true Hero Top N across BOTH Flex (Seller Central) and DF (RK World)
  const rankedList = Array.from(byAsin.values()).sort((a, b) => {
    if (b.revenue_30d !== a.revenue_30d) return b.revenue_30d - a.revenue_30d;
    if (b.units_30d !== a.units_30d) return b.units_30d - a.units_30d;
    return a.asin.localeCompare(b.asin);
  });

  const cap = Math.max(10, Number(heroCount) || 100);
  const rankMap = new Map();
  rankedList.forEach((item, idx) => {
    const rank = idx + 1;
    const channel_tag = item.flex_orders > 0 && item.df_orders > 0 ? 'both' : item.flex_orders > 0 ? 'flex' : 'df';
    const avg_30d_price = item.price_count > 0 ? Math.round(item.price_sum / item.price_count) : null;
    rankMap.set(item.asin, {
      ...item,
      revenue_30d: Math.round(item.revenue_30d),
      flex_revenue_30d: Math.round(item.flex_revenue_30d),
      df_revenue_30d: Math.round(item.df_revenue_30d),
      channel_tag,
      avg_30d_price,
      is_hero: rank <= cap,
      hero_rank: rank <= cap ? rank : null,
    });
  });

  const data = {
    rankMap,
    topHeroAsins: rankedList.slice(0, cap).map((x) => x.asin),
    catalogBySku,
    avgBySku: new Map(Array.from(avgBySku.entries()).map(([k, v]) => [k, Math.round(v.sum / v.count)])),
    orders_scanned: allOrders.length,
    sku_mappings_loaded: skuToAsin.size,
  };
  _enrichmentCache = { ts: Date.now(), url: supabaseUrl, data };
  return data;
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

      const [cfgResp, snapResp, runResp, jobResp, prevSnapMapRaw] = await Promise.all([
        fetch(`${supabaseUrl}/rest/v1/asin_health_config?id=eq.1&select=*&limit=1`, {
          headers: sbHeaders(serviceKey),
          cache: 'no-store',
        }),
        fetch(
          `${supabaseUrl}/rest/v1/asin_health_snapshots?select=*&order=asin.asc&limit=3000`,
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
      const activeJob = Array.isArray(activeJobs) && activeJobs[0] ? activeJobs[0] : null;
      const prevMap = prevSnapMapRaw && typeof prevSnapMapRaw === 'object' ? prevSnapMapRaw : {};

      // Fetch live progress for active job's ops_runs row (so UI shows live progress bar)
      let activeRunProgress = null;
      if (activeJob && activeJob.id) {
        try {
          const pr = await fetch(
            `${supabaseUrl}/rest/v1/ops_runs?job_id=eq.${activeJob.id}&select=id,status,current_step,heartbeat_at,progress_json&order=id.desc&limit=1`,
            { headers: sbHeaders(serviceKey), cache: 'no-store' }
          );
          if (pr.ok) {
            const prRows = await pr.json().catch(() => []);
            if (Array.isArray(prRows) && prRows[0]) activeRunProgress = prRows[0];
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

      const enrichment = await fetchEnrichment(supabaseUrl, serviceKey, config.hero_count);
      const { rankMap, topHeroAsins, catalogBySku, avgBySku } = enrichment;

      const lookupCatalog = (skuRaw) => {
        const k = String(skuRaw || '').trim().toUpperCase();
        if (!k) return null;
        const base = k.includes('|') ? k.split('|')[0].trim() : k;
        return catalogBySku.get(k) || catalogBySku.get(base) || null;
      };

      const rawSnapByAsin = new Map();
      for (const s of Array.isArray(snapshots) ? snapshots : []) {
        const asinKey = String(s?.asin || '').trim().toUpperCase();
        if (asinKey) rawSnapByAsin.set(asinKey, s);
      }

      // Union: all scanned snapshots + all TRUE Hero Top 100 ASINs from oms_orders + sku_mapping
      const allAsins = new Set([...rawSnapByAsin.keys(), ...topHeroAsins]);
      const items = [];

      for (const asinKey of allAsins) {
        const s = rawSnapByAsin.get(asinKey) || null;
        const rankInfo = rankMap.get(asinKey) || null;
        const skuVal = String(rankInfo?.sku || s?.sku || '').trim();
        const skuKey = skuVal.toUpperCase();
        const cat = lookupCatalog(skuKey);
        const prevRaw = prevMap[asinKey] || null;
        const prevValid =
          prevRaw && (prevRaw.buy_box_price !== null || prevRaw.delivery_pin_1_days !== null) ? prevRaw : null;

        const rawSeller = String(s?.buy_box_seller || '').trim();
        const isJunkSeller = !rawSeller || /learn more about the seller/i.test(rawSeller);
        const cleanSeller = isJunkSeller ? 'Unknown Seller' : rawSeller;
        // Never report a false Lost Buy Box solely from a stale "Learn more about the seller" tooltip row
        const buyBoxOurs =
          s && s.status === 'active' && !isJunkSeller
            ? typeof s.buy_box_ours === 'boolean'
              ? s.buy_box_ours
              : null
            : null;

        const currPrice =
          s && typeof s.buy_box_price === 'number' && !Number.isNaN(s.buy_box_price) ? s.buy_box_price : null;
        const prevPrice =
          prevValid && typeof prevValid.buy_box_price === 'number' && !Number.isNaN(prevValid.buy_box_price)
            ? prevValid.buy_box_price
            : null;
        const priceDelta = currPrice !== null && prevPrice !== null ? Math.round(currPrice - prevPrice) : null;
        const avg30dPrice = rankInfo?.avg_30d_price ?? (skuKey ? avgBySku.get(skuKey) ?? null : null);

        const pinDelta = (curr, prevVal) =>
          typeof curr === 'number' && typeof prevVal === 'number' ? curr - prevVal : null;

        items.push({
          asin: asinKey,
          sku: skuVal || asinKey,
          title: String(cat?.display_name || s?.title || rankInfo?.title || '').trim(),
          image_url: cat?.image_url || '',
          scanned: Boolean(s),
          is_hero: Boolean(rankInfo?.is_hero),
          hero_rank: rankInfo?.hero_rank ?? null,
          channel_tag: rankInfo?.channel_tag || 'df',
          revenue_30d: rankInfo?.revenue_30d ?? 0,
          flex_revenue_30d: rankInfo?.flex_revenue_30d ?? 0,
          df_revenue_30d: rankInfo?.df_revenue_30d ?? 0,
          units_30d: rankInfo?.units_30d ?? 0,
          orders_30d: rankInfo?.orders_30d ?? 0,
          status: s ? String(s.status || 'active') : 'unscanned',
          suppression_reason: String(s?.suppression_reason || ''),
          buy_box_price: currPrice,
          buy_box_seller: s ? cleanSeller : '',
          buy_box_ours: buyBoxOurs,
          delivery_pin_1_days: s?.delivery_pin_1_days ?? null,
          delivery_pin_1_text: String(s?.delivery_pin_1_text || ''),
          delivery_pin_2_days: s?.delivery_pin_2_days ?? null,
          delivery_pin_2_text: String(s?.delivery_pin_2_text || ''),
          delivery_pin_3_days: s?.delivery_pin_3_days ?? null,
          delivery_pin_3_text: String(s?.delivery_pin_3_text || ''),
          scan_type: String(s?.scan_type || ''),
          scanned_at: s?.scanned_at || null,
          prev_price: prevPrice,
          price_delta: priceDelta,
          avg_30d_price: avg30dPrice,
          prev_pin_1_days: prevValid?.delivery_pin_1_days ?? null,
          prev_pin_2_days: prevValid?.delivery_pin_2_days ?? null,
          prev_pin_3_days: prevValid?.delivery_pin_3_days ?? null,
          pin_1_delta: pinDelta(s?.delivery_pin_1_days, prevValid?.delivery_pin_1_days),
          pin_2_delta: pinDelta(s?.delivery_pin_2_days, prevValid?.delivery_pin_2_days),
          pin_3_delta: pinDelta(s?.delivery_pin_3_days, prevValid?.delivery_pin_3_days),
        });
      }

      // Default sort: Hero rank ascending, then 30d revenue descending
      items.sort((a, b) => {
        const ra = a.hero_rank ?? 999999;
        const rb = b.hero_rank ?? 999999;
        if (ra !== rb) return ra - rb;
        if (b.revenue_30d !== a.revenue_30d) return b.revenue_30d - a.revenue_30d;
        return a.asin.localeCompare(b.asin);
      });

      const runList = Array.isArray(runs) ? runs : [];
      const heroItems = items.filter((i) => i.is_hero);
      const heroScannedCount = heroItems.filter((i) => i.scanned).length;
      const heroFlexCount = heroItems.filter((i) => i.channel_tag === 'flex').length;
      const heroDfCount = heroItems.filter((i) => i.channel_tag === 'df').length;
      const heroBothCount = heroItems.filter((i) => i.channel_tag === 'both').length;

      const heroSuppressedCount = items.filter(
        (s) => s.is_hero && (s.status === 'suppressed' || s.status === 'inactive')
      ).length;

      // Honest deltas ONLY when previous snapshot map actually holds real scanned values
      const validPrevEntries = Object.values(prevMap).filter(
        (p) => p && (p.buy_box_price !== null || p.delivery_pin_1_days !== null)
      );
      const kpiDeltas = { suppressed: null, lost_bb: null, slow_delivery: null };
      if (validPrevEntries.length >= 10) {
        let prevSlow = 0;
        let currSlowOverlap = 0;
        for (const s of items) {
          const p = prevMap[s.asin];
          if (!p || (p.buy_box_price === null && p.delivery_pin_1_days === null)) continue;
          if (isSlowDeliveryRow(p)) prevSlow++;
          if (isSlowDeliveryRow(s)) currSlowOverlap++;
        }
        kpiDeltas.slow_delivery = currSlowOverlap - prevSlow;
      }

      return res.status(200).json({
        ok: true,
        config,
        snapshots: items,
        latest_run: runList[0] || null,
        runs: runList,
        active_job: activeJob,
        active_run_progress: activeRunProgress,
        hero_suppressed_count: heroSuppressedCount,
        hero_coverage: {
          total: heroItems.length,
          scanned: heroScannedCount,
          pending: heroItems.length - heroScannedCount,
          flex: heroFlexCount,
          df: heroDfCount,
          both: heroBothCount,
          orders_scanned: enrichment.orders_scanned,
          sku_mappings_loaded: enrichment.sku_mappings_loaded,
        },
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
        message: `Queued ${scanType === 'full' ? 'Full ASIN' : 'Hero Top 100 (Flex + DF)'} scan at lowest queue priority.`,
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
