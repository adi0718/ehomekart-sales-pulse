import { BUCKET_NAME, getSupabaseEnv, readBucketJson, verifyAuthorizedUser, writeBucketJson } from './_auth.js';

const GITHUB_REPO = 'adi0718/ehomekart-sales-pulse';
const CONFIG_OBJECT_NAME = 'order_automation_config.json';
const SCHEDULES_OBJECT_NAME = 'order_schedules.json';
const KPI_SELLERFLEX_OBJECT_NAME = 'kpi_sellerflex.json';
const KPI_OMS_OBJECT_NAME = 'kpi_oms_new.json';
const LAST_RAN_OBJECT_NAME = 'last_ran_slots.json';
const ORDERS_ONLY_OBJECT_NAME = 'orders_only_mode.json';

// Lightweight warm-instance TTL caches to slash Supabase Storage egress.
const _bucketCache = new Map();
async function readBucketJsonCached(supabaseUrl, serviceKey, objectName, ttlMs = 20000) {
  const now = Date.now();
  const key = `${supabaseUrl}|${objectName}`;
  const hit = _bucketCache.get(key);
  if (hit && now - hit.ts < ttlMs) return hit.data;
  const data = await readBucketJson(supabaseUrl, serviceKey, objectName);
  _bucketCache.set(key, { ts: now, data });
  return data;
}

function makeDefaultConfig() {
  return {
    sellerflex_dates: { today: true, tomorrow: false, future: false, future_date: '' },
    channels: {
      flex: {
        enabled: false,
        times: ['09:00', '11:00', '13:00', '13:45', '14:15', '14:45', '15:30', '15:45'],
        dates: { today: true, tomorrow: false, future: false, future_date: '' },
      },
      fc: {
        enabled: false,
        times: ['09:05'],
        dates: { today: true, tomorrow: true, future: false, future_date: '' },
      },
      df: {
        enabled: false,
        times: ['09:10', '13:00', '13:45'],
        dates: { today: true, tomorrow: true, future: false, future_date: '' },
      },
      flipkart: {
        enabled: false,
        times: ['09:15', '11:30', '13:45'],
        dates: { today: true, tomorrow: true, future: false, future_date: '' },
      },
    },
    kpi_snapshot: { updated_at: null, sellerflex: {}, oms_new: {} },
    last_ran_slots: {},
    updated_at: null,
    updated_by: null,
  };
}

function extractSlotTime(entry) {
  if (entry && typeof entry === 'object') return String(entry.time || '').trim();
  return String(entry || '').trim();
}

function normalizeScheduleSlots(arr) {
  if (!Array.isArray(arr)) return [];
  const byTime = new Map();
  for (const raw of arr) {
    const isObj = raw && typeof raw === 'object';
    const t = extractSlotTime(raw);
    if (!t) continue;
    if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(t)) {
      const err = new Error(`Invalid time slot "${t}" (expected HH:MM 24h format).`);
      err.http = 400;
      throw err;
    }
    if (!isObj) {
      byTime.set(t, t);
      continue;
    }
    const rawScope = String(raw.scope || '').trim().toLowerCase();
    const hasFlags = 'today' in raw || 'tomorrow' in raw || 'future' in raw;
    if (rawScope === 'today') {
      byTime.set(t, { time: t, scope: 'today' });
    } else if (['today_tomorrow', 'today+tomorrow', 'today+tmr', 'today_tmr', 'today,tomorrow'].includes(rawScope)) {
      byTime.set(t, { time: t, scope: 'today_tomorrow' });
    } else if (['all', 'today_tomorrow_future', 'today+tomorrow+future', 'today,tomorrow,future'].includes(rawScope)) {
      byTime.set(t, { time: t, scope: 'all' });
    } else if (hasFlags) {
      const td = Boolean(raw.today);
      const tm = Boolean(raw.tomorrow);
      const fu = Boolean(raw.future);
      if (td && !tm && !fu) byTime.set(t, { time: t, scope: 'today' });
      else if (td && tm && !fu) byTime.set(t, { time: t, scope: 'today_tomorrow' });
      else if (td && tm && fu) byTime.set(t, { time: t, scope: 'all' });
      else if (!td && !tm && !fu) byTime.set(t, t);
      else byTime.set(t, { time: t, today: td, tomorrow: tm, future: fu });
    } else {
      // 'default' or empty scope -> plain string for backward compatibility
      byTime.set(t, t);
    }
  }
  return Array.from(byTime.entries())
    .sort((a, b) => a[0].localeCompare(b[0]))
    .map(([, v]) => v);
}

function sortScheduleSlotsSafe(arr) {
  if (!Array.isArray(arr)) return [];
  return arr
    .filter((entry) => Boolean(extractSlotTime(entry)))
    .sort((a, b) => extractSlotTime(a).localeCompare(extractSlotTime(b)));
}

