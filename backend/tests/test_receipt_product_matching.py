import unittest

from workers.ocr_worker import fuzzy_resolve_product


class ReceiptProductMatchingTests(unittest.TestCase):
    def test_exact_normalized_product_name_maps_automatically(self):
        result = fuzzy_resolve_product(
            "ULTRA-MILK",
            "tenant-1",
            None,
            products_cache=[{"id": "product-1", "name": "Ultra Milk", "unit": "pcs"}],
            aliases_cache=[],
        )

        self.assertEqual(result["product_id"], "product-1")
        self.assertFalse(result["needs_confirmation"])

    def test_unconfirmed_similar_name_stays_unmapped(self):
        result = fuzzy_resolve_product(
            "Ultra 1L",
            "tenant-1",
            None,
            products_cache=[{"id": "product-1", "name": "Ultra Milk", "unit": "pcs"}],
            aliases_cache=[],
        )

        self.assertIsNone(result["product_id"])
        self.assertTrue(result["needs_confirmation"])
        self.assertEqual(result["product_name"], "Ultra 1L")

    def test_saved_alias_maps_after_user_confirmation(self):
        result = fuzzy_resolve_product(
            "Ultra 1 L",
            "tenant-1",
            None,
            products_cache=[{"id": "product-1", "name": "Ultra Milk", "unit": "pcs"}],
            aliases_cache=[{
                "product_id": "product-1",
                "alias_name": "ultra 1L",
                "packaging_value": 1,
                "packaging_unit": "pcs",
                "products": {"name": "Ultra Milk"},
            }],
        )

        self.assertEqual(result["product_id"], "product-1")
        self.assertFalse(result["needs_confirmation"])

    def test_generic_buah_never_auto_maps_to_pear(self):
        result = fuzzy_resolve_product(
            "BUAH",
            "tenant-1",
            None,
            products_cache=[{"id": "pear-1", "name": "PEAR", "unit": "biji"}],
            aliases_cache=[],
        )

        self.assertIsNone(result["product_id"])
        self.assertTrue(result["needs_confirmation"])
        self.assertEqual(result["product_name"], "BUAH")


if __name__ == "__main__":
    unittest.main()
