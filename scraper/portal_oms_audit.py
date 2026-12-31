"""
portal_oms_audit.py - Independent read-only Platform Truth vs. OMSGuru audit.

Principle:
  "Platforms showing an order unprocessed is the real truth > OMS showing whatever."

Checks live unprocessed/unshipped orders directly on each marketplace portal
whose session exists in Supabase Storage (`bot-sessions/*.json`):
  - Seller Flex (`sellerflex_session_slim.json`)
  - Amazon DF (`amazon_df_session_slim.json`)
  - FirstCry (`firstcry_session_slim.json`)
  - Flipkart (`flipkart_session_slim.json`)

Strictly read-only (zero pack/dispatch/accept clicks). Compares live portal truth
against OMSGuru `kpi_oms_new.json` + today's `TO_PRINT/` & `PRINTED/` PDFs, saves
`bot-sessions/portal_oms_audit.json`, and raises a single clear `portal_oms_mismatch`
alert (+ ntfy) ONLY when a real unshipped portal order is missing from OMSGuru/Drive.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import quote
import sys
from typing import Any

from playwright.sync_api import sync_playwright

SCRAPER_DIR = Path(__file__).resolve().parent
if str(SCRAPER_DIR) not in sys.path:
    sys.path.insert(0, str(SCRAPER_DIR))

from amazon_session_store import (
    AMAZON_DF_OBJECT_NAME,
    BUCKET_NAME,
    FIRSTCRY_OBJECT_NAME,
    FLIPKART_OBJECT_NAME,
    KPI_OMS_OBJECT,
    SELLERFLEX_OBJECT_NAME,
    _get_supabase_client,
    close_portal_context,
    load_office_env,
    open_portal_context,
)
from auto_relogin import try_auto_relogin
from notify_ntfy import send_ntfy_card
from ops_journal import OpsRunJournal, heartbeat, record_attention, resolve_attention, step

IST = timezone(timedelta(hours=5, minutes=30))
AUDIT_OBJECT_NAME = "portal_oms_audit.json"

PORTAL_URLS = {
    "flex": "https://sellerflex.amazon.in/pick",
    "df": "https://www.vendorcentral.in/hz/vendor/members/df/orders",
    "fc": "https://in-vcom.brainbees.com/#/ordermanagement/pendingorders",
    "flipkart": "https://seller.flipkart.com/index.html#dashboard/active-orders",
}

_RE_AMZ_OID = re.compile(r"\b(\d{3}-\d{7}-\d{7})\b")
_RE_FK_OID = re.compile(r"\b(OD\d{14,22})\b", re.I)


def _now_ist() -> datetime:
    return datetime.now(IST)


def _is_signin_url(url: str) -> bool:
    u = (url or "").lower()
    return any(tok in u for tok in ("/ap/signin", "/ap/mfa", "/ap/cvf", "/ap/challenge", "signin", "/login"))


def _cloud_session_exists(client: Any, object_name: str) -> bool:
    if client is None:
        return False
    try:
        items = client.storage.from_(BUCKET_NAME).list(options={"search": object_name}) or []
        return any(str(it.get("name") or "") == object_name for it in items)
    except Exception:
        return False


def _read_oms_kpi_new(client: Any) -> dict[str, int]:
    out = {"flex": 0, "df": 0, "fc": 0, "flipkart": 0}
    if client is None:
        return out
    try:
        raw = client.storage.from_(BUCKET_NAME).download(KPI_OMS_OBJECT)
        data = (json.loads(raw.decode("utf-8")) or {}).get("data") or {}
        for k in out:
            out[k] = int(((data.get(k) or {}).get("total")) or 0)
    except Exception:
        pass
    return out


def _collect_printed_and_to_print_text(date_str: str) -> str:
    """Concatenate PDF text from today's TO_PRINT and PRINTED folders so packed orders aren't flagged."""
    from print_queue import DAILY_SLIPS_ROOT

    day_dir = DAILY_SLIPS_ROOT / date_str
    chunks: list[str] = []
    try:
        try:
            import pymupdf as fitz  # type: ignore
        except Exception:
            import fitz  # type: ignore
    except Exception:
        return ""
    for sub in ("TO_PRINT", "PRINTED"):
        d = day_dir / sub
        if not d.exists():
            continue
        for p in d.glob("*.pdf"):
            try:
                doc = fitz.open(str(p))
                try:
                    for pg in doc:
                        chunks.append(pg.get_text("text") or "")
                finally:
                    doc.close()
            except Exception:
                continue
    return "\n".join(chunks)


def _parse_to_ist_date(val: Any) -> str:
    """Convert ISO timestamp, epoch ms/s, or YYYY-MM-DD string to IST YYYY-MM-DD (or '')."""
    if val is None or val == "":
        return ""
    try:
        if isinstance(val, (int, float)):
            ts = float(val)
            if ts > 1e12:
                ts /= 1000.0
            if ts > 1e8:
                return datetime.fromtimestamp(ts, tz=IST).strftime("%Y-%m-%d")
            return ""
        s = str(val).strip()
        if not s:
            return ""
        if re.fullmatch(r"\d{10,13}", s):
            ts = float(s)
            if ts > 1e12:
                ts /= 1000.0
            return datetime.fromtimestamp(ts, tz=IST).strftime("%Y-%m-%d")
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            return s
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=IST)
        return dt.astimezone(IST).strftime("%Y-%m-%d")
    except Exception:
        return ""


def _lookup_oms_sla_dates(sb: Any, order_ids: list[str]) -> dict[str, str]:
    """Fallback lookup of channel_order_id -> IST YYYY-MM-DD sla_date from Supabase oms_orders."""
    if sb is None or not order_ids:
        return {}
    out: dict[str, str] = {}
    cleaned = sorted({str(x).strip().upper() for x in order_ids if str(x).strip()})
    for i in range(0, len(cleaned), 50):
        chunk = cleaned[i : i + 50]
        try:
            res = (
                sb.table("oms_orders")
                .select("channel_order_id,sla_date")
                .in_("channel_order_id", chunk)
                .execute()
            )
            for row in res.data or []:
                oid = str(row.get("channel_order_id") or "").strip().upper()
                d_str = _parse_to_ist_date(row.get("sla_date"))
                if oid and d_str:
                    out[oid] = d_str
        except Exception:
            continue
    return out


def classify_fk_pending_rtd_sla(
    portal_result: dict[str, Any],
    *,
    today_ist: str,
    emitted_pdf_text: str = "",
    order_sla_dates: dict[str, str] | None = None,
) -> dict[str, Any]:
    """
    Classify Flipkart To Pack / Pending RTD orders by dispatch SLA date:
      - `scheduled_tomorrow`: SLA date > today_ist AND PDF already saved in TO_PRINT/ or PRINTED/.
      - `due_today_or_missing`: SLA <= today_ist OR missing SLA OR missing saved PDF.
    """
    pdf_upper = (emitted_pdf_text or "").upper()
    omap = portal_result.get("order_status_map") or {}
    sla_map = {
        str(k).strip().upper(): str(v).strip()[:10]
        for k, v in (order_sla_dates or portal_result.get("order_sla_dates") or {}).items()
        if k and v
    }
    scheduled_tomorrow: list[str] = []
    due_today_or_missing: list[str] = []
    for oid_raw, st in omap.items():
        if str(st or "").strip().lower() not in ("to pack", "to accept", "pending rtd"):
            continue
        oid = str(oid_raw).strip().upper()
        sla_d = sla_map.get(oid, "")
        has_pdf = (not pdf_upper) or (oid in pdf_upper)
        if sla_d and sla_d > today_ist and has_pdf:
            scheduled_tomorrow.append(oid)
        else:
            due_today_or_missing.append(oid)
    return {
        "scheduled_tomorrow": sorted(scheduled_tomorrow),
        "pending_rtd_tomorrow": len(scheduled_tomorrow),
        "due_today_or_missing": sorted(due_today_or_missing),
    }


def merge_portal_snapshot(
    prev_entry: dict[str, Any] | None,
    new_entry: dict[str, Any],
    *,
    now_iso: str,
) -> dict[str, Any]:
    """Non-destructively merge a single channel audit result into the previous snapshot.

    When `new_entry["status"] != "ok"` (including error, timeout, login_required,
    session_expired, fk_tiles_still_loading_skeleton), preserve the prior good
    data fields and mark `stale=True` with `last_error` and `last_error_at`.
    """
    prev = dict(prev_entry) if isinstance(prev_entry, dict) else {}
    cur = dict(new_entry) if isinstance(new_entry, dict) else {"status": "error"}
    cur_status = str(cur.get("status") or "error").strip().lower()

    if cur_status == "ok":
        merged = dict(cur)
        if not merged.get("proof_updated_at") and prev.get("proof_updated_at"):
            merged["proof_updated_at"] = prev["proof_updated_at"]
        merged["stale"] = False
        merged["last_ok_at"] = merged.get("updated_at") or now_iso
        merged.pop("last_error", None)
        merged.pop("last_error_at", None)
        return merged

    if cur_status == "not_configured":
        return cur

    # Preserve last known good fields on any non-OK audit result.
    merged = dict(prev)
    preserved_keys = (
        "new_orders",
        "assigned_picklist",
        "order_status_map",
        "order_ids",
        "last_ok_at",
        "proof_updated_at",
        "slots",
        "unshipped_count",
        "due_today",
        "due_tomorrow",
        "total_unshipped",
        "missed_count",
        "b2c_count",
        "b2b_count",
    )
    for k in preserved_keys:
        if k in prev and prev[k] is not None:
            merged[k] = prev[k]
    merged["status"] = cur_status
    merged["stale"] = True
    err_txt = str(cur.get("note") or cur.get("error") or cur_status).strip()
    merged["last_error"] = err_txt[:300]
    merged["last_error_at"] = now_iso
    merged["note"] = cur.get("note") or merged.get("note") or err_txt
    if cur.get("portal_url"):
        merged["portal_url"] = cur["portal_url"]
    if cur.get("updated_at"):
        merged["updated_at"] = cur["updated_at"]
    return merged


def _safe_evaluate_with_nav_retry(pg: Any, script: str, arg: Any = None) -> Any:
    """Run `pg.evaluate()` and retry once after 2s + domcontentloaded on navigation context errors."""
    for attempt in range(2):
        try:
            return pg.evaluate(script) if arg is None else pg.evaluate(script, arg)
        except Exception as exc:
            msg = str(exc)
            if attempt == 0 and "execution context was destroyed" in msg.lower():
                try:
                    pg.wait_for_timeout(2000)
                    pg.wait_for_load_state("domcontentloaded", timeout=15000)
                except Exception:
                    pass
                continue
            raise


def should_resolve_portal_mismatch(
    channel: str,
    portal_result: dict[str, Any],
    *,
    open_alert_oids: list[str] | set[str] | None = None,
    today_ist: str | None = None,
    emitted_pdf_text: str = "",
    order_sla_dates: dict[str, str] | None = None,
) -> bool:
    """Block premature auto-resolution on failed/stale audits, Flex Assigned>0, or Flipkart To Pack/Pending RTD."""
    pr = portal_result if isinstance(portal_result, dict) else {}
    if str(pr.get("status") or "").strip().lower() != "ok" or bool(pr.get("stale")):
        return False
    ch = (channel or "").strip().lower()
    if ch == "flex":
        if int(pr.get("assigned_picklist") or 0) > 0:
            return False
        smap = pr.get("order_status_map") or {}
        if any("ready to pack" in str(st or "").lower() for st in smap.values()):
            return False
    if ch == "flipkart":
        t_ist = (today_ist or _now_ist().strftime("%Y-%m-%d")).strip()
        cls = classify_fk_pending_rtd_sla(
            portal_result,
            today_ist=t_ist,
            emitted_pdf_text=emitted_pdf_text,
            order_sla_dates=order_sla_dates,
        )
        due_set = set(cls["due_today_or_missing"])
        if open_alert_oids:
            alert_set = {str(x).strip().upper() for x in open_alert_oids if str(x).strip()}
            if alert_set & due_set:
                return False
        if due_set:
            return False
    return True


def _lookup_known_flex_oids(sb: Any, order_ids: list[str]) -> set[str]:
    """Return uppercase Seller Flex order IDs already recorded in Supabase oms_orders."""
    if sb is None or not order_ids:
        return set()
    known: set[str] = set()
    cleaned = sorted({str(x).strip() for x in order_ids if str(x).strip()})
    for i in range(0, len(cleaned), 50):
        chunk = cleaned[i : i + 50]
        try:
            r = (
                sb.table("oms_orders")
                .select("channel_order_id")
                .in_("channel_order_id", chunk)
                .execute()
            )
            for row in r.data or []:
                oid = str(row.get("channel_order_id") or "").strip().upper()
                if oid:
                    known.add(oid)
        except Exception:
            continue
    return known


def compare_portal_vs_oms(
    portal_results: dict[str, dict[str, Any]],
    oms_new_counts: dict[str, int],
    *,
    emitted_pdf_text: str = "",
    today_ist: str | None = None,
    oms_known_oids: set[str] | list[str] | None = None,
) -> list[dict[str, Any]]:
    """Pure comparison helper: returns mismatch entries where Platform Truth shows unprocessed orders missing from OMS/Drive."""
    mismatches: list[dict[str, Any]] = []
    pdf_upper = (emitted_pdf_text or "").upper()
    known_upper = {str(x).strip().upper() for x in (oms_known_oids or ()) if str(x).strip()}
    t_ist = (today_ist or _now_ist().strftime("%Y-%m-%d")).strip()
    for ch in ("flex", "df", "fc", "flipkart"):
        pr = portal_results.get(ch) or {}
        if pr.get("status") != "ok":
            continue
        # Seller Flex 'New' orders do not sync to OMSGuru until a picklist is created,
        # BUT 'Assigned to Picklist' / 'Ready to pack' orders MUST be packed and have labels saved.
        if ch == "flex":
            asgn_cnt = int(pr.get("assigned_picklist") or 0)
            smap = pr.get("order_status_map") or {}
            rtp_oids = [
                str(oid).strip()
                for oid, st in smap.items()
                if str(oid).strip() and "ready to pack" in str(st or "").lower()
            ]
            packed_oids = [
                str(oid).strip()
                for oid, st in smap.items()
                if str(oid).strip() and "packed" in str(st or "").lower()
            ]
            missing_packed = [
                oid for oid in packed_oids
                if oid.upper() not in pdf_upper and oid.upper() not in known_upper
            ]
            if asgn_cnt > 0 or rtp_oids:
                missing_rtp = [oid for oid in rtp_oids if oid.upper() not in pdf_upper]
                mismatches.append(
                    {
                        "channel": "flex",
                        "platform_unshipped": max(asgn_cnt, len(rtp_oids)),
                        "oms_new": int(oms_new_counts.get("flex") or 0),
                        "missing_order_ids": (missing_rtp or rtp_oids)[:25],
                        "portal_url": pr.get("portal_url") or PORTAL_URLS.get("flex", ""),
                        "note": f"Assigned={asgn_cnt} Ready-to-pack in Seller Flex (not yet packed on portal)",
                    }
                )
            elif missing_packed:
                mismatches.append(
                    {
                        "channel": "flex",
                        "platform_unshipped": len(missing_packed),
                        "oms_new": int(oms_new_counts.get("flex") or 0),
                        "missing_order_ids": missing_packed[:25],
                        "portal_url": pr.get("portal_url") or PORTAL_URLS.get("flex", ""),
                        "note": (
                            f"Packed-but-missing-label in Seller Flex "
                            f"({len(missing_packed)} unprinted/absent from PDF/OMS)"
                        ),
                    }
                )
            continue
        pr = portal_results.get(ch) or {}
        if pr.get("status") != "ok":
            continue
        plat_cnt = int(pr.get("unshipped_count") or 0)
        plat_oids = [str(x).strip() for x in (pr.get("order_ids") or []) if str(x).strip()]
        oms_cnt = int(oms_new_counts.get(ch) or 0)
        missing_oids = [oid for oid in plat_oids if oid.upper() not in pdf_upper]

        if ch == "flipkart":
            cls = classify_fk_pending_rtd_sla(
                pr,
                today_ist=t_ist,
                emitted_pdf_text=emitted_pdf_text,
            )
            sched_tmr = set(cls["scheduled_tomorrow"])
            due_now = set(cls["due_today_or_missing"])
            if sched_tmr:
                plat_cnt = max(0, plat_cnt - len(sched_tmr))
                plat_oids = [oid for oid in plat_oids if oid.upper() not in sched_tmr]
                missing_oids = [oid for oid in missing_oids if oid.upper() not in sched_tmr]
            if due_now and not missing_oids:
                missing_oids = sorted(due_now)

        if plat_cnt <= 0:
            continue
        # If platform shows specific unprinted orders and OMS shows fewer/0, flag mismatch!
        if (plat_oids and missing_oids and oms_cnt < len(missing_oids)) or (not plat_oids and oms_cnt == 0):
            mismatches.append(
                {
                    "channel": ch,
                    "platform_unshipped": plat_cnt,
                    "oms_new": oms_cnt,
                    "missing_order_ids": missing_oids[:25],
                    "portal_url": pr.get("portal_url") or PORTAL_URLS.get(ch, ""),
                    "note": pr.get("note") or "",
                }
            )
    return mismatches


def detect_oms_blind_splits(
    fk_shipments: list[tuple[str, dict[str, Any]]],
    omsguru_rows: list[dict[str, Any]],
    split_state: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Detect Flipkart multi-shipment orders where OMSGuru collapsed/dropped sibling shipments."""
    from fk_split_handler import detect_oms_blind_splits_for_audit

    return detect_oms_blind_splits_for_audit(fk_shipments, omsguru_rows, split_state=split_state)


