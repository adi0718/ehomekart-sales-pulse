"""Amazon Ads API Budget Automation Bot (India / EU host, stdlib-only).

Official API engine replacing legacy browser-based ads_budget_bot.py:
  - SP v3      : POST /sp/campaigns/list,  PUT /sp/campaigns
  - SB v4      : POST /sb/v4/campaigns/list, PUT /sb/v4/campaigns
  - SD         : GET  /sd/campaigns/extended, PUT /sd/campaigns
  - Portfolios : POST /portfolios/list, PUT /portfolios

Safety defaults:
  - STRICTLY DRY-RUN by default. Pass --apply to execute live PUT mutations.
  - Per-profile pre-flight billing alert abort before any PUT on that profile.
  - Per-profile 25-minute cooldown persisted to Supabase Storage (bot-sessions/
    ads_bot_state.json) with graceful fallback to local ads_bot_state.json.
  - Per-profile run/action audit summaries persisted to Supabase ads_budget_logs
    table (with graceful fallback to local ads_bot_audit.jsonl).
  - Exact Decimal ROUND_HALF_UP arithmetic (never float) for all INR amounts.
  - Never reads, prints, or logs secrets from .env files.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import gzip
import json
import os
import re
import sys
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple
import urllib.parse
import urllib.request

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

from ads_common import (
    AdsApiError,
    ConfigError,
    DEFAULT_ENV_FILE,
    SB_CAMPAIGN_MEDIA_TYPE,
    SP_CAMPAIGN_MEDIA_TYPE,
    TWO_DP,
    build_ads_headers,
    encode_json_with_exact_decimals,
    extract_status_details_names,
    fetch_ads_access_token,
    format_inr,
    get_profiles,
    http_request_json,
    is_bumpable_serving_status,
    load_ads_config,
    parse_money,
)

PORTFOLIO_MEDIA_TYPE = "application/vnd.spPortfolio.v3+json"

IST = timezone(timedelta(hours=5, minutes=30), name="IST")
RESET_WINDOW_END_MINUTES = 45  # 00:00 through 00:45 IST inclusive
BOOST_CUTOFF_HOUR_IST = 14     # < 14:00 IST => +10%, >= 14:00 IST => +6%
BOOST_MULT_MORNING = Decimal("1.10")
BOOST_MULT_AFTERNOON = Decimal("1.06")
RESET_BUDGET_INR = Decimal("100.00")
PORTFOLIO_BOOST_INR = Decimal("300.00")
COOLDOWN_MINUTES = 25

MAX_PAGES = 50
BATCH_SIZE_SP = 1000
BATCH_SIZE_SB = 100
BATCH_SIZE_SD = 100
BATCH_SIZE_PORTFOLIOS = 100

ALL_AD_TYPES = ("sp", "sb", "sd", "portfolios")
BUDGETED_PORTFOLIO_POLICIES = frozenset({"DATE_RANGE", "MONTHLY_RECURRING"})

BILLING_ALERT_STATUSES = frozenset(
    {
        "ADVERTISER_PAYMENT_FAILURE",
        "ADVERTISER_OUT_OF_PREPAY_BALANCE",
        "ACCOUNT_OUT_OF_BUDGET",
        "ADVERTISER_ACCOUNT_OUT_OF_BUDGET",
    }
)

SUPABASE_STORAGE_BUCKET = "bot-sessions"
SUPABASE_STATE_OBJECT = "ads_bot_state.json"
SUPABASE_DAILY_SNAPSHOT_OBJECT = "ads_daily_snapshot.json"
SUPABASE_DAILY_HISTORY_OBJECT = "ads_daily_history.json"

ADS_REPORT_MEDIA_TYPE = "application/vnd.createasyncreportrequest.v3+json"
DEFAULT_SNAPSHOT_LOOKBACK_DAYS = 7
MAX_SNAPSHOT_HISTORY_DAYS = 400
MAX_PORTFOLIOS_PER_DAY = 25
MAX_CAMPAIGNS_PER_DAY = 10

DEFAULT_STATE_FILE = os.path.join(_THIS_DIR, "ads_bot_state.json")
DEFAULT_AUDIT_FILE = os.path.join(_THIS_DIR, "ads_bot_audit.jsonl")

ACCOUNT_NAMES = {
    "seller": "ehomekart AMS (Seller)",
    "vendor": "ehomekart AMS (Vendor)",
}


# ---------------------------------------------------------------------------
# Time, mode, cooldown, and rounding helpers
# ---------------------------------------------------------------------------

def now_ist(now: Optional[datetime] = None) -> datetime:
    """Return timezone-aware datetime in IST (UTC+05:30)."""
    dt = now if now is not None else datetime.now(timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=IST)
    return dt.astimezone(IST)


def is_in_reset_window_ist(ist_dt: datetime) -> bool:
    """True if IST time is between 00:00 and 00:45 inclusive."""
    local = now_ist(ist_dt)
    minutes = local.hour * 60 + local.minute
    return 0 <= minutes <= RESET_WINDOW_END_MINUTES


def resolve_mode(mode_arg: str, ist_dt: datetime, force_reset: bool = False) -> str:
    """Resolve effective mode ('reset' or 'boost') and enforce the reset window guard."""
    mode = (mode_arg or "auto").strip().lower()
    in_window = is_in_reset_window_ist(ist_dt)
    if mode == "auto":
        return "reset" if in_window else "boost"
    if mode == "reset":
        if not in_window and not force_reset:
            raise ConfigError(
                f"Refusing --mode reset at {now_ist(ist_dt).strftime('%H:%M IST')}: "
                f"allowed only in 00:00–00:45 IST unless --force-reset is passed."
            )
        return "reset"
    if mode == "boost":
        return "boost"
    raise ConfigError(f"Unsupported --mode: {mode_arg!r} (use auto, reset, or boost)")


def get_boost_multiplier(ist_dt: datetime) -> Decimal:
    """Return +10% (1.10) before 14:00 IST, +6% (1.06) at or after 14:00 IST."""
    local = now_ist(ist_dt)
    if local.hour < BOOST_CUTOFF_HOUR_IST:
        return BOOST_MULT_MORNING
    return BOOST_MULT_AFTERNOON


def round_money_half_up(value: Decimal) -> Decimal:
    """Quantize a Decimal amount to 2 decimal places using ROUND_HALF_UP."""
    return value.quantize(TWO_DP, rounding=ROUND_HALF_UP)


def compute_boosted_budget(current_budget: Decimal, multiplier: Decimal) -> Decimal:
    """Compute boosted daily budget with exact Decimal ROUND_HALF_UP to 2 dp."""
    return round_money_half_up(current_budget * multiplier)


def parse_ad_types(ad_types_arg: str) -> List[str]:
    """Parse --ad-types ('all' or comma-separated subset of sp,sb,sd,portfolios)."""
    raw = (ad_types_arg or "all").strip().lower()
    if raw == "all":
        return list(ALL_AD_TYPES)
    selected: List[str] = []
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        if token not in ALL_AD_TYPES:
            raise ConfigError(
                f"Invalid ad type {token!r} in --ad-types (allowed: all or comma-separated {', '.join(ALL_AD_TYPES)})"
            )
        if token not in selected:
            selected.append(token)
    if not selected:
        raise ConfigError("--ad-types must select at least one ad type")
    return selected


def normalize_profile_selector(profile_arg: str) -> str:
    """Map 'both' -> 'all' for ads_common.get_profiles()."""
    choice = (profile_arg or "both").strip().lower()
    if choice in ("both", "all"):
        return "all"
    if choice in ("seller", "vendor"):
        return choice
    raise ConfigError(f"Invalid --profile: {profile_arg!r} (use both, seller, or vendor)")


def _chunked(items: List[Any], size: int) -> Iterable[List[Any]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


# ---------------------------------------------------------------------------
# Supabase REST helpers (stdlib-only, graceful fallback to local JSON/JSONL)
# ---------------------------------------------------------------------------

def _supabase_creds(config: Dict[str, str]) -> Tuple[str, str]:
    url = str(config.get("supabase_url") or os.environ.get("SUPABASE_URL") or "").strip().rstrip("/")
    key = str(config.get("supabase_key") or os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or "").strip()
    return url, key


def _supabase_headers(key: str, content_type: str = "application/json") -> Dict[str, str]:
    return {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Content-Type": content_type,
        "Accept": "application/json",
    }


def load_state_with_supabase(
    config: Dict[str, str],
    local_path: str,
    opener: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """Load per-profile cooldown state from Supabase Storage, falling back to local JSON."""
    url, key = _supabase_creds(config)
    if url and key:
        try:
            endpoint = f"{url}/storage/v1/object/{SUPABASE_STORAGE_BUCKET}/{SUPABASE_STATE_OBJECT}"
            _, data = http_request_json(
                "GET",
                endpoint,
                headers=_supabase_headers(key),
                accepted_statuses=(200,),
                max_retries=2,
                opener=opener,
            )
            if isinstance(data, dict) and isinstance(data.get("profiles"), dict):
                return data
        except AdsApiError:
            pass
    return load_state(local_path)


def save_state_with_supabase(
    config: Dict[str, str],
    local_path: str,
    state: Dict[str, Any],
    opener: Optional[Callable[..., Any]] = None,
) -> bool:
    """Persist cooldown state to local JSON and Supabase Storage (returns True if remote saved)."""
    save_state(local_path, state)
    url, key = _supabase_creds(config)
    if not url or not key:
        return False
    try:
        endpoint = f"{url}/storage/v1/object/{SUPABASE_STORAGE_BUCKET}/{SUPABASE_STATE_OBJECT}"
        headers = _supabase_headers(key)
        headers["x-upsert"] = "true"
        http_request_json(
            "POST",
            endpoint,
            headers=headers,
            body_bytes=json.dumps(state, indent=2, sort_keys=True).encode("utf-8"),
            accepted_statuses=(200, 201),
            max_retries=2,
            opener=opener,
        )
        return True
    except AdsApiError as exc:
        print(f"[WARN] Could not persist cooldown state to Supabase Storage: {exc}", file=sys.stderr)
        return False


def log_summary_to_supabase(
    config: Dict[str, str],
    profile_summary: Dict[str, Any],
    ist_dt: datetime,
    dry_run: bool,
    opener: Optional[Callable[..., Any]] = None,
) -> bool:
    """Insert one profile run summary row into Supabase ads_budget_logs."""
    url, key = _supabase_creds(config)
    if not url or not key:
        return False

    label = profile_summary["profile"]
    mode = profile_summary["mode"]
    account_name = ACCOUNT_NAMES.get(label, f"ehomekart AMS ({label})")
    planned = int(profile_summary.get("planned") or 0)
    updated = int(profile_summary.get("updated") or 0)
    failed = int(profile_summary.get("failed") or 0)
    alerts = profile_summary.get("billingAlerts") or []
    cooldown_skipped = bool(profile_summary.get("cooldownSkipped"))

    if alerts:
        status = "error"
        rule_label = "API Billing Alert Abort"
        action = "Aborted before PUT"
        msg = f"Billing alert detected on {account_name}: {', '.join(alerts)}"
    elif cooldown_skipped:
        status = "skipped"
        rule_label = "API Cooldown Guard"
        action = "Skipped (<25m cooldown)"
        msg = f"{account_name} skipped: {profile_summary.get('cooldownRemainingMinutes')} min cooldown remaining"
    elif failed > 0:
        status = "error"
        rule_label = f"API {mode.capitalize()} (partial/error)"
        action = f"{updated} updated, {failed} failed"
        msg = f"API {mode} on {account_name}: planned={planned}, updated={updated}, failed={failed}"
    elif dry_run:
        status = "dry_run"
        rule_label = f"API {mode.capitalize()} (dry-run)"
        action = f"{planned} planned (no PUT)"
        msg = f"API dry-run {mode} on {account_name}: {planned} campaign/portfolio change(s) planned"
    else:
        status = "success"
        rule_label = f"API {mode.capitalize()}"
        action = f"{updated} updated"
        short_acct = "Seller" if str(label).upper() == "SELLER" else "AMS (Vendor)"
        acts = profile_summary.get("actions") or []
        updated_acts = [a for a in acts if str(a.get("status") or "").upper() == "UPDATED"]
        if updated_acts:
            type_counts: Dict[str, int] = {}
            portfolio_parts: List[str] = []
            for a in updated_acts:
                at = str(a.get("ad_type") or a.get("adType") or "").lower()
                if at == "portfolios":
                    nm = str(a.get("name") or a.get("id") or "Portfolio")
                    old_b = a.get("old_budget") if a.get("old_budget") is not None else a.get("oldBudget")
                    new_b = a.get("new_budget") if a.get("new_budget") is not None else a.get("newBudget")
                    if old_b is not None and new_b is not None:
                        portfolio_parts.append(f"{nm}: ₹{float(old_b):,.0f} → ₹{float(new_b):,.0f}")
                    else:
                        portfolio_parts.append(nm)
                else:
                    lbl = at.upper() or "CAMP"
                    type_counts[lbl] = type_counts.get(lbl, 0) + 1
            parts: List[str] = []
            camp_total = sum(type_counts.values())
            if camp_total > 0:
                pct_vals: List[float] = []
                for a in updated_acts:
                    at = str(a.get("ad_type") or a.get("adType") or "").lower()
                    if at == "portfolios":
                        continue
                    ob = a.get("old_budget") if a.get("old_budget") is not None else a.get("oldBudget")
                    nb = a.get("new_budget") if a.get("new_budget") is not None else a.get("newBudget")
                    if ob and nb and float(ob) > 0:
                        pct_vals.append(((float(nb) - float(ob)) / float(ob)) * 100.0)
                pct_str = ""
                if pct_vals:
                    avg_pct = round(sum(pct_vals) / len(pct_vals))
                    pct_str = f" (+{avg_pct}%)" if avg_pct >= 0 else f" ({avg_pct}%)"
                breakdown = ", ".join(f"{v} {k}" for k, v in type_counts.items())
                parts.append(f"{camp_total} campaigns updated{pct_str} ({breakdown})")
            if portfolio_parts:
                p_lbl = "Portfolio" if len(portfolio_parts) == 1 else "Portfolios"
                parts.append(f"{len(portfolio_parts)} {p_lbl}: {', '.join(portfolio_parts)}")
            msg = f"{short_acct} — {', '.join(parts)}" if parts else f"{short_acct} — {updated} updated of {planned}"
        else:
            msg = f"{short_acct} — {updated} of {planned} updated ({mode})"

    payload = {
        "run_at": ist_dt.astimezone(timezone.utc).isoformat(),
        "run_date_ist": now_ist(ist_dt).strftime("%Y-%m-%d"),
        "account_name": account_name,
        "mode": mode,
        "rule_label": rule_label,
        "budget_action": action,
        "campaigns_count": planned if dry_run else updated,
        "status": status,
        "message": msg[:450],
        "dry_run": bool(dry_run),
    }

    try:
        endpoint = f"{url}/rest/v1/ads_budget_logs"
        headers = _supabase_headers(key)
        headers["Prefer"] = "return=minimal"
        http_request_json(
            "POST",
            endpoint,
            headers=headers,
            body_bytes=json.dumps(payload).encode("utf-8"),
            accepted_statuses=(200, 201, 204),
            max_retries=2,
            opener=opener,
        )
        return True
    except AdsApiError as exc:
        print(f"[WARN] Could not insert summary into ads_budget_logs: {exc}", file=sys.stderr)
        return False


# ---------------------------------------------------------------------------
# Daily Ad Performance snapshot sync (Today live + older days once/day)
# ---------------------------------------------------------------------------

def plan_snapshot_sync_dates(
    history_days: Dict[str, Dict[str, Any]],
    today_ist: str,
    lookback_days: int = DEFAULT_SNAPSHOT_LOOKBACK_DAYS,
) -> List[str]:
    """Return sorted YYYY-MM-DD dates to fetch from Amazon Ads Reporting API.

    - Today (IST): always synced on every run/change.
    - Older days (today - lookback_days .. today - 1): synced ONLY if missing or
      not yet marked `finalized: True` (once-a-day cadence after midnight IST).
    """
    base = datetime.strptime(today_ist, "%Y-%m-%d").date()
    dates: List[str] = []
    for offset in range(max(0, int(lookback_days)), 0, -1):
        d_str = (base - timedelta(days=offset)).strftime("%Y-%m-%d")
        entry = history_days.get(d_str)
        if not isinstance(entry, dict) or not entry.get("finalized"):
            dates.append(d_str)
    dates.append(today_ist)
    return dates


def _compute_acos(spend: float, sales: float) -> float:
    return round((spend / sales) * 100.0, 2) if sales > 0 else 0.0


def aggregate_daily_report_rows(
    rows: Iterable[Dict[str, Any]],
    portfolio_names: Optional[Dict[str, str]],
    today_ist: str,
    updated_at_iso: str,
) -> Dict[str, Dict[str, Any]]:
    """Aggregate SP daily campaign report rows into per-date snapshot dicts."""
    p_names = portfolio_names or {}
    buckets: Dict[str, Dict[str, Any]] = {}

    for row in rows or []:
        if not isinstance(row, dict):
            continue
        d_str = str(row.get("date") or "").strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d_str):
            continue
        cost = max(0.0, float(row.get("cost") or 0.0))
        sales = max(0.0, float(row.get("sales14d") or row.get("sales7d") or row.get("sales") or 0.0))
        camp_name = str(row.get("campaignName") or row.get("campaignId") or "Unknown Campaign").strip()
        pid = str(row.get("portfolioId") or "").strip()
        port_name = str(p_names.get(pid) or (f"Portfolio {pid}" if pid else "No Portfolio")).strip()

        b = buckets.setdefault(
            d_str,
            {"spend": 0.0, "sales": 0.0, "portfolios": {}, "campaigns": {}},
        )
        b["spend"] += cost
        b["sales"] += sales

        pb = b["portfolios"].setdefault(port_name, {"spend": 0.0, "sales": 0.0})
        pb["spend"] += cost
        pb["sales"] += sales

        cb = b["campaigns"].setdefault(camp_name, {"spend": 0.0, "sales": 0.0})
        cb["spend"] += cost
        cb["sales"] += sales

    out: Dict[str, Dict[str, Any]] = {}
    for d_str, b in buckets.items():
        total_spend = round(b["spend"], 2)
        total_sales = round(b["sales"], 2)
        portfolios = [
            {
                "name": name,
                "spend": round(vals["spend"], 2),
                "sales": round(vals["sales"], 2),
                "acos": _compute_acos(vals["spend"], vals["sales"]),
            }
            for name, vals in b["portfolios"].items()
            if vals["spend"] > 0 or vals["sales"] > 0
        ]
        portfolios.sort(key=lambda x: (x["sales"], x["spend"]), reverse=True)

        campaigns = [
            {
                "name": name,
                "spend": round(vals["spend"], 2),
                "sales": round(vals["sales"], 2),
                "acos": _compute_acos(vals["spend"], vals["sales"]),
            }
            for name, vals in b["campaigns"].items()
            if vals["spend"] > 0 or vals["sales"] > 0
        ]
        campaigns.sort(key=lambda x: (x["sales"], x["spend"]), reverse=True)

        out[d_str] = {
            "date_ist": d_str,
            "updated_at": updated_at_iso,
            "finalized": d_str < today_ist,
            "total_spend": total_spend,
            "total_sales": total_sales,
            "acos": _compute_acos(total_spend, total_sales),
            "portfolios": portfolios[:MAX_PORTFOLIOS_PER_DAY],
            "top_campaigns": campaigns[:MAX_CAMPAIGNS_PER_DAY],
        }
    return out


def merge_daily_history(
    existing_days: Dict[str, Dict[str, Any]],
    new_days: Dict[str, Dict[str, Any]],
    max_days: int = MAX_SNAPSHOT_HISTORY_DAYS,
) -> Dict[str, Dict[str, Any]]:
    """Merge new snapshot entries into history and retain the newest max_days."""
    merged: Dict[str, Dict[str, Any]] = {
        str(k): dict(v) for k, v in (existing_days or {}).items() if isinstance(v, dict)
    }
    for d_str, entry in (new_days or {}).items():
        if isinstance(entry, dict):
            merged[str(d_str)] = dict(entry)
    keys = sorted(merged.keys())
    if len(keys) > max_days:
        keys = keys[-max_days:]
    return {k: merged[k] for k in keys}


def load_ads_daily_history(
    config: Dict[str, str],
    opener: Optional[Callable[..., Any]] = None,
) -> Dict[str, Dict[str, Any]]:
    """Load compact daily Ads performance history from Supabase Storage."""
    url, key = _supabase_creds(config)
    if not url or not key:
        return {}
    try:
        endpoint = f"{url}/storage/v1/object/{SUPABASE_STORAGE_BUCKET}/{SUPABASE_DAILY_HISTORY_OBJECT}"
        _, data = http_request_json(
            "GET",
            endpoint,
            headers=_supabase_headers(key),
            accepted_statuses=(200,),
            max_retries=2,
            opener=opener,
        )
        if isinstance(data, dict) and isinstance(data.get("days"), dict):
            return {
                str(k): v for k, v in data["days"].items() if isinstance(v, dict)
            }
    except AdsApiError:
        pass
    return {}


def save_ads_daily_history(
    config: Dict[str, str],
    days: Dict[str, Dict[str, Any]],
    today_ist: str,
    updated_at_iso: str,
    opener: Optional[Callable[..., Any]] = None,
) -> bool:
    """Persist daily history + legacy today-only snapshot to Supabase Storage."""
    url, key = _supabase_creds(config)
    if not url or not key:
        return False
    saved_ok = True
    try:
        hist_url = f"{url}/storage/v1/object/{SUPABASE_STORAGE_BUCKET}/{SUPABASE_DAILY_HISTORY_OBJECT}"
        headers = _supabase_headers(key)
        headers["x-upsert"] = "true"
        payload = {"updated_at": updated_at_iso, "days": days}
        http_request_json(
            "POST",
            hist_url,
            headers=headers,
            body_bytes=json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
            accepted_statuses=(200, 201),
            max_retries=2,
            opener=opener,
        )
    except AdsApiError as exc:
        print(f"[WARN] Could not save {SUPABASE_DAILY_HISTORY_OBJECT}: {exc}", file=sys.stderr)
        saved_ok = False

    today_entry = days.get(today_ist)
    if isinstance(today_entry, dict):
        try:
            snap_url = f"{url}/storage/v1/object/{SUPABASE_STORAGE_BUCKET}/{SUPABASE_DAILY_SNAPSHOT_OBJECT}"
            headers = _supabase_headers(key)
            headers["x-upsert"] = "true"
            http_request_json(
                "POST",
                snap_url,
                headers=headers,
                body_bytes=json.dumps(today_entry, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
                accepted_statuses=(200, 201),
                max_retries=2,
                opener=opener,
            )
        except AdsApiError as exc:
            print(f"[WARN] Could not save {SUPABASE_DAILY_SNAPSHOT_OBJECT}: {exc}", file=sys.stderr)
            saved_ok = False
    return saved_ok


def fetch_sp_daily_report(
    config: Dict[str, str],
    access_token: str,
    profile_id: str,
    start_date: str,
    end_date: str,
    *,
    opener: Optional[Callable[..., Any]] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    max_poll_attempts: int = 18,
    poll_interval_s: float = 5.0,
) -> List[Dict[str, Any]]:
    """Request, poll, and download a daily SP campaign report (Reporting v3)."""
    api_host = config["api_host"].rstrip("/")
    req_url = f"{api_host}/reporting/reports"
    headers = build_ads_headers(
        config,
        access_token,
        profile_id=profile_id,
        content_type=ADS_REPORT_MEDIA_TYPE,
        accept=ADS_REPORT_MEDIA_TYPE,
    )
    body = {
        "name": f"ehk_sp_daily_{start_date}_{end_date}",
        "startDate": start_date,
        "endDate": end_date,
        "configuration": {
            "adProduct": "SPONSORED_PRODUCTS",
            "groupBy": ["campaign"],
            "columns": ["date", "campaignId", "campaignName", "portfolioId", "cost", "sales14d"],
            "reportTypeId": "spCampaigns",
            "timeUnit": "DAILY",
            "format": "GZIP_JSON",
        },
    }
    report_id = ""
    try:
        _, created = http_request_json(
            "POST",
            req_url,
            headers=headers,
            body_bytes=json.dumps(body).encode("utf-8"),
            accepted_statuses=(200, 201, 202),
            max_retries=2,
            opener=opener,
        )
        report_id = str((created or {}).get("reportId") or "").strip()
    except AdsApiError as exc:
        if getattr(exc, "status_code", None) == 425:
            m = re.search(r"duplicate of\s*:\s*([A-Za-z0-9-]+)", str(exc), re.I)
            if m:
                report_id = m.group(1)
            else:
                raise
        else:
            raise

    if not report_id:
        raise AdsApiError(f"Reporting v3 did not return reportId for profile {profile_id}")

    status_url = f"{api_host}/reporting/reports/{urllib.parse.quote(report_id, safe='')}"
    poll_headers = build_ads_headers(
        config,
        access_token,
        profile_id=profile_id,
        accept=ADS_REPORT_MEDIA_TYPE,
    )
    download_url = ""
    for attempt in range(max_poll_attempts):
        _, status_data = http_request_json(
            "GET",
            status_url,
            headers=poll_headers,
            accepted_statuses=(200,),
            max_retries=2,
            opener=opener,
        )
        status = str((status_data or {}).get("status") or "").upper()
        if status == "COMPLETED":
            download_url = str((status_data or {}).get("url") or "").strip()
            break
        if status == "FAILURE":
            raise AdsApiError(f"Reporting v3 report {report_id} failed: {status_data.get('failureReason')}")
        if attempt + 1 < max_poll_attempts:
            sleep_fn(poll_interval_s)

    if not download_url:
        raise AdsApiError(f"Reporting v3 report {report_id} timed out waiting for COMPLETED")

    open_fn = opener or urllib.request.urlopen
    dl_req = urllib.request.Request(url=download_url, method="GET")
    with open_fn(dl_req, timeout=45) as resp:
        raw_bytes = resp.read()
    try:
        raw_text = gzip.decompress(raw_bytes).decode("utf-8", errors="replace")
    except OSError:
        raw_text = raw_bytes.decode("utf-8", errors="replace")
    parsed = json.loads(raw_text) if raw_text.strip() else []
    return parsed if isinstance(parsed, list) else []


def sync_ads_performance_snapshots(
    config: Dict[str, str],
    access_token: str,
    profiles: List[Tuple[str, str]],
    portfolio_names_by_profile: Dict[str, Dict[str, str]],
    current_ist: datetime,
    *,
    lookback_days: int = DEFAULT_SNAPSHOT_LOOKBACK_DAYS,
    opener: Optional[Callable[..., Any]] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Dict[str, Any]:
    """Smart daily snapshot sync: today on every run, older days finalized once/day."""
    today_ist = now_ist(current_ist).strftime("%Y-%m-%d")
    updated_at_iso = now_ist(current_ist).isoformat(timespec="seconds")
    existing_days = load_ads_daily_history(config, opener=opener)
    sync_dates = plan_snapshot_sync_dates(existing_days, today_ist, lookback_days=lookback_days)
    if not sync_dates:
        return {"syncedDates": [], "saved": False}

    sync_set = set(sync_dates)
    start_date, end_date = sync_dates[0], sync_dates[-1]
    combined_rows: List[Dict[str, Any]] = []
    combined_portfolios: Dict[str, str] = {}
    fetch_ok = True

    for label, profile_id in profiles:
        p_map = portfolio_names_by_profile.get(profile_id) or {}
        combined_portfolios.update(p_map)
        try:
            rows = fetch_sp_daily_report(
                config,
                access_token,
                profile_id,
                start_date,
                end_date,
                opener=opener,
                sleep_fn=sleep_fn,
            )
            for r in rows:
                if isinstance(r, dict) and str(r.get("date") or "").strip() in sync_set:
                    combined_rows.append(r)
        except AdsApiError as exc:
            fetch_ok = False
            print(f"[WARN] Could not fetch SP daily report for {label} ({profile_id}): {exc}", file=sys.stderr)

    new_days = aggregate_daily_report_rows(
        combined_rows,
        combined_portfolios,
        today_ist=today_ist,
        updated_at_iso=updated_at_iso,
    )
    if fetch_ok:
        for d_str in sync_dates:
            if d_str not in new_days:
                new_days[d_str] = {
                    "date_ist": d_str,
                    "updated_at": updated_at_iso,
                    "finalized": d_str < today_ist,
                    "total_spend": 0.0,
                    "total_sales": 0.0,
                    "acos": 0.0,
                    "portfolios": [],
                    "top_campaigns": [],
                }
    elif not new_days:
        return {"syncedDates": sync_dates, "saved": False, "fetchOk": False}

    merged_days = merge_daily_history(existing_days, new_days)
    saved = save_ads_daily_history(config, merged_days, today_ist, updated_at_iso, opener=opener)
    return {"syncedDates": sync_dates, "saved": saved, "fetchOk": fetch_ok, "updatedDays": sorted(new_days.keys())}


# ---------------------------------------------------------------------------
# Local state (per-profile cooldown) and JSONL audit logging
# ---------------------------------------------------------------------------

def load_state(path: str) -> Dict[str, Any]:
    if not path or not os.path.isfile(path):
        return {"profiles": {}}
    with open(path, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        return {"profiles": {}}
    if not isinstance(data.get("profiles"), dict):
        data["profiles"] = {}
    return data


def save_state(path: str, state: Dict[str, Any]) -> None:
    if not path:
        return
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(state, handle, indent=2, sort_keys=True)


def check_cooldown_remaining_minutes(
    state: Dict[str, Any],
    profile_id: str,
    current_ist: datetime,
    cooldown_minutes: int = COOLDOWN_MINUTES,
) -> Optional[float]:
    """Return remaining cooldown minutes if profile is still in cooldown, else None."""
    profiles = state.get("profiles") or {}
    entry = profiles.get(profile_id)
    if not isinstance(entry, dict):
        return None
    ts_raw = entry.get("lastBoostSuccessUtc")
    if not ts_raw:
        return None
    try:
        last_dt = datetime.fromisoformat(str(ts_raw))
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    elapsed_seconds = (current_ist.astimezone(timezone.utc) - last_dt.astimezone(timezone.utc)).total_seconds()
    remaining = cooldown_minutes - (elapsed_seconds / 60.0)
    if remaining > 0:
        return round(remaining, 2)
    return None


def record_boost_cooldown(state: Dict[str, Any], profile_id: str, current_ist: datetime) -> None:
    profiles = state.setdefault("profiles", {})
    entry = profiles.setdefault(profile_id, {})
    entry["lastBoostSuccessUtc"] = current_ist.astimezone(timezone.utc).isoformat()
    entry["lastBoostSuccessIst"] = now_ist(current_ist).isoformat()


def append_audit_entries(audit_path: Optional[str], entries: List[Dict[str, Any]]) -> None:
    if not audit_path or not entries:
        return
    parent = os.path.dirname(os.path.abspath(audit_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(audit_path, "a", encoding="utf-8") as handle:
        for entry in entries:
            handle.write(json.dumps(entry, sort_keys=True) + "\n")


def _make_audit_entry(
    timestamp_ist: datetime,
    mode: str,
    profile_label: str,
    profile_id: str,
    ad_type: str,
    entity_id: str,
    name: str,
    old_budget: Optional[Decimal],
    new_budget: Optional[Decimal],
    status: str,
    error: Optional[str] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    delta = (new_budget - old_budget) if (old_budget is not None and new_budget is not None) else None
    entry: Dict[str, Any] = {
        "timestamp_ist": now_ist(timestamp_ist).isoformat(),
        "mode": mode,
        "profile": profile_label,
        "profile_id": profile_id,
        "ad_type": ad_type,
        "id": str(entity_id),
        "name": str(name),
        "old_budget": str(old_budget) if old_budget is not None else None,
        "new_budget": str(new_budget) if new_budget is not None else None,
        "delta": str(delta) if delta is not None else None,
        "status": status,
        "error": error,
    }
    if extra:
        entry.update(extra)
    return entry


# ---------------------------------------------------------------------------
# Pre-flight billing alert detection
# ---------------------------------------------------------------------------

def detect_billing_alerts(records: Iterable[Dict[str, Any]]) -> List[str]:
    """Scan normalized campaigns & portfolios for account-level billing alerts."""
    found: Set[str] = set()
    for rec in records:
        candidates: List[str] = []
        status = rec.get("servingStatus")
        if status:
            candidates.append(str(status).strip().upper())
        for detail in rec.get("servingStatusDetails") or []:
            if detail:
                candidates.append(str(detail).strip().upper())
        for token in candidates:
            if token in BILLING_ALERT_STATUSES:
                found.add(token)
                continue
            for alert in BILLING_ALERT_STATUSES:
                if alert in token:
                    found.add(alert)
    return sorted(found)


# ---------------------------------------------------------------------------
# Read / List API helpers (SP v3, SB v4, SD, Portfolios v3)
# ---------------------------------------------------------------------------

def _safe_decimal(val: Any) -> Optional[Decimal]:
    if val is None:
        return None
    try:
        return parse_money(val, field_name="budget", allow_zero=True)
    except ConfigError:
        return None


def list_sp_campaigns(
    config: Dict[str, str],
    access_token: str,
    profile_id: str,
    opener: Optional[Callable[..., Any]] = None,
    max_results: int = 100,
) -> List[Dict[str, Any]]:
    url = f"{config['api_host']}/sp/campaigns/list"
    headers = build_ads_headers(
        config["client_id"], access_token, profile_id, SP_CAMPAIGN_MEDIA_TYPE, SP_CAMPAIGN_MEDIA_TYPE
    )
    items: List[Dict[str, Any]] = []
    next_token: Optional[str] = None
    for _ in range(MAX_PAGES):
        body: Dict[str, Any] = {
            "stateFilter": {"include": ["ENABLED"]},
            "includeExtendedDataFields": True,
            "maxResults": max_results,
        }
        if next_token:
            body["nextToken"] = next_token
        _, payload = http_request_json(
            "POST", url, headers, json.dumps(body).encode("utf-8"), (200,), opener=opener
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("campaigns"), list):
            raise AdsApiError(f"Malformed SP v3 list response for profile {profile_id}")
        items.extend(c for c in payload["campaigns"] if isinstance(c, dict))
        next_token = payload.get("nextToken")
        if not next_token:
            return items
    raise AdsApiError(f"SP v3 pagination exceeded {MAX_PAGES} pages for profile {profile_id}")


def list_sb_campaigns(
    config: Dict[str, str],
    access_token: str,
    profile_id: str,
    opener: Optional[Callable[..., Any]] = None,
    max_results: int = 100,
) -> List[Dict[str, Any]]:
    url = f"{config['api_host']}/sb/v4/campaigns/list"
    headers = build_ads_headers(
        config["client_id"], access_token, profile_id, SB_CAMPAIGN_MEDIA_TYPE, "application/json"
    )
    items: List[Dict[str, Any]] = []
    next_token: Optional[str] = None
    for _ in range(MAX_PAGES):
        body: Dict[str, Any] = {
            "stateFilter": {"include": ["ENABLED"]},
            "includeExtendedDataFields": True,
            "maxResults": max_results,
        }
        if next_token:
            body["nextToken"] = next_token
        _, payload = http_request_json(
            "POST", url, headers, json.dumps(body).encode("utf-8"), (200,), opener=opener
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("campaigns"), list):
            raise AdsApiError(f"Malformed SB v4 list response for profile {profile_id}")
        items.extend(c for c in payload["campaigns"] if isinstance(c, dict))
        next_token = payload.get("nextToken")
        if not next_token:
            return items
    raise AdsApiError(f"SB v4 pagination exceeded {MAX_PAGES} pages for profile {profile_id}")


def list_sd_campaigns(
    config: Dict[str, str],
    access_token: str,
    profile_id: str,
    opener: Optional[Callable[..., Any]] = None,
    page_size: int = 100,
) -> List[Dict[str, Any]]:
    headers = build_ads_headers(config["client_id"], access_token, profile_id, "application/json")
    items: List[Dict[str, Any]] = []
    start_index = 0
    for _ in range(MAX_PAGES):
        query = urllib.parse.urlencode(
            {"stateFilter": "enabled", "count": str(page_size), "startIndex": str(start_index)}
        )
        url = f"{config['api_host']}/sd/campaigns/extended?{query}"
        _, payload = http_request_json("GET", url, headers, accepted_statuses=(200,), opener=opener)
        if not isinstance(payload, list):
            raise AdsApiError(f"Malformed SD extended list response for profile {profile_id}")
        items.extend(c for c in payload if isinstance(c, dict))
        if len(payload) < page_size:
            return items
        start_index += page_size
    raise AdsApiError(f"SD pagination exceeded {MAX_PAGES} pages for profile {profile_id}")


def list_portfolios(
    config: Dict[str, str],
    access_token: str,
    profile_id: str,
    opener: Optional[Callable[..., Any]] = None,
    max_results: int = 100,
) -> List[Dict[str, Any]]:
    url = f"{config['api_host']}/portfolios/list"
    headers = build_ads_headers(
        config["client_id"], access_token, profile_id, PORTFOLIO_MEDIA_TYPE, PORTFOLIO_MEDIA_TYPE
    )
    items: List[Dict[str, Any]] = []
    next_token: Optional[str] = None
    for _ in range(MAX_PAGES):
        body: Dict[str, Any] = {
            "includeExtendedDataFields": True,
            "maxResults": max_results,
        }
        if next_token:
            body["nextToken"] = next_token
        _, payload = http_request_json(
            "POST", url, headers, json.dumps(body).encode("utf-8"), (200,), opener=opener
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("portfolios"), list):
            raise AdsApiError(f"Malformed Portfolios v3 list response for profile {profile_id}")
        items.extend(p for p in payload["portfolios"] if isinstance(p, dict))
        next_token = payload.get("nextToken")
        if not next_token:
            return items
    raise AdsApiError(f"Portfolios pagination exceeded {MAX_PAGES} pages for profile {profile_id}")


# ---------------------------------------------------------------------------
# Normalization helpers
# ---------------------------------------------------------------------------

def normalize_campaign(ad_type: str, raw: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize SP v3, SB v4, or SD extended campaign into a common dict."""
    extended = raw.get("extendedData") if isinstance(raw.get("extendedData"), dict) else {}
    serving_status = str(extended.get("servingStatus") or raw.get("servingStatus") or "").strip().upper()
    detail_names = extract_status_details_names(extended)
    if not detail_names and isinstance(raw.get("servingStatusDetails"), list):
        detail_names = extract_status_details_names({"servingStatusDetails": raw.get("servingStatusDetails")})

    state = str(raw.get("state") or "").strip().upper()
    budget_obj = raw.get("budget")
    if isinstance(budget_obj, dict):
        budget_type = str(budget_obj.get("budgetType") or "").strip().upper()
        budget_val = _safe_decimal(budget_obj.get("budget"))
        effective_val = _safe_decimal(budget_obj.get("effectiveBudget"))
    else:
        budget_type = str(raw.get("budgetType") or "").strip().upper()
        budget_val = _safe_decimal(budget_obj)
        effective_val = _safe_decimal(raw.get("effectiveBudget"))

    raw_id = raw.get("campaignId")
    return {
        "adType": ad_type,
        "campaignId": str(raw_id or ""),
        "rawCampaignId": raw_id,
        "name": str(raw.get("name") or ""),
        "state": state,
        "budgetType": budget_type,
        "budget": budget_val,
        "effectiveBudget": effective_val,
        "servingStatus": serving_status,
        "servingStatusDetails": detail_names,
    }


