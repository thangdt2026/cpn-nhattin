import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Request

from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from app.cache import get_or_set
from app.database import supabase_admin, supabase
from app.dependencies import get_current_user
from app.services.nhattin import nhattin_service
from app.services.push_notify import notify_user_bill_event

router = APIRouter()
templates = Jinja2Templates(directory="templates")

VN_PHONE_RE = re.compile(r"^0(2\d{9}|[35789]\d{8})$")

STATUS_GROUP_MAP = {
    "pending": [1, 2, 12, 17],
    "processing": [3, 7, 11, 13, 15],
    "delivered": [4],
    "returned": [9, 10, 16],
    "cancelled": [6],
}


def _clean_phone(raw: str) -> str:
    cleaned = re.sub(r"[\s.\-()]", "", (raw or "").strip())
    if cleaned.startswith("+84"):
        cleaned = "0" + cleaned[3:]
    elif cleaned.startswith("84") and len(cleaned) in (11, 12):
        cleaned = "0" + cleaned[2:]
    return cleaned


def _resolve_owner_id(user: dict) -> str:
    profile = user.get("profile") or {}
    return str(profile.get("owner_id") or user["id"])


def _load_status_catalog() -> List[Dict[str, Any]]:
    fallback = [
        {"status_id": 12, "code": "DRF", "status_name": "Vận đơn nháp", "group_key": "pending", "sort_order": 1},
        {"status_id": 1, "code": "WAI", "status_name": "Chưa thành công", "group_key": "pending", "sort_order": 2},
        {"status_id": 2, "code": "NEW", "status_name": "Chờ lấy hàng", "group_key": "pending", "sort_order": 3},
        {"status_id": 17, "code": "PKF", "status_name": "Lỗi lấy hàng", "group_key": "pending", "sort_order": 4},
        {"status_id": 3, "code": "KCB", "status_name": "Đã lấy hàng", "group_key": "processing", "sort_order": 5},
        {"status_id": 15, "code": "TRN", "status_name": "Đang vận chuyển", "group_key": "processing", "sort_order": 6},
        {"status_id": 13, "code": "DEL", "status_name": "Đang giao hàng", "group_key": "processing", "sort_order": 7},
        {"status_id": 7, "code": "FUD", "status_name": "Không phát được", "group_key": "processing", "sort_order": 8},
        {"status_id": 11, "code": "QIU", "status_name": "Sự cố giao hàng", "group_key": "processing", "sort_order": 9},
        {"status_id": 4, "code": "FBC", "status_name": "Đã giao hàng", "group_key": "delivered", "sort_order": 10},
        {"status_id": 9, "code": "NRT", "status_name": "Đang chuyển hoàn", "group_key": "returned", "sort_order": 11},
        {"status_id": 16, "code": "RTD", "status_name": "Đang giao hàng hoàn", "group_key": "returned", "sort_order": 12},
        {"status_id": 10, "code": "MRC", "status_name": "Đã chuyển hoàn", "group_key": "returned", "sort_order": 13},
        {"status_id": 6, "code": "GBV", "status_name": "Đã hủy", "group_key": "cancelled", "sort_order": 14},
    ]
    try:
        res = supabase_admin.table("master_bill_statuses").select("*").order("sort_order").execute()
        if res.data:
            return res.data
    except Exception:
        pass
    return fallback


