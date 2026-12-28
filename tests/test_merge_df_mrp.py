"""Unit test verifying DF merge combines all 4 document types (Labels, Invoices, Small MRP, A5 MRP)."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf

SCRAPER_DIR = Path(__file__).resolve().parent.parent / "scraper"
if str(SCRAPER_DIR) not in sys.path:
    sys.path.insert(0, str(SCRAPER_DIR))

import print_queue as pq


def _make_pdf(path: Path, pages: int) -> None:
    doc = pymupdf.open()
    for i in range(pages):
        pg = doc.new_page(width=288, height=432)
        pg.insert_text((20, 40), f"{path.name} p{i + 1}")
    doc.save(str(path))
    doc.close()


class TestMergePrintItemsDF(unittest.TestCase):
    def test_merge_auto_includes_all_four_df_pdf_types(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tp = root / "TO_PRINT"
            pr = root / "PRINTED"
            tp.mkdir()
            pr.mkdir()

            _make_pdf(tp / "DF_2025_Labels2_B25.pdf", 2)
            _make_pdf(tp / "DF_2025_Invoices2_B25.pdf", 2)
            _make_pdf(tp / "DF_2025_MRP2_B25.pdf", 2)
            _make_pdf(tp / "DF_2025_MRPA5_2_B25.pdf", 1)

            _make_pdf(tp / "DF_1723_Labels1_B23.pdf", 1)
            _make_pdf(tp / "DF_1723_Invoices1_B23.pdf", 1)
            _make_pdf(tp / "DF_1723_MRP1_B23.pdf", 1)
            _make_pdf(tp / "DF_1723_MRPA5_1_B23.pdf", 1)

            # Even when caller passes ONLY Labels + Invoices, merge_print_items must auto-include both MRP PDFs.
            with patch.object(pq, "_get_day_dirs", return_value=(tp, pr, root)), \
                 patch.object(pq, "sync_print_queue_manifest", return_value={}):
                res = pq.merge_print_items(
                    "2026-12-29",
                    [
                        "DF_2025_Labels2_B25.pdf",
                        "DF_2025_Invoices2_B25.pdf",
                        "DF_1723_Labels1_B23.pdf",
                        "DF_1723_Invoices1_B23.pdf",
                    ],
                )

            self.assertEqual(res["labels_pages"], 3)
            self.assertEqual(res["invoices_pages"], 3)
            self.assertEqual(res["small_mrp_count"], 3)
            self.assertEqual(res["large_mrp_count"], 3)
            self.assertTrue(res["small_mrp_file"].startswith("MERGED_DF_"))
            self.assertTrue(res["large_mrp_file"].startswith("MERGED_DF_"))
            self.assertEqual(len(res["moved_sources"]), 8)
            # Parse check: MERGED DF MRP filenames must re-attach to the merged DF group_key
            lbl_meta = pq._parse_pdf_filename(res["labels_file"])
            sml_meta = pq._parse_pdf_filename(res["small_mrp_file"])
            a5_meta = pq._parse_pdf_filename(res["large_mrp_file"])
            self.assertEqual(sml_meta["group_key"], lbl_meta["group_key"])
            self.assertEqual(a5_meta["group_key"], lbl_meta["group_key"])
            self.assertEqual(sml_meta["kind"], "mrp_small")
            self.assertEqual(a5_meta["kind"], "mrp_a5")


if __name__ == "__main__":
    unittest.main()
