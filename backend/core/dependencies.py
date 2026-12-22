import logging
import time
from typing import Callable, Dict, Tuple

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from core.database import get_supabase
from core.security import verify_token
from models.user import UserInDB


bearer_scheme = HTTPBearer(auto_error=False)
logger = logging.getLogger(__name__)

# In-memory user cache to avoid roundtrips to Supabase on every single API request
_USER_CACHE: Dict[str, Tuple[float, dict]] = {}
_USER_CACHE_TTL_SEC = 60.0


def invalidate_user_cache(user_id: str = None):
    """Invalidate cached user data."""
    if user_id:
        _USER_CACHE.pop(user_id, None)
    else:
        _USER_CACHE.clear()


def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
) -> UserInDB:
    """
    Decode JWT, load current user (cached in-memory for 60s), and ensure the user is active.
    """
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
        )

    payload = verify_token(credentials.credentials)
    user_id = payload.get("user_id")
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload",
        )

    # 1. Check in-memory user cache
    now = time.time()
    cached = _USER_CACHE.get(user_id)
    if cached and (now - cached[0]) < _USER_CACHE_TTL_SEC:
        user_data = cached[1]
    else:
        user_data = None
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                supabase = get_supabase()
                response = supabase.table("users").select("*").eq("id", user_id).limit(1).execute()
                rows = getattr(response, "data", None) or []
                user_data = rows[0] if rows else None
                last_exc = None
                break
            except Exception as exc:
                last_exc = exc
                logger.warning(
                    "get_current_user query failed (attempt %d/2, user_id=%s): %r",
                    attempt + 1,
                    user_id,
                    getattr(exc, "_raw_error", exc),
                )
        if last_exc is not None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Gagal memverifikasi sesi ke database, coba lagi.",
            )
        if user_data:
            _USER_CACHE[user_id] = (now, user_data)

    if not user_data:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found",
        )

    if not user_data.get("is_active", True):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User is inactive",
        )

    return UserInDB(**user_data)


def require_role(allowed_roles: list[str]) -> Callable:
    """
    Dependency factory yang mengembalikan dependency checker.
    Checker akan memvalidasi bahwa user memiliki role yang diizinkan.

    Usage:
        @router.post("/", dependencies=[Depends(require_role(["owner", "admin"]))])
        def create_something(...):
            pass
    """

    async def role_checker(current_user: UserInDB = Depends(get_current_user)) -> UserInDB:
        if current_user.role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "success": False,
                    "error": "Akses ditolak",
                },
            )
        return current_user

    return role_checker


def check_transaction_lock(
    transaction_id: str,
    current_user: UserInDB = Depends(get_current_user),
) -> dict:
    """
    Cek apakah transaksi terkunci (is_locked = true).
    Jika terkunci, raise 403 Forbidden.
    Return transaction object jika valid.
    """
    supabase = get_supabase()
    response = (
        supabase.table("transactions")
        .select("*")
        .eq("id", transaction_id)
        .eq("tenant_id", current_user.tenant_id)
        .limit(1)
        .execute()
    )

    rows = getattr(response, "data", None) or []
    transaction_data = rows[0] if rows else None
    if not transaction_data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Transaction not found",
        )

    if transaction_data.get("is_locked", False):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "success": False,
                "error": "Transaksi terkunci, tidak dapat diubah",
            },
        )

    return transaction_data
