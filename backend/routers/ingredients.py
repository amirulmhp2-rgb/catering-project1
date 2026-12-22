from fastapi import APIRouter, Depends, HTTPException, status, Query
from typing import Any, Dict, Optional, List
from core.database import get_supabase
from models.user import UserInDB
from core.dependencies import get_current_user, require_role

router = APIRouter(prefix="/ingredients", tags=["ingredients"])

# ─── NUTRITION REF (DATABASE NUTRISI) ENDPOINTS ───────────────────────────────

@router.get("/master", response_model=Any, dependencies=[Depends(get_current_user)])
def get_master_ingredients(
    search: Optional[str] = Query(None, description="Cari berdasarkan nama atau kategori"),
    kategori: Optional[str] = Query(None, description="Filter berdasarkan kategori"),
    limit: int = Query(100, ge=1, le=1000, description="Jumlah baris per halaman"),
    offset: int = Query(0, ge=0, description="Offset untuk pagination"),
    supabase = Depends(get_supabase)
):
    """Fetch master nutrition data with pagination and optional search/filter."""
    try:
        query = supabase.table("nutrition_ref")

        if search:
            search_text = search.strip().lower()
            query = query.ilike("name", f"%{search_text}%")

        if kategori and kategori.strip().lower() != "semua":
            query = query.eq("kategori", kategori.strip().lower())

        response = query.select("*", count="exact").order("name", desc=False).range(offset, offset + limit - 1).execute()
        total = getattr(response, "count", None)
        if total is None:
            total = len(response.data or [])

        return {
            "data": response.data or [],
            "count": total,
        }
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Gagal mengambil data nutrition_ref: {str(e)}"
        )


@router.post("/master", response_model=Any, dependencies=[Depends(require_role(["owner", "admin", "gizi"]))])
def create_master_ingredient(
    payload: Dict[str, Any],
    supabase = Depends(get_supabase)
):
    """
    Create a new standard nutrition reference in nutrition_ref.
    
    Supports both simple and complete TKPI data:
    - Simple: name, calories, proteins, fat, carbohydrate, fiber, kategori
    - Complete: + sodium, potassium, data_source, custom_nutrients (JSONB)
    """
    try:
        data = {
            "name": payload.get("name", "").strip(),
            "calories": float(payload.get("calories") or 0.0),
            "proteins": float(payload.get("proteins") or 0.0),
            "fat": float(payload.get("fat") or 0.0),
            "carbohydrate": float(payload.get("carbohydrate") or 0.0),
            "fiber": float(payload.get("fiber") or 0.0),
            "kategori": payload.get("kategori", "lainnya").strip().lower()
        }
        
        # Optional: Additional nutrients (TKPI fields)
        if "sodium" in payload:
            data["sodium"] = float(payload.get("sodium") or 0.0)
        if "potassium" in payload:
            data["potassium"] = float(payload.get("potassium") or 0.0)
        
        # Optional: Data source tracking
        if "data_source" in payload:
            data["data_source"] = payload.get("data_source", "MANUAL").strip()
        
        # Optional: Micronutrients & metadata (JSONB)
        if "custom_nutrients" in payload:
            data["custom_nutrients"] = payload.get("custom_nutrients")
        
        if not data["name"]:
            raise HTTPException(status_code=422, detail="Nama bahan wajib diisi")
            
        res = supabase.table("nutrition_ref").insert(data).execute()
        return res.data[0] if res.data else {}
    except HTTPException:
        raise
    except Exception as e:
        error_msg = str(e)
        # Check if it's a UNIQUE constraint violation
        if "unique" in error_msg.lower():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Bahan dengan nama '{payload.get('name')}' sudah ada. Gunakan PUT untuk update."
            )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Gagal membuat data gizi standard: {str(e)}"
        )


