"""
Template-based .xlsx writer using `openpyxl.load_workbook`.
Mengisi sheet utama `Riwayat Nota` (mulai dari marker `{{START_ROWS}}` / row 2)
serta mengaitkan sheet rekap `Harian` dan `Stok` lewat rumus Excel (SUMIFS/COUNTIFS).
"""

from __future__ import annotations

import io
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from openpyxl import load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from services.receipt_mapper_service import VALID_CATEGORIES
from templates.generate_template import build_template_workbook

DEFAULT_TEMPLATE_PATH = Path(__file__).parent.parent / "templates" / "pembukuan_template.xlsx"

BODY_FONT = Font(name="Segoe UI", size=10)
BOLD_FONT = Font(name="Segoe UI", size=10, bold=True)
MUTED_BOLD_FONT = Font(name="Segoe UI", size=10, bold=True, color="7F1D1D")
SUMMARY_FILL = PatternFill(start_color="E3F2FD", end_color="E3F2FD", fill_type="solid")
UNCERTAIN_BANNER_FILL = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")
CANCELLED_BANNER_FILL = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
THIN_BORDER = Border(
    left=Side(style="thin", color="D1D5DB"),
    right=Side(style="thin", color="D1D5DB"),
    top=Side(style="thin", color="D1D5DB"),
    bottom=Side(style="thin", color="D1D5DB"),
)
RP_FORMAT = '"Rp "#,##0;[Red]"Rp "-#,##0;"-"'
QTY_FORMAT = "#,##0.###"


def _find_start_row(wb, ws, marker: str, defined_name: str, default_row: int = 2) -> int:
    # 1. Check cell marker first (e.g. {{START_ROWS}})
    for row in ws.iter_rows(min_row=1, max_row=min(ws.max_row, 20), max_col=1):
        cell = row[0]
        if isinstance(cell.value, str) and cell.value.strip() == marker:
            cell.value = None
            return cell.row

    # 2. Fallback to DefinedName
    dn = wb.defined_names.get(defined_name)
    if dn is not None:
        for sheet_title, coord in dn.destinations:
            if sheet_title == ws.title and coord:
                match_digits = "".join(ch for ch in coord if ch.isdigit())
                if match_digits:
                    return int(match_digits)

    return default_row


def _to_excel_number(val: Any) -> Any:
    if val is None or val == "":
        return None
    if isinstance(val, Decimal):
        return float(val) if val != val.to_integral_value() else int(val)
    return val


def _write_riwayat_row(ws, row_idx: int, row_data: Mapping[str, Any]) -> None:
    values = [
        row_data.get("tanggal", ""),
        row_data.get("nama_toko", ""),
        row_data.get("item_raw", ""),
        row_data.get("item_mapped", ""),
        _to_excel_number(row_data.get("qty")),
        row_data.get("satuan_raw", ""),
        row_data.get("satuan_norm", ""),
        _to_excel_number(row_data.get("harga_satuan")),  # None -> blank cell
        row_data.get("unit_price_source", "none"),
        _to_excel_number(row_data.get("subtotal", 0)),
        row_data.get("kategori", "lainnya"),
        row_data.get("status", "active"),
        row_data.get("catatan_guard", ""),
    ]
    for col_idx, val in enumerate(values, start=1):
        cell = ws.cell(row=row_idx, column=col_idx, value=val)
        cell.font = BODY_FONT
        cell.border = THIN_BORDER
        if col_idx == 5:
            cell.number_format = QTY_FORMAT
            cell.alignment = Alignment(horizontal="right", vertical="center")
        elif col_idx in (8, 10):
            cell.number_format = RP_FORMAT
            cell.alignment = Alignment(horizontal="right", vertical="center")
        elif col_idx in (1, 9, 12):
            cell.alignment = Alignment(horizontal="center", vertical="center")
        else:
            cell.alignment = Alignment(horizontal="left", vertical="center")


