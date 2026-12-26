"""
notify_ntfy.py - Sends crisp mobile-first PNG summary cards via ntfy.sh (iOS & Android).

Env vars (or .env):
  NTFY_TOPIC   : Secret topic name subscribed in the ntfy phone app (e.g. ehk-ops-7x4m9p2q)
  NTFY_SERVER  : Optional custom server URL (default: https://ntfy.sh)
  NTFY_TOKEN   : Optional Bearer token if using private/authenticated ntfy server
"""

from __future__ import annotations

import html
import json
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

import requests

IST = timezone(timedelta(hours=5, minutes=30))
NTFY_CONFIG_OBJECT = "ntfy_config.json"

STATUS_PALETTE = {
    "success": {
        "accent": "#059669",
        "pill_bg": "#D1FAE5",
        "pill_fg": "#065F46",
        "pill_text": "COMPLETED",
        "tags": "white_check_mark,package",
    },
    "warning": {
        "accent": "#D97706",
        "pill_bg": "#FEF3C7",
        "pill_fg": "#92400E",
        "pill_text": "ATTENTION",
        "tags": "warning",
    },
    "error": {
        "accent": "#DC2626",
        "pill_bg": "#FEE2E2",
        "pill_fg": "#991B1B",
        "pill_text": "ACTION REQUIRED",
        "tags": "rotating_light",
    },
    "info": {
        "accent": "#2563EB",
        "pill_bg": "#DBEAFE",
        "pill_fg": "#1E40AF",
        "pill_text": "STATUS",
        "tags": "bar_chart",
    },
}


