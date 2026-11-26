import secrets
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app.services.ntl_client import NTL_HOSTS, NTLClient, NTLClientError

router = APIRouter(tags=["Carrier & Master Data"])


class NTLConnectionInput(BaseModel):
    environment: str = "sandbox"  # sandbox | production
    partner_id: str = ""
    username: str
    password_secret: str = ""
    is_active: bool = True


class LocationImportPayload(BaseModel):
    provinces: List[Dict[str, Any]] = []
    wards: List[Dict[str, Any]] = []


def _get_supabase(request: Request):
    return request.app.state.supabase_admin


def _require_owner_id(request: Request) -> str:
    user = getattr(request.state, "user", None)
    if not user:
        raise HTTPException(status_code=401, detail="Vui lòng đăng nhập.")
    profile = user.get("profile") or {}
    return str(profile.get("owner_id") or user["id"])


@router.get("/api/carrier/ntl/config")
async def get_ntl_config(request: Request):
    db = _get_supabase(request)
    owner_id = _require_owner_id(request)

    res = (
        db.table("carrier_connections")
        .select("id, owner_id, carrier_code, environment, base_url, partner_id, username, webhook_callback_url, webhook_auth_token, is_active, updated_at")
        .eq("carrier_code", "NTL")
        .eq("owner_id", owner_id)
        .limit(1)
        .execute()
    )
    if res.data:
        return {"source": "shop", "config": res.data[0]}

    # Fallback cấu hình chung hệ thống nếu Shop chưa dùng tài khoản riêng
    res_global = (
        db.table("carrier_connections")
        .select("id, owner_id, carrier_code, environment, base_url, partner_id, username, webhook_callback_url, webhook_auth_token, is_active, updated_at")
        .eq("carrier_code", "NTL")
        .is_("owner_id", "null")
        .limit(1)
        .execute()
    )
    return {
        "source": "system" if res_global.data else "none",
        "config": res_global.data[0] if res_global.data else None,
    }


@router.post("/api/carrier/ntl/connect")
async def save_ntl_connection(body: NTLConnectionInput, request: Request):
    db = _get_supabase(request)
    owner_id = _require_owner_id(request)

    env = body.environment if body.environment in NTL_HOSTS else "sandbox"
    base_url = NTL_HOSTS[env]
    base_host = str(request.base_url).rstrip("/")
    webhook_url = f"{base_host}/api/webhooks/ntl"

    existing = (
        db.table("carrier_connections")
        .select("id, password_secret, webhook_auth_token")
        .eq("carrier_code", "NTL")
        .eq("owner_id", owner_id)
        .eq("environment", env)
        .limit(1)
        .execute()
    )

    if existing.data:
        row = existing.data[0]
        update_data: Dict[str, Any] = {
            "base_url": base_url,
            "partner_id": body.partner_id.strip(),
            "username": body.username.strip(),
            "is_active": body.is_active,
            "webhook_callback_url": webhook_url,
            # Reset cache token cũ khi đổi thông tin đăng nhập
            "access_token": None,
            "refresh_token": None,
            "token_expires_at": None,
        }
        if body.password_secret.strip():
            update_data["password_secret"] = body.password_secret.strip()
        if not row.get("webhook_auth_token"):
            update_data["webhook_auth_token"] = f"tl_ntl_{secrets.token_urlsafe(24)}"

        db.table("carrier_connections").update(update_data).eq("id", row["id"]).execute()
    else:
        if not body.password_secret.strip():
            raise HTTPException(status_code=400, detail="Vui lòng nhập mật khẩu API Nhất Tín.")
        db.table("carrier_connections").insert(
            {
                "owner_id": owner_id,
                "carrier_code": "NTL",
                "environment": env,
                "base_url": base_url,
                "partner_id": body.partner_id.strip(),
                "username": body.username.strip(),
                "password_secret": body.password_secret.strip(),
                "webhook_callback_url": webhook_url,
                "webhook_auth_token": f"tl_ntl_{secrets.token_urlsafe(24)}",
                "is_active": body.is_active,
            }
        ).execute()

    return {"success": True, "message": "Đã lưu cấu hình kết nối Nhất Tín Logistics."}


@router.post("/api/carrier/ntl/test")
async def test_ntl_connection(request: Request):
    db = _get_supabase(request)
    owner_id = _require_owner_id(request)
    client = NTLClient(db, owner_id=owner_id)
    try:
        info = await client.test_connection()
        return {"success": True, "message": "Kết nối & xác thực JWT Nhất Tín thành công!", "data": info}
    except NTLClientError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)


@router.post("/api/carrier/ntl/webhook-token")
async def rotate_ntl_webhook_token(request: Request):
    db = _get_supabase(request)
    owner_id = _require_owner_id(request)
    new_token = f"tl_ntl_{secrets.token_urlsafe(24)}"
    base_host = str(request.base_url).rstrip("/")
    webhook_url = f"{base_host}/api/webhooks/ntl"

    res = (
        db.table("carrier_connections")
        .update({"webhook_auth_token": new_token, "webhook_callback_url": webhook_url})
        .eq("carrier_code", "NTL")
        .eq("owner_id", owner_id)
        .execute()
    )
    if not res.data:
        raise HTTPException(status_code=400, detail="Vui lòng lưu tài khoản API Nhất Tín trước khi tạo Webhook Token.")
    return {"success": True, "webhook_callback_url": webhook_url, "webhook_auth_token": new_token}


