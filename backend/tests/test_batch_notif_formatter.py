import unittest
from types import SimpleNamespace
from unittest.mock import patch

from services.receipt_item_normalizer import normalize_ocr_items
from workers.ocr_worker import _send_batch_complete


class _FakeQuery:
    def __init__(self, data):
        self._data = data

    def select(self, *_args, **_kwargs):
        return self

    def in_(self, *_args, **_kwargs):
        return self

    def eq(self, *_args, **_kwargs):
        return self

    def execute(self):
        return SimpleNamespace(data=self._data)


class _FakeSupabase:
    def __init__(self, trx_rows, item_rows):
        self._trx_rows = trx_rows
        self._item_rows = item_rows

    def table(self, name):
        if name == "transactions":
            return _FakeQuery(self._trx_rows)
        if name == "transaction_items":
            return _FakeQuery(self._item_rows)
        return _FakeQuery([])


class BatchNotifAndNormalizerTests(unittest.TestCase):
    def test_send_batch_complete_renders_each_item_once(self):
        trx_id = "trx-1"
        trx_rows = [
            {
                "id": trx_id,
                "nama_toko": "Toko Pasar",
                "total": 200000,
                "status": "pending_confirm",
                "notes": "",
            }
        ]
        item_rows = [
            {
                "transaction_id": trx_id,
                "product_name": name,
                "ocr_nama_asli": name,
                "qty": qty,
                "unit": unit,
                "price": price,
                "price_is_explicit": price > 0,
                "subtotal": sub,
                "needs_confirmation": False,
                "is_skipped": False,
                "skip_reason": None,
            }
            for name, qty, unit, price, sub in [
                ("BERAS", 12, "kg", 9850, 118200),
                ("TELOR", 14, "biji", 1750, 24500),
                ("KACANG TANAH", 0.5, "kg", 0, 15500),
                ("BAWANG MERAH", 0.5, "kg", 0, 14500),
                ("PEAR", 5, "biji", 5460, 27300),
            ]
        ]

        captured_texts = []

        def fake_send(_client, _url, payload):
            captured_texts.append(payload["text"])

        with patch("services.telegram_message.send_telegram_message", side_effect=fake_send):
            _send_batch_complete(
                batch_id="batch-1",
                telegram_id=12345,
                bot_token="fake-token",
                supabase=_FakeSupabase(trx_rows, item_rows),
                tenant_id="tenant-1",
                total=1,
                processed=1,
                failed=0,
                trx_ids=[trx_id],
            )

        self.assertEqual(len(captured_texts), 1)
        text = captured_texts[0]
        for name in ("BERAS", "TELOR", "KACANG TANAH", "BAWANG MERAH", "PEAR"):
            self.assertEqual(text.count(name), 1, f"{name} should appear exactly once")

    def test_send_batch_complete_deduplicates_duplicate_db_rows(self):
        trx_id = "trx-dup"
        trx_rows = [
            {
                "id": trx_id,
                "nama_toko": "Toko Pasar",
                "total": 118200,
                "status": "pending_confirm",
                "notes": "",
            }
        ]
        dup_item = {
            "transaction_id": trx_id,
            "product_name": "BERAS",
            "ocr_nama_asli": "BERAS",
            "qty": 12,
            "unit": "kg",
            "price": 9850,
            "price_is_explicit": True,
            "subtotal": 118200,
            "needs_confirmation": False,
            "is_skipped": False,
            "skip_reason": None,
        }
        captured_texts = []

        def fake_send(_client, _url, payload):
            captured_texts.append(payload["text"])

        with patch("services.telegram_message.send_telegram_message", side_effect=fake_send):
            _send_batch_complete(
                batch_id="batch-dup",
                telegram_id=12345,
                bot_token="fake-token",
                supabase=_FakeSupabase(trx_rows, [dup_item, dict(dup_item)]),
                tenant_id="tenant-1",
                total=1,
                processed=1,
                failed=0,
                trx_ids=[trx_id],
            )

        self.assertEqual(len(captured_texts), 1)
        self.assertEqual(captured_texts[0].count("BERAS"), 1)

    def test_loose_fractional_produce_defaults_pcs_to_kg(self):
        items = normalize_ocr_items([
            {
                "nama_item": "KACANG TANAH",
                "qty": 0.5,
                "satuan": "pcs",
                "harga_satuan": 0,
                "subtotal": 15500,
                "is_kemasan_pabrik": False,
                "kategori": "bahan_pangan",
            },
            {
                "nama_item": "BAWANG MERAH",
                "qty": 0.5,
                "satuan": "pcs",
                "harga_satuan": 0,
                "subtotal": 14500,
                "is_kemasan_pabrik": False,
                "kategori": "bahan_pangan",
            },
        ])
        self.assertEqual(items[0]["satuan"], "kg")
        self.assertEqual(items[1]["satuan"], "kg")


if __name__ == "__main__":
    unittest.main()
