from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, Sequence


MAX_RECEIPT_ITEMS = 60
REPEATED_PATTERN_LIMIT = 3
MAX_PATTERN_LENGTH = 10


def _number_key(value: Any) -> str:
    if value is None or value == "":
        return ""
    try:
        number = Decimal(str(value)).normalize()
        return format(number, "f")
    except (InvalidOperation, TypeError, ValueError):
        return str(value).strip().casefold()


def item_fingerprint(item: Mapping[str, Any]) -> tuple[str, ...]:
    return (
        str(item.get("raw_name") or item.get("nama_item") or item.get("name") or "").strip().casefold(),
        _number_key(item.get("raw_qty", item.get("qty_pasti", item.get("qty")))),
        str(item.get("satuan") or item.get("unit") or "").strip().casefold(),
        _number_key(item.get("raw_price", item.get("harga_satuan", item.get("price")))),
        _number_key(item.get("raw_subtotal", item.get("subtotal"))),
        str(bool(item.get("is_cancelled"))),
        str(bool(item.get("is_zero_amount"))),
    )


def deduplicate_consecutive_items(items: Sequence[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    unique_items: list[dict[str, Any]] = []
    previous_fingerprint = None
    removed_count = 0

    for item in items:
        fingerprint = item_fingerprint(item)
        if unique_items and fingerprint == previous_fingerprint:
            removed_count += 1
            continue
        unique_items.append(dict(item))
        previous_fingerprint = fingerprint

    return unique_items, removed_count


def find_repeated_pattern(items: Sequence[Mapping[str, Any]]) -> tuple[int, int] | None:
    fingerprints = [item_fingerprint(item) for item in items]
    item_count = len(fingerprints)

    for start in range(item_count):
        max_pattern_length = min(MAX_PATTERN_LENGTH, (item_count - start) // 2)
        for pattern_length in range(1, max_pattern_length + 1):
            pattern = fingerprints[start:start + pattern_length]
            repetitions = 1
            next_start = start + pattern_length
            while next_start + pattern_length <= item_count:
                if fingerprints[next_start:next_start + pattern_length] != pattern:
                    break
                repetitions += 1
                next_start += pattern_length
            min_repetitions = REPEATED_PATTERN_LIMIT
            if item_count >= 8 and pattern_length >= 2:
                min_repetitions = 2
            if repetitions >= min_repetitions:
                return pattern_length, repetitions

    return None


def sanitize_receipt_items(items: Any) -> tuple[list[dict[str, Any]], int, str | None]:
    if not isinstance(items, list):
        return [], 0, "items_not_array"
    if any(not isinstance(item, dict) for item in items):
        return [], 0, "item_not_object"
    if len(items) > MAX_RECEIPT_ITEMS:
        return [], 0, f"item_count_exceeds_limit:{len(items)}"

    deduplicated, removed_count = deduplicate_consecutive_items(items)
    repeated_pattern = find_repeated_pattern(deduplicated)
    if repeated_pattern:
        pattern_length, repetitions = repeated_pattern
        return deduplicated, removed_count, f"repeated_pattern:{pattern_length}x{repetitions}"

    return deduplicated, removed_count, None