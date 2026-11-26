from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from app.database import supabase_admin
from app.dependencies import get_current_user

router = APIRouter()
templates = Jinja2Templates(directory="templates")

STATUS_TO_GROUP = {
    12: "pending",
    1: "pending",
    2: "pending",
    17: "pending",
    3: "processing",
    15: "processing",
    13: "processing",
    7: "processing",
    11: "processing",
    4: "delivered",
    9: "returned",
    16: "returned",
    10: "returned",
    6: "cancelled",
}


def _resolve_owner_id(user: dict) -> str:
    profile = user.get("profile") or {}
    return str(profile.get("owner_id") or user["id"])


def _mask_receiver(name: str, phone: str) -> str:
    clean_name = (name or "").strip()
    parts = clean_name.split()
    masked_name = f"{parts[0]} ***" if len(parts) > 1 else (clean_name[:1] + "***" if clean_name else "***")
    clean_phone = (phone or "").strip()
    masked_phone = f"{clean_phone[:3]}****{clean_phone[-3:]}" if len(clean_phone) >= 7 else ""
    return f"{masked_name} ({masked_phone})" if masked_phone else masked_name


async def _get_optional_user(request: Request) -> Optional[dict]:
    """Lấy thông tin user nếu đã đăng nhập, không bắt buộc login cho trang chủ công khai."""
    try:
        return await get_current_user(request)
    except Exception:
        return None


def _build_dashboard_metrics(owner_id: str) -> Dict[str, Any]:
    counts = {
        "total": 0,
        "pending": 0,
        "processing": 0,
        "delivered": 0,
        "returned": 0,
        "cancelled": 0,
    }
    cod_pending = 0.0
    cod_delivered = 0.0
    total_shipping_fee = 0.0
    recent_bills: List[Dict[str, Any]] = []

    try:
        bills_res = (
            supabase_admin.table("bills")
            .select("id, bill_code, ref_code, r_name, r_phone, r_province_name, cargo_content, cod_amount, payment_status, status_id, status_desc, service_id, created_at")
            .eq("owner_id", owner_id)
            .order("created_at", desc=True)
            .execute()
        )
        bills = bills_res.data or []
        bill_ids = [str(b["id"]) for b in bills]

        fee_map: Dict[str, float] = {}
        if bill_ids:
            fees_res = (
                supabase_admin.table("bill_fees")
                .select("bill_id, total_fee")
                .in_("bill_id", bill_ids)
                .execute()
            )
            for f in (fees_res.data or []):
                fee_val = float(f.get("total_fee") or 0)
                fee_map[str(f["bill_id"])] = fee_val
                total_shipping_fee += fee_val

        for b in bills:
            sid = int(b.get("status_id") or 2)
            gk = STATUS_TO_GROUP.get(sid, "pending")
            counts["total"] += 1
            if gk in counts:
                counts[gk] += 1

            cod_val = float(b.get("cod_amount") or 0)
            if gk in ("pending", "processing"):
                cod_pending += cod_val
            elif gk == "delivered":
                cod_delivered += cod_val

            b["group_key"] = gk
            b["total_fee"] = fee_map.get(str(b["id"]), 0.0)

        recent_bills = bills[:5]
    except Exception:
        pass

    return {
        "counts": counts,
        "cod_pending": cod_pending,
        "cod_delivered": cod_delivered,
        "total_shipping_fee": total_shipping_fee,
        "recent_bills": recent_bills,
    }


@router.get("/", response_class=HTMLResponse)
async def home_page(request: Request):
    user = await _get_optional_user(request)
    default_pickup_label = ""
    metrics = None

    if user:
        owner_id = _resolve_owner_id(user)
        metrics = _build_dashboard_metrics(owner_id)
        try:
            addr_res = (
                supabase_admin.table("address_book")
                .select("contact_name, phone, street_address, ward_name, province_name, is_default")
                .eq("owner_id", owner_id)
                .eq("type", "pickup")
                .order("is_default", desc=True)
                .limit(1)
                .execute()
            )
            if addr_res.data:
                a = addr_res.data[0]
                default_pickup_label = f"{a['contact_name']} • {a['street_address']}, {a['ward_name']}, {a['province_name']}"
        except Exception:
            pass

    return templates.TemplateResponse(
        request=request,
        name="home.html",
        context={
            "user": user,
            "active_tab": "home",
            "default_pickup_label": default_pickup_label,
            "metrics": metrics,
        },
    )


@router.get("/management", response_class=HTMLResponse)
async def management_page(request: Request, user: dict = Depends(get_current_user)):
    owner_id = _resolve_owner_id(user)
    metrics = _build_dashboard_metrics(owner_id)
    return templates.TemplateResponse(
        request=request,
        name="management.html",
        context={
            "user": user,
            "active_tab": "management",
            "metrics": metrics,
        },
    )


@router.get("/api/dashboard/summary")
async def dashboard_summary_api(user: dict = Depends(get_current_user)):
    owner_id = _resolve_owner_id(user)
    return _build_dashboard_metrics(owner_id)


@router.get("/api/public/track/{bill_code}")
async def public_track_bill(bill_code: str):
    """API tra cứu vận đơn công khai cho thanh tìm kiếm & quét mã vạch trên Trang chủ."""
    code = (bill_code or "").strip().upper()
    if not code:
        raise HTTPException(status_code=400, detail="Vui lòng nhập mã vận đơn.")

    bill_res = (
        supabase_admin.table("bills")
        .select("id, bill_code, status_desc, s_province_name, r_province_name, r_name, r_phone, cargo_content")
        .eq("bill_code", code)
        .limit(1)
        .execute()
    )
    if not bill_res.data:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy vận đơn {code}.")

    bill = bill_res.data[0]
    hist_res = (
        supabase_admin.table("bill_histories")
        .select("status_name, log_status, operation, city, district, ward, loc_time, created_at")
        .eq("bill_id", str(bill["id"]))
        .order("sequence", desc=True)
        .order("created_at", desc=True)
        .execute()
    )

    logs = []
    for h in (hist_res.data or []):
        branch = ", ".join([x for x in [h.get("ward"), h.get("district"), h.get("city")] if x])
        logs.append({
            "status": h.get("status_name") or h.get("log_status") or "",
            "note": h.get("operation") or "",
            "location_branch": branch,
            "created_at": h.get("loc_time") or h.get("created_at") or "",
        })

    return {
        "tracking_code": bill["bill_code"],
        "status_label": bill.get("status_desc") or "Đang xử lý",
        "from_province": bill.get("s_province_name") or "",
        "to_province": bill.get("r_province_name") or "",
        "receiver_masked": _mask_receiver(bill.get("r_name", ""), bill.get("r_phone", "")),
        "item_name": bill.get("cargo_content") or "Hàng hóa",
        "logs": logs,
    }