def _fetch_master_catalogs() -> Dict[str, List[Dict[str, Any]]]:
    """Đọc danh mục master_services, master_payment_methods, master_cargo_types từ Supabase."""
    services = [
        {"service_id": 90, "service_code": "CPN", "name": "Giao hàng nhanh (CPN)", "description": "Chuyển phát nhanh tiêu chuẩn toàn quốc"},
        {"service_id": 81, "service_code": "HT", "name": "Hỏa tốc", "description": "Ưu tiên giao nhanh trong ngày / liên tỉnh"},
        {"service_id": 91, "service_code": "TK", "name": "Tiết kiệm", "description": "Tối ưu cước cho hàng nặng, liên tỉnh"},
        {"service_id": 21, "service_code": "MES", "name": "Hỗn hợp MES", "description": "Dịch vụ vận chuyển kết hợp đa phương thức"},
    ]
    payments = [
        {"payment_method_id": 10, "code": "NGTTN", "name": "Người gửi thanh toán ngay"},
        {"payment_method_id": 11, "code": "NGTTS", "name": "Người gửi thanh toán sau"},
        {"payment_method_id": 20, "code": "NNTTN", "name": "Người nhận thanh toán ngay"},
    ]
    cargos = [
        {"cargo_type_id": 2, "code": "CARGO", "name": "Hàng hóa"},
        {"cargo_type_id": 1, "code": "DOC", "name": "Chứng từ"},
        {"cargo_type_id": 3, "code": "COLD", "name": "Hàng lạnh"},
        {"cargo_type_id": 4, "code": "BIO", "name": "Sinh phẩm"},
        {"cargo_type_id": 5, "code": "SAMPLE", "name": "Mẫu bệnh phẩm"},
    ]

    try:
        s_res = supabase_admin.table("master_services").select("*").eq("is_active", True).execute()
        if s_res.data:
            services = s_res.data
        p_res = supabase_admin.table("master_payment_methods").select("*").eq("is_active", True).execute()
        if p_res.data:
            payments = p_res.data
        c_res = supabase_admin.table("master_cargo_types").select("*").order("cargo_type_id").execute()
        if c_res.data:
            cargos = c_res.data
    except Exception:
        pass

    return {
        "services": services,
        "payment_methods": payments,
        "cargo_types": cargos,
    }
def _load_master_catalogs() -> dict:
    return get_or_set(
        key="master_catalogs",
        ttl_seconds=300,
        loader=_fetch_master_catalogs,  # Tên hàm cũ đang gọi supabase lấy services, payment_methods, cargo_types
    )

class FeeQuotePayload(BaseModel):
    s_province_code: str = Field(..., min_length=1)
    s_province_name: str = Field(default="")
    s_ward_code: str = Field(..., min_length=1)
    s_ward_name: str = Field(default="")
    r_province_code: str = Field(..., min_length=1)
    r_province_name: str = Field(default="")
    r_ward_code: str = Field(..., min_length=1)
    r_ward_name: str = Field(default="")
    weight_gram: int = Field(default=500, ge=50, le=500000)
    length_cm: float = Field(default=0, ge=0, le=300)
    width_cm: float = Field(default=0, ge=0, le=300)
    height_cm: float = Field(default=0, ge=0, le=300)
    cod_amount: float = Field(default=0, ge=0, le=200000000)
    cargo_value: float = Field(default=0, ge=0, le=500000000)
    is_return_doc: int = Field(default=0, ge=0, le=1)
    is_installation: int = Field(default=0, ge=0, le=1)


class CreateBillPayload(BaseModel):
    is_draft: int = Field(default=0, ge=0, le=1)
    ref_code: str = Field(default="", max_length=60)
    service_id: int = Field(default=90)
    payment_method_id: int = Field(default=10)
    cargo_type_id: int = Field(default=2)

    is_return_doc: int = Field(default=0, ge=0, le=1)
    is_installation: int = Field(default=0, ge=0, le=1)
    is_partial: int = Field(default=0, ge=0, le=1)
    is_return_org: int = Field(default=1, ge=0, le=1)

    # Người gửi (s_*)
    partner_address_id: int = Field(default=0)
    s_name: str = Field(..., min_length=2, max_length=120)
    s_phone: str = Field(..., min_length=9, max_length=20)
    s_address: str = Field(..., min_length=3, max_length=255)
    s_province_code: str = Field(..., min_length=1)
    s_province_name: str = Field(..., min_length=1)
    s_district_name: str = Field(default="")
    s_ward_code: str = Field(..., min_length=1)
    s_ward_name: str = Field(..., min_length=1)

    # Người nhận (r_*)
    r_name: str = Field(..., min_length=2, max_length=120)
    r_phone: str = Field(..., min_length=9, max_length=20)
    r_address: str = Field(..., min_length=3, max_length=255)
    r_province_code: str = Field(..., min_length=1)
    r_province_name: str = Field(..., min_length=1)
    r_district_name: str = Field(default="")
    r_ward_code: str = Field(..., min_length=1)
    r_ward_name: str = Field(..., min_length=1)
    r_ward_note: str = Field(default="")
    r_city_id: Optional[int] = None
    save_receiver_to_book: bool = False

    # Địa chỉ hoàn (return_*)
    return_name: str = Field(default="")
    return_phone: str = Field(default="")
    return_address: str = Field(default="")
    return_province_code: str = Field(default="")
    return_province_name: str = Field(default="")
    return_ward_code: str = Field(default="")
    return_ward_name: str = Field(default="")

    # Hàng hóa & Cước
    cargo_content: str = Field(..., min_length=1, max_length=200)
    description: str = Field(default="", max_length=300)
    package_no: int = Field(default=1, ge=1, le=500)
    weight_gram: int = Field(default=500, ge=50, le=500000)
    length_cm: float = Field(default=0, ge=0, le=300)
    width_cm: float = Field(default=0, ge=0, le=300)
    height_cm: float = Field(default=0, ge=0, le=300)
    cod_amount: float = Field(default=0, ge=0, le=200000000)
    cargo_value: float = Field(default=0, ge=0, le=500000000)
    note: str = Field(default="", max_length=300)