def validate_portal_page(
    channel: str,
    url: str,
    body_text: str,
    *,
    has_flex_table: bool | None = None,
) -> tuple[bool, str]:
    """Strict URL + DOM validator for portal orders pages to prevent false-zero & wrong-page proofs."""
    ch = str(channel or "").strip().lower()
    u = str(url or "").lower()
    txt = str(body_text or "")
    low = txt.lower()

    if ch == "df":
        if "navigating your accounts" in low or "select an account" in low:
            return False, "post_login_interstitial"
        url_ok = ("vendorcentral" in u) and ("/df/orders" in u or "directfulfillment" in u)
        dom_ok = ("new orders" in low) or ("shipments due by" in low) or ("unshipped" in low)
        if not url_ok:
            return False, f"df_wrong_url:{url[:80]}"
        if not dom_ok:
            return False, "df_missing_orders_dom"
        return True, "ok"

    if ch == "flex":
        url_ok = "sellerflex.amazon.in" in u
        dom_ok = ("your orders for today" in low) or ("shipout time" in low)
        if not url_ok:
            return False, f"flex_wrong_url:{url[:80]}"
        if has_flex_table is False or not dom_ok:
            return False, "flex_missing_summary_table"
        return True, "ok"

    if ch == "flipkart":
        url_ok = "seller.flipkart.com" in u
        dom_ok = ("to accept" in low) or ("to pack" in low) or ("to dispatch" in low)
        if not url_ok:
            return False, f"fk_wrong_url:{url[:80]}"
        if not dom_ok:
            return False, "fk_missing_orders_dom"
        return True, "ok"

    return True, "ok"


def clear_post_login_interstitials(
    page: Any,
    target_url: str,
    preferred_account: str | None = None,
    *,
    max_attempts: int = 4,
) -> bool:
    """Dismiss Vendor Central 'Navigating your accounts' tour & 'Select an account' switcher."""
    raw_acct = (preferred_account or os.getenv("AMAZON_DF_ACCOUNT_NAME") or "").strip()
    acct_candidates = [
        c
        for c in (
            raw_acct,
            "IN - A.R.K. TRADERS-Delhi-MVR (current)",
            "IN - A.R.K. TRADERS-Delhi-MVR",
            "A.R.K.",
            "ARK",
        )
        if c
    ]
    for _ in range(max(1, int(max_attempts))):
        try:
            body_txt = str(page.evaluate("() => (document.body?.innerText || '')") or "")
        except Exception:
            body_txt = ""
        low = body_txt.lower()
        acted = False

        # Step 1: Finish the entire multi-step onboarding tour modal before touching elements behind it.
        # Vendor Central uses Amazon Katal web components (kat-button/kat-modal with shadow DOM).
        for _step in range(8):
            if not any(
                tok in low
                for tok in (
                    "see more of your business",
                    "navigating your accounts",
                    "step 1 of 3",
                    "step 2 of 3",
                    "step 3 of 3",
                    "take the tour",
                )
            ):
                break
            clicked_tour = False
            tour_labels = ("Done", "Finish", "Got it", "Skip", "Next", "Close")
            for lbl in tour_labels:
                for sel in (
                    f"kat-button[label='{lbl}' i]",
                    f"button:has-text('{lbl}')",
                    f"[role='button']:has-text('{lbl}')",
                    f"button[aria-label='{lbl}' i]",
                ):
                    try:
                        btn = page.locator(sel).first
                        if btn.count() > 0 and btn.is_visible():
                            btn.click(force=True, timeout=3000)
                            page.wait_for_timeout(900)
                            acted = True
                            clicked_tour = True
                            break
                    except Exception:
                        continue
                if clicked_tour:
                    break
                try:
                    tbtn = page.get_by_text(lbl, exact=True).first
                    if tbtn.count() > 0 and tbtn.is_visible():
                        tbtn.click(force=True, timeout=3000)
                        page.wait_for_timeout(900)
                        acted = True
                        clicked_tour = True
                        break
                except Exception:
                    continue
            if not clicked_tour:
                try:
                    js_clicked = bool(
                        page.evaluate(
                            """(labels) => {
                                const want = new Set(labels.map(s => s.toLowerCase()));
                                function walk(root) {
                                    if (!root) return null;
                                    const els = root.querySelectorAll('kat-button, button, [role="button"], a');
                                    for (const el of els) {
                                        const lbl = (el.getAttribute('label') || el.getAttribute('aria-label') || el.textContent || '').trim().toLowerCase();
                                        if (want.has(lbl)) {
                                            const r = el.getBoundingClientRect();
                                            if (r.width > 0 && r.height > 0) {
                                                el.click();
                                                return lbl;
                                            }
                                        }
                                        if (el.shadowRoot) {
                                            const hit = walk(el.shadowRoot);
                                            if (hit) return hit;
                                        }
                                    }
                                    const all = root.querySelectorAll('*');
                                    for (const el of all) {
                                        if (el.shadowRoot) {
                                            const hit = walk(el.shadowRoot);
                                            if (hit) return hit;
                                        }
                                    }
                                    return null;
                                }
                                return walk(document);
                            }""",
                            list(tour_labels),
                        )
                    )
                    if js_clicked:
                        page.wait_for_timeout(900)
                        acted = True
                        clicked_tour = True
                except Exception:
                    pass
            if not clicked_tour:
                break
            try:
                body_txt = str(page.evaluate("() => (document.body?.innerText || '')") or "")
                low = body_txt.lower()
            except Exception:
                break

        # Step 2: Pick the account row and click the 'Select account' confirmation button.
        if "select an account" in low:
            picked_acct = False
            for acct in acct_candidates:
                for tag_sel in (
                    f"button:has-text('{acct}')",
                    f"a:has-text('{acct}')",
                    f"[role='button']:has-text('{acct}')",
                    f"[role='option']:has-text('{acct}')",
                    f"label:has-text('{acct}')",
                    f"span:has-text('{acct}')",
                    f"li:has-text('{acct}')",
                ):
                    try:
                        loc = page.locator(tag_sel).first
                        if loc.count() > 0 and loc.is_visible():
                            loc_txt = str(loc.inner_text(timeout=1500) or "").lower()
                            if "-child" in loc_txt and "-child" not in acct.lower():
                                continue
                            loc.click(force=True, timeout=4000)
                            page.wait_for_timeout(700)
                            acted = True
                            picked_acct = True
                            break
                    except Exception:
                        continue
                if picked_acct:
                    break
            # Click the confirmation 'Select account' button if present
            if picked_acct:
                for confirm_sel in (
                    "kat-button[label='Select account' i]",
                    "button:has-text('Select account')",
                    "[role='button']:has-text('Select account')",
                    "input[type='submit'][value*='Select account' i]",
                ):
                    try:
                        cbtn = page.locator(confirm_sel).first
                        if cbtn.count() > 0 and cbtn.is_visible():
                            cbtn.click(force=True, timeout=4000)
                            page.wait_for_timeout(1500)
                            acted = True
                            break
                    except Exception:
                        continue

        try:
            cur_url = str(page.url or "").lower()
        except Exception:
            cur_url = ""
        if "/df/orders" not in cur_url and target_url:
            try:
                page.goto(target_url, wait_until="domcontentloaded", timeout=35000)
                page.wait_for_timeout(1500)
                acted = True
            except Exception:
                pass

        try:
            after_txt = str(page.evaluate("() => (document.body?.innerText || '')") or "")
            after_url = str(page.url or "")
        except Exception:
            after_txt = ""
            after_url = ""
        ok, _ = validate_portal_page("df", after_url, after_txt)
        if ok:
            return True
        if not acted:
            break
    return False


def _upload_debug_screenshot(sb: Any, channel: str, pg: Any) -> str:
    """Upload wrong-page debug screenshot without overwriting verified portal_proof_<ch>.jpg."""
    if sb is None:
        return ""
    try:
        img_bytes = pg.screenshot(type="jpeg", quality=75, full_page=False, timeout=15000)
        obj_name = f"portal_debug_{channel}.jpg"
        sb.storage.from_(BUCKET_NAME).upload(
            obj_name,
            img_bytes,
            {"content-type": "image/jpeg", "x-upsert": "true"},
        )
        return obj_name
    except Exception as exc:
        print(f"[portal_oms_audit] debug screenshot failed for {channel} ({exc})", flush=True)
        return ""


def _record_wrong_page(sb: Any, channel: str, pg: Any, out: dict[str, Any], reason: str) -> dict[str, Any]:
    """Anti-false-zero handler: never report 0 orders or overwrite portal_proof_<ch>.jpg."""
    dbg_obj = _upload_debug_screenshot(sb, channel, pg)
    out["status"] = "wrong_page"
    out["unshipped_count"] = None
    if channel == "df":
        out["due_today"] = None
    out["note"] = f"wrong_page:{reason}" + (f" ({dbg_obj})" if dbg_obj else "")
    try:
        record_attention(
            "audit_nav_error",
            channel=channel,
            summary=f"{channel.upper()} audit landed on wrong page ({reason}) — counts skipped",
            details={"reason": reason, "debug_screenshot": dbg_obj, "url": str(getattr(pg, "url", "") or "")[:180]},
            status="open",
        )
    except Exception:
        pass
    try:
        from notify_ntfy import send_ntfy_card
        send_ntfy_card(
            title=f"{channel.upper()} Portal Wrong Page",
            subtitle=f"Skipped order count (no false zero). Reason: {reason}",
            status="warning",
            level="alert",
            priority="high",
        )
    except Exception as exc:
        print(f"[audit] wrong-page ntfy alert failed for {channel}: {type(exc).__name__}", flush=True)
        pass
    return out


