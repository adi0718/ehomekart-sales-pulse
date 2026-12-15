"""
import_sku_mapping.py - Load 7-column SKU mapping + Category2 from NEW MASTER CALCULATOR - 2027.xlsx
(Query1 / MASTER.MAP) into Supabase's public.sku_mapping table.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import openpyxl
from dotenv import load_dotenv
from supabase import create_client

DEFAULT_EXCEL = Path(
    r"H:\My Drive\DOCUMENTS\LISTING - MASTER\MAPPING-BRAND WISE\NEW MASTER CALCULATOR - 2027.xlsx"
)


def main() -> None:
    load_dotenv()
    url = os.getenv("SUPABASE_URL", "").strip()
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        raise RuntimeError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set.")

    wb = openpyxl.load_workbook(DEFAULT_EXCEL, read_only=True, data_only=True)
    ws = wb["MASTER.MAP"]
    rows = ws.iter_rows(values_only=True)
    headers = [str(h).strip() if h is not None else "" for h in next(rows)]
    idx = {h: i for i, h in enumerate(headers)}

    by_platform_sku: dict[str, dict[str, Any]] = {}
    for r in rows:
        platform_sku = str(r[idx["PLATFORM_SKU"]] or "").strip()
        channel_sku = str(r[idx["SKU"]] or "").strip()
        base_ek_sku = str(r[idx["EK - SKU"]] or "").strip()
        final_ek_sku = str(r[idx["FINAL EK-SKU"]] or "").strip()
        if not platform_sku or not channel_sku or not final_ek_sku:
            continue

        fsn = str(r[idx["FSN"]] or "").strip() or None
        brand = str(r[idx["BRAND"]] or "").strip() or None
        cat2 = str(r[idx["Category2"]] or "").strip() if idx.get("Category2") is not None else ""
        cat1 = str(r[idx["Category"]] or "").strip() if idx.get("Category") is not None else ""
        category2 = cat2 or cat1 or "MISC"
        try:
            pack_qty = int(float(r[idx["QTY"]] or 1))
        except (TypeError, ValueError):
            pack_qty = 1

        by_platform_sku[platform_sku] = {
            "platform_sku": platform_sku,
            "fsn": fsn,
            "channel_sku": channel_sku,
            "base_ek_sku": base_ek_sku or channel_sku,
            "pack_qty": max(pack_qty, 1),
            "brand": brand,
            "category2": category2,
            "final_ek_sku": final_ek_sku,
        }

    records = list(by_platform_sku.values())
    client = create_client(url, key)
    for i in range(0, len(records), 500):
        client.table("sku_mapping").upsert(records[i : i + 500], on_conflict="platform_sku").execute()
    print(f"Upserted {len(records)} rows (with Category2) into Supabase sku_mapping!")


if __name__ == "__main__":
    main()
