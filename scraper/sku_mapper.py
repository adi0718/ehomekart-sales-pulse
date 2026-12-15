"""
sku_mapper.py - Shared Channel-Aware FINAL EK-SKU & Category2 resolver backed by Supabase sku_mapping.
"""

from __future__ import annotations

import re
from typing import Any

PACK_WORDS = {
    "ONE": 1, "TWO": 2, "THREE": 3, "FOUR": 4, "FIVE": 5, "SIX": 6,
    "EIGHT": 8, "TEN": 10, "TWELVE": 12, "TWENTY": 20,
    "2CHAIRS": 2, "4CHAIRS": 4, "5CHAIRS": 5, "10CHAIRS": 10, "12CHAIRS": 12,
}


def normalize_channel_prefix(channel_name: str) -> str:
    ch = (channel_name or "").strip().lower()
    if "amazon" in ch:
        return "AMAZON"
    if "flipkart" in ch:
        return "FLIPKART"
    if "firstcry" in ch:
        return "FIRSTCRY"
    if "meesho" in ch:
        return "MEESHO"
    return ch.split("-")[0].strip().upper() or "OTHER"


def _infer_pack_qty(sku_str: str) -> int | None:
    upper = (sku_str or "").upper()
    for word, qty in PACK_WORDS.items():
        if re.search(rf"(?:^|[_-]){word}(?:$|[_-])", upper):
            return qty
    m = re.search(r"(\d+)\s*CHAIRS", upper)
    if m:
        return int(m.group(1))
    return None


