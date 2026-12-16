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

const WORKFLOW_META = {
  'sellerflex_pick.yml': { label: 'Seller Flex Picklist', category: 'orders' },
  'oms_order_process.yml': { label: 'OMSGuru Order Pack', category: 'orders' },
  'oms_sync.yml': { label: 'Portals & Sales Sync', category: 'orders' },
  'amazon_ads_budget.yml': { label: 'Amazon Ads Bot', category: 'ads' },
  'amazon_relogin.yml': { label: 'Remote Portal Re-Login', category: 'relogin' },
};

async function ghJson(githubPat, path) {
  const resp = await fetch(`https://api.github.com/repos/${GITHUB_REPO}${path}`, {
    headers: {
      Authorization: `Bearer ${githubPat}`,
      Accept: 'application/vnd.github+json',
      'X-GitHub-Api-Version': '2022-11-28',
    },
  });
  if (!resp.ok) return null;
  return resp.json().catch(() => null);
}

async function fetchLiveWorkflowRuns(githubPat) {
  if (!githubPat) return { runs: [], runners: [] };
  try {
    const [runsData, runnersData] = await Promise.all([
      ghJson(githubPat, '/actions/runs?per_page=30'),
      ghJson(githubPat, '/actions/runners'),
    ]);

    const runners = Array.isArray(runnersData?.runners)
      ? runnersData.runners.map((rn) => ({
          name: rn.name,
          status: rn.status,
          busy: Boolean(rn.busy),
        }))
      : [];

    const nowMs = Date.now();
    const rawRuns = Array.isArray(runsData?.workflow_runs) ? runsData.workflow_runs : [];
    const relevant = [];
    for (const r of rawRuns) {
      const wfFile = String(r.path || '').split('/').pop() || '';
      const meta = WORKFLOW_META[wfFile];
      if (!meta) continue;
      relevant.push({ r, wfFile, meta });
      if (relevant.length >= 8) break;
    }

    const detailCandidates = relevant
      .filter(
        ({ r }) =>
          r.status !== 'completed' || nowMs - new Date(r.updated_at || r.created_at).getTime() < 3 * 60 * 1000
      )
      .slice(0, 4);
    const detailMap = new Map();
    await Promise.all(
      detailCandidates.map(async ({ r }) => {
        const jobsData = await ghJson(githubPat, `/actions/runs/${r.id}/jobs`);
        const job = Array.isArray(jobsData?.jobs) ? jobsData.jobs[0] : null;
        if (!job) return;
        const rawSteps = Array.isArray(job.steps) ? job.steps : [];
        const userSteps = rawSteps
          .filter((st) => {
            const nm = String(st.name || '');
            return nm !== 'Set up job' && nm !== 'Complete job' && !nm.startsWith('Post ');
          })
          .map((st) => ({
            name: st.name,
            status: st.status,
            conclusion: st.conclusion || null,
          }));
        const runningStep = userSteps.find((st) => st.status === 'in_progress');
        const completedCount = userSteps.filter((st) => st.status === 'completed').length;
        detailMap.set(r.id, {
          runner_name: job.runner_name || null,
          steps: userSteps,
          completed_steps: completedCount,
          total_steps: userSteps.length,
          current_step:
            runningStep?.name ||
            (userSteps.length && completedCount === userSteps.length
              ? 'Finished'
              : userSteps[completedCount]?.name || null),
        });
      })
    );

    const runs = relevant.map(({ r, wfFile, meta }) => {
      const detail = detailMap.get(r.id) || null;
      return {
        id: r.id,
        workflow: wfFile,
        label: meta.label,
        category: meta.category,
        display_title: r.display_title || r.name || meta.label,
        status: r.status,
        conclusion: r.conclusion || null,
        event: r.event,
        created_at: r.created_at,
        updated_at: r.updated_at,
        run_started_at: r.run_started_at || r.created_at,
        html_url: r.html_url,
        runner_name: detail?.runner_name || null,
        current_step: detail?.current_step || null,
        completed_steps: detail?.completed_steps ?? 0,
        total_steps: detail?.total_steps ?? 0,
        steps: detail?.steps || [],
      };
    });

    return { runs, runners };
  } catch {
    return { runs: [], runners: [] };
  }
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
    const reqUrl = String(req.url || '');
    const wantLiveRuns = req.query?.live_runs === '1' || reqUrl.includes('live_runs=1');
    const runsOnly = req.query?.runs_only === '1' || reqUrl.includes('runs_only=1');
    if (wantLiveRuns) {
      const [live, stored] = await Promise.all([
        fetchLiveWorkflowRuns(githubPat),
        runsOnly ? Promise.resolve(null) : readBucketJson(supabaseUrl, serviceKey, CONFIG_OBJECT_NAME, null),
      ]);
      return res.status(200).json({
        ok: true,
        hasGithubPat: Boolean(githubPat),
        hasServiceKey: Boolean(serviceKey),
        bucket: BUCKET_NAME,
        runs: live.runs,
        runners: live.runners,
        serverTime: new Date().toISOString(),
        ...(runsOnly ? {} : { config: mergeConfig(stored) }),
      });
    }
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
      workflow: 'sellerflex_pick.yml',
      dispatchedAt: new Date().toISOString(),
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
      workflow: 'oms_order_process.yml',
      dispatchedAt: new Date().toISOString(),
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
      workflow: 'oms_order_process.yml',
      dispatchedAt: new Date().toISOString(),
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
      workflow: 'oms_sync.yml',
      dispatchedAt: new Date().toISOString(),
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
      workflow: 'amazon_ads_budget.yml',
      dispatchedAt: new Date().toISOString(),
      message: `Instant override triggered: ${labels[mode]} on Office PC (~30–60s). Live log will update automatically.`,
    });
  }

  return res.status(400).json({ error: `Unknown action: ${action}` });
}
