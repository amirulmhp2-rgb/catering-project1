"""
backend/workers/ocr_worker.py
OCR Worker untuk nota foto — Modul 7

Dijalankan via FastAPI BackgroundTasks (non-blocking, thread pool).
Tidak menggunakan RQ/Redis karena rq tidak kompatibel Windows (fork()).

Untuk production Linux, fungsi process_ocr_job bisa dijalankan via RQ:
  from rq import Queue
  Queue("ocr", connection=redis_conn).enqueue(process_ocr_job, ...)

Jalankan: sudah terintegrasi di FastAPI, tidak perlu daemon terpisah.
"""

import json
import logging
import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional

from core.config import settings
from core.database import get_supabase
from services.alias_service import AliasService
from services.notification_service import NotificationService
from services.ocr_service import OCRService
from services.receipt_item_normalizer import normalize_ocr_items
from services.validation_service import ValidationService
from utils.unit_converter import is_standard_metric, resolve_standard_unit_conversion

logger = logging.getLogger(__name__)


# ─── Helper: konversi nilai ke Decimal aman ───────────────────────────────────

def _to_decimal(val: Any, precision: str = "0.01") -> Decimal:
    try:
        return Decimal(str(val or 0)).quantize(Decimal(precision))
    except InvalidOperation:
        return Decimal("0")


def _to_decimal3(val: Any) -> Decimal:
    return _to_decimal(val, "0.001")


def _to_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default

# ─── Helper: filter basa-basi AI dari array flag ──────────────────────────────

# Gemini sering mengisi math_mismatches/unclear_items dengan string basa-basi
# seperti ["Tidak ada"] atau ["Semua jelas"] alih-alih mengembalikan [].
# Filter ini membuang entri-entri palsu tersebut agar tidak memicu peringatan.
_AI_FALSE_ALARM_WORDS = frozenset({
    "tidak ada", "none", "n/a", "kosong", "jelas", "tidak", "aman",
    "semua jelas", "semua cocok", "tidak ditemukan", "no issues",
    "no mismatches", "all clear", "-", "null",
})


def _filter_ai_pleasantries(items: List[str]) -> List[str]:
    """Buang entri basa-basi AI dari list flag OCR."""
    if not items:
        return []
    real = []
    for entry in items:
        if not isinstance(entry, str):
            continue
        cleaned = entry.strip().lower()
        # Buang jika string terlalu pendek (<=3 char) atau cocok kata basa-basi
        if len(cleaned) <= 3:
            continue
        if cleaned in _AI_FALSE_ALARM_WORDS:
            continue
        if any(word == cleaned for word in _AI_FALSE_ALARM_WORDS):
            continue
        # Buang jika seluruh isi hanya kata basa-basi (partial match)
        if any(cleaned.startswith(w) or cleaned.endswith(w) for w in (
            "tidak ada", "none", "semua", "no issue", "all clear",
        )):
            continue
        real.append(entry)
    return real


# ─── Helper: parsing info kemasan ─────────────────────────────────────────────

def parse_packaging(raw_name: str, atribut_kemasan: Optional[str] = None) -> tuple[float, str]:
    """
    Parse packaging value and unit from raw_name or atribut_kemasan.
    Returns (packaging_value, packaging_unit)
    """
    text = atribut_kemasan or raw_name
    if not text:
        return 1.0, "pcs"
    
    # Matches patterns like "1/2 kg", "1/4 kg", "3/4 kg"
    fraction_match = re.search(r"\b(1/2|1/4|3/4)\s*(kg|g|gram|ml|l|liter)\b", text, re.I)
    if fraction_match:
        frac = fraction_match.group(1)
        unit = fraction_match.group(2).lower()
        val = 0.5 if frac == "1/2" else (0.25 if frac == "1/4" else 0.75)
        return val, unit

    # Match numbers followed by units
    match = re.search(r"(\d+(?:\.\d+)?)\s*(ml|g|kg|l|liter|gram|pcs|ons|papan|ikat|goni|dus|pack|pouch|sachet|bungkus|bks|sak|tabung|karung)\b", text, re.I)
    if match:
        try:
            val = float(match.group(1))
            unit = match.group(2).lower()
            return val, unit
        except ValueError:
            pass
    return 1.0, "pcs"


# ─── Helper: resolver nama produk dan alias tenant ───────────────────────────

def _normalize_product_match_name(value: Optional[str]) -> str:
    normalized = " ".join(re.findall(r"[a-z0-9]+", (value or "").casefold()))
    return re.sub(r"(\d)\s+(kg|g|ml|l)\b", r"\1\2", normalized)


def fuzzy_resolve_product(
    nama_alias: str,
    tenant_id: str,
    supabase,
    products_cache: Optional[List[dict]] = None,
    aliases_cache: Optional[List[dict]] = None,
) -> dict:
    """
    Resolve OCR names only by exact normalized product or alias matches.
    Returns resolving dict:
      {product_id, product_name, packaging_value, packaging_unit, confidence, needs_confirmation}
    """
    name_clean = _normalize_product_match_name(nama_alias)
    if not name_clean:
        return {
            "product_id": None,
            "product_name": nama_alias,
            "packaging_value": 1.0,
            "packaging_unit": "pcs",
            "confidence": 0.0,
            "needs_confirmation": True
        }

    # Fetch aliases from DB
    if aliases_cache is not None:
        aliases = aliases_cache
    else:
        try:
            alias_resp = (
                supabase.table("product_aliases")
                .select("product_id, alias_name, packaging_value, packaging_unit, products!product_id(name)")
                .eq("tenant_id", tenant_id)
                .execute()
            )
            aliases = getattr(alias_resp, "data", None) or []
        except Exception as e:
            logger.error(f"Error fetching product aliases: {e}")
            aliases = []

    # 1. Exact match in aliases
    for al in aliases:
        if _normalize_product_match_name(al.get("alias_name")) == name_clean:
            prod_name = (al.get("products") or {}).get("name") or al["alias_name"]
            return {
                "product_id": al["product_id"],
                "product_name": prod_name,
                "packaging_value": float(al.get("packaging_value") or 1.0),
                "packaging_unit": al.get("packaging_unit") or "pcs",
                "confidence": 1.0,
                "needs_confirmation": False
            }

    # Fetch active products
    products = products_cache if products_cache is not None else []
    if not products:
        try:
            prod_resp = (
                supabase.table("products")
                .select("id, name, unit")
                .eq("tenant_id", tenant_id)
                .eq("is_active", True)
                .execute()
            )
            products = getattr(prod_resp, "data", None) or []
        except Exception as e:
            logger.error(f"Error fetching products: {e}")
            products = []

    # 2. Exact match in product names
    for pr in products:
        if _normalize_product_match_name(pr.get("name")) == name_clean:
            return {
                "product_id": pr["id"],
                "product_name": pr["name"],
                "packaging_value": 1.0,
                "packaging_unit": pr.get("unit") or "pcs",
                "confidence": 1.0,
                "needs_confirmation": False
            }

    # Similar-looking names stay unmapped until the user confirms and creates an alias.
    return {
        "product_id": None,
        "product_name": nama_alias.strip(),
        "packaging_value": 1.0,
        "packaging_unit": "pcs",
        "confidence": 0.0,
        "needs_confirmation": True
    }


