from typing import Optional
from fastapi import Request
from app.database import supabase, supabase_admin


class NotAuthenticatedException(Exception):
    pass


async def get_optional_user(request: Request) -> Optional[dict]:
    access_token = request.cookies.get("access_token")
    if not access_token:
        print(f"[AUTH] {request.url.path}: Không nhận được cookie access_token.")
        return None

    try:
        user_response = supabase.auth.get_user(access_token)
        if not user_response or not user_response.user:
            print("[AUTH] Token không hợp lệ hoặc đã hết hạn.")
            return None

        user = user_response.user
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

        profile = fallback_profile
        try:
            profile_res = (
                supabase_admin.table("profiles")
                .select("*")
                .eq("id", user_id)
                .limit(1)
                .execute()
            )
            if profile_res.data:
                profile = profile_res.data[0]
            else:
                inserted = (
                    supabase_admin.table("profiles")
                    .insert(fallback_profile)
                    .execute()
                )
                if inserted.data:
                    profile = inserted.data[0]
        except Exception as db_exc:
            print(f"[AUTH WARN] Lỗi truy vấn bảng profiles: {db_exc}")

        return {
            "id": user_id,
            "email": user_email,
            "profile": profile,
        }
    except Exception as exc:
        print(f"[AUTH ERROR] Lỗi xác thực phiên đăng nhập: {exc}")
        return None


async def get_current_user(request: Request) -> dict:
    user = await get_optional_user(request)
    if not user:
        raise NotAuthenticatedException()
    return user