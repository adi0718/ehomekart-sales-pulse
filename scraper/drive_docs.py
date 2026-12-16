"""
drive_docs.py - Per-channel daily Google Drive folder organizer for packing slips & invoices.

Resolves the synced Google Drive directory (`H:\\My Drive\\ORDERS\\DAILY_PACKING_SLIPS` on laptop or
`G:\\My Drive\\ORDERS\\DAILY_PACKING_SLIPS` on Office PC) and organizes files cleanly into:
  <ROOT>\\YYYY-MM-DD\\Amazon_Flex_HH-MM\\
  <ROOT>\\YYYY-MM-DD\\Amazon_DF_HH-MM\\
  <ROOT>\\YYYY-MM-DD\\FirstCry_HH-MM\\
  <ROOT>\\YYYY-MM-DD\\Flipkart_HH-MM\\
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


def make_run_timestamp(dt: datetime | None = None) -> str:
    ts = dt or datetime.now(IST)
    return ts.strftime("%H-%M")


def get_channel_dir(
    channel_name: str,
    date_ist: str | None = None,
    run_tag: str | None = None,
    create: bool = True,
) -> Path:
    now = datetime.now(IST)
    day = date_ist or now.strftime("%Y-%m-%d")
    tag = re.sub(r"[^A-Za-z0-9_-]+", "-", (run_tag if run_tag is not None else make_run_timestamp(now)).strip()).strip("-")
    base_name = normalize_channel_folder(channel_name)
    folder_name = f"{base_name}_{tag}" if tag else base_name
    folder = get_daily_slips_root() / day / folder_name
    if create:
        folder.mkdir(parents=True, exist_ok=True)
    return folder


def save_channel_doc(
    channel_name: str,
    filename: str,
    data: bytes,
    date_ist: str | None = None,
    run_tag: str | None = None,
) -> Path:
    safe_name = re.sub(r'[<>:"/\\|?*]+', "_", filename.strip())
    dest = get_channel_dir(channel_name, date_ist=date_ist, run_tag=run_tag) / safe_name
    dest.write_bytes(data)
    return dest