@router.get("/api/carrier/ntl/logs")
async def list_ntl_api_logs(request: Request, limit: int = 20):
    db = _get_supabase(request)
    owner_id = _require_owner_id(request)
    res = (
        db.table("api_call_logs")
        .select("id, bill_code, endpoint, http_status, is_success, error_message, duration_ms, created_at")
        .eq("owner_id", owner_id)
        .order("created_at", desc=True)
        .limit(min(limit, 50))
        .execute()
    )
    return {"data": res.data or []}


# =========================================================================
# API DANH MỤC MASTER DATA & ĐỊA GIỚI HÀNH CHÍNH MỚI
# =========================================================================

@router.get("/api/master-data")
async def get_master_data(request: Request):
    db = _get_supabase(request)
    services = db.table("master_services").select("*").eq("is_active", True).order("service_id").execute().data or []
    payments = db.table("master_payment_methods").select("*").eq("is_active", True).order("payment_method_id").execute().data or []
    cargo_types = db.table("master_cargo_types").select("*").order("cargo_type_id").execute().data or []
    statuses = db.table("master_bill_statuses").select("*").order("sort_order").execute().data or []
    return {
        "services": services,
        "payment_methods": payments,
        "cargo_types": cargo_types,
        "statuses": statuses,
    }


@router.get("/api/locations/provinces")
async def list_provinces(request: Request, q: str = ""):
    db = _get_supabase(request)
    query = db.table("master_provinces").select("province_code, province_name, region_code").eq("is_active", True)
    if q.strip():
        query = query.ilike("province_name", f"%{q.strip()}%")
    res = query.order("province_name").execute()
    return {"data": res.data or []}


@router.get("/api/locations/wards")
async def list_wards(request: Request, province_code: str, q: str = ""):
    db = _get_supabase(request)
    query = (
        db.table("master_wards")
        .select("ward_code, province_code, ward_name, district_name, is_remote")
        .eq("province_code", province_code.strip())
        .eq("is_active", True)
    )
    if q.strip():
        query = query.ilike("ward_name", f"%{q.strip()}%")
    res = query.order("ward_name").execute()
    return {"data": res.data or []}


@router.post("/api/carrier/locations/import")
async def import_locations(body: LocationImportPayload, request: Request):
    """
    Nhập danh mục Tỉnh/Thành & Phường/Xã chuẩn mã mới (từ file JSON Nhất Tín hoặc dữ liệu mẫu)
    """
    db = _get_supabase(request)
    _require_owner_id(request)

    if body.provinces:
        db.table("master_provinces").upsert(body.provinces, on_conflict="province_code").execute()
    if body.wards:
        # Chia lô 500 dòng mỗi lần upsert để tránh quá tải request
        for i in range(0, len(body.wards), 500):
            chunk = body.wards[i : i + 500]
            db.table("master_wards").upsert(chunk, on_conflict="ward_code").execute()

    return {
        "success": True,
        "provinces_count": len(body.provinces),
        "wards_count": len(body.wards),
    }
class ShopProfileSettingsInput(BaseModel):
    full_name: str
    phone: str = ""
    company_name: str = ""
    bank_name: str = ""
    bank_account_number: str = ""
    bank_account_holder: str = ""
    default_order_settings: Dict[str, Any] = {}


@router.get("/api/settings/profile")
async def get_shop_profile_settings(request: Request):
    db = _get_supabase(request)
    user = getattr(request.state, "user", None)
    if not user:
        raise HTTPException(status_code=401, detail="Vui lòng đăng nhập.")

    res = (
        db.table("profiles")
        .select("id, full_name, phone, company_name, role, owner_id, bank_name, bank_account_number, bank_account_holder, default_order_settings")
        .eq("id", user["id"])
        .limit(1)
        .execute()
    )
    profile = res.data[0] if res.data else {}
    return {
        "email": user.get("email", ""),
        "profile": profile,
    }


@router.post("/api/settings/profile")
async def update_shop_profile_settings(body: ShopProfileSettingsInput, request: Request):
    db = _get_supabase(request)
    user = getattr(request.state, "user", None)
    if not user:
        raise HTTPException(status_code=401, detail="Vui lòng đăng nhập.")

    clean_settings = {
        "service_id": int(body.default_order_settings.get("service_id", 90)),
        "payment_method_id": int(body.default_order_settings.get("payment_method_id", 10)),
        "cargo_type_id": int(body.default_order_settings.get("cargo_type_id", 2)),
        "is_return_doc": 1 if int(body.default_order_settings.get("is_return_doc", 0)) == 1 else 0,
        "is_installation": 1 if int(body.default_order_settings.get("is_installation", 0)) == 1 else 0,
        "default_note": str(body.default_order_settings.get("default_note", "")).strip(),
    }

    update_payload = {
        "full_name": body.full_name.strip(),
        "phone": body.phone.strip(),
        "company_name": body.company_name.strip(),
        "bank_name": body.bank_name.strip(),
        "bank_account_number": body.bank_account_number.strip(),
        "bank_account_holder": body.bank_account_holder.strip().upper(),
        "default_order_settings": clean_settings,
    }

    db.table("profiles").update(update_payload).eq("id", user["id"]).execute()
    return {"success": True, "message": "Đã lưu thông tin Shop & cấu hình mặc định."}