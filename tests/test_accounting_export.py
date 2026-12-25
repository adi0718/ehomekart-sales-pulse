"""Unit tests for Accounting CSV export aggregation, zero-double-count watermark, and Drive write."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRAPER_DIR = REPO_ROOT / "scraper"
if str(SCRAPER_DIR) not in sys.path:
    sys.path.insert(0, str(SCRAPER_DIR))

import accounting_export as ae  # noqa: E402


class TestAccountingExport(unittest.TestCase):
    def test_sku_qty_aggregation_across_multiple_shipped_orders_and_days(self) -> None:
        orders = [
            {
                "channel_sub_order_id": "ORD-1",
                "order_status": "Shipped",
                "product_sku_code": "PG_1116N | 4",
                "qty": 1,
                "pack_qty": 4,
                "shipment_date": "2026-12-23T10:00:00+00:00",
            },
            {
                "channel_sub_order_id": "ORD-2",
                "order_status": "In Transit",
                "product_sku_code": "PG_1116N | 2",
                "qty": 2,
                "pack_qty": 2,
                "shipment_date": "2026-12-24T12:00:00+00:00",
            },
            {
                "channel_sub_order_id": "ORD-3",
                "order_status": "Delivered",
                "product_sku_code": "FR-LEHAR | 1",
                "qty": 3,
                "pack_qty": 1,
                "shipment_date": "2026-12-25T08:00:00+00:00",
            },
            # Must be excluded (not shipped yet / cancelled)
            {
                "channel_sub_order_id": "ORD-NEW",
                "order_status": "Ready to ship",
                "product_sku_code": "FR-LEHAR | 1",
                "qty": 5,
                "pack_qty": 1,
                "shipment_date": None,
            },
            {
                "channel_sub_order_id": "ORD-CAN",
                "order_status": "Cancelled",
                "product_sku_code": "PG_206 | 1",
                "qty": 2,
                "pack_qty": 1,
                "shipment_date": None,
            },
        ]

        agg, items, summary = ae.aggregate_shipped_orders(orders, already_exported_ids=set())
        self.assertEqual(summary["order_count"], 3)
        self.assertEqual(summary["total_skus"], 2)
        self.assertEqual(summary["total_qty"], 11)  # 4 + (2*2) + 3
        self.assertEqual(summary["date_range_start"], "2026-12-23T10:00:00+00:00")
        self.assertEqual(summary["date_range_end"], "2026-12-25T08:00:00+00:00")
        self.assertEqual(agg, [{"sku": "FR-LEHAR", "qty": 3}, {"sku": "PG_1116N", "qty": 8}])
        self.assertEqual(len(items), 3)

        csv_text = ae.build_accounting_csv(agg)
        self.assertEqual(csv_text, "SKU,QTY\nFR-LEHAR,3\nPG_1116N,8\n")

    def test_second_immediate_export_has_zero_pending_rows(self) -> None:
        orders = [
            {
                "channel_sub_order_id": "ORD-10",
                "order_status": "Shipped",
                "product_sku_code": "PG_206 | 1",
                "qty": 2,
                "pack_qty": 1,
                "shipment_date": "2026-12-25T09:00:00+00:00",
            },
            {
                "channel_sub_order_id": "ORD-11",
                "order_status": "In Transit",
                "product_sku_code": "PG_6216 | 1",
                "qty": 1,
                "pack_qty": 1,
                "shipment_date": "2026-12-25T09:05:00+00:00",
            },
        ]
        exported_ids: set[str] = set()

        # First export
        agg1, items1, sum1 = ae.aggregate_shipped_orders(orders, exported_ids)
        self.assertEqual(sum1["order_count"], 2)
        self.assertEqual(sum1["total_qty"], 3)
        self.assertEqual(len(agg1), 2)

        # Stamp exported rows
        exported_ids.update(it["channel_sub_order_id"] for it in items1)

        # Second immediate export -> 0 pending rows (no double-counting)
        agg2, items2, sum2 = ae.aggregate_shipped_orders(orders, exported_ids)
        self.assertEqual(agg2, [])
        self.assertEqual(items2, [])
        self.assertEqual(sum2["order_count"], 0)
        self.assertEqual(sum2["total_qty"], 0)

    def test_new_shipped_orders_after_export_accumulate_cleanly(self) -> None:
        batch1_orders = [
            {
                "channel_sub_order_id": "ORD-A",
                "order_status": "Shipped",
                "product_sku_code": "PG_206 | 1",
                "qty": 1,
                "pack_qty": 1,
                "shipment_date": "2026-12-24T11:00:00+00:00",
            },
        ]
        exported_ids: set[str] = set()
        _, items1, _ = ae.aggregate_shipped_orders(batch1_orders, exported_ids)
        exported_ids.update(it["channel_sub_order_id"] for it in items1)

        # Next day, ORD-A is still in DB (now Delivered) and ORD-B + ORD-C just shipped
        day2_orders = [
            {
                "channel_sub_order_id": "ORD-A",
                "order_status": "Delivered",
                "product_sku_code": "PG_206 | 1",
                "qty": 1,
                "pack_qty": 1,
                "shipment_date": "2026-12-24T11:00:00+00:00",
            },
            {
                "channel_sub_order_id": "ORD-B",
                "order_status": "Shipped",
                "product_sku_code": "PG_206 | 1",
                "qty": 2,
                "pack_qty": 1,
                "shipment_date": "2026-12-25T14:00:00+00:00",
            },
            {
                "channel_sub_order_id": "ORD-C",
                "order_status": "Shipped",
                "product_sku_code": "FR-RUSH | 1",
                "qty": 1,
                "pack_qty": 1,
                "shipment_date": "2026-12-25T15:00:00+00:00",
            },
        ]
        agg2, items2, sum2 = ae.aggregate_shipped_orders(day2_orders, exported_ids)
        self.assertEqual(sum2["order_count"], 2)
        self.assertEqual(sum2["total_qty"], 3)
        self.assertEqual(agg2, [{"sku": "FR-RUSH", "qty": 1}, {"sku": "PG_206", "qty": 2}])
        self.assertEqual({i["channel_sub_order_id"] for i in items2}, {"ORD-B", "ORD-C"})

    def test_write_csv_to_drive_and_sync_pending_exports(self) -> None:
        class FakeQuery:
            def __init__(self, store: list[dict]):
                self._store = store
                self._update_payload: dict | None = None
                self._filter_id: str | None = None

            def select(self, *_args, **_kwargs):
                return self

            def is_(self, *_args, **_kwargs):
                return self

            def order(self, *_args, **_kwargs):
                return self

            def limit(self, *_args, **_kwargs):
                return self

            def update(self, payload: dict):
                self._update_payload = payload
                return self

            def eq(self, key: str, val: str):
                if key == "export_id":
                    self._filter_id = val
                return self

            def execute(self):
                class Res:
                    def __init__(self, data):
                        self.data = data

                if self._update_payload is not None and self._filter_id:
                    for row in self._store:
                        if row["export_id"] == self._filter_id:
                            row.update(self._update_payload)
                    return Res([])
                pending = [r for r in self._store if not r.get("drive_written_at")]
                return Res(pending)

        class FakeClient:
            def __init__(self, store: list[dict]):
                self._store = store

            def table(self, _name: str):
                return FakeQuery(self._store)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exp_id, date_ist, filename = ae.make_export_filename(
                datetime(2026, 12, 25, 15, 30, 5, tzinfo=ae.IST)
            )
            self.assertEqual(date_ist, "2026-12-25")
            self.assertEqual(filename, "ACCOUNTING_OUT_2026-12-25_1530.csv")
            store = [
                {
                    "export_id": exp_id,
                    "date_ist": date_ist,
                    "filename": filename,
                    "csv_content": "SKU,QTY\nFR-LEHAR,2\nPG_206,5\n",
                    "drive_written_at": None,
                }
            ]
            written = ae.sync_pending_drive_exports(FakeClient(store), drive_root=root)
            self.assertEqual(written, 1)
            out_file = root / "2026-12-25" / "ACCOUNTING_OUT_2026-12-25_1530.csv"
            self.assertTrue(out_file.exists())
            self.assertEqual(out_file.read_text(encoding="utf-8"), "SKU,QTY\nFR-LEHAR,2\nPG_206,5\n")
            self.assertIsNotNone(store[0]["drive_written_at"])
            self.assertEqual(store[0]["file_path"], str(out_file))


if __name__ == "__main__":
    unittest.main()
