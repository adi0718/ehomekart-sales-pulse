const STORAGE_KEYS = {
  enabled: "enabled",
  email: "email",
  password: "password",
  status: "lastStatus",
  message: "lastMessage",
  lastCheckAt: "lastCheckAt",
  lastLoginAt: "lastLoginAt",
};

function fmtTime(iso) {
  if (!iso) return "—";
  try {
    return new Date(iso).toLocaleString("en-IN", {
      timeZone: "Asia/Kolkata",
      day: "2-digit",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
    }) + " IST";
  } catch {
    return iso;
  }
}

function setToast(msg) {
  const el = document.getElementById("toast");
  if (!el) return;
  el.textContent = msg;
  if (msg) {
    setTimeout(() => {
      if (el.textContent === msg) el.textContent = "";
    }, 3000);
  }
}

function renderState(data) {
  const enabledEl = document.getElementById("enabled");
  const emailEl = document.getElementById("email");
  const pwdEl = document.getElementById("password");
  const pillEl = document.getElementById("statusPill");
  const msgEl = document.getElementById("statusMsg");
  const checkEl = document.getElementById("lastCheck");
  const loginEl = document.getElementById("lastLogin");

  enabledEl.checked = data[STORAGE_KEYS.enabled] !== false;
  if (emailEl.value === "" && data[STORAGE_KEYS.email]) {
    emailEl.value = data[STORAGE_KEYS.email];
  }
  if (pwdEl.value === "" && data[STORAGE_KEYS.password]) {
    pwdEl.value = data[STORAGE_KEYS.password];
  }

  const st = data[STORAGE_KEYS.status] || "idle";
  pillEl.textContent = st === "ok" ? "OK" : st === "err" ? "ERR" : st.toUpperCase();
  pillEl.className = "pill" + (st === "ok" ? " ok" : st === "err" ? " err" : "");

  msgEl.textContent = data[STORAGE_KEYS.message] || "Ready.";
  checkEl.textContent = "Last check: " + fmtTime(data[STORAGE_KEYS.lastCheckAt]);
  loginEl.textContent = "Last login: " + fmtTime(data[STORAGE_KEYS.lastLoginAt]);
}

async function load() {
  const data = await chrome.storage.local.get(Object.values(STORAGE_KEYS));
  renderState(data);
}

document.getElementById("enabled").addEventListener("change", async (e) => {
  await chrome.storage.local.set({ [STORAGE_KEYS.enabled]: Boolean(e.target.checked) });
  setToast(e.target.checked ? "Auto-login enabled." : "Auto-login paused.");
});

document.getElementById("saveBtn").addEventListener("click", async () => {
  const email = document.getElementById("email").value.trim();
  const password = document.getElementById("password").value;
  if (!email || !password) {
    setToast("Enter both email and password.");
    return;
  }
  await chrome.storage.local.set({
    [STORAGE_KEYS.email]: email,
    [STORAGE_KEYS.password]: password,
  });
  setToast("Saved locally in Chrome.");
  await load();
});

document.getElementById("checkBtn").addEventListener("click", async () => {
  const email = document.getElementById("email").value.trim();
  const password = document.getElementById("password").value;
  if (email && password) {
    await chrome.storage.local.set({
      [STORAGE_KEYS.email]: email,
      [STORAGE_KEYS.password]: password,
    });
  }
  setToast("Checking OMSGuru tab…");
  chrome.runtime.sendMessage({ type: "OMS_CHECK_NOW" }, () => {
    setTimeout(load, 800);
  });
});

chrome.storage.onChanged.addListener((changes, area) => {
  if (area === "local") load();
});

load();
