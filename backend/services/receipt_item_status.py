from decimal import Decimal, InvalidOperation
from typing import Any, Iterable, Mapping


def get_skip_reason(item: Mapping[str, Any]) -> str | None:
    if item.get("is_cancelled"):
        return "cancelled"
    return "zero_amount" if item.get("is_zero_amount") else None


def is_mapping_required(item: Mapping[str, Any]) -> bool:
    return bool(item.get("needs_confirmation")) and not bool(item.get("is_skipped"))


def count_unmapped_items(items: Iterable[Mapping[str, Any]]) -> int:
    unique_names = set()
    for item in items:
        if not is_mapping_required(item):
            continue
        name = " ".join(
            str(item.get("ocr_nama_asli") or item.get("raw_name") or item.get("product_name") or "")
            .split()
        ).casefold()
        unique_names.add(name or str(item.get("id") or id(item)))
    return len(unique_names)


def sum_receipt_item_subtotals(items: Iterable[Mapping[str, Any]]) -> Decimal:
    total = Decimal("0")
    for item in items:
        if get_skip_reason(item):
            continue
        try:
            subtotal_value = item.get("raw_subtotal", item.get("subtotal"))
            if subtotal_value is None or (
                not item.get("is_zero_amount")
                and Decimal(str(subtotal_value or 0)) <= 0
                and Decimal(str(item.get("raw_price", item.get("harga_satuan", item.get("price"))) or 0)) > 0
            ):
                raw_price = item.get("raw_price", item.get("harga_satuan", item.get("price")))
                raw_qty = item.get("raw_qty", item.get("qty"))
                subtotal_value = Decimal(str(raw_price or 0)) * Decimal(str(raw_qty or 0))
            total += Decimal(str(subtotal_value or 0))
        except (InvalidOperation, TypeError, ValueError):
            continue
    return total