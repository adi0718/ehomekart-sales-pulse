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
    padding: 16px;
    width: 600px;
  }}
  .card {{
    background: #FFFFFF;
    border-radius: 16px;
    border: 1px solid #E2E8F0;
    border-top: 6px solid {pal['accent']};
    overflow: hidden;
    box-shadow: 0 4px 12px rgba(15, 23, 42, 0.06);
  }}
  .head {{
    padding: 18px 20px 14px;
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 12px;
    border-bottom: 1px solid #F1F5F9;
  }}
  .brand {{
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.08em;
    color: #64748B;
    text-transform: uppercase;
    margin-bottom: 4px;
  }}
  .title {{
    font-size: 20px;
    font-weight: 800;
    color: #0F172A;
    line-height: 1.25;
  }}
  .sub {{
    font-size: 12px;
    color: #64748B;
    margin-top: 4px;
  }}
  .pill {{
    background: {pal['pill_bg']};
    color: {pal['pill_fg']};
    font-size: 11px;
    font-weight: 800;
    padding: 5px 10px;
    border-radius: 999px;
    white-space: nowrap;
  }}
  .metrics {{
    display: grid;
    grid-template-columns: repeat({max(1, len(metrics_list))}, 1fr);
    gap: 10px;
    padding: 14px 20px;
    background: #F8FAFC;
    border-bottom: 1px solid #F1F5F9;
  }}
  .metric {{
    background: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 10px;
    padding: 10px 12px;
  }}
  .metric-label {{
    font-size: 11px;
    font-weight: 600;
    color: #64748B;
  }}
  .metric-val {{
    font-size: 18px;
    font-weight: 800;
    color: #0F172A;
    margin-top: 2px;
    font-variant-numeric: tabular-nums;
  }}
  .rows {{
    padding: 10px 20px;
  }}
  .row {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 8px 0;
    border-bottom: 1px solid #F1F5F9;
    gap: 10px;
  }}
  .row:last-child {{ border-bottom: none; }}
  .row-left {{ display: flex; align-items: center; gap: 8px; min-width: 0; }}
  .row-title {{ font-size: 13px; font-weight: 700; color: #1E293B; }}
  .row-tag {{
    font-size: 11px;
    font-weight: 600;
    color: #475569;
    background: #F1F5F9;
    padding: 2px 7px;
    border-radius: 6px;
  }}
  .row-right {{
    font-size: 13px;
    font-weight: 700;
    color: #0F172A;
    white-space: nowrap;
    font-variant-numeric: tabular-nums;
  }}
  .foot-bar {{
    padding: 10px 20px 14px;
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
            page = browser.new_page(viewport={"width": 640, "height": 800}, device_scale_factor=2)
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
        rows_list = list(rows)[:8]
        width = 760
        height = 175 + (95 if metrics_list else 0) + max(1, len(rows_list)) * 42 + 60
        img = Image.new("RGB", (width, height), "#FFFFFF")
        draw = ImageDraw.Draw(img)
        pal = STATUS_PALETTE.get(status, STATUS_PALETTE["info"])

        draw.rectangle([0, 0, width, 12], fill=pal["accent"])
        f_title = _load_font(26, bold=True)
        f_sub = _load_font(16, bold=False)
        f_bold = _load_font(18, bold=True)
        f_small = _load_font(14, bold=False)

        draw.text((28, 30), "EHOMEKART OPS PULSE", fill="#64748B", font=f_small)
        draw.text((28, 54), title, fill="#0F172A", font=f_title)
        draw.text((28, 90), subtitle, fill="#475569", font=f_sub)

        y = 136
        if metrics_list:
            col_w = (width - 56 - 12 * (len(metrics_list) - 1)) // len(metrics_list)
            for idx, (k, v) in enumerate(metrics_list):
                x0 = 28 + idx * (col_w + 12)
                draw.rounded_rectangle([x0, y, x0 + col_w, y + 76], radius=10, fill="#F8FAFC", outline="#E2E8F0")
                draw.text((x0 + 14, y + 12), k, fill="#64748B", font=f_small)
                draw.text((x0 + 14, y + 36), v, fill="#0F172A", font=f_bold)
            y += 98

        for lbl, tag, val in rows_list:
            left = f"{lbl}  [{tag}]" if tag else lbl
            draw.text((28, y), left[:52], fill="#1E293B", font=f_sub)
            draw.text((width - 200, y), val[:22], fill="#0F172A", font=f_bold)
            draw.line([(28, y + 32), (width - 28, y + 32)], fill="#F1F5F9", width=1)
            y += 42

        if footer:
            draw.text((28, height - 36), footer[:85], fill="#475569", font=f_small)

        img.save(out_path, format="PNG")
        return True
    except Exception as exc:
        print(f"Warning: Pillow PNG render failed ({exc})")
        return False


def _load_ntfy_config(level: str = "routine") -> tuple[str, str, str]:
    """Load (topic, server, token) for level ('routine'|'alert'|'urgent') with safe fallback to NTFY_TOPIC."""
    base_topic = os.getenv("NTFY_TOPIC", "").strip()
    server = os.getenv("NTFY_SERVER", "https://ntfy.sh").strip().rstrip("/")
    token = os.getenv("NTFY_TOKEN", "").strip()
    lvl = (level or "routine").strip().lower()
    if lvl == "urgent":
        topic = os.getenv("NTFY_TOPIC_URGENT", "").strip() or os.getenv("NTFY_TOPIC_ALERTS", "").strip() or base_topic
    elif lvl == "alert":
        topic = os.getenv("NTFY_TOPIC_ALERTS", "").strip() or base_topic
    else:
        topic = base_topic
    if topic:
        return topic, server, token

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
    return topic, server, token


_NTFY_DEDUPE_CACHE: dict[str, float] = {}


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

    cfg_topic, server, token = _load_ntfy_config(eff_level)
    topic = (topic_override or cfg_topic).strip()
    if not topic:
        print("NTFY_TOPIC not configured; skipping ntfy alert.")
        return False

    pal = STATUS_PALETTE.get(status, STATUS_PALETTE["info"])
    tags = "rotating_light,alarm_clock,warning" if eff_level == "urgent" else pal["tags"]

    metrics_list = list(metrics)
    rows_list = list(rows)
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
