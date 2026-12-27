"""Unit tests for Flipkart multi-shipment split detection, double-print guard & idempotency."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRAPER_DIR = REPO_ROOT / "scraper"
if str(SCRAPER_DIR) not in sys.path:
    sys.path.insert(0, str(SCRAPER_DIR))

import fk_split_handler as fks  # noqa: E402
import portal_oms_audit as audit  # noqa: E402
import sync_flipkart as sf  # noqa: E402


class _FakeMapper:
    def resolve(self, channel_name: str, raw_sku: str, listing_id: str) -> dict:
        return {
            "category_name": "Furniture",
            "product_sku_code": raw_sku or "SKU1",
            "channel_sku_raw": raw_sku or "SKU1",
            "brand": "Playgro",
            "pack_qty": 1,
        }


def _make_four_split_shipments() -> list[tuple[str, dict]]:
    base = {
        "orderId": "OD439503960997134100",
        "creationTime": "2026-12-25T13:08:30",
        "paymentMode": "cod",
        "sellerPrice": 5619.0,
        "dispatchByDate": "2026-12-27T14:00:00+05:30",
        "shipmentOrderItems": [{"orderItemId": "OI_COMMON", "quantity": 1, "sellerPrice": 5619.0}],
        "shipmentContents": {
            "shipmentGroupSpecs": [
                {"listing": {"listingId": "L1", "product": {"sku": "PG_2111", "title": "Chair Set"}}}
            ]
        },
    }
    return [
        ("Ready to ship", {**base, "shipmentId": "SH_1_OMS", "shipmentStatus": "Ready to ship", "tracking": {"trackingId": "FMPC6903299217"}}),
        ("Pending", {**base, "shipmentId": "SH_2_NEW", "shipmentStatus": "To Accept", "tracking": {"trackingId": "FMPC_NEW_2"}}),
        ("Pending", {**base, "shipmentId": "SH_3_NEW", "shipmentStatus": "To Accept", "tracking": {"trackingId": "FMPC_NEW_3"}}),
        ("Pending", {**base, "shipmentId": "SH_4_NEW", "shipmentStatus": "To Accept", "tracking": {"trackingId": "FMPC_NEW_4"}}),
    ]


class TestFlipkartSplitHandler(unittest.TestCase):
    def test_four_shipments_same_order_id_upsert_distinctly(self) -> None:
        items = _make_four_split_shipments()
        records, _ = sf.transform_flipkart_shipments(items, _FakeMapper())
        self.assertEqual(len(records), 4)
        self.assertEqual(
            {r["channel_sub_order_id"] for r in records},
            {"FKSC_SH_1_OMS", "FKSC_SH_2_NEW", "FKSC_SH_3_NEW", "FKSC_SH_4_NEW"},
        )
        self.assertTrue(all(r["_is_multi_shipment_split"] for r in records))
        self.assertTrue(all(r["_split_group_size"] == 4 for r in records))

    def test_uncovered_records_preserve_only_three_missing_siblings(self) -> None:
        items = _make_four_split_shipments()
        records, _ = sf.transform_flipkart_shipments(items, _FakeMapper())
        oms_rows = [
            {
                "channel_sub_order_id": "439503960997134100",
                "channel_order_id": "OD439503960997134100",
                "invoice_number": "NUAAM8J270000325",
                "shipment_tracker": "FMPC6903299217",
            }
        ]
        to_upsert, fully_covered = fks.compute_uncovered_fk_records(records, oms_rows)
        self.assertEqual(fully_covered, set())
        self.assertEqual(
            {r["channel_sub_order_id"] for r in to_upsert},
            {"FKSC_SH_2_NEW", "FKSC_SH_3_NEW", "FKSC_SH_4_NEW"},
        )

    def test_audit_detects_oms_blind_split_and_double_print_guard_excludes_oms_invoice(self) -> None:
        items = _make_four_split_shipments()
        oms_rows = [
            {
                "channel_sub_order_id": "439503960997134100",
                "channel_order_id": "OD439503960997134100",
                "invoice_number": "NUAAM8J270000325",
                "shipment_tracker": "FMPC6903299217",
            }
        ]
        mismatches = audit.detect_oms_blind_splits(items, oms_rows)
        self.assertEqual(len(mismatches), 1)
        m = mismatches[0]
        self.assertEqual(m["type"], "oms_blind_split")
        self.assertEqual(m["split_group_size"], 4)
        self.assertEqual(m["omsguru_count"], 1)
        self.assertEqual(m["excluded_invoices"], ["NUAAM8J270000325"])
        self.assertEqual(m["excluded_shipment_ids"], ["SH_1_OMS"])
        self.assertEqual(m["missing_shipment_ids"], ["SH_2_NEW", "SH_3_NEW", "SH_4_NEW"])

    def test_idempotent_state_prevents_double_accept_or_double_print(self) -> None:
        items = _make_four_split_shipments()
        oms_rows = [
            {
                "channel_sub_order_id": "439503960997134100",
                "channel_order_id": "OD439503960997134100",
                "invoice_number": "NUAAM8J270000325",
                "shipment_tracker": "FMPC6903299217",
            }
        ]
        state = fks.default_split_state()
        fks.advance_shipment_state(state, "SH_2_NEW", "label_downloaded", order_id="OD439503960997134100")
        # Attempting to regress back to to_accept must NOT downgrade state
        fks.advance_shipment_state(state, "SH_2_NEW", "to_accept", order_id="OD439503960997134100")
        self.assertEqual(state["shipments"]["SH_2_NEW"]["state"], "label_downloaded")
        self.assertEqual(state["shipments"]["SH_2_NEW"]["invoice_source"], "flipkart_direct")
        self.assertTrue(state["shipments"]["SH_2_NEW"]["oms_reconciliation_required"])

        # Retry skips SH_1_OMS (OMS invoice) AND SH_2_NEW (already downloaded)
        detected = fks.select_oms_blind_split_shipments(items, oms_rows, split_state=state)
        self.assertEqual(len(detected), 1)
        self.assertEqual(detected[0]["target_shipment_ids"], ["SH_3_NEW", "SH_4_NEW"])
        self.assertEqual(detected[0]["skipped_idempotent_ids"], ["SH_2_NEW"])

    def test_full_monotonic_transition_and_crash_recovery(self) -> None:
        state = fks.default_split_state()
        for target in ("to_accept", "accepted_on_portal", "label_downloaded", "tspl_queued"):
            fks.advance_shipment_state(state, "SH_CRASH", target, order_id="OD_TEST")
            self.assertEqual(state["shipments"]["SH_CRASH"]["state"], target)
        # Cannot regress to accepted_on_portal once tspl_queued
        fks.advance_shipment_state(state, "SH_CRASH", "accepted_on_portal", order_id="OD_TEST")
        self.assertEqual(state["shipments"]["SH_CRASH"]["state"], "tspl_queued")

        # Crash recovery helper distinguishes accepted_on_portal vs tspl_queued
        state2 = fks.default_split_state()
        fks.advance_shipment_state(state2, "SH_ACCEPTED", "accepted_on_portal", order_id="OD_TEST")
        self.assertEqual(fks.should_skip_for_idempotency(state2, "SH_ACCEPTED"), "accepted_on_portal")
        self.assertIsNone(fks.should_skip_for_idempotency(state2, "SH_FRESH"))

    def test_already_queued_od439503960997134100_is_strict_noop(self) -> None:
        from unittest.mock import patch

        already_queued = ["FMPC6903987069", "FMPC6903987087", "FMPC6903986747"]
        state = fks.default_split_state()
        for sid in already_queued:
            fks.advance_shipment_state(state, sid, "tspl_queued", order_id="OD439503960997134100")

        with patch.object(fks, "load_split_state", return_value=state):
            res = fks.process_flipkart_split_shipments(
                "OD439503960997134100",
                already_queued,
                session_path=Path("dummy.json"),
                download_dir=Path("."),
                client=None,
            )
        self.assertTrue(res["ok"])
        self.assertEqual(res["reason"], "all_already_queued_or_printed")
        self.assertEqual(res["accepted"], [])
        self.assertEqual(res["resumed"], [])
        self.assertEqual(res["skipped"], already_queued)


if __name__ == "__main__":
    unittest.main()
