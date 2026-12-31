"""
auto_relogin.py - Self-healing headless portal auto-relogin helper.

Reads optional local-only credentials from `C:\\ehomekart-runner\\.env`
(already loaded via `amazon_session_store.load_office_env()`):
  - OMSGURU_EMAIL, OMSGURU_PASSWORD
  - AMZ_BOT_EMAIL, AMZ_BOT_PASSWORD, AMZ_BOT_TOTP_SECRET
  - SELLERFLEX_EMAIL, SELLERFLEX_PASSWORD, SELLERFLEX_TOTP_SECRET
  - AMAZON_DF_EMAIL, AMAZON_DF_PASSWORD, AMAZON_DF_TOTP_SECRET
  - FIRSTCRY_EMAIL, FIRSTCRY_PASSWORD
  - FLIPKART_EMAIL, FLIPKART_PASSWORD

Never prints passwords, TOTP secrets, or generated OTP codes.
Attempts at most once per portal per process run.
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any

from amazon_session_store import load_office_env
from profile_lock import LOCKS_DIR

_ATTEMPTED_PORTALS_UNTIL: dict[str, float] = {}
COOLDOWN_SECONDS = 10 * 60
TRANSIENT_COOLDOWN_SECONDS = 3 * 60
_TRANSIENT_ERROR_TOKENS = (
    "imap",
    "enotfound",
    "getaddrinfo",
    "timeout",
    "timed out",
    "connection reset",
    "network",
    "dns",
    "temporary",
)


def _is_transient_relogin_error(reason: str) -> bool:
    r = (reason or "").lower()
    return any(tok in r for tok in _TRANSIENT_ERROR_TOKENS)

_ABORT_IMMEDIATE_REASONS = (
    "captcha_required",
    "passkey_required",
    "invalid_password",
    "invalid_credentials",
    "otp_required",
    "account_locked",
)

_SIGNIN_TOKENS = (
    "/ap/signin",
    "/ap/mfa",
    "/ap/cvf",
    "/ap/challenge",
    "signin",
    "login",
    "/users/sign_in",
)


def _is_auth_url(url: str) -> bool:
    u = (url or "").lower()
    return any(tok in u for tok in _SIGNIN_TOKENS)


def _has_amazon_captcha(page: Any) -> bool:
    u = (page.url or "").lower()
    if any(tok in u for tok in ("/ap/cvf", "captcha", "opfcaptcha")):
        return True
    selectors = (
        "#auth-captcha-image",
        "img[src*='captcha' i]",
        "input[name='cvf_captcha_input']",
        "form[action*='validateCaptcha' i]",
        "#captchacharacters",
    )
    for sel in selectors:
        try:
            if page.locator(sel).count() > 0 and page.locator(sel).first.is_visible():
                return True
        except Exception:
            continue
    return False


def _has_amazon_passkey_prompt(page: Any) -> bool:
    u = (page.url or "").lower()
    if "passkey" in u or "webauthn" in u:
        return True
    try:
        txt = (page.evaluate("() => (document.body?.innerText || '')") or "").lower()
        if any(tok in txt for tok in ("sign in with a passkey", "use your passkey", "create a passkey", "touch your security key")):
            return True
    except Exception:
        pass
    return False


def _has_amazon_password_error(page: Any) -> bool:
    selectors = ("#auth-error-message-box", ".a-alert-error .a-alert-content")
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if loc.count() > 0 and loc.is_visible():
                txt = (loc.inner_text() or "").lower()
                if any(
                    tok in txt
                    for tok in (
                        "your password is incorrect",
                        "incorrect password",
                        "wrong password",
                        "we cannot find an account",
                        "there was a problem",
                    )
                ):
                    return True
        except Exception:
            continue
    return False


def _emit_relogin_alert(portal: str, reason: str) -> None:
    """Emit redacted ops_attention + ntfy notification without ever leaking credentials/tokens."""
    safe_portal = re.sub(r"[^a-z0-9_]", "", (portal or "").lower()) or "unknown"
    safe_reason = re.sub(r"[^a-z0-9_:]", "", (reason or "").lower()) or "login_failed"
    summary = f"Auto-relogin stopped for {safe_portal}: {safe_reason}"
    try:
        import ops_journal

        ops_journal.record_attention(
            "session_expired",
            channel=safe_portal,
            summary=summary,
            details={"portal": safe_portal, "reason": safe_reason},
            status="open",
        )
    except Exception:
        pass
    try:
        import notify_ntfy

        notify_ntfy.send_ntfy_card(
            title=f"Login needed: {safe_portal}",
            subtitle=summary,
            status="warning",
            level="warning",
            priority="high",
        )
    except Exception as exc:
        print(f"[relogin] ntfy alert failed for {safe_portal}: {type(exc).__name__}", flush=True)


def _fill_first_visible(page: Any, selectors: tuple[str, ...], value: str) -> bool:
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if loc.count() > 0 and loc.is_visible():
                loc.fill(value, timeout=6000)
                return True
        except Exception:
            continue
    return False


def _click_first_visible(page: Any, selectors: tuple[str, ...]) -> bool:
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if loc.count() > 0 and loc.is_visible():
                loc.click(timeout=8000)
                return True
        except Exception:
            continue
    return False


def _check_box_if_visible(page: Any, selectors: tuple[str, ...]) -> None:
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if loc.count() > 0 and loc.is_visible() and not loc.is_checked():
                loc.check(timeout=4000)
                return
        except Exception:
            continue


def _wait_off_auth(page: Any, timeout_ms: int = 16000) -> bool:
    elapsed = 0
    step_ms = 600
    while elapsed < timeout_ms:
        try:
            if _has_amazon_captcha(page):
                return False
            pwd_count = page.locator("input[type='password']").count()
            if not _is_auth_url(page.url) and pwd_count == 0:
                return True
        except Exception:
            pass
        page.wait_for_timeout(step_ms)
        elapsed += step_ms
    return False


def _relogin_omsguru(page: Any, *, use_user2: bool = False, user_slot: int | None = None) -> tuple[bool, str]:
    slot = user_slot if user_slot in (1, 2, 3) else (2 if use_user2 else 1)
    if slot == 3:
        email = os.getenv("OMS_USER3_EMAIL", "").strip()
        password = os.getenv("OMS_USER3_PASSWORD", "").strip()
    elif slot == 2:
        email = os.getenv("OMS_USER2_EMAIL", "").strip()
        password = os.getenv("OMS_USER2_PASSWORD", "").strip()
    else:
        email = os.getenv("OMSGURU_EMAIL", "").strip()
        password = os.getenv("OMSGURU_PASSWORD", "").strip()
    if not email or not password:
        return False, "missing_credentials"

    filled_email = _fill_first_visible(
        page,
        (
            "input#user_email",
            "input[type='email']",
            "input[name*='email' i]",
            "input[name*='user' i]",
            "input[type='text']",
        ),
        email,
    )
    filled_pwd = _fill_first_visible(
        page,
        ("input#user_password", "input[type='password']", "input[name*='pass' i]"),
        password,
    )
    if not (filled_email and filled_pwd):
        return False, "login_form_not_found"

    clicked = _click_first_visible(
        page,
        (
            "button[type='submit']",
            "input[type='submit']",
            "button:has-text('Sign in')",
            "button:has-text('Login')",
            "button:has-text('Log in')",
        ),
    )
    if not clicked:
        try:
            page.locator("input[type='password']").first.press("Enter")
        except Exception:
            return False, "submit_failed"

    if _wait_off_auth(page, timeout_ms=18000):
        page.wait_for_timeout(1200)
        return True, "ok"
    return False, "login_failed"


def _relogin_amazon_like(page: Any, portal: str) -> tuple[bool, str]:
    if portal == "sellerflex":
        email = (os.getenv("SELLERFLEX_EMAIL") or os.getenv("AMZ_BOT_EMAIL") or "").strip()
        password = (os.getenv("SELLERFLEX_PASSWORD") or os.getenv("AMZ_BOT_PASSWORD") or "").strip()
        totp_secret = (os.getenv("SELLERFLEX_TOTP_SECRET") or os.getenv("AMZ_BOT_TOTP_SECRET") or "").strip()
    elif portal == "amazon_df":
        email = os.getenv("AMAZON_DF_EMAIL", "").strip()
        password = os.getenv("AMAZON_DF_PASSWORD", "").strip()
        totp_secret = os.getenv("AMAZON_DF_TOTP_SECRET", "").strip()
    else:
        email = os.getenv("AMZ_BOT_EMAIL", "").strip()
        password = os.getenv("AMZ_BOT_PASSWORD", "").strip()
        totp_secret = os.getenv("AMZ_BOT_TOTP_SECRET", "").strip()

    if not email or not password:
        return False, "missing_credentials"

    if _has_amazon_captcha(page):
        return False, "captcha_required"
    if _has_amazon_passkey_prompt(page):
        return False, "passkey_required"

    # Step 1: Email step (Amazon commonly splits email -> Continue -> password)
    email_selectors = (
        "input#ap_email",
        "input#ap_email_login",
        "input[name='email']",
        "input[type='email']",
    )
    pwd_selectors = (
        "input#ap_password",
        "input[name='password']",
        "input[type='password']",
    )
    has_pwd_now = False
    try:
        has_pwd_now = page.locator("input#ap_password, input[type='password']").count() > 0 and page.locator(
            "input#ap_password, input[type='password']"
        ).first.is_visible()
    except Exception:
        pass

    if _fill_first_visible(page, email_selectors, email) and not has_pwd_now:
        _click_first_visible(
            page,
            ("input#continue", "button#continue", "button[type='submit']", "input[type='submit']"),
        )
        page.wait_for_timeout(2000)

    if _has_amazon_captcha(page):
        return False, "captcha_required"
    if _has_amazon_passkey_prompt(page):
        return False, "passkey_required"

    # Wait briefly for password field if page is transitioning
    try:
        page.locator("input#ap_password, input[type='password']").first.wait_for(state="visible", timeout=8000)
    except Exception:
        pass

    if _has_amazon_captcha(page):
        return False, "captcha_required"
    if _has_amazon_passkey_prompt(page):
        return False, "passkey_required"

    if not _fill_first_visible(page, pwd_selectors, password):
        # Could already be past password directly to MFA? Check before failing
        otp_visible = False
        try:
            otp_visible = page.locator("input#auth-mfa-otpcode, input[name='otpCode']").count() > 0
        except Exception:
            pass
        if not otp_visible:
            return False, "password_field_not_found"
    else:
        _check_box_if_visible(page, ("input[name='rememberMe']",))
        _click_first_visible(
            page,
            ("input#signInSubmit", "button#signInSubmit", "button[type='submit']", "input[type='submit']"),
        )
        page.wait_for_timeout(2500)

    if _has_amazon_captcha(page):
        return False, "captcha_required"
    if _has_amazon_passkey_prompt(page):
        return False, "passkey_required"
    if _has_amazon_password_error(page):
        return False, "invalid_password"

    # Step 3: 2SV / TOTP challenge if requested
    otp_selectors = ("input#auth-mfa-otpcode", "input[name='otpCode']", "input[name*='otp' i]")
    otp_present = False
    for sel in otp_selectors:
        try:
            if page.locator(sel).count() > 0 and page.locator(sel).first.is_visible():
                otp_present = True
                break
        except Exception:
            continue

    if otp_present or "/ap/mfa" in (page.url or "").lower():
        if not totp_secret:
            return False, "totp_secret_missing"
        try:
            import pyotp
        except ImportError:
            print(f"[auto_relogin] pyotp is not installed; skipping 2SV auto-relogin for {portal}.")
            return False, "pyotp_not_installed"

        clean_secret = re.sub(r"\s+", "", totp_secret).upper()
        try:
            otp_code = pyotp.TOTP(clean_secret).now()
        except Exception:
            return False, "invalid_totp_secret"

        if not _fill_first_visible(page, otp_selectors, otp_code):
            return False, "otp_field_not_found"
        _check_box_if_visible(
            page,
            (
                "input#auth-mfa-remember-device",
                "input[name='rememberDevice']",
                "input[id*='remember-device' i]",
                "label:has-text(\"Don't require OTP\") input[type='checkbox']",
            ),
        )
        _click_first_visible(
            page,
            ("input#auth-signin-button", "button#auth-signin-button", "button[type='submit']", "input[type='submit']"),
        )
        page.wait_for_timeout(2500)

    if _has_amazon_captcha(page):
        return False, "captcha_required"
    if _has_amazon_passkey_prompt(page):
        return False, "passkey_required"
    if _has_amazon_password_error(page):
        return False, "invalid_password"

    if _wait_off_auth(page, timeout_ms=20000):
        page.wait_for_timeout(1500)
        return True, "ok"
    return False, "login_failed"


def _has_flipkart_otp_prompt(page: Any) -> bool:
    selectors = (
        "input[name*='otp' i]",
        "input[placeholder*='OTP' i]",
    )
    for sel in selectors:
        try:
            if page.locator(sel).count() > 0 and page.locator(sel).first.is_visible():
                return True
        except Exception:
            continue
    try:
        if page.locator("text=/enter otp|one time password|verification code/i").count() > 0:
            return True
    except Exception:
        pass
    return False


def _relogin_flipkart(page: Any) -> tuple[bool, str]:
    mobile = os.getenv("FLIPKART_MOBILE", "").strip()
    email = os.getenv("FLIPKART_EMAIL", "").strip()
    password = os.getenv("FLIPKART_PASSWORD", "").strip()
    login_id = mobile or email
    if not login_id:
        return False, "missing_credentials"

    # Always navigate cleanly to root seller.flipkart.com when the login modal input isn't visible
    modal_input_sel = "input[placeholder='Mobile number or email']"
    def _modal_input_visible() -> bool:
        try:
            loc = page.locator(modal_input_sel).first
            return loc.count() > 0 and loc.is_visible()
        except Exception:
            return False

    if not _modal_input_visible():
        if (page.url or "").lower().rstrip("/") != "https://seller.flipkart.com":
            page.goto("https://seller.flipkart.com/", wait_until="domcontentloaded", timeout=45000)
        try:
            login_btn = page.locator("button:has-text('Login')").first
            login_btn.wait_for(state="visible", timeout=15000)
            page.wait_for_timeout(800)
            login_btn.click(timeout=5000)
        except Exception:
            _click_first_visible(
                page,
                ("button:has-text('Login')", "button:has-text('Log in')", "a:has-text('Login')"),
            )
        try:
            page.locator(modal_input_sel).first.wait_for(state="visible", timeout=8000)
        except Exception:
            try:
                page.locator("button:has-text('Login')").first.click(timeout=4000)
                page.locator(modal_input_sel).first.wait_for(state="visible", timeout=12000)
            except Exception:
                pass

    if _modal_input_visible():
        page.locator(modal_input_sel).first.fill(login_id)
        filled_user = True
    else:
        # Strict fallback: never touch the footer Contact Us form fields
        safe_user_selectors = (
            "input[placeholder*='Mobile number or email' i]",
            "input[placeholder*='Mobile' i]:not([name='contactInformation']):not([name='fullName'])",
            "input[placeholder*='Phone' i]:not([name='contactInformation']):not([name='fullName'])",
            "input[type='tel']:not([name='contactInformation'])",
            "input[name='username']",
            "input[name='email']:not([name='contactInformation'])",
            "input[type='email']:not([name='contactInformation'])",
        )
        filled_user = _fill_first_visible(page, safe_user_selectors, login_id)

    if not filled_user:
        return False, "username_field_not_found"

    page.wait_for_timeout(400)
    t_before_otp = time.time()
    cont_clicked = False
    try:
        cont_btn = page.locator("button:has-text('Continue')").first
        cont_btn.wait_for(state="visible", timeout=8000)
        if not cont_btn.is_disabled():
            cont_btn.click(timeout=5000)
            cont_clicked = True
    except Exception:
        pass
    if not cont_clicked:
        cont_clicked = _click_first_visible(
            page,
            ("button:has-text('Continue')", "button:has-text('Next')", "button[type='submit']"),
        )
    print(f"[auto_relogin] Filled Flipkart login modal & clicked Continue: {cont_clicked}", flush=True)
    if not cont_clicked:
        return False, "continue_button_not_clickable"
    page.wait_for_timeout(2000)

    # Check if password field appeared (legacy flow)
    pwd_vis = False
    try:
        pwd_vis = page.locator("input[type='password']").count() > 0 and page.locator("input[type='password']").first.is_visible()
    except Exception:
        pass
    if pwd_vis and password:
        _fill_first_visible(page, ("input[type='password']", "input[name='password']"), password)
        _click_first_visible(
            page,
            ("button[type='submit']", "button:has-text('Login')", "button:has-text('Log in')", "button:has-text('Sign in')"),
        )
        page.wait_for_timeout(3000)
        txt = (page.locator("body").inner_text(timeout=2000) or "").lower()
        return ("existing seller?" not in txt and ("home" in txt or "orders" in txt)), "password_login"

    # New Email-OTP flow: click exact "Send OTP on email" text (rendered as non-<button> element)
    if os.getenv("GMAIL_OTP_EMAIL", "").strip() and os.getenv("GMAIL_OTP_APP_PASSWORD", "").strip():
        t_before_otp = time.time()
        email_otp_clicked = False
        try:
            exact_el = page.get_by_text("Send OTP on email", exact=True).first
            exact_el.wait_for(state="visible", timeout=6000)
            exact_el.click(timeout=5000)
            email_otp_clicked = True
        except Exception:
            email_otp_clicked = _click_first_visible(
                page,
                (
                    "text=/send otp on e?-?mail/i",
                    "button:has-text('Send OTP on email')",
                    "span:has-text('Send OTP on email')",
                    "p:has-text('Send OTP on email')",
                    "button:has-text('Send OTP on mail')",
                    "button:has-text('Email OTP')",
                ),
            )
        print(f"[auto_relogin] Clicked 'Send OTP on email': {email_otp_clicked}", flush=True)
        if not email_otp_clicked:
            return False, "send_otp_on_email_not_found"
        page.wait_for_timeout(1500)
        from gmail_otp import fetch_latest_otp

        print("[auto_relogin] Waiting for Flipkart OTP email in Gmail...", flush=True)
        otp = fetch_latest_otp(sender_contains="flipkart", min_epoch=t_before_otp, wait_sec=75, poll_interval=4)
        if not otp:
            return False, "gmail_otp_timeout"

        # Fill either a single OTP input or split 1-digit inputs
        filled_otp = False
        otp_single = page.locator(
            "input[placeholder*='OTP' i]:visible, input[name*='otp' i]:visible, input[autocomplete='one-time-code']:visible"
        )
        if otp_single.count() == 1:
            otp_single.first.fill(otp)
            filled_otp = True
        else:
            # Prefer Flipkart's exact aria-label OTP boxes (never touch footer Contact Us inputs)
            digit_inputs = page.locator("input[aria-label*='OTP character' i]:visible")
            if digit_inputs.count() < len(otp):
                digit_inputs = page.locator("input[maxlength='1']:visible")
            if digit_inputs.count() < len(otp):
                digit_inputs = page.locator(
                    "input[type='tel']:visible:not([name='contactInformation']):not([name='fullName']):not([name='message'])"
                )
            if digit_inputs.count() >= len(otp):
                for idx, ch in enumerate(otp):
                    digit_inputs.nth(idx).fill(ch)
                filled_otp = True
        if not filled_otp:
            return False, "otp_input_not_found"

        page.wait_for_timeout(400)
        _click_first_visible(
            page,
            (
                "button:has-text('Continue to login')",
                "button:has-text('Login')",
                "button:has-text('Log in')",
                "button:has-text('Verify')",
                "button:has-text('Continue')",
                "button[type='submit']",
            ),
        )
        page.wait_for_timeout(8000)
        try:
            txt = (page.locator("body").inner_text(timeout=3000) or "").lower()
            if "existing seller?" not in txt and ("orders" in txt or "listings" in txt or "ehomekart" in txt):
                return True, "gmail_otp_login_ok"
        except Exception:
            pass
        return False, "gmail_otp_verify_failed"

    if _has_flipkart_otp_prompt(page):
        return False, "otp_required"
    return False, "password_field_not_found"


def _relogin_firstcry(page: Any) -> tuple[bool, str]:
    email = os.getenv("FIRSTCRY_EMAIL", "").strip()
    password = os.getenv("FIRSTCRY_PASSWORD", "").strip()
    if not email or not password:
        return False, "missing_credentials"

    filled_email = _fill_first_visible(
        page,
        (
            "input[type='email']",
            "input[placeholder*='Email' i]",
            "input[name*='email' i]",
            "input[name*='user' i]",
            "input[id*='user' i]",
            "input[id*='email' i]",
            "input[type='text']",
        ),
        email,
    )
    filled_pwd = _fill_first_visible(
        page,
        ("input[type='password']", "input[name*='pass' i]", "input[id*='pass' i]"),
        password,
    )
    if not (filled_email and filled_pwd):
        return False, "login_form_not_found"

    clicked = _click_first_visible(
        page,
        (
            "button[type='submit']:has-text('Login')",
            "button:has-text('Login')",
            "button[type='submit']",
            "input[type='submit']",
            "button:has-text('Log in')",
            "button:has-text('Sign in')",
        ),
    )
    if not clicked:
        try:
            page.locator("input[type='password']").first.press("Enter")
        except Exception:
            return False, "submit_failed"

    elapsed = 0
    while elapsed < 18000:
        page.wait_for_timeout(1000)
        elapsed += 1000
        # Dismiss optional "Change Password" reminder modal if shown.
        try:
            skip_btn = page.locator("button:has-text('Skip')").first
            if skip_btn.count() > 0 and skip_btn.is_visible():
                skip_btn.click(timeout=4000)
                page.wait_for_timeout(1500)
                continue
        except Exception:
            pass
        # Detect OTP prompt immediately instead of generic login_failed.
        try:
            otp_inp = page.locator("input[placeholder*='OTP' i]").first
            if otp_inp.count() > 0 and otp_inp.is_visible():
                return False, "otp_required"
        except Exception:
            pass
        # FirstCry Vcom is a Vue/Bulma SPA; check visible password field rather than DOM count.
        try:
            pwd_vis = False
            pwd_loc = page.locator("input[type='password']")
            for i in range(pwd_loc.count()):
                if pwd_loc.nth(i).is_visible():
                    pwd_vis = True
                    break
            if not pwd_vis and not _is_auth_url(page.url):
                page.wait_for_timeout(1500)
                return True, "ok"
        except Exception:
            pass

    # Safe diagnostic keyword check (never logs credentials or raw tokens).
    try:
        txt = (page.evaluate("() => (document.body?.innerText || '')") or "").lower()
        for kw, code in (
            ("enter otp", "otp_required"),
            ("resend otp", "otp_required"),
            ("invalid", "invalid_credentials"),
            ("incorrect", "invalid_credentials"),
            ("wrong password", "invalid_credentials"),
            ("locked", "account_locked"),
            ("captcha", "captcha_required"),
            ("change password", "change_password_prompt"),
            ("accept", "terms_prompt"),
        ):
            if kw in txt:
                # Only treat hidden modal keywords if the corresponding control is visible.
                if code in ("otp_required", "change_password_prompt", "terms_prompt"):
                    continue
                return False, code
    except Exception:
        pass
    return False, "login_failed"


def try_auto_relogin(page: Any, portal: str) -> tuple[bool, str]:
    """
    Attempt automated sign-in with per-portal TTL cooldown:
      - 10 min after a normal failed relogin
      - 3 min after a transient network / DNS / Gmail IMAP error
      - Cleared immediately on any successful login
    Returns (True, "ok") on success or (False, reason_code) on failure.
    """
    load_office_env()
    key = (portal or "").strip().lower()
    now_ts = time.time()
    mem_until = float(_ATTEMPTED_PORTALS_UNTIL.get(key) or 0.0)
    if now_ts < mem_until:
        return False, "cooldown"

    cd_file = LOCKS_DIR / f"relogin_{key}.json"
    if cd_file.exists():
        try:
            cd_data = json.loads(cd_file.read_text(encoding="utf-8"))
            if cd_data.get("reason") == "missing_credentials":
                cd_file.unlink()
            elif now_ts < float(cd_data.get("until") or 0):
                return False, "cooldown"
        except Exception:
            pass

    try:
        if key == "omsguru":
            ok, reason = _relogin_omsguru(page, use_user2=False)
        elif key in ("omsguru_2", "oms_2"):
            ok, reason = _relogin_omsguru(page, user_slot=2)
        elif key in ("omsguru_3", "oms_3"):
            ok, reason = _relogin_omsguru(page, user_slot=3)
        elif key in ("amazon", "sellerflex", "amazon_df"):
            ok, reason = _relogin_amazon_like(page, key)
        elif key == "firstcry":
            ok, reason = _relogin_firstcry(page)
        elif key == "flipkart":
            ok, reason = _relogin_flipkart(page)
        else:
            return False, f"unknown_portal:{key}"
    except Exception as exc:
        err_name = type(exc).__name__
        print(f"[auto_relogin] Auto-relogin error for {key}: {err_name}")
        cd_sec = TRANSIENT_COOLDOWN_SECONDS if _is_transient_relogin_error(f"{err_name} {exc}") else COOLDOWN_SECONDS
        _ATTEMPTED_PORTALS_UNTIL[key] = time.time() + cd_sec
        return False, f"exception:{err_name}"

    if ok:
        print(f"Auto-relogin succeeded for {key}.")
        _ATTEMPTED_PORTALS_UNTIL.pop(key, None)
        if cd_file.exists():
            try:
                cd_file.unlink()
            except Exception:
                pass
    else:
        print(f"[auto_relogin] Auto-relogin failed for {key}: {reason}")
        if reason != "missing_credentials":
            cd_sec = TRANSIENT_COOLDOWN_SECONDS if _is_transient_relogin_error(reason) else COOLDOWN_SECONDS
            until_ts = time.time() + cd_sec
            _ATTEMPTED_PORTALS_UNTIL[key] = until_ts
            try:
                cd_file.parent.mkdir(parents=True, exist_ok=True)
                cd_file.write_text(json.dumps({"until": until_ts, "reason": reason}), encoding="utf-8")
            except Exception:
                pass
            if reason in _ABORT_IMMEDIATE_REASONS:
                _emit_relogin_alert(key, reason)
    return ok, reason
