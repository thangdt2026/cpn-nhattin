import os
from typing import Optional
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.database import supabase_admin
from app.dependencies import (
    NotAuthenticatedException,
    get_current_user,
    get_optional_user,
)
from app.routers import address_book, auth, carrier, dashboard, orders, settings

app = FastAPI(title="TL Logistics", version="1.0.0")
app.state.supabase_admin = supabase_admin

# Mount thư mục tĩnh & cấu hình Jinja2
app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")


@app.middleware("http")
async def disable_html_cache_middleware(request: Request, call_next):
    """Ngăn Safari/trình duyệt cache các trang HTML động sau khi đăng nhập hoặc đăng xuất."""
    response = await call_next(request)
    content_type = response.headers.get("content-type", "")
    if "text/html" in content_type:
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
    return response


async def attach_user_to_state(
    request: Request,
    current_user: Optional[dict] = Depends(get_optional_user),
):
    """Đồng bộ thông tin user đăng nhập vào request.state cho các router API."""
    request.state.user = current_user


# Gắn các router hệ thống (đã xóa route /settings trùng lặp bên dưới để nhường cho settings.router)
app.include_router(auth.router)
app.include_router(carrier.router, dependencies=[Depends(attach_user_to_state)])
app.include_router(address_book.router, dependencies=[Depends(attach_user_to_state)])
app.include_router(orders.router, dependencies=[Depends(attach_user_to_state)])
app.include_router(dashboard.router, dependencies=[Depends(attach_user_to_state)])
app.include_router(settings.router, dependencies=[Depends(attach_user_to_state)])


def _safe_next(next_url: str) -> str:
    if next_url and next_url.startswith("/") and not next_url.startswith("//"):
        return next_url
    return "/"


def _render_page(
    request: Request,
    template_name: str,
    context: dict,
    page_title: str = "TL Logistics",
):
    """Render template HTML nếu đã tồn tại; ngược lại hiển thị khung chờ đồng bộ giao diện."""
    if os.path.exists(os.path.join("templates", template_name)):
        return templates.TemplateResponse(
            request=request,
            name=template_name,
            context=context,
        )

    wip_html = f"""
    {{% extends "base.html" %}}
    {{% block title %}}{page_title} - TL Logistics{{% endblock %}}
    {{% block content %}}
    <div class="bg-[#FFD400] pt-6 pb-8 px-4 rounded-b-[28px] flex items-center gap-3">
        <a href="/" class="w-9 h-9 rounded-full bg-white/80 flex items-center justify-center text-[#1A2536] font-bold">←</a>
        <h1 class="text-lg font-extrabold text-[#1A2536]">{page_title}</h1>
    </div>
    <div class="px-4 mt-4">
        <div class="bg-white rounded-2xl p-6 text-center shadow-sm border border-slate-100">
            <h2 class="text-sm font-bold text-[#1A2536]">Chức năng {page_title}</h2>
            <p class="text-xs text-slate-500 mt-1">Đang hoàn thiện giao diện kết nối dữ liệu vận chuyển.</p>
            <a href="/" class="inline-block mt-4 bg-[#1A2536] text-white text-xs font-semibold px-4 py-2.5 rounded-full">
                Về Trang chủ
            </a>
        </div>
    </div>
    {{% endblock %}}
    """
    rendered = templates.env.from_string(wip_html).render(request=request, **context)
    return HTMLResponse(content=rendered)


# ============================================================================
# 1. XỬ LÝ ĐIỀU HƯỚNG XÁC THỰC
# ============================================================================

@app.exception_handler(NotAuthenticatedException)
async def not_authenticated_handler(request: Request, exc: NotAuthenticatedException):
    next_path = request.url.path
    if request.url.query:
        next_path += f"?{request.url.query}"
    return RedirectResponse(url=f"/login?next={quote(next_path)}", status_code=303)


@app.get("/login")
async def login_page(
    request: Request,
    next: str = "/",
    current_user: Optional[dict] = Depends(get_optional_user),
):
    if current_user:
        return RedirectResponse(url=_safe_next(next), status_code=303)
    return templates.TemplateResponse(request=request, name="login.html")


