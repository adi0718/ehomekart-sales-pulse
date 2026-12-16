import { BUCKET_NAME, getSupabaseEnv, readBucketJson, verifyAuthorizedUser, writeBucketJson } from './_auth.js';

const GITHUB_REPO = 'adi0718/ehomekart-sales-pulse';
const CONFIG_OBJECT_NAME = 'order_automation_config.json';

const DEFAULT_CONFIG = {
  auto_enabled: true,
  include_prepull: false,
  schedule_label: 'Every 30 min (9:30 AM – 8:00 PM IST)',
  updated_at: null,
  updated_by: null,
};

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
    const stored = await readBucketJson(supabaseUrl, serviceKey, CONFIG_OBJECT_NAME, DEFAULT_CONFIG);
    return res.status(200).json({
      ok: true,
      hasGithubPat: Boolean(githubPat),
      hasServiceKey: Boolean(serviceKey),
      bucket: BUCKET_NAME,
      config: { ...DEFAULT_CONFIG, ...(stored || {}) },
    });
  }

  const body = typeof req.body === 'string' ? JSON.parse(req.body || '{}') : req.body || {};
  const action = String(body.action || '').trim();

  if (action === 'set_auto_config') {
    const prev = await readBucketJson(supabaseUrl, serviceKey, CONFIG_OBJECT_NAME, DEFAULT_CONFIG);
    const nextConfig = {
      ...DEFAULT_CONFIG,
      ...(prev || {}),
      ...(body.auto_enabled !== undefined ? { auto_enabled: Boolean(body.auto_enabled) } : {}),
      ...(body.include_prepull !== undefined ? { include_prepull: Boolean(body.include_prepull) } : {}),
      updated_at: new Date().toISOString(),
      updated_by: auth.email,
    };
    await writeBucketJson(supabaseUrl, serviceKey, CONFIG_OBJECT_NAME, nextConfig);
    return res.status(200).json({
      ok: true,
      config: nextConfig,
      message: nextConfig.auto_enabled
        ? 'Automatic 30-minute order processing schedule enabled.'
        : 'Automatic schedule paused (manual triggers still work anytime).',
    });
  }

  if (!githubPat) {
    return res.status(503).json({
      error: 'MISSING_GITHUB_PAT',
      message: 'Add GITHUB_PAT in Vercel Environment Variables to trigger Office PC runs from Web/Phone.',
    });
  }

  const includePrepull = body.include_prepull ? 'true' : 'false';
  const dryRun = body.dry_run ? 'true' : 'false';

  if (action === 'sellerflex_inspect' || action === 'sellerflex_activate') {
    const isDry = action === 'sellerflex_inspect';
    const result = await dispatchWorkflow(githubPat, 'sellerflex_pick.yml', {
      dry_run: isDry ? 'true' : 'false',
      include_prepull: includePrepull,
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
        ? 'Triggered Seller Flex Inspect (Dry Run) on Office PC. Live status will update in ~15–30s.'
        : 'Triggered Seller Flex Picklist Activation on Office PC. Live status will update in ~20–40s.',
    });
  }

  if (action === 'oms_process') {
    const channel = ['flex', 'df', 'firstcry'].includes(body.channel) ? body.channel : 'flex';
    const batchId = String(body.batch_id || '').trim();
    const result = await dispatchWorkflow(githubPat, 'oms_order_process.yml', {
      channel,
      batch_id: batchId,
      activate_sellerflex: 'false',
      include_prepull: 'false',
      dry_run: dryRun,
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
      message: batchId
        ? `Triggered OMSGuru Pack & Dispatch for Batch ${batchId} on Office PC.`
        : 'Triggered OMSGuru pending batch Pack, Dispatch & Bulk Slip save on Office PC.',
    });
  }

  if (action === 'run_full_pipeline') {
    const result = await dispatchWorkflow(githubPat, 'oms_order_process.yml', {
      channel: 'flex',
      batch_id: '',
      activate_sellerflex: 'true',
      include_prepull: includePrepull,
      dry_run: dryRun,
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
      message: 'Triggered Full Auto Pipeline (Seller Flex Pick -> OMSGuru Pack & Dispatch -> Timestamped Drive Slips) on Office PC.',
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
      message: 'Triggered OMSGuru + Flipkart + Amazon SC order sync on Office PC.',
    });
  }

  return res.status(400).json({ error: `Unknown action: ${action}` });
}
