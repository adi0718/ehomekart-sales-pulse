"""Contract unit tests for scraper/ehk_contracts.py and Phase 2 invariants."""

from __future__ import annotations

import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRAPER_DIR = ROOT / "scraper"
if str(SCRAPER_DIR) not in sys.path:
    sys.path.insert(0, str(SCRAPER_DIR))

import ehk_contracts as ec  # noqa: E402


class TestEhkContracts(unittest.TestCase):
    def test_default_printers(self) -> None:
        self.assertEqual(ec.DEFAULT_DF_SMALL_LABEL_PRINTER, "TSC DA310 (Copy 1)")
        self.assertNotIn("copy 2", ec.DEFAULT_DF_SMALL_LABEL_PRINTER.lower())
        self.assertEqual(ec.DEFAULT_DF_LARGE_LABEL_SETTINGS["paper"], "A5")
        self.assertEqual(ec.DEFAULT_DF_LARGE_LABEL_SETTINGS["layout"], "2x3")

    def test_normalize_channel(self) -> None:
        self.assertEqual(ec.normalize_channel("fk"), "flipkart")
        self.assertEqual(ec.normalize_channel("sellerflex"), "flex")
        self.assertEqual(ec.normalize_channel("amazon_df"), "df")
        self.assertEqual(ec.normalize_channel("FirstCry"), "fc")
        self.assertEqual(ec.normalize_channel("omsguru"), "oms")

    def test_normalize_batch_token(self) -> None:
        self.assertEqual(ec.normalize_batch_token("2026-12-31-24"), "B24")
        self.assertEqual(ec.normalize_batch_token("B024"), "B24")
        self.assertEqual(ec.normalize_batch_token("P1798704549760397"), "P0397")
        self.assertEqual(ec.normalize_batch_token("P397"), "P0397")

    def test_batch_matches_filename_token_boundaries(self) -> None:
        self.assertTrue(ec.batch_matches_filename_token("B1", "DF_1010_Labels2_B1.pdf"))
        self.assertFalse(ec.batch_matches_filename_token("B1", "DF_1010_Labels2_B10.pdf"))
        self.assertFalse(ec.batch_matches_filename_token("B1", "DF_1010_Labels2_B12.pdf"))
        self.assertTrue(ec.batch_matches_filename_token("P1798704549760397", "FLEX_1400_Labels4_P0397.pdf"))
        self.assertTrue(ec.batch_matches_filename_token("2026-12-31-24", "FK_1100_Invoices5_B24.pdf"))

    def test_validate_date_str(self) -> None:
        self.assertEqual(ec.validate_date_str("2026-12-31"), "2026-12-31")
        for bad in ("../2026-12-31", "2026-13-01", "2026-12-31'; calc", ""):
            with self.assertRaises(ValueError):
                ec.validate_date_str(bad)

    def test_no_storage3_x_upsert_drift(self) -> None:
        offenders: list[str] = []
        for py_file in sorted(SCRAPER_DIR.glob("*.py")):
            text = py_file.read_text(encoding="utf-8", errors="replace")
            for idx, line in enumerate(text.splitlines(), 1):
                if '"x-upsert"' in line and 'headers[' not in line:
                    offenders.append(f"{py_file.name}:{idx}: {line.strip()}")
        self.assertEqual(offenders, [], f"Found storage3 x-upsert drift: {offenders}")


if __name__ == "__main__":
    unittest.main()
