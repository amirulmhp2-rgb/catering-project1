"""
AI #2 Semantic Mapper & Python Deterministic Guard untuk pipeline:
AI #1 (raw OCR -> receipt_ocr_staging) -> AI #2 / DB (semantic map) -> Python (Decimal math & guard) -> Template .xlsx.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

import httpx

from core.config import settings
from services.alias_service import AliasService

logger = logging.getLogger(__name__)

VALID_CATEGORIES = ("bahan_pangan", "kemasan_plastik", "operasional", "lainnya")
VALID_STATUSES = ("active", "cancelled", "uncertain")
VALID_UNIT_PRICE_SOURCES = ("explicit", "derived", "none")

# Seed global unit aliases (dapat dioverride dengan alias tenant)
GLOBAL_UNIT_ALIASES: Dict[str, str] = {
    "ds": "dus",
    "dus": "dus",
    "duss": "dus",
    "krt": "karton",
    "ktn": "karton",
    "karton": "karton",
    "sak": "sak",
    "krg": "karung",
    "karung": "karung",
    "goni": "karung",
    "bal": "bal",
    "ball": "bal",
    "pak": "pack",
    "pck": "pack",
    "pk": "pack",
    "pack": "pack",
    "bks": "bungkus",
    "bgks": "bungkus",
    "bungkus": "bungkus",
    "ktk": "kotak",
    "kotak": "kotak",
    "box": "kotak",
    "btl": "botol",
    "botol": "botol",
    "pch": "pouch",
    "pouch": "pouch",
    "sch": "sachet",
    "sct": "sachet",
    "sachet": "sachet",
    "jrg": "jerigen",
    "jerigen": "jerigen",
    "klg": "kaleng",
    "kaleng": "kaleng",
    "rll": "roll",
    "rol": "roll",
    "roll": "roll",
    "tbg": "tabung",
    "tabung": "tabung",
    "kg": "kg",
    "kilo": "kg",
    "kilogram": "kg",
    "g": "gram",
    "gr": "gram",
    "grm": "gram",
    "gram": "gram",
    "ons": "ons",
    "l": "liter",
    "ltr": "liter",
    "liter": "liter",
    "litre": "liter",
    "ml": "ml",
    "cc": "ml",
    "ikat": "ikat",
    "iket": "ikat",
    "unt": "ikat",
    "papan": "papan",
    "ppn": "papan",
    "btr": "butir",
    "butir": "butir",
    "bh": "buah",
    "buah": "buah",
    "ekr": "ekor",
    "ekor": "ekor",
    "pc": "pcs",
    "pcs": "pcs",
    "ps": "pcs",
}

_KEMASAN_KEYWORDS = (
    "plastik", "kresek", "kantong", "cup", "mika", "box makan", "lunch box",
    "styrofoam", "sterofoam", "sedotan", "sendok plastik", "garpu plastik",
    "karet gelang", "wrapping", "cling wrap", "aluminium foil", "kertas nasi",
    "paper bowl", "thinwall", "zipper", "standing pouch",
)

_OPERASIONAL_KEYWORDS = (
    "gas", "lpg", "listrik", "bensin", "solar", "bbm", "sabun", "deterjen",
    "pembersih", "tisu", "tissue", "karbol", "pel", "sikat", "sarung tangan",
    "masker", "atk", "kertas", "tinta", "air galon", "galon", "lap", "serbet",
)

_NON_BAHAN_CATEGORY_MAP = {
    "bahan_kemasan": "kemasan_plastik",
    "kemasan_plastik": "kemasan_plastik",
    "kebersihan_dapur": "operasional",
    "alat_tulis": "operasional",
    "operasional": "operasional",
    "bahan_pangan": "bahan_pangan",
    "lainnya": "lainnya",
}

MATH_MISMATCH_TOLERANCE = Decimal("100")


def _to_decimal(val: Any, default: Optional[Decimal] = None) -> Optional[Decimal]:
    if val is None or val == "":
        return default
    try:
        return Decimal(str(val))
    except (InvalidOperation, TypeError, ValueError):
        return default


def _to_int_or_none(val: Any) -> Optional[int]:
    dec = _to_decimal(val)
    if dec is None:
        return None
    return int(dec.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def normalize_unit_alias(
    satuan_raw: Optional[str],
    tenant_unit_aliases: Optional[Mapping[str, str]] = None,
) -> str:
    raw = (satuan_raw or "").strip()
    if not raw:
        return "pcs"
    key = raw.casefold()
    if tenant_unit_aliases:
        for alias_k, alias_v in tenant_unit_aliases.items():
            if str(alias_k).strip().casefold() == key and str(alias_v).strip():
                return str(alias_v).strip().casefold()
    return GLOBAL_UNIT_ALIASES.get(key, key)


def normalize_category(raw_category: Optional[str], item_text: str = "") -> str:
    cat = (raw_category or "").strip().casefold()
    mapped = _NON_BAHAN_CATEGORY_MAP.get(cat)
    text_lower = (item_text or "").casefold()

    if any(kw in text_lower for kw in _KEMASAN_KEYWORDS):
        return "kemasan_plastik"
    if mapped and mapped != "lainnya":
        return mapped
    if any(kw in text_lower for kw in _OPERASIONAL_KEYWORDS):
        return "operasional"
    if mapped:
        return mapped
    return "bahan_pangan" if item_text.strip() else "lainnya"


def normalize_status(status_hint: Optional[str], is_cancelled: bool = False) -> str:
    if is_cancelled:
        return "cancelled"
    s = (status_hint or "").strip().casefold()
    if s in VALID_STATUSES:
        return s
    return "active"


def _join_guard_notes(*notes: Optional[str]) -> str:
    unique: List[str] = []
    seen = set()
    for note in notes:
        if not note:
            continue
        for part in str(note).split(";"):
            cleaned = part.strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                unique.append(cleaned)
    return "; ".join(unique)


def build_riwayat_nota_rows(
    mapper_output: Mapping[str, Any],
    *,
    tenant_unit_aliases: Optional[Mapping[str, str]] = None,
    ocr_confidence: Optional[float] = None,
    unclear_items: Optional[Sequence[str]] = None,
    extra_guard_note: Optional[str] = None,
    fallback_date: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Python deterministic validation + calculation layer.
    Converts AI #2 MapperOutput into exact 13-column `Riwayat Nota` rows
    and computes SUM totals strictly in Python (Decimal).
    """
    meta = mapper_output.get("receipt_meta") or {}
    tanggal = (meta.get("receipt_date") or fallback_date or date.today().isoformat()).strip()
    nama_toko = (meta.get("store_name") or "").strip()
    receipt_total_explicit = _to_int_or_none(meta.get("receipt_total_explicit"))

    unclear_joined = " ".join(str(x) for x in (unclear_items or [])).casefold()
    is_blur_receipt = ocr_confidence is not None and float(ocr_confidence) < 0.7

    rows_out: List[Dict[str, Any]] = []
    active_total = Decimal("0")
    uncertain_total = Decimal("0")
    cancelled_total = Decimal("0")

    for raw_row in mapper_output.get("rows") or []:
        item_raw = str(raw_row.get("item_raw") or "").strip() or "Unknown"
        item_mapped = str(raw_row.get("item_mapped") or "").strip() or item_raw

        qty_dec = _to_decimal(raw_row.get("qty"), Decimal("0"))
        if qty_dec is None:
            qty_dec = Decimal("0")

        satuan_raw = str(raw_row.get("satuan_raw") or "").strip() or "pcs"
        satuan_norm_hint = str(raw_row.get("satuan_norm") or "").strip()
        satuan_norm = normalize_unit_alias(
            satuan_norm_hint or satuan_raw,
            tenant_unit_aliases=tenant_unit_aliases,
        )

        # Strict rule: harga_satuan diisi HANYA jika eksplisit di nota
        harga_explicit = _to_int_or_none(raw_row.get("harga_satuan_explicit"))
        if harga_explicit is not None:
            harga_satuan: Optional[int] = harga_explicit
            unit_price_source = "explicit"
        else:
            harga_satuan = None
            unit_price_source = "none"

        subtotal_raw = _to_int_or_none(raw_row.get("subtotal_raw"))
        if subtotal_raw is not None:
            subtotal = subtotal_raw
        elif harga_satuan is not None and qty_dec > 0:
            subtotal = int((qty_dec * Decimal(harga_satuan)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        else:
            subtotal = 0

        is_cancelled = bool(raw_row.get("is_cancelled")) or (
            str(raw_row.get("status_hint") or "").strip().casefold() == "cancelled"
        )
        status = normalize_status(raw_row.get("status_hint"), is_cancelled=is_cancelled)
        kategori = normalize_category(raw_row.get("kategori"), f"{item_raw} {item_mapped}")

        guard_notes: List[str] = []
        if extra_guard_note:
            guard_notes.append(extra_guard_note)

        # Python deterministic math check
        if not is_cancelled and harga_satuan is not None and qty_dec > 0 and subtotal_raw is not None:
            expected = (qty_dec * Decimal(harga_satuan)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            if abs(expected - Decimal(subtotal)) > MATH_MISMATCH_TOLERANCE:
                guard_notes.append("math_mismatch")
                if status == "active":
                    status = "uncertain"

        # Zero amount check
        if not is_cancelled and subtotal <= 0:
            guard_notes.append("zero_amount_check")
            if status == "active":
                status = "uncertain"

        # Blur / unclear item check
        if not is_cancelled and (
            is_blur_receipt
            or (unclear_joined and item_raw.casefold() in unclear_joined)
        ):
            guard_notes.append("watermark_blur")
            if status == "active":
                status = "uncertain"

        if raw_row.get("guard_note"):
            guard_notes.append(str(raw_row["guard_note"]))

        if status == "active":
            active_total += Decimal(subtotal)
        elif status == "uncertain":
            uncertain_total += Decimal(subtotal)
        else:
            cancelled_total += Decimal(subtotal)

        rows_out.append({
            "tanggal": tanggal,
            "nama_toko": nama_toko,
            "item_raw": item_raw,
            "item_mapped": item_mapped,
            "qty": qty_dec,
            "satuan_raw": satuan_raw,
            "satuan_norm": satuan_norm,
            "harga_satuan": harga_satuan,
            "unit_price_source": unit_price_source,
            "subtotal": subtotal,
            "kategori": kategori,
            "status": status,
            "catatan_guard": _join_guard_notes(*guard_notes),
        })

    receipt_total_diff: Optional[int] = None
    if receipt_total_explicit is not None:
        receipt_total_diff = int(active_total - Decimal(receipt_total_explicit))

    return {
        "receipt_meta": {
            "store_name": nama_toko,
            "receipt_date": tanggal,
            "receipt_total_explicit": receipt_total_explicit,
        },
        "rows": rows_out,
        "summary": {
            "active_subtotal_sum": int(active_total),
            "uncertain_subtotal_sum": int(uncertain_total),
            "cancelled_subtotal_sum": int(cancelled_total),
            "receipt_total_diff": receipt_total_diff,
            "active_count": sum(1 for r in rows_out if r["status"] == "active"),
            "uncertain_count": sum(1 for r in rows_out if r["status"] == "uncertain"),
            "cancelled_count": sum(1 for r in rows_out if r["status"] == "cancelled"),
        },
    }


AI2_MAPPER_PROMPT = """Kamu adalah AI #2 (Semantic Mapper) untuk nota belanja dapur.
Tugasmu HANYA memetakan item dari hasil OCR mentah ke skema template standar.
DILARANG KERAS menghitung ulang qty, harga_satuan_explicit, atau subtotal_raw. Salin angka mentah persis apa adanya.

Return HANYA JSON valid dengan struktur PERSIS berikut:
{
  "receipt_meta": {
    "store_name": "nama toko atau string kosong",
    "receipt_date": "YYYY-MM-DD atau null",
    "receipt_total_explicit": null
  },
  "rows": [
    {
      "row_index": 1,
      "item_raw": "teks asli baris nota",
      "item_mapped": "nama bahan standar dari katalog jika cocok, atau nama rapi tanpa singkatan pasar",
      "qty": 3,
      "satuan_raw": "satuan asli",
      "satuan_norm": "satuan ternormalisasi (dus/karung/sak/bal/pack/kg/gram/liter/ml/pcs/ikat/papan/botol/pouch/bungkus)",
      "harga_satuan_explicit": null,
      "subtotal_raw": 1050000,
      "kategori": "bahan_pangan | kemasan_plastik | operasional | lainnya",
      "status_hint": "active | cancelled | uncertain"
    }
  ]
}

Aturan tegas:
1. Jika item sudah cocok dengan daftar katalog produk tenant, gunakan nama produk standar dari katalog tersebut.
2. Jangan isi harga_satuan_explicit jika tidak eksplisit tertulis di data mentah (biarkan null).
3. kategori hanya boleh salah satu dari: bahan_pangan, kemasan_plastik, operasional, lainnya.
4. status_hint: "cancelled" jika is_cancelled=true, "uncertain" jika is_zero_amount=true atau item tidak jelas, selain itu "active".
"""


class ReceiptMapperService:
    """
    Stage 2 mapper: DB-first (`use_ai=False`) + optional AI #2 Gemini mapper (`use_ai=True`),
    followed by Python deterministic calculation & guard validation.
    """

    def __init__(self) -> None:
        self.api_key = settings.gemini_api_key
        self.model = settings.gemini_text_model
        self.api_url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent?key={self.api_key}"
        )

    def build_contract_from_raw_receipt(
        self,
        raw_receipt: Mapping[str, Any],
        *,
        tenant_id: Optional[str] = None,
        supabase=None,
        products_cache: Optional[List[dict]] = None,
        aliases_cache: Optional[List[dict]] = None,
        tenant_unit_aliases: Optional[Mapping[str, str]] = None,
        use_ai: bool = False,
        fallback_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Map raw AI #1 receipt JSON into the AI #2 contract, then run Python Decimal guard.
        `use_ai=False` is prioritized on the OCR worker path (DB/Alias lookup first).
        """
        raw_items = raw_receipt.get("items") or []
        alias_svc = AliasService() if (supabase is not None and tenant_id) else None

        product_names = [
            p.get("name") for p in (products_cache or []) if isinstance(p, Mapping) and p.get("name")
        ]
        aliases_by_name: Dict[str, str] = {}
        for al in aliases_cache or []:
            if not isinstance(al, Mapping):
                continue
            al_name = str(al.get("alias_name") or "").strip().casefold()
            prod_name = (al.get("products") or {}).get("name") if isinstance(al.get("products"), Mapping) else None
            if al_name and prod_name:
                aliases_by_name[al_name] = str(prod_name)

        mapped_rows: List[Dict[str, Any]] = []
        unresolved_indices: List[int] = []

        for idx, item in enumerate(raw_items, start=1):
            if not isinstance(item, Mapping):
                continue
            item_raw = str(item.get("raw_name") or item.get("nama_item") or "Unknown").strip()
            nama_canonical = str(item.get("nama_canonical") or "").strip()
            lookup_name = nama_canonical or item_raw

            item_mapped = ""
            # 1. Exact/Alias DB lookup first (use_ai=False prioritized)
            for p in products_cache or []:
                pname = str(p.get("name") or "").strip()
                if pname and pname.casefold() in (item_raw.casefold(), lookup_name.casefold()):
                    item_mapped = pname
                    break

            if not item_mapped:
                item_mapped = (
                    aliases_by_name.get(item_raw.casefold())
                    or aliases_by_name.get(lookup_name.casefold())
                    or ""
                )

            if not item_mapped and alias_svc is not None and tenant_id:
                try:
                    res = alias_svc.resolve(
                        lookup_name,
                        tenant_id,
                        supabase,
                        use_ai=False,
                        products_cache=products_cache,
                    )
                    if not res.get("needs_confirmation") and res.get("product_name"):
                        item_mapped = str(res["product_name"])
                except Exception as e:
                    logger.warning("AliasService lookup failed for '%s': %s", lookup_name, e)

            if not item_mapped:
                unresolved_indices.append(idx)
                item_mapped = nama_canonical or item_raw

            satuan_raw = str(item.get("satuan") or item.get("unit") or "pcs").strip()
            satuan_norm = normalize_unit_alias(satuan_raw, tenant_unit_aliases=tenant_unit_aliases)

            raw_qty = item.get("raw_qty")
            if raw_qty is None:
                raw_qty = item.get("qty_pasti", item.get("qty", 1))

            raw_price = item.get("raw_price") if "raw_price" in item else item.get("harga_satuan")
            raw_subtotal = item.get("raw_subtotal")
            if raw_subtotal is None:
                raw_subtotal = item.get("subtotal", 0)

            is_cancelled = bool(item.get("is_cancelled", False))
            is_zero = bool(item.get("is_zero_amount", False))
            status_hint = "cancelled" if is_cancelled else ("uncertain" if is_zero else "active")

            mapped_rows.append({
                "row_index": idx,
                "item_raw": item_raw,
                "item_mapped": item_mapped,
                "qty": raw_qty,
                "satuan_raw": satuan_raw,
                "satuan_norm": satuan_norm,
                "harga_satuan_explicit": raw_price,
                "subtotal_raw": raw_subtotal,
                "kategori": normalize_category(item.get("kategori"), f"{item_raw} {item_mapped}"),
                "status_hint": status_hint,
            })

        contract: Dict[str, Any] = {
            "receipt_meta": {
                "store_name": raw_receipt.get("nama_toko") or "",
                "receipt_date": raw_receipt.get("tanggal") or fallback_date,
                "receipt_total_explicit": raw_receipt.get("total"),
            },
            "rows": mapped_rows,
        }

        # Optional AI #2 refinement ONLY when explicitly enabled AND unresolved items exist
        if use_ai and unresolved_indices and self.api_key:
            ai_contract = self._call_ai2_mapper(
                contract=contract,
                product_catalog=product_names,
                unresolved_indices=set(unresolved_indices),
                tenant_unit_aliases=tenant_unit_aliases,
            )
            if ai_contract:
                contract = ai_contract

        return build_riwayat_nota_rows(
            contract,
            tenant_unit_aliases=tenant_unit_aliases,
            ocr_confidence=raw_receipt.get("ocr_confidence"),
            unclear_items=raw_receipt.get("unclear_items"),
            fallback_date=fallback_date,
        )

    def _call_ai2_mapper(
        self,
        *,
        contract: Dict[str, Any],
        product_catalog: Sequence[str],
        unresolved_indices: set[int],
        tenant_unit_aliases: Optional[Mapping[str, str]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Invoke Gemini text model strictly for semantic field mapping (never math)."""
        prompt_payload = {
            "product_catalog": list(product_catalog[:200]),
            "unit_aliases": {**GLOBAL_UNIT_ALIASES, **(dict(tenant_unit_aliases or {}))},
            "receipt_meta": contract["receipt_meta"],
            "rows": [
                r for r in contract["rows"] if r["row_index"] in unresolved_indices
            ],
        }
        payload = {
            "contents": [
                {
                    "parts": [
                        {
                            "text": (
                                f"{AI2_MAPPER_PROMPT}\n\n"
                                f"DATA INPUT:\n{json.dumps(prompt_payload, ensure_ascii=False)}"
                            )
                        }
                    ]
                }
            ],
            "generationConfig": {"temperature": 0.1, "maxOutputTokens": 4096},
        }
        try:
            with httpx.Client(timeout=30) as client:
                resp = client.post(self.api_url, json=payload)
                resp.raise_for_status()
                raw = resp.json()
            text = raw["candidates"][0]["content"]["parts"][0]["text"]
            text = re.sub(r"```json\s*", "", text)
            text = re.sub(r"```\s*", "", text)
            parsed = json.loads(text.strip())
            ai_rows = {
                int(r["row_index"]): r
                for r in (parsed.get("rows") or [])
                if isinstance(r, Mapping) and r.get("row_index") is not None
            }
        except Exception as e:
            logger.warning("AI #2 mapper fallback to deterministic mapping: %s", e)
            return None

        merged_rows: List[Dict[str, Any]] = []
        for orig in contract["rows"]:
            row_copy = dict(orig)
            if orig["row_index"] in unresolved_indices and orig["row_index"] in ai_rows:
                ai_row = ai_rows[orig["row_index"]]
                # AI #2 may only refine semantic fields; numeric fields remain locked to raw!
                if ai_row.get("item_mapped"):
                    row_copy["item_mapped"] = str(ai_row["item_mapped"]).strip()
                if ai_row.get("satuan_norm"):
                    row_copy["satuan_norm"] = str(ai_row["satuan_norm"]).strip()
                if ai_row.get("kategori") in VALID_CATEGORIES:
                    row_copy["kategori"] = ai_row["kategori"]
                if ai_row.get("status_hint") in VALID_STATUSES and orig["status_hint"] != "cancelled":
                    row_copy["status_hint"] = ai_row["status_hint"]
            merged_rows.append(row_copy)

        return {
            "receipt_meta": contract["receipt_meta"],
            "rows": merged_rows,
        }


def rows_from_transaction_records(
    transactions: Iterable[Mapping[str, Any]],
    items: Iterable[Mapping[str, Any]],
    *,
    tenant_unit_aliases: Optional[Mapping[str, str]] = None,
) -> List[Dict[str, Any]]:
    """
    Build normalized `Riwayat Nota` rows from persisted `transactions` + `transaction_items`
    (for template export of existing DB transactions).
    """
    trx_map = {str(t.get("id")): t for t in transactions if t.get("id")}
    grouped_rows: Dict[str, List[Dict[str, Any]]] = {}

    for item in items:
        tid = str(item.get("transaction_id") or "")
        trx = trx_map.get(tid)
        if not trx:
            continue

        item_raw = str(item.get("ocr_nama_asli") or item.get("product_name") or "Unknown").strip()
        item_mapped = str(item.get("product_name") or item_raw).strip()
        satuan_raw = str(item.get("unit") or "pcs").strip()
        satuan_norm = normalize_unit_alias(satuan_raw, tenant_unit_aliases=tenant_unit_aliases)

        price_is_explicit = item.get("price_is_explicit")
        raw_price = item.get("harga_snapshot", item.get("price"))
        harga_explicit = raw_price if price_is_explicit is True else None

        is_cancelled = bool(item.get("is_cancelled")) or item.get("skip_reason") == "cancelled"
        is_zero = bool(item.get("is_zero_amount")) or item.get("skip_reason") == "zero_amount"
        needs_confirm = bool(item.get("needs_confirmation"))

        status_hint = "cancelled" if is_cancelled else ("uncertain" if (is_zero or needs_confirm) else "active")
        guard_note = "needs_confirmation" if (needs_confirm and not is_cancelled) else None

        grouped_rows.setdefault(tid, []).append({
            "row_index": len(grouped_rows.get(tid, [])) + 1,
            "item_raw": item_raw,
            "item_mapped": item_mapped,
            "qty": item.get("qty", 0),
            "satuan_raw": satuan_raw,
            "satuan_norm": satuan_norm,
            "harga_satuan_explicit": harga_explicit,
            "subtotal_raw": item.get("subtotal", 0),
            "kategori": normalize_category(item.get("kategori"), f"{item_raw} {item_mapped}"),
            "status_hint": status_hint,
            "guard_note": guard_note,
        })

    all_rows: List[Dict[str, Any]] = []
    for tid, rows in grouped_rows.items():
        trx = trx_map[tid]
        contract = {
            "receipt_meta": {
                "store_name": trx.get("nama_toko") or "",
                "receipt_date": str(trx.get("date") or "")[:10] or date.today().isoformat(),
                "receipt_total_explicit": trx.get("total"),
            },
            "rows": rows,
        }
        built = build_riwayat_nota_rows(
            contract,
            tenant_unit_aliases=tenant_unit_aliases,
            ocr_confidence=trx.get("ocr_confidence"),
        )
        all_rows.extend(built["rows"])

    all_rows.sort(key=lambda r: (r["tanggal"], r["nama_toko"], r["item_raw"]))
    return all_rows


receipt_mapper_service = ReceiptMapperService()