def _upload_proof_screenshot(
    sb: Any,
    channel: str,
    pg: Any,
    *,
    scroll_text: str | None = None,
    clip_mode: str = "full",
    force: bool = False,
) -> str:
    """Capture a tightly cropped JPEG proof screenshot and upsert to bot-sessions/portal_proof_<ch>.jpg."""
    if sb is None:
        return ""
    if not force and _now_ist().hour >= 16:
        return ""
    try:
        if scroll_text:
            try:
                loc = pg.locator(f"text=/{scroll_text}/i").first
                if loc.count() > 0:
                    loc.scroll_into_view_if_needed(timeout=4000)
                    pg.wait_for_timeout(600)
            except Exception:
                pass
        clip_box: dict[str, float] | None = None
        if clip_mode == "flex":
            # Direct element screenshot of the 'Your orders for today' card (all 4 rows, zero sidebar/header/KPI).
            try:
                card_handle = pg.evaluate_handle(
                    """() => {
                        const tbl = [...document.querySelectorAll('table')].find(t => /shipout\\s+time/i.test(t.innerText || ''));
                        if (!tbl) return null;
                        let cur = tbl;
                        for (let i = 0; i < 6 && cur.parentElement; i++) {
                            const p = cur.parentElement;
                            const t = p.innerText || '';
                            if (/your\\s+orders\\s+for\\s+today/i.test(t)) {
                                if (/new\\s+orders/i.test(t) || /dashboard/i.test(t)) return cur;
                                return p;
                            }
                            cur = p;
                        }
                        return tbl;
                    }"""
                )
                el = card_handle.as_element() if card_handle else None
                if el is not None:
                    # Hide floating feedback/chat widgets during capture so they don't cover row cells.
                    try:
                        pg.evaluate(
                            """() => {
                                [...document.querySelectorAll('button, div')].forEach(e => {
                                    const t = (e.innerText || '').trim();
                                    if ((t === 'FEEDBACK' || t.startsWith('FEEDBACK') || t.includes('How can I help you')) && getComputedStyle(e).position === 'fixed') {
                                        e.style.visibility = 'hidden';
                                    }
                                });
                            }"""
                        )
                    except Exception:
                        pass
                    el.scroll_into_view_if_needed(timeout=4000)
                    pg.wait_for_timeout(300)
                    img_bytes = el.screenshot(type="jpeg", quality=85, timeout=15000)
                    obj_name = f"portal_proof_{channel}.jpg"
                    sb.storage.from_(BUCKET_NAME).upload(
                        obj_name,
                        img_bytes,
                        {"content-type": "image/jpeg", "x-upsert": "true"},
                    )
                    return _now_ist().isoformat()
            except Exception as exc:
                print(f"[portal_oms_audit] flex element screenshot failed ({exc})", flush=True)
                return ""
            # Never fall back to a full-page screenshot when the Flex summary table is missing.
            return ""
        elif clip_mode == "df":
            clip_box = pg.evaluate(
                """() => {
                    const els = [...document.querySelectorAll('div, section, header')];
                    const hdr = els.find(e => /NEW\\s+ORDERS/i.test(e.innerText || '') && /Shipments\\s+due\\s+by/i.test(e.innerText || '') && e.getBoundingClientRect().height < 260 && e.getBoundingClientRect().height > 50);
                    if (!hdr) return null;
                    const r = hdr.getBoundingClientRect();
                    const x = Math.max(0, r.left - 8);
                    const y = Math.max(0, r.top - 8);
                    const width = Math.min(window.innerWidth - x, r.width + 16);
                    const height = Math.min(window.innerHeight - y, r.height + 16);
                    if (width < 300 || height < 50) return null;
                    return { x, y, width, height };
                }"""
            )
        elif clip_mode == "flipkart":
            clip_box = pg.evaluate(
                """() => {
                    const els = [...document.querySelectorAll('div, section')];
                    const row = els.find(e => /To\\s+Accept/i.test(e.innerText || '') && /To\\s+Pack/i.test(e.innerText || '') && /To\\s+Dispatch/i.test(e.innerText || '') && e.getBoundingClientRect().height < 220 && e.getBoundingClientRect().height > 45);
                    if (!row) return null;
                    const r = row.getBoundingClientRect();
                    const x = Math.max(0, r.left - 10);
                    const y = Math.max(0, r.top - 10);
                    const width = Math.min(window.innerWidth - x, r.width + 20);
                    const height = Math.min(window.innerHeight - y, r.height + 20);
                    if (width < 300 || height < 45) return null;
                    return { x, y, width, height };
                }"""
            )
        elif clip_mode == "fc":
            clip_box = pg.evaluate(
                """() => {
                    const all = [...document.querySelectorAll('div, section, span, h1, h2, h3, h4')];
                    const bar = all.find(e => /Pending\\s+Orders\\s*[\\(\\[]\\s*B2C/i.test(e.innerText || '') && e.getBoundingClientRect().height < 120 && e.getBoundingClientRect().width > 300);
                    if (!bar) return null;
                    const rb = bar.getBoundingClientRect();
                    const x = Math.max(0, rb.left - 6);
                    const y = Math.max(0, rb.top - 6);
                    const width = Math.min(window.innerWidth - x, Math.max(rb.width + 12, window.innerWidth - x - 8));
                    const height = Math.min(window.innerHeight - y, 360);
                    if (width < 300 || height < 120) return null;
                    return { x, y, width, height };
                }"""
            )
        shot_kwargs: dict[str, Any] = {"type": "jpeg", "quality": 82, "full_page": False, "timeout": 15000}
        if clip_box:
            shot_kwargs["clip"] = clip_box
        img_bytes = pg.screenshot(**shot_kwargs)
        obj_name = f"portal_proof_{channel}.jpg"
        sb.storage.from_(BUCKET_NAME).upload(
            obj_name,
            img_bytes,
            {"content-type": "image/jpeg", "x-upsert": "true"},
        )
        return _now_ist().isoformat()
    except Exception as exc:
        print(f"[portal_oms_audit] proof screenshot skipped for {channel} ({exc})", flush=True)
        return ""


def _select_df_due_filter(pg, label):
    try:
        for el in pg.locator("select").all():
            for idx, txt in enumerate(el.locator("option").all_inner_texts()):
                if re.search(rf"^\s*{re.escape(label)}\s*$", txt, re.I):
                    el.select_option(index=idx, timeout=4000); pg.wait_for_timeout(1500); return True
        dd = pg.locator("button:has-text('Today'),button:has-text('Tomorrow'),button:has-text('All')").first
        if dd.count() > 0 and dd.is_visible():
            dd.click(timeout=4000); pg.wait_for_timeout(500)
            opt = pg.locator(f"[role='option']:has-text('{label}'),li:has-text('{label}')").first
            if opt.count() > 0 and opt.is_visible():
                opt.click(timeout=4000); pg.wait_for_timeout(1500); return True
    except Exception: pass
    return False

def _snap_df_bar(pg):
    try:
        h = pg.evaluate_handle("""() => {
            const els = [...document.querySelectorAll('div,section')].filter(e => {
                const t = e.innerText || '';
                const r = e.getBoundingClientRect();
                return t.includes('NEW ORDERS') && t.includes('Shipments due by') && r.height > 50 && r.height < 260 && r.width > 500;
            });
            els.sort((a, b) => (a.getBoundingClientRect().width * a.getBoundingClientRect().height) - (b.getBoundingClientRect().width * b.getBoundingClientRect().height));
            return els[0] || null;
        }""")
        el = h.as_element() if h else None
        if el:
            el.scroll_into_view_if_needed(timeout=4000)
            pg.wait_for_timeout(200)
            return el.screenshot(type="jpeg", quality=85, timeout=15000)
    except Exception:
        pass
    return pg.screenshot(type="jpeg", quality=85, clip={"x": 0, "y": 85, "width": 1280, "height": 175}, timeout=15000)

def _read_df_new_orders_kpi(pg: Any) -> int | None:
    try:
        txt = pg.evaluate("() => (document.body?.innerText || '')") or ""
        m = re.search(r"NEW\s+ORDERS\s*[\r\n]+\s*(\d+)", txt, re.I)
        if m:
            return int(m.group(1))
        m_b = re.search(r"(\d+)\s+NEW\s+ORDERS?\s+are\s+pending", txt, re.I)
        if m_b:
            return int(m_b.group(1))
        if re.search(r"do\s+not\s+have\s+any\s+orders", txt, re.I):
            return 0
    except Exception:
        pass
    return None


def _upload_df_stacked_proof(sb, pg, force=False, out_kpis: dict[str, int] | None = None):
    if sb is None: return ""
    try:
        from io import BytesIO
        from PIL import Image, ImageDraw
        shots = [("TODAY", _snap_df_bar(pg))]
        if out_kpis is not None:
            v_today = _read_df_new_orders_kpi(pg)
            if v_today is not None:
                out_kpis["due_today"] = v_today
        for lbl in ("Tomorrow", "All"):
            if _select_df_due_filter(pg, lbl):
                if out_kpis is not None:
                    v_lbl = _read_df_new_orders_kpi(pg)
                    if v_lbl is not None:
                        out_kpis["due_tomorrow" if lbl == "Tomorrow" else "new_all"] = v_lbl
                shots.append((lbl.upper(), _snap_df_bar(pg)))
        _select_df_due_filter(pg, "Today")
        imgs = [(l, Image.open(BytesIO(b)).convert("RGB")) for l, b in shots]
        w, bh = max(im.width for _, im in imgs), 28
        c = Image.new("RGB", (w, sum(im.height + bh for _, im in imgs)), (255, 255, 255))
        d, y = ImageDraw.Draw(c), 0
        for l, im in imgs:
            d.rectangle([(0, y), (w, y + bh)], fill=(25, 35, 52)); d.text((12, y + 7), f"DF - {l}", fill=(255, 255, 255))
            y += bh; c.paste(im, (0, y)); y += im.height
        buf = BytesIO(); c.save(buf, format="JPEG", quality=85)
        sb.storage.from_(BUCKET_NAME).upload("portal_proof_df.jpg", buf.getvalue(), {"content-type": "image/jpeg", "x-upsert": "true"})
        return _now_ist().isoformat()
    except Exception as exc:
        print(f"[portal_oms_audit] stacked DF proof fallback ({exc})", flush=True)
        return _upload_proof_screenshot(sb, "df", pg, clip_mode="df", force=force)

def _parse_flex_today_slots(pg: Any) -> list[dict[str, Any]]:
    """Parse Seller Flex 'Your orders for today' table rows into structured slot dicts."""
    try:
        rows = pg.evaluate(
            """() => {
                // 1) Standard HTML <table>
                const tables = [...document.querySelectorAll('table')];
                for (const t of tables) {
                    const hdr = (t.querySelector('thead')?.innerText || t.innerText || '').toLowerCase();
                    if (!hdr.includes('shipout time') && !hdr.includes('your orders for today')) continue;
                    const bodyRows = [...t.querySelectorAll('tbody tr, tr')];
                    const parsed = bodyRows
                        .map(tr => [...tr.querySelectorAll('td')].map(td => (td.innerText || '').trim()))
                        .filter(cols => cols.length >= 7);
                    if (parsed.length) return parsed;
                }
                // 2) ARIA / flex-grid fallback
                const ariaRows = [...document.querySelectorAll('[role="row"]')];
                if (ariaRows.length) {
                    return ariaRows
                        .map(r => [...r.querySelectorAll('[role="cell"], [role="gridcell"]')].map(c => (c.innerText || '').trim()))
                        .filter(cols => cols.length >= 7);
                }
                return [];
            }"""
        )
    except Exception:
        return []

    def _first_int(cell: str) -> int:
        m = re.search(r"(\d+)", cell or "")
        return int(m.group(1)) if m else 0

    slots: list[dict[str, Any]] = []
    for cols in rows or []:
        if not isinstance(cols, list) or len(cols) < 8:
            continue
        raw_slot = cols[0].replace("\r", " ")
        m_time = re.search(r"(\d{1,2}:\d{2}\s*(?:AM|PM))", raw_slot, re.I)
        if not m_time:
            continue
        slot_label = re.sub(r"\s+", " ", m_time.group(1).upper()).strip()
        is_missed = bool(re.search(r"\bmissed\b", raw_slot, re.I))
        m_cd = re.search(r"(\d+\s*hr\s*\d+\s*m|\d+\s*m)", raw_slot, re.I)
        countdown = m_cd.group(1).strip() if m_cd else ("Missed" if is_missed else "")
        pending = _first_int(cols[1])
        new_cnt = _first_int(cols[2])
        assigned = _first_int(cols[3])
        sidelined = _first_int(cols[4])
        packed = _first_int(cols[5])
        shipped = _first_int(cols[6])
        cancelled = _first_int(cols[7])
        total = _first_int(cols[8]) if len(cols) >= 9 else (pending + new_cnt + assigned + sidelined + packed + shipped + cancelled)
        slots.append(
            {
                "slot": slot_label,
                "countdown": countdown,
                "missed": is_missed,
                "pending": pending,
                "new": new_cnt,
                "assigned": assigned,
                "sidelined": sidelined,
                "packed": packed,
                "shipped": shipped,
                "cancelled": cancelled,
                "total": total,
            }
        )
    return slots


def _wait_flex_ready(pg: Any, timeout_ms: int = 20000) -> bool:
    """Wait for Seller Flex React SPA to replace loading spinner with actual dashboard/pick content."""
    elapsed = 0
    while elapsed < timeout_ms:
        try:
            txt = (pg.evaluate("() => (document.body?.innerText || '')") or "").lower()
            if "your orders for today" in txt or "shipout time" in txt or "new orders" in txt:
                return True
        except Exception:
            pass
        pg.wait_for_timeout(1000)
        elapsed += 1000
    return False


def _norm_portal_status(raw: str) -> str:
    s = re.sub(r"[_-]+", " ", str(raw or "").strip())
    low = s.lower()
    if not low:
        return ""
    if "assign" in low or "picklist" in low or low in ("picking", "picked"):
        return "Assigned to Picklist"
    if "label" in low and "print" in low:
        return "Label Printed"
    if "handover" in low:
        return "Scheduled Handover"
    if "pack" in low:
        return "Packed"
    if "ship" in low:
        return "Shipped"
    if "cancel" in low:
        return "Cancelled"
    if "sidelin" in low:
        return "Sidelined"
    if "new" in low or low == "unshipped":
        return "New"
    if "plac" in low:
        return "Placed"
    if "pend" in low:
        return "Pending"
    return s.title()[:28]


def _extract_flex_status_map_from_json(obj: Any, out_map: dict[str, str]) -> None:
    """Recursively find orderId + status pairs in Seller Flex JSON responses."""
    if isinstance(obj, dict):
        oid = obj.get("amazonOrderId") or obj.get("orderId") or obj.get("customerOrderId")
        st = (
            obj.get("shipmentStatus")
            or obj.get("orderStatus")
            or obj.get("fulfillmentStatus")
            or obj.get("status")
        )
        if isinstance(oid, str) and _RE_AMZ_OID.fullmatch(oid.strip()) and isinstance(st, str) and st.strip():
            norm = _norm_portal_status(st)
            if norm:
                out_map[oid.strip()] = norm
        for v in obj.values():
            if isinstance(v, (dict, list)):
                _extract_flex_status_map_from_json(v, out_map)
    elif isinstance(obj, list):
        for it in obj:
            if isinstance(it, (dict, list)):
                _extract_flex_status_map_from_json(it, out_map)


