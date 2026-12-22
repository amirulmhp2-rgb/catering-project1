import io
import unittest
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook

from services.receipt_mapper_service import (
    ReceiptMapperService,
    build_riwayat_nota_rows,
    normalize_unit_alias,
)
from services.receipt_template_exporter import ReceiptTemplateExporter
from templates.generate_template import RIWAYAT_NOTA_HEADERS


TEMPLATE_FILE = Path(__file__).resolve().parent.parent / "templates" / "pembukuan_template.xlsx"


class ReceiptMapperAndTemplateTests(unittest.TestCase):
    def test_template_has_three_sheets_headers_and_start_marker(self):
        self.assertTrue(TEMPLATE_FILE.exists(), "pembukuan_template.xlsx must exist")
        wb = load_workbook(TEMPLATE_FILE)
        self.assertEqual(wb.sheetnames, ["Riwayat Nota", "Harian", "Stok"])

        ws = wb["Riwayat Nota"]
        self.assertEqual([ws.cell(1, i).value for i in range(1, 14)], RIWAYAT_NOTA_HEADERS)
        self.assertEqual(ws.freeze_panes, "A2")
        self.assertEqual(ws["A2"].value, "{{START_ROWS}}")
        self.assertIn("START_ROWS", wb.defined_names)

    def test_unit_alias_normalization_global_and_tenant(self):
        self.assertEqual(normalize_unit_alias("ds"), "dus")
        self.assertEqual(normalize_unit_alias("sak"), "sak")
        self.assertEqual(normalize_unit_alias("Bal"), "bal")
        self.assertEqual(normalize_unit_alias("pak"), "pack")
        self.assertEqual(
            normalize_unit_alias("sak", tenant_unit_aliases={"sak": "karung"}),
            "karung",
        )

    def test_db_first_mapping_and_explicit_price_rule(self):
        raw_receipt = {
            "nama_toko": "REZKIE JAYA",
            "tanggal": "2026-12-21",
            "total": None,
            "ocr_confidence": 0.96,
            "items": [
                {
                    "raw_name": "gula ros ijo",
                    "raw_qty": 3,
                    "satuan": "sak",
                    "raw_price": None,
                    "raw_subtotal": 1050000,
                    "kategori": "bahan_pangan",
                }
            ],
        }
        aliases_cache = [
            {
                "alias_name": "gula ros ijo",
                "products": {"name": "Gula Pasir"},
            }
        ]
        svc = ReceiptMapperService()
        result = svc.build_contract_from_raw_receipt(
            raw_receipt,
            aliases_cache=aliases_cache,
            use_ai=False,
        )
        self.assertEqual(len(result["rows"]), 1)
        row = result["rows"][0]
        self.assertEqual(row["tanggal"], "2026-12-21")
        self.assertEqual(row["nama_toko"], "REZKIE JAYA")
        self.assertEqual(row["item_raw"], "gula ros ijo")
        self.assertEqual(row["item_mapped"], "Gula Pasir")
        self.assertEqual(row["qty"], Decimal("3"))
        self.assertEqual(row["satuan_raw"], "sak")
        self.assertEqual(row["satuan_norm"], "sak")
        self.assertIsNone(row["harga_satuan"])
        self.assertEqual(row["unit_price_source"], "none")
        self.assertEqual(row["subtotal"], 1050000)
        self.assertEqual(row["kategori"], "bahan_pangan")
        self.assertEqual(row["status"], "active")
        self.assertEqual(result["summary"]["active_subtotal_sum"], 1050000)

    def test_guards_math_mismatch_zero_amount_and_cancelled(self):
        contract = {
            "receipt_meta": {
                "store_name": "TOKO MAJU",
                "receipt_date": "2026-12-21",
                "receipt_total_explicit": 50000,
            },
            "rows": [
                {
                    "row_index": 1,
                    "item_raw": "Minyak 2L",
                    "item_mapped": "Minyak Goreng",
                    "qty": 2,
                    "satuan_raw": "btl",
                    "satuan_norm": "botol",
                    "harga_satuan_explicit": 25000,
                    "subtotal_raw": 50000,
                    "kategori": "bahan_pangan",
                    "status_hint": "active",
                },
                {
                    "row_index": 2,
                    "item_raw": "Plastik Kresek",
                    "item_mapped": "Plastik Kresek",
                    "qty": 2,
                    "satuan_raw": "pak",
                    "satuan_norm": "pack",
                    "harga_satuan_explicit": 18000,
                    "subtotal_raw": 54000,  # mismatch: 2*18000 != 54000
                    "kategori": "kemasan_plastik",
                    "status_hint": "active",
                },
                {
                    "row_index": 3,
                    "item_raw": "Bawang Merah",
                    "item_mapped": "Bawang Merah",
                    "qty": 1,
                    "satuan_raw": "kg",
                    "satuan_norm": "kg",
                    "harga_satuan_explicit": None,
                    "subtotal_raw": 0,  # zero amount check
                    "kategori": "bahan_pangan",
                    "status_hint": "active",
                },
                {
                    "row_index": 4,
                    "item_raw": "Item Batal",
                    "item_mapped": "Item Batal",
                    "qty": 1,
                    "satuan_raw": "ds",
                    "satuan_norm": "dus",
                    "harga_satuan_explicit": None,
                    "subtotal_raw": 99000,
                    "kategori": "operasional",
                    "status_hint": "cancelled",
                    "is_cancelled": True,
                },
            ],
        }
        built = build_riwayat_nota_rows(contract)
        rows = built["rows"]
        self.assertEqual(rows[0]["status"], "active")
        self.assertEqual(rows[0]["unit_price_source"], "explicit")
        self.assertEqual(rows[1]["status"], "uncertain")
        self.assertIn("math_mismatch", rows[1]["catatan_guard"])
        self.assertEqual(rows[2]["status"], "uncertain")
        self.assertIn("zero_amount_check", rows[2]["catatan_guard"])
        self.assertEqual(rows[3]["status"], "cancelled")

        self.assertEqual(built["summary"]["active_subtotal_sum"], 50000)
        self.assertEqual(built["summary"]["uncertain_subtotal_sum"], 54000)
        self.assertEqual(built["summary"]["cancelled_subtotal_sum"], 99000)
        self.assertEqual(built["summary"]["receipt_total_diff"], 0)

    def test_exporter_writes_active_sum_separate_cancelled_block_and_linked_sheets(self):
        built = build_riwayat_nota_rows({
            "receipt_meta": {
                "store_name": "REZKIE JAYA",
                "receipt_date": "2026-12-21",
                "receipt_total_explicit": 1150000,
            },
            "rows": [
                {
                    "row_index": 1,
                    "item_raw": "gula ros ijo",
                    "item_mapped": "Gula Pasir",
                    "qty": 3,
                    "satuan_raw": "sak",
                    "satuan_norm": "sak",
                    "harga_satuan_explicit": None,
                    "subtotal_raw": 1050000,
                    "kategori": "bahan_pangan",
                    "status_hint": "active",
                },
                {
                    "row_index": 2,
                    "item_raw": "Plastik HD",
                    "item_mapped": "Plastik Kemasan",
                    "qty": 5,
                    "satuan_raw": "pak",
                    "satuan_norm": "pack",
                    "harga_satuan_explicit": 20000,
                    "subtotal_raw": 100000,
                    "kategori": "kemasan_plastik",
                    "status_hint": "active",
                },
                {
                    "row_index": 3,
                    "item_raw": "Salah Cetak",
                    "item_mapped": "Salah Cetak",
                    "qty": 1,
                    "satuan_raw": "ds",
                    "satuan_norm": "dus",
                    "harga_satuan_explicit": None,
                    "subtotal_raw": 45000,
                    "kategori": "operasional",
                    "status_hint": "cancelled",
                    "is_cancelled": True,
                },
            ],
        })
        exporter = ReceiptTemplateExporter(template_path=TEMPLATE_FILE)
        xlsx_bytes = exporter.export_to_bytes(built["rows"])

        wb = load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
        ws_r = wb["Riwayat Nota"]

        # Row 2 & 3 are active rows; Row 4 is RINGKASAN AKTIF =SUM(J2:J3)
        self.assertEqual(ws_r["C2"].value, "gula ros ijo")
        self.assertIsNone(ws_r["H2"].value)  # harga_satuan kosong jika tidak eksplisit
        self.assertEqual(ws_r["I2"].value, "none")
        self.assertEqual(ws_r["C3"].value, "Plastik HD")
        self.assertEqual(ws_r["H3"].value, 20000)
        self.assertEqual(ws_r["I3"].value, "explicit")
        self.assertEqual(ws_r["A4"].value, "RINGKASAN AKTIF")
        self.assertEqual(ws_r["J4"].value, "=SUM(J2:J3)")

        # Cancelled item appears in separate block below active SUM (rows 6-8)
        self.assertIn("DIBATALKAN", str(ws_r["A6"].value))
        self.assertEqual(ws_r["C7"].value, "Salah Cetak")
        self.assertEqual(ws_r["L7"].value, "cancelled")
        self.assertEqual(ws_r["J8"].value, "=SUM(J7:J7)")

        # Sheet Harian & Stok contain Excel formulas referencing Riwayat Nota
        ws_h = wb["Harian"]
        self.assertEqual(ws_h["A2"].value, "2026-12-21")
        self.assertIn("SUMIFS('Riwayat Nota'!$J$2:$J$3", str(ws_h["B2"].value))
        self.assertEqual(ws_h["F2"].value, "=SUM(B2:E2)")
        self.assertIn("COUNTIFS('Riwayat Nota'!$A$2:$A$8", str(ws_h["G2"].value))

        ws_s = wb["Stok"]
        self.assertEqual(ws_s["A2"].value, "Gula Pasir")
        self.assertEqual(ws_s["B2"].value, "sak")
        self.assertIn("SUMIFS('Riwayat Nota'!$E$2:$E$3", str(ws_s["C2"].value))
        self.assertIn("SUMIFS('Riwayat Nota'!$J$2:$J$3", str(ws_s["D2"].value))
        self.assertIn("COUNTIFS('Riwayat Nota'!$D$2:$D$3", str(ws_s["E2"].value))


if __name__ == "__main__":
    unittest.main()