# ============================================================================
# 2. CÁC ROUTE CÔNG KHAI (KHÔNG CẦN ĐĂNG NHẬP)
# ============================================================================

@app.get("/")
async def home_page(
    request: Request,
    current_user: Optional[dict] = Depends(get_optional_user),
):
    return templates.TemplateResponse(
        request=request,
        name="home.html",
        context={
            "active_tab": "home",
            "user": current_user,
        },
    )


@app.get("/api/public/track/{tracking_code}")
async def public_track_bill(tracking_code: str):
    code = tracking_code.strip().upper()
    bill_res = (
        supabase_admin.table("bills")
        .select(
            "id, bill_code, status_id, status_desc, "
            "s_province_name, r_province_name, r_name, r_phone, cargo_content"
        )
        .eq("bill_code", code)
        .limit(1)
        .execute()
    )
    if not bill_res.data:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy vận đơn {code}")

    bill = bill_res.data[0]
    histories_res = (
        supabase_admin.table("bill_histories")
        .select("status_name, city, district, operation, loc_time, created_at")
        .eq("bill_id", bill["id"])
        .order("sequence", desc=True)
        .order("created_at", desc=True)
        .execute()
    )

    phone = str(bill.get("r_phone") or "")
    masked_phone = f"******{phone[-3:]}" if len(phone) >= 3 else "***"

    logs = [
        {
            "status": item.get("status_name") or "",
            "note": item.get("operation") or "",
            "location_branch": f"{item.get('district', '')} - {item.get('city', '')}".strip(" -"),
            "created_at": item.get("loc_time") or item.get("created_at") or "",
        }
        for item in (histories_res.data or [])
    ]

    return {
        "tracking_code": bill["bill_code"],
        "status": bill["status_id"],
        "status_label": bill.get("status_desc") or "",
        "from_province": bill.get("s_province_name") or "",
        "to_province": bill.get("r_province_name") or "",
        "receiver_masked": f"{bill.get('r_name') or 'Người nhận'} - {masked_phone}",
        "item_name": bill.get("cargo_content") or "",
        "logs": logs,
    }


@app.get("/post-offices")
async def post_offices_page(
    request: Request,
    current_user: Optional[dict] = Depends(get_optional_user),
):
    return _render_page(
        request=request,
        template_name="post_offices.html",
        context={"active_tab": "home", "user": current_user},
        page_title="Tra cứu bưu cục",
    )


# ============================================================================
# 3. CÁC ROUTE NGHIỆP VỤ (BẮT BUỘC ĐĂNG NHẬP)
# ============================================================================

@app.get("/orders/create")
async def create_order_page(
    request: Request,
    current_user: dict = Depends(get_current_user),
):
    return _render_page(
        request=request,
        template_name="create_order.html",
        context={"active_tab": "home", "user": current_user},
        page_title="Tạo đơn hàng mới",
    )


@app.get("/waybills")
async def bills_page(
    request: Request,
    current_user: dict = Depends(get_current_user),
):
    return _render_page(
        request=request,
        template_name="waybills.html",
        context={"active_tab": "waybills", "user": current_user},
        page_title="Danh sách Vận đơn",
    )


@app.get("/management")
async def management_page(
    request: Request,
    current_user: dict = Depends(get_current_user),
):
    return _render_page(
        request=request,
        template_name="management.html",
        context={"active_tab": "management", "user": current_user},
        page_title="Quản lý & Đối soát",
    )


@app.get("/address-book")
async def address_book_page(
    request: Request,
    current_user: dict = Depends(get_current_user),
):
    return _render_page(
        request=request,
        template_name="address_book.html",
        context={"active_tab": "home", "user": current_user},
        page_title="Sổ địa chỉ",
    )


@app.get("/tickets")
async def tickets_page(
    request: Request,
    type: str = "complaint",
    current_user: dict = Depends(get_current_user),
):
    title = "Khiếu nại vận đơn" if type == "complaint" else "Yêu cầu chỉnh sửa"
    return _render_page(
        request=request,
        template_name="tickets.html",
        context={"active_tab": "home", "user": current_user, "ticket_type": type},
        page_title=title,
    )