# ─── Fungsi utama job ─────────────────────────────────────────────────────────

def process_ocr_job(
    trx_id: str,
    photo_url: str,
    tenant_id: str,
    telegram_id: int,
    batch_id: Optional[str] = None,
    image_bytes: Optional[bytes] = None,
) -> None:
    """
    FastAPI BackgroundTasks entry-point.
    Alur V5: download foto → Gemini copy-buta → fuzzy match & parsing kemasan
          → check unmapped_hold → validation → notification.
    """
    logger.info(f"OCR job start: trx={trx_id}, tenant={tenant_id}, batch={batch_id}, cached_bytes={image_bytes is not None}")

    from services.receipt_item_status import get_skip_reason, sum_receipt_item_subtotals

    supabase = get_supabase()
    bot_token = settings.telegram_bot_token or ""

    ocr_svc = OCRService()
    val_svc = ValidationService()
    notif_svc = NotificationService()

    def _fail(reason: str) -> None:
        """Update status transaksi ke failed dan kirim notif gagal."""
        logger.error(f"OCR job failed [{trx_id}]: {reason}")
        try:
            supabase.table("transactions").update(
                {"status": "failed", "notes": reason}
            ).eq("id", trx_id).execute()
        except Exception as e:
            logger.error(f"Failed to update status: {e}")
        try:
            supabase.table("receipt_ocr_staging").update({
                "status": "failed",
                "anomaly_detail": reason[:500],
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }).eq("source_transaction_id", trx_id).neq("status", "parse_anomaly").execute()
        except Exception as e:
            logger.warning(f"Gagal update status staging [{trx_id}]: {e}")
        if not batch_id:
            try:
                notif_svc._send_failed(telegram_id, bot_token)
            except Exception as e:
                logger.error(f"Failed to send notif: {e}")

    from hashlib import sha256
    from services.receipt_ocr_guard import sanitize_receipt_items

    image_sha256 = sha256(image_bytes if image_bytes is not None else photo_url.encode("utf-8")).hexdigest()
    try:
        claim_resp = supabase.rpc("claim_receipt_ocr_job", {
            "p_source_transaction_id": trx_id,
            "p_tenant_id": tenant_id,
            "p_batch_id": batch_id,
            "p_image_sha256": image_sha256,
        }).execute()
        claim_result = getattr(claim_resp, "data", None)
        if isinstance(claim_result, list):
            claim_result = claim_result[0] if claim_result else False
        if isinstance(claim_result, dict):
            claim_result = next(iter(claim_result.values()), False)
        if not claim_result:
            logger.info(f"OCR job already active or complete; skipping duplicate [{trx_id}]")
            return
    except Exception as e:
        logger.error(f"Gagal mengklaim OCR staging [{trx_id}]: {e}")
        _fail("[OCR_STAGING_ERROR] Gagal mengunci pemrosesan OCR")
        _update_batch_counter(batch_id, [trx_id], tenant_id, telegram_id, bot_token, supabase, success=False, error="OCR staging claim gagal")
        return

    # ─── 1. Jalankan OCR via Gemini (mode copy-buta) ─────────────────────────
    if image_bytes:
        ocr_results: Optional[List[Dict]] = ocr_svc.extract_from_bytes(image_bytes)
    else:
        ocr_results: Optional[List[Dict]] = ocr_svc.extract_from_url(photo_url)

    if ocr_results is None:
        err_info = getattr(ocr_svc, "last_error_info", None) or {}
        err_reason = err_info.get("reason") or "OCR gagal — foto tidak dapat dibaca"
        try:
            supabase.table("receipt_ocr_staging").update({
                "status": "failed",
                "raw_response": {
                    "error": err_reason,
                    "stage": err_info.get("stage") or "unknown",
                    "sanitized_excerpt": err_info.get("sanitized_excerpt") or "",
                },
                "anomaly_detail": err_reason[:500],
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }).eq("source_transaction_id", trx_id).neq("status", "parse_anomaly").execute()
        except Exception as e_stg:
            logger.warning(f"Gagal menyimpan diagnosa gagal OCR staging [{trx_id}]: {e_stg}")
        _fail(err_reason)
        _update_batch_counter(batch_id, [trx_id], tenant_id, telegram_id, bot_token, supabase, success=False, error=err_reason)
        return

    if not isinstance(ocr_results, list):
        ocr_results = [ocr_results]

    if not ocr_results:
        _fail("OCR gagal — tidak ada nota terdeteksi")
        _update_batch_counter(batch_id, [trx_id], tenant_id, telegram_id, bot_token, supabase, success=False, error="OCR gagal")
        return

    raw_item_count = sum(
        len(receipt.get("items") or [])
        for receipt in ocr_results
        if isinstance(receipt, dict) and isinstance(receipt.get("items") or [], list)
    )
    try:
        supabase.table("receipt_ocr_staging").update({
            "raw_response": ocr_results,
            "raw_item_count": raw_item_count,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }).eq("source_transaction_id", trx_id).execute()
    except Exception as e:
        logger.error(f"Gagal menyimpan OCR staging [{trx_id}]: {e}")
        _fail("[OCR_STAGING_ERROR] Hasil OCR mentah gagal disimpan")
        _update_batch_counter(batch_id, [trx_id], tenant_id, telegram_id, bot_token, supabase, success=False, error="OCR staging gagal")
        return

    normalized_results = []
    duplicate_item_count = 0
    parse_anomalies = []
    for receipt_index, receipt in enumerate(ocr_results):
        if not isinstance(receipt, dict):
            parse_anomalies.append(f"receipt_{receipt_index}:not_object")
            continue

        receipt_items = receipt.get("items")
        if not isinstance(receipt_items, list) or not receipt_items:
            parse_anomalies.append(f"receipt_{receipt_index}:items_missing_or_empty")
            continue

        normalized_items, removed_count, anomaly = sanitize_receipt_items(receipt_items)
        duplicate_item_count += removed_count
        if anomaly:
            parse_anomalies.append(f"receipt_{receipt_index}:{anomaly}")
            continue

        normalized_receipt = dict(receipt)
        normalized_receipt["items"] = normalized_items
        normalized_receipt["_ocr_duplicate_rows_removed"] = removed_count
        normalized_results.append(normalized_receipt)

    normalized_item_count = sum(len(receipt["items"]) for receipt in normalized_results)
    if parse_anomalies:
        anomaly_detail = "; ".join(parse_anomalies)[:500]
        try:
            supabase.table("receipt_ocr_staging").update({
                "status": "parse_anomaly",
                "normalized_response": normalized_results,
                "normalized_item_count": normalized_item_count,
                "duplicate_item_count": duplicate_item_count,
                "anomaly_detail": anomaly_detail,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }).eq("source_transaction_id", trx_id).execute()
        except Exception as e:
            logger.error(f"Gagal menandai parse anomaly [{trx_id}]: {e}")
        _fail(f"[PARSE_ANOMALY] {anomaly_detail}")
        _update_batch_counter(batch_id, [trx_id], tenant_id, telegram_id, bot_token, supabase, success=False, error="OCR parse anomaly")
        return

    ocr_results = normalized_results
    try:
        supabase.table("receipt_ocr_staging").update({
            "status": "validated",
            "normalized_response": ocr_results,
            "normalized_item_count": normalized_item_count,
            "duplicate_item_count": duplicate_item_count,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }).eq("source_transaction_id", trx_id).execute()
    except Exception as e:
        logger.error(f"Gagal menandai OCR staging tervalidasi [{trx_id}]: {e}")
        _fail("[OCR_STAGING_ERROR] Hasil OCR tervalidasi gagal disimpan")
        _update_batch_counter(batch_id, [trx_id], tenant_id, telegram_id, bot_token, supabase, success=False, error="OCR staging gagal")
        return

    try:
        stale_children_resp = (
            supabase.table("transactions")
            .select("id")
            .eq("ocr_source_transaction_id", trx_id)
            .gt("ocr_receipt_index", len(ocr_results) - 1)
            .in_("status", ["processing", "pending_confirm", "unmapped_hold", "failed"])
            .execute()
        )
        stale_children = getattr(stale_children_resp, "data", None) or []
        for stale_child in stale_children:
            stale_id = stale_child.get("id")
            if not stale_id:
                continue
            supabase.table("transaction_items").delete().eq("transaction_id", stale_id).execute()
            supabase.table("transactions").delete().eq("id", stale_id).eq("tenant_id", tenant_id).execute()
    except Exception as e:
        logger.warning(f"Gagal membersihkan child nota lama [{trx_id}]: {e}")

    # Ambil user_id dari transaksi asal
    user_id = None
    try:
        orig_resp = supabase.table("transactions").select("user_id").eq("id", trx_id).execute()
        orig_data = getattr(orig_resp, "data", None) or []
        if orig_data:
            user_id = orig_data[0].get("user_id")
    except Exception as e:
        logger.warning(f"Gagal mengambil user_id transaksi asal: {e}")

    processed_trx_ids = []

    for idx, ocr_result in enumerate(ocr_results):
        try:
            supabase.table("receipt_ocr_staging").update({
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }).eq("source_transaction_id", trx_id).execute()
        except Exception as e:
            logger.warning(f"Gagal memperbarui lease OCR staging [{trx_id}]: {e}")

        if idx == 0:
            current_trx_id = trx_id
        else:
            new_trx_data = {
                "tenant_id": tenant_id,
                "user_id": user_id,
                "ocr_source_transaction_id": trx_id,
                "ocr_receipt_index": idx,
                "type": "expense",
                "source": "telegram_photo",
                "status": "processing",
                "photo_url": photo_url,
                "date": date.today().isoformat(),
                "total": "0.00",
                "pph22_amount": "0.00",
                "ppn_amount": "0.00",
                "subtotal": "0.00",
                "discount": "0.00",
            }
            try:
                insert_resp = supabase.table("transactions").upsert(
                    new_trx_data,
                    on_conflict="ocr_source_transaction_id,ocr_receipt_index",
                ).execute()
                insert_data = getattr(insert_resp, "data", None) or []
                if not insert_data:
                    lookup_resp = (
                        supabase.table("transactions")
                        .select("id")
                        .eq("ocr_source_transaction_id", trx_id)
                        .eq("ocr_receipt_index", idx)
                        .single()
                        .execute()
                    )
                    existing_child = getattr(lookup_resp, "data", None) or {}
                    insert_data = [existing_child] if existing_child.get("id") else []
                if not insert_data:
                    logger.error(f"Gagal membuat transaksi tambahan untuk multi-nota ke-{idx}")
                    continue
                current_trx_id = insert_data[0]["id"]
            except Exception as e:
                logger.error(f"Gagal membuat transaksi tambahan untuk multi-nota ke-{idx}: {e}")
                continue

        # ─── 2. Update header transaksi dari hasil OCR ───────────────────────────
        ocr_items = ocr_result.get("items") or []
        raw_item_total = sum_receipt_item_subtotals(ocr_items)
        total_ocr = _to_decimal(ocr_result.get("total"))
        subtotal_ocr = _to_decimal(ocr_result.get("subtotal_nota"))
        if total_ocr <= 0:
            total_ocr = subtotal_ocr
        total_estimated = total_ocr <= 0 and raw_item_total > 0
        if total_estimated:
            total_ocr = raw_item_total
        if subtotal_ocr <= 0:
            subtotal_ocr = raw_item_total if total_estimated else total_ocr
        diskon = _to_decimal(ocr_result.get("diskon", 0))
        receipt_notes = str(ocr_result.get("catatan") or "").strip()
        if total_estimated:
            receipt_notes = "; ".join(filter(None, [receipt_notes, "[TOTAL_ESTIMATED_FROM_ITEMS]"]))

        trx_update = {
            "nama_toko": ocr_result.get("nama_toko"),
            "ref_number": ocr_result.get("no_nota"),
            "date": ocr_result.get("tanggal") or date.today().isoformat(),
            "subtotal": str(subtotal_ocr),
            "ppn_amount": "0.00",
            "pph22_amount": "0.00",
            "discount": str(diskon),
            "total": str(total_ocr),
            "payment_method": ocr_result.get("payment_method"),
            "payment_status": ocr_result.get("payment_status"),
            "ocr_confidence": ocr_result.get("ocr_confidence", 0.0),
            "is_pkp": ocr_result.get("is_pkp", False),
            "status": "processing",
            "notes": receipt_notes or None,
            "ocr_source_transaction_id": trx_id,
            "ocr_receipt_index": idx,
        }
        if ocr_result.get("_ocr_duplicate_rows_removed"):
            duplicate_note = f"[OCR_DUPLICATES_REMOVED:{ocr_result['_ocr_duplicate_rows_removed']}]"
            trx_update["notes"] = "; ".join(filter(None, [receipt_notes, duplicate_note]))

        try:
            supabase.table("transactions").update(trx_update).eq("id", current_trx_id).execute()
        except Exception as e:
            logger.error(f"Update header transaksi gagal untuk {current_trx_id}: {e}")
            if idx == 0:
                _fail(f"Update header transaksi gagal: {e}")
            continue

        # ─── 3. Parsing Kemasan & Alias Resolver ────────────────────────────────
        # Adapt new keys raw_name, raw_qty, raw_price, raw_subtotal
        standardized_items = []
        for it in ocr_items:
            raw_price = it.get("raw_price") if "raw_price" in it else it.get("harga_satuan")
            raw_qty = it.get("raw_qty")
            if raw_qty is None:
                raw_qty = it.get("qty_pasti")
            if raw_qty is None:
                raw_qty = it.get("qty")
            raw_subtotal = it.get("raw_subtotal")
            if raw_subtotal is None:
                raw_subtotal = it.get("subtotal")
            standardized_items.append({
                "nama_item": it.get("raw_name") or it.get("nama_item") or "Unknown",
                "qty": 1.0 if raw_qty is None else raw_qty,
                "satuan": it.get("satuan") or "pcs",
                "harga_satuan": 0.0 if raw_price is None else raw_price,
                "price_is_explicit": raw_price is not None,
                "subtotal": 0.0 if raw_subtotal is None else raw_subtotal,
                "has_ppn": it.get("has_ppn", False),
                "kategori": it.get("kategori"),
                "is_kemasan_pabrik": it.get("is_kemasan_pabrik", False),
                "atribut_kemasan": it.get("atribut_kemasan"),
                "is_cancelled": bool(it.get("is_cancelled", False)),
                "is_zero_amount": bool(it.get("is_zero_amount", False)),
            })

        items_ocr = normalize_ocr_items(standardized_items)
        try:
            staging_normalized_items = [
                {
                    "raw_name": it.get("nama_item"),
                    "qty": it.get("qty"),
                    "satuan": it.get("satuan"),
                    "raw_ocr_unit_price": it.get("raw_ocr_unit_price"),
                    "derived_unit_price": it.get("derived_unit_price"),
                    "price_source": it.get("price_source"),
                    "price_is_explicit": it.get("price_is_explicit"),
                    "subtotal": it.get("subtotal"),
                    "is_cancelled": bool(it.get("is_cancelled", False)),
                    "is_zero_amount": bool(it.get("is_zero_amount", False)),
                }
                for it in items_ocr
            ]
            if idx < len(ocr_results) and isinstance(ocr_results[idx], dict):
                ocr_results[idx]["normalized_price_rows"] = staging_normalized_items
                supabase.table("receipt_ocr_staging").update({
                    "normalized_response": ocr_results,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }).eq("source_transaction_id", trx_id).execute()
        except Exception as e_stg_norm:
            logger.warning(f"Gagal memperbarui normalized price rows ke staging [{trx_id}]: {e_stg_norm}")
        total_sum = Decimal("0")
        products_cache = get_products_cache(tenant_id, supabase)
        aliases_cache = get_aliases_cache(tenant_id, supabase)

        # Kumpulkan flag integritas dari OCR dan normalizer
        ocr_math_mismatches: List[str] = _filter_ai_pleasantries(ocr_result.get("math_mismatches") or [])
        ocr_unclear_items: List[str] = _filter_ai_pleasantries(ocr_result.get("unclear_items") or [])
        normalizer_mismatches: List[str] = []

        has_unmapped = False
        insert_payloads = []

        for item in items_ocr:
            nama_asli: str = item.get("nama_item", "Unknown")
            nama_alias: str = (item.get("nama_canonical") or "").strip() or nama_asli
            qty = _to_float(item.get("qty"), 1.0)
            satuan: str = item.get("satuan", "pcs")
            harga = _to_float(item.get("harga_satuan"), 0.0)
            sub = _to_float(item.get("subtotal"), 0.0)
            has_ppn: bool = bool(item.get("has_ppn", False))

            if item.get("math_mismatch"):
                normalizer_mismatches.append(item["math_mismatch"])
                logger.warning(f"Math mismatch: {item['math_mismatch']}")

            # Parse kemasan dengan Regex
            pkg_val, pkg_unit = parse_packaging(nama_asli, item.get("atribut_kemasan"))
            pkg_val, pkg_unit = resolve_standard_unit_conversion(pkg_val, pkg_unit)

            # Fuzzy Match 60% with products and aliases cache
            res = fuzzy_resolve_product(
                nama_alias,
                tenant_id,
                supabase,
                products_cache=products_cache,
                aliases_cache=aliases_cache,
            )
            product_id = res["product_id"]
            product_name = res["product_name"] or nama_asli
            skip_reason = get_skip_reason({
                "is_cancelled": item.get("is_cancelled", False),
                "is_zero_amount": item.get("is_zero_amount", False),
            })
            is_skipped = skip_reason is not None
            needs_confirm = bool(res["needs_confirmation"]) and not is_skipped

            if needs_confirm:
                has_unmapped = True
            else:
                # Check for unit conversion override in ingredient_unit_weights table (Penyetelan Dapur)
                nut_id = res.get("nutrition_ref_id")
                if not nut_id and product_id:
                    # Fallback lookup in products cache
                    for p in products_cache or []:
                        if p.get("id") == product_id:
                            nut_id = p.get("nutrition_ref_id")
                            break
                
                applied_custom_unit = False
                sat_clean = (satuan or "").strip().lower()

                # Layer 1: Check standard metric units first (kg, g, gr, ons, l, ml, cc, etc.)
                if is_standard_metric(sat_clean):
                    pkg_val, pkg_unit = resolve_standard_unit_conversion(1.0, sat_clean)
                    applied_custom_unit = True

                # Layer 2: Check custom unit weight mappings configured by user
                if not applied_custom_unit and nut_id and satuan:
                    try:
                        # Dapatkan master_ingredient UUID berdasarkan nutrition_ref_id
                        master_res = (
                            supabase.table("master_ingredients")
                            .select("id")
                            .eq("nutrition_ref_id", int(nut_id))
                            .limit(1)
                            .execute()
                        )
                        if master_res.data:
                            ing_id = master_res.data[0]["id"]
                            # Query tabel kustom referensi satuan
                            unit_weight_resp = (
                                supabase.table("ingredient_unit_weights")
                                .select("weight_gram")
                                .eq("ingredient_id", ing_id)
                                .ilike("unit", satuan.strip())
                                .limit(1)
                                .execute()
                            )
                            if unit_weight_resp.data:
                                pkg_val = float(unit_weight_resp.data[0]["weight_gram"])
                                pkg_unit = "gram"
                                applied_custom_unit = True
                    except Exception as e:
                        logger.warning(f"Error resolving unit from ingredient_unit_weights: {e}")

                # Layer 2.5: Fallback to GLOBAL unit weight mappings
                if not applied_custom_unit and satuan:
                    try:
                        global_weight_resp = (
                            supabase.table("ingredient_unit_weights")
                            .select("weight_gram")
                            .eq("ingredient_id", "00000000-0000-0000-0000-000000000000")
                            .ilike("unit", satuan.strip())
                            .limit(1)
                            .execute()
                        )
                        if global_weight_resp.data:
                            pkg_val = float(global_weight_resp.data[0]["weight_gram"])
                            pkg_unit = "gram"
                            applied_custom_unit = True
                    except Exception as e:
                        logger.warning(f"Error resolving global unit weight: {e}")
                
                # Double-Layer Protection: warisi kemasan dari alias jika regex/standard gagal
                if not applied_custom_unit and pkg_val == 1.0 and res["packaging_value"] != 1.0:
                    pkg_val = res["packaging_value"]
                    pkg_unit = res["packaging_unit"]
                    # If this inherited packaging unit is a standard unit, normalize it!
                    pkg_val, pkg_unit = resolve_standard_unit_conversion(pkg_val, pkg_unit)

            item_data = {
                "transaction_id": current_trx_id,
                "tenant_id": tenant_id,
                "product_id": product_id,
                "product_name": product_name,
                "ocr_nama_asli": nama_asli,
                "needs_confirmation": needs_confirm,
                "price_is_explicit": item.get("price_is_explicit"),
                "raw_ocr_unit_price": str(item["raw_ocr_unit_price"]) if item.get("raw_ocr_unit_price") is not None else None,
                "derived_unit_price": str(item["derived_unit_price"]) if item.get("derived_unit_price") is not None else None,
                "price_source": item.get("price_source") or "none",
                "is_cancelled": bool(item.get("is_cancelled", False)),
                "is_skipped": is_skipped,
                "skip_reason": skip_reason,
                "qty": str(qty), # raw_qty
                "unit": satuan,
                "price": str(harga),
                "harga_snapshot": str(harga),
                "has_ppn": has_ppn,
                "subtotal": str(sub),
                "packaging_value": str(pkg_val),
                "packaging_unit": pkg_unit,
            }
            insert_payloads.append(item_data)

        try:
            supabase.table("transaction_items").delete().eq("transaction_id", current_trx_id).execute()
        except Exception as e:
            logger.error(f"Gagal mengganti item lama untuk transaksi {current_trx_id}: {e}")
            if idx == 0:
                _fail(f"Gagal mengganti item transaksi: {e}")
            continue

        # Bulk insert transaction items (huge latency optimization)
        if insert_payloads:
            try:
                supabase.table("transaction_items").insert(insert_payloads).execute()
            except Exception as e:
                logger.warning(f"Bulk insert failed, falling back to individual inserts: {e}")
                for payload in insert_payloads:
                    try:
                        supabase.table("transaction_items").insert(payload).execute()
                    except Exception as e_ind:
                        # Fallback columns
                        if "packaging_value" in str(e_ind) or "packaging_unit" in str(e_ind):
                            payload.pop("packaging_value", None)
                            payload.pop("packaging_unit", None)
                        if "ocr_nama_asli" in str(e_ind) or "needs_confirmation" in str(e_ind):
                            payload.pop("ocr_nama_asli", None)
                            payload.pop("needs_confirmation", None)
                        if any(column in str(e_ind) for column in ("raw_ocr_unit_price", "derived_unit_price", "price_source")):
                            payload.pop("raw_ocr_unit_price", None)
                            payload.pop("derived_unit_price", None)
                            payload.pop("price_source", None)
                        if any(column in str(e_ind) for column in ("price_is_explicit", "is_cancelled", "is_skipped", "skip_reason")):
                            payload.pop("price_is_explicit", None)
                            payload.pop("is_cancelled", None)
                            payload.pop("is_skipped", None)
                            payload.pop("skip_reason", None)
                        try:
                            supabase.table("transaction_items").insert(payload).execute()
                        except Exception as e_ind2:
                            logger.warning(f"Fallback item insert gagal '{payload.get('ocr_nama_asli')}': {e_ind2}")

        # ─── 3b. Simpan flag integritas ke transaction notes ──────────────────
        all_flags: List[str] = []
        if ocr_math_mismatches:
            all_flags.extend([f"[OCR] {m}" for m in ocr_math_mismatches])
        if normalizer_mismatches:
            all_flags.extend([f"[MATH] {m}" for m in normalizer_mismatches])
        if ocr_unclear_items:
            all_flags.extend([f"[UNCLEAR] {u}" for u in ocr_unclear_items])

        if all_flags:
            try:
                flag_text = "; ".join(filter(None, [receipt_notes, "; ".join(all_flags[:20])]))
                supabase.table("transactions").update({
                    "notes": flag_text,
                }).eq("id", current_trx_id).execute()
            except Exception as e:
                logger.warning(f"Gagal menyimpan integrity flags: {e}")

        # ─── 4. Validasi nota ─────────────────────────────────────────────────────
        try:
            val_svc.validate(current_trx_id, tenant_id, supabase)
        except Exception as e:
            logger.warning(f"Validasi gagal (non-fatal) untuk {current_trx_id}: {e}")

        # ─── 5. Update status ke pending_confirm / unmapped_hold ──────────────────
        try:
            status_target = "unmapped_hold" if has_unmapped else "pending_confirm"
            supabase.table("transactions").update({"status": status_target}).eq(
                "id", current_trx_id
            ).execute()
            processed_trx_ids.append(current_trx_id)
        except Exception as e:
            logger.error(f"Status update gagal untuk {current_trx_id}: {e}")
            if idx == 0:
                _fail(f"Status update gagal: {e}")

    if not processed_trx_ids:
        _fail("Semua transaksi dalam foto gagal diproses")
        _update_batch_counter(batch_id, [trx_id], tenant_id, telegram_id, bot_token, supabase, success=False, error="Pemrosesan gagal")
        return

    try:
        supabase.table("receipt_ocr_staging").update({
            "status": "processed",
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }).eq("source_transaction_id", trx_id).execute()
    except Exception as e:
        logger.warning(f"Gagal menandai OCR staging selesai [{trx_id}]: {e}")

    # ─── 6. Notif/Update batch ────────────────────────────────────────────────
    if not batch_id:
        for tid in processed_trx_ids:
            try:
                notif_svc.send_ocr_result(
                    trx_id=tid,
                    telegram_id=telegram_id,
                    bot_token=bot_token,
                    supabase=supabase,
                )
            except Exception as e:
                logger.error(f"Gagal mengirim notif untuk {tid}: {e}")
    else:
        _update_batch_counter(
            batch_id=batch_id,
            trx_ids=processed_trx_ids,
            tenant_id=tenant_id,
            telegram_id=telegram_id,
            bot_token=bot_token,
            supabase=supabase,
            success=True
        )

    logger.info(f"OCR job selesai: processed_trx_ids={processed_trx_ids}")


