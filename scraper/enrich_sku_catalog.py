"""
enrich_sku_catalog.py - Enrich Supabase sku_catalog with:
  1. Unit COGS ('Base Cost') & Category from NEW MASTER CALCULATOR - 2027.xlsx (MASTER.MAP / MASTER.COST)
  2. Real product thumbnails matched from H:\\My Drive\\PRODUCT PICTURES (FUNRIDE, PLAYGRO, OK-PLAY, OTHER)
     resized to 240x240 JPEG and uploaded to Supabase Storage ('sku-images' bucket).
"""

from __future__ import annotations

import argparse
import io
import os
import re
from pathlib import Path
from typing import Any

import openpyxl
import pandas as pd
from dotenv import load_dotenv
from PIL import Image

DEFAULT_EXCEL = Path(r"H:\My Drive\DOCUMENTS\LISTING - MASTER\MAPPING-BRAND WISE\NEW MASTER CALCULATOR - 2027.xlsx")
DEFAULT_PIC_ROOTS = [
    Path(r"H:\My Drive\PRODUCT PICTURES\FUNRIDE\PRODUCT PICTURES"),
    Path(r"H:\My Drive\PRODUCT PICTURES\PLAYGRO\PICTURES"),
    Path(r"H:\My Drive\PRODUCT PICTURES\OK-PLAY"),
    Path(r"H:\My Drive\PRODUCT PICTURES\NEW PICTURES - FOR LISTING AND EDITING"),
    Path(r"H:\My Drive\PRODUCT PICTURES\OTHER"),
]
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}