@router.put("/master/{id}", response_model=Any, dependencies=[Depends(require_role(["owner", "admin", "gizi"]))])
def update_master_ingredient(
    id: str,
    payload: Dict[str, Any],
    supabase = Depends(get_supabase)
):
    """
    Update an existing standard nutrition reference.
    
    Supports updating:
    - Makronutrien: calories, proteins, fat, carbohydrate, fiber
    - Makronutrien tambahan: sodium, potassium
    - Metadata: kategori, data_source
    - Mikronutrien: custom_nutrients (JSONB)
    """
    try:
        data = {}
        if "name" in payload:
            data["name"] = payload["name"].strip()
            if not data["name"]:
                raise HTTPException(status_code=422, detail="Nama bahan tidak boleh kosong")
        if "calories" in payload: data["calories"] = float(payload["calories"] or 0.0)
        if "proteins" in payload: data["proteins"] = float(payload["proteins"] or 0.0)
        if "fat" in payload: data["fat"] = float(payload["fat"] or 0.0)
        if "carbohydrate" in payload: data["carbohydrate"] = float(payload["carbohydrate"] or 0.0)
        if "fiber" in payload: data["fiber"] = float(payload["fiber"] or 0.0)
        if "sodium" in payload: data["sodium"] = float(payload.get("sodium") or 0.0)
        if "potassium" in payload: data["potassium"] = float(payload.get("potassium") or 0.0)
        if "kategori" in payload: data["kategori"] = payload["kategori"].strip().lower()
        if "data_source" in payload: data["data_source"] = payload["data_source"].strip()
        if "custom_nutrients" in payload: data["custom_nutrients"] = payload["custom_nutrients"]

        res = supabase.table("nutrition_ref").update(data).eq("id", id).execute()
        return res.data[0] if res.data else {}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Gagal memperbarui data gizi: {str(e)}"
        )


@router.delete("/master/{id}", response_model=Any, dependencies=[Depends(require_role(["owner", "admin", "gizi"]))])
def delete_master_ingredient(
    id: str,
    supabase = Depends(get_supabase)
):
    """Delete a standard nutrition reference."""
    try:
        res = supabase.table("nutrition_ref").delete().eq("id", id).execute()
        return {"success": True, "message": "Berhasil menghapus bahan gizi referensi."}
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Gagal menghapus data gizi: {str(e)}"
        )


# ─── INGREDIENT MAPPINGS ENDPOINTS ───────────────────────────────────────────

@router.get("/mappings", response_model=Any, dependencies=[Depends(get_current_user)])
def get_ingredient_mappings(
    supabase = Depends(get_supabase)
):
    """Fetch product-to-nutrition mappings (products that have nutrition_ref_id set)."""
    try:
        res = (
            supabase.table("products")
            .select("id, name, slug, nutrition_ref_id, base_unit, conversion_factor")
            .not_.is_("nutrition_ref_id", "null")
            .execute()
        )
        return res.data or []
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Gagal mengambil data mappings: {str(e)}"
        )


@router.get("/master-ingredients", response_model=Any, dependencies=[Depends(get_current_user)])
def get_master_ingredients_list(
    supabase = Depends(get_supabase)
):
    """Fetch all master ingredients from master_ingredients table."""
    try:
        res = supabase.table("master_ingredients").select("id, common_name").order("common_name", desc=False).execute()
        return res.data or []
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Gagal mengambil data master_ingredients: {str(e)}"
        )


@router.get("/ingredient-mappings", response_model=Any, dependencies=[Depends(get_current_user)])
def get_ai_ingredient_mappings(
    supabase = Depends(get_supabase)
):
    """Fetch AI-generated ingredient mapping results."""
    try:
        res = (
            supabase.table("ingredient_mapping")
            .select("id, nutrition_ref_id, nama_tkpi, nama_bersih, kondisi, kategori_induk, keyword_nota, konversi_satuan, source")
            .order("id", desc=False)
            .execute()
        )
        return res.data or []
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Gagal mengambil data ingredient_mapping: {str(e)}"
        )