class ReceiptTemplateExporter:
    """Populate `pembukuan_template.xlsx` without rebuilding template layout/styling."""

    def __init__(self, template_path: Path = DEFAULT_TEMPLATE_PATH) -> None:
        self.template_path = template_path

    def _load_wb(self):
        if self.template_path.exists():
            return load_workbook(self.template_path)
        return build_template_workbook()

    def build_workbook(self, rows: Iterable[Mapping[str, Any]]):
        all_rows = list(rows)
        active_rows = [r for r in all_rows if r.get("status") == "active"]
        uncertain_rows = [r for r in all_rows if r.get("status") == "uncertain"]
        cancelled_rows = [r for r in all_rows if r.get("status") == "cancelled"]

        wb = self._load_wb()

        # ─── 1. Sheet Utama: Riwayat Nota ───────────────────────────────────
        ws_riwayat = wb["Riwayat Nota"]
        start_row = _find_start_row(wb, ws_riwayat, "{{START_ROWS}}", "START_ROWS", default_row=2)

        curr_row = start_row
        for item in active_rows:
            _write_riwayat_row(ws_riwayat, curr_row, item)
            curr_row += 1

        last_active_row = curr_row - 1

        # Baris Ringkasan Aktif — rumus =SUM(J2:J{last_row}) khusus status="active"
        summary_row = curr_row if active_rows else start_row + 1
        ws_riwayat.cell(row=summary_row, column=1, value="RINGKASAN AKTIF").font = BOLD_FONT
        ws_riwayat.cell(row=summary_row, column=4, value=f"{len(active_rows)} item aktif").font = BOLD_FONT
        sum_cell = ws_riwayat.cell(
            row=summary_row,
            column=10,
            value=f"=SUM(J{start_row}:J{last_active_row})" if last_active_row >= start_row else 0,
        )
        sum_cell.font = BOLD_FONT
        sum_cell.number_format = RP_FORMAT
        sum_cell.alignment = Alignment(horizontal="right", vertical="center")
        for col_idx in range(1, 14):
            c = ws_riwayat.cell(row=summary_row, column=col_idx)
            c.fill = SUMMARY_FILL
            c.border = THIN_BORDER

        curr_row = summary_row + 2

        # Blok Terpisah: Item Uncertain (di luar SUM aktif)
        if uncertain_rows:
            banner = ws_riwayat.cell(
                row=curr_row,
                column=1,
                value="BLOK PERLU VERIFIKASI (DI LUAR SUM AKTIF)",
            )
            banner.font = BOLD_FONT
            for col_idx in range(1, 14):
                c = ws_riwayat.cell(row=curr_row, column=col_idx)
                c.fill = UNCERTAIN_BANNER_FILL
                c.border = THIN_BORDER
            curr_row += 1

            u_start = curr_row
            for item in uncertain_rows:
                _write_riwayat_row(ws_riwayat, curr_row, item)
                curr_row += 1
            u_end = curr_row - 1

            ws_riwayat.cell(row=curr_row, column=1, value="SUBTOTAL PERLU VERIFIKASI").font = BOLD_FONT
            u_sum = ws_riwayat.cell(row=curr_row, column=10, value=f"=SUM(J{u_start}:J{u_end})")
            u_sum.font = BOLD_FONT
            u_sum.number_format = RP_FORMAT
            curr_row += 2

        # Blok Terpisah: Item Cancelled (audit trail di luar SUM aktif)
        if cancelled_rows:
            banner = ws_riwayat.cell(
                row=curr_row,
                column=1,
                value="BLOK ITEM DIBATALKAN (AUDIT TRAIL - DI LUAR SUM AKTIF)",
            )
            banner.font = MUTED_BOLD_FONT
            for col_idx in range(1, 14):
                c = ws_riwayat.cell(row=curr_row, column=col_idx)
                c.fill = CANCELLED_BANNER_FILL
                c.border = THIN_BORDER
            curr_row += 1

            c_start = curr_row
            for item in cancelled_rows:
                _write_riwayat_row(ws_riwayat, curr_row, item)
                curr_row += 1
            c_end = curr_row - 1

            ws_riwayat.cell(row=curr_row, column=1, value="SUBTOTAL DIBATALKAN").font = MUTED_BOLD_FONT
            c_sum = ws_riwayat.cell(row=curr_row, column=10, value=f"=SUM(J{c_start}:J{c_end})")
            c_sum.font = MUTED_BOLD_FONT
            c_sum.number_format = RP_FORMAT

        last_audit_row = max(curr_row, summary_row)

        # ─── 2. Sheet Rekap Formula: Harian ─────────────────────────────────
        if "Harian" in wb.sheetnames:
            self._fill_harian_sheet(
                wb,
                wb["Harian"],
                all_rows=all_rows,
                active_start=start_row,
                active_end=last_active_row,
                audit_end=last_audit_row,
            )

        # ─── 3. Sheet Rekap Formula: Stok ───────────────────────────────────
        if "Stok" in wb.sheetnames:
            self._fill_stok_sheet(
                wb,
                wb["Stok"],
                active_rows=active_rows,
                active_start=start_row,
                active_end=last_active_row,
            )

        return wb

    def _fill_harian_sheet(
        self,
        wb,
        ws,
        *,
        all_rows: List[Mapping[str, Any]],
        active_start: int,
        active_end: int,
        audit_end: int,
    ) -> None:
        start_row = _find_start_row(wb, ws, "{{START_HARIAN_ROWS}}", "START_HARIAN_ROWS", default_row=2)
        unique_dates = sorted({str(r.get("tanggal") or "") for r in all_rows if r.get("tanggal")})

        curr_row = start_row
        has_active = active_end >= active_start

        for tgl in unique_dates:
            ws.cell(row=curr_row, column=1, value=tgl).font = BODY_FONT
            for col_offset, kat in enumerate(VALID_CATEGORIES, start=2):
                formula = (
                    f"=SUMIFS('Riwayat Nota'!$J${active_start}:$J${active_end},"
                    f"'Riwayat Nota'!$A${active_start}:$A${active_end},A{curr_row},"
                    f"'Riwayat Nota'!$K${active_start}:$K${active_end},\"{kat}\","
                    f"'Riwayat Nota'!$L${active_start}:$L${active_end},\"active\")"
                    if has_active
                    else 0
                )
                c = ws.cell(row=curr_row, column=col_offset, value=formula)
                c.font = BODY_FONT
                c.number_format = RP_FORMAT
                c.border = THIN_BORDER

            tot_cell = ws.cell(row=curr_row, column=6, value=f"=SUM(B{curr_row}:E{curr_row})")
            tot_cell.font = BOLD_FONT
            tot_cell.number_format = RP_FORMAT
            tot_cell.border = THIN_BORDER

            cancel_formula = (
                f"=COUNTIFS('Riwayat Nota'!$A${active_start}:$A${audit_end},A{curr_row},"
                f"'Riwayat Nota'!$L${active_start}:$L${audit_end},\"cancelled\")"
                if audit_end >= active_start
                else 0
            )
            cancel_cell = ws.cell(row=curr_row, column=7, value=cancel_formula)
            cancel_cell.font = BODY_FONT
            cancel_cell.border = THIN_BORDER
            ws.cell(row=curr_row, column=1).border = THIN_BORDER
            curr_row += 1

        if unique_dates:
            end_row = curr_row - 1
            ws.cell(row=curr_row, column=1, value="TOTAL").font = BOLD_FONT
            ws.cell(row=curr_row, column=1).fill = SUMMARY_FILL
            ws.cell(row=curr_row, column=1).border = THIN_BORDER
            for col_idx in range(2, 8):
                col_letter = get_column_letter(col_idx)
                c = ws.cell(
                    row=curr_row,
                    column=col_idx,
                    value=f"=SUM({col_letter}{start_row}:{col_letter}{end_row})",
                )
                c.font = BOLD_FONT
                c.fill = SUMMARY_FILL
                c.border = THIN_BORDER
                if col_idx <= 6:
                    c.number_format = RP_FORMAT

    def _fill_stok_sheet(
        self,
        wb,
        ws,
        *,
        active_rows: List[Mapping[str, Any]],
        active_start: int,
        active_end: int,
    ) -> None:
        start_row = _find_start_row(wb, ws, "{{START_STOK_ROWS}}", "START_STOK_ROWS", default_row=2)
        pairs: List[Tuple[str, str]] = sorted({
            (str(r.get("item_mapped") or ""), str(r.get("satuan_norm") or ""))
            for r in active_rows
            if r.get("item_mapped")
        })

        curr_row = start_row
        has_active = active_end >= active_start

        for item_mapped, satuan_norm in pairs:
            c1 = ws.cell(row=curr_row, column=1, value=item_mapped)
            c2 = ws.cell(row=curr_row, column=2, value=satuan_norm)
            c1.font = BODY_FONT
            c2.font = BODY_FONT
            c1.border = THIN_BORDER
            c2.border = THIN_BORDER

            qty_formula = (
                f"=SUMIFS('Riwayat Nota'!$E${active_start}:$E${active_end},"
                f"'Riwayat Nota'!$D${active_start}:$D${active_end},A{curr_row},"
                f"'Riwayat Nota'!$G${active_start}:$G${active_end},B{curr_row},"
                f"'Riwayat Nota'!$L${active_start}:$L${active_end},\"active\")"
                if has_active
                else 0
            )
            c3 = ws.cell(row=curr_row, column=3, value=qty_formula)
            c3.font = BODY_FONT
            c3.number_format = QTY_FORMAT
            c3.border = THIN_BORDER

            val_formula = (
                f"=SUMIFS('Riwayat Nota'!$J${active_start}:$J${active_end},"
                f"'Riwayat Nota'!$D${active_start}:$D${active_end},A{curr_row},"
                f"'Riwayat Nota'!$G${active_start}:$G${active_end},B{curr_row},"
                f"'Riwayat Nota'!$L${active_start}:$L${active_end},\"active\")"
                if has_active
                else 0
            )
            c4 = ws.cell(row=curr_row, column=4, value=val_formula)
            c4.font = BODY_FONT
            c4.number_format = RP_FORMAT
            c4.border = THIN_BORDER

            cnt_formula = (
                f"=COUNTIFS('Riwayat Nota'!$D${active_start}:$D${active_end},A{curr_row},"
                f"'Riwayat Nota'!$G${active_start}:$G${active_end},B{curr_row},"
                f"'Riwayat Nota'!$L${active_start}:$L${active_end},\"active\")"
                if has_active
                else 0
            )
            c5 = ws.cell(row=curr_row, column=5, value=cnt_formula)
            c5.font = BODY_FONT
            c5.border = THIN_BORDER

            curr_row += 1

        if pairs:
            end_row = curr_row - 1
            ws.cell(row=curr_row, column=1, value="TOTAL").font = BOLD_FONT
            ws.cell(row=curr_row, column=1).fill = SUMMARY_FILL
            ws.cell(row=curr_row, column=1).border = THIN_BORDER
            ws.cell(row=curr_row, column=2, value="").fill = SUMMARY_FILL
            ws.cell(row=curr_row, column=2).border = THIN_BORDER
            for col_idx in (3, 4, 5):
                col_letter = get_column_letter(col_idx)
                c = ws.cell(
                    row=curr_row,
                    column=col_idx,
                    value=f"=SUM({col_letter}{start_row}:{col_letter}{end_row})",
                )
                c.font = BOLD_FONT
                c.fill = SUMMARY_FILL
                c.border = THIN_BORDER
                if col_idx == 4:
                    c.number_format = RP_FORMAT

    def export_to_bytes(self, rows: Iterable[Mapping[str, Any]]) -> bytes:
        wb = self.build_workbook(rows)
        buffer = io.BytesIO()
        wb.save(buffer)
        return buffer.getvalue()


receipt_template_exporter = ReceiptTemplateExporter()
