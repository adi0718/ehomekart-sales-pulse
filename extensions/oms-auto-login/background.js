const OMS_ORIGIN = "https://client.omsguru.com";
const OMS_HOME_URL = "https://client.omsguru.com/orders";
const ALARM_NAME = "oms_ist_schedule_tick";
const WINDOW_MS = 15 * 60 * 1000;
const MAX_ATTEMPTS_PER_WINDOW = 2;

function getIstParts(date = new Date()) {
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).formatToParts(date);

  const map = {};
  for (const p of parts) {
    if (p.type !== "literal") map[p.type] = Number(p.value);
  }
  return {
    key: `${map.year}-${String(map.month).padStart(2, "0")}-${String(map.day).padStart(2, "0")} ${String(map.hour).padStart(2, "0")}:${String(map.minute).padStart(2, "0")}`,
    hour: map.hour,
    minute: map.minute,
  };
}

function getScheduledTimesIst() {
  const times = new Set(["07:45", "08:28"]);
  for (let mins = 8 * 60 + 30; mins <= 17 * 60; mins += 30) {
    const h = Math.floor(mins / 60);
    const m = mins % 60;
    times.add(`${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`);
  }
  return times;
}

const SCHEDULED_TIMES_IST = getScheduledTimesIst();

async function setBadge(status) {
  if (status === "ok") {
    await chrome.action.setBadgeText({ text: "OK" });
    await chrome.action.setBadgeBackgroundColor({ color: "#16a34a" });
  } else if (status === "err") {
    await chrome.action.setBadgeText({ text: "ERR" });
    await chrome.action.setBadgeBackgroundColor({ color: "#dc2626" });
  } else {
    await chrome.action.setBadgeText({ text: "" });
  }
}

async function updateStatus(status, message, didLogin = false) {
  const nowIso = new Date().toISOString();
  const payload = {
    lastStatus: status,
    lastMessage: message,
    lastCheckAt: nowIso,
  };
  if (didLogin) {
    payload.lastLoginAt = nowIso;
  }
  await chrome.storage.local.set(payload);
  await setBadge(status);
}

async function ensureAlarm() {
  const existing = await chrome.alarms.get(ALARM_NAME);
  if (!existing) {
    chrome.alarms.create(ALARM_NAME, { periodInMinutes: 1 });
  }
}

async function checkOrOpenOmsTab() {
  const cfg = await chrome.storage.local.get(["enabled", "email", "password"]);
  if (cfg.enabled === false) {
    return;
  }
  if (!cfg.email || !cfg.password) {
    await updateStatus("err", "Missing OMSGuru credentials.");
    return;
  }

  const tabs = await chrome.tabs.query({ url: `${OMS_ORIGIN}/*` });
  if (tabs.length > 0) {
    const tab = tabs[0];
    await chrome.tabs.reload(tab.id);
    return;
  }
  await chrome.tabs.create({ url: OMS_HOME_URL, active: false });
}

async function handleLoginAttemptRequest() {
  const now = Date.now();
  const data = await chrome.storage.local.get(["attemptTimestamps"]);
  const raw = Array.isArray(data.attemptTimestamps) ? data.attemptTimestamps : [];
  const recent = raw.filter((ts) => typeof ts === "number" && now - ts < WINDOW_MS);

  if (recent.length >= MAX_ATTEMPTS_PER_WINDOW) {
    await chrome.storage.local.set({ attemptTimestamps: recent });
    return { allowed: false, reason: "max 2 attempts in 15 min" };
  }

  recent.push(now);
  await chrome.storage.local.set({ attemptTimestamps: recent });
  return { allowed: true };
}

chrome.runtime.onInstalled.addListener(async () => {
  const existing = await chrome.storage.local.get(["enabled"]);
  if (typeof existing.enabled === "undefined") {
    await chrome.storage.local.set({ enabled: true });
  }
  await ensureAlarm();
});

chrome.runtime.onStartup.addListener(async () => {
  await ensureAlarm();
});

chrome.alarms.onAlarm.addListener(async (alarm) => {
  if (alarm.name !== ALARM_NAME) return;

  const { key, hour, minute } = getIstParts();
  const hhmm = `${String(hour).padStart(2, "0")}:${String(minute).padStart(2, "0")}`;
  if (!SCHEDULED_TIMES_IST.has(hhmm)) return;

  const data = await chrome.storage.local.get(["lastScheduledKey"]);
  if (data.lastScheduledKey === key) return;

  await chrome.storage.local.set({ lastScheduledKey: key });
  await checkOrOpenOmsTab();
});

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (!msg || !msg.type) return;

  if (msg.type === "OMS_CHECK_NOW") {
    checkOrOpenOmsTab()
      .then(() => sendResponse({ ok: true }))
      .catch((err) => sendResponse({ ok: false, error: String(err && err.message ? err.message : err) }));
    return true;
  }

  if (msg.type === "OMS_REQUEST_LOGIN_ATTEMPT") {
    handleLoginAttemptRequest()
      .then((res) => sendResponse(res))
      .catch(() => sendResponse({ allowed: false, reason: "storage_error" }));
    return true;
  }

  if (msg.type === "OMS_STATUS") {
    updateStatus(msg.status, msg.message || "", Boolean(msg.didLogin))
      .then(() => sendResponse({ ok: true }))
      .catch(() => sendResponse({ ok: false }));
    return true;
  }
});

ensureAlarm();
