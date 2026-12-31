import { getSupabaseEnv, verifyAuthorizedUser } from './_auth.js';

const SHIPPED_STATUSES = ['Shipped', 'In Transit', 'Delivered'];
const DEFAULT_DRIVE_ROOT = 'G:\\My Drive\\ORDERS\\DAILY_PACKING_SLIPS';
const PAGE_SIZE = 1000;

function sbHeaders(serviceKey, extra = {}) {
  return {
    apikey: serviceKey,
    Authorization: `Bearer ${serviceKey}`,
    'Content-Type': 'application/json',
    ...extra,
  };
}

function normalizeSku(rawSku) {
  let s = String(rawSku || '').trim();
  if (s.includes('|')) {
    s = s.split('|')[0].trim();
  }
  return s;
}

function computeShippedUnits(row) {
  const qty = Math.max(Math.floor(Number(row?.qty) || 0), 0);
  const packQty = Math.max(Math.floor(Number(row?.pack_qty) || 1), 1);
  if (qty <= 0) return 0;
  return qty * packQty;
}

function csvEscape(val) {
  const s = String(val ?? '');
  if (/[",\r\n]/.test(s)) return `"${s.replace(/"/g, '""')}"`;
  return s;
}

function buildCsvContent(skuRows) {
  const lines = ['SKU,QTY'];
  const sorted = [...skuRows].sort((a, b) => String(a.sku).localeCompare(String(b.sku)));
  for (const r of sorted) {
    if (r.sku && r.qty > 0) {
      lines.push(`${csvEscape(r.sku)},${r.qty}`);
    }
  }
  return lines.join('\n') + '\n';
}

function getIstParts(now = new Date()) {
  const fmt = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Kolkata',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  });
  const parts = fmt.formatToParts(now);
  const get = (t) => parts.find((p) => p.type === t)?.value || '00';
  const y = get('year');
  const m = get('month');
  const d = get('day');
  const hh = get('hour') === '24' ? '00' : get('hour');
  const mm = get('minute');
  const ss = get('second');
  return {
    dateIst: `${y}-${m}-${d}`,
    hhmm: `${hh}${mm}`,
    exportId: `ACC-${y}${m}${d}-${hh}${mm}-${ss}`,
    filename: `ACCOUNTING_OUT_${y}-${m}-${d}_${hh}${mm}.csv`,
  };
}

function isMissingTableError(status, bodyText) {
  if (status === 404 && /accounting_exports|accounting_export_items|PGRST205/i.test(bodyText || '')) {
    return true;
  }
  return /PGRST205|does not exist|Could not find the table/i.test(bodyText || '');
}

async function fetchAllExportedIds(supabaseUrl, serviceKey) {
  const exported = new Set();
  for (let offset = 0; offset < 50000; offset += PAGE_SIZE) {
    const resp = await fetch(
      `${supabaseUrl}/rest/v1/accounting_export_items?select=channel_sub_order_id&order=exported_at.desc&limit=${PAGE_SIZE}&offset=${offset}`,
      { headers: sbHeaders(serviceKey), cache: 'no-store' }
    );
    if (!resp.ok) {
      const txt = await resp.text().catch(() => '');
      const err = new Error(txt || `Failed reading accounting_export_items (${resp.status})`);
      err.http = isMissingTableError(resp.status, txt) ? 503 : 502;
      err.code = isMissingTableError(resp.status, txt) ? 'MIGRATION_REQUIRED' : 'DB_ERROR';
      throw err;
    }
    const rows = await resp.json().catch(() => []);
    if (!Array.isArray(rows) || rows.length === 0) break;
    for (const r of rows) {
      if (r?.channel_sub_order_id) exported.add(String(r.channel_sub_order_id).trim());
    }
    if (rows.length < PAGE_SIZE) break;
  }
  return exported;
}

async function fetchPastExports(supabaseUrl, serviceKey, limit = 50) {
  const resp = await fetch(
    `${supabaseUrl}/rest/v1/accounting_exports?select=export_id,created_at,created_by,date_ist,filename,file_path,total_skus,total_qty,order_count,date_range_start,date_range_end,drive_written_at&order=created_at.desc&limit=${limit}`,
    { headers: sbHeaders(serviceKey), cache: 'no-store' }
  );
  if (!resp.ok) {
    const txt = await resp.text().catch(() => '');
    const err = new Error(txt || `Failed reading accounting_exports (${resp.status})`);
    err.http = isMissingTableError(resp.status, txt) ? 503 : 502;
    err.code = isMissingTableError(resp.status, txt) ? 'MIGRATION_REQUIRED' : 'DB_ERROR';
    throw err;
  }
  const rows = await resp.json().catch(() => []);
  return Array.isArray(rows) ? rows : [];
}

async function fetchPendingShippedOrders(supabaseUrl, serviceKey, exportedIds, sinceIso) {
  const statusFilter = SHIPPED_STATUSES.map((s) => `"${s}"`).join(',');
  const pendingItems = [];
  const skuMap = new Map();
  let minDate = null;
  let maxDate = null;

  for (let offset = 0; offset < 20000; offset += PAGE_SIZE) {
    const params = new URLSearchParams({
      select: 'channel_sub_order_id,order_status,product_sku_code,listing_sku_code,pack_qty,qty,shipment_date,order_date',
      order_status: `in.(${statusFilter})`,
      order: 'order_date.desc',
      limit: String(PAGE_SIZE),
      offset: String(offset),
    });
    if (sinceIso) {
      params.append('order_date', `gte.${sinceIso}`);
    }
    const resp = await fetch(`${supabaseUrl}/rest/v1/oms_orders?${params.toString()}`, {
      headers: sbHeaders(serviceKey),
      cache: 'no-store',
    });
    if (!resp.ok) {
      const txt = await resp.text().catch(() => '');
      const err = new Error(txt || `Failed reading oms_orders (${resp.status})`);
      err.http = 502;
      throw err;
    }
    const rows = await resp.json().catch(() => []);
    if (!Array.isArray(rows) || rows.length === 0) break;

    for (const r of rows) {
      const subId = String(r?.channel_sub_order_id || '').trim();
      if (!subId || exportedIds.has(subId)) continue;
      const sku = normalizeSku(r?.product_sku_code || r?.listing_sku_code);
      const units = computeShippedUnits(r);
      if (!sku || units <= 0) continue;

      const shipDt = r?.shipment_date || r?.order_date || null;
      if (shipDt) {
        if (!minDate || shipDt < minDate) minDate = shipDt;
        if (!maxDate || shipDt > maxDate) maxDate = shipDt;
      }
      pendingItems.push({
        channel_sub_order_id: subId,
        sku,
        qty: units,
        order_status: String(r?.order_status || '').trim(),
        shipment_date: shipDt,
      });
      skuMap.set(sku, (skuMap.get(sku) || 0) + units);
    }

    if (rows.length < PAGE_SIZE) break;
  }

  const skuRows = Array.from(skuMap.entries())
    .sort((a, b) => a[0].localeCompare(b[0]))
    .map(([sku, qty]) => ({ sku, qty }));

  return {
    pendingItems,
    skuRows,
    order_count: pendingItems.length,
    total_skus: skuRows.length,
    total_qty: skuRows.reduce((sum, r) => sum + r.qty, 0),
    date_range_start: minDate,
    date_range_end: maxDate,
  };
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

    // GET ?export_id=ACC-...&download=1 -> Re-download a past export CSV
    if (req.method === 'GET' && req.query?.export_id) {
      const exportId = String(req.query.export_id || '').trim();
      if (!/^[A-Za-z0-9_-]{3,64}$/.test(exportId)) {
        return res.status(400).json({ error: 'Invalid export_id.' });
      }
      const resp = await fetch(
        `${supabaseUrl}/rest/v1/accounting_exports?export_id=eq.${encodeURIComponent(exportId)}&select=export_id,filename,csv_content,date_ist,file_path&limit=1`,
        { headers: sbHeaders(serviceKey), cache: 'no-store' }
      );
      if (!resp.ok) {
        const txt = await resp.text().catch(() => '');
        return res.status(isMissingTableError(resp.status, txt) ? 503 : 502).json({
          error: isMissingTableError(resp.status, txt)
            ? 'Run supabase/migrations/012_accounting_exports.sql in Supabase SQL Editor first.'
            : txt || 'Failed reading export record.',
        });
      }
      const rows = await resp.json().catch(() => []);
      const exp = Array.isArray(rows) ? rows[0] : null;
      if (!exp) return res.status(404).json({ error: `Export ${exportId} not found.` });

      const csv = String(exp.csv_content || 'SKU,QTY\n');
      const filename = String(exp.filename || `${exportId}.csv`);
      if (req.query.download === '1' || req.query.download === 'true') {
        res.setHeader('Content-Type', 'text/csv; charset=utf-8');
        res.setHeader('Content-Disposition', `attachment; filename="${filename}"`);
        return res.status(200).send(csv);
      }
      return res.status(200).json({ ok: true, export: exp });
    }

    // GET -> Pending summary + SKU,QTY preview + past exports
    if (req.method === 'GET') {
      const pastExports = await fetchPastExports(supabaseUrl, serviceKey, 50);
      const exportedIds = await fetchAllExportedIds(supabaseUrl, serviceKey);
      const lastExportAt = pastExports[0]?.created_at || null;

      // Safety default: look back 7 days on very first-ever export (or explicit ?since=YYYY-MM-DD),
      // and 30 days once a watermark exists so multi-day gaps never miss orders.
      let sinceIso = '';
      const rawSince = String(req.query?.since || '').trim();
      if (/^\d{4}-\d{2}-\d{2}$/.test(rawSince)) {
        sinceIso = `${rawSince}T00:00:00+05:30`;
      } else if (lastExportAt) {
        const dt = new Date(Date.now() - 30 * 86400000);
        sinceIso = dt.toISOString();
      } else {
        const dt = new Date(Date.now() - 7 * 86400000);
        sinceIso = dt.toISOString();
      }

      const pending = await fetchPendingShippedOrders(supabaseUrl, serviceKey, exportedIds, sinceIso);

      return res.status(200).json({
        ok: true,
        order_count: pending.order_count,
        total_skus: pending.total_skus,
        total_qty: pending.total_qty,
        date_range_start: pending.date_range_start,
        date_range_end: pending.date_range_end,
        last_export_at: lastExportAt,
        since_iso: sinceIso,
        rows: pending.skuRows,
        exports: pastExports,
      });
    }

    // POST -> Atomically create export record, mark rows exported, return CSV for immediate download
    const body = typeof req.body === 'string' ? JSON.parse(req.body || '{}') : req.body || {};
    const pastExports = await fetchPastExports(supabaseUrl, serviceKey, 1);
    const exportedIds = await fetchAllExportedIds(supabaseUrl, serviceKey);
    const lastExportAt = pastExports[0]?.created_at || null;

    let sinceIso = '';
    const rawSince = String(body.since || '').trim();
    if (/^\d{4}-\d{2}-\d{2}$/.test(rawSince)) {
      sinceIso = `${rawSince}T00:00:00+05:30`;
    } else if (lastExportAt) {
      sinceIso = new Date(Date.now() - 30 * 86400000).toISOString();
    } else {
      sinceIso = new Date(Date.now() - 7 * 86400000).toISOString();
    }

    const pending = await fetchPendingShippedOrders(supabaseUrl, serviceKey, exportedIds, sinceIso);
    if (pending.order_count === 0) {
      return res.status(200).json({
        ok: false,
        empty: true,
        error: 'No new shipped orders to export.',
      });
    }

    const { dateIst, exportId, filename } = getIstParts(new Date());
    const drivePath = `${DEFAULT_DRIVE_ROOT}\\${dateIst}\\${filename}`;

    // Prefer atomic transactional RPC if migration 012 installed it
    const rpcResp = await fetch(`${supabaseUrl}/rest/v1/rpc/create_accounting_export`, {
      method: 'POST',
      headers: sbHeaders(serviceKey),
      body: JSON.stringify({
        p_export_id: exportId,
        p_created_by: auth.email || '',
        p_date_ist: dateIst,
        p_filename: filename,
        p_file_path: drivePath,
        p_items: pending.pendingItems,
      }),
    });

    if (rpcResp.ok) {
      const rpcData = await rpcResp.json().catch(() => null);
      if (!rpcData || rpcData.ok === false) {
        return res.status(409).json({
          ok: false,
          error: rpcData?.error || 'Export could not be created (orders may already be exported).',
        });
      }
      return res.status(200).json({
        ok: true,
        export_id: rpcData.export_id,
        date_ist: rpcData.date_ist,
        filename: rpcData.filename,
        file_path: rpcData.file_path,
        order_count: rpcData.order_count,
        total_skus: rpcData.total_skus,
        total_qty: rpcData.total_qty,
        date_range_start: rpcData.date_range_start,
        date_range_end: rpcData.date_range_end,
        csv_content: rpcData.csv_content,
      });
    }

    // Fallback: insert export header + ignore-duplicate watermark items (PK still prevents double-counting)
    const csvContent = buildCsvContent(pending.skuRows);
    const insExp = await fetch(`${supabaseUrl}/rest/v1/accounting_exports`, {
      method: 'POST',
      headers: sbHeaders(serviceKey, { Prefer: 'return=minimal' }),
      body: JSON.stringify({
        export_id: exportId,
        created_by: auth.email || '',
        date_ist: dateIst,
        filename,
        file_path: drivePath,
        total_skus: pending.total_skus,
        total_qty: pending.total_qty,
        order_count: pending.order_count,
        date_range_start: pending.date_range_start,
        date_range_end: pending.date_range_end,
        csv_content: csvContent,
      }),
    });
    if (!insExp.ok) {
      const txt = await insExp.text().catch(() => '');
      return res.status(isMissingTableError(insExp.status, txt) ? 503 : 502).json({
        error: isMissingTableError(insExp.status, txt)
          ? 'Run supabase/migrations/012_accounting_exports.sql in Supabase SQL Editor first.'
          : txt || 'Failed creating accounting export.',
      });
    }

    const itemRows = pending.pendingItems.map((it) => ({ ...it, export_id: exportId }));
    for (let i = 0; i < itemRows.length; i += 500) {
      const chunk = itemRows.slice(i, i + 500);
      const insItems = await fetch(`${supabaseUrl}/rest/v1/accounting_export_items?on_conflict=channel_sub_order_id`, {
        method: 'POST',
        headers: sbHeaders(serviceKey, { Prefer: 'resolution=ignore-duplicates,return=minimal' }),
        body: JSON.stringify(chunk),
      });
      if (!insItems.ok) {
        const errTxt = await insItems.text().catch(() => '');
        // Best-effort cleanup of incomplete header row so orders are not falsely marked exported
        await fetch(`${supabaseUrl}/rest/v1/accounting_exports?export_id=eq.${encodeURIComponent(exportId)}`, {
          method: 'DELETE',
          headers: sbHeaders(serviceKey),
        }).catch(() => {});
        return res.status(502).json({
          ok: false,
          error: 'EXPORT_ITEMS_WRITE_FAILED',
          message: `Failed writing accounting_export_items chunk (HTTP ${insItems.status}): ${errTxt.slice(0, 200)}`,
        });
      }
    }

    return res.status(200).json({
      ok: true,
      export_id: exportId,
      date_ist: dateIst,
      filename,
      file_path: drivePath,
      order_count: pending.order_count,
      total_skus: pending.total_skus,
      total_qty: pending.total_qty,
      date_range_start: pending.date_range_start,
      date_range_end: pending.date_range_end,
      csv_content: csvContent,
    });
  } catch (err) {
    const status = err?.http || 500;
    return res.status(status).json({
      ok: false,
      code: err?.code || 'SERVER_ERROR',
      error: err?.message || 'Unexpected error in accounting-export API.',
    });
  }
}