class CancelOrderPayload(BaseModel):
    reason: str = Field(default="Shop yêu cầu hủy đơn", max_length=200)


# ==========================================
# TRANG HTML (GIAO DIỆN)
# ==========================================

@router.get("/waybills", response_class=HTMLResponse)
@router.get("/orders", response_class=HTMLResponse)
async def orders_list_page(request: Request, user: dict = Depends(get_current_user)):
    catalogs = _load_master_catalogs()
    statuses = _load_status_catalog()
    return templates.TemplateResponse(
        request=request,
        name="orders.html",
        context={
            "user": user,
            "active_tab": "waybills",
            "catalogs": catalogs,
            "statuses": statuses,
        },
    )


@router.get("/orders/create", response_class=HTMLResponse)
async def create_order_page(request: Request, user: dict = Depends(get_current_user)):
    catalogs = _load_master_catalogs()
    return templates.TemplateResponse(
        request=request,
        name="create_order.html",
        context={
            "user": user,
            "active_tab": "waybills",
            "catalogs": catalogs,
        },
    )

# ==========================================
# API VẬN ĐƠN
# ==========================================

def _is_admin_user(user: dict) -> bool:
    profile = user.get("profile") or {}
    return str(profile.get("role") or "").lower() == "admin"


@router.post("/api/orders/calculate-fee")
async def calculate_order_fee(payload: FeeQuotePayload, user: dict = Depends(get_current_user)):
    owner_id = _resolve_owner_id(user)
    catalogs = _load_master_catalogs()
    try:
        return await nhattin_service.calculate_fees(
            owner_id,
            payload.model_dump(),
            catalogs["services"],
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Không thể tính cước vận chuyển: {exc}")


@router.get("/api/orders")
def list_orders(
    group: str = Query(default="all"),
    q: str = Query(default=""),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: dict = Depends(get_current_user),
):
    owner_id = _resolve_owner_id(user)
    is_admin = _is_admin_user(user)
    statuses = _load_status_catalog()
    status_group_by_id = {int(s["status_id"]): s["group_key"] for s in statuses}

    # 1. Bộ đếm theo từng nhóm trạng thái (Sửa dùng supabase_admin + hỗ trợ is_admin)
    counts = {"all": 0, "pending": 0, "processing": 0, "delivered": 0, "returned": 0, "cancelled": 0}
    try:
        count_query = supabase_admin.table("bills").select("status_id")
        if not is_admin:
            count_query = count_query.eq("owner_id", owner_id)
        all_rows = count_query.execute()
        for r in (all_rows.data or []):
            counts["all"] += 1
            gk = status_group_by_id.get(int(r.get("status_id") or 2), "pending")
            if gk in counts:
                counts[gk] += 1
    except Exception:
        pass

    # 2. Gộp truy vấn bills + bill_fees trong 1 lần gọi & chỉ lấy cột cần thiết
    query = (
        supabase_admin.table("bills")
        .select(
            "id, bill_code, ref_code, owner_id, status_id, status_desc, "
            "r_name, r_phone, r_address, r_ward_name, r_province_name, "
            "cargo_content, weight, service_id, cod_amount, created_at, "
            "bill_fees(total_fee, main_fee, cod_fee, insurr_fee, other_fee)"
        )
        .order("created_at", desc=True)
    )
    if not is_admin:
        query = query.eq("owner_id", owner_id)

    if group in STATUS_GROUP_MAP:
        query = query.in_("status_id", STATUS_GROUP_MAP[group])

    keyword = q.strip()
    if keyword:
        safe_kw = keyword.replace(",", " ").replace("(", " ").replace(")", " ")
        query = query.or_(
            f"bill_code.ilike.%{safe_kw}%,"
            f"ref_code.ilike.%{safe_kw}%,"
            f"r_name.ilike.%{safe_kw}%,"
            f"r_phone.ilike.%{safe_kw}%"
        )

    res = query.range(offset, offset + limit - 1).execute()
    bills = res.data or []

    default_fee = {"total_fee": 0, "main_fee": 0, "cod_fee": 0, "insurr_fee": 0, "other_fee": 0}
    for b in bills:
        bf = b.pop("bill_fees", None)
        if isinstance(bf, list):
            b["fees"] = bf[0] if bf else default_fee
        elif isinstance(bf, dict):
            b["fees"] = bf
        else:
            b["fees"] = default_fee
        b["group_key"] = status_group_by_id.get(int(b.get("status_id") or 2), "pending")

    return {
        "items": bills,
        "counts": counts,
    }


@router.get("/api/orders/{bill_uuid}")
def get_order_detail(bill_uuid: str, user: dict = Depends(get_current_user)):
    owner_id = _resolve_owner_id(user)
    is_admin = _is_admin_user(user)

    bill_query = supabase_admin.table("bills").select("*").eq("id", bill_uuid)
    if not is_admin:
        bill_query = bill_query.eq("owner_id", owner_id)

    bill_res = bill_query.limit(1).execute()
    if not bill_res.data:
        raise HTTPException(status_code=404, detail="Không tìm thấy vận đơn.")

    bill = bill_res.data[0]

    fee_res = (
        supabase_admin.table("bill_fees")
        .select("*")
        .eq("bill_id", bill_uuid)
        .limit(1)
        .execute()
    )
    fees = fee_res.data[0] if fee_res.data else {
        "main_fee": 0,
        "cod_fee": 0,
        "insurr_fee": 0,
        "lifting_fee": 0,
        "remote_fee": 0,
        "counting_fee": 0,
        "packing_fee": 0,
        "delivery_fee": 0,
        "other_fee": 0,
        "total_fee": 0,
    }

    hist_res = (
        supabase_admin.table("bill_histories")
        .select("*")
        .eq("bill_id", bill_uuid)
        .order("sequence", desc=True)
        .order("created_at", desc=True)
        .execute()
    )

    return {
        "bill": bill,
        "fees": fees,
        "histories": hist_res.data or [],
    }
@router.post("/api/orders")
async def create_order(payload: CreateBillPayload, user: dict = Depends(get_current_user)):
    owner_id = _resolve_owner_id(user)
    user_id = str(user["id"])

    s_phone = _clean_phone(payload.s_phone)
    r_phone = _clean_phone(payload.r_phone)
    if not VN_PHONE_RE.match(s_phone):
        raise HTTPException(status_code=400, detail="Số điện thoại người gửi không hợp lệ.")
    if not VN_PHONE_RE.match(r_phone):
        raise HTTPException(status_code=400, detail="Số điện thoại người nhận không hợp lệ.")

    catalogs = _load_master_catalogs()
    valid_service_ids = {int(s["service_id"]) for s in catalogs["services"]}
    valid_payment_ids = {int(p["payment_method_id"]) for p in catalogs["payment_methods"]}
    valid_cargo_ids = {int(c["cargo_type_id"]) for c in catalogs["cargo_types"]}

    if payload.service_id not in valid_service_ids:
        raise HTTPException(status_code=400, detail="Dịch vụ vận chuyển không hợp lệ.")
    if payload.payment_method_id not in valid_payment_ids:
        raise HTTPException(status_code=400, detail="Hình thức thanh toán không hợp lệ.")
    if payload.cargo_type_id not in valid_cargo_ids:
        raise HTTPException(status_code=400, detail="Loại hàng hóa không hợp lệ.")

    data_dict = payload.model_dump()
    data_dict["s_phone"] = s_phone
    data_dict["r_phone"] = r_phone

    try:
        nt_res = await nhattin_service.create_waybill(owner_id, data_dict, catalogs["services"])
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Lỗi tạo vận đơn với Nhất Tín: {exc}")

    weights = nt_res["weights"]
    quote = nt_res["quote"]
    is_draft = 1 if payload.is_draft else 0
    status_id = 12 if is_draft else 2
    status_desc = "Vận đơn nháp" if is_draft else "Chờ lấy hàng"
    now_iso = datetime.now(timezone.utc).isoformat()

    sync_status = nt_res.get("carrier_sync_status") or "pending"
    if sync_status == "mock":
        sync_status = "pending"

    # Nếu hoàn về địa chỉ gốc (is_return_org = 1) thì tự điền return_* từ s_*
    if payload.is_return_org == 1 or not payload.return_address.strip():
        ret_name = payload.s_name.strip()
        ret_phone = s_phone
        ret_addr = payload.s_address.strip()
        ret_p_code = payload.s_province_code.strip()
        ret_p_name = payload.s_province_name.strip()
        ret_w_code = payload.s_ward_code.strip()
        ret_w_name = payload.s_ward_name.strip()
    else:
        ret_name = payload.return_name.strip()
        ret_phone = _clean_phone(payload.return_phone)
        ret_addr = payload.return_address.strip()
        ret_p_code = payload.return_province_code.strip()
        ret_p_name = payload.return_province_name.strip()
        ret_w_code = payload.return_ward_code.strip()
        ret_w_name = payload.return_ward_name.strip()

    bill_record: Dict[str, Any] = {
        "bill_id": nt_res.get("bill_id", 0),
        "bill_code": nt_res["bill_code"],
        "ref_code": payload.ref_code.strip(),
        "owner_id": owner_id,
        "created_by": user_id,
        "bill_type": 1,
        "is_draft": is_draft,
        "is_return_doc": payload.is_return_doc,
        "is_installation": payload.is_installation,
        "is_partial": payload.is_partial,
        "is_return_org": payload.is_return_org,
        "service_id": payload.service_id,
        "payment_method_id": payload.payment_method_id,
        "cargo_type_id": payload.cargo_type_id,
        "package_no": payload.package_no,
        "weight": weights["actual_kg"],
        "dimension_weight": weights["dimension_kg"],
        "length": payload.length_cm,
        "width": payload.width_cm,
        "height": payload.height_cm,
        "cargo_content": payload.cargo_content.strip(),
        "description": payload.description.strip(),
        "cargo_value": payload.cargo_value,
        "note": payload.note.strip(),
        "cod_amount": payload.cod_amount,
        "payment_status": "uncollected",
        "partner_address_id": payload.partner_address_id or 0,
        "s_name": payload.s_name.strip(),
        "s_phone": s_phone,
        "s_address": payload.s_address.strip(),
        "s_province_code": payload.s_province_code.strip(),
        "s_province_name": payload.s_province_name.strip(),
        "s_district_name": payload.s_district_name.strip(),
        "s_ward_code": payload.s_ward_code.strip(),
        "s_ward_name": payload.s_ward_name.strip(),
        "r_name": payload.r_name.strip(),
        "r_phone": r_phone,
        "r_address": payload.r_address.strip(),
        "r_province_code": payload.r_province_code.strip(),
        "r_province_name": payload.r_province_name.strip(),
        "r_district_name": payload.r_district_name.strip(),
        "r_ward_code": payload.r_ward_code.strip(),
        "r_ward_name": payload.r_ward_name.strip(),
        "return_name": ret_name,
        "return_phone": ret_phone,
        "return_address": ret_addr,
        "return_province_code": ret_p_code,
        "return_province_name": ret_p_name,
        "return_ward_code": ret_w_code,
        "return_ward_name": ret_w_name,
        "status_id": status_id,
        "status_desc": status_desc,
        "expected_at": quote.get("expected_at"),
        "carrier_code": "NTL",
        "carrier_sync_status": sync_status,
        "carrier_synced_at": now_iso if not nt_res["is_mock"] else None,
        "carrier_sync_error": "",
    }

    saved_bill = supabase_admin.table("bills").insert(bill_record).execute()
    if not saved_bill.data:
        raise HTTPException(status_code=500, detail="Không thể lưu vận đơn vào cơ sở dữ liệu.")

    bill_row = saved_bill.data[0]
    bill_uuid = str(bill_row["id"])

    # 1. Lưu chi tiết cước vào public.bill_fees
    fee_row = {
        "bill_id": bill_uuid,
        "main_fee": quote.get("main_fee", 0),
        "cod_fee": quote.get("cod_fee", 0),
        "insurr_fee": quote.get("insurr_fee", 0),
        "lifting_fee": 0,
        "remote_fee": 0,
        "counting_fee": 0,
        "packing_fee": 0,
        "delivery_fee": 0,
        "other_fee": quote.get("other_fee", 0),
        "total_fee": quote.get("total_fee", 0),
    }
    supabase_admin.table("bill_fees").insert(fee_row).execute()

    # 2. Lưu mốc lịch sử đầu tiên vào public.bill_histories
    now_unix = int(time.time())
    history_row = {
        "bill_id": bill_uuid,
        "sequence": 1,
        "log_status": "DRF" if is_draft else "NEW",
        "status_id": status_id,
        "status_name": status_desc,
        "city": payload.s_province_name.strip(),
        "district": payload.s_district_name.strip(),
        "ward": payload.s_ward_name.strip(),
        "operation_id": 0,
        "operation_type": "DRAFT" if is_draft else "CREATE",
        "operation": "Lưu nháp vận đơn trên hệ thống" if is_draft else "Khởi tạo vận đơn mới trên hệ thống",
        "operation_en": "Draft bill saved" if is_draft else "Bill created on portal",
        "is_partial": payload.is_partial,
        "loc_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "status_time": now_unix,
        "push_time": now_unix,
        "updated_by": user_id,
    }
    supabase_admin.table("bill_histories").insert(history_row).execute()

    # 3. Lưu nhật ký gọi API vào public.api_call_logs
    nhattin_service.log_api_call(
        owner_id=owner_id,
        bill_id=bill_uuid,
        bill_code=nt_res["bill_code"],
        endpoint=nt_res.get("endpoint", "mock://ntl/v1/bill/create"),
        request_payload=nt_res.get("request_payload", data_dict),
        response_payload=nt_res.get("response_payload", {}),
        http_status=200,
        is_success=True,
        duration_ms=int(nt_res.get("duration_ms") or 0),
    )

    # 4. Tùy chọn lưu người nhận mới vào Sổ địa chỉ (address_book)
    if payload.save_receiver_to_book:
        try:
            dup = (
                supabase_admin.table("address_book")
                .select("id")
                .eq("owner_id", owner_id)
                .eq("type", "delivery")
                .eq("phone", r_phone)
                .eq("ward_code", payload.r_ward_code.strip())
                .limit(1)
                .execute()
            )
            if not dup.data:
                supabase_admin.table("address_book").insert({
                    "owner_id": owner_id,
                    "type": "delivery",
                    "label": "",
                    "contact_name": payload.r_name.strip(),
                    "phone": r_phone,
                    "city_id": payload.r_city_id,
                    "province_code": payload.r_province_code.strip(),
                    "province_name": payload.r_province_name.strip(),
                    "district_name": payload.r_district_name.strip(),
                    "ward_code": payload.r_ward_code.strip(),
                    "ward_name": payload.r_ward_name.strip(),
                    "ward_note": payload.r_ward_note.strip(),
                    "street_address": payload.r_address.strip(),
                    "is_default": False,
                }).execute()
        except Exception:
            pass

    # 5. Gửi thông báo In-app & Web Push
    if not is_draft:
        notify_user_bill_event(
            user_id=owner_id,
            title=f"Tạo đơn thành công: {nt_res['bill_code']}",
            body=f"Người nhận: {payload.r_name.strip()} ({payload.r_province_name.strip()}) • COD: {payload.cod_amount:,.0f}đ",
            bill_code=nt_res["bill_code"],
            bill_id=bill_uuid,
            url="/waybills",
        )

    return {
        "ok": True,
        "bill": bill_row,
        "fees": fee_row,
        "service_name": quote.get("service_name", ""),
        "is_mock": nt_res["is_mock"],
    }


# ==========================================
# CẬP NHẬT VẬN ĐƠN
# ==========================================

class UpdateBillPayload(BaseModel):
    r_name: Optional[str] = None
    r_phone: Optional[str] = None
    r_address: Optional[str] = None
    cod_amount: Optional[float] = None
    cargo_content: Optional[str] = None
    weight_gram: Optional[int] = None
    note: Optional[str] = None


@router.put("/api/orders/{bill_id}")
async def update_order(
    bill_id: str,
    payload: UpdateBillPayload,
    user: dict = Depends(get_current_user),
):
    profile = user.get("profile") or {}
    owner_id = str(profile.get("owner_id") or user["id"])
    is_admin = str(profile.get("role") or "").lower() == "admin"

    query = supabase_admin.table("bills").select("*").eq("id", bill_id)
    if not is_admin:
        query = query.eq("owner_id", owner_id)
    bill_res = query.limit(1).execute()
    if not bill_res.data:
        raise HTTPException(status_code=404, detail="Không tìm thấy vận đơn.")

    bill = bill_res.data[0]
    if int(bill.get("status_id") or 0) not in (1, 2, 12, 17):
        raise HTTPException(
            status_code=400,
            detail="Chỉ được phép sửa vận đơn khi chưa bàn giao cho bưu tá lấy hàng.",
        )

    updates: Dict[str, Any] = {}
    changed_labels: List[str] = []

    if payload.r_name is not None and payload.r_name.strip() != bill.get("r_name"):
        updates["r_name"] = payload.r_name.strip()
        changed_labels.append("tên người nhận")
    if payload.r_phone is not None:
        clean_p = _clean_phone(payload.r_phone)
        if not VN_PHONE_RE.match(clean_p):
            raise HTTPException(status_code=400, detail="Số điện thoại người nhận không hợp lệ.")
        if clean_p != bill.get("r_phone"):
            updates["r_phone"] = clean_p
            changed_labels.append("SĐT nhận")
    if payload.r_address is not None and payload.r_address.strip() != bill.get("r_address"):
        updates["r_address"] = payload.r_address.strip()
        changed_labels.append("địa chỉ nhận")
    if payload.cod_amount is not None and float(payload.cod_amount) != float(bill.get("cod_amount") or 0):
        updates["cod_amount"] = float(payload.cod_amount)
        changed_labels.append(f"COD ({payload.cod_amount:,.0f}đ)")
    if payload.cargo_content is not None and payload.cargo_content.strip() != bill.get("cargo_content"):
        updates["cargo_content"] = payload.cargo_content.strip()
        changed_labels.append("tên hàng hóa")
    if payload.weight_gram is not None and payload.weight_gram > 0:
        new_kg = round(payload.weight_gram / 1000, 3)
        if new_kg != float(bill.get("weight") or 0):
            updates["weight"] = new_kg
            changed_labels.append(f"khối lượng ({new_kg}kg)")
    if payload.note is not None and payload.note.strip() != (bill.get("note") or ""):
        updates["note"] = payload.note.strip()
        changed_labels.append("ghi chú")

    if not updates:
        return {"ok": True, "bill": bill, "message": "Không có thông tin nào thay đổi."}

    # Đồng bộ cập nhật sang API Nhất Tín nếu đơn đã đẩy sang hãng (không phải nháp)
    if int(bill.get("is_draft") or 0) == 0 and hasattr(nhattin_service, "update_waybill"):
        try:
            await nhattin_service.update_waybill(str(bill["owner_id"]), bill["bill_code"], updates)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Lỗi đồng bộ sửa đơn sang Nhất Tín: {exc}")

    updated_res = supabase_admin.table("bills").update(updates).eq("id", bill_id).execute()
    updated_bill = (updated_res.data or [bill])[0]

    summary_text = ", ".join(changed_labels) if changed_labels else "thông tin đơn hàng"

    # Ghi mốc lịch sử chỉnh sửa vào bill_histories
    now_unix = int(time.time())
    supabase_admin.table("bill_histories").insert({
        "bill_id": str(bill["id"]),
        "sequence": 99,
        "log_status": "UPD",
        "status_id": int(bill.get("status_id") or 2),
        "status_name": bill.get("status_desc") or "Cập nhật thông tin",
        "operation_id": 0,
        "operation_type": "UPDATE",
        "operation": f"Cập nhật vận đơn: {summary_text}",
        "loc_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "status_time": now_unix,
        "push_time": now_unix,
        "updated_by": str(user["id"]),
    }).execute()

    # Gửi thông báo In-app & Web Push
    notify_user_bill_event(
        user_id=str(bill["owner_id"]),
        title=f"Đã cập nhật đơn {bill['bill_code']}",
        body=f"Thay đổi: {summary_text}.",
        bill_code=bill["bill_code"],
        bill_id=str(bill["id"]),
        url="/waybills",
    )

    return {"ok": True, "bill": updated_bill}
#--HỦY ĐƠN -- #
@router.post("/api/orders/{bill_uuid}/cancel")
def cancel_order(bill_uuid: str, payload: CancelOrderPayload, user: dict = Depends(get_current_user)):
    owner_id = _resolve_owner_id(user)
    user_id = str(user["id"])

    bill_res = (
        supabase_admin.table("bills")
        .select("*")
        .eq("id", bill_uuid)
        .eq("owner_id", owner_id)
        .limit(1)
        .execute()
    )
    if not bill_res.data:
        raise HTTPException(status_code=404, detail="Không tìm thấy vận đơn.")

    bill = bill_res.data[0]
    if int(bill.get("status_id") or 2) not in (1, 2, 12, 17):
        raise HTTPException(status_code=400, detail="Chỉ có thể hủy đơn khi đang chờ lấy hàng hoặc vận đơn nháp.")

    reason_text = payload.reason.strip() or "Shop yêu cầu hủy đơn"

    supabase_admin.table("bills").update({
        "status_id": 6,
        "status_desc": "Đã hủy",
        "reason": reason_text,
    }).eq("id", bill_uuid).execute()

    # Lấy sequence cao nhất hiện tại để nối tiếp dòng thời gian
    last_hist = (
        supabase_admin.table("bill_histories")
        .select("sequence")
        .eq("bill_id", bill_uuid)
        .order("sequence", desc=True)
        .limit(1)
        .execute()
    )
    next_seq = (int(last_hist.data[0]["sequence"]) + 1) if last_hist.data else 1
    now_unix = int(time.time())

    supabase_admin.table("bill_histories").insert({
        "bill_id": bill_uuid,
        "sequence": next_seq,
        "log_status": "GBV",
        "status_id": 6,
        "status_name": "Đã hủy",
        "city": bill.get("s_province_name", ""),
        "district": bill.get("s_district_name", ""),
        "ward": bill.get("s_ward_name", ""),
        "operation_id": 0,
        "operation_type": "CANCEL",
        "operation": f"Hủy vận đơn: {reason_text}",
        "operation_en": "Bill cancelled by sender",
        "reason": reason_text,
        "is_partial": int(bill.get("is_partial") or 0),
        "loc_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "status_time": now_unix,
        "push_time": now_unix,
        "updated_by": user_id,
    }).execute()
    cancel_reason = getattr(payload, "reason", None) if "payload" in locals() else None
    notify_user_bill_event(
        user_id=str(bill["owner_id"]),
        title=f"Đã hủy đơn {bill['bill_code']}",
        body=f"Vận đơn {bill['bill_code']} đã được hủy. Lý do: {cancel_reason or 'Shop yêu cầu hủy'}",
        bill_code=bill["bill_code"],
        bill_id=str(bill["id"]),
        url="/waybills",
    )
    return {"ok": True}

#---IN VẬN ĐƠN---#
@router.get("/orders/print", response_class=HTMLResponse)
async def print_waybills_page(
    request: Request,
    ids: str = Query(..., description="Danh sách ID vận đơn cách nhau bởi dấu phẩy"),
    size: str = Query(default="a6", description="Khổ giấy: a6, a5, a4, a4_4up, k80"),
    user: dict = Depends(get_current_user),
):
    profile = user.get("profile") or {}
    owner_id = str(profile.get("owner_id") or user["id"])
    is_admin = str(profile.get("role") or "").lower() == "admin"

    bill_ids = [x.strip() for x in ids.split(",") if x.strip()]
    if not bill_ids:
        raise HTTPException(status_code=400, detail="Chưa chọn vận đơn cần in.")

    query = supabase_admin.table("bills").select("*").in_("id", bill_ids)
    if not is_admin:
        query = query.eq("owner_id", owner_id)

    bills_res = query.order("created_at", desc=True).execute()
    bills = bills_res.data or []
    if not bills:
        raise HTTPException(status_code=404, detail="Không tìm thấy vận đơn hợp lệ để in.")

    # Lấy thông tin cước phí từ bill_fees để hiển thị chính xác tiền thu người nhận
    found_ids = [str(b["id"]) for b in bills]
    fees_res = (
        supabase_admin.table("bill_fees")
        .select("bill_id, total_fee, main_fee, cod_fee, insurr_fee, other_fee")
        .in_("bill_id", found_ids)
        .execute()
    )
    fee_map = {str(f["bill_id"]): f for f in (fees_res.data or [])}

    for b in bills:
        fee = fee_map.get(str(b["id"]), {})
        total_fee = float(fee.get("total_fee") or 0)
        cod_amount = float(b.get("cod_amount") or 0)
        pm_id = int(b.get("payment_method_id") or 10)
        # payment_method_id == 20: Người nhận thanh toán cước
        receiver_pay_fee = total_fee if pm_id == 20 else 0.0
        b["fee_info"] = fee
        b["total_fee"] = total_fee
        b["receiver_collect_total"] = cod_amount + receiver_pay_fee
        b["payment_label"] = "Người nhận trả cước" if pm_id == 20 else "Người gửi trả cước"

    valid_size = size.lower() if size.lower() in ("a6", "a5", "a4", "a4_4up", "k80") else "a6"

    return templates.TemplateResponse(
        request=request,
        name="print_labels.html",
        context={
            "user": user,
            "bills": bills,
            "paper_size": valid_size,
        },
    )