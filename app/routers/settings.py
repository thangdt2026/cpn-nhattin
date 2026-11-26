from datetime import datetime, timezone
from typing import Any, Dict, Optional
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from app.cache import invalidate, invalidate_prefix
from app.database import supabase_admin
from app.dependencies import get_current_user
from app.services.nhattin import nhattin_service

router = APIRouter()
templates = Jinja2Templates(directory="templates")


def _is_admin(user: dict) -> bool:
    profile = user.get("profile") or {}
    role = str(profile.get("role") or "owner").lower()
    return role == "admin"


def _resolve_owner_id(user: dict) -> str:
    profile = user.get("profile") or {}
    return str(profile.get("owner_id") or user["id"])


class ProfileSettingsPayload(BaseModel):
    full_name: str = Field(..., min_length=1, max_length=150)
    phone: str = Field(default="", max_length=30)
    company_name: str = Field(default="", max_length=200)
    bank_name: str = Field(default="", max_length=120)
    bank_account_number: str = Field(default="", max_length=60)
    bank_account_holder: str = Field(default="", max_length=150)
    default_order_settings: Dict[str, Any] = Field(default_factory=dict)


class PricingUpdatePayload(BaseModel):
    service_name: str = Field(default="Chuyển phát Tiết kiệm", max_length=120)
    volumetric_divisor: int = Field(default=5000, ge=1000, le=10000)
    base_weight_kg: float = Field(default=10.0, ge=0.5, le=100)
    round_step_kg: float = Field(default=0.5, ge=0.1, le=5)

    noi_tinh_base: float = Field(ge=0)
    noi_mien_1_base: float = Field(ge=0)
    noi_mien_2_base: float = Field(ge=0)
    can_mien_1_base: float = Field(ge=0)
    can_mien_2_base: float = Field(ge=0)
    lien_mien_1_base: float = Field(ge=0)
    lien_mien_2_base: float = Field(ge=0)

    noi_tinh_step: float = Field(ge=0)
    noi_mien_1_step: float = Field(ge=0)
    noi_mien_2_step: float = Field(ge=0)
    can_mien_1_step: float = Field(ge=0)
    can_mien_2_step: float = Field(ge=0)
    lien_mien_1_step: float = Field(ge=0)
    lien_mien_2_step: float = Field(ge=0)

    suburban_surcharge_pct: float = Field(default=10.0, ge=0, le=100)
    cod_free_limit: float = Field(default=10000000, ge=0)
    cod_fee_pct: float = Field(default=0.3, ge=0, le=20)
    insurance_fee_pct: float = Field(default=0.5, ge=0, le=20)
    insurance_min_fee: float = Field(default=5000, ge=0)
    return_doc_fee: float = Field(default=15000, ge=0)
    vat_pct: float = Field(default=0.0, ge=0, le=30)

    # CÁC CỘT CẤU HÌNH BANNER QUẢNG CÁO MỚI
    promo_badge: str = Field(default="Ưu đãi khách mới", max_length=60)
    promo_title: str = Field(default="Đồng giá nội tỉnh chỉ từ 15.000đ", max_length=120)
    promo_desc: str = Field(default="Miễn phí thu hộ COD & hoàn hàng nhanh", max_length=200)
    promo_icon: str = Field(default="lightning", max_length=30)
    promo_is_active: bool = Field(default=True)

@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, user: dict = Depends(get_current_user)):
    pricing = nhattin_service.get_pricing_config()
    return templates.TemplateResponse(
        request=request,
        name="settings.html",
        context={
            "user": user,
            "active_tab": "settings",
            "is_admin": _is_admin(user),
            "pricing": pricing,
        },
    )