def normalize_portfolio(raw: Dict[str, Any]) -> Dict[str, Any]:
    extended = raw.get("extendedData") if isinstance(raw.get("extendedData"), dict) else {}
    serving_status = str(extended.get("servingStatus") or raw.get("servingStatus") or "").strip().upper()
    detail_names = extract_status_details_names(extended)
    budget_obj = raw.get("budget") if isinstance(raw.get("budget"), dict) else None
    policy = str(budget_obj.get("policy") or "").strip().upper() if budget_obj else ""
    amount = _safe_decimal(budget_obj.get("amount")) if budget_obj else None

    return {
        "adType": "portfolios",
        "portfolioId": str(raw.get("portfolioId") or ""),
        "name": str(raw.get("name") or ""),
        "state": str(raw.get("state") or "").strip().upper(),
        "inBudget": raw.get("inBudget"),
        "servingStatus": serving_status,
        "servingStatusDetails": detail_names,
        "budgetPolicy": policy,
        "budgetAmount": amount,
        "budgetObj": budget_obj,
    }


# ---------------------------------------------------------------------------
# Planning helpers (reset / boost / portfolio)
# ---------------------------------------------------------------------------

def plan_campaign_reset(
    campaigns: List[Dict[str, Any]],
    reset_budget: Decimal = RESET_BUDGET_INR,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Return (planned_updates, skipped_records) for Midnight Reset."""
    target = round_money_half_up(reset_budget)
    updates: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    for c in campaigns:
        if c["state"] != "ENABLED":
            continue
        if c["budgetType"] != "DAILY":
            skipped.append({"item": c, "reason": f"NON_DAILY_BUDGET ({c['budgetType'] or 'UNKNOWN'})"})
            continue
        if c["budget"] is None:
            skipped.append({"item": c, "reason": "MISSING_BUDGET"})
            continue
        if c["budget"] == target:
            skipped.append({"item": c, "reason": "ALREADY_AT_RESET_BUDGET"})
            continue
        updates.append(
            {
                "item": c,
                "oldBudget": c["budget"],
                "newBudget": target,
            }
        )
    return updates, skipped


def plan_campaign_boost(
    campaigns: List[Dict[str, Any]],
    ist_dt: datetime,
    max_daily_budget: Optional[Decimal] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Return (planned_updates, skipped_records) for Boost run (+10% / +6% IST)."""
    multiplier = get_boost_multiplier(ist_dt)
    updates: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []

    for c in campaigns:
        if c["state"] != "ENABLED":
            continue
        if c["budgetType"] != "DAILY":
            if c["servingStatus"] == "CAMPAIGN_OUT_OF_BUDGET" or "OUT_OF_BUDGET" in c["servingStatus"]:
                skipped.append({"item": c, "reason": f"NON_DAILY_BUDGET ({c['budgetType'] or 'UNKNOWN'})"})
            continue
        bumpable, reason = is_bumpable_serving_status(c["servingStatus"], c["servingStatusDetails"])
        if not bumpable:
            if "OUT_OF_BUDGET" in c["servingStatus"] or any("OUT_OF_BUDGET" in d for d in c["servingStatusDetails"]):
                skipped.append({"item": c, "reason": f"BLOCKED_STATUS ({reason})"})
            continue
        if c["budget"] is None or c["budget"] <= Decimal("0"):
            skipped.append({"item": c, "reason": "MISSING_OR_ZERO_BUDGET"})
            continue

        new_budget = compute_boosted_budget(c["budget"], multiplier)
        if new_budget <= c["budget"]:
            skipped.append({"item": c, "reason": "NO_INCREASE_AFTER_ROUNDING"})
            continue
        if max_daily_budget is not None and new_budget > max_daily_budget:
            skipped.append(
                {
                    "item": c,
                    "reason": f"EXCEEDS_MAX_DAILY_BUDGET ({format_inr(new_budget)} > {format_inr(max_daily_budget)})",
                }
            )
            continue

        updates.append(
            {
                "item": c,
                "oldBudget": c["budget"],
                "newBudget": new_budget,
                "multiplier": str(multiplier),
            }
        )
    return updates, skipped


def plan_portfolio_boost(portfolios: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Return (planned_updates, skipped_records) for OOB budgeted portfolios (+INR 300.00)."""
    updates: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []

    for p in portfolios:
        if p["state"] != "ENABLED":
            continue
        is_oob = (p["inBudget"] is False) or (p["servingStatus"] == "PORTFOLIO_OUT_OF_BUDGET")
        if not is_oob:
            continue
        if p["budgetPolicy"] not in BUDGETED_PORTFOLIO_POLICIES or p["budgetObj"] is None or p["budgetAmount"] is None:
            skipped.append({"item": p, "reason": f"UNBUDGETED_OR_NO_CAP ({p['budgetPolicy'] or 'NONE'})"})
            continue
        new_amount = round_money_half_up(p["budgetAmount"] + PORTFOLIO_BOOST_INR)
        preserved_budget = _build_preserved_portfolio_budget(p["budgetObj"], new_amount)
        updates.append(
            {
                "item": p,
                "oldBudget": p["budgetAmount"],
                "newBudget": new_amount,
                "payload": {
                    "portfolioId": p["portfolioId"],
                    "name": p["name"],
                    "state": p["state"],
                    "budget": preserved_budget,
                },
            }
        )
    return updates, skipped


def _build_preserved_portfolio_budget(budget_obj: Dict[str, Any], new_amount: Decimal) -> Dict[str, Any]:
    """Preserve policy, currencyCode, startDate, and endDate when present and non-empty.

    Explicitly omits endDate (or any optional field) when absent, None, or empty string
    because live DATE_RANGE portfolios may have startDate without endDate.
    """
    preserved: Dict[str, Any] = {"amount": new_amount}
    for key in ("policy", "currencyCode", "startDate", "endDate"):
        val = budget_obj.get(key)
        if val is not None and str(val).strip() != "":
            preserved[key] = val
    return preserved


# ---------------------------------------------------------------------------
# Batch PUT helpers with strict per-item 200/207 verification
# ---------------------------------------------------------------------------

def _parse_v3_batch_response(
    response: Any,
    root_key: str,
    id_field: str,
    batch_items: List[Dict[str, Any]],
) -> Tuple[Set[str], Dict[str, str]]:
    """Parse {root_key: {success: [...], error: [...]}} returning (succeeded_ids, errors_by_id)."""
    if not isinstance(response, dict) or not isinstance(response.get(root_key), dict):
        raise AdsApiError(f"Malformed batch PUT response: missing '{root_key}' object")
    block = response[root_key]
    successes = block.get("success") or []
    errors = block.get("error") or []

    succeeded_ids: Set[str] = set()
    errors_by_id: Dict[str, str] = {}

    for s in successes:
        if isinstance(s, dict):
            sid = s.get(id_field)
            if sid is not None:
                succeeded_ids.add(str(sid))
            elif isinstance(s.get("index"), int) and 0 <= s["index"] < len(batch_items):
                succeeded_ids.add(str(batch_items[s["index"]][id_field]))

    for e in errors:
        if isinstance(e, dict):
            eid = e.get(id_field)
            if eid is None and isinstance(e.get("index"), int) and 0 <= e["index"] < len(batch_items):
                eid = batch_items[e["index"]][id_field]
            key = str(eid) if eid is not None else "UNKNOWN"
            errors_by_id[key] = json.dumps(e.get("errors") or e)

    return succeeded_ids, errors_by_id


def _parse_sd_batch_response(
    response: Any,
    batch_items: List[Dict[str, Any]],
) -> Tuple[Set[str], Dict[str, str]]:
    """Parse SD PUT /sd/campaigns array response (or defensive dict form)."""
    if isinstance(response, list):
        succeeded_ids: Set[str] = set()
        errors_by_id: Dict[str, str] = {}
        for idx, item in enumerate(response):
            if not isinstance(item, dict):
                continue
            cid = item.get("campaignId")
            if cid is None and idx < len(batch_items):
                cid = batch_items[idx]["campaignId"]
            key = str(cid) if cid is not None else f"INDEX_{idx}"
            code = str(item.get("code") or "").strip().upper()
            if code == "SUCCESS":
                succeeded_ids.add(key)
            else:
                desc = str(item.get("description") or code or "UNKNOWN_ERROR")
                errors_by_id[key] = desc
        return succeeded_ids, errors_by_id

    if isinstance(response, dict) and ("success" in response or "error" in response):
        return _parse_v3_batch_response({"campaigns": response}, "campaigns", "campaignId", batch_items)

    raise AdsApiError("Malformed SD PUT /sd/campaigns response")


def apply_sp_updates(
    config: Dict[str, str],
    access_token: str,
    profile_id: str,
    updates: List[Dict[str, Any]],
    opener: Optional[Callable[..., Any]] = None,
) -> Tuple[Set[str], Dict[str, str]]:
    url = f"{config['api_host']}/sp/campaigns"
    headers = build_ads_headers(
        config["client_id"], access_token, profile_id, SP_CAMPAIGN_MEDIA_TYPE, SP_CAMPAIGN_MEDIA_TYPE
    )
    ok_ids: Set[str] = set()
    err_map: Dict[str, str] = {}
    for chunk in _chunked(updates, BATCH_SIZE_SP):
        batch = [
            {
                "campaignId": u["item"]["campaignId"],
                "budget": {"budgetType": "DAILY", "budget": u["newBudget"]},
            }
            for u in chunk
        ]
        _, resp = http_request_json(
            "PUT", url, headers, encode_json_with_exact_decimals({"campaigns": batch}), (200, 207), opener=opener
        )
        chunk_ok, chunk_err = _parse_v3_batch_response(resp, "campaigns", "campaignId", batch)
        ok_ids.update(chunk_ok)
        err_map.update(chunk_err)
    return ok_ids, err_map


def apply_sb_updates(
    config: Dict[str, str],
    access_token: str,
    profile_id: str,
    updates: List[Dict[str, Any]],
    opener: Optional[Callable[..., Any]] = None,
) -> Tuple[Set[str], Dict[str, str]]:
    url = f"{config['api_host']}/sb/v4/campaigns"
    headers = build_ads_headers(
        config["client_id"], access_token, profile_id, SB_CAMPAIGN_MEDIA_TYPE, SB_CAMPAIGN_MEDIA_TYPE
    )
    ok_ids: Set[str] = set()
    err_map: Dict[str, str] = {}
    for chunk in _chunked(updates, BATCH_SIZE_SB):
        batch = [
            {
                "campaignId": u["item"]["campaignId"],
                "budget": u["newBudget"],
                "budgetType": "DAILY",
            }
            for u in chunk
        ]
        _, resp = http_request_json(
            "PUT", url, headers, encode_json_with_exact_decimals({"campaigns": batch}), (200, 207), opener=opener
        )
        chunk_ok, chunk_err = _parse_v3_batch_response(resp, "campaigns", "campaignId", batch)
        ok_ids.update(chunk_ok)
        err_map.update(chunk_err)
    return ok_ids, err_map


def apply_sd_updates(
    config: Dict[str, str],
    access_token: str,
    profile_id: str,
    updates: List[Dict[str, Any]],
    opener: Optional[Callable[..., Any]] = None,
) -> Tuple[Set[str], Dict[str, str]]:
    url = f"{config['api_host']}/sd/campaigns"
    headers = build_ads_headers(
        config["client_id"], access_token, profile_id, "application/json", "application/json"
    )
    ok_ids: Set[str] = set()
    err_map: Dict[str, str] = {}
    for chunk in _chunked(updates, BATCH_SIZE_SD):
        batch = [
            {
                "campaignId": u["item"]["rawCampaignId"],
                "budget": u["newBudget"],
            }
            for u in chunk
        ]
        _, resp = http_request_json(
            "PUT", url, headers, encode_json_with_exact_decimals(batch), (200, 207), opener=opener
        )
        chunk_ok, chunk_err = _parse_sd_batch_response(resp, batch)
        ok_ids.update(chunk_ok)
        err_map.update(chunk_err)
    return ok_ids, err_map


def apply_portfolio_updates(
    config: Dict[str, str],
    access_token: str,
    profile_id: str,
    updates: List[Dict[str, Any]],
    opener: Optional[Callable[..., Any]] = None,
) -> Tuple[Set[str], Dict[str, str]]:
    url = f"{config['api_host']}/portfolios"
    headers = build_ads_headers(
        config["client_id"], access_token, profile_id, PORTFOLIO_MEDIA_TYPE, PORTFOLIO_MEDIA_TYPE
    )
    ok_ids: Set[str] = set()
    err_map: Dict[str, str] = {}
    for chunk in _chunked(updates, BATCH_SIZE_PORTFOLIOS):
        batch = [u["payload"] for u in chunk]
        _, resp = http_request_json(
            "PUT", url, headers, encode_json_with_exact_decimals({"portfolios": batch}), (200, 207), opener=opener
        )
        chunk_ok, chunk_err = _parse_v3_batch_response(resp, "portfolios", "portfolioId", batch)
        ok_ids.update(chunk_ok)
        err_map.update(chunk_err)
    return ok_ids, err_map


# ---------------------------------------------------------------------------
# Main orchestrator
# ---------------------------------------------------------------------------

def run_bot(
    config: Dict[str, str],
    profile_arg: str = "both",
    ad_types_arg: str = "all",
    mode_arg: str = "auto",
    apply_changes: bool = False,
    force_reset: bool = False,
    ignore_cooldown: bool = False,
    max_daily_budget: Optional[Decimal] = None,
    seller_reset_budget: Decimal = RESET_BUDGET_INR,
    vendor_reset_budget: Decimal = RESET_BUDGET_INR,
    record_log: bool = False,
    sync_snapshots: Optional[bool] = None,
    state_file: str = DEFAULT_STATE_FILE,
    audit_file: str = DEFAULT_AUDIT_FILE,
    now: Optional[datetime] = None,
    opener: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """Run the full bot workflow across selected profiles and ad types."""
    current_ist = now_ist(now)
    mode = resolve_mode(mode_arg, current_ist, force_reset=force_reset)
    ad_types = parse_ad_types(ad_types_arg)
    profiles = get_profiles(config, normalize_profile_selector(profile_arg))
    reset_budgets = {
        "seller": parse_money(seller_reset_budget, field_name="seller_reset_budget"),
        "vendor": parse_money(vendor_reset_budget, field_name="vendor_reset_budget"),
    }

    state = load_state_with_supabase(config, state_file, opener=opener)
    access_token = fetch_ads_access_token(config, opener=opener)

    audit_entries: List[Dict[str, Any]] = []
    profile_summaries: List[Dict[str, Any]] = []
    portfolio_names_by_profile: Dict[str, Dict[str, str]] = {}
    has_errors = False
    state_dirty = False
    should_log_supabase = bool(apply_changes or record_log)
    sb_url, sb_key = _supabase_creds(config)
    should_sync_snapshots = (
        bool(sync_snapshots)
        if sync_snapshots is not None
        else bool(sb_url and sb_key)
    )

    for label, profile_id in profiles:
        summary: Dict[str, Any] = {
            "profile": label,
            "profileId": profile_id,
            "mode": mode,
            "apply": apply_changes,
            "cooldownSkipped": False,
            "billingAlerts": [],
            "planned": 0,
            "updated": 0,
            "failed": 0,
        }

        if mode == "boost" and not ignore_cooldown:
            remaining = check_cooldown_remaining_minutes(state, profile_id, current_ist)
            if remaining is not None:
                summary["cooldownSkipped"] = True
                summary["cooldownRemainingMinutes"] = remaining
                audit_entries.append(
                    _make_audit_entry(
                        current_ist, mode, label, profile_id, "all", "", "PROFILE_COOLDOWN",
                        None, None, "SKIPPED_COOLDOWN",
                        extra={"cooldown_remaining_minutes": remaining},
                    )
                )
                profile_summaries.append(summary)
                if should_log_supabase:
                    log_summary_to_supabase(config, summary, current_ist, not apply_changes, opener=opener)
                continue

        # 1. Read all requested ad types FIRST for pre-flight billing check.
        scanned_by_type: Dict[str, List[Dict[str, Any]]] = {}
        all_scanned_records: List[Dict[str, Any]] = []
        read_failed = False

        for ad_type in ad_types:
            try:
                if ad_type == "sp":
                    raw_items = list_sp_campaigns(config, access_token, profile_id, opener=opener)
                    norm = [normalize_campaign("sp", r) for r in raw_items]
                elif ad_type == "sb":
                    raw_items = list_sb_campaigns(config, access_token, profile_id, opener=opener)
                    norm = [normalize_campaign("sb", r) for r in raw_items]
                elif ad_type == "sd":
                    raw_items = list_sd_campaigns(config, access_token, profile_id, opener=opener)
                    norm = [normalize_campaign("sd", r) for r in raw_items]
                elif ad_type == "portfolios":
                    raw_items = list_portfolios(config, access_token, profile_id, opener=opener)
                    norm = [normalize_portfolio(r) for r in raw_items]
                    portfolio_names_by_profile[profile_id] = {
                        str(p.get("portfolioId") or ""): str(p.get("name") or "")
                        for p in norm
                        if p.get("portfolioId")
                    }
                else:
                    continue
                scanned_by_type[ad_type] = norm
                all_scanned_records.extend(norm)
            except AdsApiError as exc:
                read_failed = True
                has_errors = True
                summary["failed"] += 1
                audit_entries.append(
                    _make_audit_entry(
                        current_ist, mode, label, profile_id, ad_type, "", "LIST_ERROR",
                        None, None, "ERROR", error=str(exc),
                    )
                )

        if read_failed:
            audit_entries.append(
                _make_audit_entry(
                    current_ist, mode, label, profile_id, "all", "", "PREFLIGHT_READ_FAILED",
                    None, None, "ABORTED_READ_ERROR",
                    error="Aborting profile mutations because pre-flight scan failed.",
                )
            )
            profile_summaries.append(summary)
            if should_log_supabase:
                log_summary_to_supabase(config, summary, current_ist, not apply_changes, opener=opener)
            continue

        # 2. Pre-flight billing alert abort (per profile).
        alerts = detect_billing_alerts(all_scanned_records)
        if alerts:
            has_errors = True
            summary["billingAlerts"] = alerts
            audit_entries.append(
                _make_audit_entry(
                    current_ist, mode, label, profile_id, "all", "", "BILLING_ALERT_ABORT",
                    None, None, "ABORTED_BILLING_ALERT",
                    error=", ".join(alerts),
                )
            )
            profile_summaries.append(summary)
            if should_log_supabase:
                log_summary_to_supabase(config, summary, current_ist, not apply_changes, opener=opener)
            continue

        # 3. Plan updates for each requested ad type.
        profile_any_boost_applied = False
        apply_dispatch = {
            "sp": apply_sp_updates,
            "sb": apply_sb_updates,
            "sd": apply_sd_updates,
            "portfolios": apply_portfolio_updates,
        }

        for ad_type in ad_types:
            records = scanned_by_type.get(ad_type, [])
            if ad_type == "portfolios":
                if mode == "reset":
                    continue  # Never reset portfolio budgets
                updates, skipped = plan_portfolio_boost(records)
            elif mode == "reset":
                updates, skipped = plan_campaign_reset(records, reset_budget=reset_budgets[label])
            else:
                updates, skipped = plan_campaign_boost(records, current_ist, max_daily_budget=max_daily_budget)

            for sk in skipped:
                item = sk["item"]
                eid = item.get("campaignId") or item.get("portfolioId") or ""
                old_b = item.get("budget") if ad_type != "portfolios" else item.get("budgetAmount")
                audit_entries.append(
                    _make_audit_entry(
                        current_ist, mode, label, profile_id, ad_type, eid, item.get("name", ""),
                        old_b, None, "SKIPPED", error=sk["reason"],
                    )
                )

            if not updates:
                continue

            summary["planned"] += len(updates)

            if not apply_changes:
                for u in updates:
                    item = u["item"]
                    eid = item.get("campaignId") or item.get("portfolioId") or ""
                    audit_entries.append(
                        _make_audit_entry(
                            current_ist, mode, label, profile_id, ad_type, eid, item.get("name", ""),
                            u["oldBudget"], u["newBudget"], "DRY_RUN_PLANNED",
                        )
                    )
                continue

            # Live batch PUT
            try:
                ok_ids, err_map = apply_dispatch[ad_type](
                    config, access_token, profile_id, updates, opener=opener
                )
            except AdsApiError as exc:
                has_errors = True
                summary["failed"] += len(updates)
                for u in updates:
                    item = u["item"]
                    eid = item.get("campaignId") or item.get("portfolioId") or ""
                    audit_entries.append(
                        _make_audit_entry(
                            current_ist, mode, label, profile_id, ad_type, eid, item.get("name", ""),
                            u["oldBudget"], u["newBudget"], "ERROR", error=str(exc),
                        )
                    )
                continue

            for u in updates:
                item = u["item"]
                eid = str(item.get("campaignId") or item.get("portfolioId") or "")
                if eid in err_map:
                    has_errors = True
                    summary["failed"] += 1
                    audit_entries.append(
                        _make_audit_entry(
                            current_ist, mode, label, profile_id, ad_type, eid, item.get("name", ""),
                            u["oldBudget"], u["newBudget"], "ERROR", error=err_map[eid],
                        )
                    )
                elif eid in ok_ids:
                    summary["updated"] += 1
                    if mode == "boost":
                        profile_any_boost_applied = True
                    audit_entries.append(
                        _make_audit_entry(
                            current_ist, mode, label, profile_id, ad_type, eid, item.get("name", ""),
                            u["oldBudget"], u["newBudget"], "UPDATED",
                        )
                    )
                else:
                    has_errors = True
                    summary["failed"] += 1
                    audit_entries.append(
                        _make_audit_entry(
                            current_ist, mode, label, profile_id, ad_type, eid, item.get("name", ""),
                            u["oldBudget"], u["newBudget"], "ERROR",
                            error="Item missing from PUT success/error response",
                        )
                    )

        if apply_changes and mode == "boost" and profile_any_boost_applied:
            record_boost_cooldown(state, profile_id, current_ist)
            state_dirty = True

        profile_summaries.append(summary)
        if should_log_supabase:
            summary_for_log = {
                **summary,
                "actions": [e for e in audit_entries if e.get("profile") == label],
            }
            log_summary_to_supabase(config, summary_for_log, current_ist, not apply_changes, opener=opener)

    if state_dirty:
        save_state_with_supabase(config, state_file, state, opener=opener)
    append_audit_entries(audit_file, audit_entries)

    snapshot_sync: Optional[Dict[str, Any]] = None
    if should_sync_snapshots:
        try:
            snapshot_sync = sync_ads_performance_snapshots(
                config,
                access_token,
                profiles,
                portfolio_names_by_profile,
                current_ist,
                opener=opener,
            )
            print(f"[INFO] Ads snapshot sync result: {json.dumps(snapshot_sync)}", flush=True)
        except Exception as exc:
            print(f"[WARN] Ads snapshot sync skipped due to error: {exc}", flush=True)
            snapshot_sync = {"saved": False, "error": str(exc)}

    return {
        "timestampIst": current_ist.isoformat(),
        "mode": mode,
        "apply": apply_changes,
        "adTypes": ad_types,
        "profiles": profile_summaries,
        "entries": audit_entries,
        "hasErrors": has_errors,
        "snapshotSync": snapshot_sync,
    }


def format_run_report(result: Dict[str, Any]) -> str:
    mode_label = "LIVE APPLY" if result["apply"] else "DRY-RUN"
    lines = [
        f"Amazon Ads Budget Bot ({mode_label}) | mode={result['mode']} | ad_types={','.join(result['adTypes'])} | {result['timestampIst']}",
        "-" * 90,
    ]
    for p in result["profiles"]:
        if p["cooldownSkipped"]:
            lines.append(
                f"[{p['profile'].upper():6s} | {p['profileId']}] SKIPPED (cooldown: {p.get('cooldownRemainingMinutes')} min remaining)"
            )
        elif p["billingAlerts"]:
            lines.append(
                f"[{p['profile'].upper():6s} | {p['profileId']}] ABORTED — BILLING ALERT: {', '.join(p['billingAlerts'])}"
            )
        else:
            lines.append(
                f"[{p['profile'].upper():6s} | {p['profileId']}] planned={p['planned']} updated={p['updated']} failed={p['failed']}"
            )

    interesting = [e for e in result["entries"] if e["status"] != "SKIPPED"]
    if interesting:
        lines.append("")
        lines.append("Actions:")
        for e in interesting:
            old_s = format_inr(Decimal(e["old_budget"])) if e["old_budget"] is not None else "-"
            new_s = format_inr(Decimal(e["new_budget"])) if e["new_budget"] is not None else "-"
            err_s = f" | error={e['error']}" if e["error"] else ""
            lines.append(
                f"  [{e['profile'].upper()}/{e['ad_type']}] {e['status']:22s} ID={e['id']} "
                f"{e['name']!r}: {old_s} -> {new_s}{err_s}"
            )
    else:
        lines.append("")
        lines.append("No mutations planned or applied.")

    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Amazon Ads API budget bot (SP v3, SB v4, SD, Portfolios). Dry-run by default."
    )
    parser.add_argument(
        "--env-file",
        default=DEFAULT_ENV_FILE,
        help="Optional local .env fallback path (process env vars always take precedence).",
    )
    parser.add_argument(
        "--profile",
        choices=("both", "seller", "vendor"),
        default="both",
        help="Target profile(s): both (default), seller, or vendor.",
    )
    parser.add_argument(
        "--ad-types",
        default="all",
        help="all (default) or comma-separated subset: sp,sb,sd,portfolios",
    )
    parser.add_argument(
        "--mode",
        choices=("auto", "reset", "boost"),
        default="auto",
        help="auto (default: reset in 00:00–00:45 IST, else boost), reset, or boost.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Execute live PUT updates (default is dry-run with zero mutations).",
    )
    parser.add_argument(
        "--force-reset",
        action="store_true",
        help="Allow --mode reset outside 00:00–00:45 IST.",
    )
    parser.add_argument(
        "--ignore-cooldown",
        action="store_true",
        help="Bypass the 25-minute per-profile boost cooldown.",
    )
    parser.add_argument(
        "--max-daily-budget",
        default=None,
        help="Optional safety ceiling in INR; campaigns exceeding it are skipped.",
    )
    parser.add_argument(
        "--seller-reset-budget",
        default=str(RESET_BUDGET_INR),
        help="Midnight reset budget in INR for Seller profile (default: 100.00).",
    )
    parser.add_argument(
        "--vendor-reset-budget",
        default=str(RESET_BUDGET_INR),
        help="Midnight reset budget in INR for Vendor profile (default: 100.00).",
    )
    parser.add_argument(
        "--record-log",
        action="store_true",
        help="Write dry-run summaries to Supabase ads_budget_logs as well.",
    )
    parser.add_argument("--state-file", default=DEFAULT_STATE_FILE, help="Local cooldown state JSON path.")
    parser.add_argument("--audit-file", default=DEFAULT_AUDIT_FILE, help="Local audit JSONL log path.")
    parser.add_argument("--json", action="store_true", help="Print structured JSON output.")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        config = load_ads_config(args.env_file)
        cap = (
            parse_money(args.max_daily_budget, field_name="max_daily_budget")
            if args.max_daily_budget is not None
            else None
        )
        seller_reset = parse_money(args.seller_reset_budget, field_name="seller_reset_budget")
        vendor_reset = parse_money(args.vendor_reset_budget, field_name="vendor_reset_budget")
        result = run_bot(
            config=config,
            profile_arg=args.profile,
            ad_types_arg=args.ad_types,
            mode_arg=args.mode,
            apply_changes=bool(args.apply),
            force_reset=bool(args.force_reset),
            ignore_cooldown=bool(args.ignore_cooldown),
            max_daily_budget=cap,
            seller_reset_budget=seller_reset,
            vendor_reset_budget=vendor_reset,
            record_log=bool(args.record_log),
            state_file=args.state_file,
            audit_file=args.audit_file,
        )
    except (ConfigError, AdsApiError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(format_run_report(result))

    return 1 if result["hasErrors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
