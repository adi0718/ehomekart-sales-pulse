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
import time
from difflib import SequenceMatcher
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


def load_master_mapping(
    excel_path: Path,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Return (by_sku, by_ek_sku, by_final_ek) dictionaries with PER-PIECE unit_cogs."""
    wb = openpyxl.load_workbook(excel_path, read_only=True, data_only=True)
    by_sku: dict[str, dict[str, Any]] = {}
    by_ek_sku: dict[str, dict[str, Any]] = {}
    by_final_ek: dict[str, dict[str, Any]] = {}

    if "MASTER.MAP" in wb.sheetnames:
        ws = wb["MASTER.MAP"]
        rows = ws.iter_rows(values_only=True)
        headers = [str(h).strip() if h is not None else "" for h in next(rows)]
        idx = {h: i for i, h in enumerate(headers)}

        for r in rows:
            sku = str(r[idx["SKU"]] or "").strip() if idx.get("SKU") is not None else ""
            ek_sku = str(r[idx["EK - SKU"]] or "").strip() if idx.get("EK - SKU") is not None else ""
            final_ek = str(r[idx["FINAL EK-SKU"]] or "").strip() if idx.get("FINAL EK-SKU") is not None else ""
            brand = str(r[idx["BRAND"]] or "").strip() if idx.get("BRAND") is not None else ""
            cat2 = str(r[idx["Category2"]] or "").strip() if idx.get("Category2") is not None else ""
            cat1 = str(r[idx["Category"]] or "").strip() if idx.get("Category") is not None else ""
            tag = str(r[idx["Product Tag"]] or "").strip() if idx.get("Product Tag") is not None else ""
            try:
                pack_qty = max(int(float(r[idx["QTY"]] or 1)), 1) if idx.get("QTY") is not None else 1
            except (TypeError, ValueError):
                pack_qty = 1
            base_cost_raw = r[idx["Base Cost"]] if idx.get("Base Cost") is not None else 0
            try:
                pack_cost = float(base_cost_raw or 0)
            except (TypeError, ValueError):
                pack_cost = 0.0
            # Store per-single-piece COGS because KpiRow multiplies unit_cogs * (qty * pack_qty)
            per_piece_cogs = round(pack_cost / pack_qty, 2) if pack_cost > 0 else 0.0

            category = cat2 or (tag if tag and tag != "0" else "") or cat1 or brand or "MISC"
            info = {
                "ek_sku": ek_sku or sku,
                "brand": brand,
                "category_name": category,
                "unit_cogs": per_piece_cogs,
            }
            if sku:
                by_sku[sku] = info
                by_sku[sku.lower()] = info
            if final_ek and (final_ek not in by_final_ek or (by_final_ek[final_ek]["unit_cogs"] == 0 and per_piece_cogs > 0)):
                by_final_ek[final_ek] = info
                by_final_ek[final_ek.lower()] = info
            if ek_sku and (ek_sku not in by_ek_sku or (by_ek_sku[ek_sku]["unit_cogs"] == 0 and per_piece_cogs > 0)):
                by_ek_sku[ek_sku] = info
                by_ek_sku[ek_sku.lower()] = info

    if "Anant MAPPING" in wb.sheetnames:
        ws_an = wb["Anant MAPPING"]
        rows_an = ws_an.iter_rows(values_only=True)
        headers_an = [str(h).strip() if h is not None else "" for h in next(rows_an)]
        idx_an = {h: i for i, h in enumerate(headers_an)}
        for r in rows_an:
            raw_sku = str(r[idx_an.get("SKU", 2)] or "").strip()
            final_ek = str(r[idx_an.get("FINAL EK - SKU", 6)] or "").strip()
            if not final_ek:
                continue
            ek_sku = final_ek.split(" | ")[0].strip()
            brand = str(r[idx_an.get("BRAND", 7)] or "").strip()
            cat2 = str(r[idx_an.get("Category", 10)] or "").strip() or "MISC"
            try:
                pack_qty = max(int(final_ek.split(" | ")[1]), 1) if " | " in final_ek else 1
            except (TypeError, ValueError):
                pack_qty = 1
            try:
                pack_cost = float(r[idx_an.get("BASE COST", 3)] or 0)
            except (TypeError, ValueError):
                pack_cost = 0.0
            per_piece = round(pack_cost / pack_qty, 2) if pack_cost > 0 else 0.0
            info = {"ek_sku": ek_sku, "brand": brand, "category_name": cat2, "unit_cogs": per_piece}
            if raw_sku and raw_sku not in by_sku:
                by_sku[raw_sku] = info
                by_sku[raw_sku.lower()] = info
            if final_ek not in by_final_ek or (by_final_ek[final_ek]["unit_cogs"] == 0 and per_piece > 0):
                by_final_ek[final_ek] = info
                by_final_ek[final_ek.lower()] = info
            if ek_sku not in by_ek_sku or (by_ek_sku[ek_sku]["unit_cogs"] == 0 and per_piece > 0):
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
            if parent_sku not in by_ek_sku or (by_ek_sku[parent_sku]["unit_cogs"] == 0 and base_cost > 0):
                existing_cat = by_ek_sku.get(parent_sku, {}).get("category_name")
                info = {
                    "ek_sku": parent_sku,
                    "brand": brand,
                    "category_name": existing_cat or brand or "MISC",
                    "unit_cogs": base_cost,
                }
                by_ek_sku[parent_sku] = info
                by_ek_sku[parent_sku.lower()] = info

    return by_sku, by_ek_sku, by_final_ek


def _is_white_background_or_banner(path: Path) -> int:
    """Inspect a tiny 48x48 sample with PIL; return penalty (+180 for white bg, 0 for natural lifestyle)."""
    try:
        with Image.open(path) as im:
            rgb = im.convert("RGB").resize((48, 48))
            px = list(rgb.getdata())
            border = [
                px[i]
                for i in range(48 * 48)
                if i < 96 or i >= 48 * 46 or i % 48 < 2 or i % 48 >= 46
            ]
            bw = sum(
                1 for r, g, b in border
                if r >= 232 and g >= 232 and b >= 232 and max(r, g, b) - min(r, g, b) <= 15
            ) / max(len(border), 1)
            aw = sum(
                1 for r, g, b in px
                if r >= 238 and g >= 238 and b >= 238 and max(r, g, b) - min(r, g, b) <= 12
            ) / max(len(px), 1)
            if bw >= 0.40 or aw >= 0.50:
                return 180
            if bw <= 0.15:
                return -25
            return 0
    except Exception:
        return 0


def score_image_candidate(
    path: Path,
    with_io: bool = False,
) -> tuple[int, float, str]:
    """Lower score = clean, text-free lifestyle photo (2026/2025/NEW/ZZ, no white bg, no text overlays)."""
    p_str = str(path).lower()
    name = path.stem.lower().strip()
    score = 50

    # Recency / folder preference (ZZ = new)
    if "2026" in p_str:
        score -= 70
    elif "2025" in p_str:
        score -= 50
    elif "2024" in p_str:
        score -= 20

    if any(k in p_str for k in ("new", "latest", "final")):
        score -= 25
    if any(k in p_str for k in ("\\zz\\", "/zz/", "-zz", "zz-", " zz ")):
        score -= 15
    if any(k in p_str for k in ("\\old\\", "/old/", " old ", "\\extra\\", ".picasaoriginals")):
        score += 70

    # Strong lifestyle & no-text signals (0 / 00 / ALT 0 / Gemini / Lifestyle folders are text-free!)
    if name in {"0", "00", "alt 0", "alt0", "0_0"} or name.startswith(("alt 0", "alt_0")):
        score -= 100
    if any(k in p_str for k in ("lifestyle", "lifstyel", "outdoor", "garden", "park", "gemini_generated", "chatgpt image")):
        score -= 80
    if any(k in p_str for k in ("white bg", "white_bg", "white-bg", "studio_white")):
        score += 180

    # Penalize text/graphic-heavy listing cards (page-000x, untitled design, infographics, brochures, 1..8)
    if any(k in p_str for k in ("untitled design", "_page-", "ilovepdf", "infographic", "banner", "brochure", "\\ebc\\", "/ebc/", "\\mnc\\", "/mnc/", "bullet")):
        score += 90
    if name in {"1", "01", "2", "3", "4", "5", "6", "7", "8"}:
        score += 25
    if name.startswith(("ad", "screenshot", "whatsapp")):
        score += 80

    mtime = 0.0
    if with_io:
        score += _is_white_background_or_banner(path)
        try:
            mtime = path.stat().st_mtime
        except OSError:
            mtime = 0.0
    return (score, -mtime, name)


def _pick_best_candidate(matches: list[Path]) -> Path:
    matches.sort(key=lambda p: score_image_candidate(p, with_io=False))
    top_n = matches[:12]
    top_n.sort(key=lambda p: score_image_candidate(p, with_io=True))
    return top_n[0]


def build_image_index(roots: list[Path]) -> list[tuple[Path, str, str]]:
    """Index all images as (path, folder_norm, stem_norm) keeping full relative subpath."""
    indexed: list[tuple[Path, str, str]] = []
    for root in roots:
        if not root.exists():
            continue
        for dirpath, _dirnames, filenames in os.walk(root):
            dp = Path(dirpath)
            try:
                rel_parts = dp.relative_to(root).parts
            except ValueError:
                rel_parts = dp.parts[-4:]
            folder_norm = normalize_key(" ".join(rel_parts))
            for fn in filenames:
                ext = Path(fn).suffix.lower()
                if ext not in IMAGE_EXTS:
                    continue
                fp = dp / fn
                indexed.append((fp, folder_norm, normalize_key(Path(fn).stem)))
    return indexed


def _expand_sku_keys(raw: str) -> list[str]:
    """Generate ordered normalized keys from most specific (color) to model token."""
    keys: list[str] = []
    if not raw:
        return keys
    core = raw.split(" | ")[0].strip()
    variants = [core]
    # Strip pack words / suffixes
    stripped_pack = re.sub(
        r"[_-]?(two|three|four|five|six|eight|ten|twelve|twenty|single|ek\d+|new\d*|rk\d*|bb|hh\d*|chairs?.*)$",
        "",
        core,
        flags=re.I,
    ).strip("-_")
    if stripped_pack:
        variants.append(stripped_pack)
    # Strip trailing -M / -PLN / -DX / -EV / -RIDER etc. or brand prefix (FR-, PG_, OKP-, EK-, PI-)
    if "_" in core:
        variants.append(core.split("_")[0])
    no_brand = re.sub(r"^(FR-|PG_|PG-|OKP-|EK-|PI-|HB-)", "", stripped_pack or core, flags=re.I)
    if no_brand:
        variants.append(no_brand)
    # Also strip model suffixes like -M, -PLN, -DX, -RIDER, -3IN1, -10IN1
    no_suffix = re.sub(r"[-_](M|PLN|DX|PLUS|SUPER|JR|SR|RIDER|\d+IN\d+)$", "", no_brand, flags=re.I)
    if no_suffix:
        variants.append(no_suffix)
    # Specific model alias fallbacks for known catalog folders
    up = core.upper()
    if "STRAW" in up:
        variants.append("straw")
    if "BALANCER" in up:
        variants.append("balancer")
    if "CARRYCOT" in up or "COZY" in up:
        variants.append("carrycot")
    if "4114" in up and "4116" in up:
        variants.extend(["pg4114", "pg4116", "4116"])
    if "602" in up or "BALLS" in up:
        variants.extend(["pg601", "pg602", "piballs"])
    if "JUPITER" in up:
        variants.extend(["jupiter", "rider", "trike"])
    if "GLIDE" in up:
        variants.extend(["glide", "scooter", "rush"])
    if "CHERRY" in up:
        variants.extend(["cherry", "swing", "lehar"])
    if "BEDRAIL" in up:
        variants.extend(["bedrail", "bed"])
    if "HERBY" in up:
        variants.extend(["herby", "walker"])

    for v in variants:
        nk = normalize_key(v)
        if nk and len(nk) >= 3 and nk not in keys:
            keys.append(nk)
    return keys


def find_best_image(
    sku: str,
    ek_sku: str,
    indexed: list[tuple[Path, str, str]],
    raw_variants: list[str] | None = None,
) -> Path | None:
    """Match a FINAL EK-SKU (and its color variants) to its best real product photo."""
    candidates_keys: list[str] = []
    # Color-specific raw channel SKUs first, then FINAL EK-SKU / base EK-SKU
    for r in [*(raw_variants or []), sku, ek_sku]:
        for k in _expand_sku_keys(r):
            if k not in candidates_keys:
                candidates_keys.append(k)

    # Pass 1: exact substring match in folder path or stem (requiring >=4 chars or exact token)
    for key in candidates_keys:
        if len(key) < 4 and key not in {"602", "246"}:
            continue
        matches: list[Path] = []
        for fp, folder_norm, stem_norm in indexed:
            if key in folder_norm or key in stem_norm:
                matches.append(fp)
        if matches:
            return _pick_best_candidate(matches)

    # Pass 1.5: Multi-token color/model match (e.g. FR-LEHAR_Pink -> 'lehar' AND 'pink' anywhere in path)
    for r in [*(raw_variants or []), sku, ek_sku]:
        core = r.split(" | ")[0].strip()
        toks = [
            normalize_key(t)
            for t in re.split(r"[-_]+", re.sub(r"^(FR-|PG_|PG-|OKP-|EK-|PI-|HB-)", "", core, flags=re.I))
        ]
        toks = [t for t in toks if len(t) >= 3]
        if len(toks) >= 2:
            matches = []
            for fp, folder_norm, stem_norm in indexed:
                combined = folder_norm + stem_norm
                if all(t in combined for t in toks):
                    matches.append(fp)
            if matches:
                return _pick_best_candidate(matches)

    # Pass 2: Fuzzy / close folder similarity match (e.g. FR-RABBIT-RIDER-3IN1 -> FR-RABBIT-3IN1-M)
    core_norm = normalize_key(ek_sku.split(" | ")[0])
    if core_norm:
        best_ratio = 0.0
        best_matches: list[Path] = []
        seen_folders: dict[str, float] = {}
        for fp, folder_norm, stem_norm in indexed:
            if folder_norm not in seen_folders:
                seen_folders[folder_norm] = SequenceMatcher(None, core_norm, folder_norm[-len(core_norm) - 6 :]).ratio()
            ratio = seen_folders[folder_norm]
            if ratio > 0.58:
                if ratio > best_ratio + 0.02:
                    best_ratio = ratio
                    best_matches = [fp]
                elif abs(ratio - best_ratio) <= 0.02:
                    best_matches.append(fp)
        if best_matches:
            return _pick_best_candidate(best_matches)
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
    parser.add_argument("--only-missing", action="store_true", help="Only upload thumbnails when image_url or COGS is missing")
    parser.add_argument("--final-only", action="store_true", help="Only process FINAL EK-SKU ('BASE | QTY') rows")
    args = parser.parse_args()

    print(f"Loading SKU mapping from {DEFAULT_EXCEL}...")
    by_sku, by_ek_sku, by_final_ek = load_master_mapping(DEFAULT_EXCEL)
    print(f"Loaded {len(by_sku) // 2} SKU rows, {len(by_ek_sku) // 2} EK-SKU rows, {len(by_final_ek) // 2} FINAL EK-SKU rows.")

    print("Indexing product pictures (FUNRIDE, PLAYGRO, OK-PLAY, OTHER)...")
    indexed = build_image_index(DEFAULT_PIC_ROOTS)
    print(f"Indexed {len(indexed)} product image files.")

    client = None
    sku_rows: list[dict[str, Any]] = []
    raw_variants_by_final: dict[str, list[str]] = {}
    if not args.dry_run:
        from supabase import create_client
        url = os.getenv("SUPABASE_URL", "").strip()
        key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
        if not url or not key:
            raise RuntimeError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set (or pass --dry-run).")
        client = create_client(url, key)
        res = client.table("sku_catalog").select("*").execute()
        sku_rows = res.data or []
        # Gather raw color variants & active FINAL EK-SKUs from oms_orders
        ords = client.table("oms_orders").select("product_sku_code,channel_sku_raw").execute().data or []
        for o in ords:
            pk = (o.get("product_sku_code") or "").strip()
            rw = (o.get("channel_sku_raw") or "").strip()
            if pk and rw:
                lst = raw_variants_by_final.setdefault(pk, [])
                if rw not in lst:
                    lst.append(rw)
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
        existing_url = row.get("image_url") or ""
        if args.final_only and " | " not in sku and "placehold.co" not in existing_url:
            continue
        base_part = sku.split(" | ")[0].strip() if " | " in sku else sku
        meta = (
            by_final_ek.get(sku)
            or by_final_ek.get(sku.lower())
            or by_ek_sku.get(base_part)
            or by_ek_sku.get(base_part.lower())
            or by_sku.get(sku)
            or by_sku.get(sku.lower())
            or by_sku.get(base_part)
            or by_sku.get(base_part.lower())
        )
        if not meta and "_" in base_part:
            b2 = base_part.split("_")[0]
            meta = by_ek_sku.get(b2) or by_ek_sku.get(b2.lower())

        ek_sku = meta["ek_sku"] if meta else base_part
        unit_cogs = meta["unit_cogs"] if meta and meta["unit_cogs"] > 0 else float(row.get("unit_cogs") or 0)
        category = (
            meta["category_name"]
            if meta and meta.get("category_name") and meta["category_name"] != "MISC"
            else (row.get("category_name") or (meta.get("category_name") if meta else "MISC") or "MISC")
        )
        if unit_cogs > 0:
            cogs_matched += 1

        existing_url = row.get("image_url") or ""
        image_url = existing_url
        if args.only_missing and existing_url:
            img_matched += 1
        else:
            img_path = find_best_image(sku, ek_sku, indexed, raw_variants_by_final.get(sku))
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
                    base_url = client.storage.from_("sku-images").get_public_url(storage_path).rstrip("?")
                    image_url = f"{base_url}?v={int(time.time())}"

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
    final_rows = [u for u in updates if " | " in u["product_sku_code"]]
    if final_rows:
        print(f"FINAL EK-SKU w/ photo: {sum(1 for u in final_rows if u['image_url'])} / {len(final_rows)}")
        print(f"FINAL EK-SKU w/ COGS : {sum(1 for u in final_rows if u['unit_cogs'] > 0)} / {len(final_rows)}")
    for sample in final_rows[:6] or updates[:6]:
        print(f"  {sample['product_sku_code']:22s} | cat={sample['category_name']:10s} | cogs=₹{sample['unit_cogs']}")


if __name__ == "__main__":
    main()