@router.get("/admin", response_class=HTMLResponse)
def admin_dashboard_page(request: Request, user: dict = Depends(get_current_user)):
    if not _is_admin(user):
        return RedirectResponse(url="/settings", status_code=302)

    pricing = nhattin_service.get_pricing_config()

    # Thống kê nhanh toàn sàn cho chủ App (loại trừ đơn nháp & đơn đã hủy khỏi doanh thu/COD)
    stats = {"total_bills": 0, "total_cod": 0.0, "total_app_fee": 0.0, "total_shops": 0}
    try:
        bills_res = (
            supabase_admin.table("bills")
            .select("id, cod_amount, status_id, bill_fees(total_fee)")
            .execute()
        )
        bills = bills_res.data or []
        valid_bills = [b for b in bills if int(b.get("status_id") or 0) not in (11, 12)]

        stats["total_bills"] = len(valid_bills)
        stats["total_cod"] = sum(float(b.get("cod_amount") or 0) for b in valid_bills)

        total_fee = 0.0
        for b in valid_bills:
            bf = b.get("bill_fees")
            if isinstance(bf, list) and bf:
                total_fee += float(bf[0].get("total_fee") or 0)
            elif isinstance(bf, dict):
                total_fee += float(bf.get("total_fee") or 0)
        stats["total_app_fee"] = total_fee

        profiles_res = supabase_admin.table("profiles").select("id").execute()
        stats["total_shops"] = len(profiles_res.data or [])
    except Exception:
        pass

    return templates.TemplateResponse(
        request=request,
        name="admin.html",
        context={
            "user": user,
            "active_tab": "settings",
            "pricing": pricing,
            "stats": stats,
        },
    )


@router.get("/api/settings/profile")
def get_profile_settings(user: dict = Depends(get_current_user)):
    profile = user.get("profile") or {}
    return {
        "email": user.get("email", ""),
        "profile": profile,
    }


@router.post("/api/settings/profile")
def update_profile_settings(payload: ProfileSettingsPayload, user: dict = Depends(get_current_user)):
    user_id = str(user["id"])
    order_defaults = dict(payload.default_order_settings or {})
    order_defaults["service_id"] = 91

    clean_phone = payload.phone.strip() or None
    clean_company = payload.company_name.strip() or None
    clean_bank = payload.bank_name.strip() or None
    clean_stk = payload.bank_account_number.strip() or None
    clean_holder = payload.bank_account_holder.strip().upper() or None

    update_data = {
        "full_name": payload.full_name.strip(),
        "phone": clean_phone,
        "company_name": clean_company,
        "bank_name": clean_bank,
        "bank_account_number": clean_stk,
        "bank_account_holder": clean_holder,
        "default_order_settings": order_defaults,
    }

    try:
        supabase_admin.table("profiles").update(update_data).eq("id", user_id).execute()
    except Exception as exc:
        err_msg = str(exc)
        if "idx_profiles_unique_phone" in err_msg or "23505" in err_msg:
            raise HTTPException(status_code=400, detail="Số điện thoại này đã được sử dụng bởi tài khoản khác.")
        raise HTTPException(status_code=500, detail=f"Lỗi cập nhật hồ sơ: {err_msg}")

    # Xóa cache profile & session trong RAM để hiển thị dữ liệu mới ngay lập tức
    invalidate(f"profile:{user_id}")
    invalidate_prefix("auth_session:")

    return {"ok": True, "message": "Đã lưu cài đặt Shop thành công."}


@router.post("/api/settings/pricing")
def update_pricing_config(payload: PricingUpdatePayload, user: dict = Depends(get_current_user)):
    if not _is_admin(user):
        raise HTTPException(status_code=403, detail="Chỉ quản trị viên chủ App mới có quyền chỉnh sửa bảng giá.")

    data: Dict[str, Any] = payload.model_dump()
    data["id"] = "default"
    data["service_id"] = 91
    data["updated_at"] = datetime.now(timezone.utc).isoformat()

    res = supabase_admin.table("pricing_configs").upsert(data).execute()

    # Xóa cache bảng giá để tính cước mới ngay lập tức
    invalidate("pricing_configs")

    return {
        "ok": True,
        "message": "Đã cập nhật bảng giá Dịch vụ Tiết kiệm cho toàn hệ thống!",
        "pricing": res.data[0] if res.data else data,
    }