# ─── REFERENSI SATUAN (INGREDIENT UNIT WEIGHTS) ENDPOINTS ──────────────────────

@router.get("/unit-weights", response_model=Any, dependencies=[Depends(get_current_user)])
def get_unit_weights(
    supabase = Depends(get_supabase)
):
    """Fetch all unit weights mappings with master_ingredients names."""
    try:
        res = supabase.table("ingredient_unit_weights").select("*, master_ingredients(common_name)").execute()
        return res.data or []
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Gagal mengambil data referensi satuan: {str(e)}"
        )


@router.post("/unit-weights", response_model=Any, dependencies=[Depends(require_role(["owner", "admin", "gizi"]))])
def create_unit_weight(
    payload: Dict[str, Any],
    supabase = Depends(get_supabase)
):
    """Create a new unit-to-gram weight conversion for a master ingredient."""
    try:
        ingredient_id = payload.get("ingredient_id")
        unit = payload.get("unit", "").strip().lower()
        weight_gram = float(payload.get("weight_gram") or 0.0)

        if not ingredient_id or not unit or weight_gram <= 0:
            raise HTTPException(status_code=422, detail="Data input tidak valid. Pastikan berat > 0.")

        data = {
            "ingredient_id": ingredient_id,
            "unit": unit,
            "weight_gram": weight_gram
        }

        # Use upsert to handle potential conflict on unique constraint
        res = supabase.table("ingredient_unit_weights").upsert(data, on_conflict="ingredient_id, unit").execute()
        return res.data[0] if res.data else {}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Gagal menyimpan referensi satuan: {str(e)}"
        )


@router.put("/unit-weights/{id}", response_model=Any, dependencies=[Depends(require_role(["owner", "admin", "gizi"]))])
def update_unit_weight(
    id: str,
    payload: Dict[str, Any],
    supabase = Depends(get_supabase)
):
    """Update a unit-to-gram weight conversion."""
    try:
        data = {}
        if "unit" in payload:
            data["unit"] = payload["unit"].strip().lower()
            if not data["unit"]:
                raise HTTPException(status_code=422, detail="Nama satuan tidak boleh kosong")
        if "weight_gram" in payload:
            data["weight_gram"] = float(payload["weight_gram"] or 0.0)
            if data["weight_gram"] <= 0:
                raise HTTPException(status_code=422, detail="Berat dalam gram harus > 0")

        res = supabase.table("ingredient_unit_weights").update(data).eq("id", id).execute()
        return res.data[0] if res.data else {}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Gagal memperbarui referensi satuan: {str(e)}"
        )


@router.delete("/unit-weights/{id}", response_model=Any, dependencies=[Depends(require_role(["owner", "admin", "gizi"]))])
def delete_unit_weight(
    id: str,
    supabase = Depends(get_supabase)
):
    """Delete a unit weight mapping."""
    try:
        res = supabase.table("ingredient_unit_weights").delete().eq("id", id).execute()
        return {"success": True, "message": "Berhasil menghapus referensi satuan."}
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Gagal menghapus referensi satuan: {str(e)}"
        )


# ─── PRODUCT ALIASES (MAPPING ALIAS BAHAN) ENDPOINTS ─────────────────────────

@router.get("/aliases", response_model=Any, dependencies=[Depends(get_current_user)])
def get_product_aliases(
    current_user: UserInDB = Depends(get_current_user),
    supabase = Depends(get_supabase)
):
    """Fetch all product aliases for the current tenant, joined with product name."""
    try:
        res = (
            supabase.table("product_aliases")
            .select("*, products(name)")
            .eq("tenant_id", current_user.tenant_id)
            .order("alias_name", desc=False)
            .execute()
        )
        return res.data or []
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Gagal mengambil data mapping alias: {str(e)}"
        )


