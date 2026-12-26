"""
ads_strategy.py - Strategy modes (Conservative / Aggressive / Hybrid), IST Dayparting,
and 7-day read-only Shadow Mode simulator for eHomeKart Ads Bot.

Config is stored in Supabase Storage `bot-sessions/ads_strategy_config.json` so no DB
schema migration is required.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import re
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))
STRATEGY_CONFIG_OBJECT = "ads_strategy_config.json"
VALID_MODES = ("normal", "conservative", "aggressive", "hybrid")


def default_strategy_config() -> dict[str, Any]:
    return {
        "mode": "normal",
        "lookback_days": 10,
        "acos_stop_pct": 35.0,
        "acos_boost_pct": 15.0,
        "boost_multiplier": 2.0,
        "dayparting_enabled": False,
        "peak_start_hour": 10,
        "peak_end_hour": 22,
    }


def normalize_strategy_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    base = default_strategy_config()
    if not isinstance(raw, dict):
        return base
    mode = str(raw.get("mode") or base["mode"]).strip().lower()
    if mode not in VALID_MODES:
        mode = "normal"
    try:
        lookback_days = max(1, min(60, int(raw.get("lookback_days", base["lookback_days"]))))
    except (TypeError, ValueError):
        lookback_days = base["lookback_days"]
    try:
        acos_stop = max(1.0, min(200.0, float(raw.get("acos_stop_pct", base["acos_stop_pct"]))))
    except (TypeError, ValueError):
        acos_stop = base["acos_stop_pct"]
    try:
        acos_boost = max(1.0, min(100.0, float(raw.get("acos_boost_pct", base["acos_boost_pct"]))))
    except (TypeError, ValueError):
        acos_boost = base["acos_boost_pct"]
    try:
        boost_mult = max(1.0, min(5.0, float(raw.get("boost_multiplier", base["boost_multiplier"]))))
    except (TypeError, ValueError):
        boost_mult = base["boost_multiplier"]
    try:
        pk_start = max(0, min(23, int(raw.get("peak_start_hour", base["peak_start_hour"]))))
    except (TypeError, ValueError):
        pk_start = base["peak_start_hour"]
    try:
        pk_end = max(0, min(24, int(raw.get("peak_end_hour", base["peak_end_hour"]))))
    except (TypeError, ValueError):
        pk_end = base["peak_end_hour"]
    return {
        "mode": mode,
        "lookback_days": lookback_days,
        "acos_stop_pct": acos_stop,
        "acos_boost_pct": acos_boost,
        "boost_multiplier": round(boost_mult, 2),
        "dayparting_enabled": bool(raw.get("dayparting_enabled", False)),
        "peak_start_hour": pk_start,
        "peak_end_hour": pk_end,
    }


def effective_strategy_mode(
    base_mode: str,
    *,
    dayparting_enabled: bool = False,
    peak_start_hour: int = 10,
    peak_end_hour: int = 22,
    now_ist: datetime | None = None,
) -> str:
    """Resolve effective mode accounting for IST peak-hour dayparting."""
    norm = str(base_mode or "normal").strip().lower()
    if norm not in VALID_MODES:
        norm = "normal"
    if norm == "normal" or not dayparting_enabled:
        return norm
    dt = (now_ist or datetime.now(IST)).astimezone(IST)
    hr = dt.hour
    if peak_start_hour <= peak_end_hour:
        in_peak = peak_start_hour <= hr < peak_end_hour
    else:
        in_peak = hr >= peak_start_hour or hr < peak_end_hour
    return "aggressive" if in_peak else "conservative"


def evaluate_ads_strategy(
    acos_7d_pct: float | None,
    mode: str,
    *,
    acos_stop_pct: float = 35.0,
    acos_boost_pct: float = 15.0,
    boost_multiplier: float = 2.0,
) -> dict[str, Any]:
    """Return {'action': 'stop'|'boost_2x'|'normal', 'multiplier': float, 'reason': str}."""
    norm = str(mode or "normal").strip().lower()
    if norm not in VALID_MODES:
        norm = "normal"
    if norm == "normal":
        return {"action": "normal", "multiplier": 1.0, "reason": "strategy_normal"}
    if acos_7d_pct is None or acos_7d_pct < 0:
        return {"action": "normal", "multiplier": 1.0, "reason": "no_7d_acos"}

    mult = max(1.0, min(5.0, float(boost_multiplier or 2.0)))
    if norm in ("conservative", "hybrid") and acos_7d_pct > acos_stop_pct:
        return {
            "action": "stop",
            "multiplier": 0.0,
            "reason": f"acos_7d {acos_7d_pct:.1f}% > stop {acos_stop_pct:.1f}%",
        }
    if norm in ("aggressive", "hybrid") and acos_7d_pct < acos_boost_pct:
        return {
            "action": "boost_2x",
            "multiplier": mult,
            "reason": f"acos_7d {acos_7d_pct:.1f}% < boost {acos_boost_pct:.1f}% ({mult:g}x)",
        }
    return {"action": "normal", "multiplier": 1.0, "reason": "within_band"}


def simulate_ads_strategies(
    campaign_rows: list[dict[str, Any]],
    *,
    acos_stop_pct: float = 35.0,
    acos_boost_pct: float = 15.0,
) -> dict[str, dict[str, Any]]:
    """Read-only 7d Shadow Mode simulator comparing conservative, aggressive, and hybrid."""
    results: dict[str, dict[str, Any]] = {}
    for mode in VALID_MODES:
        stopped_count = 0
        boosted_count = 0
        spend_saved = 0.0
        extra_boost = 0.0
        for row in campaign_rows:
            spend = max(0.0, float(row.get("spend") or row.get("budget_added") or 0.0))
            acos = row.get("acos_7d_pct")
            acos_val = float(acos) if acos is not None else None
            dec = evaluate_ads_strategy(
                acos_val,
                mode,
                acos_stop_pct=acos_stop_pct,
                acos_boost_pct=acos_boost_pct,
            )
            if dec["action"] == "stop":
                stopped_count += 1
                spend_saved += spend
            elif dec["action"] == "boost_2x":
                boosted_count += 1
                extra_boost += spend
        results[mode] = {
            "stopped_count": stopped_count,
            "boosted_count": boosted_count,
            "spend_saved_inr": round(spend_saved, 2),
            "extra_boost_inr": round(extra_boost, 2),
            "net_delta_inr": round(extra_boost - spend_saved, 2),
        }
    return results


def load_ads_strategy_config(client: Any) -> dict[str, Any]:
    if client is None:
        return default_strategy_config()
    try:
        raw = client.storage.from_("bot-sessions").download(STRATEGY_CONFIG_OBJECT)
        parsed = json.loads(raw.decode("utf-8"))
        return normalize_strategy_config(parsed)
    except Exception:
        return default_strategy_config()


def save_ads_strategy_config(client: Any, cfg: dict[str, Any]) -> dict[str, Any]:
    norm = normalize_strategy_config(cfg)
    if client is not None:
        payload = json.dumps(norm).encode("utf-8")
        client.storage.from_("bot-sessions").upload(
            STRATEGY_CONFIG_OBJECT,
            payload,
            {"content-type": "application/json", "x-upsert": "true"},
        )
    return norm


def parse_acos_value(text: str | None) -> float | None:
    """Parse an Amazon Ads ACOS cell like '18.5%', '1,234.0%', or '—' into a float or None."""
    if text is None:
        return None
    s = str(text).strip()
    if not s or s in ("—", "-", "--", "N/A", "n/a", "NA"):
        return None
    m = re.search(r"(-?\d+(?:,\d{3})*(?:\.\d+)?)\s*%?", s)
    if not m:
        return None
    try:
        val = float(m.group(1).replace(",", ""))
    except ValueError:
        return None
    return val if val >= 0 else None


def compute_lookback_date_range(
    lookback_days: int, *, today: date | None = None
) -> tuple[date, date]:
    """Return inclusive (start_date, end_date) for the last N completed days (ending yesterday)."""
    n = max(1, min(60, int(lookback_days)))
    ref = today or datetime.now(IST).date()
    end_d = ref - timedelta(days=1)
    start_d = end_d - timedelta(days=n - 1)
    return start_d, end_d


def classify_campaign_rows_by_acos(
    rows: list[dict[str, Any]],
    mode: str,
    *,
    acos_stop_pct: float = 35.0,
    acos_boost_pct: float = 15.0,
) -> dict[str, list[dict[str, Any]]]:
    """Partition campaign rows into {'stop': [...], 'boost_2x': [...], 'normal': [...]}."""
    buckets: dict[str, list[dict[str, Any]]] = {"stop": [], "boost_2x": [], "normal": []}
    for row in rows:
        acos_raw = row.get("acos_pct")
        if acos_raw is None and "acos_text" in row:
            acos_raw = parse_acos_value(row.get("acos_text"))
        try:
            acos_val = float(acos_raw) if acos_raw is not None else None
        except (TypeError, ValueError):
            acos_val = None
        dec = evaluate_ads_strategy(
            acos_val,
            mode,
            acos_stop_pct=acos_stop_pct,
            acos_boost_pct=acos_boost_pct,
        )
        entry = {**row, "acos_pct": acos_val, "reason": dec["reason"]}
        buckets[dec["action"]].append(entry)
    return buckets
