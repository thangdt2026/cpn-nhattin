import os
from typing import Optional
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.database import supabase_admin
from app.routers.auth import set_auth_cookies
from app.dependencies import (
    NotAuthenticatedException,
    get_current_user,
    get_optional_user,
)
from app.routers import address_book, auth, carrier, dashboard, orders, settings, notifications

app = FastAPI(title="NT Logistics", version="1.0.0")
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

@app.middleware("http")
async def auto_refresh_auth_cookie_middleware(request: Request, call_next):
    response = await call_next(request)
    refreshed_tokens = getattr(request.state, "refreshed_tokens", None)
    if refreshed_tokens:
        new_access, new_refresh = refreshed_tokens
        set_auth_cookies(request, response, access_token=new_access, refresh_token=new_refresh)
    return response

async def attach_user_to_state(
    request: Request,
    current_user: Optional[dict] = Depends(get_optional_user),
):
    """Đồng bộ thông tin user đăng nhập vào request.state cho các router API."""
    request.state.user = current_user


# Gắn các router hệ thống (dashboard.router lo '/' & '/management'; orders.router lo '/waybills' & '/orders/create')
app.include_router(auth.router)
app.include_router(carrier.router, dependencies=[Depends(attach_user_to_state)])
app.include_router(address_book.router, dependencies=[Depends(attach_user_to_state)])
app.include_router(orders.router, dependencies=[Depends(attach_user_to_state)])
app.include_router(dashboard.router, dependencies=[Depends(attach_user_to_state)])
app.include_router(settings.router, dependencies=[Depends(attach_user_to_state)])
app.include_router(notifications.router, dependencies=[Depends(attach_user_to_state)])

def _safe_next(next_url: str) -> str:
    if next_url and next_url.startswith("/") and not next_url.startswith("//"):
        return next_url
    return "/"


def _render_page(
    request: Request,
    template_name: str,
    context: dict,
    page_title: str = "NT Logistics",
):
    """Render template HTML nếu đã tồn tại; ngược lại hiển thị khung chờ."""
    if os.path.exists(os.path.join("templates", template_name)):
        return templates.TemplateResponse(
            request=request,
            name=template_name,
            context=context,
        )

    wip_html = f"""
    {{% extends "base.html" %}}
    {{% block title %}}{page_title} - NT Logistics{{% endblock %}}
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
def login_page(
    request: Request,
    next: str = "/",
    current_user: Optional[dict] = Depends(get_optional_user),
):
    if current_user:
        return RedirectResponse(url=_safe_next(next), status_code=303)
    return templates.TemplateResponse(request=request, name="login.html")


# ============================================================================
# 2. CÁC ROUTE PHỤ CHƯA TÁCH ROUTER RIÊNG
# ============================================================================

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