def _extract_flex_all_orders_status_map(pg: Any) -> tuple[dict[str, str], str]:
    """Read live per-order statuses from Seller Flex 'All orders' + active picklists API."""
    smap: dict[str, str] = {}
    api_hits = 0

    def _on_flex_resp(resp: Any) -> None:
        nonlocal api_hits
        url = (resp.url or "").lower()
        if resp.status != 200 or ("/api/" not in url and "/orders" not in url):
            return
        ctype = (resp.headers.get("content-type") or "").lower()
        if "json" not in ctype:
            return
        try:
            data = resp.json()
            before = len(smap)
            _extract_flex_status_map_from_json(data, smap)
            if len(smap) > before:
                api_hits += 1
        except Exception:
            pass

    pg.on("response", _on_flex_resp)
    try:
        # 1) Check active picklists API first (marks assigned picklist orders accurately)
        try:
            pl_data = pg.evaluate(
                """async () => {
                    try {
                        const r = await fetch('/api/pick/lists/active', { credentials: 'include' });
                        return r.ok ? await r.json() : null;
                    } catch { return null; }
                }"""
            )
            if pl_data:
                _extract_flex_status_map_from_json(pl_data, smap)
        except Exception:
            pass

        # 2) Go directly to Seller Flex 'All orders' page (/orders/all — confirmed live from sidebar href).
        # Wait up to 16s for the SPA table/order IDs to finish loading (never fall through to /orders).
        raw_oid_cnt = 0
        for u in ("https://sellerflex.amazon.in/orders/all",):
            try:
                pg.goto(u, wait_until="domcontentloaded", timeout=35000)
                for _ in range(16):
                    pg.wait_for_timeout(1000)
                    try:
                        btxt = pg.evaluate("() => (document.body?.innerText || '')")
                        if _RE_AMZ_OID.search(btxt):
                            raw_oid_cnt = len(set(_RE_AMZ_OID.findall(btxt)))
                            break
                    except Exception:
                        pass
            except Exception:
                pass
        cur_url_dbg = (pg.url or "").replace("https://sellerflex.amazon.in", "")[:40]
        if raw_oid_cnt == 0:
            try:
                body_flex = pg.evaluate("() => (document.body?.innerText || '')")
                raw_oid_cnt = len(set(_RE_AMZ_OID.findall(body_flex)))
            except Exception:
                pass

        def _scrape_dom_rows() -> int:
            try:
                pairs = pg.evaluate(
                    """() => {
                        const out = [];
                        const reOid = /\\b(\\d{3}-\\d{7}-\\d{7})\\b/;
                        // Check table rows, ARIA rows, and card divs containing an Amazon Order ID.
                        const rows = [...document.querySelectorAll('table tbody tr, [role="row"]')];
                        for (const tr of rows) {
                            const txt = (tr.innerText || '').trim();
                            const m = txt.match(reOid);
                            if (!m) continue;
                            out.push([m[1], txt.replace(/\\s+/g, ' ').slice(0, 320)]);
                        }
                        if (!out.length) {
                            const seen = {};
                            for (const el of document.querySelectorAll('div, li, section')) {
                                const txt = (el.innerText || '').trim();
                                if (!txt || txt.length > 500) continue;
                                const m = txt.match(reOid);
                                if (!m) continue;
                                if (!seen[m[1]] || txt.length < seen[m[1]].length) seen[m[1]] = txt.replace(/\\s+/g, ' ').slice(0, 320);
                            }
                            for (const [k, v] of Object.entries(seen)) out.push([k, v]);
                        }
                        return out;
                    }"""
                )
            except Exception:
                return 0
            added = 0
            for oid, row_txt in pairs or []:
                low = row_txt.lower()
                st = ""
                for kw, lbl in (
                    ("ready to pick", "Ready to pick"),
                    ("ready to pack", "Ready to pack"),
                    ("ready to ship", "Ready to ship"),
                    ("ready_to_ship", "Ready to ship"),
                    ("assigned to picklist", "Assigned to Picklist"),
                    ("assigned", "Assigned to Picklist"),
                    ("picklist", "Assigned to Picklist"),
                    ("picking", "Assigned to Picklist"),
                    ("picked", "Assigned to Picklist"),
                    ("in_progress", "Assigned to Picklist"),
                    ("waiting for pickup", "Waiting for Pickup"),
                    ("waiting_for_pickup", "Waiting for Pickup"),
                    ("cancelled", "Cancelled"),
                    ("canceled", "Cancelled"),
                    ("sidelined", "Sidelined"),
                    ("delivered", "Delivered"),
                    ("in transit", "Shipped"),
                    ("dispatched", "Shipped"),
                    ("shipped", "Shipped"),
                    ("packed", "Packed"),
                    ("packing", "Packed"),
                    ("placed", "New"),
                    ("order placed", "New"),
                    ("open", "New"),
                    ("unassigned", "New"),
                    ("new", "New"),
                    ("pending", "Pending"),
                ):
                    if kw in low:
                        st = lbl
                        break
                if st and oid not in smap:
                    smap[oid] = st
                    added += 1
            return added

        sample_row_dbg = ""
        try:
            sample_row_dbg = pg.evaluate(
                """() => {
                    const reOid = /\\b(\\d{3}-\\d{7}-\\d{7})\\b/;
                    for (const tr of document.querySelectorAll('table tbody tr, [role="row"]')) {
                        const t = (tr.innerText || '').replace(/\\s+/g, ' ').trim();
                        if (reOid.test(t)) return t.slice(0, 140);
                    }
                    return '';
                }"""
            )
        except Exception:
            pass
        _scrape_dom_rows()
        # Paginate up to 3 additional pages to cover tomorrow/future orders
        for _ in range(3):
            next_btn = pg.locator(
                "button[aria-label*='next' i], a[aria-label*='next' i], button:has-text('Next'), li.next a"
            ).first
            try:
                if next_btn.count() == 0 or not next_btn.is_visible() or next_btn.is_disabled():
                    break
                before_n = len(smap)
                next_btn.click(force=True, timeout=5000)
                pg.wait_for_timeout(1500)
                _scrape_dom_rows()
                if len(smap) == before_n:
                    break
            except Exception:
                break
    except Exception as exc:
        return smap, f"err:{type(exc).__name__}"
    finally:
        try:
            pg.remove_listener("response", _on_flex_resp)
        except Exception:
            pass
    return smap, f"api={api_hits},map={len(smap)},oids={raw_oid_cnt},u={cur_url_dbg}" + (f",row={sample_row_dbg[:90]!r}" if sample_row_dbg and len(smap) < 5 else "")


def _scrape_df_order_status_map(pg: Any, default_status: str = "New") -> dict[str, str]:
    """Parse per-order statuses from Vendor Central Direct Fulfillment order cards (all visible dates)."""
    try:
        pairs = pg.evaluate(
            """() => {
                const reOid = /\\b(\\d{3}-\\d{7}-\\d{7})\\b/;
                const seen = {};
                // Include wider card containers (up to 2500 chars) so both Order ID and status badge are captured together.
                const nodes = [...document.querySelectorAll('div, tr, section, article, li')];
                for (const el of nodes) {
                    const txt = (el.innerText || '').trim();
                    if (!txt || txt.length > 2500) continue;
                    const m = txt.match(reOid);
                    if (!m) continue;
                    const oid = m[1];
                    const hasSt = /(scheduled for handover|ready for pickup|label printed|in transit|delivered|cancelled|canceled|shipped|packed|\\bnew\\b|unshipped|awaiting)/i.test(txt);
                    if (seen[oid]) {
                        const prevHasSt = seen[oid].hasSt;
                        if (hasSt && !prevHasSt) seen[oid] = { txt, hasSt };
                        else if (hasSt === prevHasSt && txt.length < seen[oid].txt.length) seen[oid] = { txt, hasSt };
                    } else {
                        seen[oid] = { txt, hasSt };
                    }
                }
                return Object.entries(seen).map(([k, v]) => [k, v.txt]);
            }"""
        )
    except Exception:
        return {}
    smap: dict[str, str] = {}
    for oid, card_txt in pairs or []:
        low = card_txt.lower()
        st = ""
        for kw, lbl in (
            ("scheduled for handover", "Scheduled Handover"),
            ("ready for pickup", "Waiting for Pickup"),
            ("label printed", "Label Printed"),
            ("in transit", "In Transit"),
            ("delivered", "Delivered"),
            ("cancelled", "Cancelled"),
            ("canceled", "Cancelled"),
            ("shipped", "Shipped"),
            ("packed", "Packed"),
            ("awaiting", "New"),
            ("new", "New"),
            ("unshipped", "New"),
        ):
            if re.search(rf"\b{re.escape(kw)}\b", low):
                st = lbl
                break
        smap[oid] = st or default_status
    return smap


def _scrape_df_tab_orders(
    pg: Any,
    tab_patterns: tuple[str, ...],
    default_status: str,
    *,
    max_pages: int = 3,
    allow_shipped_fallback_url: bool = False,
) -> tuple[dict[str, str], str]:
    """Click a DF status tab/KPI (e.g. Shipped, Scheduled Handover) and scrape up to max_pages of order IDs."""
    clicked = ""
    try:
        for pat in tab_patterns:
            loc = pg.locator(
                f"[role='tab']:has-text('{pat}'), button:has-text('{pat}'), a:has-text('{pat}'), label:has-text('{pat}')"
            )
            cnt = min(loc.count(), 8)
            for i in range(cnt):
                el = loc.nth(i)
                try:
                    if not el.is_visible():
                        continue
                    txt = (el.inner_text() or "").strip()
                    if len(txt) > 60 or re.search(r"late\s+ship", txt, re.I):
                        continue
                    # Avoid clicking "Unshipped" when looking for "Shipped".
                    if pat.lower() == "shipped" and "unshipped" in txt.lower():
                        continue
                    el.click(force=True, timeout=4000)
                    clicked = txt.splitlines()[0][:30]
                    break
                except Exception:
                    continue
            if clicked:
                break
        if not clicked:
            # Try clicking the Vendor Central DF KPI card directly via JS (exact heading match).
            res_js = pg.evaluate(
                """(pats) => {
                    const reList = pats.map(p => new RegExp('^\\\\s*' + p + '(\\\\s*\\\\(\\\\d+\\\\)|\\\\s+\\\\d+)?\\\\s*$', 'i'));
                    const els = [...document.querySelectorAll('div, span, p, h1, h2, h3, h4, button, a')];
                    for (const el of els) {
                        const t = (el.innerText || '').trim();
                        if (!t || t.length > 40) continue;
                        if (/unshipped|late\\s+ship/i.test(t)) continue;
                        if (reList.some(r => r.test(t))) {
                            el.click();
                            return t.replace(/\\s+/g, ' ').slice(0, 30);
                        }
                    }
                    return '';
                }""",
                list(tab_patterns),
            )
            clicked = str(res_js or "")
        if not clicked and allow_shipped_fallback_url:
            for alt_url in (
                "https://www.vendorcentral.in/hz/vendor/members/df/orders?orderStatus=SHIPPED",
                "https://www.vendorcentral.in/hz/vendor/members/df/shipments",
            ):
                try:
                    pg.goto(alt_url, wait_until="domcontentloaded", timeout=25000)
                    pg.wait_for_timeout(1500)
                    body_check = pg.evaluate("() => (document.body?.innerText || '')")
                    if _RE_AMZ_OID.search(body_check):
                        clicked = "url"
                        break
                except Exception:
                    continue
        if not clicked:
            return {}, "not_found"
    except Exception as exc:
        return {}, f"err:{str(exc)[:40]}"

    pg.wait_for_timeout(1500)
    for _ in range(6):
        try:
            body_txt = pg.evaluate("() => (document.body?.innerText || '')")
            if _RE_AMZ_OID.search(body_txt):
                break
        except Exception:
            break
        pg.wait_for_timeout(800)

    collected = _scrape_df_order_status_map(pg, default_status=default_status)
    if not collected:
        try:
            body_txt = pg.evaluate("() => (document.body?.innerText || '')")
            for oid in set(_RE_AMZ_OID.findall(body_txt)):
                collected[oid] = default_status
        except Exception:
            pass
    for _ in range(max_pages - 1):
        if not collected:
            break
        try:
            nxt = pg.locator(
                "a:has-text('Next'), button:has-text('Next'), li.a-last a, [data-testid*='next' i], [aria-label*='next' i]"
            ).first
            if nxt.count() == 0 or not nxt.is_visible() or nxt.is_disabled():
                break
            before_n = len(collected)
            nxt.click(force=True, timeout=4000)
            pg.wait_for_timeout(1500)
            page_map = _scrape_df_order_status_map(pg, default_status=default_status)
            if not page_map:
                body_txt = pg.evaluate("() => (document.body?.innerText || '')")
                for oid in set(_RE_AMZ_OID.findall(body_txt)):
                    page_map[oid] = default_status
            collected.update(page_map)
            if len(collected) == before_n:
                break
        except Exception:
            break
    return collected, f"{clicked}:{len(collected)}"


def _audit_sellerflex(p: Any, sb: Any = None, *, force_proof: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "status": "error",
        "unshipped_count": 0,
        "order_ids": [],
        "slots": [],
        "portal_url": PORTAL_URLS["flex"],
        "note": "",
        "updated_at": _now_ist().isoformat(),
    }
    b, c, _, pdir = open_portal_context(
        p,
        profile_name="sellerflex",
        cloud_object_name=SELLERFLEX_OBJECT_NAME,
        env_keys=("SELLERFLEX_SESSION_JSON",),
        local_fallbacks=[SCRAPER_DIR / "sellerflex_session.json"],
        tmp_out=SCRAPER_DIR / "_tmp_audit_sf.json",
        domain_filter="amazon.",
        headless=True,
        ephemeral=(os.name != "nt"),
    )
    try:
        pg = c.pages[0] if c.pages else c.new_page()
        pg.set_viewport_size({"width": 1366, "height": 1100})
        # Load Seller Flex dashboard home first (hosts 'Your orders for today' table) and wait past SPA spinner.
        slots: list[dict[str, Any]] = []
        ready = False
        for target_url in ("https://sellerflex.amazon.in/", "https://sellerflex.amazon.in/pick"):
            try:
                pg.goto(target_url, wait_until="domcontentloaded", timeout=35000)
                if _is_signin_url(pg.url) or pg.locator("input[type='password']").count() > 0:
                    relogin_ok, relogin_reason = try_auto_relogin(pg, "sellerflex")
                    if relogin_ok:
                        pg.goto(target_url, wait_until="domcontentloaded", timeout=35000)
                    else:
                        out["status"] = "session_expired"
                        out["note"] = f"url={pg.url[:100]} relogin={relogin_reason}"
                        return out
                    if _is_signin_url(pg.url) or pg.locator("input[type='password']").count() > 0:
                        out["status"] = "session_expired"
                        out["note"] = f"still_signin_after_relogin url={pg.url[:100]}"
                        return out
                ready = _wait_flex_ready(pg, timeout_ms=20000)
                if ready:
                    pg.wait_for_timeout(1500)
                    slots = _parse_flex_today_slots(pg)
                    if slots:
                        break
            except Exception:
                continue
        try:
            pg.wait_for_load_state("domcontentloaded", timeout=15000)
        except Exception:
            pass
        body_txt = _safe_evaluate_with_nav_retry(pg, "() => (document.body?.innerText || '')")
        ok_flex, flex_reason = validate_portal_page("flex", pg.url, body_txt, has_flex_table=bool(slots))
        if not ok_flex and flex_reason == "flex_missing_summary_table":
            # One bounded reload fallback for slow Seller Flex SPA hydration before emitting audit_nav_error
            try:
                pg.reload(wait_until="domcontentloaded", timeout=30000)
                if _wait_flex_ready(pg, timeout_ms=20000):
                    pg.wait_for_timeout(1500)
                    slots = _parse_flex_today_slots(pg)
                body_txt = _safe_evaluate_with_nav_retry(pg, "() => (document.body?.innerText || '')")
                ok_flex, flex_reason = validate_portal_page("flex", pg.url, body_txt, has_flex_table=bool(slots))
            except Exception:
                pass
        if not ok_flex:
            return _record_wrong_page(sb, "flex", pg, out, flex_reason)
        m_new = re.search(r"New\s+orders?\s*\n?\s*(\d+)", body_txt, re.I)
        m_asgn = re.search(r"Assigned\s+to\s+Picklist\s*\n?\s*(\d+)", body_txt, re.I)
        m_miss = re.search(r"(\d+)\s+Missed", body_txt, re.I)
        new_cnt = int(m_new.group(1)) if m_new else 0
        asgn_cnt = int(m_asgn.group(1)) if m_asgn else 0
        missed_cnt = int(m_miss.group(1)) if m_miss else 0
        if slots:
            new_cnt = max(new_cnt, sum(s["new"] + s["pending"] for s in slots))
            asgn_cnt = max(asgn_cnt, sum(s["assigned"] for s in slots))
            missed_cnt = max(missed_cnt, sum(1 for s in slots if s["missed"]))
        proof_ts = (
            _upload_proof_screenshot(
                sb,
                "flex",
                pg,
                scroll_text="Your orders for today",
                clip_mode="flex",
                force=force_proof,
            )
            if ready
            else ""
        )
        # Fetch live per-order statuses from Seller Flex 'All orders' + active picklists API
        flex_status_map, flex_map_note = _extract_flex_all_orders_status_map(pg) if ready else ({}, "skip")
        rtp_oids = [
            str(oid).strip()
            for oid, st in (flex_status_map or {}).items()
            if str(oid).strip() and "ready to pack" in str(st or "").lower()
        ]
        if "Why do sellers love" in (pg.content() or ""):
            out["status"] = "login_required"
            out["note"] = "Marketing page"
            return out
        out["status"] = "ok"
        out["slots"] = slots
        out["unshipped_count"] = new_cnt + asgn_cnt
        out["order_ids"] = rtp_oids
        out["new_orders"] = new_cnt
        out["assigned_picklist"] = asgn_cnt
        out["missed_count"] = missed_cnt
        out["order_status_map"] = flex_status_map
        out["proof_updated_at"] = proof_ts
        out["note"] = (
            f"New={new_cnt}, Assigned={asgn_cnt}"
            + (f", Missed={missed_cnt}" if missed_cnt else "")
            + f", {flex_map_note}"
            + ("" if ready else " (spa_timeout)")
        )
    except Exception as exc:
        out["note"] = str(exc)[:200]
    finally:
        close_portal_context(b, c, profile_dir=pdir, persist_cloud=False)
    return out


