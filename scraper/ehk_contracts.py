"""Single source of truth for cross-layer EHOMEKART_SALES_PULSE contracts (Python)."""

from __future__ import annotations

import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any

# Printers & MRP defaults (must match frontend/src/config/contracts.ts)
DEFAULT_LABEL_PRINTER = "TSC DA310"
DEFAULT_INVOICE_PRINTER = "HP LaserJet Pro MFP M126 plus series"
DEFAULT_DF_SMALL_LABEL_PRINTER = "TSC DA310 (Copy 1)"
DEFAULT_DF_LARGE_LABEL_PRINTER = "HP LaserJet Pro MFP M126 plus series"

DEFAULT_LABEL_SETTINGS: dict[str, Any] = {
    "paper": "4x6",
    "scaling": "fit",
    "orientation": "auto",
    "duplex": "simplex",
    "copies": 1,
}
DEFAULT_INVOICE_SETTINGS: dict[str, Any] = {
    "paper": "A5",
    "scaling": "fit",
    "orientation": "portrait",
    "duplex": "simplex",
    "copies": 1,
}
DEFAULT_DF_SMALL_LABEL_SETTINGS: dict[str, Any] = {
    "paper": "50x25mm",
    "scaling": "noscale",
    "orientation": "portrait",
    "duplex": "simplex",
    "copies": 1,
    "layout": "1-up",
    "offset_x_mm": 0,
    "offset_y_mm": 0,
}
DEFAULT_DF_LARGE_LABEL_SETTINGS: dict[str, Any] = {
    "paper": "A5",
    "scaling": "noscale",
    "orientation": "landscape",
    "duplex": "simplex",
    "copies": 1,
    "layout": "2x3",
    "offset_x_mm": 0,
    "offset_y_mm": 0,
}

# Channels that share ops_jobs.type='scan' but do NOT belong to Orders tab / OMS lane
NON_ORDERS_SCAN_CHANNELS: tuple[str, ...] = ("print_queue", "print", "asin_health_scan")

# Canonical channel aliases
_CHANNEL_ALIASES: dict[str, str] = {
    "flex": "flex",
    "sellerflex": "flex",
    "amazon_flex": "flex",
    "amazon flex": "flex",
    "df": "df",
    "amazon_df": "df",
    "amazon df": "df",
    "direct": "df",
    "fc": "fc",
    "firstcry": "fc",
    "fk": "flipkart",
    "flipkart": "flipkart",
    "oms": "oms",
    "omsguru": "oms",
    "amazon": "amazon_sc",
    "amazon_sc": "amazon_sc",
    "amzsc": "amazon_sc",
}

_FALSY_VALUES = frozenset(("0", "false", "no", "off", ""))


def is_env_flag_enabled(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() not in _FALSY_VALUES


def is_oms_only_mode() -> bool:
    return is_env_flag_enabled("EHK_OMS_ONLY_MODE", default=True)


def is_oms_allow_ads() -> bool:
    return is_env_flag_enabled("EHK_OMS_ALLOW_ADS", default=True)


def normalize_channel(raw: str | None) -> str:
    s = str(raw or "").strip().lower()
    return _CHANNEL_ALIASES.get(s, s)


def validate_date_str(date_str: str | None) -> str:
    s = str(date_str or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        raise ValueError(f"Invalid date_str (expected YYYY-MM-DD): {date_str!r}")
    datetime.strptime(s, "%Y-%m-%d")
    return s


def resolve_daily_slips_root(default: str = r"G:\My Drive\ORDERS\DAILY_PACKING_SLIPS") -> Path:
    """Resolve packing slips root consistently across both legacy env var names."""
    for env_name in ("DAILY_PACKING_SLIPS_ROOT", "DAILY_SLIPS_DIR"):
        val = str(os.getenv(env_name) or "").strip()
        if val:
            return Path(val)
    for letter in ("H", "G", "D", "E", "F"):
        cand = Path(f"{letter}:\\My Drive\\ORDERS\\DAILY_PACKING_SLIPS")
        if cand.exists():
            return cand
    return Path(default)


def normalize_batch_token(raw: str | None) -> str:
    """Normalize batch IDs for exact matching (e.g. '2026-12-31-24' -> 'B24', 'P1798704549760397' -> 'P0397')."""
    s = str(raw or "").strip().upper()
    if not s:
        return ""
    m_date = re.fullmatch(r"\d{4}-\d{2}-\d{2}-(\d+)", s)
    if m_date:
        return f"B{int(m_date.group(1))}"
    m_b = re.fullmatch(r"B0*(\d+)", s)
    if m_b:
        return f"B{int(m_b.group(1))}"
    m_p = re.fullmatch(r"P(\d{5,})", s)
    if m_p:
        return f"P{m_p.group(1)[-4:]}"
    m_ps = re.fullmatch(r"P(\d{1,4})", s)
    if m_ps:
        return f"P{m_ps.group(1).zfill(4)}"
    return s


def batch_matches_filename_token(batch_id: str, filename: str) -> bool:
    """Boundary-anchored match so 'B1' never falsely matches 'B10' or 'B12'."""
    tok = normalize_batch_token(batch_id)
    raw = str(batch_id or "").strip().upper()
    name_up = str(filename or "").upper()
    candidates = [c for c in dict.fromkeys((raw, tok)) if c]
    if not candidates or not name_up:
        return False
    for c in candidates:
        if re.search(rf"(?<![A-Z0-9]){re.escape(c)}(?![A-Z0-9])", name_up):
            return True
    return False