def normalize_key(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def load_master_mapping(excel_path: Path) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Return (by_sku, by_ek_sku) dictionaries from MASTER.MAP & MASTER.COST."""
    wb = openpyxl.load_workbook(excel_path, read_only=True, data_only=True)
    by_sku: dict[str, dict[str, Any]] = {}
    by_ek_sku: dict[str, dict[str, Any]] = {}

    if "MASTER.MAP" in wb.sheetnames:
        ws = wb["MASTER.MAP"]
        rows = ws.iter_rows(values_only=True)
        headers = [str(h).strip() if h is not None else "" for h in next(rows)]
        idx = {h: i for i, h in enumerate(headers)}

        for r in rows:
            sku = str(r[idx["SKU"]] or "").strip() if idx.get("SKU") is not None else ""
            ek_sku = str(r[idx["EK - SKU"]] or "").strip() if idx.get("EK - SKU") is not None else ""
            brand = str(r[idx["BRAND"]] or "").strip() if idx.get("BRAND") is not None else ""
            cat2 = str(r[idx["Category2"]] or "").strip() if idx.get("Category2") is not None else ""
            cat1 = str(r[idx["Category"]] or "").strip() if idx.get("Category") is not None else ""
            tag = str(r[idx["Product Tag"]] or "").strip() if idx.get("Product Tag") is not None else ""
            base_cost_raw = r[idx["Base Cost"]] if idx.get("Base Cost") is not None else 0
            try:
                base_cost = round(float(base_cost_raw or 0), 2)
            except (TypeError, ValueError):
                base_cost = 0.0

            category = cat2 or (tag if tag and tag != "0" else "") or cat1 or brand or "MISC"
            info = {
                "ek_sku": ek_sku or sku,
                "brand": brand,
                "category_name": category,
                "unit_cogs": base_cost,
            }
            if sku:
                by_sku[sku] = info
                by_sku[sku.lower()] = info
            if ek_sku and ek_sku not in by_ek_sku:
                by_ek_sku[ek_sku] = info
                by_ek_sku[ek_sku.lower()] = info

    if "MASTER.COST" in wb.sheetnames:
        ws2 = wb["MASTER.COST"]
        headers2: list[str] | None = None
        for r in ws2.iter_rows(values_only=True):
            if r and r[0] == "PARENT SKU":
                headers2 = [str(h).strip() if h is not None else "" for h in r]
                continue
            if headers2 is None:
                continue
            parent_sku = str(r[0] or "").strip()
            if not parent_sku:
                continue
            brand = str(r[1] or "").strip() if len(r) > 1 else ""
            try:
                base_cost = round(float(r[5] or 0), 2) if len(r) > 5 else 0.0
            except (TypeError, ValueError):
                base_cost = 0.0
            if parent_sku not in by_ek_sku:
                info = {"ek_sku": parent_sku, "brand": brand, "category_name": brand or "MISC", "unit_cogs": base_cost}
                by_ek_sku[parent_sku] = info
                by_ek_sku[parent_sku.lower()] = info

    return by_sku, by_ek_sku


def score_image_candidate(path: Path) -> tuple[int, str]:
    """Lower score = better hero/main image."""
    p_str = str(path).lower()
    name = path.stem.lower()
    score = 50
    if "\\new\\" in p_str or "/new/" in p_str:
        score -= 20
    if "\\extra\\" in p_str or "\\zz\\" in p_str or "\\old\\" in p_str:
        score += 25
    if name in {"1", "01", "main", "hero", "front"}:
        score -= 25
    elif name.startswith("1_") or name.startswith("1-") or name.endswith("_1"):
        score -= 10
    elif "screenshot" in name or "whatsapp" in name:
        score += 15
    return (score, name)


def build_image_index(roots: list[Path]) -> list[tuple[Path, str, str]]:
    """Index all images as (path, folder_norm, stem_norm)."""
    indexed: list[tuple[Path, str, str]] = []
    for root in roots:
        if not root.exists():
            continue
        for dirpath, _dirnames, filenames in os.walk(root):
            dp = Path(dirpath)
            # Build normalized string of the last 2 parent folders
            rel_parts = dp.parts[-3:]
            folder_norm = normalize_key(" ".join(rel_parts))
            for fn in filenames:
                ext = Path(fn).suffix.lower()
                if ext not in IMAGE_EXTS:
                    continue
                fp = dp / fn
                indexed.append((fp, folder_norm, normalize_key(Path(fn).stem)))
    return indexed


def find_best_image(sku: str, ek_sku: str, indexed: list[tuple[Path, str, str]]) -> Path | None:
    """Match a SKU (e.g. PG_6216, FR-RUSH_Yellow, OKP-2021-BG) to its best product image."""
    candidates_keys = []
    for raw in [sku, ek_sku]:
        if not raw:
            continue
        nk = normalize_key(raw)
        if nk and nk not in candidates_keys:
            candidates_keys.append(nk)
        # Strip quantity/pack suffixes like _TWO, -FOUR, _CHAIRS-FIVE, -TEN
        stripped = re.sub(r"[_-]?(two|three|four|five|six|eight|ten|twelve|twenty|chairs?.*)$", "", raw, flags=re.I)
        ns = normalize_key(stripped)
        if ns and len(ns) >= 4 and ns not in candidates_keys:
            candidates_keys.append(ns)
        # Strip color suffix after underscore (e.g. FR-RUSH_Yellow -> FR-RUSH)
        if "_" in raw:
            base_part = raw.split("_")[0]
            nb = normalize_key(base_part)
            if nb and len(nb) >= 4 and nb not in candidates_keys:
                candidates_keys.append(nb)

    for key in candidates_keys:
        matches: list[Path] = []
        for fp, folder_norm, stem_norm in indexed:
            if key in folder_norm or key in stem_norm:
                matches.append(fp)
        if matches:
            matches.sort(key=score_image_candidate)
            return matches[0]
    return None


def make_jpeg_thumbnail(img_path: Path, size: int = 240) -> bytes:
    """Resize image to a crisp square-padded JPEG thumbnail."""
    with Image.open(img_path) as im:
        im = im.convert("RGB")
        im.thumbnail((size, size), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=82, optimize=True)
        return buf.getvalue()


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Enrich sku_catalog with MASTER.MAP COGS & real product images.")
    parser.add_argument("--dry-run", action="store_true", help="Report matches without uploading to Supabase")
    parser.add_argument("--csv-zip", type=str, help="Optional local .csv.zip to source SKU list when offline")
    args = parser.parse_args()

    print(f"Loading SKU mapping from {DEFAULT_EXCEL}...")
    by_sku, by_ek_sku = load_master_mapping(DEFAULT_EXCEL)
    print(f"Loaded {len(by_sku) // 2} SKU rows and {len(by_ek_sku) // 2} EK-SKU rows.")

    print("Indexing product pictures (FUNRIDE, PLAYGRO, OK-PLAY, OTHER)...")
    indexed = build_image_index(DEFAULT_PIC_ROOTS)
    print(f"Indexed {len(indexed)} product image files.")

    client = None
    sku_rows: list[dict[str, Any]] = []
    if not args.dry_run:
        from supabase import create_client
        url = os.getenv("SUPABASE_URL", "").strip()
        key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
        if not url or not key:
            raise RuntimeError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set (or pass --dry-run).")
        client = create_client(url, key)
        res = client.table("sku_catalog").select("*").execute()
        sku_rows = res.data or []
    elif args.csv_zip:
        from sync_oms import read_oms_export
        df = read_oms_export(Path(args.csv_zip))
        for sku in sorted(df["Product Sku Code"].dropna().unique()):
            sku_rows.append({"product_sku_code": str(sku).strip()})
    else:
        default_zip = Path(__file__).resolve().parent.parent / "11810-1797251326.0747order_info.csv.zip"
        from sync_oms import read_oms_export
        df = read_oms_export(default_zip)
        for sku in sorted(df["Product Sku Code"].dropna().unique()):
            sku_rows.append({"product_sku_code": str(sku).strip()})

    cogs_matched = 0
    img_matched = 0
    updates: list[dict[str, Any]] = []

    for row in sku_rows:
        sku = row["product_sku_code"]
        meta = by_sku.get(sku) or by_sku.get(sku.lower()) or by_ek_sku.get(sku) or by_ek_sku.get(sku.lower())
        if not meta and "_" in sku:
            base = sku.split("_")[0]
            meta = by_ek_sku.get(base) or by_ek_sku.get(base.lower())

        ek_sku = meta["ek_sku"] if meta else sku
        unit_cogs = meta["unit_cogs"] if meta else float(row.get("unit_cogs") or 0)
        category = meta["category_name"] if meta else (row.get("category_name") or "MISC")
        if meta and unit_cogs > 0:
            cogs_matched += 1

        img_path = find_best_image(sku, ek_sku, indexed)
        image_url = row.get("image_url") or ""
        if img_path is not None:
            img_matched += 1
            if not args.dry_run and client is not None:
                thumb_bytes = make_jpeg_thumbnail(img_path, size=240)
                safe_name = re.sub(r"[^a-zA-Z0-9_-]", "_", sku)
                storage_path = f"{safe_name}.jpg"
                client.storage.from_("sku-images").upload(
                    storage_path,
                    thumb_bytes,
                    file_options={"content-type": "image/jpeg", "upsert": "true"},
                )
                image_url = client.storage.from_("sku-images").get_public_url(storage_path)

        updates.append({
            "product_sku_code": sku,
            "display_name": row.get("display_name") or sku,
            "category_name": category,
            "unit_cogs": unit_cogs,
            "image_url": image_url,
        })

    if not args.dry_run and client is not None and updates:
        for i in range(0, len(updates), 200):
            client.table("sku_catalog").upsert(updates[i : i + 200], on_conflict="product_sku_code").execute()
        print(f"Updated {len(updates)} rows in Supabase sku_catalog!")

    print("\n--- SKU Enrichment Summary ---")
    print(f"Total SKUs processed : {len(sku_rows)}")
    print(f"Matched Base Cost    : {cogs_matched}")
    print(f"Matched Product Photo: {img_matched}")
    for sample in updates[:6]:
        print(f"  {sample['product_sku_code']:22s} | cat={sample['category_name']:10s} | cogs=₹{sample['unit_cogs']}")


if __name__ == "__main__":
    main()
