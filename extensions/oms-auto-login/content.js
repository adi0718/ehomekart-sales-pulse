(() => {
  const AUTH_PATH_RE = /^\/(?:login|signin|users\/sign_in)(?:\/|$)/i;

  const EMAIL_SELECTORS = [
    "input#user_email",
    "input[type='email']",
    "input[name*='email' i]",
    "input[name*='user' i]",
  ];

  const PASSWORD_SELECTORS = [
    "input#user_password",
    "input[type='password']",
    "input[name*='pass' i]",
  ];

  const SUBMIT_SELECTORS = [
    "button[type='submit']",
    "input[type='submit']",
  ];

  const SUBMIT_TEXTS = ["sign in", "login", "log in"];

  function isVisible(el) {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") {
      return false;
    }
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }

  function findFirstVisible(selectors) {
    for (const sel of selectors) {
      const nodes = document.querySelectorAll(sel);
      for (const node of nodes) {
        if (isVisible(node)) return node;
      }
    }
    return null;
  }

  function findSubmitButton() {
    const direct = findFirstVisible(SUBMIT_SELECTORS);
    if (direct) return direct;

    const buttons = document.querySelectorAll("button, input[type='button'], a.btn");
    for (const btn of buttons) {
      if (!isVisible(btn)) continue;
      const txt = (btn.innerText || btn.value || "").trim().toLowerCase();
      if (SUBMIT_TEXTS.some((t) => txt.includes(t))) {
        return btn;
      }
    }
    return null;
  }

  function isAuthUrl(url) {
    try {
      const parsed = new URL(url || window.location.href);
      return AUTH_PATH_RE.test(parsed.pathname);
    } catch {
      return false;
    }
  }

  function setNativeValue(el, value) {
    const proto = window.HTMLInputElement.prototype;
    const descriptor = Object.getOwnPropertyDescriptor(proto, "value");
    if (descriptor && typeof descriptor.set === "function") {
      descriptor.set.call(el, value);
    } else {
      el.value = value;
    }
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function isLoginPage() {
    if (!isAuthUrl(window.location.href)) return false;
    return Boolean(findFirstVisible(PASSWORD_SELECTORS));
  }

  let running = false;

  async function runCheckAndLogin() {
    if (running) return;
    running = true;

    try {
      const cfg = await chrome.storage.local.get(["enabled", "email", "password"]);
      const enabled = cfg.enabled !== false;

      if (!isLoginPage()) {
        chrome.runtime.sendMessage({
          type: "OMS_STATUS",
          status: "ok",
          message: "Logged in on " + window.location.pathname,
        });
        return;
      }

      if (!enabled) {
        chrome.runtime.sendMessage({
          type: "OMS_STATUS",
          status: "err",
          message: "On login page (auto-login disabled).",
        });
        return;
      }

      const email = (cfg.email || "").trim();
      const password = cfg.password || "";
      if (!email || !password) {
        chrome.runtime.sendMessage({
          type: "OMS_STATUS",
          status: "err",
          message: "Missing OMSGuru credentials in extension popup.",
        });
        return;
      }

      const emailEl = findFirstVisible(EMAIL_SELECTORS);
      const pwdEl = findFirstVisible(PASSWORD_SELECTORS);
      if (!emailEl || !pwdEl) {
        chrome.runtime.sendMessage({
          type: "OMS_STATUS",
          status: "err",
          message: "Login form not visible yet.",
        });
        return;
      }

      // Ask background service worker for loop-guard permission before submitting.
      const permit = await new Promise((resolve) => {
        chrome.runtime.sendMessage({ type: "OMS_REQUEST_LOGIN_ATTEMPT" }, (res) => {
          resolve(res || { allowed: false, reason: "no_response" });
        });
      });

      if (!permit.allowed) {
        chrome.runtime.sendMessage({
          type: "OMS_STATUS",
          status: "err",
          message: "Loop guard active: " + (permit.reason || "max 2 attempts / 15m"),
        });
        return;
      }

      emailEl.focus();
      setNativeValue(emailEl, email);

      pwdEl.focus();
      setNativeValue(pwdEl, password);

      const submitBtn = findSubmitButton();
      if (submitBtn) {
        submitBtn.click();
      } else {
        pwdEl.dispatchEvent(
          new KeyboardEvent("keydown", { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true })
        );
      }

      chrome.runtime.sendMessage({
        type: "OMS_STATUS",
        status: "ok",
        message: "Login submitted.",
        didLogin: true,
      });
    } catch (err) {
      chrome.runtime.sendMessage({
        type: "OMS_STATUS",
        status: "err",
        message: "Error: " + (err && err.name ? err.name : "unknown"),
      });
    } finally {
      running = false;
    }
  }

  // Wait briefly for SPA hydration if needed.
  setTimeout(runCheckAndLogin, 900);

  chrome.runtime.onMessage.addListener((msg) => {
    if (msg && msg.type === "OMS_TRIGGER_CHECK") {
      runCheckAndLogin();
    }
  });
})();
