"""
accounting_export.py - Pure DB + CSV + Google Drive writer for Accounting CSV exports.

Zero Playwright / zero browser usage.
Responsibilities:
  1. Normalize SKU codes (strip " | <pack>" suffix) and compute shipped unit qty (qty * pack_qty).
  2. Aggregate unexported shipped orders into sorted (SKU, QTY) CSV rows.
  3. Save CSV into <DAILY_SLIPS_ROOT>/<YYYY-MM-DD>/ACCOUNTING_OUT_<YYYY-MM-DD>_<HHMM>.csv.
  4. Sync pending `public.accounting_exports` rows (drive_written_at IS NULL) onto Google Drive.
"""

from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import io
import os
import re
from pathlib import Path
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))
SHIPPED_STATUSES = ("Shipped", "In Transit", "Delivered")
DEFAULT_DRIVE_ROOT = Path(
    os.getenv("DAILY_PACKING_SLIPS_ROOT", r"G:\My Drive\ORDERS\DAILY_PACKING_SLIPS")
)


def normalize_sku(raw_sku: str | None) -> str:
    """Strip OMSGuru pack suffix (e.g. 'PG_1116N | 4' -> 'PG_1116N') and trim whitespace."""
    s = str(raw_sku or "").strip()
    if "|" in s:
        s = s.split("|", 1)[0].strip()
    return s


def compute_shipped_units(order_row: dict[str, Any]) -> int:
    """Return total individual units shipped for an oms_orders row (qty * max(pack_qty, 1))."""
    try:
        qty = int(float(order_row.get("qty") or 0))
    except Exception:
        qty = 0
    try:
        pack_qty = max(int(float(order_row.get("pack_qty") or 1)), 1)
    except Exception:
        pack_qty = 1
    if qty <= 0:
        return 0
    return qty * pack_qty


def is_shipped_status(status: str | None) -> bool:
    """True only for orders that have actually left the warehouse."""
    norm = str(status or "").strip().lower()
    return norm in ("shipped", "in transit", "delivered")


