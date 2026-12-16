import { BUCKET_NAME, getSupabaseEnv, readBucketJson, verifyAuthorizedUser, writeBucketJson } from './_auth.js';

const GITHUB_REPO = 'adi0718/ehomekart-sales-pulse';
const CONFIG_OBJECT_NAME = 'order_automation_config.json';

function makeDefaultConfig() {
  return {
    sellerflex_dates: { today: true, tomorrow: false, future: false, future_date: '' },
    channels: {
      flex: {
        enabled: true,
        times: ['09:00', '11:00', '13:00', '13:45', '14:15', '14:45', '15:30', '15:45'],
        dates: { today: true, tomorrow: false, future: false, future_date: '' },
      },
      fc: {
        enabled: true,
        times: ['09:00'],
        dates: { today: true, tomorrow: true, future: false, future_date: '' },
      },
      df: {
        enabled: true,
        times: ['09:00', '13:00', '13:45'],
        dates: { today: true, tomorrow: true, future: false, future_date: '' },
      },
      flipkart: {
        enabled: true,
        times: ['09:00', '11:30', '13:45'],
        dates: { today: true, tomorrow: true, future: false, future_date: '' },
      },
    },
    kpi_snapshot: { updated_at: null, sellerflex: {}, oms_new: {} },
    last_ran_slots: {},
    updated_at: null,
    updated_by: null,
  };
}

function mergeConfig(stored) {
  const base = makeDefaultConfig();
  if (!stored || typeof stored !== 'object') return base;
  if (stored.sellerflex_dates && typeof stored.sellerflex_dates === 'object') {
    base.sellerflex_dates = { ...base.sellerflex_dates, ...stored.sellerflex_dates };
  }
  if (stored.channels && typeof stored.channels === 'object') {
    for (const k of ['flex', 'fc', 'df', 'flipkart']) {
      const c = stored.channels[k];
      if (c && typeof c === 'object') {
        base.channels[k] = {
          enabled: c.enabled !== undefined ? Boolean(c.enabled) : base.channels[k].enabled,
          times: Array.isArray(c.times) ? c.times.filter(Boolean).sort() : base.channels[k].times,
          dates: c.dates && typeof c.dates === 'object' ? { ...base.channels[k].dates, ...c.dates } : base.channels[k].dates,
        };
      }
    }
  }
  if (stored.kpi_snapshot && typeof stored.kpi_snapshot === 'object') {
    base.kpi_snapshot = { ...base.kpi_snapshot, ...stored.kpi_snapshot };
  }
  if (stored.last_ran_slots && typeof stored.last_ran_slots === 'object') {
    base.last_ran_slots = stored.last_ran_slots;
  }
  base.updated_at = stored.updated_at || null;
  base.updated_by = stored.updated_by || null;
  return base;
}

function datesToArg(d) {
  const obj = d && typeof d === 'object' ? d : {};
  const list = ['today', 'tomorrow', 'future'].filter((k) => Boolean(obj[k]));
  return {
    dates: list.length ? list.join(',') : 'today',
    future_date: String(obj.future_date || '').trim(),
  };
}

async function dispatchWorkflow(githubPat, workflowFile, inputs = {}) {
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
      body: JSON.stringify({
        ref: 'main',
        ...(Object.keys(inputs).length ? { inputs } : {}),
      }),
    }
  );
  if (resp.status === 204 || resp.ok) {
    return { ok: true };
  }
  const detail = await resp.text().catch(() => '');
  return { ok: false, status: resp.status, detail };
}