function mergeConfig(stored, split = {}) {
  const base = makeDefaultConfig();
  if (stored && typeof stored === 'object') {
    if (stored.sellerflex_dates && typeof stored.sellerflex_dates === 'object') {
      base.sellerflex_dates = { ...base.sellerflex_dates, ...stored.sellerflex_dates };
    }
    if (stored.channels && typeof stored.channels === 'object') {
      for (const k of ['flex', 'fc', 'df', 'flipkart']) {
        const c = stored.channels[k];
        if (c && typeof c === 'object') {
          base.channels[k] = {
            enabled: c.enabled !== undefined ? Boolean(c.enabled) : base.channels[k].enabled,
            times: Array.isArray(c.times) ? sortScheduleSlotsSafe(c.times) : base.channels[k].times,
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
  }

  const sched = split.schedules;
  if (sched && typeof sched === 'object') {
    if (sched.sellerflex_dates && typeof sched.sellerflex_dates === 'object') {
      base.sellerflex_dates = { ...base.sellerflex_dates, ...sched.sellerflex_dates };
    }
    if (sched.channels && typeof sched.channels === 'object') {
      for (const k of ['flex', 'fc', 'df', 'flipkart']) {
        const c = sched.channels[k];
        if (c && typeof c === 'object') {
          base.channels[k] = {
            enabled: c.enabled !== undefined ? Boolean(c.enabled) : base.channels[k].enabled,
            times: Array.isArray(c.times) ? sortScheduleSlotsSafe(c.times) : base.channels[k].times,
            dates: c.dates && typeof c.dates === 'object' ? { ...base.channels[k].dates, ...c.dates } : base.channels[k].dates,
          };
        }
      }
    }
    if (sched.updated_at) base.updated_at = sched.updated_at;
    if (sched.updated_by) base.updated_by = sched.updated_by;
  }

  if (split.kpiSf && typeof split.kpiSf === 'object' && Object.keys(split.kpiSf).length) {
    base.kpi_snapshot = {
      ...base.kpi_snapshot,
      updated_at: split.kpiSf.updated_at || base.kpi_snapshot.updated_at,
      sellerflex: split.kpiSf,
    };
  }
  if (split.kpiOms && typeof split.kpiOms === 'object' && Object.keys(split.kpiOms).length) {
    base.kpi_snapshot = {
      ...base.kpi_snapshot,
      updated_at: split.kpiOms.updated_at || base.kpi_snapshot.updated_at,
      oms_new: split.kpiOms.data || split.kpiOms.oms_new || split.kpiOms,
    };
  }
  if (split.lastRan && typeof split.lastRan === 'object' && Object.keys(split.lastRan).length) {
    base.last_ran_slots = { ...base.last_ran_slots, ...split.lastRan };
  }
  return base;
}

function fetchWithTimeout(url, options = {}, timeoutMs = 8000) {
  const signal =
    typeof AbortSignal !== 'undefined' && typeof AbortSignal.timeout === 'function'
      ? AbortSignal.timeout(timeoutMs)
      : undefined;
  return fetch(url, signal ? { ...options, signal } : options);
}

async function loadOpsSchedules(supabaseUrl, serviceKey) {
  try {
    const resp = await fetchWithTimeout(
      `${supabaseUrl}/rest/v1/ops_schedule?select=channel,enabled,time_slots,date_filter,updated_by,updated_at`,
      { headers: sbHeaders(serviceKey), cache: 'no-store' },
      8000
    );
    if (!resp.ok) return null;
    const rows = await resp.json().catch(() => null);
    return Array.isArray(rows) && rows.length ? rows : null;
  } catch {
    return null;
  }
}

async function upsertOpsSchedules(supabaseUrl, serviceKey, channels, updatedBy, updatedAt, channelKeys) {
  const keys = Array.isArray(channelKeys)
    ? channelKeys.filter((ch) => ['flex', 'fc', 'df', 'flipkart'].includes(ch))
    : [];
  if (keys.length === 0) return;
  const rows = keys.map((ch) => ({
    channel: ch,
    enabled: Boolean(channels?.[ch]?.enabled),
    time_slots: Array.isArray(channels?.[ch]?.times) ? channels[ch].times : [],
    date_filter: channels?.[ch]?.dates || { today: true, tomorrow: false, future: false, future_date: '' },
    updated_by: updatedBy || '',
    updated_at: updatedAt,
  }));
  const resp = await fetch(`${supabaseUrl}/rest/v1/ops_schedule?on_conflict=channel`, {
    method: 'POST',
    headers: sbHeaders(serviceKey, { Prefer: 'resolution=merge-duplicates,return=minimal' }),
    body: JSON.stringify(rows),
  });
  if (!resp.ok) {
    const detail = await resp.text().catch(() => '');
    const err = new Error(detail || `Failed to upsert ops_schedule (HTTP ${resp.status})`);
    err.http = 502;
    throw err;
  }
}

async function loadSplitConfig(supabaseUrl, serviceKey) {
  const [legacy, schedules, kpiSf, kpiOms, lastRan, opsRows] = await Promise.all([
    readBucketJson(supabaseUrl, serviceKey, CONFIG_OBJECT_NAME, null),
    readBucketJson(supabaseUrl, serviceKey, SCHEDULES_OBJECT_NAME, null),
    readBucketJson(supabaseUrl, serviceKey, KPI_SELLERFLEX_OBJECT_NAME, null),
    readBucketJson(supabaseUrl, serviceKey, KPI_OMS_OBJECT_NAME, null),
    readBucketJson(supabaseUrl, serviceKey, LAST_RAN_OBJECT_NAME, null),
    loadOpsSchedules(supabaseUrl, serviceKey),
  ]);
  const merged = mergeConfig(legacy, { schedules, kpiSf, kpiOms, lastRan });
  if (Array.isArray(opsRows)) {
    for (const row of opsRows) {
      const k = String(row?.channel || '').trim();
      if (!k || !merged.channels[k]) continue;
      merged.channels[k] = {
        enabled: Boolean(row.enabled),
        times: Array.isArray(row.time_slots) ? sortScheduleSlotsSafe(row.time_slots) : merged.channels[k].times,
        dates:
          row.date_filter && typeof row.date_filter === 'object'
            ? { ...merged.channels[k].dates, ...row.date_filter }
            : merged.channels[k].dates,
      };
      if (row.updated_at && (!merged.updated_at || row.updated_at > merged.updated_at)) {
        merged.updated_at = row.updated_at;
        merged.updated_by = row.updated_by || merged.updated_by;
      }
    }
  }
  return merged;
}

function resolveDefaultTargetDateIst(explicit = '', now = new Date()) {
  const s = String(explicit || '').trim();
  if (/^\d{4}-\d{2}-\d{2}$/.test(s)) return s;
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Kolkata',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    hour12: false,
  }).formatToParts(now);
  const get = (t) => parts.find((p) => p.type === t)?.value || '';
  const rawHour = get('hour') || '0';
  const hour = rawHour === '24' ? 0 : Number(rawHour);
  const target = hour >= 16 ? new Date(now.getTime() + 86400000) : now;
  return new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Kolkata',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(target);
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
    const seenWf = new Set();
    const relevant = [];
    for (const r of rawRuns) {
      const wfFile = String(r.path || '').split('/').pop() || '';
      const meta = WORKFLOW_META[wfFile];
      if (!meta) continue;
      // Keep active/in-progress runs AND latest run per workflow so oms_sync never evicts oms_order_process/sellerflex
      if (r.status !== 'completed' || !seenWf.has(wfFile) || relevant.length < 8) {
        relevant.push({ r, wfFile, meta });
        seenWf.add(wfFile);
      }
      if (relevant.length >= 10) break;
    }

    const detailCandidates = relevant
      .filter(
        ({ r }) =>
          r.status !== 'completed' ||
          nowMs - new Date(r.updated_at || r.created_at).getTime() < 10 * 60 * 1000
      )
      .slice(0, 6);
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

        let failure_excerpt = null;
        if (job.conclusion === 'failure') {
          const logResp = await fetch(
            `https://api.github.com/repos/${GITHUB_REPO}/actions/jobs/${job.id}/logs`,
            {
              headers: {
                Authorization: `Bearer ${githubPat}`,
                Accept: 'application/vnd.github+json',
                'X-GitHub-Api-Version': '2022-11-28',
              },
            }
          ).catch(() => null);
          if (logResp && logResp.ok) {
            const txt = await logResp.text().catch(() => '');
            const lines = txt
              .split('\n')
              .map((l) => l.replace(/^\d{4}-\d{2}-\d{2}T[\d:.]+Z\s*/, '').trim())
              .filter(Boolean);
            const errLines = lines.filter((l) =>
              /ERROR|EXCEPTION|SESSION_EXPIRED|AUTH_REQUIRED|MISMATCH|Timeout|Traceback|FAILED/i.test(l)
            );
            failure_excerpt = (errLines.slice(-3).join(' | ') || lines.slice(-3).join(' | ')).slice(0, 320);
          }
        }

        detailMap.set(r.id, {
          runner_name: job.runner_name || null,
          steps: userSteps,
          completed_steps: completedCount,
          total_steps: userSteps.length,
          failure_excerpt,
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
        failure_excerpt: detail?.failure_excerpt || null,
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

function sbHeaders(serviceKey, extra = {}) {
  return {
    apikey: serviceKey,
    Authorization: `Bearer ${serviceKey}`,
    'Content-Type': 'application/json',
    ...extra,
  };
}

async function getWorkerStatus(supabaseUrl, serviceKey) {
  try {
    const resp = await fetchWithTimeout(
      `${supabaseUrl}/rest/v1/ops_workers?select=host,last_heartbeat_at,active_job_id,status,meta_json&order=host.asc`,
      { headers: sbHeaders(serviceKey), cache: 'no-store' },
      8000
    );
    if (!resp.ok) return { tableReady: false, workers: [], online: [] };
    const rows = await resp.json().catch(() => []);
    const workers = Array.isArray(rows) ? rows : [];
    const nowMs = Date.now();
    const online = workers.filter((w) => {
      const hb = w?.last_heartbeat_at ? Date.parse(w.last_heartbeat_at) : 0;
      return hb > 0 && nowMs - hb <= 120 * 1000 && w.status !== 'offline';
    });
    return { tableReady: true, workers, online };
  } catch {
    return { tableReady: false, workers: [], online: [] };
  }
}

async function computeQueuePosition(supabaseUrl, serviceKey, jobId) {
  try {
    const resp = await fetch(
      `${supabaseUrl}/rest/v1/ops_jobs?select=id,status,priority,created_at&status=in.(queued,running)&order=priority.desc,created_at.asc&limit=50`,
      { headers: sbHeaders(serviceKey), cache: 'no-store' }
    );
    if (!resp.ok) return 1;
    const rows = await resp.json().catch(() => []);
    if (!Array.isArray(rows)) return 1;
    const idx = rows.findIndex((r) => Number(r.id) === Number(jobId));
    return idx >= 0 ? idx + 1 : 1;
  } catch {
    return 1;
  }
}

async function checkUserEnqueueRate(supabaseUrl, serviceKey, email, maxPerMin = 15) {
  const who = String(email || '').trim().toLowerCase();
  if (!who) return true;
  try {
    const sinceIso = new Date(Date.now() - 60000).toISOString();
    const url =
      `${supabaseUrl}/rest/v1/ops_jobs` +
      `?select=id` +
      `&requested_by=eq.${encodeURIComponent(who)}` +
      `&created_at=gte.${encodeURIComponent(sinceIso)}`;
    const resp = await fetch(url, {
      method: 'HEAD',
      headers: {
        apikey: serviceKey,
        Authorization: `Bearer ${serviceKey}`,
        Prefer: 'count=exact',
      },
    });
    if (!resp.ok) {
      console.warn(`[order-actions] enqueue rate-limit count query HTTP ${resp.status}; failing open`);
      return true;
    }
    const contentRange = String(resp.headers.get('content-range') || '');
    const match = contentRange.match(/\/(\d+)$/);
    const recentCount = match ? Number(match[1]) : 0;
    return recentCount < maxPerMin;
  } catch (err) {
    console.warn(`[order-actions] enqueue rate-limit count query failed (${err?.message || err}); failing open`);
    return true;
  }
}

async function enqueueOpsJob(supabaseUrl, serviceKey, { type, channel = '', params = {}, priority = 80, requested_by = '' }) {
  const allowed = await checkUserEnqueueRate(supabaseUrl, serviceKey, requested_by);
  if (!allowed) {
    const err = new Error('Too many jobs queued in the last minute. Please wait a moment.');
    err.http = 429;
    throw err;
  }
  const payload = {
    type,
    channel,
    params,
    source: 'manual',
    priority,
    status: 'queued',
    requested_by,
  };
  const resp = await fetch(`${supabaseUrl}/rest/v1/ops_jobs`, {
    method: 'POST',
    headers: sbHeaders(serviceKey, { Prefer: 'return=representation' }),
    body: JSON.stringify(payload),
  });
  const text = await resp.text().catch(() => '');
  let parsed = null;
  try {
    parsed = text ? JSON.parse(text) : null;
  } catch {
    parsed = null;
  }

  let job = null;
  let deduped = false;

  if (resp.ok && Array.isArray(parsed) && parsed[0]?.id) {
    job = parsed[0];
  } else if (resp.status === 409 || String(parsed?.code || '') === '23505') {
    deduped = true;
    const exResp = await fetch(
      `${supabaseUrl}/rest/v1/ops_jobs?type=eq.${encodeURIComponent(type)}&channel=eq.${encodeURIComponent(channel)}&status=in.(queued,running)&order=id.desc&limit=1`,
      { headers: sbHeaders(serviceKey), cache: 'no-store' }
    );
    const exRows = await exResp.json().catch(() => []);
    if (Array.isArray(exRows) && exRows[0]?.id) {
      job = exRows[0];
    }
  } else {
    throw new Error(parsed?.message || text || `Failed to enqueue ops_jobs (HTTP ${resp.status})`);
  }

  if (!job?.id) {
    throw new Error('Could not resolve queued job row.');
  }
  const normFiles = (v) =>
    Array.isArray(v) ? [...v].map(String).sort().join('|') : '';
  if (
    deduped &&
    (Boolean(job.params?.dry_run) !== Boolean(params.dry_run) ||
      Boolean(job.params?.chain_process) !== Boolean(params.chain_process) ||
      String(job.params?.print_action || '') !== String(params.print_action || '') ||
      String(job.params?.mode || '') !== String(params.mode || '') ||
      String(job.params?.batch_id || '') !== String(params.batch_id || '') ||
      String(job.params?.order_id || '') !== String(params.order_id || '') ||
      String(job.params?.dates || '') !== String(params.dates || '') ||
      normFiles(job.params?.files) !== normFiles(params.files))
  ) {
    const err = new Error(
      `A ${job.params?.dry_run ? 'dry-run' : job.params?.chain_process ? 'chained' : 'live'} ${type}/${channel} job (#${job.id}) with different parameters is already ${job.status}.`
    );
    err.http = 409;
    throw err;
  }
  const position = await computeQueuePosition(supabaseUrl, serviceKey, job.id);
  return { ok: true, deduped, job, position };
}

function validateFutureDate(raw) {
  const s = String(raw || '').trim();
  if (s && !/^\d{4}-\d{2}-\d{2}$/.test(s)) {
    const err = new Error('Invalid future_date format (expected YYYY-MM-DD).');
    err.http = 400;
    throw err;
  }
  return s;
}

function validateBatchId(raw) {
  const s = String(raw || '').trim();
  if (s && !/^[A-Za-z0-9_-]{1,40}$/.test(s)) {
    const err = new Error('Invalid batch_id (expected 1-40 alphanumeric, _ or - characters).');
    err.http = 400;
    throw err;
  }
  return s;
}

function validateTimes(arr) {
  const cleaned = Array.from(new Set(arr.map((x) => String(x).trim()).filter(Boolean))).sort();
  for (const t of cleaned) {
    if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(t)) {
      const err = new Error(`Invalid time slot "${t}" (expected HH:MM 24h format).`);
      err.http = 400;
      throw err;
    }
  }
  return cleaned;
}

export default async function handler(req, res) {
  try {
  if (req.method === 'OPTIONS') return res.status(204).end();
  if (req.method !== 'GET' && req.method !== 'POST') {
    return res.status(405).json({ error: 'Method not allowed' });
  }
  res.setHeader('Cache-Control', 'no-store, no-cache, must-revalidate');
  res.setHeader('Pragma', 'no-cache');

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
    const wantPrintLogs = req.query?.print_logs === '1' || reqUrl.includes('print_logs=1');
    if (wantPrintLogs) {
      const dateRaw = String(req.query?.date || '').trim();
      const dateStr = /^\d{4}-\d{2}-\d{2}$/.test(dateRaw) ? dateRaw : '';
      const rawLimit = Number(req.query?.limit ?? 30);
      const limit = Number.isFinite(rawLimit) && rawLimit > 0 ? Math.min(300, Math.floor(rawLimit)) : 30;
      const rawOffset = Number(req.query?.offset ?? 0);
      const offset = Number.isFinite(rawOffset) && rawOffset >= 0 ? Math.floor(rawOffset) : 0;
      const sinceRaw = String(req.query?.since || '').trim();
      const sinceMs = sinceRaw ? Date.parse(sinceRaw) : NaN;
      const hasSince = Number.isFinite(sinceMs) && offset === 0;

      // Parallelize all Storage & queued-job reads instead of a 5-step sequential waterfall.
      const [dayLogs, dayAudit, printSchedule, queuedRes] = await Promise.all([
        readBucketJsonCached(supabaseUrl, serviceKey, dateStr ? `print_logs_${dateStr}.json` : 'print_logs_latest.json', 10000),
        readBucketJsonCached(supabaseUrl, serviceKey, dateStr ? `print_audit_${dateStr}.json` : 'print_audit_latest.json', 15000),
        readBucketJsonCached(supabaseUrl, serviceKey, 'print_schedule.json', 60000),
        fetch(
          `${supabaseUrl}/rest/v1/ops_jobs?select=id,status,priority,created_at,params&channel=eq.print_queue&status=in.(queued,running)&order=created_at.desc&limit=10`,
          { headers: { apikey: serviceKey, Authorization: `Bearer ${serviceKey}` } }
        ).catch(() => null),
      ]);
      const [fallbackLogs, fallbackAudit] = await Promise.all([
        !dayLogs && dateStr ? readBucketJsonCached(supabaseUrl, serviceKey, 'print_logs_latest.json', 10000) : Promise.resolve(null),
        !dayAudit && dateStr ? readBucketJsonCached(supabaseUrl, serviceKey, 'print_audit_latest.json', 15000) : Promise.resolve(null),
      ]);
      const allLogs = Array.isArray(dayLogs) ? dayLogs : Array.isArray(fallbackLogs) ? fallbackLogs : [];
      const total = allLogs.length;
      const latestTs = allLogs.length > 0 ? String(allLogs[0]?.ts || '') : '';
      let logs;
      let hasMore;
      if (hasSince) {
        logs = allLogs.filter((entry) => {
          const t = Date.parse(String(entry?.ts || ''));
          return Number.isFinite(t) && t > sinceMs;
        }).slice(0, limit);
        hasMore = total > limit;
      } else {
        logs = allLogs.slice(offset, offset + limit);
        hasMore = offset + logs.length < total;
      }
      const audit = dayAudit || fallbackAudit || null;
      let queuedJobs = [];
      if (queuedRes && queuedRes.ok) {
        const rows = await queuedRes.json().catch(() => []);
        if (Array.isArray(rows)) queuedJobs = rows;
      }
      return res.status(200).json({
        ok: true,
        logs,
        total,
        offset,
        limit,
        hasMore,
        isDelta: hasSince,
        latestTs,
        audit,
        printSchedule: printSchedule || {
          enabled: true,
          times: ['09:15', '11:15', '13:45', '16:05'],
          alert_on_mismatch: true,
        },
        queuedJobs,
      });
    }
    const wantAdsConfig = req.query?.ads_config === '1' || reqUrl.includes('ads_config=1');
    if (wantAdsConfig) {
      const adsConfig = (await readBucketJson(supabaseUrl, serviceKey, 'ads_bot_config.json')) || {
        reset_budget: 100,
        reset_window_start: '00:00',
        reset_window_end: '00:45',
        portfolio_inc: 300,
        portfolio_interval_hrs: 2,
        cooldown_min: 25,
        boost_rules: [
          { from: '00:45', to: '14:00', pct: 10, label: 'Pre-2PM Boost', enabled: true },
          { from: '14:00', to: '23:59', pct: 6, label: 'Post-2PM Boost', enabled: true },
        ],
      };
      return res.status(200).json({ ok: true, isOwner: auth.isOwner, adsConfig });
    }
    const wantCptBadge = req.query?.cpt_badge === '1' || reqUrl.includes('cpt_badge=1');
    if (wantCptBadge) {
      const summary = await readBucketJsonCached(supabaseUrl, serviceKey, 'all_orders_cpt_summary.json', 25000);
      if (summary && typeof summary === 'object') {
        return res.status(200).json({
          ok: true,
          updated_at: summary.updated_at || null,
          total: Number(summary.total || 0),
          urgent_count: Number(summary.urgent_count || 0),
          warning_count: Number(summary.warning_count || 0),
          urgent_order_ids: Array.isArray(summary.urgent_order_ids) ? summary.urgent_order_ids : [],
        });
      }
      const feed = await readBucketJsonCached(supabaseUrl, serviceKey, 'all_orders_cpt.json', 45000);
      const ordersList = Array.isArray(feed?.orders) ? feed.orders : [];
      const urgentIds = ordersList.filter((o) => o?.urgent && o?.order_id).map((o) => String(o.order_id));
      return res.status(200).json({
        ok: true,
        updated_at: feed?.updated_at || null,
        total: Number(feed?.total || ordersList.length || 0),
        urgent_count: urgentIds.length,
        warning_count: Number(feed?.warning_count || 0),
        urgent_order_ids: urgentIds.slice(0, 15),
      });
    }
    const wantCptFeed = req.query?.cpt_feed === '1' || reqUrl.includes('cpt_feed=1');
    if (wantCptFeed) {
      const sinceTs = String(req.query?.since || '').trim();
      if (sinceTs) {
        const summary = await readBucketJsonCached(supabaseUrl, serviceKey, 'all_orders_cpt_summary.json', 20000);
        if (summary && summary.updated_at && summary.updated_at === sinceTs) {
          return res.status(200).json({ ok: true, unchanged: true, updated_at: summary.updated_at });
        }
      }
      const feed = (await readBucketJsonCached(supabaseUrl, serviceKey, 'all_orders_cpt.json', 25000)) || {
        updated_at: null,
        total: 0,
        urgent_count: 0,
        warning_count: 0,
        orders: [],
      };
      return res.status(200).json({ ok: true, feed });
    }
    const wantPortalAudit = req.query?.portal_audit === '1' || reqUrl.includes('portal_audit=1');
    if (wantPortalAudit) {
      const audit = (await readBucketJsonCached(supabaseUrl, serviceKey, 'portal_oms_audit.json', 15000)) || null;
      return res.status(200).json({ ok: true, audit });
    }
    const wantProof = String(req.query?.portal_proof || '').trim().toLowerCase();
    if (['flex', 'df', 'flipkart', 'fc'].includes(wantProof)) {
      const objUrl = `${supabaseUrl.replace(/\/$/, '')}/storage/v1/object/bot-sessions/portal_proof_${wantProof}.jpg`;
      const imgResp = await fetch(objUrl, {
        headers: {
          apikey: serviceKey,
          Authorization: `Bearer ${serviceKey}`,
        },
      });
      if (!imgResp.ok) {
        return res.status(404).json({ ok: false, error: 'No proof screenshot yet' });
      }
      const buf = Buffer.from(await imgResp.arrayBuffer());
      res.setHeader('Content-Type', 'image/jpeg');
      res.setHeader('Cache-Control', 'private, max-age=300');
      return res.status(200).send(buf);
    }
    const wantPrintQueue = req.query?.print_queue === '1' || reqUrl.includes('print_queue=1');
    if (wantPrintQueue) {
      const dateRaw = String(req.query?.date || '').trim();
      const dateStr = /^\d{4}-\d{2}-\d{2}$/.test(dateRaw) ? dateRaw : '';
      const objName = dateStr ? `print_queue_${dateStr}.json` : 'print_queue_latest.json';
      const nowIstMs = Date.now() + 5.5 * 3600 * 1000;
      const tmrIstStr = new Date(nowIstMs + 86400000).toISOString().slice(0, 10);
      const tmrObjName = `print_queue_${tmrIstStr}.json`;
      const [primaryManifest, printConfig, tmrManifest, attnResp] = await Promise.all([
        readBucketJsonCached(supabaseUrl, serviceKey, objName, 15000),
        readBucketJsonCached(supabaseUrl, serviceKey, 'print_queue_config.json', 60000),
        tmrObjName === objName
          ? Promise.resolve(null)
          : readBucketJsonCached(supabaseUrl, serviceKey, tmrObjName, 30000),
        fetch(
          `${supabaseUrl}/rest/v1/ops_attention?select=id,kind,channel,batch_id,order_id,shipment_id,summary,details_json,created_at,status&status=in.(open,retrying)&order=created_at.desc&limit=40`,
          { headers: { apikey: serviceKey, Authorization: `Bearer ${serviceKey}` } }
        ).catch(() => null),
      ]);
      let manifest = primaryManifest;
      if (!manifest && dateStr) {
        const latest = await readBucketJsonCached(supabaseUrl, serviceKey, 'print_queue_latest.json', 15000);
        if (latest && latest.date === dateStr) manifest = latest;
      }
      const normCh = (raw) => {
        const s = String(raw || '').trim().toLowerCase();
        if (s.includes('flex')) return 'FLEX';
        if (s === 'df' || s.includes('direct')) return 'DF';
        if (s.includes('flipkart') || s === 'fk') return 'FK';
        if (s.includes('firstcry') || s === 'fc') return 'FC';
        return s ? s.toUpperCase() : 'OTHER';
      };
      let failedOrders = [];
      if (attnResp && attnResp.ok) {
        const rows = await attnResp.json().catch(() => []);
        if (Array.isArray(rows)) {
          failedOrders = rows.map((r) => {
            const d = r?.details_json && typeof r.details_json === 'object' ? r.details_json : {};
            const oids = Array.from(
              new Set([
                ...(Array.isArray(d.missing_order_ids) ? d.missing_order_ids : []),
                ...(Array.isArray(d.order_ids) ? d.order_ids : []),
                ...(Array.isArray(d.do_not_ship_order_ids) ? d.do_not_ship_order_ids : []),
                ...(r?.order_id ? [r.order_id] : []),
              ].map((x) => String(x || '').trim()).filter(Boolean))
            );
            const picklists = Array.isArray(d.picklist_ids)
              ? d.picklist_ids.map((x) => String(x || '').trim()).filter(Boolean)
              : d.picklist_id
              ? [String(d.picklist_id).trim()]
              : [];
            return {
              id: r.id,
              kind: String(r.kind || ''),
              channel: normCh(r.channel),
              batch_id: String(r.batch_id || d.oms_batch_id || '').trim(),
              picklist_id: picklists.join(', '),
              order_ids: oids,
              summary: String(r.summary || ''),
              status: String(r.status || 'open'),
              created_at: r.created_at || null,
            };
          });
        }
      }
      return res.status(200).json({
        ok: true,
        isOwner: auth.isOwner,
        manifest: manifest || null,
        printConfig: printConfig || null,
        failedOrders,
        tomorrowDate: tmrIstStr,
        tomorrowItemCount: Number(tmrManifest?.summary?.item_count ?? 0),
        serverTime: new Date().toISOString(),
      });
    }
    const wantLiveRuns = req.query?.live_runs === '1' || reqUrl.includes('live_runs=1');
    const runsOnly = req.query?.runs_only === '1' || reqUrl.includes('runs_only=1');
    if (wantLiveRuns) {
      const [live, workerInfo, config, ordersOnlyDoc] = await Promise.all([
        fetchLiveWorkflowRuns(githubPat),
        getWorkerStatus(supabaseUrl, serviceKey),
        runsOnly ? Promise.resolve(null) : loadSplitConfig(supabaseUrl, serviceKey),
        readBucketJsonCached(supabaseUrl, serviceKey, ORDERS_ONLY_OBJECT_NAME, 10000),
      ]);
      return res.status(200).json({
        ok: true,
        isOwner: auth.isOwner,
        hasGithubPat: Boolean(githubPat),
        hasServiceKey: Boolean(serviceKey),
        bucket: BUCKET_NAME,
        runs: live.runs,
        runners: live.runners,
        workers: workerInfo.workers,
        onlineWorkers: workerInfo.online.map((w) => w.host),
        ordersOnly: Boolean(ordersOnlyDoc?.enabled),
        ordersOnlyMeta: ordersOnlyDoc || { enabled: false },
        serverTime: new Date().toISOString(),
        ...(runsOnly ? {} : { config }),
      });
    }
    const [config, ordersOnlyDoc] = await Promise.all([
      loadSplitConfig(supabaseUrl, serviceKey),
      readBucketJsonCached(supabaseUrl, serviceKey, ORDERS_ONLY_OBJECT_NAME, 10000),
    ]);
    return res.status(200).json({
      ok: true,
      isOwner: auth.isOwner,
      hasGithubPat: Boolean(githubPat),
      hasServiceKey: Boolean(serviceKey),
      bucket: BUCKET_NAME,
      ordersOnly: Boolean(ordersOnlyDoc?.enabled),
      ordersOnlyMeta: ordersOnlyDoc || { enabled: false },
      config,
    });
  }

  const body = typeof req.body === 'string' ? JSON.parse(req.body || '{}') : req.body || {};
  const action = String(body.action || '').trim();

  if (action === 'fc_split_decision') {
    if (!auth.hasFullOpsAccess) {
      return res.status(403).json({ error: 'Restricted to owner and office ops.' });
    }
    const decision = String(body.decision || '').trim().toLowerCase();
    if (decision !== 'skip' && decision !== 'process') {
      return res.status(400).json({ error: "decision must be 'skip' or 'process'." });
    }
    const rawIds = Array.isArray(body.order_ids)
      ? body.order_ids
      : body.order_id
      ? [body.order_id]
      : [];
    const orderIds = Array.from(
      new Set(rawIds.map((x) => String(x || '').trim().toUpperCase()).filter(Boolean))
    );
    if (orderIds.length === 0) {
      return res.status(400).json({ error: 'At least one order_id is required.' });
    }
    const existing = (await readBucketJson(supabaseUrl, serviceKey, 'fc_split_decisions.json')) || {};
    const nowIso = new Date().toISOString();
    const updatedMap = typeof existing === 'object' && existing !== null ? { ...existing } : {};
    for (const oid of orderIds) {
      updatedMap[oid] = {
        decision,
        updated_by: auth.email || 'panel',
        updated_at: nowIso,
      };
    }
    await writeBucketJson(supabaseUrl, serviceKey, 'fc_split_decisions.json', updatedMap);

    // Mark the matching attention card handled
    const attentionId = Number(body.attention_id || 0);
    if (attentionId > 0) {
      await fetch(`${supabaseUrl}/rest/v1/ops_attention?id=eq.${attentionId}`, {
        method: 'PATCH',
        headers: {
          apikey: serviceKey,
          Authorization: `Bearer ${serviceKey}`,
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({
          status: 'handled',
          handled_by: decision === 'process' ? 'fc_process_approved' : 'fc_skip_confirmed',
          handled_at: nowIso,
        }),
      });
    }

    // Approval only saves the decision — do NOT trigger immediate processing.
    // The next scheduled/manual FirstCry run will read fc_split_decisions.json and include approved orders.
    return res.status(200).json({
      ok: true,
      decision,
      order_ids: orderIds,
    });
  }

  if (action === 'set_orders_only') {
    if (!auth.hasFullOpsAccess) {
      return res.status(403).json({ error: 'Restricted to owner and office ops.' });
    }
    const enabled = Boolean(body.enabled);
    const payload = {
      enabled,
      updated_at: new Date().toISOString(),
      updated_by: auth.email || '',
    };
    await writeBucketJson(supabaseUrl, serviceKey, ORDERS_ONLY_OBJECT_NAME, payload);
    return res.status(200).json({
      ok: true,
      ordersOnly: enabled,
      ordersOnlyMeta: payload,
      message: enabled
        ? 'Orders Only ON — background syncs, audits & ads paused. Orders & Print run first.'
        : 'Orders Only OFF — normal background syncs, audits & ads resumed.',
    });
  }

  if (action === 'save_ads_config') {
    if (!auth.hasFullOpsAccess) {
      return res.status(403).json({ error: 'Restricted to owner and office ops.' });
    }
    const rawCfg = body.ads_config || {};
    const safeTime = (v, fb) => (/^([01]\d|2[0-3]):[0-5]\d$/.test(String(v || '').trim()) ? String(v).trim() : fb);
    const rules = Array.isArray(rawCfg.boost_rules)
      ? rawCfg.boost_rules
          .map((r) => ({
            from: safeTime(r?.from, '00:45'),
            to: safeTime(r?.to, '23:59'),
            pct: Math.max(0.5, Math.min(100, Number(r?.pct || 6))),
            label: String(r?.label || 'Boost').trim().slice(0, 40),
            enabled: r?.enabled !== false,
          }))
          .slice(0, 12)
      : [];
    const cleaned = {
      reset_budget: Math.max(1, Math.min(100000, Number(rawCfg.reset_budget || 100))),
      reset_window_start: safeTime(rawCfg.reset_window_start, '00:00'),
      reset_window_end: safeTime(rawCfg.reset_window_end, '00:45'),
      portfolio_inc: Math.max(1, Math.min(50000, Number(rawCfg.portfolio_inc || 300))),
      portfolio_interval_hrs: Math.max(0.5, Math.min(24, Number(rawCfg.portfolio_interval_hrs || 2))),
      cooldown_min: Math.max(0, Math.min(240, Number(rawCfg.cooldown_min ?? 25))),
      boost_rules: rules.length > 0 ? rules : [{ from: '00:45', to: '23:59', pct: 6, label: 'Default Boost', enabled: true }],
      updated_at: new Date().toISOString(),
      updated_by: auth.email || '',
    };
    await writeBucketJson(supabaseUrl, serviceKey, 'ads_bot_config.json', cleaned);
    return res.status(200).json({ ok: true, adsConfig: cleaned, message: 'Saved Ads Bot rules.' });
  }

  if (action === 'save_print_schedule') {
    const rawSched = body.print_schedule || {};
    const times = validateTimes(Array.isArray(rawSched.times) ? rawSched.times : []);
    const cleaned = {
      enabled: rawSched.enabled !== false,
      times,
      alert_on_mismatch: rawSched.alert_on_mismatch !== false,
      updated_at: new Date().toISOString(),
      updated_by: auth.email || '',
    };
    await writeBucketJson(supabaseUrl, serviceKey, 'print_schedule.json', cleaned);
    return res.status(200).json({ ok: true, printSchedule: cleaned, message: 'Saved print audit schedule.' });
  }

  if (action === 'platform_fallback') {
    const channel = String(body.channel || 'flex').trim().toLowerCase();
    const batchName = String(body.batch_name || '').trim().slice(0, 64);
    const orderIds = Array.isArray(body.order_ids)
      ? body.order_ids.map((x) => String(x || '').trim()).filter(Boolean).slice(0, 50)
      : [];
    const errorReason = String(body.error_reason || 'manual_fallback').trim().slice(0, 240);
    const dateRaw = String(body.date || '').trim();
    const dateStr = /^\d{4}-\d{2}-\d{2}$/.test(dateRaw) ? dateRaw : '';
    const job = await enqueueOpsJob(supabaseUrl, serviceKey, {
      type: 'scan',
      channel: 'platform_fallback',
      params: { channel, batch_name: batchName, order_ids: orderIds, error_reason: errorReason, date: dateStr },
      priority: 98,
      requested_by: auth.email || '',
    });
    return res.status(200).json({ ok: true, mode: 'queue', job, message: `Platform fallback queued for ${channel.toUpperCase()}.` });
  }

  if (action === 'print_queue') {
    const allowedPrintActions = [
      'scan',
      'audit',
      'merge',
      'mark_printed',
      'delete',
      'print',
      'printer_prefs',
      'save_config',
      'generate_mrp',
      'mrp_fill_print',
      'mrp_reload_print',
      'reprint_df_order',
      'reprint_order',
      'reprint_batches',
    ];
    const printAction = String(body.print_action || 'scan').trim().toLowerCase();
    if (!allowedPrintActions.includes(printAction)) {
      return res.status(400).json({ error: `Invalid print_action: ${printAction}` });
    }
    const cleanPrinter = (v) => String(v || '').trim().slice(0, 120);
    const cleanSettings = (raw) => {
      if (!raw || typeof raw !== 'object') return undefined;
      const copies = Math.max(1, Math.min(20, Number(raw.copies) || 1));
      const scaling = ['fit', 'shrink', 'noscale'].includes(String(raw.scaling || '').toLowerCase())
        ? String(raw.scaling).toLowerCase()
        : 'fit';
      const orientation = ['auto', 'portrait', 'landscape'].includes(String(raw.orientation || '').toLowerCase())
        ? String(raw.orientation).toLowerCase()
        : 'auto';
      const duplex = ['simplex', 'duplexlong', 'duplexshort'].includes(String(raw.duplex || '').toLowerCase())
        ? String(raw.duplex).toLowerCase()
        : 'simplex';
      const paper = /^[A-Za-z0-9x.-]{1,16}$/.test(String(raw.paper || '').trim())
        ? String(raw.paper).trim()
        : 'auto';
      const offset_x_mm = Math.max(-50, Math.min(50, Number(raw.offset_x_mm) || 0));
      const offset_y_mm = Math.max(-50, Math.min(50, Number(raw.offset_y_mm) || 0));
      const layout = ['1-up', '2x3'].includes(String(raw.layout || '').toLowerCase())
        ? String(raw.layout).toLowerCase()
        : undefined;
      return { copies, scaling, orientation, duplex, paper, offset_x_mm, offset_y_mm, ...(layout ? { layout } : {}) };
    };
    if (printAction === 'save_config') {
      const inc = body.config && typeof body.config === 'object' ? body.config : body;
      let existingCfg = {};
      try {
        const exResp = await fetch(`${supabaseUrl}/storage/v1/object/bot-sessions/print_queue_config.json`, {
          headers: { apikey: serviceKey, Authorization: `Bearer ${serviceKey}` },
          cache: 'no-store',
        });
        if (exResp.ok) {
          const parsedEx = await exResp.json();
          if (parsedEx && typeof parsedEx === 'object') existingCfg = parsedEx;
        } else if (exResp.status !== 404 && exResp.status !== 400) {
          return res.status(502).json({ error: 'CONFIG_READ_FAILED', message: `Could not read existing print config (HTTP ${exResp.status}).` });
        }
      } catch (readErr) {
        return res.status(502).json({ error: 'CONFIG_READ_FAILED', message: readErr instanceof Error ? readErr.message : 'Could not read existing print config.' });
      }
      const hasField = (obj, k) => Object.prototype.hasOwnProperty.call(obj, k) && obj[k] !== undefined && obj[k] !== null && obj[k] !== '';
      const rawSmallPrinter = hasField(inc, 'df_small_label_printer') || hasField(inc, 'mrp_printer')
        ? cleanPrinter(inc.df_small_label_printer || inc.mrp_printer)
        : cleanPrinter(existingCfg.df_small_label_printer || existingCfg.mrp_printer);
      const safeSmallPrinter = rawSmallPrinter && !/copy\s*2/i.test(rawSmallPrinter) ? rawSmallPrinter : 'TSC DA310 (Copy 1)';
      const rawLargePrinter = hasField(inc, 'df_large_label_printer')
        ? cleanPrinter(inc.df_large_label_printer)
        : cleanPrinter(existingCfg.df_large_label_printer || existingCfg.invoice_printer);
      const rawModeSrc = hasField(inc, 'df_mrp_mode')
        ? String(inc.df_mrp_mode).toLowerCase()
        : hasField(inc, 'mrp_format')
          ? String(inc.mrp_format).toLowerCase()
          : String(existingCfg.df_mrp_mode || existingCfg.mrp_format || 'small').toLowerCase();
      const normMode = rawModeSrc === 'a5' ? 'large' : ['small', 'large', 'both'].includes(rawModeSrc) ? rawModeSrc : 'small';
      const normFmt = hasField(inc, 'mrp_format')
        ? (String(inc.mrp_format).toLowerCase() === 'a5' || String(inc.mrp_format).toLowerCase() === 'large' ? 'a5' : 'small')
        : (normMode === 'large' ? 'a5' : (existingCfg.mrp_format === 'a5' ? 'a5' : 'small'));
      const nextCfg = {
        ...existingCfg,
        auto_print_enabled: hasField(inc, 'auto_print_enabled') ? Boolean(inc.auto_print_enabled) : Boolean(existingCfg.auto_print_enabled),
        daytime_only: hasField(inc, 'daytime_only') ? inc.daytime_only !== false : existingCfg.daytime_only !== false,
        quiet_start_hour: Math.max(0, Math.min(23, Number(hasField(inc, 'quiet_start_hour') ? inc.quiet_start_hour : (existingCfg.quiet_start_hour ?? 9)))),
        quiet_end_hour: Math.max(1, Math.min(24, Number(hasField(inc, 'quiet_end_hour') ? inc.quiet_end_hour : (existingCfg.quiet_end_hour ?? 19)))),
        auto_move_printed: hasField(inc, 'auto_move_printed') ? inc.auto_move_printed !== false : existingCfg.auto_move_printed !== false,
        label_printer: (hasField(inc, 'label_printer') ? cleanPrinter(inc.label_printer) : cleanPrinter(existingCfg.label_printer)) || 'TSC DA310',
        invoice_printer: (hasField(inc, 'invoice_printer') ? cleanPrinter(inc.invoice_printer) : cleanPrinter(existingCfg.invoice_printer)) || 'HP LaserJet Pro MFP M126 plus series',
        df_small_label_printer: safeSmallPrinter,
        df_large_label_printer: rawLargePrinter || 'HP LaserJet Pro MFP M126 plus series',
        df_mrp_mode: normMode,
        mrp_printer: safeSmallPrinter,
        mrp_format: normFmt,
        df_small_label_settings: cleanSettings(inc.df_small_label_settings) || existingCfg.df_small_label_settings || {
          paper: '50x25mm',
          scaling: 'noscale',
          orientation: 'portrait',
          duplex: 'simplex',
          copies: 1,
          layout: '1-up',
          offset_x_mm: 0,
          offset_y_mm: 0,
        },
        df_large_label_settings: cleanSettings(inc.df_large_label_settings) || existingCfg.df_large_label_settings || {
          paper: 'A5',
          scaling: 'noscale',
          orientation: 'landscape',
          duplex: 'simplex',
          copies: 1,
          layout: '2x3',
          offset_x_mm: 0,
          offset_y_mm: 0,
        },
        label_settings: cleanSettings(inc.label_settings) || existingCfg.label_settings || {
          paper: '4x6',
          scaling: 'fit',
          orientation: 'auto',
          duplex: 'simplex',
          copies: 1,
        },
        invoice_settings: cleanSettings(inc.invoice_settings) || existingCfg.invoice_settings || {
          paper: 'A5',
          scaling: 'fit',
          orientation: 'portrait',
          duplex: 'simplex',
          copies: 1,
        },
        updated_by: auth.email || '',
        updated_at: new Date().toISOString(),
      };
      await writeBucketJson(supabaseUrl, serviceKey, 'print_queue_config.json', nextCfg);
      return res.status(200).json({
        ok: true,
        printConfig: nextCfg,
        message: nextCfg.auto_print_enabled
          ? `Auto-Print ON${nextCfg.daytime_only ? ` (${nextCfg.quiet_start_hour}:00–${nextCfg.quiet_end_hour}:00 IST)` : ' (24/7)'} — saves directly to PRINTED\\.`
          : 'Auto-Print OFF — PDFs will wait in TO_PRINT\\ for manual 1-click printing.',
      });
    }
    const dateRaw = String(body.date || '').trim();
    const dateStr = /^\d{4}-\d{2}-\d{2}$/.test(dateRaw) ? dateRaw : '';
    const safePdfRe = /^[A-Za-z0-9._-]+\.pdf$/i;
    const rawFiles = Array.isArray(body.files) ? body.files : [];
    const files = rawFiles
      .map((f) => String(f || '').trim())
      .filter((f) => f && safePdfRe.test(f));
    const needsFiles = !['scan', 'audit', 'printer_prefs', 'generate_mrp', 'mrp_fill_print', 'mrp_reload_print', 'reprint_df_order', 'reprint_order', 'reprint_batches'].includes(printAction);
    if (needsFiles && files.length === 0) {
      return res.status(400).json({ error: 'Select at least one valid PDF file.' });
    }
    const printer = cleanPrinter(body.printer);
    const labelPrinter = cleanPrinter(body.label_printer);
    const invoicePrinter = cleanPrinter(body.invoice_printer);
    const mrpPrinter = cleanPrinter(body.df_small_label_printer || body.mrp_printer);
    const dfLargeLabelPrinter = cleanPrinter(body.df_large_label_printer);
    const dfMrpMode = ['small', 'large', 'both'].includes(String(body.df_mrp_mode || body.mrp_format || '').toLowerCase())
      ? String(body.df_mrp_mode || body.mrp_format).toLowerCase()
      : 'small';
    const mrpFormat = String(body.mrp_format || '').toLowerCase() === 'a5' || dfMrpMode === 'large' ? 'a5' : 'small';
    const labelSettings = cleanSettings(body.label_settings);
    const invoiceSettings = cleanSettings(body.invoice_settings);
    const dfSmallLabelSettings = cleanSettings(body.df_small_label_settings);
    const dfLargeLabelSettings = cleanSettings(body.df_large_label_settings);
    const autoMovePrinted = body.auto_move_printed !== false;
    if (printAction === 'printer_prefs' && !printer && !labelPrinter && !invoicePrinter && !mrpPrinter) {
      return res.status(400).json({ error: 'Select a printer first.' });
    }
    const mrpExtra = ['generate_mrp', 'mrp_fill_print', 'mrp_reload_print', 'reprint_df_order', 'reprint_order', 'reprint_batches'].includes(printAction)
      ? {
          batch_id: String(body.batch_id || '1').trim().slice(0, 64),
          ...(Array.isArray(body.batch_ids)
            ? { batch_ids: body.batch_ids.map((x) => String(x || '').trim().slice(0, 64)).filter(Boolean).slice(0, 100) }
            : {}),
          ...(body.print_id ? { print_id: String(body.print_id).trim().slice(0, 64) } : {}),
          ...(Array.isArray(body.doc_types)
            ? {
                doc_types: body.doc_types
                  .map((d) => String(d || '').trim().toLowerCase())
                  .filter((d) => ['small_mrp', 'large_mrp', 'shipping_label', 'invoice'].includes(d)),
              }
            : {}),
          order_id: String(body.order_id || '').trim().slice(0, 64),
          ...(Array.isArray(body.order_ids)
            ? { order_ids: body.order_ids.map((x) => String(x || '').trim().slice(0, 64)).filter(Boolean).slice(0, 200) }
            : {}),
          asin: String(body.asin || '').trim().toUpperCase().slice(0, 32),
          qty: Math.max(1, Math.min(500, Number(body.qty) || 1)),
          merchant_sku: String(body.merchant_sku || '').trim().slice(0, 128),
          mrp: Number(body.mrp) || 0,
          title: String(body.title || '').trim().slice(0, 400),
          fnsku: String(body.fnsku || '').trim().slice(0, 64),
          channel: String(body.channel || 'DF').trim().slice(0, 32),
          invoice_file: String(body.invoice_file || '').trim().slice(0, 160),
          print_now: body.print_now !== false,
          ...(Array.isArray(body.docs)
            ? {
                docs: body.docs
                  .map((d) => String(d || '').trim().toLowerCase())
                  .filter((d) => ['small_mrp', 'large_mrp', 'shipping_label', 'invoice'].includes(d)),
              }
            : {}),
        }
      : {};
    const job = await enqueueOpsJob(supabaseUrl, serviceKey, {
      type: 'scan',
      channel: 'print_queue',
      params: {
        print_action: printAction,
        date: dateStr,
        files,
        printer,
        ...(labelPrinter ? { label_printer: labelPrinter } : {}),
        ...(invoicePrinter ? { invoice_printer: invoicePrinter } : {}),
        ...(mrpPrinter ? { mrp_printer: mrpPrinter, df_small_label_printer: mrpPrinter } : {}),
        ...(dfLargeLabelPrinter ? { df_large_label_printer: dfLargeLabelPrinter } : {}),
        df_mrp_mode: dfMrpMode,
        mrp_format: mrpFormat,
        ...(labelSettings ? { label_settings: labelSettings } : {}),
        ...(invoiceSettings ? { invoice_settings: invoiceSettings } : {}),
        ...(dfSmallLabelSettings ? { df_small_label_settings: dfSmallLabelSettings } : {}),
        ...(dfLargeLabelSettings ? { df_large_label_settings: dfLargeLabelSettings } : {}),
        auto_move_printed: autoMovePrinted,
        ...mrpExtra,
      },
      priority: 120,
      requested_by: auth.email || '',
    });
    return res.status(200).json({
      ok: true,
      mode: 'queue',
      job,
      message:
        printAction === 'scan'
          ? 'Folder scan queued on office-pc.'
          : printAction === 'printer_prefs'
          ? `Opening Windows preferences for "${printer || labelPrinter || invoicePrinter}" on office-pc.`
          : printAction === 'print'
          ? `Printing ${files.length} PDF(s) on office-pc${autoMovePrinted ? ' (auto-moving to PRINTED\\)' : ''}…`
          : `Print queue '${printAction}' (${files.length} file${files.length === 1 ? '' : 's'}) queued on office-pc.`,
    });
  }

  if (action === 'save_config' || action === 'set_auto_config') {
    const merged = await loadSplitConfig(supabaseUrl, serviceKey);
    if (body.sellerflex_dates && typeof body.sellerflex_dates === 'object') {
      const sfFd = validateFutureDate(body.sellerflex_dates.future_date ?? merged.sellerflex_dates.future_date);
      merged.sellerflex_dates = { ...merged.sellerflex_dates, ...body.sellerflex_dates, future_date: sfFd };
    }
    const touchedChannels = [];
    if (body.channels && typeof body.channels === 'object') {
      for (const k of ['flex', 'fc', 'df', 'flipkart']) {
        const inc = body.channels[k];
        if (inc && typeof inc === 'object') {
          touchedChannels.push(k);
          const nextDates =
            inc.dates && typeof inc.dates === 'object'
              ? {
                  ...merged.channels[k].dates,
                  ...inc.dates,
                  future_date: validateFutureDate(inc.dates.future_date ?? merged.channels[k].dates.future_date),
                }
              : merged.channels[k].dates;
          merged.channels[k] = {
            enabled: inc.enabled !== undefined ? Boolean(inc.enabled) : merged.channels[k].enabled,
            times: Array.isArray(inc.times)
              ? normalizeScheduleSlots(inc.times)
              : merged.channels[k].times,
            dates: nextDates,
          };
        }
      }
    }
    merged.updated_at = new Date().toISOString();
    merged.updated_by = auth.email;
    // Write to both ops_schedule (primary Postgres) & order_schedules.json (fallback mirror)
    await Promise.all([
      upsertOpsSchedules(supabaseUrl, serviceKey, merged.channels, merged.updated_by, merged.updated_at, touchedChannels),
      writeBucketJson(supabaseUrl, serviceKey, SCHEDULES_OBJECT_NAME, {
        sellerflex_dates: merged.sellerflex_dates,
        channels: merged.channels,
        updated_at: merged.updated_at,
        updated_by: merged.updated_by,
      }),
    ]);
    return res.status(200).json({
      ok: true,
      config: merged,
      message: 'Saved order schedule & date settings.',
    });
  }

  const workerInfo = await getWorkerStatus(supabaseUrl, serviceKey);
  const useQueue = workerInfo.online.length > 0;
  const allowEmergencyFallback = Boolean(body.allow_github_fallback) && auth.hasFullOpsAccess && Boolean(githubPat);
  const hostSummary = workerInfo.online.map((w) => w.host).join(', ');

  if (action === 'attention_action') {
    const attId = Number(body.attention_id || body.id || 0);
    const op = String(body.operation || 'mark_handled').trim().toLowerCase();
    if (!Number.isFinite(attId) || attId <= 0) {
      return res.status(400).json({ error: 'Valid attention_id is required.' });
    }
    const rowResp = await fetch(
      `${supabaseUrl}/rest/v1/ops_attention?id=eq.${attId}&limit=1`,
      { headers: sbHeaders(serviceKey), cache: 'no-store' }
    );
    if (!rowResp.ok) {
      return res.status(502).json({ error: 'Failed reading ops_attention row.' });
    }
    const rows = await rowResp.json().catch(() => []);
    const item = Array.isArray(rows) ? rows[0] : null;
    if (!item) {
      return res.status(404).json({ error: `Attention item #${attId} not found.` });
    }
    const nowIso = new Date().toISOString();

    if (op === 'mark_handled' || op === 'dismiss') {
      const upd = await fetch(`${supabaseUrl}/rest/v1/ops_attention?id=eq.${attId}`, {
        method: 'PATCH',
        headers: sbHeaders(serviceKey, { Prefer: 'return=representation' }),
        body: JSON.stringify({ status: 'handled', handled_at: nowIso, handled_by: auth.email }),
      });
      const updated = await upd.json().catch(() => []);
      return res.status(upd.ok ? 200 : 502).json({
        ok: upd.ok,
        item: Array.isArray(updated) ? updated[0] : null,
        message: upd.ok ? `Marked attention #${attId} as handled.` : 'Failed updating ops_attention.',
      });
    }

    if (op === 'retry') {
      const chRaw = String(item.channel || '').toLowerCase();
      const ch = chRaw.includes('flex') && !chRaw.includes('sellerflex')
        ? 'flex'
        : chRaw.includes('df')
        ? 'df'
        : chRaw.includes('fc') || chRaw.includes('firstcry')
        ? 'fc'
        : chRaw.includes('flipkart') || chRaw.includes('fk')
        ? 'flipkart'
        : chRaw;
      const isPick = item.kind === 'hazmat_unavailable' || ch === 'sellerflex';
      const rawBatch = String(item.batch_id || item.details_json?.oms_batch_id || '').trim();
      const omsBatch = String(item.details_json?.oms_batch_id || '').trim();
      const retryBatchId = /^\d+$/.test(rawBatch) ? rawBatch : (/^\d+$/.test(omsBatch) ? omsBatch : rawBatch);
      let dispatchMsg = '';
      let jobId = null;

      if (useQueue) {
        let syncJobId = null;
        if (item.kind === 'portal_oms_mismatch') {
          const sq = await enqueueOpsJob(supabaseUrl, serviceKey, {
            type: 'sync',
            channel: 'oms',
            params: { days: 1, scan_counts: true },
            priority: 110,
            requested_by: auth.email,
          });
          syncJobId = sq?.job?.id || null;
        }
        const q = await enqueueOpsJob(supabaseUrl, serviceKey, {
          type: isPick ? 'pick' : 'process',
          channel: isPick ? 'sellerflex' : ['flex', 'df', 'fc', 'flipkart'].includes(ch) ? ch : 'flex',
          params: isPick
            ? { dry_run: false, dates: 'today,tomorrow' }
            : {
                dates: 'today,tomorrow',
                batch_id: retryBatchId,
                refresh_sf: ch === 'flex',
                target_date: resolveDefaultTargetDateIst(body.target_date),
              },
          priority: 100,
          requested_by: auth.email,
        });
        jobId = q.job.id;
        dispatchMsg = syncJobId
          ? `Queued OMS sync #${syncJobId} + retry #${jobId} (${hostSummary}).`
          : `Queued retry #${jobId} (${hostSummary}).`;
      } else if (allowEmergencyFallback) {
        const wf = isPick ? 'sellerflex_pick.yml' : 'oms_order_process.yml';
        const inputs = isPick
          ? { dry_run: 'false', dates: 'today,tomorrow' }
          : {
              channel: ['flex', 'df', 'fc', 'flipkart'].includes(ch) ? ch : 'flex',
              dates: 'today,tomorrow',
              batch_id: retryBatchId,
              scan_only: 'false',
              dry_run: 'false',
            };
        const resGh = await dispatchWorkflow(githubPat, wf, inputs);
        if (!resGh.ok) {
          return res.status(502).json({ error: 'GitHub retry fallback failed.' });
        }
        dispatchMsg = 'Dispatched retry via emergency GitHub fallback.';
      } else {
        return res.status(503).json({
          error: 'WORKER_UNAVAILABLE',
          retryable: true,
          message: 'Office PC worker status is unknown or offline. Retry shortly or use owner-confirmed emergency fallback.',
        });
      }

      const upd = await fetch(`${supabaseUrl}/rest/v1/ops_attention?id=eq.${attId}`, {
        method: 'PATCH',
        headers: sbHeaders(serviceKey, { Prefer: 'return=representation' }),
        body: JSON.stringify({ status: 'retried', handled_at: nowIso, handled_by: auth.email }),
      });
      const updated = await upd.json().catch(() => []);
      return res.status(200).json({
        ok: true,
        jobId,
        item: Array.isArray(updated) ? updated[0] : null,
        message: `${dispatchMsg} Attention #${attId} marked retried.`,
      });
    }

    return res.status(400).json({ error: `Unsupported attention operation '${op}'.` });
  }

  // Pure DB/Storage actions do not require an online office-pc worker.
  if (action === 'get_auto_paused') {
    try {
      const r = await fetch(`${supabaseUrl}/storage/v1/object/bot-sessions/ops_auto_paused.json`, {
        headers: { apikey: serviceKey, Authorization: `Bearer ${serviceKey}` },
        cache: 'no-store',
      });
      if (!r.ok) return res.status(200).json({ ok: true, paused: false });
      const data = await r.json();
      return res.status(200).json({ ok: true, paused: Boolean(data?.paused) });
    } catch {
      return res.status(200).json({ ok: true, paused: false });
    }
  }

  if (action === 'get_ads_snapshot') {
    const isIsoDate = (v) => typeof v === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(v);
    const startDate = isIsoDate(body.start_date) ? body.start_date : null;
    const endDate = isIsoDate(body.end_date) ? body.end_date : null;
    const round2 = (n) => Math.round((Number(n) || 0) * 100) / 100;
    const computeAcos = (spend, sales) => (sales > 0 ? round2((spend / sales) * 100) : 0);
    const storageHeaders = { apikey: serviceKey, Authorization: `Bearer ${serviceKey}` };

    try {
      let daysMap = {};
      const histResp = await fetch(
        `${supabaseUrl}/storage/v1/object/bot-sessions/ads_daily_history.json`,
        { headers: storageHeaders, cache: 'no-store' }
      );
      if (histResp.ok) {
        const hist = await histResp.json();
        if (hist && typeof hist.days === 'object' && hist.days !== null) {
          daysMap = hist.days;
        }
      }
      if (Object.keys(daysMap).length === 0) {
        const snapResp = await fetch(
          `${supabaseUrl}/storage/v1/object/bot-sessions/ads_daily_snapshot.json`,
          { headers: storageHeaders, cache: 'no-store' }
        );
        if (snapResp.ok) {
          const single = await snapResp.json();
          if (single && typeof single === 'object') {
            const dKey = isIsoDate(single.date_ist) ? single.date_ist : null;
            if (dKey) {
              daysMap = { [dKey]: single };
            } else {
              return res.status(200).json({ ok: true, snapshot: single, days: [], available_range: null });
            }
          }
        }
      }

      const allKeys = Object.keys(daysMap).filter(isIsoDate).sort();
      if (allKeys.length === 0) {
        return res.status(200).json({ ok: true, snapshot: null, days: [], available_range: null });
      }
      const availableRange = { min_date: allKeys[0], max_date: allKeys[allKeys.length - 1] };

      const filteredKeys = allKeys
        .filter((d) => (!startDate || d >= startDate) && (!endDate || d <= endDate))
        .sort()
        .reverse(); // newest first

      let totalSpend = 0;
      let totalSales = 0;
      let latestUpdatedAt = '';
      const portMap = new Map();
      const campMap = new Map();
      const days = [];

      for (const d of filteredKeys) {
        const entry = daysMap[d] || {};
        const dSpend = Number(entry.total_spend || 0);
        const dSales = Number(entry.total_sales || 0);
        totalSpend += dSpend;
        totalSales += dSales;
        if (entry.updated_at && (!latestUpdatedAt || entry.updated_at > latestUpdatedAt)) {
          latestUpdatedAt = String(entry.updated_at);
        }
        days.push({
          date_ist: d,
          total_spend: round2(dSpend),
          total_sales: round2(dSales),
          acos: computeAcos(dSpend, dSales),
          finalized: Boolean(entry.finalized),
          updated_at: entry.updated_at || '',
        });
        for (const p of Array.isArray(entry.portfolios) ? entry.portfolios : []) {
          const nm = String(p?.name || '').trim();
          if (!nm) continue;
          const prev = portMap.get(nm) || { spend: 0, sales: 0 };
          prev.spend += Number(p?.spend || 0);
          prev.sales += Number(p?.sales || 0);
          portMap.set(nm, prev);
        }
        for (const c of Array.isArray(entry.top_campaigns) ? entry.top_campaigns : []) {
          const nm = String(c?.name || '').trim();
          if (!nm) continue;
          const prev = campMap.get(nm) || { spend: 0, sales: 0 };
          prev.spend += Number(c?.spend || 0);
          prev.sales += Number(c?.sales || 0);
          campMap.set(nm, prev);
        }
      }

      const toSortedRows = (map, limit) =>
        Array.from(map.entries())
          .map(([name, v]) => ({
            name,
            spend: round2(v.spend),
            sales: round2(v.sales),
            acos: computeAcos(v.spend, v.sales),
          }))
          .sort((a, b) => (b.sales - a.sales) || (b.spend - a.spend))
          .slice(0, limit);

      const snapshot = {
        date_ist: filteredKeys[0] || endDate || startDate || '',
        start_date: startDate || (filteredKeys[filteredKeys.length - 1] ?? ''),
        end_date: endDate || (filteredKeys[0] ?? ''),
        updated_at: latestUpdatedAt,
        total_spend: round2(totalSpend),
        total_sales: round2(totalSales),
        acos: computeAcos(totalSpend, totalSales),
        portfolios: toSortedRows(portMap, 25),
        top_campaigns: toSortedRows(campMap, 10),
      };

      return res.status(200).json({ ok: true, snapshot, days, available_range: availableRange });
    } catch {
      return res.status(200).json({ ok: true, snapshot: null, days: [], available_range: null });
    }
  }

  if (action === 'get_ads_strategy') {
    const defCfg = {
      mode: 'normal',
      lookback_days: 7,
      acos_stop_pct: 35,
      acos_boost_pct: 15,
      boost_multiplier: 2,
      dayparting_enabled: false,
      peak_start_hour: 10,
      peak_end_hour: 22,
    };
    try {
      const r = await fetch(`${supabaseUrl}/storage/v1/object/bot-sessions/ads_strategy_config.json`, {
        headers: { apikey: serviceKey, Authorization: `Bearer ${serviceKey}` },
        cache: 'no-store',
      });
      if (!r.ok) return res.status(200).json({ ok: true, config: defCfg });
      const data = await r.json();
      return res.status(200).json({ ok: true, config: { ...defCfg, ...data } });
    } catch {
      return res.status(200).json({ ok: true, config: defCfg });
    }
  }

  if (action === 'save_ads_strategy') {
    if (!auth.hasFullOpsAccess) {
      return res.status(403).json({ error: 'Restricted to owner and full-access ops.' });
    }
    const modeRaw = String(body.mode || 'normal').toLowerCase();
    const mode = ['normal', 'conservative', 'aggressive', 'hybrid'].includes(modeRaw) ? modeRaw : 'normal';
    const cfg = {
      mode,
      lookback_days: Math.max(1, Math.min(60, Number(body.lookback_days) || 7)),
      acos_stop_pct: Math.max(1, Math.min(200, Number(body.acos_stop_pct) || 35)),
      acos_boost_pct: Math.max(1, Math.min(100, Number(body.acos_boost_pct) || 15)),
      boost_multiplier: Math.max(1, Math.min(5, Number(body.boost_multiplier) || 2)),
      dayparting_enabled: Boolean(body.dayparting_enabled),
      peak_start_hour: Math.max(0, Math.min(23, Number(body.peak_start_hour ?? 10))),
      peak_end_hour: Math.max(0, Math.min(24, Number(body.peak_end_hour ?? 22))),
    };
    const up = await fetch(`${supabaseUrl}/storage/v1/object/bot-sessions/ads_strategy_config.json`, {
      method: 'POST',
      headers: {
        apikey: serviceKey,
        Authorization: `Bearer ${serviceKey}`,
        'Content-Type': 'application/json',
        'x-upsert': 'true',
      },
      body: JSON.stringify(cfg),
    });
    if (!up.ok) {
      return res.status(502).json({ error: 'SAVE_FAILED', message: 'Could not save ads strategy config.' });
    }
    return res.status(200).json({ ok: true, config: cfg, message: `Saved Ads strategy: ${mode.toUpperCase()}.` });
  }

  if (action === 'ads_shadow_sim') {
    const stopPct = Math.max(1, Math.min(200, Number(body.acos_stop_pct) || 35));
    const boostPct = Math.max(1, Math.min(100, Number(body.acos_boost_pct) || 15));
    const boostMult = Math.max(1, Math.min(5, Number(body.boost_multiplier) || 2));
    const lookbackDays = Math.max(1, Math.min(60, Number(body.lookback_days) || 7));
    const since = new Date(Date.now() - lookbackDays * 86400 * 1000).toISOString();
    try {
      const r = await fetch(
        `${supabaseUrl}/rest/v1/ads_budget_logs?select=budget_added,status,acos_7d,run_at&run_at=gte.${encodeURIComponent(since)}&limit=500`,
        { headers: { apikey: serviceKey, Authorization: `Bearer ${serviceKey}` } }
      );
      if (!r.ok) {
        const errText = await r.text().catch(() => '');
        return res.status(502).json({
          ok: false,
          error: 'SIM_QUERY_FAILED',
          message: `ads_budget_logs query failed (HTTP ${r.status}): ${errText.slice(0, 200)}`,
        });
      }
      const rows = await r.json();
      const modes = ['conservative', 'aggressive', 'hybrid'];
      const sim = {};
      for (const m of modes) {
        let stopped = 0, boosted = 0, saved = 0, extra = 0;
        for (const row of Array.isArray(rows) ? rows : []) {
          const spend = Math.max(0, Number(row?.budget_added || 0));
          const acos = row?.acos_7d !== null && row?.acos_7d !== undefined ? Number(row.acos_7d) : null;
          if (acos === null || Number.isNaN(acos)) continue;
          if ((m === 'conservative' || m === 'hybrid') && acos > stopPct) {
            stopped += 1;
            saved += spend;
          } else if ((m === 'aggressive' || m === 'hybrid') && acos < boostPct) {
            boosted += 1;
            extra += spend * Math.max(0, boostMult - 1);
          }
        }
        sim[m] = {
          stopped_count: stopped,
          boosted_count: boosted,
          spend_saved_inr: Math.round(saved),
          extra_boost_inr: Math.round(extra),
          net_delta_inr: Math.round(extra - saved),
        };
      }
      return res.status(200).json({ ok: true, sample_rows: Array.isArray(rows) ? rows.length : 0, acos_stop_pct: stopPct, acos_boost_pct: boostPct, sim });
    } catch (err) {
      return res.status(500).json({ error: 'SIM_FAILED', message: err instanceof Error ? err.message : 'Simulation failed' });
    }
  }

  if (!useQueue && !allowEmergencyFallback) {
    return res.status(503).json({
      error: 'WORKER_UNAVAILABLE',
      retryable: true,
      message: 'Office PC worker status is unknown or offline. Retry shortly or use owner-confirmed emergency fallback.',
    });
  }

  if (action === 'flex_chain') {
    const omsOnlyMode =
      process.env.EHK_OMS_ONLY_MODE !== '0' && process.env.VITE_OMS_ONLY_MODE !== 'false';
    if (!useQueue) {
      return res.status(503).json({
        error: 'WORKER_OFFLINE',
        message: 'Office PC worker is offline. Activate & Process requires an online local worker.',
      });
    }
    const rawDates = body.sellerflex_dates || body.dates;
    const isDryRun = Boolean(body.dry_run);
    const { dates, future_date } = datesToArg(rawDates);
    if (omsOnlyMode) {
      const q = await enqueueOpsJob(supabaseUrl, serviceKey, {
        type: 'process',
        channel: 'flex',
        params: {
          dry_run: isDryRun,
          dates,
          future_date,
          include_prepull: Boolean(rawDates?.future),
          notify: !isDryRun,
          wait_seconds: isDryRun ? 0 : 300,
          target_date: resolveDefaultTargetDateIst(body.target_date),
        },
        priority: isDryRun ? 80 : 100,
        requested_by: auth.email,
      });
      const labelTxt = isDryRun ? 'Flex OMS Dry Run' : 'Flex OMS Process';
      return res.status(200).json({
        ok: true,
        mode: 'queue',
        action,
        jobId: q.job.id,
        job_id: q.job.id,
        position: q.position,
        deduped: q.deduped,
        onlineWorkers: workerInfo.online.map((w) => w.host),
        dispatchedAt: new Date().toISOString(),
        message: q.deduped
          ? `Already active: #${q.job.id} (${q.job.status}) for ${labelTxt}.`
          : `Queued #${q.job.id} (${labelTxt}, OMS-only), position ${q.position} (${hostSummary}).`,
      });
    }
    const q = await enqueueOpsJob(supabaseUrl, serviceKey, {
      type: 'pick',
      channel: 'sellerflex',
      params: {
        dry_run: isDryRun,
        dates,
        future_date,
        include_prepull: Boolean(rawDates?.future),
        notify: !isDryRun,
        chain_process: !isDryRun,
        target_date: resolveDefaultTargetDateIst(body.target_date),
      },
      priority: isDryRun ? 80 : 100,
      requested_by: auth.email,
    });
    const labelTxt = isDryRun ? 'Seller Flex Dry Run' : 'Activate & Process';
    return res.status(200).json({
      ok: true,
      mode: 'queue',
      action,
      jobId: q.job.id,
      job_id: q.job.id,
      position: q.position,
      deduped: q.deduped,
      onlineWorkers: workerInfo.online.map((w) => w.host),
      dispatchedAt: new Date().toISOString(),
      message: q.deduped
        ? `Already active: #${q.job.id} (${q.job.status}) for ${labelTxt}.`
        : `Queued #${q.job.id} (${labelTxt}), position ${q.position} (${hostSummary}).`,
    });
  }

  if (action === 'portal_audit') {
    const omsOnlyMode =
      process.env.EHK_OMS_ONLY_MODE !== '0' && process.env.VITE_OMS_ONLY_MODE !== 'false';
    if (omsOnlyMode) {
      return res.status(403).json({
        error: 'OMS_ONLY_MODE',
        message: 'Direct portal audits are paused in OMS-only mode.',
      });
    }
    const chs = Array.isArray(body?.channels) && body.channels.length
      ? body.channels.map((c) => String(c).trim().toLowerCase()).filter((c) => ['flex', 'df', 'flipkart', 'fc'].includes(c))
      : ['flex', 'df', 'flipkart', 'fc'];
    const q = await enqueueOpsJob(supabaseUrl, serviceKey, {
      type: 'scan',
      channel: 'portal_audit',
      params: { channels: chs, force_proof: true, no_notify: false },
      priority: 35,
      requested_by: auth.email,
    });
    return res.status(200).json({
      ok: true,
      mode: 'queue',
      action,
      jobId: q.job.id,
      job_id: q.job.id,
      position: q.position,
      deduped: q.deduped,
      onlineWorkers: workerInfo.online.map((w) => w.host),
      dispatchedAt: new Date().toISOString(),
      message: q.deduped
        ? `Already active: #${q.job.id} (${q.job.status}) for Portal Audit.`
        : `Queued #${q.job.id} (Portal Audit: ${chs.join(', ')}), position ${q.position} (${hostSummary}).`,
    });
  }

  if (action === 'pause_auto' || action === 'resume_auto') {
    if (!useQueue) {
      return res.status(400).json({ error: 'QUEUE_REQUIRED', message: `${action} requires the local worker queue.` });
    }
    const q = await enqueueOpsJob(supabaseUrl, serviceKey, {
      type: 'scan',
      channel: action,
      params: {},
      priority: 95,
      requested_by: auth.email,
    });
    return res.status(200).json({
      ok: true,
      mode: 'queue',
      action,
      paused: action === 'pause_auto',
      jobId: q.job.id,
      job_id: q.job.id,
      message:
        action === 'pause_auto'
          ? `Queued #${q.job.id} — pausing scheduled orders/sync (print & manual stay live).`
          : `Queued #${q.job.id} — resuming scheduled automation.`,
    });
  }

  if (action === 'health_check' || action === 'clear_locks' || action === 'restart_workers') {
    if (!useQueue) {
      return res.status(400).json({ error: 'QUEUE_REQUIRED', message: `${action} requires the local worker queue.` });
    }
    const chMap = {
      health_check: 'health_check',
      clear_locks: 'clear_locks',
      restart_workers: 'worker_reload',
    };
    const labelMap = {
      health_check: 'Health Check',
      clear_locks: 'Clear Locks',
      restart_workers: 'Restart All 8 Workers',
    };
    const q = await enqueueOpsJob(supabaseUrl, serviceKey, {
      type: 'scan',
      channel: chMap[action],
      params: {},
      priority: 95,
      requested_by: auth.email,
    });
    return res.status(200).json({
      ok: true,
      mode: 'queue',
      action,
      jobId: q.job.id,
      job_id: q.job.id,
      position: q.position,
      deduped: q.deduped,
      onlineWorkers: workerInfo.online.map((w) => w.host),
      dispatchedAt: new Date().toISOString(),
      message: `Queued #${q.job.id} (${labelMap[action]}) on office-pc:sync_oms.`,
    });
  }

  if (action === 'scan_oms') {
    if (useQueue) {
      const q = await enqueueOpsJob(supabaseUrl, serviceKey, {
        type: 'scan',
        channel: 'oms',
        params: { dry_run: true },
        priority: 70,
        requested_by: auth.email,
      });
      return res.status(200).json({
        ok: true,
        mode: 'queue',
        action,
        jobId: q.job.id,
        job_id: q.job.id,
        position: q.position,
        deduped: q.deduped,
        onlineWorkers: workerInfo.online.map((w) => w.host),
        dispatchedAt: new Date().toISOString(),
        message: q.deduped
          ? `Already active: #${q.job.id} (${q.job.status}) for OMS Counts.`
          : `Queued #${q.job.id} (OMS Counts), position ${q.position} (${hostSummary}).`,
      });
    }
    const result = await dispatchWorkflow(githubPat, 'oms_order_process.yml', {
      channel: 'all',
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
      mode: 'github',
      action,
      workflow: 'oms_order_process.yml',
      dispatchedAt: new Date().toISOString(),
      message: 'Triggered OMS Counts refresh on Office PC.',
    });
  }

  if (action === 'cancel_job') {
    const jobId = Number(body.job_id);
    const shouldRestart = Boolean(body.restart);
    if (!Number.isInteger(jobId) || jobId <= 0) {
      return res.status(400).json({ error: 'Valid job_id is required.' });
    }
    const getResp = await fetch(
      `${supabaseUrl}/rest/v1/ops_jobs?id=eq.${jobId}&select=id,status,type,channel,params,priority,slot_key,requested_by`,
      {
        headers: {
          apikey: serviceKey,
          Authorization: `Bearer ${serviceKey}`,
        },
      }
    );
    const rows = getResp.ok ? await getResp.json().catch(() => []) : [];
    const job = rows?.[0];
    if (!job) {
      return res.status(404).json({ error: `Job #${jobId} not found.` });
    }
    if (!auth.hasFullOpsAccess && String(job.requested_by || '').toLowerCase() !== String(auth.email || '').toLowerCase()) {
      return res.status(403).json({ error: 'Only the owner, office ops, or job requester can cancel this job.' });
    }
    if (job.status !== 'queued' && job.status !== 'running') {
      return res.status(409).json({ error: `Job #${jobId} is already ${job.status}.` });
    }
    const nowIso = new Date().toISOString();
    const wasRunning = job.status === 'running';
    const patchResp = await fetch(
      `${supabaseUrl}/rest/v1/ops_jobs?id=eq.${jobId}&status=in.(queued,running)`,
      {
        method: 'PATCH',
        headers: {
          apikey: serviceKey,
          Authorization: `Bearer ${serviceKey}`,
          'Content-Type': 'application/json',
          Prefer: 'return=representation',
        },
        body: JSON.stringify({ status: 'cancelled', finished_at: nowIso }),
      }
    );
    const updated = patchResp.ok ? await patchResp.json().catch(() => []) : [];
    if (!updated?.length) {
      return res.status(409).json({ error: `Job #${jobId} could not be cancelled (may have just finished).` });
    }
    try {
      await fetch(`${supabaseUrl}/rest/v1/ops_runs?job_id=eq.${jobId}&status=in.(queued,running)`, {
        method: 'PATCH',
        headers: sbHeaders(serviceKey),
        body: JSON.stringify({
          status: 'cancelled',
          current_step: 'cancelled by user',
          error_summary: `Cancelled by ${auth.email || 'user'}${shouldRestart ? ' (restarting)' : ''}`,
          finished_at: nowIso,
          heartbeat_at: nowIso,
        }),
      });
    } catch {}
    if (job.type === 'pick' && String(job.channel || '').toLowerCase() === 'sellerflex') {
      try {
        const childResp = await fetch(
          `${supabaseUrl}/rest/v1/ops_jobs?type=eq.process&channel=eq.flex&status=in.(queued,running)&params->>parent_job_id=eq.${jobId}&select=id`,
          { headers: { apikey: serviceKey, Authorization: `Bearer ${serviceKey}` } }
        );
        const children = childResp.ok ? await childResp.json().catch(() => []) : [];
        for (const ch of children) {
          await fetch(`${supabaseUrl}/rest/v1/ops_jobs?id=eq.${ch.id}&status=in.(queued,running)`, {
            method: 'PATCH',
            headers: sbHeaders(serviceKey),
            body: JSON.stringify({ status: 'cancelled', finished_at: nowIso }),
          });
          await fetch(`${supabaseUrl}/rest/v1/ops_runs?job_id=eq.${ch.id}&status=in.(queued,running)`, {
            method: 'PATCH',
            headers: sbHeaders(serviceKey),
            body: JSON.stringify({
              status: 'cancelled',
              current_step: 'cancelled with parent pick',
              error_summary: `Cancelled with parent job #${jobId}`,
              finished_at: nowIso,
              heartbeat_at: nowIso,
            }),
          });
        }
      } catch {}
    }
    if (job.type === 'process' && job.channel === 'flex') {
      try {
        const parentResp = await fetch(
          `${supabaseUrl}/rest/v1/ops_jobs?type=eq.process&channel=eq.flex&status=eq.partial&params->>pending_sync=eq.true&select=id,params`,
          {
            headers: {
              apikey: serviceKey,
              Authorization: `Bearer ${serviceKey}`,
            },
          }
        );
        const parents = parentResp.ok ? await parentResp.json().catch(() => []) : [];
        for (const p of parents) {
          const nextParams = { ...(p.params || {}), pending_sync: false };
          await fetch(`${supabaseUrl}/rest/v1/ops_jobs?id=eq.${p.id}`, {
            method: 'PATCH',
            headers: {
              apikey: serviceKey,
              Authorization: `Bearer ${serviceKey}`,
              'Content-Type': 'application/json',
            },
            body: JSON.stringify({ params: nextParams }),
          });
        }
      } catch {}
    }
    if (shouldRestart) {
      const cleanParams = { ...(job.params && typeof job.params === 'object' ? job.params : {}) };
      for (const k of [
        'auto_retry_pending',
        'auto_retry_count',
        'oms_outage_retry_idx',
        'not_before_ts',
        'pending_sync',
        'retry_until_ts',
        'retry_attempt',
        'base_slot',
        'parent_job_id',
        'wait_seconds',
        'expect_batches',
        'chain_delay_sec',
      ]) {
        delete cleanParams[k];
      }
      if (job.type === 'process' && !cleanParams.target_date) {
        cleanParams.target_date = resolveDefaultTargetDateIst('');
      }
      const q = await enqueueOpsJob(supabaseUrl, serviceKey, {
        type: job.type,
        channel: job.channel || '',
        params: cleanParams,
        priority: Math.max(Number(job.priority) || 80, 100),
        requested_by: auth.email || '',
      });
      return res.status(200).json({
        ok: true,
        action,
        jobId,
        wasRunning,
        restartedJobId: q.job.id,
        position: q.position,
        message: `Cancelled ${wasRunning ? 'running ' : ''}job #${jobId} and queued fresh restart #${q.job.id} (pos ${q.position}).`,
      });
    }
    return res.status(200).json({
      ok: true,
      action,
      jobId,
      wasRunning,
      message: wasRunning
        ? `Cancelled running job #${jobId}. Worker will stop it within ~3s.`
        : `Cancelled queued job #${jobId}.`,
    });
  }

  if (action === 'sellerflex_activate' || action === 'sellerflex_inspect') {
    const omsOnlyMode =
      process.env.EHK_OMS_ONLY_MODE !== '0' && process.env.VITE_OMS_ONLY_MODE !== 'false';
    if (omsOnlyMode) {
      return res.status(403).json({
        error: 'OMS_ONLY_MODE',
        message: 'Direct Seller Flex portal actions are paused in OMS-only mode. Process via OMSGuru instead.',
      });
    }
    const isDry = action === 'sellerflex_inspect';
    const { dates, future_date } = datesToArg(body.sellerflex_dates);
    if (useQueue) {
      const q = await enqueueOpsJob(supabaseUrl, serviceKey, {
        type: 'pick',
        channel: 'sellerflex',
        params: {
          dry_run: isDry,
          dates,
          future_date,
          include_prepull: Boolean(body.sellerflex_dates?.future),
          notify: !isDry,
          target_date: resolveDefaultTargetDateIst(body.target_date),
        },
        priority: isDry ? 80 : 100,
        requested_by: auth.email,
      });
      return res.status(200).json({
        ok: true,
        mode: 'queue',
        action,
        jobId: q.job.id,
        position: q.position,
        deduped: q.deduped,
        onlineWorkers: workerInfo.online.map((w) => w.host),
        dispatchedAt: new Date().toISOString(),
        message: q.deduped
          ? `Already active: #${q.job.id} (${q.job.status}) for Seller Flex.`
          : `Queued #${q.job.id}, position ${q.position} (${hostSummary}).`,
      });
    }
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
      mode: 'github',
      action,
      workflow: 'sellerflex_pick.yml',
      dispatchedAt: new Date().toISOString(),
      message: isDry
        ? 'Triggered Seller Flex Dry Run on Office PC (~20s).'
        : `Triggered Seller Flex Picklist Activation (${dates}) on Office PC (~25s).`,
    });
  }

  if (action === 'refresh_counts') {
    if (useQueue) {
      const q = await enqueueOpsJob(supabaseUrl, serviceKey, {
        type: 'scan',
        channel: 'all',
        params: { scan_only: true, dry_run: true, refresh_sf: true },
        priority: 70,
        requested_by: auth.email,
      });
      return res.status(200).json({
        ok: true,
        mode: 'queue',
        action,
        jobId: q.job.id,
        position: q.position,
        deduped: q.deduped,
        onlineWorkers: workerInfo.online.map((w) => w.host),
        dispatchedAt: new Date().toISOString(),
        message: `Queued #${q.job.id}, position ${q.position} (${hostSummary}) — refreshing counts.`,
      });
    }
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
      mode: 'github',
      action,
      workflow: 'oms_order_process.yml',
      dispatchedAt: new Date().toISOString(),
      message: 'Refreshing Seller Flex & OMSGuru available order counts on Office PC (~30s)...',
    });
  }

  if (action === 'oms_process') {
    const channel = ['flex', 'df', 'fc', 'flipkart', 'all'].includes(body.channel) ? body.channel : 'flex';
    const { dates, future_date } = datesToArg(body.dates);
    validateFutureDate(future_date);
    const batchId = validateBatchId(body.batch_id);
    const isDry = Boolean(body.dry_run);
    const chLabel = { flex: 'Amazon Flex', df: 'Amazon DF', fc: 'FirstCry', flipkart: 'Flipkart', all: 'All Channels' }[channel];
    if (useQueue) {
      const q = await enqueueOpsJob(supabaseUrl, serviceKey, {
        type: 'process',
        channel,
        params: {
          dates,
          future_date,
          batch_id: batchId,
          dry_run: isDry,
          wait_seconds: channel === 'flex' && !isDry ? 300 : 0,
          target_date: resolveDefaultTargetDateIst(body.target_date),
        },
        priority: isDry ? 75 : 100,
        requested_by: auth.email,
      });
      return res.status(200).json({
        ok: true,
        mode: 'queue',
        action,
        jobId: q.job.id,
        position: q.position,
        deduped: q.deduped,
        onlineWorkers: workerInfo.online.map((w) => w.host),
        dispatchedAt: new Date().toISOString(),
        message: q.deduped
          ? `Already queued/running as #${q.job.id} (${q.job.status}) for ${chLabel}.`
          : `Queued #${q.job.id}, position ${q.position} (${hostSummary}) for ${chLabel}.`,
      });
    }
    const dryRun = isDry ? 'true' : 'false';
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
    return res.status(200).json({
      ok: true,
      mode: 'github',
      action,
      workflow: 'oms_order_process.yml',
      dispatchedAt: new Date().toISOString(),
      message: `${dryRun === 'true' ? 'Dry-run check' : 'Instant process'} triggered for ${chLabel} (${dates}) on Office PC (~30s).`,
    });
  }

  if (action === 'oms_sync') {
    const omsOnlyMode =
      process.env.EHK_OMS_ONLY_MODE !== '0' && process.env.VITE_OMS_ONLY_MODE !== 'false';
    if (useQueue) {
      const jobsToEnqueue = [
        enqueueOpsJob(supabaseUrl, serviceKey, {
          type: 'sync',
          channel: 'oms',
          params: { days: '1', scan_counts: true, fetch_new: true },
          priority: 40,
          requested_by: auth.email,
        }),
      ];
      if (!omsOnlyMode) {
        jobsToEnqueue.push(
          enqueueOpsJob(supabaseUrl, serviceKey, {
            type: 'sync',
            channel: 'flipkart',
            params: {},
            priority: 40,
            requested_by: auth.email,
          }),
          enqueueOpsJob(supabaseUrl, serviceKey, {
            type: 'sync',
            channel: 'amazon_sc',
            params: { days: '3' },
            priority: 30,
            requested_by: auth.email,
          })
        );
      }
      const results = await Promise.all(jobsToEnqueue);
      const first = results[0];
      const extraIds = results.slice(1).map((r) => '#' + r.job.id).join(', ');
      return res.status(200).json({
        ok: true,
        mode: 'queue',
        action,
        jobId: first.job.id,
        jobIds: results.map((r) => r.job.id),
        position: first.position,
        onlineWorkers: workerInfo.online.map((w) => w.host),
        dispatchedAt: new Date().toISOString(),
        message: extraIds
          ? `Queued #${first.job.id} (+${extraIds}), position ${first.position} (${hostSummary}).`
          : `Queued OMS sync #${first.job.id}, position ${first.position} (${hostSummary}).`,
      });
    }
    const result = await dispatchWorkflow(githubPat, 'oms_sync.yml', { days: '1' });
    if (!result.ok) {
      return res.status(502).json({
        error: 'DISPATCH_FAILED',
        message: `GitHub dispatch failed (${result.status || 'network'}): ${result.detail || 'unknown error'}`,
      });
    }
    return res.status(200).json({
      ok: true,
      mode: 'github',
      action,
      workflow: 'oms_sync.yml',
      dispatchedAt: new Date().toISOString(),
      message: 'Triggered OMSGuru + Flipkart + Amazon SC sync & KPI refresh on Office PC (~40s).',
    });
  }

  if (action === 'ads_run') {
    const omsOnlyMode =
      process.env.EHK_OMS_ONLY_MODE !== '0' && process.env.VITE_OMS_ONLY_MODE !== 'false';
    const allowAdsOverride =
      process.env.EHK_OMS_ALLOW_ADS !== '0' && process.env.VITE_OMS_ALLOW_ADS !== 'false';
    if (omsOnlyMode && !allowAdsOverride) {
      return res.status(403).json({
        error: 'OMS_ONLY_MODE',
        message: 'Amazon Ads automation is paused in OMS-only mode.',
      });
    }
    const mode = ['boost', 'portfolio', 'reset'].includes(body.mode) ? body.mode : 'boost';
    const isDry = Boolean(body.dry_run);
    if (!isDry && !auth.hasFullOpsAccess) {
      return res.status(403).json({ error: 'Only the owner or office ops can trigger live Amazon Ads budget updates.' });
    }
    if (useQueue) {
      const q = await enqueueOpsJob(supabaseUrl, serviceKey, {
        type: 'ads',
        channel: 'amazon_ads',
        params: { mode, dry_run: isDry, force_reset: mode === 'reset' },
        priority: 90,
        requested_by: auth.email,
      });
      return res.status(200).json({
        ok: true,
        mode: 'queue',
        action,
        jobId: q.job.id,
        position: q.position,
        deduped: q.deduped,
        onlineWorkers: workerInfo.online.map((w) => w.host),
        dispatchedAt: new Date().toISOString(),
        message: `Queued #${q.job.id}, position ${q.position} (${hostSummary}) for Ads (${mode}).`,
      });
    }
    const dryRun = isDry ? 'true' : 'false';
    const result = await dispatchWorkflow(githubPat, 'amazon_ads_budget.yml', {
      mode,
      dry_run: dryRun,
      allow_fallback: 'true',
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
      mode: 'github',
      action,
      workflow: 'amazon_ads_budget.yml',
      dispatchedAt: new Date().toISOString(),
      message: `Instant override triggered: ${labels[mode]} on Office PC (~30–60s). Live log will update automatically.`,
    });
  }

  return res.status(400).json({ error: `Unknown action: ${action}` });
  } catch (e) {
    return res.status(e?.http || 500).json({ error: e?.message || 'Internal server error' });
  }
}