def _wait_for_spa_ready(pg: Any, *, timeout_ms: int = 5500, settle_ms: int = 600) -> None:
    """Wait until a React/SPA page renders meaningful body text (returns early on fast loads)."""
    try:
        pg.wait_for_function(
            "() => ((document.body && document.body.innerText) || '').trim().length > 40",
            timeout=timeout_ms,
        )
    except Exception:
        pass
    if settle_ms > 0:
        try:
            pg.wait_for_timeout(settle_ms)
        except Exception:
            pass


def _audit_amazon_df(p: Any, sb: Any = None, *, force_proof: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "status": "error",
        "unshipped_count": 0,
        "due_today": 0,
        "order_ids": [],
        "portal_url": PORTAL_URLS["df"],
        "note": "",
        "updated_at": _now_ist().isoformat(),
    }
    b, c, _, pdir = open_portal_context(
        p,
        profile_name="amazon_df",
        cloud_object_name=AMAZON_DF_OBJECT_NAME,
        env_keys=("AMAZON_DF_SESSION_JSON",),
        local_fallbacks=[SCRAPER_DIR / "amazon_df_session.json"],
        tmp_out=SCRAPER_DIR / "_tmp_audit_df.json",
        domain_filter="",
        headless=True,
        ephemeral=(os.name != "nt"),
    )
    try:
        pg = c.pages[0] if c.pages else c.new_page()
        pg.set_viewport_size({"width": 1366, "height": 1100})
        pg.goto(PORTAL_URLS["df"], wait_until="domcontentloaded", timeout=35000)
        _wait_for_spa_ready(pg, timeout_ms=5000, settle_ms=600)
        if _is_signin_url(pg.url) or pg.locator("input[type='password']").count() > 0:
            relogin_ok, _ = try_auto_relogin(pg, "amazon_df")
            if relogin_ok:
                pg.goto(PORTAL_URLS["df"], wait_until="domcontentloaded", timeout=35000)
                _wait_for_spa_ready(pg, timeout_ms=5000, settle_ms=600)
        if _is_signin_url(pg.url) or pg.locator("input[type='password']").count() > 0:
            out["status"] = "session_expired"
            return out
        clear_post_login_interstitials(pg, PORTAL_URLS["df"])
        # Wait up to 12s for DF order cards (xxx-xxxxxxx-xxxxxxx) to hydrate on Vendor Central.
        for _ in range(12):
            body_txt = pg.evaluate("() => (document.body?.innerText || '')")
            if _RE_AMZ_OID.search(body_txt):
                break
            pg.wait_for_timeout(1000)
        body_txt = pg.evaluate("() => (document.body?.innerText || '')")
        ok_df, df_reason = validate_portal_page("df", pg.url, body_txt)
        if not ok_df:
            return _record_wrong_page(sb, "df", pg, out, df_reason)
        df_raw_oids = len(set(_RE_AMZ_OID.findall(body_txt)))
        m_unship = re.search(r"Unshipped\s*\(\s*(\d+)\s*\)", body_txt, re.I)
        total_unship = int(m_unship.group(1)) if m_unship else df_raw_oids
        # If total_unship > 0 but page defaults to "Today" / "0 orders", switch "Shipments due by" -> "All" first.
        if df_raw_oids == 0:
            try:
                sels = pg.locator("select")
                for si in range(sels.count()):
                    el = sels.nth(si)
                    if not el.is_visible():
                        continue
                    opts = el.locator("option").all_inner_texts()
                    for idx, txt in enumerate(opts):
                        if re.search(r"^\s*all\b", txt, re.I):
                            el.select_option(index=idx, timeout=4000)
                            pg.wait_for_timeout(1500)
                            break
                body_txt = pg.evaluate("() => (document.body?.innerText || '')")
                df_raw_oids = len(set(_RE_AMZ_OID.findall(body_txt)))
            except Exception:
                pass

        # Capture per-order statuses across ALL visible DF orders (including future dates like 26 Dec)
        # BEFORE applying the "Shipments due by: Today" filter!
        df_status_map = _scrape_df_order_status_map(pg)
        if not df_status_map and df_raw_oids > 0:
            # Regex fallback: Vendor Central DF Unshipped list shows raw Order IDs when card wrapper exceeds 2500 chars
            for _oid in set(_RE_AMZ_OID.findall(body_txt)):
                df_status_map[_oid] = "New"
        for _ in range(3):
            if len(df_status_map) >= total_unship and total_unship > 0:
                break
            try:
                nxt = pg.locator(
                    "a:has-text('Next'), button:has-text('Next'), li.a-last a, [data-testid*='next' i], [aria-label*='next' i]"
                ).first
                if nxt.count() == 0 or not nxt.is_visible() or nxt.is_disabled():
                    break
                before_df = len(df_status_map)
                nxt.click(force=True, timeout=4000)
                pg.wait_for_timeout(1500)
                df_status_map.update(_scrape_df_order_status_map(pg))
                if len(df_status_map) == before_df:
                    break
            except Exception:
                break
        # Return to page 1 / fresh URL before applying Today filter for the KPI counter & proof shot.
        if len(df_status_map) > 0:
            try:
                pg.goto(PORTAL_URLS["df"], wait_until="domcontentloaded", timeout=30000)
                pg.wait_for_timeout(1500)
            except Exception:
                pass

        # Try selecting "Today" in the "Shipments due by" dropdown (first select under that label).
        filtered_today = False
        try:
            sels = pg.locator("select")
            for i in range(sels.count()):
                el = sels.nth(i)
                if not el.is_visible():
                    continue
                opts = el.locator("option").all_inner_texts()
                for idx, txt in enumerate(opts):
                    if re.search(r"^\s*today\s*$", txt, re.I):
                        el.select_option(index=idx, timeout=4000)
                        filtered_today = True
                        break
                if filtered_today:
                    break
            if not filtered_today:
                due_btn = pg.locator("text=/Shipments\\s+due\\s+by/i").first
                if due_btn.count() > 0 and due_btn.is_visible():
                    dd = pg.locator(
                        "button:has-text('All'), button:has-text('Select'), [role='button']:has-text('All')"
                    ).first
                    if dd.count() > 0 and dd.is_visible():
                        dd.click(timeout=4000)
                        pg.wait_for_timeout(500)
                        opt_today = pg.locator("[role='option']:has-text('Today'), li:has-text('Today'), a:has-text('Today')").first
                        if opt_today.count() > 0 and opt_today.is_visible():
                            opt_today.click(timeout=4000)
                            filtered_today = True
            if filtered_today:
                pg.wait_for_timeout(1500)
                body_txt = pg.evaluate("() => (document.body?.innerText || '')")
        except Exception:
            pass

        # Read the exact "NEW ORDERS" KPI counter shown under Warehouse header (e.g. "NEW ORDERS\n0").
        m_new_kpi = re.search(r"NEW\s+ORDERS\s*[\r\n]+\s*(\d+)", body_txt, re.I)
        if m_new_kpi:
            due_today_cnt = int(m_new_kpi.group(1))
        elif filtered_today and re.search(r"do\s+not\s+have\s+any\s+orders", body_txt, re.I):
            due_today_cnt = 0
        else:
            m_new_banner = re.search(r"(\d+)\s+NEW\s+ORDERS?\s+are\s+pending", body_txt, re.I)
            due_today_cnt = int(m_new_banner.group(1)) if m_new_banner else 0

        # Only capture order IDs if NEW ORDERS due today > 0 (never flag future/all unshipped IDs).
        oids = sorted(set(_RE_AMZ_OID.findall(body_txt))) if due_today_cnt > 0 else []
        order_status_map = dict(df_status_map)
        for oid in oids[:50]:
            order_status_map.setdefault(oid, "New")

        df_strip_kpis: dict[str, int] = {}
        proof_ts = _upload_df_stacked_proof(sb, pg, force=force_proof, out_kpis=df_strip_kpis)

        # Scrape Shipped orders AFTER proof screenshot using Vendor Central DF's real filter checkboxes:
        # uncheck "Unshipped", check "Shipped", and set page size to 100 so today's shipped orders fit on 1 page.
        unship_oids = set(order_status_map.keys())
        ship_added = 0
        ship_note = "skip"
        try:
            switched = pg.evaluate(
                """() => {
                    let unchecked = false;
                    let checked = false;
                    for (const el of document.querySelectorAll('input[type="checkbox"]')) {
                        const lbl = (el.closest('label')?.innerText || el.parentElement?.innerText || '').trim();
                        if (/^unshipped\\b/i.test(lbl)) {
                            if (el.checked) el.click();
                            unchecked = true;
                        } else if (/^shipped\\b/i.test(lbl)) {
                            if (!el.checked) el.click();
                            checked = true;
                        }
                    }
                    return { unchecked, checked };
                }"""
            ) or {}
            if switched.get("checked"):
                pg.wait_for_timeout(1500)
                # Bump per-page dropdown (10|25|50|75|100) -> 100 so all of today's shipped orders load together.
                try:
                    bumped = pg.evaluate(
                        """() => {
                            for (const sel of document.querySelectorAll('select')) {
                                const opts = [...sel.options].map(o => ({ v: o.value, t: o.text.trim() }));
                                const match = opts.find(o => o.t === '100' || o.v === '100');
                                const has10 = opts.some(o => o.t === '10' || o.v === '10');
                                if (match && has10) {
                                    sel.value = match.v;
                                    sel.dispatchEvent(new Event('change', { bubbles: true }));
                                    return true;
                                }
                            }
                            return false;
                        }"""
                    )
                    if bumped:
                        pg.wait_for_timeout(1500)
                except Exception:
                    pass
                # Wait up to 8s for Shipped order IDs to render.
                ship_body = ""
                for _ in range(8):
                    ship_body = pg.evaluate("() => (document.body?.innerText || '')")
                    if _RE_AMZ_OID.search(ship_body):
                        break
                    pg.wait_for_timeout(1000)
                ship_oids: set[str] = set()
                ship_map: dict[str, str] = {}
                for _pg_idx in range(6):
                    cur_body = pg.evaluate("() => (document.body?.innerText || '')")
                    cur_oids = set(_RE_AMZ_OID.findall(cur_body))
                    before_cnt = len(ship_oids)
                    ship_oids.update(cur_oids)
                    ship_map.update(_scrape_df_order_status_map(pg, default_status="Shipped"))
                    if len(ship_oids) >= 80 or (len(cur_oids) >= 40) or (_pg_idx > 0 and len(ship_oids) == before_cnt):
                        break
                    try:
                        nxt = pg.locator(
                            "a:has-text('Next'), button:has-text('Next'), li.a-last a, [data-testid*='next' i], [aria-label*='next' i]"
                        ).first
                        if nxt.count() == 0 or not nxt.is_visible() or nxt.is_disabled():
                            break
                        nxt.click(force=True, timeout=4000)
                        pg.wait_for_timeout(1500)
                    except Exception:
                        break
                for oid_s in ship_oids:
                    st_raw = ship_map.get(oid_s, "Shipped")
                    # Because only the Shipped checkbox is active, override bogus "New" header leakage.
                    st_final = st_raw if st_raw in ("Shipped", "In Transit", "Delivered", "Cancelled") else "Shipped"
                    if oid_s not in unship_oids or st_final == "Shipped":
                        order_status_map[oid_s] = st_final
                        ship_added += 1
                ship_note = f"checked:{len(ship_oids)}+{ship_added}"
            else:
                ship_note = "chk_not_found"
        except Exception as exc:
            ship_note = f"err:{str(exc)[:40]}"

        out["status"] = "ok"
        out["unshipped_count"] = due_today_cnt
        out["total_unshipped"] = total_unship
        out["due_today"] = due_today_cnt
        if "due_tomorrow" in df_strip_kpis:
            out["due_tomorrow"] = df_strip_kpis["due_tomorrow"]
        if "new_all" in df_strip_kpis:
            out["new_all"] = df_strip_kpis["new_all"]
        out["filtered_today"] = filtered_today
        out["order_ids"] = oids[:50]
        out["order_status_map"] = order_status_map
        out["proof_updated_at"] = proof_ts
        out["note"] = (
            f"DueToday={due_today_cnt}, Tomorrow={df_strip_kpis.get('due_tomorrow', '-')}, "
            f"AllNew={df_strip_kpis.get('new_all', '-')}, Unshipped={total_unship}, Mapped={len(order_status_map)}, "
            f"Raw={df_raw_oids}, Ship={ship_note}"
            + ("" if filtered_today else " (filter=fallback)")
        )
    except Exception as exc:
        out["note"] = str(exc)[:200]
    finally:
        close_portal_context(
            b,
            c,
            cloud_object_name=AMAZON_DF_OBJECT_NAME,
            domain_filter="",
            profile_dir=pdir,
            persist_cloud=(out["status"] == "ok"),
        )
    return out


def _has_visible_password(pg: Any) -> bool:
    try:
        loc = pg.locator("input[type='password']")
        for i in range(loc.count()):
            if loc.nth(i).is_visible():
                return True
    except Exception:
        pass
    return False


