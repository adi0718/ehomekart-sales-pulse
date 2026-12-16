"""
import_portal_profits.py - Extract per-portal unit net profit from NEW MASTER CALCULATOR - 2027.xlsx
and store in Supabase private bucket 'bot-sessions/portal_profits.json'.

Sheets & columns:
  - FirstCry   : FC.PIDs   -> 'Profit (after cost)' (col X)
  - Flipkart   : FK.FSN    -> 'Net Profit (Cost)'   (col AC)
  - Amazon DF  : RKW.ASINS -> 'Deal Profit (Cost)'  (col V)
  - Amazon Flex: 3P.ASINS  -> 'Deal Profit (Cost)'  (col Z)
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import openpyxl
from dotenv import load_dotenv
from supabase import create_client

DEFAULT_EXCEL = Path(
    r"H:\My Drive\DOCUMENTS\LISTING - MASTER\MAPPING-BRAND WISE\NEW MASTER CALCULATOR - 2027.xlsx"
)
BUCKET_NAME = "bot-sessions"
OBJECT_NAME = "portal_profits.json"

SHEET_SPECS = [
    ("FIRSTCRY", "FC.PIDs", "Profit (after cost)"),
    ("FLIPKART", "FK.FSN", "Net Profit (Cost)"),
    ("AMAZON_DF", "RKW.ASINS", "Deal Profit (Cost)"),
    ("AMAZON_FLEX", "3P.ASINS", "Deal Profit (Cost)"),
]


def _norm_header(val: Any) -> str:
    return " ".join(str(val or "").replace("\n", " ").split()).strip()


def _to_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return round(float(val), 2)
    try:
        cleaned = str(val).replace("₹", "").replace(",", "").strip()
        if not cleaned or cleaned.startswith("#"):
            return None
        return round(float(cleaned), 2)
    except ValueError:
        return None


def extract_portal_profits(excel_path: Path) -> dict[str, Any]:
    wb = openpyxl.load_workbook(excel_path, read_only=True, data_only=True)
    portals: dict[str, Any] = {}

    for portal_key, sheet_name, profit_header in SHEET_SPECS:
        ws = wb[sheet_name]
        rows_iter = ws.iter_rows(min_row=7, values_only=True)
        raw_hdr = next(rows_iter)
        headers = [_norm_header(h) for h in raw_hdr]
        idx = {h: i for i, h in enumerate(headers) if h}

        id_col = idx.get("ASIN") if "ASIN" in idx else idx.get("FSN")
        sku_col = idx.get("SKU")
        final_col = idx.get("FINAL EK-SKU")
        profit_col = idx.get(profit_header)

        if profit_col is None or sku_col is None:
            raise KeyError(
                f"Missing required column in sheet {sheet_name}: profit={profit_header} idx={profit_col}, sku={sku_col}"
            )

        by_sku: dict[str, float] = {}
        by_id: dict[str, float] = {}
        by_final: dict[str, list[float]] = {}
        valid_rows = 0

        for row in rows_iter:
            if not any(row[:8]):
                continue
            profit_val = _to_float(row[profit_col] if profit_col < len(row) else None)
            if profit_val is None:
                continue

            valid_rows += 1
            raw_sku = str(row[sku_col] or "").strip().upper() if sku_col < len(row) else ""
            raw_id = str(row[id_col] or "").strip().upper() if id_col is not None and id_col < len(row) else ""
            raw_final = (
                str(row[final_col] or "").strip().upper() if final_col is not None and final_col < len(row) else ""
            )

            if raw_sku:
                by_sku[raw_sku] = profit_val
            if raw_id:
                by_id[raw_id] = profit_val
            if raw_final:
                by_final.setdefault(raw_final, []).append(profit_val)

        by_final_avg = {
            k: round(sum(vals) / len(vals), 2)
            for k, vals in by_final.items()
            if vals
        }

        portals[portal_key] = {
            "sheet": sheet_name,
            "column": profit_header,
            "rows": valid_rows,
            "bySku": by_sku,
            "byId": by_id,
            "byFinal": by_final_avg,
        }

    return {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "portals": portals,
    }


def main() -> None:
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        raise RuntimeError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set.")

    data = extract_portal_profits(DEFAULT_EXCEL)
    payload = json.dumps(data, separators=(",", ":")).encode("utf-8")

    client = create_client(url, key)
    buckets = [b.name for b in client.storage.list_buckets()]
    if BUCKET_NAME not in buckets:
        client.storage.create_bucket(BUCKET_NAME, options={"public": False})

    client.storage.from_(BUCKET_NAME).upload(
        OBJECT_NAME,
        payload,
        {"content-type": "application/json", "upsert": "true"},
    )
    for k, info in data["portals"].items():
        print(
            f"  {k:12s} ({info['sheet']} -> {info['column']}): "
            f"{info['rows']} rows | {len(info['bySku'])} SKUs | {len(info['byId'])} IDs | {len(info['byFinal'])} FINAL-SKUs"
        )
    print(f"Uploaded {OBJECT_NAME} ({len(payload)} bytes) to Supabase {BUCKET_NAME}.")


if __name__ == "__main__":
    main()