export default async function handler(req, res) {
  if (req.method === 'OPTIONS') return res.status(204).end();
  if (req.method !== 'GET' && req.method !== 'POST') {
    return res.status(405).json({ error: 'Method not allowed' });
  }

  const { supabaseUrl, serviceKey, githubPat } = getSupabaseEnv();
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
    const stored = await readBucketJson(supabaseUrl, serviceKey, CONFIG_OBJECT_NAME, null);
    return res.status(200).json({
      ok: true,
      hasGithubPat: Boolean(githubPat),
      hasServiceKey: Boolean(serviceKey),
      bucket: BUCKET_NAME,
      config: mergeConfig(stored),
    });
  }

  const body = typeof req.body === 'string' ? JSON.parse(req.body || '{}') : req.body || {};
  const action = String(body.action || '').trim();

  if (action === 'save_config' || action === 'set_auto_config') {
    const prev = await readBucketJson(supabaseUrl, serviceKey, CONFIG_OBJECT_NAME, null);
    const merged = mergeConfig(prev);
    if (body.sellerflex_dates && typeof body.sellerflex_dates === 'object') {
      merged.sellerflex_dates = { ...merged.sellerflex_dates, ...body.sellerflex_dates };
    }
    if (body.channels && typeof body.channels === 'object') {
      for (const k of ['flex', 'fc', 'df', 'flipkart']) {
        const inc = body.channels[k];
        if (inc && typeof inc === 'object') {
          merged.channels[k] = {
            enabled: inc.enabled !== undefined ? Boolean(inc.enabled) : merged.channels[k].enabled,
            times: Array.isArray(inc.times)
              ? Array.from(new Set(inc.times.map((x) => String(x).trim()).filter(Boolean))).sort()
              : merged.channels[k].times,
            dates:
              inc.dates && typeof inc.dates === 'object'
                ? { ...merged.channels[k].dates, ...inc.dates }
                : merged.channels[k].dates,
          };
        }
      }
    }
    merged.updated_at = new Date().toISOString();
    merged.updated_by = auth.email;
    await writeBucketJson(supabaseUrl, serviceKey, CONFIG_OBJECT_NAME, merged);
    return res.status(200).json({
      ok: true,
      config: merged,
      message: 'Saved order schedule & date settings.',
    });
  }

  if (!githubPat) {
    return res.status(503).json({
      error: 'MISSING_GITHUB_PAT',
      message: 'Add GITHUB_PAT in Vercel Environment Variables to trigger Office PC runs from Web/Phone.',
    });
  }

  if (action === 'sellerflex_activate' || action === 'sellerflex_inspect') {
    const isDry = action === 'sellerflex_inspect';
    const { dates, future_date } = datesToArg(body.sellerflex_dates);
    const result = await dispatchWorkflow(githubPat, 'sellerflex_pick.yml', {
      dry_run: isDry ? 'true' : 'false',
      dates,
      future_date,
      include_prepull: body.sellerflex_dates?.future ? 'true' : 'false',
    });
    if (!result.ok) {
      return res.status(502).json({
        error: 'DISPATCH_FAILED',
        message: `GitHub dispatch failed (${result.status || 'network'}): ${result.detail || 'unknown error'}`,
      });
    }
    return res.status(200).json({
      ok: true,
      action,
      message: isDry
        ? 'Triggered Seller Flex Dry Run on Office PC (~20s).'
        : `Triggered Seller Flex Picklist Activation (${dates}) on Office PC (~25s).`,
    });
  }

  if (action === 'refresh_counts') {
    const result = await dispatchWorkflow(githubPat, 'oms_order_process.yml', {
      channel: 'flex',
      dates: 'today,tomorrow,future',
      future_date: '',
      batch_id: '',
      scan_only: 'true',
      dry_run: 'true',
    });
    if (!result.ok) {
      return res.status(502).json({
        error: 'DISPATCH_FAILED',
        message: `GitHub dispatch failed (${result.status || 'network'}): ${result.detail || 'unknown error'}`,
      });
    }
    return res.status(200).json({
      ok: true,
      action,
      message: 'Refreshing Seller Flex & OMSGuru available order counts on Office PC (~30s)...',
    });
  }

  if (action === 'oms_process') {
    const channel = ['flex', 'df', 'fc', 'flipkart', 'all'].includes(body.channel) ? body.channel : 'flex';
    const { dates, future_date } = datesToArg(body.dates);
    const batchId = String(body.batch_id || '').trim();
    const dryRun = body.dry_run ? 'true' : 'false';
    const result = await dispatchWorkflow(githubPat, 'oms_order_process.yml', {
      channel,
      dates,
      future_date,
      batch_id: batchId,
      scan_only: 'false',
      dry_run: dryRun,
    });
    if (!result.ok) {
      return res.status(502).json({
        error: 'DISPATCH_FAILED',
        message: `GitHub dispatch failed (${result.status || 'network'}): ${result.detail || 'unknown error'}`,
      });
    }
    const chLabel = { flex: 'Amazon Flex', df: 'Amazon DF', fc: 'FirstCry', flipkart: 'Flipkart', all: 'All Channels' }[channel];
    return res.status(200).json({
      ok: true,
      action,
      message: `${dryRun === 'true' ? 'Dry-run check' : 'Instant process'} triggered for ${chLabel} (${dates}) on Office PC (~30s).`,
    });
  }

  if (action === 'oms_sync') {
    const result = await dispatchWorkflow(githubPat, 'oms_sync.yml', { days: '1' });
    if (!result.ok) {
      return res.status(502).json({
        error: 'DISPATCH_FAILED',
        message: `GitHub dispatch failed (${result.status || 'network'}): ${result.detail || 'unknown error'}`,
      });
    }
    return res.status(200).json({
      ok: true,
      action,
      message: 'Triggered OMSGuru + Flipkart + Amazon SC sync & KPI refresh on Office PC (~40s).',
    });
  }

  if (action === 'ads_run') {
    const mode = ['boost', 'portfolio', 'reset'].includes(body.mode) ? body.mode : 'boost';
    const dryRun = body.dry_run ? 'true' : 'false';
    const result = await dispatchWorkflow(githubPat, 'amazon_ads_budget.yml', {
      mode,
      dry_run: dryRun,
    });
    if (!result.ok) {
      return res.status(502).json({
        error: 'DISPATCH_FAILED',
        message: `GitHub dispatch failed (${result.status || 'network'}): ${result.detail || 'unknown error'}`,
      });
    }
    const labels = {
      boost: 'Out-of-Budget Boost (+10% / +6%)',
      portfolio: 'Portfolio Check (+₹300 OOB)',
      reset: 'Midnight Budget Reset (₹100 All Enabled)',
    };
    return res.status(200).json({
      ok: true,
      action,
      message: `Instant override triggered: ${labels[mode]} on Office PC (~30–60s). Live log will update automatically.`,
    });
  }

  return res.status(400).json({ error: `Unknown action: ${action}` });
}