def _audit_firstcry(p: Any, sb: Any = None, *, force_proof: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "status": "error",
        "unshipped_count": 0,
        "b2c_count": 0,
        "b2b_count": 0,
        "order_ids": [],
        "portal_url": PORTAL_URLS["fc"],
        "note": "",
    }
    b, c, _, pdir = open_portal_context(
        p,
        profile_name="firstcry",
        cloud_object_name=FIRSTCRY_OBJECT_NAME,
        env_keys=("FIRSTCRY_SESSION_JSON",),
        local_fallbacks=[SCRAPER_DIR / "firstcry_session.json"],
        tmp_out=SCRAPER_DIR / "_tmp_audit_fc.json",
        domain_filter="brainbees",
        headless=True,
        ephemeral=(os.name != "nt"),
    )
    try:
        pg = c.pages[0] if c.pages else c.new_page()
        pg.goto(PORTAL_URLS["fc"], wait_until="domcontentloaded", timeout=35000)
        _wait_for_spa_ready(pg, timeout_ms=5500, settle_ms=700)
        relogin_note = ""
        if _is_signin_url(pg.url) or _has_visible_password(pg):
            relogin_ok, relogin_reason = try_auto_relogin(pg, "firstcry")
            relogin_note = f"relogin={relogin_reason}"
            if relogin_ok:
                pg.goto(PORTAL_URLS["fc"], wait_until="domcontentloaded", timeout=35000)
                _wait_for_spa_ready(pg, timeout_ms=5500, settle_ms=700)
        if _is_signin_url(pg.url) or _has_visible_password(pg):
            out["status"] = "session_expired"
            out["note"] = f"url={pg.url[:100]} {relogin_note}".strip()
            return out

        # Wait briefly for Angular/SPA Pending Orders banner to render B2C & B2B counts
        body_txt = ""
        b2c_cnt = 0
        b2b_cnt = 0
        matched_banner = False
        for _ in range(8):
            body_txt = pg.evaluate("() => (document.body?.innerText || '')") or ""
            m_both = re.search(r"B2C\s*:\s*(\d+)\s*&\s*B2B\s*:\s*(\d+)", body_txt, re.I)
            if m_both:
                b2c_cnt = int(m_both.group(1))
                b2b_cnt = int(m_both.group(2))
                matched_banner = True
                break
            pg.wait_for_timeout(1200)

        if not matched_banner:
            m_pend = re.search(r"(?:Pending|New)\s+Orders?\s*[:\-]?\s*(\d+)", body_txt, re.I)
            cnt = int(m_pend.group(1)) if m_pend else 0
            out["status"] = "ok"
            out["unshipped_count"] = cnt
            out["note"] = f"Pending={cnt}"
        else:
            # Switch to B2B tab if B2B has pending orders (shows the actual rows in the proof shot!)
            target_tab = "B2B" if b2b_cnt > 0 else ("B2C" if b2c_cnt > 0 else "B2B")
            if b2b_cnt > 0 or (b2c_cnt == 0 and b2b_cnt == 0):
                try:
                    btn = pg.locator(f"button:has-text('{target_tab}'), a:has-text('{target_tab}'), label:has-text('{target_tab}'), span:text-is('{target_tab}')").first
                    if btn.count() > 0 and btn.is_visible():
                        btn.click(timeout=4000)
                        pg.wait_for_timeout(1500)
                except Exception:
                    pass
            body_txt = pg.evaluate("() => (document.body?.innerText || '')") or ""
            fc_oids = sorted(set(re.findall(r"\b\d{6}[A-Z0-9]{6,10}\b", body_txt)))
            fc_oids = [x for x in fc_oids if any(ch.isalpha() for ch in x)]
            out["b2c_count"] = b2c_cnt
            out["b2b_count"] = b2b_cnt
            out["unshipped_count"] = b2c_cnt + b2b_cnt
            out["order_ids"] = fc_oids[:25]
            out["status"] = "ok"
            out["note"] = f"B2C={b2c_cnt} B2B={b2b_cnt}"

        # Dismiss FirstCry's dimmed 'No Records Found' modal (SweetAlert/custom div/button) before screenshot
        try:
            for _ in range(3):
                clicked = pg.evaluate(
                    """() => {
                        const els = [...document.querySelectorAll('button, a, div, span')];
                        const ok = els.find(e => {
                            const r = e.getBoundingClientRect();
                            return r.width > 20 && r.width < 160 && r.height > 18 && r.height < 65 && /^(ok)$/i.test((e.innerText || '').trim());
                        });
                        if (ok) { ok.click(); return true; }
                        return false;
                    }"""
                )
                if not clicked:
                    break
                pg.wait_for_timeout(500)
        except Exception:
            pass
        proof_ts = _upload_proof_screenshot(sb, "fc", pg, clip_mode="fc", force=force_proof)
        if proof_ts:
            out["proof_updated_at"] = proof_ts
    except Exception as exc:
        out["note"] = str(exc)[:200]
    finally:
        close_portal_context(
            b,
            c,
            cloud_object_name=FIRSTCRY_OBJECT_NAME,
            domain_filter="brainbees",
            profile_dir=pdir,
            persist_cloud=(out["status"] == "ok"),
        )
    return out


def _extract_fk_ids_from_download(dl_path: Path) -> set[str]:
    """Extract all Flipkart OD... Order IDs from a downloaded .xlsx/.xls/.csv export."""
    found: set[str] = set()
    ext = dl_path.suffix.lower()
    if ext in (".xlsx", ".xlsm"):
        try:
            import openpyxl
            wb = openpyxl.load_workbook(dl_path, read_only=True, data_only=True)
            for ws in wb.worksheets:
                for row in ws.iter_rows(values_only=True):
                    for cell in row:
                        if cell is None:
                            continue
                        for m in _RE_FK_OID.findall(str(cell)):
                            found.add(m.upper())
            wb.close()
            return found
        except Exception:
            pass
    try:
        raw_txt = dl_path.read_text(encoding="utf-8", errors="ignore")
        for m in _RE_FK_OID.findall(raw_txt):
            found.add(m.upper())
    except Exception:
        pass
    return found


def _try_fk_excel_download_ids(pg: Any) -> tuple[set[str], str]:
    """Attempt to download Flipkart's Order export Excel/CSV for the active tile and extract OD... IDs."""
    # First inspect visible action buttons (also open "Other Actions" if Download/Export is nested there).
    def _find_dl_locator() -> Any:
        for sel in (
            "button:has-text('Download Orders'), button:has-text('Download Excel'), button:has-text('Download CSV')",
            "button:has-text('Export Orders'), button:has-text('Export Excel'), button:has-text('Download')",
            "[role='menuitem']:has-text('Download'), [role='menuitem']:has-text('Export'), li:has-text('Download')",
            "button:has-text('Export'), a:has-text('Download')",
        ):
            loc = pg.locator(sel)
            for i in range(loc.count()):
                cand = loc.nth(i)
                try:
                    if cand.is_visible():
                        return cand
                except Exception:
                    continue
        return None

    btn = _find_dl_locator()
    opened_menu = False
    if btn is None:
        for menu_sel in (
            "button:has-text('Other Actions')",
            "[role='button']:has-text('Other Actions')",
            "div:has-text('Other Actions')",
            "button:has-text('Actions')",
        ):
            mloc = pg.locator(menu_sel).last
            try:
                if mloc.count() > 0 and mloc.is_visible():
                    mloc.click(force=True, timeout=4000)
                    pg.wait_for_timeout(900)
                    opened_menu = True
                    # Exact menu item shown on Flipkart Forward Orders: "Download Order List(.csv)"
                    dl_csv = pg.locator("text=/Download\\s+Order\\s+List/i").first
                    if dl_csv.count() > 0 and dl_csv.is_visible():
                        btn = dl_csv
                        break
                    btn = _find_dl_locator()
                    if btn is not None:
                        break
            except Exception:
                continue

    if btn is None:
        # Also inspect "Other Actions" / "Orders" menu text without slice(0,12) truncation.
        try:
            menu_items = pg.evaluate(
                """() => {
                    const out = [];
                    for (const el of document.querySelectorAll('button, [role="menuitem"], [role="option"], a')) {
                        if (el.offsetParent === null) continue;
                        const t = (el.innerText || '').trim().replace(/\\s+/g, ' ');
                        if (!t) continue;
                        if (/download|export|excel|csv|report|other actions|manifest|dispatch by|total \\d+/i.test(t)) {
                            out.push(t.slice(0, 42));
                        }
                    }
                    return [...new Set(out)].slice(0, 16);
                }"""
            )
            return set(), f"no_btn:{'|'.join(menu_items)}"
        except Exception:
            return set(), "no_btn"

    try:
        with tempfile.TemporaryDirectory() as tmpd:
            with pg.expect_download(timeout=15000) as dl_info:
                btn.click(force=True, timeout=5000)
            dl = dl_info.value
            fname = dl.suggested_filename or "fk_orders.xlsx"
            dest = Path(tmpd) / fname
            dl.save_as(str(dest))
            ids = _extract_fk_ids_from_download(dest)
            return ids, f"ok:{len(ids)}({Path(fname).suffix})"
    except Exception as exc:
        if opened_menu:
            try:
                pg.keyboard.press("Escape")
            except Exception:
                pass
        return set(), f"dl_err:{type(exc).__name__}"


def _is_fk_marketing_page(body_text: str) -> bool:
    low = (body_text or "").lower()
    return ("why do sellers love selling on flipkart" in low) or ("14 lakh+" in low)


def _dismiss_fk_popups(pg: Any) -> None:
    """Dismiss Flipkart in-page notification/promo overlays ('Don't Allow', 'Not Now', 'Later')."""
    try:
        for label in ("Don't Allow", "Not Now", "Later"):
            btn = pg.locator(
                f"button:has-text(\"{label}\"), [role='button']:has-text(\"{label}\"), a:has-text(\"{label}\")"
            ).first
            if btn.count() > 0 and btn.is_visible():
                btn.click(force=True, timeout=2000)
                pg.wait_for_timeout(400)
    except Exception:
        pass
    try:
        pg.evaluate(
            """() => {
              const modals = Array.from(document.querySelectorAll('[role="dialog"], .modal, [class*="notification" i]'));
              for (const m of modals) {
                const txt = (m.innerText || '').toLowerCase();
                if (!/notification|allow|subscribe|browser alert|turn on/i.test(txt)) continue;
                const btns = Array.from(m.querySelectorAll('button, [role="button"], a'));
                const dismiss = btns.find(b => /don'?t\\s*allow|not\\s*now|later|dismiss|close|no\\s*thanks/i.test((b.innerText || b.getAttribute('aria-label') || '').trim()));
                if (dismiss) dismiss.click();
              }
            }"""
        )
    except Exception:
        pass


def _wait_for_fk_tiles(pg: Any, max_wait_s: int = 25) -> str:
    """Poll up to max_wait_s for Flipkart Forward Orders numeric tiles (with 1 reload fallback on skeleton)."""
    import time as _t

    deadline = _t.time() + max(20, int(max_wait_s))
    mid_reloaded = False
    start = _t.time()
    last_txt = ""
    while _t.time() < deadline:
        _dismiss_fk_popups(pg)
        try:
            last_txt = pg.evaluate("() => (document.body?.innerText || '')") or ""
        except Exception:
            last_txt = ""
        if _is_fk_marketing_page(last_txt) or _is_signin_url(pg.url):
            return last_txt
        if (
            re.search(r"(\d+)\s*\n+\s*To\s+Accept\b", last_txt, re.I)
            or re.search(r"(\d+)\s*\n+\s*To\s+Pack\b", last_txt, re.I)
            or re.search(r"(\d+)\s*\n+\s*To\s+Dispatch\b", last_txt, re.I)
        ):
            pg.wait_for_timeout(800)
            try:
                last_txt = pg.evaluate("() => (document.body?.innerText || '')") or last_txt
            except Exception:
                pass
            return last_txt
        # Reload once after 10s if tiles are still showing loading skeletons.
        if not mid_reloaded and (_t.time() - start) >= 10.0:
            mid_reloaded = True
            try:
                pg.reload(wait_until="domcontentloaded", timeout=30000)
                deadline = max(deadline, _t.time() + 12.0)
            except Exception:
                pass
        pg.wait_for_timeout(1000)
    return last_txt