class SkuMapper:
    def __init__(self, mapping_rows: list[dict[str, Any]]) -> None:
        self.by_platform = {
            r["platform_sku"].upper(): r for r in mapping_rows if r.get("platform_sku")
        }
        self.by_fsn = {
            r["fsn"].upper(): r for r in mapping_rows if r.get("fsn")
        }
        self.by_channel_sku = {
            r["channel_sku"].upper(): r for r in mapping_rows if r.get("channel_sku")
        }
        self.by_base_ek = {
            r["base_ek_sku"].upper(): r for r in mapping_rows if r.get("base_ek_sku")
        }
        self.by_final_ek = {
            r["final_ek_sku"].upper(): r for r in mapping_rows if r.get("final_ek_sku")
        }
        # Sorted longest-first for reliable prefix fallback
        self.base_keys_desc = sorted(self.by_base_ek.keys(), key=len, reverse=True)

    @classmethod
    def from_supabase(cls, client: Any) -> "SkuMapper":
        all_rows: list[dict[str, Any]] = []
        offset = 0
        while True:
            res = client.table("sku_mapping").select("*").range(offset, offset + 999).execute()
            batch = res.data or []
            all_rows.extend(batch)
            if len(batch) < 1000:
                break
            offset += 1000
        return cls(all_rows)

    def resolve(
        self,
        channel_name: str,
        raw_sku: str,
        listing_sku: str = "",
        fallback_category: str = "MISC",
    ) -> dict[str, Any]:
        raw = (raw_sku or "").strip()
        if raw.startswith("UNMAPPED | "):
            raw = raw[len("UNMAPPED | ") :].strip()
        lst = (listing_sku or "").strip()
        prefix = normalize_channel_prefix(channel_name)

        # Match 1: Exact platform_sku (<PREFIX>_<Listing/Raw SKU>)
        exact_m = (
            self.by_platform.get(f"{prefix}_{lst}".upper())
            or self.by_platform.get(f"{prefix}_{raw}".upper())
        )
        # Match 2: FSN / Listing ID (strip leading LST on Flipkart)
        if not exact_m and lst:
            exact_m = self.by_fsn.get(lst.upper()) or (
                self.by_fsn.get(lst[3:].upper()) if lst.upper().startswith("LST") else None
            )
        # Match 3: Raw channel_sku
        if not exact_m:
            exact_m = (
                self.by_channel_sku.get(lst.upper())
                or self.by_channel_sku.get(raw.upper())
            )
        if exact_m:
            return {
                "product_sku_code": exact_m["final_ek_sku"],
                "channel_sku_raw": exact_m.get("channel_sku") or lst or raw or None,
                "brand": exact_m.get("brand"),
                "pack_qty": int(exact_m.get("pack_qty") or 1),
                "category_name": exact_m.get("category2") or fallback_category or "MISC",
            }

        # Match 4: Already a final_ek_sku or base_ek_sku
        m = (self.by_final_ek.get(raw.upper()) or self.by_base_ek.get(raw.upper())) if raw else None
        if m:
            best_raw = lst if (lst and not re.match(r"^(B0[A-Z0-9]{8}|LST)", lst, re.I)) else (raw or lst or None)
            return {
                "product_sku_code": m["final_ek_sku"],
                "channel_sku_raw": best_raw,
                "brand": m.get("brand"),
                "pack_qty": int(m.get("pack_qty") or 1),
                "category_name": m.get("category2") or fallback_category or "MISC",
            }

        # Match 5: Variant / prefix fallback against base_ek_sku (handles -NEW, _Color, FirstCry packs)
        for candidate in (raw, lst):
            cand_up = (candidate or "").upper()
            if not cand_up:
                continue
            # Strip common suffixes like -NEW, -NEW1, -EK21
            cleaned = re.sub(r"-(NEW\d*|EK\d+|BB|RK)$", "", cand_up)
            inferred_pack = _infer_pack_qty(cand_up) or 1
            for base_k in self.base_keys_desc:
                if len(base_k) >= 4 and (
                    cleaned == base_k
                    or cleaned.startswith(f"{base_k}_")
                    or cleaned.startswith(f"{base_k}-")
                ):
                    base_row = self.by_base_ek[base_k]
                    target_final = f"{base_row['base_ek_sku']} | {inferred_pack}"
                    exact_pack_row = self.by_final_ek.get(target_final.upper()) or base_row
                    return {
                        "product_sku_code": target_final,
                        "channel_sku_raw": raw or lst or None,
                        "brand": exact_pack_row.get("brand"),
                        "pack_qty": inferred_pack,
                        "category_name": exact_pack_row.get("category2") or fallback_category or "MISC",
                    }

        # Match 6: Exact/alias & clean base-EK normalization (covers SKUs in MASTER.COST / FK.FSN / Anant MAPPING / new color launches)
        src = raw or lst
        if src:
            cleaned = re.sub(r"-(NEW\d*|EK\d+|BB|RK\d*|SINGLE)$", "", src.strip(), flags=re.I)
            cleaned = re.sub(
                r"_(Red|Blue|Green|Yellow|Pink|Black|White|Orange|Purple|Grey|Gray|Beige|Brown|Cream|Teal|Olive|Multicolor)\d*$",
                "",
                cleaned,
                flags=re.I,
            )
            cleaned = re.sub(r"[-_]*(NEW\d*|EK\d+|BB|RK\d*)$", "", cleaned, flags=re.I).strip("-_")
            inferred_pack = _infer_pack_qty(src) or 1
            up = cleaned.upper()
            if up.startswith(("FR-", "FR_")):
                brand = "FUNRIDE"
            elif up.startswith(("PG_", "PG-", "PG|", "PI-")):
                brand = "PLAYGRO"
            elif up.startswith(("OKP-", "OKP_")):
                brand = "OK-PLAY"
            else:
                brand = "MISC"
            final_sku = f"{cleaned or src} | {inferred_pack}"
            return {
                "product_sku_code": final_sku,
                "channel_sku_raw": raw or lst or None,
                "brand": brand,
                "pack_qty": inferred_pack,
                "category_name": fallback_category or "MISC",
            }

        fallback = "UNMAPPED"
        return {
            "product_sku_code": fallback,
            "channel_sku_raw": raw or lst or None,
            "brand": None,
            "pack_qty": 1,
            "category_name": fallback_category or "MISC",
        }
