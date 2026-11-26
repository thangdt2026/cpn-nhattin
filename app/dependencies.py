import hashlib
import threading
import time
from typing import Any, Dict, Optional, Tuple
from fastapi import Request
from app.cache import get_or_set
from app.database import supabase, supabase_admin


class NotAuthenticatedException(Exception):
    pass


# Khóa luồng & cache ngắn hạn (20s) tránh 2-3 request gọi song song cùng đổi 1 refresh_token
_REFRESH_LOCK = threading.Lock()
_REFRESHED_TOKEN_CACHE: Dict[str, Tuple[float, str, str, dict]] = {}


def _load_or_create_profile(user_id: str, fallback_profile: dict) -> dict:
    """Lấy thông tin profile từ bảng public.profiles (tự tạo nếu chưa có)."""
    try:
        profile_res = (
            supabase_admin.table("profiles")
            .select("*")
            .eq("id", user_id)
            .limit(1)
            .execute()
        )
        if profile_res.data:
            return profile_res.data[0]

        inserted = (
            supabase_admin.table("profiles")
            .insert(fallback_profile)
            .execute()
        )
        if inserted.data:
            return inserted.data[0]
    except Exception as db_exc:
        print(f"[AUTH WARN] Lỗi truy vấn bảng profiles: {db_exc}")
    return fallback_profile


def _build_session_dict(user: Any) -> dict:
    """Xây dựng object session chứa thông tin user & profile (có cache 60s)."""
    user_id = str(user.id)
    user_email = user.email or ""
    meta = user.user_metadata or {}
    default_name = (
        meta.get("full_name")
        or meta.get("name")
        or (user_email.split("@")[0] if user_email else "Chủ Shop")
    )
    fallback_profile = {
        "id": user_id,
        "full_name": str(default_name).strip(),
        "phone": str(meta.get("phone") or "").strip(),
        "role": str(meta.get("role") or "owner"),
        "owner_id": user_id,
    }

    profile = get_or_set(
        key=f"profile:{user_id}",
        ttl_seconds=60,
        loader=lambda: _load_or_create_profile(user_id, fallback_profile),
    )

    return {
        "id": user_id,
        "email": user_email,
        "profile": profile,
    }


def _try_verify_access_token(access_token: str) -> Optional[dict]:
    """Xác thực access_token hiện tại với Supabase Auth."""
    try:
        user_response = supabase.auth.get_user(access_token)
        if user_response and user_response.user:
            return _build_session_dict(user_response.user)
    except Exception:
        pass
    return None


def _refresh_session_safely(refresh_token: str) -> Optional[Tuple[str, str, dict]]:
    """Xoay vòng refresh_token an toàn đa luồng (tránh xung đột khi nhiều API gọi cùng lúc)."""
    rt_hash = hashlib.sha256(refresh_token.encode("utf-8")).hexdigest()[:24]
    now = time.time()

    with _REFRESH_LOCK:
        cached = _REFRESHED_TOKEN_CACHE.get(rt_hash)
        if cached and (now - cached[0]) < 20:
            return cached[1], cached[2], cached[3]

        try:
            refreshed = supabase.auth.refresh_session(refresh_token)
            if not refreshed or not refreshed.session or not refreshed.user:
                return None

            new_access = refreshed.session.access_token
            new_refresh = refreshed.session.refresh_token or refresh_token
            session_dict = _build_session_dict(refreshed.user)

            _REFRESHED_TOKEN_CACHE[rt_hash] = (now, new_access, new_refresh, session_dict)

            # Dọn dẹp các khóa cũ quá 60s để tránh phình RAM
            for k in list(_REFRESHED_TOKEN_CACHE.keys()):
                if (now - _REFRESHED_TOKEN_CACHE[k][0]) > 60:
                    _REFRESHED_TOKEN_CACHE.pop(k, None)

            return new_access, new_refresh, session_dict
        except Exception as exc:
            print(f"[AUTH REFRESH ERROR] Không thể gia hạn phiên: {exc}")
            return None


def get_optional_user(request: Request) -> Optional[dict]:
    access_token = request.cookies.get("access_token")
    refresh_token = request.cookies.get("refresh_token")

    if not access_token and not refresh_token:
        return None

    try:
        # 1. Thử xác thực qua access_token hiện tại (cache 30s trong RAM)
        if access_token:
            token_hash = hashlib.sha256(access_token.encode("utf-8")).hexdigest()[:24]
            session_data = get_or_set(
                key=f"auth_session:{token_hash}",
                ttl_seconds=30,
                loader=lambda: _try_verify_access_token(access_token),
            )
            if session_data:
                return session_data

        # 2. Nếu access_token hết hạn -> Tự động dùng refresh_token gia hạn ngầm
        if refresh_token:
            refreshed = _refresh_session_safely(refresh_token)
            if refreshed:
                new_access, new_refresh, session_dict = refreshed
                # Đánh dấu vào request.state để Middleware tự ghi cookie mới xuống trình duyệt
                request.state.refreshed_tokens = (new_access, new_refresh)
                new_hash = hashlib.sha256(new_access.encode("utf-8")).hexdigest()[:24]
                get_or_set(key=f"auth_session:{new_hash}", ttl_seconds=30, loader=lambda: session_dict)
                return session_dict

        return None
    except Exception as exc:
        print(f"[AUTH ERROR] Lỗi xác thực phiên đăng nhập: {exc}")
        return None


def get_current_user(request: Request) -> dict:
    # Bỏ async/await để FastAPI chạy trong threadpool đa luồng, không chặn Event Loop
    user = get_optional_user(request)
    if not user:
        raise NotAuthenticatedException()
    return user