def aggregate_shipped_orders(
    orders: list[dict[str, Any]],
    already_exported_ids: set[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Filter out non-shipped and already-exported rows, then aggregate by SKU.

    Returns (aggregated_rows, item_rows, summary).
    - aggregated_rows: sorted list of {"sku": str, "qty": int}
    - item_rows: list of normalized rows ready for `accounting_export_items`
    - summary: {"order_count", "total_skus", "total_qty", "date_range_start", "date_range_end"}
    """
    sku_totals: dict[str, int] = {}
    item_rows: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    dates: list[str] = []

    for row in orders:
        if not isinstance(row, dict):
            continue
        sub_id = str(row.get("channel_sub_order_id") or "").strip()
        if not sub_id or sub_id in already_exported_ids or sub_id in seen_ids:
            continue
        if not is_shipped_status(row.get("order_status")):
            continue
        sku = normalize_sku(row.get("product_sku_code") or row.get("listing_sku_code"))
        units = compute_shipped_units(row)
        if not sku or units <= 0:
            continue

        seen_ids.add(sub_id)
        sku_totals[sku] = sku_totals.get(sku, 0) + units
        ship_dt = str(row.get("shipment_date") or row.get("order_date") or "").strip()
        if ship_dt:
            dates.append(ship_dt)
        item_rows.append(
            {
                "channel_sub_order_id": sub_id,
                "sku": sku,
                "qty": units,
                "order_status": str(row.get("order_status") or "").strip(),
                "shipment_date": ship_dt or None,
            }
        )

    aggregated = [{"sku": k, "qty": sku_totals[k]} for k in sorted(sku_totals.keys())]
    dates_sorted = sorted(dates)
    summary = {
        "order_count": len(item_rows),
        "total_skus": len(aggregated),
        "total_qty": sum(x["qty"] for x in aggregated),
        "date_range_start": dates_sorted[0] if dates_sorted else None,
        "date_range_end": dates_sorted[-1] if dates_sorted else None,
    }
    return aggregated, item_rows, summary


def build_accounting_csv(aggregated_rows: list[dict[str, Any]]) -> str:
    """Render clean CSV with exact header SKU,QTY sorted by SKU."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["SKU", "QTY"])
    for row in sorted(aggregated_rows, key=lambda r: str(r.get("sku") or "")):
        sku = str(row.get("sku") or "").strip()
        qty = int(row.get("qty") or 0)
        if sku and qty > 0:
            writer.writerow([sku, qty])
    return buf.getvalue()


def make_export_filename(now_ist: datetime | None = None) -> tuple[str, str, str]:
    """Return (export_id, date_ist, filename) for the given IST timestamp."""
    dt = now_ist or datetime.now(IST)
    date_ist = dt.strftime("%Y-%m-%d")
    hhmm = dt.strftime("%H%M")
    compact_date = dt.strftime("%Y%m%d")
    export_id = f"ACC-{compact_date}-{hhmm}-{dt.strftime('%S')}"
    filename = f"ACCOUNTING_OUT_{date_ist}_{hhmm}.csv"
    return export_id, date_ist, filename


def write_csv_to_drive(
    date_ist: str,
    filename: str,
    csv_content: str,
    drive_root: Path | None = None,
) -> Path:
    """Write CSV bytes atomically to <drive_root>/<date_ist>/<filename>."""
    base = (drive_root or DEFAULT_DRIVE_ROOT).resolve()
    safe_date = str(date_ist or "").strip()
    safe_name = Path(str(filename or "")).name
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", safe_date) or not safe_name.endswith(".csv"):
        raise ValueError(f"Invalid accounting export path parts: date={date_ist!r}, filename={filename!r}")
    out_dir = (base / safe_date).resolve()
    if not out_dir.is_relative_to(base):
        raise ValueError(f"Accounting export date escapes drive_root: {date_ist!r}")
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = (out_dir / safe_name).resolve()
    if not out_path.is_relative_to(out_dir):
        raise ValueError(f"Accounting export filename escapes dir: {filename!r}")
    tmp_path = out_dir / f".{safe_name}.{os.getpid()}.tmp"
    tmp_path.write_text(csv_content, encoding="utf-8", newline="")
    tmp_path.replace(out_path)
    return out_path


def sync_pending_drive_exports(
    client: Any,
    drive_root: Path | None = None,
    limit: int = 20,
) -> int:
    """Pure-file sync: write any accounting_exports rows with drive_written_at IS NULL to Google Drive."""
    base = drive_root or DEFAULT_DRIVE_ROOT
    if not base.exists() or not base.is_dir():
        return 0
    try:
        res = (
            client.table("accounting_exports")
            .select("export_id,date_ist,filename,csv_content")
            .is_("drive_written_at", "null")
            .order("created_at", desc=False)
            .limit(limit)
            .execute()
        )
    except Exception as exc:
        msg = str(exc)
        if "PGRST205" in msg or "does not exist" in msg or "Could not find the table" in msg:
            return 0
        raise

    written = 0
    now_iso = datetime.now(timezone.utc).isoformat()
    for row in res.data or []:
        export_id = str(row.get("export_id") or "").strip()
        date_ist = str(row.get("date_ist") or "").strip()
        filename = str(row.get("filename") or "").strip()
        csv_content = str(row.get("csv_content") or "")
        if not export_id or not date_ist or not filename or not csv_content:
            continue
        out_path = write_csv_to_drive(date_ist, filename, csv_content, drive_root=base)
        (
            client.table("accounting_exports")
            .update({"file_path": str(out_path), "drive_written_at": now_iso})
            .eq("export_id", export_id)
            .execute()
        )
        written += 1
    return written


if __name__ == "__main__":
    from ops_journal import _get_client
    from amazon_session_store import load_office_env

    load_office_env(Path(__file__).resolve().parent.parent / ".env")
    sb = _get_client()
    if sb is None:
        raise SystemExit("SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY not configured.")
    count = sync_pending_drive_exports(sb)
    print(f"Synced {count} pending accounting CSV export(s) to {DEFAULT_DRIVE_ROOT}")