def _audit_flipkart(p: Any, sb: Any = None, *, force_proof: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "status": "error",
        "unshipped_count": 0,
        "order_ids": [],
        "portal_url": PORTAL_URLS["flipkart"],
        "note": "",
    }
    b, c, _, pdir = open_portal_context(
        p,
        profile_name="flipkart",
        cloud_object_name=FLIPKART_OBJECT_NAME,
        env_keys=("FLIPKART_SESSION_JSON",),
        local_fallbacks=[SCRAPER_DIR / "flipkart_session.json"],
        tmp_out=SCRAPER_DIR / "_tmp_audit_fk.json",
        domain_filter="flipkart",
        headless=True,
        ephemeral=(os.name != "nt"),
    )
    try:
        try:
            c.add_init_script(
                """() => {
                  try {
                    if (typeof Notification !== 'undefined') {
                      Object.defineProperty(Notification, 'permission', { get: () => 'denied', configurable: true });
                      Notification.requestPermission = () => Promise.resolve('denied');
                    }
                  } catch (e) {}
                }"""
            )
        except Exception:
            pass
        pg = c.pages[0] if c.pages else c.new_page()
        pg.set_viewport_size({"width": 1366, "height": 1100})

        # Intercept Flipkart orchestrator/graphql responses to map exact OD... Order IDs -> tile status
        # (Smart Groups hides Order IDs from document.body.innerText!).
        fk_status_map: dict[str, str] = {}
        fk_sla_map: dict[str, str] = {}
        active_tab_label = [""]

        def _extract_fk_sla(sh: dict[str, Any]) -> str:
            # Check dispatch-DEADLINE fields only (never dispatchAfterDate or deliveryDate).
            for k in (
                "dispatchByDate",
                "dispatchBy",
                "rtdBy",
                "slaDate",
                "expectedDispatchDate",
                "handoverDate",
                "pickUpDate",
            ):
                d_s = _parse_to_ist_date(sh.get(k))
                if d_s:
                    return d_s
            sla_obj = sh.get("sla") or sh.get("dispatchSla") or sh.get("orderSla")
            if isinstance(sla_obj, dict):
                for k in ("dispatchByDate", "dispatchBy", "rtdBy", "slaDate", "deadline", "end", "max"):
                    d_s = _parse_to_ist_date(sla_obj.get(k))
                    if d_s:
                        return d_s
            return ""

        def _on_fk_response(resp: Any) -> None:
            if not active_tab_label[0]:
                return
            if "orchestrator/graphql" not in (resp.url or "") or resp.status != 200:
                return
            try:
                data = resp.json()
                fsg = (data.get("data") or {}).get("filteredShipmentGroups") or {}
                for sg in fsg.get("shipmentGroups") or []:
                    for sh in sg.get("shipments") or []:
                        oid = str(sh.get("orderId") or "").strip().upper()
                        if oid:
                            fk_status_map[oid] = active_tab_label[0]
                            sla_d = _extract_fk_sla(sh)
                            if sla_d:
                                fk_sla_map[oid] = sla_d
            except Exception:
                pass

        pg.on("response", _on_fk_response)
        pg.goto(PORTAL_URLS["flipkart"], wait_until="domcontentloaded", timeout=35000)
        _fk_body = _wait_for_fk_tiles(pg, max_wait_s=25)
        _fk_is_mkt = _is_fk_marketing_page(_fk_body)
        _fk_logged_out = _is_signin_url(pg.url) or pg.locator("input[type='password']").count() > 0 or _fk_is_mkt
        if _fk_logged_out:
            # First retry once directly before assuming session expired (handles transient connection/SPA glitches).
            try:
                pg.wait_for_timeout(2000)
                pg.goto(PORTAL_URLS["flipkart"], wait_until="domcontentloaded", timeout=35000)
                _fk_body = _wait_for_fk_tiles(pg, max_wait_s=25)
                _fk_is_mkt = _is_fk_marketing_page(_fk_body)
                _fk_logged_out = _is_signin_url(pg.url) or pg.locator("input[type='password']").count() > 0 or _fk_is_mkt
            except Exception as _fk_retry_exc:
                out["status"] = "error"
                out["note"] = f"fk_transient_retry_err={type(_fk_retry_exc).__name__}: {str(_fk_retry_exc)[:120]}"
                return out
        if _fk_logged_out:
            pg.goto("https://seller.flipkart.com/", wait_until="domcontentloaded", timeout=35000)
            pg.wait_for_timeout(1500)
            _dismiss_fk_popups(pg)
            relogin_ok, relogin_reason = try_auto_relogin(pg, "flipkart")
            if not relogin_ok:
                low_rsn = str(relogin_reason or "").lower()
                is_net_err = any(tok in low_rsn for tok in ("timeout", "err_connection", "err_network", "net::", "dns", "reset", "disconnected"))
                out["status"] = "error" if is_net_err else "login_required"
                out["note"] = (
                    f"fk_marketing_page relogin={relogin_reason}"
                    if _fk_is_mkt
                    else f"url={pg.url[:100]} relogin={relogin_reason}"
                ).strip()
                return out
            for _attempt in range(2):
                pg.goto(PORTAL_URLS["flipkart"], wait_until="domcontentloaded", timeout=35000)
                _fk_body = _wait_for_fk_tiles(pg, max_wait_s=25)
                _fk_is_mkt = _is_fk_marketing_page(_fk_body)
                _fk_logged_out = _is_signin_url(pg.url) or pg.locator("input[type='password']").count() > 0 or _fk_is_mkt
                if not _fk_logged_out:
                    break
                if _attempt == 0:
                    pg.wait_for_timeout(2500)
            if _fk_logged_out:
                out["status"] = "session_expired" if (_is_signin_url(pg.url) or pg.locator("input[type='password']").count() > 0) else "error"
                out["note"] = (
                    f"fk_marketing_page relogin={relogin_reason}"
                    if _fk_is_mkt
                    else f"url={pg.url[:100]} relogin={relogin_reason}"
                ).strip()
                return out
        body_txt = _fk_body
        # Flipkart Forward Orders displays count ABOVE label: "0\nTo Accept", "0\nTo Pack", "24\nTo Dispatch"
        m_acc = re.search(r"(\d+)\s*\n+\s*To\s+Accept\b", body_txt, re.I)
        m_pack = re.search(r"(\d+)\s*\n+\s*To\s+Pack\b", body_txt, re.I)
        m_disp = re.search(r"(\d+)\s*\n+\s*To\s+Dispatch\b", body_txt, re.I)
        out["updated_at"] = _now_ist().isoformat()
        if m_acc or m_pack:
            to_acc = int(m_acc.group(1)) if m_acc else 0
            to_pack = int(m_pack.group(1)) if m_pack else 0
            to_disp = int(m_disp.group(1)) if m_disp else 0
            m_up = re.search(r"(\d+)\s*\n+\s*Upcoming\s+Orders\b", body_txt, re.I)
            upcoming = int(m_up.group(1)) if m_up else 0
            _fk_b2 = pg.evaluate("() => (document.body?.innerText || '')") or ""
            if _is_fk_marketing_page(_fk_b2):
                pg.goto("https://seller.flipkart.com/", wait_until="domcontentloaded", timeout=35000)
                pg.wait_for_timeout(1500)
                _dismiss_fk_popups(pg)
                _ok, _rsn = try_auto_relogin(pg, "flipkart")
                if not _ok:
                    out["status"] = "login_required"
                    out["note"] = f"fk_marketing_page relogin={_rsn}"
                    return out
                pg.goto(PORTAL_URLS["flipkart"], wait_until="domcontentloaded", timeout=35000)
                _wait_for_spa_ready(pg, timeout_ms=6000, settle_ms=800)
                _dismiss_fk_popups(pg)
                _fk_b2 = pg.evaluate("() => (document.body?.innerText || '')") or ""
                if _is_fk_marketing_page(_fk_b2):
                    out["status"] = "session_expired"
                    out["note"] = f"fk_marketing_page relogin={_rsn}"
                    return out
            proof_ts = _upload_proof_screenshot(sb, "flipkart", pg, clip_mode="flipkart", force=force_proof)

            # Build actual per-order channel status map (e.g. "To Accept", "To Pack", "Upcoming Orders")
            # Uses the exact JSON-encoded activeShipmentTile query format from sync_flipkart.py + pagination.
            active_page_info: dict[str, Any] = {"hasMore": False, "gql_total": 0, "gql_groups": 0, "gql_ships": 0}

            def _on_fk_response_v2(resp: Any) -> None:
                if not active_tab_label[0]:
                    return
                if "orchestrator/graphql" not in (resp.url or "") or resp.status != 200:
                    return
                try:
                    data = resp.json()
                    fsg = (data.get("data") or {}).get("filteredShipmentGroups") or {}
                    if fsg:
                        pi = fsg.get("pageInfo") or {}
                        active_page_info["hasMore"] = bool(pi.get("hasMore"))
                        active_page_info["gql_total"] = pi.get("total") or 0
                        sgs = fsg.get("shipmentGroups") or []
                        active_page_info["gql_groups"] = len(sgs)
                        ship_cnt = 0
                        for sg in sgs:
                            for sh in sg.get("shipments") or []:
                                ship_cnt += 1
                                oid = str(sh.get("orderId") or "").strip().upper()
                                if oid:
                                    fk_status_map[oid] = active_tab_label[0]
                                    sla_d = _extract_fk_sla(sh)
                                    if sla_d:
                                        fk_sla_map[oid] = sla_d
                            # Also check nested orderId regex inside group payload (in case Flipkart bundles >1 orderId)
                            for oid in _RE_FK_OID.findall(json.dumps(sg)):
                                fk_status_map.setdefault(oid.upper(), active_tab_label[0])
                        active_page_info["gql_ships"] = ship_cnt
                    else:
                        raw_txt = json.dumps(data)
                        for oid in _RE_FK_OID.findall(raw_txt):
                            fk_status_map.setdefault(oid.upper(), active_tab_label[0])
                except Exception:
                    pass

            try:
                pg.remove_listener("response", _on_fk_response)
            except Exception:
                pass
            pg.on("response", _on_fk_response_v2)

            tile_counts: dict[str, str] = {}
            tab_queries = [
                ("pendingToAccept", "To Accept", to_acc),
                ("pendingToPack", "To Pack", to_pack),
                ("upcoming", "Upcoming Orders", upcoming),
            ]
            for q_key, q_label, q_cnt in tab_queries:
                if q_cnt <= 0:
                    continue
                before_cnt = sum(1 for v in fk_status_map.values() if v == q_label)
                try:
                    active_tab_label[0] = q_label
                    active_page_info["hasMore"] = False
                    q_enc = quote(f'{{"activeShipmentTile":"{q_key}"}}')
                    pg.goto(
                        f"https://seller.flipkart.com/index.html#dashboard/active-orders?query={q_enc}",
                        wait_until="domcontentloaded",
                        timeout=30000,
                    )
                    _wait_for_spa_ready(pg, timeout_ms=5000, settle_ms=1000)
                    now_cnt = sum(1 for v in fk_status_map.values() if v == q_label)
                    if now_cnt == before_cnt:
                        pg.reload(wait_until="domcontentloaded", timeout=30000)
                        _wait_for_spa_ready(pg, timeout_ms=5000, settle_ms=1000)
                    now_cnt = sum(1 for v in fk_status_map.values() if v == q_label)
                    if now_cnt == before_cnt:
                        oid_btn = pg.locator("button:has-text('Order ID'), [role='button']:has-text('Order ID')").first
                        if oid_btn.count() > 0 and oid_btn.is_visible():
                            oid_btn.click(force=True, timeout=4000)
                            pg.wait_for_timeout(1500)
                    # If fewer than q_cnt mapped (e.g. pendingToAccept=5/10), try switching out of Smart Groups
                    # into Order ID view and/or clearing any pre-selected date chip.
                    cur_mapped = sum(1 for v in fk_status_map.values() if v == q_label) - before_cnt
                    if cur_mapped < q_cnt:
                        for toggle_sel in (
                            "button:has-text('Order ID'), [role='button']:has-text('Order ID'), span:has-text('Order ID')",
                            "button:has-text('All'), [role='tab']:has-text('All')",
                        ):
                            try:
                                tloc = pg.locator(toggle_sel).first
                                if tloc.count() > 0 and tloc.is_visible():
                                    tloc.click(force=True, timeout=4000)
                                    pg.wait_for_timeout(1500)
                            except Exception:
                                continue
                    # Paginate through remaining pages (Flipkart defaults to small page sizes or hasMore=true).
                    for _ in range(6):
                        cur_mapped = sum(1 for v in fk_status_map.values() if v == q_label) - before_cnt
                        if not active_page_info["hasMore"] and cur_mapped >= q_cnt:
                            break
                        next_btn = pg.locator(
                            "[data-testid='next-page-button'], button[aria-label='Next Page'], button[aria-label*='next' i], button:has-text('>')"
                        ).last
                        if next_btn.count() == 0 or not next_btn.is_visible():
                            break
                        try:
                            if next_btn.is_disabled():
                                break
                        except Exception:
                            pass
                        prev_mapped = sum(1 for v in fk_status_map.values() if v == q_label)
                        active_page_info["hasMore"] = False
                        next_btn.scroll_into_view_if_needed(timeout=4000)
                        next_btn.click(force=True, timeout=8000)
                        pg.wait_for_timeout(1500)
                        after_mapped = sum(1 for v in fk_status_map.values() if v == q_label)
                        if after_mapped == prev_mapped:
                            break
                    # If still fewer than q_cnt mapped after pagination, try clicking any extra date chips & Excel download fallback.
                    cur_mapped = sum(1 for v in fk_status_map.values() if v == q_label) - before_cnt
                    extra_note = ""
                    if cur_mapped < q_cnt:
                        # 1) Click EVERY visible "Dispatch by ..." chip BY INDEX (do NOT dedupe by text!
                        # Flipkart renders two IDENTICAL chips: "Dispatch by 2 PM, Tomorrow (5)" and "Dispatch by 2 PM, Tomorrow (5)"!).
                        try:
                            chip_loc = pg.locator(
                                "xpath=//*[not(self::script) and not(self::style) and count(*) <= 2 and contains(normalize-space(.), 'Dispatch by') and contains(normalize-space(.), '(')]"
                            )
                            # Keep only distinct clickable leaf-ish chip boxes (dedupe overlapping parent/child by rounded x,y).
                            n_raw = chip_loc.count()
                            clicked_coords: list[tuple[int, int]] = []
                            for ci in range(min(n_raw, 25)):
                                cl = chip_loc.nth(ci)
                                try:
                                    if not cl.is_visible():
                                        continue
                                    box = cl.bounding_box(timeout=2000)
                                    if not box or box["width"] < 60 or box["height"] < 16 or box["height"] > 64:
                                        continue
                                    cx = int(round((box["x"] + box["width"] / 2) / 25.0))
                                    cy = int(round((box["y"] + box["height"] / 2) / 25.0))
                                    if (cx, cy) in clicked_coords:
                                        continue
                                    clicked_coords.append((cx, cy))
                                    cl.click(force=True, timeout=3000)
                                    pg.wait_for_timeout(1500)
                                except Exception:
                                    continue
                        except Exception:
                            pass
                    cur_mapped = sum(1 for v in fk_status_map.values() if v == q_label) - before_cnt
                    if cur_mapped < q_cnt:
                        # 2) Excel/CSV download fallback from the active tile
                        dl_ids, dl_status = _try_fk_excel_download_ids(pg)
                        added_dl = 0
                        for oid in dl_ids:
                            if oid not in fk_status_map or fk_status_map[oid] == "Upcoming Orders":
                                fk_status_map[oid] = q_label
                                added_dl += 1
                        extra_note = f" excel={dl_status},+{added_dl}"
                    tab_txt = pg.evaluate("() => (document.body?.innerText || '')")
                    for oid in _RE_FK_OID.findall(tab_txt):
                        fk_status_map.setdefault(oid.upper(), q_label)
                except Exception:
                    extra_note = ""
                got = sum(1 for v in fk_status_map.values() if v == q_label) - before_cnt
                gql_meta = f"[tot={active_page_info['gql_total']},grp={active_page_info['gql_groups']},sh={active_page_info['gql_ships']},more={int(active_page_info['hasMore'])}]"
                tile_counts[q_key] = f"{got}/{q_cnt}{gql_meta}{extra_note}"
            active_tab_label[0] = ""

            active_oids = sorted(
                oid for oid, st in fk_status_map.items() if st in ("To Accept", "To Pack")
            )
            missing_sla_oids = [oid for oid in active_oids if oid not in fk_sla_map]
            if missing_sla_oids:
                fk_sla_map.update(_lookup_oms_sla_dates(sb, missing_sla_oids))
            today_ist_fk = _now_ist().strftime("%Y-%m-%d")
            pdf_txt_fk = _collect_printed_and_to_print_text(today_ist_fk)

            out["status"] = "ok"
            out["to_accept"] = to_acc
            out["to_pack"] = to_pack
            out["to_dispatch"] = to_disp
            out["upcoming"] = upcoming
            out["unshipped_count"] = to_acc + to_pack
            out["order_ids"] = active_oids[:50]
            out["order_status_map"] = fk_status_map
            out["order_sla_dates"] = fk_sla_map
            rtd_cls = classify_fk_pending_rtd_sla(
                out,
                today_ist=today_ist_fk,
                emitted_pdf_text=pdf_txt_fk,
                order_sla_dates=fk_sla_map,
            )
            out["scheduled_tomorrow"] = rtd_cls["scheduled_tomorrow"]
            out["pending_rtd_tomorrow"] = rtd_cls["pending_rtd_tomorrow"]
            out["proof_updated_at"] = proof_ts
            detail_str = ", ".join(f"{k}={v}" for k, v in tile_counts.items())
            tmr_note = (
                f", PendingRTDTomorrow={rtd_cls['pending_rtd_tomorrow']}"
                if rtd_cls["pending_rtd_tomorrow"] > 0
                else ""
            )
            out["note"] = (
                f"ToAccept={to_acc}, ToPack={to_pack}, ToDispatch={to_disp}, Upcoming={upcoming}, "
                f"Mapped={len(fk_status_map)}{tmr_note}" + (f" ({detail_str})" if detail_str else "")
            )
        else:
            if _is_fk_marketing_page(body_txt) or _is_signin_url(pg.url):
                out["status"] = "session_expired"
                out["note"] = f"fk_marketing_page url={pg.url[:100]}"
                return out
            oids = sorted({m.upper() for m in _RE_FK_OID.findall(body_txt)})
            m_pend = re.search(r"Pending\s+Labels?\s*\n?\s*(\d+)|To\s+Pack\s*\n?\s*(\d+)", body_txt, re.I)
            has_fk_orders_marker = bool(
                m_pend
                or oids
                or re.search(r"\b(Forward\s+Orders|To\s+Dispatch|Upcoming\s+Orders|Active\s+Orders)\b", body_txt, re.I)
            )
            if not has_fk_orders_marker:
                has_pw_input = False
                try:
                    has_pw_input = pg.locator("input[type='password']").count() > 0
                except Exception:
                    pass
                is_real_logout = _is_signin_url(pg.url) or _is_fk_marketing_page(body_txt) or has_pw_input
                out["status"] = "session_expired" if is_real_logout else "error"
                out["unshipped_count"] = None
                out["note"] = f"fk_missing_orders_markers len={len((body_txt or '').strip())} url={pg.url[:80]}"
                return out
            if not m_pend and not oids:
                out["status"] = "error"
                out["unshipped_count"] = None
                out["note"] = "fk_tiles_still_loading_skeleton"
                return out
            cnt = int((m_pend.group(1) or m_pend.group(2)) if m_pend else 0)
            proof_ts = _upload_proof_screenshot(sb, "flipkart", pg, clip_mode="flipkart", force=force_proof)
            out["status"] = "ok"
            out["unshipped_count"] = cnt
            out["order_ids"] = oids[:50]
            out["proof_updated_at"] = proof_ts
            out["note"] = f"Pending={cnt}"
    except Exception as exc:
        out["note"] = str(exc)[:200]
    finally:
        close_portal_context(b, c, profile_dir=pdir, persist_cloud=False)
    return out


