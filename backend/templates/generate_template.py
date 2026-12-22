from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.workbook.defined_name import DefinedName


RIWAYAT_NOTA_HEADERS = [
    "tanggal",
    "nama_toko",
    "item_raw",
    "item_mapped",
    "qty",
    "satuan_raw",
    "satuan_norm",
    "harga_satuan",
    "unit_price_source",
    "subtotal",
    "kategori",
    "status",
    "catatan_guard",
]

HARIAN_HEADERS = [
    "tanggal",
    "bahan_pangan",
    "kemasan_plastik",
    "operasional",
    "lainnya",
    "total_aktif",
    "item_dibatalkan",
]

STOK_HEADERS = [
    "item_mapped",
    "satuan_norm",
    "total_qty_masuk",
    "total_nilai",
    "jumlah_transaksi",
]

HEADER_FILL = PatternFill(start_color="0D47A1", end_color="0D47A1", fill_type="solid")
HEADER_FONT = Font(name="Segoe UI", size=10, bold=True, color="FFFFFF")
BODY_FONT = Font(name="Segoe UI", size=10)
THIN_BORDER = Border(
    left=Side(style="thin", color="D1D5DB"),
    right=Side(style="thin", color="D1D5DB"),
    top=Side(style="thin", color="D1D5DB"),
    bottom=Side(style="thin", color="D1D5DB"),
)

RIWAYAT_WIDTHS = {
    1: 13,   # tanggal
    2: 22,   # nama_toko
    3: 28,   # item_raw
    4: 24,   # item_mapped
    5: 10,   # qty
    6: 13,   # satuan_raw
    7: 13,   # satuan_norm
    8: 16,   # harga_satuan
    9: 17,   # unit_price_source
    10: 18,  # subtotal
    11: 18,  # kategori
    12: 12,  # status
    13: 28,  # catatan_guard
}


def _configure_sheet(ws, headers, marker: str, widths: dict[int, int] | None = None) -> None:
    ws.append(headers)
    ws.freeze_panes = "A2"
    ws.row_dimensions[1].height = 24
    for col_idx, title in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_idx)
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = THIN_BORDER
        col_letter = get_column_letter(col_idx)
        ws.column_dimensions[col_letter].width = (widths or {}).get(col_idx, max(len(title) + 4, 16))

    # Row 2 marker so openpyxl.load_workbook locates start row without rebuilding styling
    marker_cell = ws.cell(row=2, column=1, value=marker)
    marker_cell.font = BODY_FONT


def build_template_workbook() -> Workbook:
    wb = Workbook()

    # Sheet 1 (utama): Riwayat Nota
    ws_riwayat = wb.active
    ws_riwayat.title = "Riwayat Nota"
    _configure_sheet(ws_riwayat, RIWAYAT_NOTA_HEADERS, "{{START_ROWS}}", RIWAYAT_WIDTHS)

    # Sheet 2 (rekap formula): Harian
    ws_harian = wb.create_sheet("Harian")
    _configure_sheet(ws_harian, HARIAN_HEADERS, "{{START_HARIAN_ROWS}}")

    # Sheet 3 (rekap formula): Stok
    ws_stok = wb.create_sheet("Stok")
    _configure_sheet(ws_stok, STOK_HEADERS, "{{START_STOK_ROWS}}")

    # Named ranges pointing to start row of each sheet
    wb.defined_names.add(DefinedName("START_ROWS", attr_text="'Riwayat Nota'!$A$2"))
    wb.defined_names.add(DefinedName("START_HARIAN_ROWS", attr_text="'Harian'!$A$2"))
    wb.defined_names.add(DefinedName("START_STOK_ROWS", attr_text="'Stok'!$A$2"))

    return wb


def main() -> None:
    base = Path(__file__).parent
    base.mkdir(parents=True, exist_ok=True)
    wb = build_template_workbook()
    out_path = base / "pembukuan_template.xlsx"
    wb.save(out_path)
    print(f"Saved {out_path}")


if __name__ == "__main__":
    main()
