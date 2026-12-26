"""
asin_health_scan.py - Amazon.in ASIN Health, Buy Box & 3-Pincode Delivery Scanner.

Design goals:
  - Amazon.in ONLY.
  - RAM-safe for an 8 GB PC: single Playwright browser context, closes each page
    between ASINs, polite randomized delays.
  - 3 pincode switches TOTAL per run (one pass per pincode across the target ASINs).
  - Incremental upserts into `public.asin_health_snapshots` so partial progress is saved.
  - NO ntfy alerts.
  - Lowest priority job (`type='scan', channel='asin_health_scan', priority=5`).

Usage:
  py scraper/asin_health_scan.py --scan-type hero
  py scraper/asin_health_scan.py --scan-type full
  py scraper/asin_health_scan.py --scan-type hero --dry-run
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import random
import re
import sys
import time
from typing import Any, Sequence

SCRAPER_DIR = Path(__file__).resolve().parent
ROOT_DIR = SCRAPER_DIR.parent
if str(SCRAPER_DIR) not in sys.path:
    sys.path.insert(0, str(SCRAPER_DIR))

IST = timezone(timedelta(hours=5, minutes=30))

DEFAULT_PINCODES: list[dict[str, str]] = [
    {"label": "Delhi", "pin": "110008"},
    {"label": "Mumbai", "pin": "400001"},
    {"label": "Bangalore", "pin": "560001"},
]
DEFAULT_OUR_SELLER_NAMES: list[str] = ["ARK Traders", "eHomeKart", "RK World Infocom Pvt Ltd"]
DEFAULT_HERO_COUNT = 100

_ASIN_STRICT_RE = re.compile(r"\b(B0[A-Z0-9]{8})\b", re.IGNORECASE)
_ASIN_LOOSE_RE = re.compile(r"^[A-Z0-9]{10}$", re.IGNORECASE)
_PRICE_RE = re.compile(r"(?:₹|Rs\.?|INR)?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)", re.IGNORECASE)
_PIN_RE = re.compile(r"^\d{6}$")

_MONTH_MAP: dict[str, int] = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

_DATE_DAY_MONTH_RE = re.compile(
    r"\b(\d{1,2})\s*(?:st|nd|rd|th)?\s+"
    r"(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t|tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\b",
    re.IGNORECASE,
)
_DATE_MONTH_DAY_RE = re.compile(
    r"\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t|tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
    r"\s+(\d{1,2})(?:st|nd|rd|th)?\b",
    re.IGNORECASE,
)
_IN_N_DAYS_RE = re.compile(r"\bin\s+(\d{1,2})(?:\s*[-–to]+\s*\d{1,2})?\s+days?\b", re.IGNORECASE)


def _now_ist() -> datetime:
    return datetime.now(IST)


def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_text(val: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(val or "").lower()).strip()


def normalize_pincodes(raw: Any) -> list[dict[str, str]]:
    """Return exactly 3 validated {label, pin} entries, filling defaults if needed."""
    out: list[dict[str, str]] = []
    if isinstance(raw, list):
        for idx, item in enumerate(raw[:3]):
            if isinstance(item, dict):
                pin = re.sub(r"\D", "", str(item.get("pin") or ""))[:6]
                label = str(item.get("label") or "").strip() or DEFAULT_PINCODES[idx]["label"]
                if _PIN_RE.match(pin):
                    out.append({"label": label[:32], "pin": pin})
                else:
                    out.append(dict(DEFAULT_PINCODES[idx]))
            elif isinstance(item, str) and _PIN_RE.match(item.strip()):
                out.append({"label": DEFAULT_PINCODES[idx]["label"], "pin": item.strip()})
    while len(out) < 3:
        out.append(dict(DEFAULT_PINCODES[len(out)]))
    return out[:3]


def normalize_seller_names(raw: Any) -> list[str]:
    if isinstance(raw, list):
        cleaned = [str(x).strip() for x in raw if str(x or "").strip()]
        if cleaned:
            return cleaned[:20]
    if isinstance(raw, str) and raw.strip():
        cleaned = [x.strip() for x in raw.split(",") if x.strip()]
        if cleaned:
            return cleaned[:20]
    return list(DEFAULT_OUR_SELLER_NAMES)


_JUNK_SELLER_RE = re.compile(
    r"^(?:learn\s+more(?:\s+about\s+the\s+seller)?|details|see\s+details|gift\s+options|secure\s+transaction|ships\s+from\b.*)$",
    re.IGNORECASE,
)


def clean_seller_name(raw: Any) -> str:
    """Normalize a scraped Buy Box seller string and reject Amazon tooltip links."""
    s = re.sub(r"\s+", " ", str(raw or "")).strip()
    if not s:
        return ""
    s = re.sub(r"^sold\s+by\s+", "", s, flags=re.IGNORECASE).strip(" .:")
    if not s or _JUNK_SELLER_RE.match(s) or "learn more about the seller" in s.lower():
        return ""
    return s[:120]


def is_our_seller(seller_name: str, our_seller_names: Sequence[str] | None = None) -> bool | None:
    """Return True if Buy Box seller matches any configured seller name, False if other, None if unknown."""
    norm_seller = _normalize_text(clean_seller_name(seller_name))
    if not norm_seller:
        return None
    names = our_seller_names if our_seller_names is not None else DEFAULT_OUR_SELLER_NAMES
    for candidate in names:
        norm_cand = _normalize_text(candidate)
        if not norm_cand:
            continue
        if norm_cand == norm_seller or norm_cand in norm_seller:
            return True
    return False


def parse_price_inr(raw_text: str) -> float | None:
    s = str(raw_text or "").strip()
    if not s:
        return None
    m = _PRICE_RE.search(s)
    if not m:
        return None
    try:
        val = float(m.group(1).replace(",", ""))
        return round(val, 2) if val > 0 else None
    except ValueError:
        return None


def parse_delivery_days(raw_text: str, today_ist: date | None = None) -> tuple[int | None, str]:
    """Parse an Amazon.in delivery promise string into (days_from_today, cleaned_text)."""
    cleaned = re.sub(r"\s+", " ", str(raw_text or "")).strip()
    if not cleaned:
        return None, ""
    ref = today_ist or _now_ist().date()
    low = cleaned.lower()

    if "currently unavailable" in low or "out of stock" in low:
        return None, cleaned[:120]
    if "same day" in low or "today" in low:
        return 0, cleaned[:120]
    if "tomorrow" in low:
        return 1, cleaned[:120]

    m_in = _IN_N_DAYS_RE.search(cleaned)
    if m_in:
        try:
            d_val = int(m_in.group(1))
            if 0 <= d_val <= 60:
                return d_val, cleaned[:120]
        except ValueError:
            pass

    day_num: int | None = None
    month_num: int | None = None

    m_dm = _DATE_DAY_MONTH_RE.search(cleaned)
    if m_dm:
        day_num = int(m_dm.group(1))
        month_num = _MONTH_MAP.get(m_dm.group(2).lower())
    else:
        m_md = _DATE_MONTH_DAY_RE.search(cleaned)
        if m_md:
            month_num = _MONTH_MAP.get(m_md.group(1).lower())
            day_num = int(m_md.group(2))

    if day_num is not None and month_num is not None and 1 <= day_num <= 31:
        year = ref.year
        try:
            target = date(year, month_num, day_num)
        except ValueError:
            return None, cleaned[:120]
        delta = (target - ref).days
        # Handle year rollover (e.g. Dec 25 -> Jan 3)
        if delta < -180:
            try:
                target = date(year + 1, month_num, day_num)
                delta = (target - ref).days
            except ValueError:
                return None, cleaned[:120]
        if 0 <= delta <= 90:
            return delta, cleaned[:120]

    return None, cleaned[:120]


def _extract_asin_candidate(*values: Any) -> str:
    for v in values:
        s = str(v or "").strip()
        if not s:
            continue
        m = _ASIN_STRICT_RE.search(s)
        if m:
            return m.group(1).upper()
    for v in values:
        s = str(v or "").strip().upper()
        if _ASIN_LOOSE_RE.match(s) and any(ch.isalpha() for ch in s) and any(ch.isdigit() for ch in s):
            return s
    return ""


def _is_amazon_channel(channel_name: str) -> bool:
    ch = str(channel_name or "").lower()
    return "amazon" in ch or "amz" in ch or "sellerflex" in ch or "seller flex" in ch


def _is_cancelled_or_returned(status: str) -> bool:
    s = str(status or "").lower()
    return any(tok in s for tok in ("cancel", "return", "rto", "refund"))


def rank_hero_asins(
    orders: Sequence[dict[str, Any]],
    asin_by_sku: dict[str, str] | None = None,
    inventory_rows: Sequence[dict[str, Any]] | None = None,
    *,
    hero_count: int = DEFAULT_HERO_COUNT,
    days: int = 30,
    now_ist: datetime | None = None,
) -> list[dict[str, Any]]:
    """Rank Amazon.in ASINs by recent 30-day revenue (tie-break: units, then ASIN).

    Returns list of dicts with: asin, sku, title, revenue_30d, units_30d, is_hero, hero_rank.
    """
    ref_dt = now_ist or _now_ist()
    cutoff_dt = ref_dt - timedelta(days=max(days, 1))
    sku_lookup: dict[str, str] = {}
    if asin_by_sku:
        for k, v in asin_by_sku.items():
            kk = str(k or "").strip().upper()
            vv = str(v or "").strip().upper()
            if kk and vv:
                sku_lookup[kk] = vv

    stats: dict[str, dict[str, Any]] = {}

    # Seed from Seller Central inventory so 0-sale active/suppressed ASINs remain visible in full scans
    for inv in inventory_rows or []:
        asin = _extract_asin_candidate(inv.get("asin"))
        if not asin:
            continue
        sku = str(inv.get("sku") or "").strip()
        if sku and sku.upper() not in sku_lookup:
            sku_lookup[sku.upper()] = asin
        stats.setdefault(
            asin,
            {
                "asin": asin,
                "sku": sku,
                "title": str(inv.get("title") or "").strip(),
                "revenue_30d": 0.0,
                "units_30d": 0,
                "sc_status": str(inv.get("status") or "").strip(),
                "suppression_reason": str(inv.get("suppression_reason") or "").strip(),
            },
        )

    for ord_row in orders or []:
        if not isinstance(ord_row, dict):
            continue
        if not _is_amazon_channel(str(ord_row.get("channel_name") or "")):
            continue
        if _is_cancelled_or_returned(str(ord_row.get("order_status") or "")):
            continue
        raw_dt = ord_row.get("order_date")
        if raw_dt:
            try:
                odt = datetime.fromisoformat(str(raw_dt).replace("Z", "+00:00"))
                if odt.tzinfo is None:
                    odt = odt.replace(tzinfo=timezone.utc)
                if odt.astimezone(IST) < cutoff_dt:
                    continue
            except ValueError:
                pass

        listing_sku = str(ord_row.get("listing_sku_code") or "").strip()
        product_sku = str(ord_row.get("product_sku_code") or "").strip()
        base_sku = product_sku.split("|")[0].strip() if "|" in product_sku else product_sku
        channel_sku_raw = str(ord_row.get("channel_sku_raw") or "").strip()

        asin = (
            sku_lookup.get(listing_sku.upper())
            or sku_lookup.get(channel_sku_raw.upper())
            or sku_lookup.get(product_sku.upper())
            or sku_lookup.get(base_sku.upper())
            or _extract_asin_candidate(ord_row.get("asin"), listing_sku, channel_sku_raw, product_sku)
        )
        if not asin:
            continue

        try:
            qty = max(int(float(ord_row.get("qty") or 0)), 0)
        except (TypeError, ValueError):
            qty = 0
        try:
            pack_qty = max(int(float(ord_row.get("pack_qty") or 1)), 1)
        except (TypeError, ValueError):
            pack_qty = 1
        units = qty * pack_qty
        try:
            rev = max(float(ord_row.get("total") or 0.0), 0.0)
        except (TypeError, ValueError):
            rev = 0.0

        rec = stats.setdefault(
            asin,
            {
                "asin": asin,
                "sku": base_sku or listing_sku,
                "title": str(ord_row.get("product_name") or "").strip(),
                "revenue_30d": 0.0,
                "units_30d": 0,
                "sc_status": "",
                "suppression_reason": "",
            },
        )
        if not rec["sku"] and (base_sku or listing_sku):
            rec["sku"] = base_sku or listing_sku
        if not rec["title"] and ord_row.get("product_name"):
            rec["title"] = str(ord_row.get("product_name")).strip()
        rec["revenue_30d"] = round(rec["revenue_30d"] + rev, 2)
        rec["units_30d"] += units

    ranked = sorted(
        stats.values(),
        key=lambda r: (-r["revenue_30d"], -r["units_30d"], r["asin"]),
    )
    cap = max(int(hero_count or DEFAULT_HERO_COUNT), 1)
    for idx, rec in enumerate(ranked, start=1):
        rec["is_hero"] = idx <= cap
        rec["hero_rank"] = idx if idx <= cap else None
    return ranked


def _parse_iso_date(date_str: str | None) -> date | None:
    s = str(date_str or "").strip()
    if not s:
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def is_hero_scan_due(
    now_ist: datetime,
    last_hero_run_date_ist: str | None = None,
    *,
    schedule_hour: int = 6,
) -> bool:
    """Alternate-day Hero Top 100 schedule at 06:00 IST (06:00-07:59 window)."""
    if not (schedule_hour <= now_ist.hour < schedule_hour + 2):
        return False
    today = now_ist.date()
    last_dt = _parse_iso_date(last_hero_run_date_ist)
    if last_dt is not None:
        return (today - last_dt).days >= 2
    return (today.toordinal() % 2) == 0


def is_full_scan_due(
    now_ist: datetime,
    last_full_run_date_ist: str | None = None,
    *,
    schedule_hour: int = 4,
) -> bool:
    """Weekly full scan every Sunday at 04:00 IST (04:00-05:59 window)."""
    if now_ist.weekday() != 6:  # Sunday
        return False
    if not (schedule_hour <= now_ist.hour < schedule_hour + 2):
        return False
    today = now_ist.date()
    last_dt = _parse_iso_date(last_full_run_date_ist)
    if last_dt is not None and last_dt >= today:
        return False
    return True


def get_weekly_cohort_for_date(now_ist: datetime) -> str:
    """Map IST weekday to weekly 02:00 AM rotation cohort:
      - Mon(0), Wed(2), Fri(4): 'hero_1_50' (ranks 1-50, 3 pincodes)
      - Tue(1), Thu(3), Sat(5): 'hero_51_100' (ranks 51-100, 3 pincodes)
      - Sun(6): 'full' (all ASINs, Pin-1-only)
    """
    wd = now_ist.weekday()
    if wd == 6:
        return "full"
    if wd in (0, 2, 4):
        return "hero_1_50"
    return "hero_51_100"


def get_cohort_slice(cohort: str | None) -> tuple[str, int, int | None]:
    """Return (scan_type, hero_offset, hero_limit) for a cohort key."""
    c = str(cohort or "").strip().lower()
    if c == "hero_1_50":
        return "hero", 0, 50
    if c == "hero_51_100":
        return "hero", 50, 50
    if c == "full":
        return "full", 0, None
    return "hero", 0, None


def should_enqueue_scheduled_asin_scan(
    now_ist: datetime,
    last_hero_run_date_ist: str | None = None,
    last_full_run_date_ist: str | None = None,
    *,
    schedule_hour: int = 2,
) -> tuple[str | None, str | None]:
    """Return (cohort, slot_key) if the daily 02:00 IST rotating ASIN health scan is due."""
    if not (schedule_hour <= now_ist.hour < schedule_hour + 2):
        return None, None
    day_s = now_ist.strftime("%Y-%m-%d")
    today = now_ist.date()
    cohort = get_weekly_cohort_for_date(now_ist)
    if cohort == "full":
        last_dt = _parse_iso_date(last_full_run_date_ist)
        if last_dt is not None and last_dt >= today:
            return None, None
        return "full", f"asin_health|full|{day_s}"
    last_dt = _parse_iso_date(last_hero_run_date_ist)
    if last_dt is not None and last_dt >= today:
        return None, None
    return cohort, f"asin_health|{cohort}|{day_s}"


def _get_supabase_client():
    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        return None
    from supabase import create_client

    return create_client(url, key)


def load_config(client: Any) -> dict[str, Any]:
    defaults = {
        "pincodes": [dict(p) for p in DEFAULT_PINCODES],
        "hero_count": DEFAULT_HERO_COUNT,
        "hero_schedule": "alternate_days",
        "full_schedule": "sunday",
        "our_seller_names": list(DEFAULT_OUR_SELLER_NAMES),
    }
    if client is None:
        return defaults
    try:
        res = client.table("asin_health_config").select("*").eq("id", 1).limit(1).execute()
        row = res.data[0] if res.data else None
        if isinstance(row, dict):
            return {
                "pincodes": normalize_pincodes(row.get("pincodes")),
                "hero_count": max(1, min(500, int(row.get("hero_count") or DEFAULT_HERO_COUNT))),
                "hero_schedule": str(row.get("hero_schedule") or "alternate_days"),
                "full_schedule": str(row.get("full_schedule") or "sunday"),
                "our_seller_names": normalize_seller_names(row.get("our_seller_names")),
            }
    except Exception as exc:
        print(f"[asin_health] config load fallback ({exc})", flush=True)
    return defaults


def _fetch_recent_amazon_orders(client: Any, days: int = 30) -> list[dict[str, Any]]:
    cutoff_iso = (datetime.now(timezone.utc) - timedelta(days=days + 1)).isoformat()
    out: list[dict[str, Any]] = []
    page_size = 1000
    for offset in range(0, 15000, page_size):
        res = (
            client.table("oms_orders")
            .select(
                "channel_name,order_status,order_date,product_sku_code,listing_sku_code,channel_sku_raw,"
                "product_name,qty,pack_qty,total"
            )
            .gte("order_date", cutoff_iso)
            .order("order_date", desc=True)
            .range(offset, offset + page_size - 1)
            .execute()
        )
        rows = res.data or []
        out.extend(rows)
        if len(rows) < page_size:
            break
    return out


def _fetch_sku_mapping_asins(client: Any) -> dict[str, str]:
    """Load MSKU -> ASIN pairs from public.sku_mapping so Seller Central/Flex orders rank accurately."""
    mapping: dict[str, str] = {}
    if client is None:
        return mapping
    for offset in range(0, 6000, 1000):
        res = (
            client.table("sku_mapping")
            .select("channel_sku,fsn")
            .range(offset, offset + 999)
            .execute()
        )
        rows = res.data or []
        for r in rows:
            fsn = str(r.get("fsn") or "").strip().upper()
            csku = str(r.get("channel_sku") or "").strip().upper()
            if _ASIN_STRICT_RE.fullmatch(fsn) and csku:
                mapping[csku] = fsn
        if len(rows) < 1000:
            break
    return mapping


def _scrape_seller_central_inventory(context: Any) -> list[dict[str, Any]]:
    """Best-effort fetch of Seller Central Manage Inventory ASINs + suppressed statuses."""
    items: list[dict[str, Any]] = []
    page = None
    try:
        page = context.new_page()
        page.set_default_timeout(20000)
        for url, default_status in (
            ("https://sellercentral.amazon.in/inventory/view/suppressed", "suppressed"),
            ("https://sellercentral.amazon.in/inventory/view/active", "active"),
            ("https://sellercentral.amazon.in/inventory/view/inactive", "inactive"),
        ):
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=25000)
                time.sleep(random.uniform(2.0, 3.5))
                if "signin" in page.url.lower() or "ap/signin" in page.url.lower():
                    print("[asin_health] Seller Central session not signed in; using catalog/storefront fallback.", flush=True)
                    break
                extracted = page.evaluate(
                    """() => {
                        const out = [];
                        const rows = document.querySelectorAll('[data-testid*="listing"], tr[data-sku], .mt-row');
                        for (const r of rows) {
                            const txt = (r.innerText || '').trim();
                            const m = txt.match(/\\b(B0[A-Z0-9]{8})\\b/i);
                            if (!m) continue;
                            const skuEl = r.querySelector('[data-testid*="sku"], a[href*="sku="]');
                            const titleEl = r.querySelector('[data-testid*="title"], a[href*="/dp/"]');
                            const reasonEl = r.querySelector('[data-testid*="reason"], [data-testid*="issue"]');
                            out.push({
                                asin: m[1].toUpperCase(),
                                sku: (skuEl ? skuEl.innerText : r.getAttribute('data-sku') || '').trim(),
                                title: (titleEl ? titleEl.innerText : '').trim().slice(0, 160),
                                suppression_reason: (reasonEl ? reasonEl.innerText : '').trim().slice(0, 160),
                            });
                        }
                        return out;
                    }"""
                )
                for row in extracted or []:
                    items.append({**row, "status": default_status})
            except Exception as inner_exc:
                print(f"[asin_health] SC inventory view skipped ({url}): {inner_exc}", flush=True)
    finally:
        if page is not None:
            try:
                page.close()
            except Exception:
                pass
    return items


def _set_amazon_pincode(context: Any, pin: str) -> bool:
    """Set delivery pincode ONCE for the entire pass on amazon.in."""
    page = None
    try:
        page = context.new_page()
        page.set_default_timeout(20000)
        page.goto("https://www.amazon.in/", wait_until="domcontentloaded", timeout=25000)
        time.sleep(random.uniform(1.5, 2.5))
        trigger = page.locator("#nav-global-location-popover-link, #glow-ingress-block").first
        if trigger.count() == 0:
            return False
        trigger.click(timeout=8000)
        inp = page.locator("#GLUXZipUpdateInput").first
        inp.wait_for(state="visible", timeout=10000)
        inp.fill(str(pin))
        apply_btn = page.locator("#GLUXZipUpdate input[type='submit'], #GLUXZipUpdate").first
        apply_btn.click(timeout=8000)
        time.sleep(random.uniform(1.5, 2.5))
        return True
    except Exception as exc:
        print(f"[asin_health] pincode switch to {pin} failed ({exc})", flush=True)
        return False
    finally:
        if page is not None:
            try:
                page.close()
            except Exception:
                pass


def _extract_dp_info(page: Any, *, capture_buy_box: bool = True) -> dict[str, Any]:
    return page.evaluate(
        """(captureBB) => {
            const getText = (sel) => {
                const el = document.querySelector(sel);
                return el ? (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim() : '';
            };
            const title = getText('#productTitle');
            const avail = getText('#availability');
            const delivery =
                getText('#mir-layout-DELIVERY_BLOCK-slot-PRIMARY_DELIVERY_MESSAGE_LARGE') ||
                getText('#deliveryBlockMessage') ||
                getText('#ddmDeliveryMessage') ||
                getText('[data-csa-c-content-id="DEXUnifiedCXPDM"]');

            let priceText = '';
            let sellerText = '';
            if (captureBB) {
                priceText =
                    getText('#corePriceDisplay_desktop_feature_div .a-price .a-offscreen') ||
                    getText('#corePrice_desktop .a-price .a-offscreen') ||
                    getText('.a-price .a-offscreen') ||
                    getText('#priceblock_ourprice') ||
                    getText('#priceblock_dealprice');
                const isJunkSeller = (txt) => {
                    const t = (txt || '').replace(/\\s+/g, ' ').trim();
                    if (!t) return true;
                    const low = t.toLowerCase();
                    return (
                        low.includes('learn more about the seller') ||
                        low === 'learn more' ||
                        low === 'details' ||
                        low === 'see details' ||
                        low === 'secure transaction' ||
                        low.startsWith('gift options') ||
                        low.startsWith('ships from')
                    );
                };
                const cleanSeller = (txt) => (txt || '').replace(/\\s+/g, ' ').trim().replace(/^sold\\s+by\\s+/i, '').replace(/[.:\\s]+$/, '');
                const pickSeller = (sels) => {
                    for (const sel of sels) {
                        const nodes = document.querySelectorAll(sel);
                        for (const el of nodes) {
                            const raw = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
                            const c = cleanSeller(raw);
                            if (c && !isJunkSeller(c)) return c;
                        }
                    }
                    // Fallback: scan Buy Box list/link items starting with "Sold by ..."
                    const bbNodes = document.querySelectorAll('#buybox a, #buybox li, #desktop_buybox a, #desktop_buybox li, #newAccordionRow_0 a, #newAccordionRow_0 li, #sellerProfileTriggerId');
                    for (const el of bbNodes) {
                        const raw = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
                        if (/^sold\\s+by\\s+/i.test(raw)) {
                            const c = cleanSeller(raw);
                            if (c && !isJunkSeller(c)) return c;
                        }
                    }
                    return '';
                };
                sellerText = pickSeller([
                    '#sellerProfileTriggerId',
                    '[tabular-attribute-name="Sold by"] .tabular-buybox-text',
                    '#merchantInfoFeature_feature_div .offer-display-feature-text-message',
                    '#merchant-info a',
                    '#merchant-info',
                ]);
            }
            return { title, avail, delivery, priceText, sellerText };
        }""",
        capture_buy_box,
    )


PREV_SNAPSHOTS_OBJECT = "asin_health_prev_snapshots.json"
STORAGE_BUCKET = "bot-sessions"


def get_active_pincodes_for_scan(
    scan_type: str,
    pincodes: Sequence[dict[str, str]],
) -> list[dict[str, str]]:
    """Hero scans check all 3 pincodes; full catalog scans check Pin 1 only (~3x faster)."""
    pins = list(pincodes or [])[:3]
    if str(scan_type or "hero").strip().lower() == "full":
        return pins[:1]
    return pins


def normalize_seller_display(raw: Any) -> str:
    """Return cleaned Buy Box seller name, or 'Unknown Seller' for empty/tooltip strings."""
    cleaned = clean_seller_name(raw)
    return cleaned if cleaned else "Unknown Seller"


def _save_prev_snapshots_to_storage(client: Any, existing_snaps: dict[str, dict[str, Any]]) -> None:
    """Persist real previous snapshot values into Storage (merged, skipping blank rows)."""
    if client is None or not existing_snaps:
        return
    compact: dict[str, dict[str, Any]] = {}
    try:
        raw_prev = client.storage.from_(STORAGE_BUCKET).download(PREV_SNAPSHOTS_OBJECT)
        if raw_prev:
            loaded = json.loads(raw_prev.decode("utf-8"))
            if isinstance(loaded, dict):
                for k, v in loaded.items():
                    if isinstance(v, dict) and (v.get("buy_box_price") is not None or v.get("delivery_pin_1_days") is not None):
                        compact[str(k).upper()] = v
    except Exception:
        pass
    for asin, s in existing_snaps.items():
        if not asin:
            continue
        if s.get("buy_box_price") is None and s.get("delivery_pin_1_days") is None:
            continue
        compact[str(asin).upper()] = {
            "buy_box_price": s.get("buy_box_price"),
            "buy_box_seller": s.get("buy_box_seller") or "",
            "buy_box_ours": s.get("buy_box_ours"),
            "status": s.get("status") or "",
            "delivery_pin_1_days": s.get("delivery_pin_1_days"),
            "delivery_pin_2_days": s.get("delivery_pin_2_days"),
            "delivery_pin_3_days": s.get("delivery_pin_3_days"),
            "scanned_at": s.get("scanned_at") or "",
        }
    if not compact:
        return
    try:
        payload = json.dumps(compact, ensure_ascii=False).encode("utf-8")
        client.storage.from_(STORAGE_BUCKET).upload(
            PREV_SNAPSHOTS_OBJECT,
            payload,
            file_options={"content-type": "application/json", "upsert": "true"},
        )
    except Exception as exc:
        print(f"[asin_health] prev snapshot save skipped ({exc})", flush=True)


def _upsert_snapshot(client: Any, row: dict[str, Any]) -> None:
    if client is None:
        return
    try:
        client.table("asin_health_snapshots").upsert(row, on_conflict="asin").execute()
    except Exception as exc:
        print(f"[asin_health] snapshot upsert failed for {row.get('asin')}: {exc}", flush=True)


def run_asin_health_scan(
    *,
    scan_type: str = "hero",
    dry_run: bool = False,
    limit: int | None = None,
    cohort: str | None = None,
    hero_offset: int = 0,
    hero_limit: int | None = None,
    progress_cb: Any = None,
) -> dict[str, Any]:
    """Run an Amazon.in ASIN health scan using a single RAM-safe Playwright context."""
    from amazon_session_store import OBJECT_NAME, load_cloud_session, load_office_env

    load_office_env(ROOT_DIR / ".env")
    eff_cohort = str(cohort or "").strip().lower()
    if eff_cohort in ("hero_1_50", "hero_51_100", "full"):
        scan_kind, slice_offset, slice_limit = get_cohort_slice(eff_cohort)
    else:
        scan_kind = "full" if str(scan_type).lower() == "full" else "hero"
        eff_cohort = scan_kind
        slice_offset = max(0, int(hero_offset or 0))
        slice_limit = int(hero_limit) if (hero_limit is not None and int(hero_limit) > 0) else None
    client = _get_supabase_client()
    cfg = load_config(client)
    pincodes = normalize_pincodes(cfg["pincodes"])
    our_sellers = normalize_seller_names(cfg["our_seller_names"])
    hero_count = int(cfg["hero_count"] or DEFAULT_HERO_COUNT)

    run_id = f"AH-{_now_ist().strftime('%Y%m%d-%H%M%S')}-{scan_kind}"
    started_at = _now_utc_iso()

    if client is not None and not dry_run:
        try:
            client.table("asin_health_runs").insert(
                {
                    "run_id": run_id,
                    "scan_type": scan_kind,
                    "status": "running",
                    "total_asins": 0,
                    "suppressed_count": 0,
                    "hero_suppressed_count": 0,
                    "lost_bb_count": 0,
                    "started_at": started_at,
                }
            ).execute()
        except Exception as exc:
            print(f"[asin_health] run start log skipped ({exc})", flush=True)

    orders: list[dict[str, Any]] = []
    sku_map_asins: dict[str, str] = {}
    if client is not None:
        try:
            orders = _fetch_recent_amazon_orders(client, days=30)
        except Exception as exc:
            print(f"[asin_health] oms_orders fetch skipped ({exc})", flush=True)
        try:
            sku_map_asins = _fetch_sku_mapping_asins(client)
            print(f"[asin_health] loaded {len(sku_map_asins)} MSKU->ASIN pairs from sku_mapping", flush=True)
        except Exception as exc:
            print(f"[asin_health] sku_mapping fetch skipped ({exc})", flush=True)

    # Seed full existing snapshots so prev deltas and Pin 2/3 preservation actually work
    existing_snaps: dict[str, dict[str, Any]] = {}
    if client is not None:
        try:
            res = client.table("asin_health_snapshots").select("*").limit(5000).execute()
            for r in res.data or []:
                if r.get("asin"):
                    existing_snaps[str(r["asin"]).upper()] = r
        except Exception:
            pass

    storage_state_path: str | None = None
    try:
        storage_state_path, _src = load_cloud_session(
            OBJECT_NAME,
            ("AMAZON_ADS_SESSION_JSON", "AMAZON_SESSION_JSON"),
            [SCRAPER_DIR / "amazon_session_slim.json", SCRAPER_DIR / "amazon_session.json"],
            SCRAPER_DIR / "_tmp_sc_session.json",
            domain_filter="amazon.",
        )
    except Exception:
        storage_state_path = None

    inv_rows: list[dict[str, Any]] = []
    results_by_asin: dict[str, dict[str, Any]] = {}
    error_msg = ""

    if dry_run:
        ranked = rank_hero_asins(
            orders,
            asin_by_sku=sku_map_asins,
            inventory_rows=list(existing_snaps.values()),
            hero_count=hero_count,
            days=30,
        )
        targets = ranked[:hero_count] if scan_kind == "hero" else ranked
        if slice_offset > 0 or slice_limit is not None:
            end_i = (slice_offset + slice_limit) if slice_limit is not None else None
            targets = targets[slice_offset:end_i]
        if limit:
            targets = targets[:limit]
        return {
            "ok": True,
            "dry_run": True,
            "run_id": run_id,
            "scan_type": scan_kind,
            "cohort": eff_cohort,
            "hero_offset": slice_offset,
            "hero_limit": slice_limit,
            "total_asins": len(targets),
            "pincodes": get_active_pincodes_for_scan(scan_kind, pincodes),
        }

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--disable-dev-shm-usage", "--no-sandbox", "--disable-gpu"],
        )
        ctx_kwargs: dict[str, Any] = {
            "viewport": {"width": 1280, "height": 800},
            "locale": "en-IN",
            "user_agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
        }
        if storage_state_path and Path(storage_state_path).exists():
            ctx_kwargs["storage_state"] = storage_state_path

        context = browser.new_context(**ctx_kwargs)
        try:
            # Step 1: Best-effort Seller Central Manage Inventory / Suppressed discovery
            if storage_state_path:
                inv_rows = _scrape_seller_central_inventory(context)

            all_inv = list(inv_rows) + list(existing_snaps.values())
            ranked = rank_hero_asins(
                orders,
                asin_by_sku=sku_map_asins,
                inventory_rows=all_inv,
                hero_count=hero_count,
                days=30,
            )
            targets = [r for r in ranked if r["is_hero"]] if scan_kind == "hero" else ranked
            if slice_offset > 0 or slice_limit is not None:
                end_i = (slice_offset + slice_limit) if slice_limit is not None else None
                targets = targets[slice_offset:end_i]
            if limit and limit > 0:
                targets = targets[:limit]

            # Persist previous snapshot baseline before overwriting with the new scan
            _save_prev_snapshots_to_storage(client, existing_snaps)

            today_ist = _now_ist().date()
            for r in targets:
                st = str(r.get("sc_status") or "").lower()
                if st not in ("active", "suppressed", "inactive", "out_of_stock", "error"):
                    st = "active"
                prev_row = existing_snaps.get(r["asin"]) or {}
                results_by_asin[r["asin"]] = {
                    "asin": r["asin"],
                    "sku": r.get("sku") or "",
                    "title": r.get("title") or "",
                    "is_hero": bool(r.get("is_hero")),
                    "hero_rank": r.get("hero_rank"),
                    "status": st,
                    "suppression_reason": r.get("suppression_reason") or "",
                    "buy_box_price": None,
                    "buy_box_seller": "",
                    "buy_box_ours": None,
                    "delivery_pin_1_days": None,
                    "delivery_pin_1_text": "",
                    "delivery_pin_2_days": prev_row.get("delivery_pin_2_days") if scan_kind == "full" else None,
                    "delivery_pin_2_text": (prev_row.get("delivery_pin_2_text") or "") if scan_kind == "full" else "",
                    "delivery_pin_3_days": prev_row.get("delivery_pin_3_days") if scan_kind == "full" else None,
                    "delivery_pin_3_text": (prev_row.get("delivery_pin_3_text") or "") if scan_kind == "full" else "",
                    "scan_type": scan_kind,
                    "scanned_at": _now_utc_iso(),
                }

            # Step 2: 3 passes for hero, Pin 1 only for full catalog (~3x faster)
            active_pincodes = get_active_pincodes_for_scan(scan_kind, pincodes)
            total_passes = len(active_pincodes)
            total_targets = len(targets)
            checks_total = total_targets * total_passes
            checks_done = 0

            def _emit_progress(stage: str, pin_i: int = 0, pin_lbl: str = "", pin_done: int = 0, last_asin: str = "", force: bool = False) -> None:
                if not callable(progress_cb):
                    return
                try:
                    sup_now = sum(1 for r in results_by_asin.values() if r.get("status") in ("suppressed", "inactive", "out_of_stock"))
                    lbb_now = sum(1 for r in results_by_asin.values() if r.get("buy_box_ours") is False)
                    progress_cb({
                        "stage": stage,
                        "pin_idx": pin_i,
                        "total_passes": total_passes,
                        "pin_label": pin_lbl,
                        "asins_done": pin_done,
                        "asins_total": total_targets,
                        "checks_done": checks_done,
                        "checks_total": checks_total,
                        "last_asin": last_asin,
                        "suppressed_so_far": sup_now,
                        "lost_bb_so_far": lbb_now,
                        "force": force,
                    })
                except Exception:
                    pass

            _emit_progress(f"loaded {total_targets} ASINs ({total_passes} pin pass{'es' if total_passes != 1 else ''})", force=True)

            for pin_idx, pin_entry in enumerate(active_pincodes, start=1):
                pin_code = pin_entry["pin"]
                pin_label = str(pin_entry.get("label") or pin_code)
                mode_tag = " (full scan pin-1 only)" if scan_kind == "full" else ""
                print(
                    f"[asin_health] Pass {pin_idx}/{total_passes}{mode_tag}: "
                    f"pincode={pin_code} ({pin_label}), targets={total_targets}",
                    flush=True,
                )
                _emit_progress(
                    f"pass {pin_idx}/{total_passes} ({pin_label}): setting pincode",
                    pin_i=pin_idx,
                    pin_lbl=pin_label,
                    pin_done=0,
                    force=True,
                )
                _set_amazon_pincode(context, pin_code)

                for asin_idx, t in enumerate(targets, start=1):
                    asin = t["asin"]
                    rec = results_by_asin[asin]
                    page = None
                    try:
                        page = context.new_page()
                        page.set_default_timeout(18000)
                        page.goto(
                            f"https://www.amazon.in/dp/{asin}",
                            wait_until="domcontentloaded",
                            timeout=22000,
                        )
                        time.sleep(random.uniform(1.8, 3.8))
                        info = _extract_dp_info(page, capture_buy_box=(pin_idx == 1))

                        if pin_idx == 1:
                            if info.get("title") and not rec["title"]:
                                rec["title"] = str(info["title"])[:200]
                            avail_low = str(info.get("avail") or "").lower()
                            if rec["status"] == "active" and (
                                "currently unavailable" in avail_low or "out of stock" in avail_low
                            ):
                                rec["status"] = "out_of_stock"
                            price = parse_price_inr(str(info.get("priceText") or ""))
                            raw_seller = str(info.get("sellerText") or "")
                            cleaned_seller = clean_seller_name(raw_seller)
                            rec["buy_box_price"] = price
                            rec["buy_box_seller"] = normalize_seller_display(raw_seller)
                            rec["buy_box_ours"] = is_our_seller(cleaned_seller, our_sellers)

                        d_days, d_text = parse_delivery_days(str(info.get("delivery") or ""), today_ist=today_ist)
                        rec[f"delivery_pin_{pin_idx}_days"] = d_days
                        rec[f"delivery_pin_{pin_idx}_text"] = d_text
                        rec["scanned_at"] = _now_utc_iso()
                        _upsert_snapshot(client, rec)
                    except Exception as exc:
                        print(f"[asin_health] {asin} pass {pin_idx} error: {exc}", flush=True)
                        if pin_idx == 1 and rec["status"] == "active":
                            rec["status"] = "error"
                        rec["scanned_at"] = _now_utc_iso()
                        _upsert_snapshot(client, rec)
                    finally:
                        if page is not None:
                            try:
                                page.close()
                            except Exception:
                                pass
                        checks_done += 1
                        _emit_progress(
                            f"pass {pin_idx}/{total_passes} ({pin_label}): {asin_idx}/{total_targets} ASINs done",
                            pin_i=pin_idx,
                            pin_lbl=pin_label,
                            pin_done=asin_idx,
                            last_asin=asin,
                            force=(asin_idx == 1 or asin_idx == total_targets),
                        )
        except Exception as fatal_exc:
            error_msg = str(fatal_exc)[:400]
            print(f"[asin_health] fatal error: {error_msg}", flush=True)
        finally:
            try:
                context.close()
            except Exception:
                pass
            try:
                browser.close()
            except Exception:
                pass

    all_recs = list(results_by_asin.values())
    suppressed_count = sum(1 for r in all_recs if r["status"] in ("suppressed", "inactive"))
    hero_suppressed_count = sum(1 for r in all_recs if r["is_hero"] and r["status"] in ("suppressed", "inactive"))
    lost_bb_count = sum(1 for r in all_recs if r["buy_box_ours"] is False)
    final_status = "error" if (error_msg and not all_recs) else ("partial" if error_msg else "ok")
    finished_at = _now_utc_iso()

    if client is not None:
        try:
            client.table("asin_health_runs").update(
                {
                    "status": final_status,
                    "total_asins": len(all_recs),
                    "suppressed_count": suppressed_count,
                    "hero_suppressed_count": hero_suppressed_count,
                    "lost_bb_count": lost_bb_count,
                    "finished_at": finished_at,
                    "error_message": error_msg,
                }
            ).eq("run_id", run_id).execute()
        except Exception as exc:
            print(f"[asin_health] run finish log skipped ({exc})", flush=True)

    return {
        "ok": final_status in ("ok", "partial"),
        "run_id": run_id,
        "scan_type": scan_kind,
        "cohort": eff_cohort,
        "hero_offset": slice_offset,
        "hero_limit": slice_limit,
        "status": final_status,
        "total_asins": len(all_recs),
        "suppressed_count": suppressed_count,
        "hero_suppressed_count": hero_suppressed_count,
        "lost_bb_count": lost_bb_count,
        "error_message": error_msg,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Amazon.in ASIN Health, Buy Box & 3-Pincode Delivery Scanner")
    parser.add_argument("--scan-type", choices=("hero", "full"), default="hero")
    parser.add_argument("--cohort", choices=("hero_1_50", "hero_51_100", "full"), default="")
    parser.add_argument("--hero-offset", type=int, default=0)
    parser.add_argument("--hero-limit", type=int, default=0)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()
    res = run_asin_health_scan(
        scan_type=args.scan_type,
        dry_run=args.dry_run,
        limit=(args.limit if args.limit > 0 else None),
        cohort=(args.cohort or None),
        hero_offset=args.hero_offset,
        hero_limit=(args.hero_limit if args.hero_limit > 0 else None),
    )
    print(json.dumps(res, indent=2), flush=True)
    sys.exit(0 if res.get("ok") else 1)


if __name__ == "__main__":
    main()