@router.post("/aliases", response_model=Any, dependencies=[Depends(require_role(["owner", "admin", "akuntan", "gizi"]))])
def create_product_alias(
    payload: Dict[str, Any],
    current_user: UserInDB = Depends(get_current_user),
    supabase = Depends(get_supabase)
):
    """Create or upsert a product alias mapping manually."""
    try:
        product_id = payload.get("product_id")
        alias_name = payload.get("alias_name", "").strip()
        pkg_value = float(payload.get("packaging_value") or 1.0)
        pkg_unit = payload.get("packaging_unit", "pcs").strip().lower()

        if not product_id or not alias_name:
            raise HTTPException(status_code=422, detail="Produk dan Nama Alias wajib diisi")

        data = {
            "tenant_id": current_user.tenant_id,
            "product_id": product_id,
            "alias_name": alias_name,
            "packaging_value": pkg_value,
            "packaging_unit": pkg_unit,
            "source": "manual",
            "confidence": 1.0
        }

        # Check for existing alias to update or insert (upsert)
        existing = (
            supabase.table("product_aliases")
            .select("id")
            .eq("tenant_id", current_user.tenant_id)
            .ilike("alias_name", alias_name)
            .limit(1)
            .execute()
        )
        existing_data = getattr(existing, "data", None) or []

        if existing_data:
            res = supabase.table("product_aliases").update(data).eq("id", existing_data[0]["id"]).execute()
        else:
            res = supabase.table("product_aliases").insert(data).execute()

        return res.data[0] if res.data else {}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Gagal menyimpan mapping alias: {str(e)}"
        )


@router.put("/aliases/{id}", response_model=Any, dependencies=[Depends(require_role(["owner", "admin", "akuntan", "gizi"]))])
def update_product_alias(
    id: str,
    payload: Dict[str, Any],
    current_user: UserInDB = Depends(get_current_user),
    supabase = Depends(get_supabase)
):
    """Update an existing product alias mapping."""
    try:
        # Verify ownership
        existing = (
            supabase.table("product_aliases")
            .select("tenant_id")
            .eq("id", id)
            .single()
            .execute()
        )
        existing_data = getattr(existing, "data", None)
        if not existing_data or existing_data.get("tenant_id") != current_user.tenant_id:
            raise HTTPException(status_code=404, detail="Mapping alias tidak ditemukan")

        data = {}
        if "product_id" in payload: data["product_id"] = payload["product_id"]
        if "alias_name" in payload:
            data["alias_name"] = payload["alias_name"].strip()
            if not data["alias_name"]:
                raise HTTPException(status_code=422, detail="Nama alias tidak boleh kosong")
        if "packaging_value" in payload: data["packaging_value"] = float(payload["packaging_value"] or 1.0)
        if "packaging_unit" in payload: data["packaging_unit"] = payload["packaging_unit"].strip().lower()

        res = supabase.table("product_aliases").update(data).eq("id", id).execute()
        return res.data[0] if res.data else {}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Gagal memperbarui mapping alias: {str(e)}"
        )


@router.delete("/aliases/{id}", response_model=Any, dependencies=[Depends(require_role(["owner", "admin", "akuntan", "gizi"]))])
def delete_product_alias(
    id: str,
    current_user: UserInDB = Depends(get_current_user),
    supabase = Depends(get_supabase)
):
    """Delete a product alias mapping."""
    try:
        # Verify ownership
        existing = (
            supabase.table("product_aliases")
            .select("tenant_id")
            .eq("id", id)
            .single()
            .execute()
        )
        existing_data = getattr(existing, "data", None)
        if not existing_data or existing_data.get("tenant_id") != current_user.tenant_id:
            raise HTTPException(status_code=404, detail="Mapping alias tidak ditemukan")

        res = supabase.table("product_aliases").delete().eq("id", id).execute()
        return {"success": True, "message": "Berhasil menghapus mapping alias."}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Gagal menghapus mapping alias: {str(e)}"
        )
