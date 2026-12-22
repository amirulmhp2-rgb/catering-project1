import unittest

from services.receipt_ocr_guard import (
    deduplicate_consecutive_items,
    find_repeated_pattern,
    sanitize_receipt_items,
)


class ReceiptOcrGuardTests(unittest.TestCase):
    def test_removes_only_consecutive_exact_duplicates(self):
        first = {"raw_name": "Beras", "raw_qty": 2, "satuan": "kg", "raw_subtotal": 30000}
        second = {"raw_name": "Telur", "raw_qty": 1, "satuan": "tray", "raw_subtotal": 50000}

        rows, removed = deduplicate_consecutive_items([first, first, second, first])

        self.assertEqual(len(rows), 3)
        self.assertEqual(removed, 1)

    def test_flags_receipts_over_sixty_rows(self):
        rows = [{"raw_name": f"Item {index}"} for index in range(61)]

        cleaned, removed, anomaly = sanitize_receipt_items(rows)

        self.assertEqual(cleaned, [])
        self.assertEqual(removed, 0)
        self.assertEqual(anomaly, "item_count_exceeds_limit:61")

    def test_flags_repeated_item_patterns(self):
        block = [
            {"raw_name": "A", "raw_qty": 1},
            {"raw_name": "B", "raw_qty": 2},
        ]

        self.assertEqual(find_repeated_pattern(block * 3), (2, 3))

    def test_flags_two_repeated_rows_in_a_long_receipt(self):
        rows = [
            {"raw_name": "Beras"},
            {"raw_name": "Telur"},
            {"raw_name": "Beras"},
            {"raw_name": "Telur"},
            {"raw_name": "Kacang"},
            {"raw_name": "Bawang"},
            {"raw_name": "Pear"},
            {"raw_name": "Minyak"},
        ]

        self.assertEqual(find_repeated_pattern(rows), (2, 2))

    def test_deduplicates_before_repeated_pattern_check(self):
        rows = [
            {"raw_name": "A"}, {"raw_name": "A"},
            {"raw_name": "B"}, {"raw_name": "B"},
            {"raw_name": "C"}, {"raw_name": "C"},
        ]

        cleaned, removed, anomaly = sanitize_receipt_items(rows)

        self.assertEqual([row["raw_name"] for row in cleaned], ["A", "B", "C"])
        self.assertEqual(removed, 3)
        self.assertIsNone(anomaly)


if __name__ == "__main__":
    unittest.main()