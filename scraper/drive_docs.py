"""
drive_docs.py - Per-channel daily Google Drive folder organizer for packing slips & invoices.

Resolves the synced Google Drive directory (`G:\\My Drive\\ORDERS\\DAILY_PACKING_SLIPS` on Office PC)
and organizes files cleanly into:
  <ROOT>\\YYYY-MM-DD\\Amazon_Flex\\
  <ROOT>\\YYYY-MM-DD\\Amazon_DF\\
  <ROOT>\\YYYY-MM-DD\\FirstCry\\
  <ROOT>\\YYYY-MM-DD\\Flipkart\\
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))
DEFAULT_CANDIDATES = (
    Path(r"G:\My Drive\ORDERS\DAILY_PACKING_SLIPS"),
    Path(r"H:\My Drive\ORDERS\DAILY_PACKING_SLIPS"),
)


def normalize_channel_folder(channel_name: str) -> str:
    c = (channel_name or "").lower()
    if "flex" in c:
        return "Amazon_Flex"
    if "amazon" in c or "df" in c:
        return "Amazon_DF"
    if "firstcry" in c or "first cry" in c:
        return "FirstCry"
    if "flipkart" in c or "fk" in c:
        return "Flipkart"
    clean = re.sub(r"[^A-Za-z0-9_-]+", "_", (channel_name or "Other").strip()).strip("_")
    return clean or "Other"


def get_daily_slips_root() -> Path:
    env_dir = os.getenv("DAILY_SLIPS_DIR", "").strip()
    if env_dir:
        p = Path(env_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p
    # Prefer whichever mounted Google Drive already holds arktraders1@gmail.com's ORDERS/DAILY_PACKING_SLIPS or repo!
    repo_marker_rel = Path(r"DOCUMENTS\LISTING - MASTER\MAPPING-BRAND WISE\COSTING_AGV\EHOMEKART_SALES_PULSE")
    for drive in ("H:", "G:", "D:", "E:", "F:"):
        my_drive = Path(f"{drive}\\My Drive")
        if (my_drive / "ORDERS" / "DAILY_PACKING_SLIPS").exists() or (my_drive / repo_marker_rel).exists():
            target = my_drive / "ORDERS" / "DAILY_PACKING_SLIPS"
            target.mkdir(parents=True, exist_ok=True)
            return target
    for cand in DEFAULT_CANDIDATES:
        if cand.parent.exists():  # only if ORDERS already exists
            cand.mkdir(parents=True, exist_ok=True)
            return cand
    fallback = Path(__file__).resolve().parent.parent / "Data_and_CSVs" / "DAILY_PACKING_SLIPS"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def get_channel_dir(channel_name: str, date_ist: str | None = None) -> Path:
    day = date_ist or datetime.now(IST).strftime("%Y-%m-%d")
    folder = get_daily_slips_root() / day / normalize_channel_folder(channel_name)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def save_channel_doc(
    channel_name: str,
    filename: str,
    data: bytes,
    date_ist: str | None = None,
) -> Path:
    safe_name = re.sub(r'[<>:"/\\|?*]+', "_", filename.strip())
    dest = get_channel_dir(channel_name, date_ist=date_ist) / safe_name
    dest.write_bytes(data)
    return dest