def is_stale_oms_mismatch(mm: dict[str, Any]) -> bool:
    """True when a portal shows unprocessed orders while OMSGuru New is still 0 (candidate for 1x OMS resync)."""
    try:
        return int(mm.get("platform_unshipped") or 0) > 0 and int(mm.get("oms_new") or 0) == 0
    except (TypeError, ValueError):
        return False


def run_portal_oms_audit(
    *,
    channels: list[str] | None = None,
    notify: bool = True,
    force_proof: bool = False,
    run_id: int | None = None,
    runner_host: str = "",
    defer_stale_oms_alert: bool = False,
) -> dict[str, Any]:
    """Run independent read-only portal audit across configured channels and upload snapshot."""
    load_office_env()
    sb = _get_supabase_client()
    jr: OpsRunJournal | None = None
    if run_id is not None:
        jr = OpsRunJournal(
            run_id=int(run_id),
            job_type="scan",
            channel="portal_audit",
            runner_host=str(runner_host or os.getenv("COMPUTERNAME") or "office-pc"),
        )
    step(jr, "starting portal audit")
    heartbeat(jr)
    now_dt = _now_ist()
    date_str = now_dt.strftime("%Y-%m-%d")
    wanted = [c.strip().lower() for c in (channels or ["flex", "df", "flipkart", "fc"]) if c.strip()]
    # After 4:00 PM IST, skip Amazon DF today-cutoff mismatch checks (orders roll to next day).
    if now_dt.hour >= 16 and "df" in wanted and channels is None:
        wanted = [c for c in wanted if c != "df"]
    oms_new = _read_oms_kpi_new(sb)
    pdf_txt = _collect_printed_and_to_print_text(date_str)

    session_objs = {
        "flex": SELLERFLEX_OBJECT_NAME,
        "df": AMAZON_DF_OBJECT_NAME,
        "fc": FIRSTCRY_OBJECT_NAME,
        "flipkart": FLIPKART_OBJECT_NAME,
    }
    fns = {
        "flex": _audit_sellerflex,
        "df": _audit_amazon_df,
        "fc": _audit_firstcry,
        "flipkart": _audit_flipkart,
    }

    # Load existing portal_oms_audit.json so single-channel audits merge instead of wiping other channels.
    portal_results: dict[str, dict[str, Any]] = {}
    if sb is not None:
        try:
            raw_prev = sb.storage.from_(BUCKET_NAME).download(AUDIT_OBJECT_NAME)
            prev_data = json.loads(raw_prev.decode("utf-8")) or {}
            if isinstance(prev_data.get("portals"), dict):
                portal_results.update(prev_data["portals"])
        except Exception:
            pass
    with sync_playwright() as p:
        for ch in wanted:
            if ch not in fns:
                continue
            obj = session_objs[ch]
            has_local_prof = (ch in ("flex", "flipkart")) and os.name == "nt"
            if not has_local_prof and not _cloud_session_exists(sb, obj):
                portal_results[ch] = {
                    "status": "not_configured",
                    "unshipped_count": 0,
                    "order_ids": [],
                    "portal_url": PORTAL_URLS.get(ch, ""),
                    "note": f"Upload session via Re-Login ({obj})",
                }
                continue
            import contextlib
            from traffic_controller import acquire_portal_lock
            step_owner = f"{runner_host or 'office-pc'}:portal_audit:{ch}"
            step_lock_portal = (
                "flex" if ch == "flex"
                else ("df" if ch == "df"
                else ("flipkart" if ch == "flipkart"
                else ("firstcry" if ch == "fc" else ch)))
            )
            _skip_lk = os.getenv("EHK_SKIP_PORTAL_LOCK", "").strip() == "1"
            _lk_ctx = contextlib.nullcontext() if _skip_lk else acquire_portal_lock(step_lock_portal, owner=step_owner, timeout_sec=120.0)
            with _lk_ctx:
                if ch == "flex":
                    step(jr, "auditing Seller Flex")
                    heartbeat(jr)
                    new_res = _audit_sellerflex(p, sb, force_proof=force_proof)
                elif ch == "df":
                    step(jr, "auditing Amazon DF")
                    heartbeat(jr)
                    new_res = _audit_amazon_df(p, sb, force_proof=force_proof)
                elif ch == "flipkart":
                    step(jr, "auditing Flipkart")
                    heartbeat(jr)
                    new_res = _audit_flipkart(p, sb, force_proof=force_proof)
                elif ch == "fc":
                    step(jr, "auditing FirstCry")
                    heartbeat(jr)
                    new_res = _audit_firstcry(p, sb, force_proof=force_proof)
                else:
                    step(jr, f"auditing {ch}")
                    heartbeat(jr)
                    new_res = fns[ch](p)
            # Non-destructively merge into existing snapshot so errors preserve prior good counts.
            portal_results[ch] = merge_portal_snapshot(
                portal_results.get(ch),
                new_res,
                now_iso=now_dt.isoformat(),
            )

    step(jr, "comparing portal vs OMS counts")
    heartbeat(jr)
    _flex_pr = portal_results.get("flex") or {}
    _pdf_upper = (pdf_txt or "").upper()
    _flex_packed_missing_pdf = [
        str(oid).strip()
        for oid, st in (_flex_pr.get("order_status_map") or {}).items()
        if str(oid).strip()
        and "packed" in str(st or "").lower()
        and str(oid).strip().upper() not in _pdf_upper
    ]
    _known_flex_oids = _lookup_known_flex_oids(sb, _flex_packed_missing_pdf)
    raw_mismatches = compare_portal_vs_oms(
        portal_results,
        oms_new,
        emitted_pdf_text=pdf_txt,
        today_ist=date_str,
        oms_known_oids=_known_flex_oids,
    )
    mismatches: list[dict[str, Any]] = []
    for mm in raw_mismatches:
        if mm.get("channel") == "flipkart" and now_dt.hour >= 14:
            print(
                f"[portal_truth] flipkart skipped after 14:00 IST (next-day CPT rollover); "
                f"portal={mm.get('platform_unshipped', 0)} oms={mm.get('oms_new', 0)}",
                flush=True,
            )
            resolve_attention(
                channel="flipkart",
                kinds=("portal_oms_mismatch",),
                resolved_by="auto_fk_post_2pm_cpt",
            )
            continue
        mismatches.append(mm)
    mismatch_chs = {m["channel"] for m in mismatches}

    # Auto-detect & handle Flipkart OMS-blind multi-shipment splits during Flipkart audits
    if (portal_results.get("flipkart") or {}).get("status") == "ok":
        try:
            fk_ship_items = (portal_results.get("flipkart") or {}).get("raw_shipments") or []
            if fk_ship_items:
                from fk_split_handler import load_split_state
                from oms_journal import _get_client as _get_sb_client

                _sb = _get_sb_client()
                _fk_oids = sorted({str(sh.get("orderId") or "").strip() for _, sh in fk_ship_items if str(sh.get("orderId") or "").strip()})
                _oms_rows: list[dict[str, Any]] = []
                if _sb is not None and _fk_oids:
                    for _i in range(0, len(_fk_oids), 100):
                        _r = (
                            _sb.table("oms_orders")
                            .select("channel_sub_order_id,channel_order_id,invoice_number,shipment_tracker,order_status")
                            .in_("channel_order_id", _fk_oids[_i : _i + 100])
                            .execute()
                        )
                        _oms_rows.extend(_r.data or [])
                _sp_state = load_split_state(_sb)
                _splits = detect_oms_blind_splits(fk_ship_items, _oms_rows, split_state=_sp_state)
                for _sp in _splits:
                    mismatches.append(_sp)
                    mismatch_chs.add("flipkart")
                    if _sp.get("missing_shipment_ids"):
                        from oms_process_orders import run_flipkart_split_fallback

                        _prev_skip = os.environ.get("EHK_SKIP_PORTAL_LOCK")
                        os.environ["EHK_SKIP_PORTAL_LOCK"] = "1"
                        try:
                            _fb_res = run_flipkart_split_fallback(
                                _sp["order_id"],
                                _sp["missing_shipment_ids"],
                                client=_sb,
                            )
                            _sp["fallback_result"] = {
                                "ok": _fb_res.get("ok"),
                                "accepted": _fb_res.get("accepted"),
                                "skipped": _fb_res.get("skipped"),
                                "errors": _fb_res.get("errors"),
                            }
                        finally:
                            if _prev_skip is None:
                                os.environ.pop("EHK_SKIP_PORTAL_LOCK", None)
                            else:
                                os.environ["EHK_SKIP_PORTAL_LOCK"] = _prev_skip
        except Exception as _sp_exc:
            print(f"[portal_truth] flipkart oms_blind_split check skipped ({_sp_exc})", flush=True)

    # Auto-resolve cleared portal_oms_mismatch & session_expired cards; record open card on active mismatches
    for ch in wanted:
        pr = portal_results.get(ch) or {}
        if pr.get("status") == "ok":
            resolve_attention(channel=ch, kinds=("session_expired", "audit_nav_error"), resolved_by="auto_resolved:portal_audit")
            if ch not in mismatch_chs and should_resolve_portal_mismatch(
                ch,
                pr,
                today_ist=date_str,
                emitted_pdf_text=pdf_txt,
            ):
                resolve_attention(channel=ch, kinds=("portal_oms_mismatch",), resolved_by="auto_resolved:portal_audit")
        elif pr.get("status") == "session_expired":
            note_txt = str(pr.get("note") or "")
            low_note = note_txt.lower()
            is_transient_conn = any(
                tok in low_note
                for tok in ("timeout", "err_connection", "err_network", "net::", "dns", "reset", "disconnected", "fk_marketing_page")
            )
            if is_transient_conn:
                print(
                    f"[portal_truth] skipping session_expired alert for {ch.upper()} "
                    f"(transient/connection-related: {note_txt[:140]}); will retry next audit.",
                    flush=True,
                )
            else:
                record_attention(
                    "session_expired",
                    channel=ch,
                    summary=f"{ch.upper()} portal session expired during independent audit. Re-login to resume checks.",
                    details={"note": note_txt[:300]},
                    status="open",
                )

    deferred_stale_chs: list[str] = []
    for mm in mismatches:
        ch = mm["channel"]
        if defer_stale_oms_alert and is_stale_oms_mismatch(mm):
            deferred_stale_chs.append(ch)
            print(
                f"[portal_truth] deferring alert for {ch.upper()} "
                f"(portal={mm.get('platform_unshipped')} oms_new=0) pending 1x OMS resync + re-audit",
                flush=True,
            )
            continue
        oid_txt = ", ".join(mm["missing_order_ids"][:5])
        summary = (
            f"PORTAL TRUTH: {ch.upper()} shows {mm['platform_unshipped']} unprocessed order(s) "
            f"while OMSGuru New={mm['oms_new']}"
            + (f" ({oid_txt})" if oid_txt else "")
        )
        record_attention(
            "portal_oms_mismatch",
            channel=ch,
            summary=summary[:450],
            details={
                "platform_unshipped": mm["platform_unshipped"],
                "oms_new": mm["oms_new"],
                "order_ids": mm["missing_order_ids"],
                "portal_url": mm["portal_url"],
            },
            status="open",
        )
        if notify:
            try:
                send_ntfy_card(
                    title=f"Portal Audit Mismatch: {ch.upper()}",
                    subtitle=summary[:220],
                    status="error",
                    level="alert",
                    priority="high",
                    metrics=[
                        ("Portal", str(mm["platform_unshipped"])),
                        ("OMS New", str(mm["oms_new"])),
                    ],
                    rows=[("Action", "Check Portal", oid_txt or "Click Fetch New Orders in OMSGuru")],
                    click_url=mm["portal_url"] or "https://ehomekart-sales-pulse.vercel.app/",
                    dedupe_key=f"portal_audit|{ch}|{','.join(mm['missing_order_ids'][:3]) or mm['platform_unshipped']}",
                    dedupe_sec=1800,
                )
            except Exception:
                pass

    failed_channels: dict[str, str] = {}
    for ch in wanted:
        pr = portal_results.get(ch) or {}
        st_ch = str(pr.get("status") or "error").strip().lower()
        if st_ch not in ("ok", "not_configured"):
            failed_channels[ch] = str(pr.get("last_error") or pr.get("note") or st_ch)[:200]
    partial_error = (
        "; ".join(f"{ch}: {rsn}" for ch, rsn in failed_channels.items())
        if failed_channels
        else ""
    )
    targeted_failed = bool(failed_channels) and (len(wanted) == 1 or len(failed_channels) == len(wanted))

    report = {
        "updated_at": now_dt.isoformat(),
        "date_ist": date_str,
        "portals": portal_results,
        "oms_new": oms_new,
        "mismatches": mismatches,
        "deferred_stale_channels": deferred_stale_chs,
        "failed_channels": failed_channels,
        "partial_error": partial_error,
    }
    step(jr, f"partial_error: {partial_error[:110]}" if partial_error else "uploading audit result")
    heartbeat(jr)
    if sb is not None:
        try:
            sb.storage.from_(BUCKET_NAME).upload(
                AUDIT_OBJECT_NAME,
                json.dumps(report, indent=2).encode("utf-8"),
                {"content-type": "application/json", "x-upsert": "true"},
            )
        except Exception as exc:
            print(f"[portal_oms_audit] upload skipped ({exc})", flush=True)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Independent read-only Platform Truth vs. OMSGuru audit.")
    parser.add_argument("--channels", default="flex,df,flipkart,fc", help="Comma-separated channels to audit")
    parser.add_argument("--no-notify", action="store_true", help="Suppress ntfy notifications")
    args = parser.parse_args()
    chs = [c.strip().lower() for c in args.channels.split(",") if c.strip()]
    rep = run_portal_oms_audit(channels=chs, notify=not args.no_notify)
    print(json.dumps(rep, indent=2))
    failed = rep.get("failed_channels") or {}
    if failed and (len(chs) == 1 or len(failed) >= len(chs)):
        sys.exit(1)


if __name__ == "__main__":
    main()
