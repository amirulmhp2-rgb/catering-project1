import unittest
from decimal import Decimal

from services.receipt_item_status import (
    count_unmapped_items,
    get_skip_reason,
    is_mapping_required,
    sum_receipt_item_subtotals,
)


class ReceiptItemStatusTests(unittest.TestCase):
    def test_cancelled_and_zero_amount_items_do_not_require_mapping(self):
        cancelled = {"is_cancelled": True, "subtotal": 100, "needs_confirmation": True}
        zero_amount = {"is_zero_amount": True, "subtotal": 0, "needs_confirmation": True}

        self.assertEqual(get_skip_reason(cancelled), "cancelled")
        self.assertEqual(get_skip_reason(zero_amount), "zero_amount")
        self.assertFalse(is_mapping_required({**cancelled, "is_skipped": True}))
        self.assertFalse(is_mapping_required({**zero_amount, "is_skipped": True}))
        self.assertEqual(count_unmapped_items([cancelled, zero_amount]), 2)

    def test_positive_unmapped_items_are_counted(self):
        rows = [
            {"needs_confirmation": True, "subtotal": 250},
            {"needs_confirmation": False, "subtotal": 500},
            {"needs_confirmation": True, "is_zero_amount": True, "subtotal": 0, "is_skipped": True},
        ]

        self.assertEqual(count_unmapped_items(rows), 1)

    def test_unmapped_count_uses_unique_normalized_names(self):
        rows = [
            {"id": "row-1", "ocr_nama_asli": "  Gula   Pasir ", "needs_confirmation": True},
            {"id": "row-2", "ocr_nama_asli": "gula pasir", "needs_confirmation": True},
            {"id": "row-3", "ocr_nama_asli": "Beras", "needs_confirmation": True},
        ]

        self.assertEqual(count_unmapped_items(rows), 2)

    def test_fallback_total_excludes_cancelled_and_zero_rows(self):
        rows = [
            {"raw_subtotal": 1200},
            {"raw_subtotal": 300, "is_cancelled": True},
            {"raw_subtotal": 0, "is_zero_amount": True},
        ]

        self.assertEqual(sum_receipt_item_subtotals(rows), Decimal("1200"))

    def test_missing_line_subtotal_uses_explicit_price_and_quantity(self):
        item = {"raw_qty": 2, "raw_price": 75, "raw_subtotal": None}

        self.assertIsNone(get_skip_reason(item))
        self.assertEqual(sum_receipt_item_subtotals([item]), Decimal("150"))


if __name__ == "__main__":
    unittest.main()