def get_products_cache(tenant_id: str, supabase) -> list:
    try:
        resp = (
            supabase.table("products")
            .select("id, name, category, unit, nutrition_ref_id")
            .eq("tenant_id", tenant_id)
            .eq("is_active", True)
            .limit(200)
            .execute()
        )
        return getattr(resp, "data", None) or []
    except Exception:
        return []


def get_aliases_cache(tenant_id: str, supabase) -> list:
    try:
        resp = (
            supabase.table("product_aliases")
            .select("product_id, alias_name, packaging_value, packaging_unit, products!product_id(name, nutrition_ref_id)")
            .eq("tenant_id", tenant_id)
            .execute()
        )
        return getattr(resp, "data", None) or []
    except Exception:
        return []


# ─── Helper: update batch counter ────────────────────────────────────────────

def _update_batch_counter(
    batch_id: Optional[str],
    trx_ids: List[str],
    tenant_id: str,
    telegram_id: int,
    bot_token: str,
    supabase,
    success: bool = True,
    error: Optional[str] = None,
) -> None:
    """Update photo_batches counter secara atomik via RPC dan kirim notif jika batch complete."""
    if not batch_id:
        return

    try:
        # Panggil RPC increment_batch_counter untuk update atomic & merge notes
        res = supabase.rpc("increment_batch_counter", {
            "p_batch_id": batch_id,
            "p_tenant_id": tenant_id,
            "p_trx_ids": json.dumps(trx_ids),
        }).execute()
        
        batch_info = getattr(res, "data", None)
        if not batch_info:
            logger.warning(f"Batch {batch_id} tidak ditemukan atau gagal di-update oleh RPC.")
            return

        total = batch_info.get("total_photos", 1)
        processed_photos = batch_info.get("processed_photos", 0)
        is_complete = batch_info.get("is_complete", False)
        notes_raw = batch_info.get("notes") or "[]"
        
        try:
            trx_ids_batch = json.loads(notes_raw) if isinstance(notes_raw, str) else (notes_raw or [])
        except Exception:
            trx_ids_batch = []
            
        if not isinstance(trx_ids_batch, list):
            trx_ids_batch = []

        if is_complete:
            # Panggil _send_batch_complete. Perhitungan sukses & gagal akan dikalkulasi aktual dari status transaksi di DB
            _send_batch_complete(
                batch_id=batch_id,
                telegram_id=telegram_id,
                bot_token=bot_token,
                supabase=supabase,
                tenant_id=tenant_id,
                total=total,
                processed=processed_photos,
                failed=max(0, total - processed_photos),
                trx_ids=trx_ids_batch,
            )

    except Exception as e:
        logger.error(f"Update batch counter gagal via RPC [{batch_id}]: {e}")


