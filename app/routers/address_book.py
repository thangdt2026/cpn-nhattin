from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from app.database import supabase_admin
from app.dependencies import get_current_user

router = APIRouter()
templates = Jinja2Templates(directory="templates")


class AddressPayload(BaseModel):
    type: str = Field(default="pickup", pattern="^(pickup|delivery|return)$")
    label: str = ""
    contact_name: str = Field(..., min_length=1, max_length=120)
    phone: str = Field(..., min_length=8, max_length=20)
    city_id: Optional[int] = None
    province_code: str = Field(..., min_length=1)
    province_name: str = Field(..., min_length=1)
    district_name: str = ""
    ward_code: str = Field(..., min_length=1)
    ward_name: str = Field(..., min_length=1)
    ward_note: str = ""
    street_address: str = Field(..., min_length=1, max_length=255)
    partner_address_id: Optional[int] = 0
    is_default: bool = False


def _resolve_owner_id(user: dict) -> str:
    profile = user.get("profile") or {}
    return str(profile.get("owner_id") or user["id"])


def _ensure_owner_profile(user: dict, owner_id: str) -> None:
    """Đảm bảo owner_id tồn tại trong public.profiles để thỏa khóa ngoại address_book_owner_id_fkey."""
    check = (
        supabase_admin.table("profiles")
        .select("id")
        .eq("id", owner_id)
        .limit(1)
        .execute()
    )
    if not check.data:
        profile = user.get("profile") or {}
        supabase_admin.table("profiles").insert({
            "id": owner_id,
            "full_name": profile.get("full_name") or (user.get("email") or "Chủ Shop").split("@")[0],
            "phone": profile.get("phone") or "",
            "role": profile.get("role") or "owner",
            "owner_id": owner_id,
        }).execute()


@router.get("/address-book", response_class=HTMLResponse)
async def address_book_page(request: Request, user: dict = Depends(get_current_user)):
    return templates.TemplateResponse(
        request=request,
        name="address_book.html",
        context={
            "user": user,
            "active_tab": "management",
        },
    )


@router.get("/api/address-book")
async def list_addresses(
    type: Optional[str] = None,
    user: dict = Depends(get_current_user),
):
    owner_id = _resolve_owner_id(user)
    query = (
        supabase_admin.table("address_book")
        .select("*")
        .eq("owner_id", owner_id)
        .order("is_default", desc=True)
        .order("created_at", desc=True)
    )
    if type in ("pickup", "delivery", "return"):
        query = query.eq("type", type)

    res = query.execute()
    return {"items": res.data or []}


@router.post("/api/address-book")
async def create_address(payload: AddressPayload, user: dict = Depends(get_current_user)):
    owner_id = _resolve_owner_id(user)
    _ensure_owner_profile(user, owner_id)

    existing = (
        supabase_admin.table("address_book")
        .select("id")
        .eq("owner_id", owner_id)
        .eq("type", payload.type)
        .limit(1)
        .execute()
    )
    make_default = payload.is_default or (not existing.data)

    if make_default:
        (
            supabase_admin.table("address_book")
            .update({"is_default": False})
            .eq("owner_id", owner_id)
            .eq("type", payload.type)
            .execute()
        )

    record = {
        "owner_id": owner_id,
        "partner_address_id": payload.partner_address_id or 0,
        "type": payload.type,
        "label": payload.label.strip(),
        "contact_name": payload.contact_name.strip(),
        "phone": payload.phone.strip().replace(" ", ""),
        "city_id": payload.city_id,
        "province_code": payload.province_code.strip(),
        "province_name": payload.province_name.strip(),
        "district_name": (payload.district_name or "").strip(),
        "ward_code": payload.ward_code.strip(),
        "ward_name": payload.ward_name.strip(),
        "ward_note": payload.ward_note.strip(),
        "street_address": payload.street_address.strip(),
        "is_default": make_default,
    }
    res = supabase_admin.table("address_book").insert(record).execute()
    if not res.data:
        raise HTTPException(status_code=500, detail="Không thể lưu địa chỉ mới.")
    return {"item": res.data[0]}


@router.put("/api/address-book/{item_id}")
async def update_address(
    item_id: str,
    payload: AddressPayload,
    user: dict = Depends(get_current_user),
):
    owner_id = _resolve_owner_id(user)
    check = (
        supabase_admin.table("address_book")
        .select("id")
        .eq("id", item_id)
        .eq("owner_id", owner_id)
        .limit(1)
        .execute()
    )
    if not check.data:
        raise HTTPException(status_code=404, detail="Không tìm thấy địa chỉ.")

    if payload.is_default:
        (
            supabase_admin.table("address_book")
            .update({"is_default": False})
            .eq("owner_id", owner_id)
            .eq("type", payload.type)
            .execute()
        )

    update_data = {
        "type": payload.type,
        "label": payload.label.strip(),
        "contact_name": payload.contact_name.strip(),
        "phone": payload.phone.strip().replace(" ", ""),
        "city_id": payload.city_id,
        "province_code": payload.province_code.strip(),
        "province_name": payload.province_name.strip(),
        "district_name": (payload.district_name or "").strip(),
        "ward_code": payload.ward_code.strip(),
        "ward_name": payload.ward_name.strip(),
        "ward_note": payload.ward_note.strip(),
        "street_address": payload.street_address.strip(),
        "partner_address_id": payload.partner_address_id or 0,
        "is_default": payload.is_default,
    }
    res = (
        supabase_admin.table("address_book")
        .update(update_data)
        .eq("id", item_id)
        .eq("owner_id", owner_id)
        .execute()
    )
    return {"item": res.data[0] if res.data else update_data}


@router.post("/api/address-book/{item_id}/default")
async def set_default_address(item_id: str, user: dict = Depends(get_current_user)):
    owner_id = _resolve_owner_id(user)
    check = (
        supabase_admin.table("address_book")
        .select("id, type")
        .eq("id", item_id)
        .eq("owner_id", owner_id)
        .limit(1)
        .execute()
    )
    if not check.data:
        raise HTTPException(status_code=404, detail="Không tìm thấy địa chỉ.")

    addr_type = check.data[0]["type"]
    (
        supabase_admin.table("address_book")
        .update({"is_default": False})
        .eq("owner_id", owner_id)
        .eq("type", addr_type)
        .execute()
    )
    (
        supabase_admin.table("address_book")
        .update({"is_default": True})
        .eq("id", item_id)
        .eq("owner_id", owner_id)
        .execute()
    )
    return {"ok": True}


@router.delete("/api/address-book/{item_id}")
async def delete_address(item_id: str, user: dict = Depends(get_current_user)):
    owner_id = _resolve_owner_id(user)
    (
        supabase_admin.table("address_book")
        .delete()
        .eq("id", item_id)
        .eq("owner_id", owner_id)
        .execute()
    )
    return {"ok": True}