def _build_card_html(
    *,
    title: str,
    subtitle: str,
    status: str,
    metrics: Iterable[tuple[str, str]],
    rows: Iterable[tuple[str, str, str]],
    footer: str,
) -> str:
    pal = STATUS_PALETTE.get(status, STATUS_PALETTE["info"])
    metrics_list = list(metrics)[:4]
    rows_list = list(rows)[:8]
    timestamp_str = datetime.now(IST).strftime("%d %b • %I:%M %p IST")

    metrics_html = "".join(
        f"""
        <div class="metric">
          <div class="metric-label">{html.escape(k)}</div>
          <div class="metric-val">{html.escape(v)}</div>
        </div>
        """
        for k, v in metrics_list
    )

    rows_html = ""
    if rows_list:
        row_items = "".join(
            f"""
            <div class="row">
              <div class="row-left">
                <span class="row-title">{html.escape(lbl)}</span>
                {f'<span class="row-tag">{html.escape(tag)}</span>' if tag else ''}
              </div>
              <div class="row-right">{html.escape(val)}</div>
            </div>
            """
            for lbl, tag, val in rows_list
        )
        rows_html = f'<div class="rows">{row_items}</div>'

    footer_html = f'<div class="footer">{html.escape(footer)}</div>' if footer else ""

    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8" />
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    background: #F1F5F9;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "DejaVu Sans", sans-serif;
    padding: 8px;
    width: 860px;
    height: 360px;
    display: flex;
    align-items: stretch;
  }}
  .card {{
    background: #FFFFFF;
    border-radius: 14px;
    border: 1px solid #E2E8F0;
    border-top: 6px solid {pal['accent']};
    overflow: hidden;
    width: 100%;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
  }}
  .head {{
    padding: 12px 18px 8px;
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
    border-bottom: 1px solid #F1F5F9;
  }}
  .brand {{
    font-size: 10px;
    font-weight: 700;
    letter-spacing: 0.08em;
    color: #64748B;
    text-transform: uppercase;
    margin-bottom: 2px;
  }}
  .title {{
    font-size: 20px;
    font-weight: 800;
    color: #0F172A;
    line-height: 1.2;
  }}
  .sub {{
    font-size: 12px;
    color: #64748B;
    margin-top: 2px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    max-width: 660px;
  }}
  .pill {{
    background: {pal['pill_bg']};
    color: {pal['pill_fg']};
    font-size: 12px;
    font-weight: 800;
    padding: 5px 12px;
    border-radius: 999px;
    white-space: nowrap;
    flex-shrink: 0;
  }}
  .metrics {{
    display: grid;
    grid-template-columns: repeat({max(1, len(metrics_list))}, 1fr);
    gap: 10px;
    padding: 9px 18px;
    background: #F8FAFC;
    border-bottom: 1px solid #F1F5F9;
  }}
  .metric {{
    background: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 9px;
    padding: 7px 12px;
  }}
  .metric-label {{
    font-size: 11px;
    font-weight: 600;
    color: #64748B;
  }}
  .metric-val {{
    font-size: 20px;
    font-weight: 800;
    color: #0F172A;
    margin-top: 1px;
    font-variant-numeric: tabular-nums;
  }}
  .rows {{
    padding: 6px 18px;
    flex: 1;
    display: flex;
    flex-direction: column;
    justify-content: center;
    gap: 2px;
  }}
  .row {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 4px 0;
    border-bottom: 1px solid #F1F5F9;
    gap: 12px;
  }}
  .row:last-child {{ border-bottom: none; }}
  .row-left {{ display: flex; align-items: center; gap: 7px; min-width: 0; }}
  .row-title {{ font-size: 13px; font-weight: 700; color: #1E293B; white-space: nowrap; }}
  .row-tag {{
    font-size: 10.5px;
    font-weight: 600;
    color: #475569;
    background: #F1F5F9;
    padding: 1px 6px;
    border-radius: 5px;
    white-space: nowrap;
  }}
  .row-right {{
    font-size: 13px;
    font-weight: 700;
    color: #0F172A;
    text-align: right;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    max-width: 480px;
    font-variant-numeric: tabular-nums;
  }}
  .foot-bar {{
    padding: 7px 18px 9px;
    background: #F8FAFC;
    border-top: 1px solid #F1F5F9;
    display: flex;
    justify-content: space-between;
    align-items: center;
    font-size: 11px;
    color: #64748B;
  }}
  .footer {{ font-weight: 600; color: #334155; }}
</style>
</head>
<body>
  <div class="card" id="card">
    <div class="head">
      <div>
        <div class="brand">eHomeKart Ops Pulse</div>
        <div class="title">{html.escape(title)}</div>
        <div class="sub">{html.escape(subtitle)}</div>
      </div>
      <div class="pill">{pal['pill_text']}</div>
    </div>
    {f'<div class="metrics">{metrics_html}</div>' if metrics_list else ''}
    {rows_html}
    <div class="foot-bar">
      {footer_html or '<span>Automated Cloud Bot</span>'}
      <span>{html.escape(timestamp_str)}</span>
    </div>
  </div>
</body>
</html>"""


def _render_png_with_playwright(html_content: str, out_path: Path) -> bool:
    try:
        from playwright.sync_api import sync_playwright
        from amazon_session_store import launch_chromium

        with sync_playwright() as p:
            browser = launch_chromium(p, headless=True)
            page = browser.new_page(viewport={"width": 860, "height": 360}, device_scale_factor=2)
            page.set_content(html_content, wait_until="load")
            page.locator("body").screenshot(path=str(out_path))
            browser.close()
        return out_path.exists() and out_path.stat().st_size > 0
    except Exception as exc:
        print(f"Note: Playwright PNG render fallback triggered ({exc})")
        return False


def _render_png_with_pillow(
    *,
    title: str,
    subtitle: str,
    status: str,
    metrics: Iterable[tuple[str, str]],
    rows: Iterable[tuple[str, str, str]],
    footer: str,
    out_path: Path,
) -> bool:
    try:
        from PIL import Image, ImageDraw, ImageFont

        def _load_font(size: int, bold: bool = False):
            candidates = (
                [
                    "C:/Windows/Fonts/segoeuib.ttf" if bold else "C:/Windows/Fonts/segoeui.ttf",
                    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
                    if bold
                    else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                ]
            )
            for c in candidates:
                if Path(c).exists():
                    return ImageFont.truetype(c, size)
            return ImageFont.load_default()

        metrics_list = list(metrics)[:4]
        rows_list = list(rows)[:5]
        # Fixed ~2.39:1 wide landscape canvas so Android ntfy feed previews NEVER crop top/bottom
        width = 860
        height = 360
        img = Image.new("RGB", (width, height), "#F1F5F9")
        draw = ImageDraw.Draw(img)
        pal = STATUS_PALETTE.get(status, STATUS_PALETTE["info"])

        draw.rounded_rectangle([8, 8, width - 8, height - 8], radius=14, fill="#FFFFFF", outline="#E2E8F0", width=1)
        draw.rounded_rectangle([8, 8, width - 8, 16], radius=4, fill=pal["accent"])

        f_brand = _load_font(12, bold=True)
        f_title = _load_font(23, bold=True)
        f_sub = _load_font(14, bold=False)
        f_val = _load_font(22, bold=True)
        f_row = _load_font(15, bold=False)
        f_row_b = _load_font(15, bold=True)
        f_small = _load_font(13, bold=False)

        draw.text((28, 24), "EHOMEKART OPS PULSE", fill="#64748B", font=f_brand)
        draw.text((28, 42), title[:48], fill="#0F172A", font=f_title)
        draw.text((28, 72), subtitle[:78], fill="#475569", font=f_sub)

        pill_txt = pal["pill_text"]
        pill_w = max(78, len(pill_txt) * 10 + 26)
        draw.rounded_rectangle([width - 28 - pill_w, 34, width - 28, 68], radius=17, fill=pal["pill_bg"])
        draw.text((width - 28 - pill_w // 2, 51), pill_txt, fill=pal["pill_fg"], font=f_brand, anchor="mm")

        y = 100
        draw.line([(10, y), (width - 10, y)], fill="#F1F5F9", width=1)
        y += 10
        if metrics_list:
            col_w = (width - 56 - 12 * (len(metrics_list) - 1)) // len(metrics_list)
            for idx, (k, v) in enumerate(metrics_list):
                x0 = 28 + idx * (col_w + 12)
                draw.rounded_rectangle([x0, y, x0 + col_w, y + 66], radius=10, fill="#F8FAFC", outline="#E2E8F0")
                draw.text((x0 + 14, y + 10), k[:22], fill="#64748B", font=f_small)
                draw.text((x0 + 14, y + 32), str(v)[:20], fill="#0F172A", font=f_val)
            y += 78

        # Dynamically space rows to fit cleanly above footer bar (y=316)
        avail_h = max(32, 312 - y)
        n_rows = max(1, len(rows_list))
        row_step = min(38, max(24, avail_h // n_rows))
        row_y = y + max(0, (avail_h - row_step * len(rows_list)) // 2)
        for lbl, tag, val in rows_list:
            left = f"{lbl}  [{tag}]" if tag else lbl
            draw.text((28, row_y + 4), left[:48], fill="#1E293B", font=f_row)
            draw.text((width - 28, row_y + 4), str(val)[:54], fill="#0F172A", font=f_row_b, anchor="ra")
            if row_step >= 26:
                draw.line([(28, row_y + row_step - 2), (width - 28, row_y + row_step - 2)], fill="#F1F5F9", width=1)
            row_y += row_step

        draw.line([(10, 318), (width - 10, 318)], fill="#F1F5F9", width=1)
        foot_left = (footer or "Automated Cloud Bot")[:70]
        draw.text((28, 334), foot_left, fill="#334155", font=f_small, anchor="lm")
        from datetime import datetime, timedelta, timezone
        ts_str = datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%d %b %Y · %I:%M %p IST")
        draw.text((width - 28, 334), ts_str, fill="#64748B", font=f_small, anchor="rm")

        img.save(out_path, format="PNG")
        return True
    except Exception as exc:
        print(f"Warning: Pillow PNG render failed ({exc})")
        return False


def _load_ntfy_config(level: str = "routine") -> tuple[str, str, str]:
    """Load (topic, server, token) for level ('routine'|'alert'|'urgent').

    Priority: exact level-specific env var -> Supabase `ntfy_config.json` -> fallback `NTFY_TOPIC`.
    """
    base_topic = os.getenv("NTFY_TOPIC", "").strip()
    server = os.getenv("NTFY_SERVER", "https://ntfy.sh").strip().rstrip("/")
    token = os.getenv("NTFY_TOKEN", "").strip()
    lvl = (level or "routine").strip().lower()
    exact_env = ""
    if lvl == "urgent":
        exact_env = os.getenv("NTFY_TOPIC_URGENT", "").strip()
    elif lvl == "alert":
        exact_env = os.getenv("NTFY_TOPIC_ALERTS", "").strip()
    else:
        exact_env = base_topic
    if exact_env:
        return exact_env, server, token

    topic = ""
    supa_url = os.getenv("SUPABASE_URL", "").strip()
    supa_key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if supa_url and supa_key:
        try:
            from supabase import create_client

            client = create_client(supa_url, supa_key)
            raw = client.storage.from_("bot-sessions").download(NTFY_CONFIG_OBJECT)
            cfg = json.loads(raw.decode("utf-8"))
            if lvl == "urgent":
                topic = str(cfg.get("topic_urgent") or cfg.get("topic_alerts") or cfg.get("topic") or "").strip()
            elif lvl == "alert":
                topic = str(cfg.get("topic_alerts") or cfg.get("topic") or "").strip()
            else:
                topic = str(cfg.get("topic") or "").strip()
            if cfg.get("server"):
                server = str(cfg["server"]).strip().rstrip("/")
            if cfg.get("token"):
                token = str(cfg["token"]).strip()
        except Exception:
            pass
    if not topic:
        topic = os.getenv("NTFY_TOPIC_ALERTS", "").strip() if lvl == "urgent" else ""
    return (topic or base_topic), server, token


_NTFY_DEDUPE_CACHE: dict[str, float] = {}


_RE_CURRENCY = re.compile(r"(?:₹|Rs\.?|INR)\s*[\d,]+(?:\.\d{1,2})?", re.I)
_RE_PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{9}(?!\d)")
_RE_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def _scrub_ntfy_text(text: str, *, redact_currency: bool = True) -> str:
    """Strip emails & phones globally; strip currency amounts except on ads_sales/Ads budget cards."""
    s = str(text or "")
    s = _RE_EMAIL.sub("[redacted-email]", s)
    s = _RE_PHONE.sub("[redacted-phone]", s)
    if redact_currency:
        s = _RE_CURRENCY.sub("[redacted-amt]", s)
    return s


def send_ntfy_card(
    *,
    title: str,
    subtitle: str = "",
    status: str = "info",
    metrics: Iterable[tuple[str, str]] = (),
    rows: Iterable[tuple[str, str, str]] = (),
    footer: str = "",
    click_url: str = "",
    priority: str = "default",
    topic_override: str = "",
    level: str = "",
    actions: str = "",
    dedupe_key: str = "",
    dedupe_sec: int = 900,
) -> bool:
    """Render a summary card as PNG and push it cleanly to ntfy.sh with 3-tier priority routing."""
    import time

    if dedupe_key:
        now_ep = time.time()
        last_ep = _NTFY_DEDUPE_CACHE.get(dedupe_key, 0.0)
        if now_ep - last_ep < max(60, int(dedupe_sec or 900)):
            print(f"[ntfy] Suppressed duplicate alert for key={dedupe_key}")
            return True
        _NTFY_DEDUPE_CACHE[dedupe_key] = now_ep

    # Derive tier automatically if caller didn't pass `level` explicitly
    eff_level = (level or "").strip().lower()
    prio = (priority or "default").strip().lower()
    if not eff_level:
        if prio in ("max", "urgent", "5"):
            eff_level = "urgent"
        elif prio in ("high", "4") or status == "error":
            eff_level = "alert"
        else:
            eff_level = "routine"
    if eff_level == "urgent" and prio not in ("max", "urgent", "5"):
        prio = "max"
    elif eff_level == "alert" and prio == "default":
        prio = "high"
    elif eff_level in ("routine", "ops", "ads_sales") and prio in ("default", "3", "low", "2"):
        # Deliver non-critical ops/routine messages silently on ntfy (no sound/vibration).
        prio = "min"

    cfg_topic, server, token = _load_ntfy_config(eff_level)
    topic = (topic_override or cfg_topic).strip()
    if not topic:
        print("NTFY_TOPIC not configured; skipping ntfy alert.")
        return False

    pal = STATUS_PALETTE.get(status, STATUS_PALETTE["info"])
    tags = "rotating_light,alarm_clock,warning" if eff_level == "urgent" else pal["tags"]

    is_ads_sales = (
        eff_level == "ads_sales"
        or "ads_sales" in topic.lower()
        or str(title or "").lower().startswith(("ads bot", "midnight reset", "out-of-budget", "portfolio check"))
    )
    redact_cur = not is_ads_sales
    title = _scrub_ntfy_text(title, redact_currency=redact_cur)
    subtitle = _scrub_ntfy_text(subtitle, redact_currency=redact_cur)
    footer = _scrub_ntfy_text(footer, redact_currency=redact_cur)
    metrics_list = [(_scrub_ntfy_text(k, redact_currency=redact_cur), _scrub_ntfy_text(v, redact_currency=redact_cur)) for k, v in metrics]
    rows_list = [(_scrub_ntfy_text(a, redact_currency=redact_cur), _scrub_ntfy_text(b, redact_currency=redact_cur), _scrub_ntfy_text(c, redact_currency=redact_cur)) for a, b, c in rows]
    html_doc = _build_card_html(
        title=title,
        subtitle=subtitle,
        status=status,
        metrics=metrics_list,
        rows=rows_list,
        footer=footer,
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        png_path = Path(tmpdir) / "ehomekart_ops_card.png"
        # Render via Pillow (~30ms) so notifications never launch nested sync_playwright() inside active scrapers
        ok_png = _render_png_with_pillow(
            title=title,
            subtitle=subtitle,
            status=status,
            metrics=metrics_list,
            rows=rows_list,
            footer=footer,
            out_path=png_path,
        )

        headers = {
            "Title": title.encode("ascii", "ignore").decode("ascii") or "eHomeKart Alert",
            "Priority": prio,
            "Tags": tags,
        }
        if actions:
            headers["Actions"] = actions
        if click_url:
            headers["Click"] = click_url
        if token:
            headers["Authorization"] = f"Bearer {token}"

        url = f"{server}/{topic}"
        try:
            if ok_png and png_path.exists():
                headers["Filename"] = "summary.png"
                resp = requests.put(url, data=png_path.read_bytes(), headers=headers, timeout=20)
            else:
                # Minimal single-line fallback if both image renderers failed
                resp = requests.post(url, data=subtitle.encode("utf-8"), headers=headers, timeout=15)

            if resp.ok:
                print(f"Sent ntfy PNG notification to topic '{topic}' (status={resp.status_code}).")
                return True
            print(f"Warning: ntfy push returned HTTP {resp.status_code}: {resp.text[:200]}")
            return False
        except Exception as exc:
            print(f"Warning: could not send ntfy notification: {exc}")
            return False