# ─── Helper: kirim notif batch complete ke Telegram ──────────────────────────

def _fmt_rp_worker(amount) -> str:
    try:
        v = int(Decimal(str(amount or 0)))
        return f"Rp {v:,}".replace(",", ".")
    except Exception:
        return f"Rp {amount}"


def _esc_worker(text: str) -> str:
    """Escape HTML chars."""
    if not isinstance(text, str):
        text = str(text)
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _display_qty_for_notif(qty_raw: float, unit: str) -> str:
    """Format qty mentah dari DB untuk tampilan Telegram.

    DB sudah menyimpan raw_qty (misal 20 kg), JANGAN konversi unit.
    Hanya format angka agar rapi.
    """
    try:
        val = float(qty_raw)
        if val == int(val):
            return f"{int(val)}"
        return f"{val:.2f}".rstrip("0").rstrip(".")
    except Exception:
        return str(qty_raw)


def _send_batch_complete(
    batch_id: str,
    telegram_id: int,
    bot_token: str,
    supabase,
    tenant_id: str,
    total: int,
    processed: int,
    failed: int,
    trx_ids: list,
) -> None:
    """Kirim ringkasan batch ke Telegram user via HTTP langsung."""
    import httpx
    from core.config import settings as app_settings

    trx_list: List[dict] = []
    if trx_ids:
        trx_resp = (
            supabase.table("transactions")
            .select("id, nama_toko, total, status, notes")
            .in_("id", trx_ids)
            .eq("tenant_id", tenant_id)
            .execute()
        )
        trx_list = getattr(trx_resp, "data", None) or []

    from collections import defaultdict
    from services.receipt_item_status import count_unmapped_items, is_mapping_required

    items_by_trx = defaultdict(list)
    if trx_ids:
        try:
            items_resp = (
                supabase.table("transaction_items")
                .select("transaction_id, product_name, ocr_nama_asli, qty, unit, price, raw_ocr_unit_price, derived_unit_price, price_source, price_is_explicit, subtotal, needs_confirmation, is_skipped, skip_reason")
                .in_("transaction_id", trx_ids)
                .execute()
            )
        except Exception:
            items_resp = (
                supabase.table("transaction_items")
                .select("transaction_id, product_name, ocr_nama_asli, qty, unit, price, price_is_explicit, subtotal, needs_confirmation, is_skipped, skip_reason")
                .in_("transaction_id", trx_ids)
                .execute()
            )
        for item in (getattr(items_resp, "data", None) or []):
            items_by_trx[item["transaction_id"]].append(item)

    actual_failed = sum(1 for t in trx_list if t.get("status") == "failed")
    actual_unmapped = sum(
        1 for t in trx_list
        if any(is_mapping_required(item) for item in items_by_trx.get(t.get("id"), []))
    )
    actual_unmapped_count = count_unmapped_items(
        item for items in items_by_trx.values() for item in items
    )
    actual_ok = sum(1 for t in trx_list if t.get("status") == "pending_confirm")
    actual_processed = max(0, total - actual_failed)

    # ─── Buat pesan ───────────────────────────────────────────────────
    lines = []
    inline_keyboard = []

    if actual_failed == 0 and actual_unmapped_count == 0:
        lines.append(f"✅ <b>{total} nota selesai diproses!</b>\n")
        lines.append("Semua data berhasil diekstrak dan siap dikonfirmasi.")
    elif actual_unmapped_count > 0:
        lines.append(f"⚠️ <b>{actual_unmapped_count} bahan belum dikenali di {actual_unmapped} nota.</b>\n")
        if actual_ok > 0:
            lines.append(f"✅ {actual_ok} nota lain siap dikonfirmasi.")
        if actual_failed > 0:
            lines.append(f"❌ {actual_failed} nota gagal dibaca.")
        lines.append("")
        lines.append("Harap petakan bahan di <b>Web Dashboard → Dapur → Pemetaan Bahan</b>")
        lines.append("lalu klik tombol [🔄 Cek & Lanjutkan] di bawah.")
    elif actual_processed > 0:
        lines.append(f"⚠️ <b>{actual_processed} berhasil, {actual_failed} gagal.</b>\n")
    else:
        lines.append(f"❌ <b>Semua {total} nota gagal dibaca.</b>\n")
        lines.append("Kemungkinan foto buram atau terpotong.")

    ok_trx = [t for t in trx_list if t.get("status") != "failed"]
    rendered_item_count = 0
    omitted_items = 0
    for idx, trx in enumerate(ok_trx, 1):
        tid = trx.get("id")
        toko = _esc_worker(trx.get("nama_toko") or "Toko")
        total_label = _fmt_rp_worker(trx.get("total", 0))
        if "[TOTAL_ESTIMATED_FROM_ITEMS]" in (trx.get("notes") or ""):
            total_label = f"Perkiraan (subtotal item): {total_label}"
        tot = _esc_worker(total_label)
        trx_status = trx.get("status", "")
        has_unmapped = any(is_mapping_required(item) for item in items_by_trx.get(tid, []))
        status_icon = "⚠️" if has_unmapped else "✅"
        lines.append("")
        lines.append(f"{idx}. {status_icon} <b>{toko}</b> — {tot}")
        if not tid:
            continue
        seen_render_keys = set()
        unique_items = []
        for it in items_by_trx.get(tid, []):
            render_key = (
                str(it.get("ocr_nama_asli") or it.get("product_name") or "").strip().casefold(),
                str(it.get("qty") or ""),
                str(it.get("unit") or "pcs").strip().casefold(),
                str(it.get("price") or ""),
                str(it.get("subtotal") or ""),
                bool(it.get("is_skipped")),
            )
            if render_key not in seen_render_keys:
                seen_render_keys.add(render_key)
                unique_items.append(it)

        seen_render_keys = set()
        unique_items = []
        for it in items_by_trx.get(tid, []):
            render_key = (
                str(it.get("ocr_nama_asli") or it.get("product_name") or "").strip().casefold(),
                str(it.get("qty") or ""),
                str(it.get("unit") or "pcs").strip().casefold(),
                str(it.get("raw_ocr_unit_price") if it.get("raw_ocr_unit_price") is not None else it.get("price") or ""),
                str(it.get("subtotal") or ""),
                bool(it.get("is_skipped")),
            )
            if render_key not in seen_render_keys:
                seen_render_keys.add(render_key)
                unique_items.append(it)

        detail_lines = []
        for it in unique_items:
        for it in unique_items:
            nama = _esc_worker(it.get("ocr_nama_asli") or it.get("product_name", "?"))
            qty_val = float(it.get("qty", 0))
            q = _display_qty_for_notif(qty_val, it.get("unit", "pcs"))
            sat = _esc_worker(it.get("unit", "pcs"))
            price_source = it.get("price_source")
            raw_ocr_val = it.get("raw_ocr_unit_price")
            derived_raw_val = it.get("derived_unit_price")
            price_val = float(raw_ocr_val if raw_ocr_val is not None else (it.get("price") or 0))
            derived_val = float(derived_raw_val if derived_raw_val is not None else (it.get("price") or 0))
            sub_val = float(it.get("subtotal", 0))
            harga = _esc_worker(_fmt_rp_worker(price_val))
            derived_harga = _esc_worker(_fmt_rp_worker(derived_val))
            sub = _esc_worker(_fmt_rp_worker(sub_val))
            is_explicit_row = (
                price_source in ("ocr_explicit", "user_override")
                if price_source
                else (it.get("price_is_explicit") is True)
            )
            if it.get("is_skipped"):
                reason = "dibatalkan" if it.get("skip_reason") == "cancelled" else "nilai Rp 0/tidak terbaca"
                detail_lines.append(f"   Dilewati ({reason}): {q} {sat} · {nama}")
            elif not is_explicit_row:
                mark = " ❓" if is_mapping_required(it) else ""
                if derived_val > 0 and sub_val > 0:
                    detail_lines.append(f"   {q} {sat} · {nama} — {sub} (hitung {derived_harga}/{sat}){mark}")
                else:
                    detail_lines.append(f"   {q} {sat} · {nama} — {sub}{mark}")
            elif qty_val == 1.0 and sat in ("pcs", "bks", "karung") and price_val == sub_val and sub_val >= 100000:
                mark = " ❓" if is_mapping_required(it) else ""
                detail_lines.append(f"   {nama}: {sub} (borongan){mark}")
            else:
                mark = " ❓" if is_mapping_required(it) else ""
                detail_lines.append(f"   {nama}: {q} {sat} x {harga} = {sub}{mark}")

        available_slots = max(0, 20 - rendered_item_count)
        visible_lines = detail_lines[:available_slots]
        lines.extend(visible_lines)
        rendered_item_count += len(visible_lines)
        omitted_items += len(detail_lines) - len(visible_lines)
        available_slots = max(0, 20 - rendered_item_count)
        visible_lines = detail_lines[:available_slots]
        lines.extend(visible_lines)
        rendered_item_count += len(visible_lines)
        omitted_items += len(detail_lines) - len(visible_lines)

        # Tampilkan peringatan integritas jika ada
        trx_notes = trx.get("notes") or ""
        if trx_notes and ("[MATH]" in trx_notes or "[UNCLEAR]" in trx_notes or "[OCR]" in trx_notes):
            flag_parts = [
                part.strip()
                for part in trx_notes.split(";")
                if any(tag in part for tag in ("[MATH]", "[UNCLEAR]", "[OCR]"))
            ]
            flag_detail = _esc_worker("; ".join(flag_parts)[:220])
            lines.append(f"   ⚠️ <i>Peringatan: {flag_detail or 'ada ketidakcocokan hitung/tulisan tidak jelas'}</i>")
            flag_parts = [
                part.strip()
                for part in trx_notes.split(";")
                if any(tag in part for tag in ("[MATH]", "[UNCLEAR]", "[OCR]"))
            ]
            flag_detail = _esc_worker("; ".join(flag_parts)[:220])
            lines.append(f"   ⚠️ <i>Peringatan: {flag_detail or 'ada ketidakcocokan hitung/tulisan tidak jelas'}</i>")

    if omitted_items > 0:
        lines.append(f"… {omitted_items} item lainnya tidak ditampilkan.")

    # ─── Tombol berdasarkan status ────────────────────────────────────
    if actual_unmapped_count > 0:
        web_url = getattr(settings, 'web_url', 'http://localhost:3000') or 'http://localhost:3000'
        mapping_url = f"{web_url}/penyetelan-dapur?tab=mapping"
        inline_keyboard.append([{
            "text": "🌐 Buka Web Pemetaan Bahan",
            "url": mapping_url,
        }])
        inline_keyboard.append([{
            "text": "🔄 Cek & Lanjutkan",
            "callback_data": f"cek_lanjutkan_{batch_id}",
        }])

    if actual_ok > 0:
        inline_keyboard.append([
            {"text": f"✅ Konfirmasi Semua ({actual_ok})",
             "callback_data": f"konfirmasi_semua_{batch_id}"},
            {"text": "❌ Batal Semua",
             "callback_data": f"batal_semua_{batch_id}"},
        ])

    if actual_failed > 0:
        inline_keyboard.append([{
            "text": "🔄 Kirim Ulang Foto yang Gagal",
            "callback_data": f"kirim_ulang_{batch_id}",
        }])

    text = "\n".join(lines)
    if len(text) > 4000:
        text = "\n".join(lines[:10] + ["<i>Rincian dipotong. Buka dashboard untuk detail.</i>"])

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {
        "chat_id": telegram_id,
        "text": text,
        "parse_mode": "HTML",
        "reply_markup": {"inline_keyboard": inline_keyboard} if inline_keyboard else None,
    }
    if payload["reply_markup"] is None:
        del payload["reply_markup"]

    try:
        with httpx.Client(timeout=15) as client:
            from services.telegram_message import send_telegram_message
            send_telegram_message(client, url, payload)
    except Exception as e:
        logger.error(f"Batch complete notif gagal: {e}")



# ─── Helper untuk FastAPI BackgroundTasks ─────────────────────────────────────

def run_ocr_in_background(
    trx_id: str,
    photo_url: str,
    tenant_id: str,
    telegram_id: int,
    batch_id: Optional[str] = None,
    image_bytes: Optional[bytes] = None,
) -> None:
    """
    Entry-point untuk FastAPI BackgroundTasks.
    Dipanggil di thread pool (non-blocking terhadap request).
    """
    try:
        process_ocr_job(
            trx_id=trx_id,
            photo_url=photo_url,
            tenant_id=tenant_id,
            telegram_id=telegram_id,
            batch_id=batch_id,
            image_bytes=image_bytes,
        )
    except Exception as e:
        logger.error(f"Background OCR error [{trx_id}]: {e}")
