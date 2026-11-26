import json
import re
from typing import Any, Dict, Optional, Tuple
from urllib.parse import quote

from fastapi import APIRouter, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from app.cache import invalidate_prefix
from app.config import settings
from app.database import supabase, supabase_admin

router = APIRouter(prefix="/auth", tags=["Authentication"])
templates = Jinja2Templates(directory="templates")

PHONE_DOMAIN = "phone.ntlogistics.vn"
EMAIL_REGEX = re.compile(r"^[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}$")
# Hỗ trợ di động 10 số (03/05/07/08/09) và máy bàn 11 số (02x)
VN_PHONE_REGEX = re.compile(r"^0(2\d{9}|[35789]\d{8})$")
SESSION_COOKIE_MAX_AGE = 60 * 60 * 24 * 30  # 30 ngày


class SessionPayload(BaseModel):
    access_token: str
    refresh_token: str = ""


def normalize_vn_phone(raw: str) -> str:
    """Chuẩn hóa SĐT Việt Nam (+84 / 84 / dấu cách / chấm / gạch ngang) về dạng 0xxxxxxxxx."""
    cleaned = re.sub(r"[\s.\-()]", "", (raw or "").strip())
    if cleaned.startswith("+84"):
        cleaned = "0" + cleaned[3:]
    elif cleaned.startswith("84") and len(cleaned) in (11, 12):
        cleaned = "0" + cleaned[2:]
    return cleaned


def is_valid_vn_phone(phone: str) -> bool:
    return bool(VN_PHONE_REGEX.match(phone))


def validate_password_value(password: str) -> Optional[str]:
    if not password:
        return "Vui lòng nhập mật khẩu."
    if not password.strip():
        return "Mật khẩu không được chỉ chứa khoảng trắng."
    if len(password) < 6:
        return "Mật khẩu phải có ít nhất 6 ký tự."
    if len(password) > 128:
        return "Mật khẩu không được vượt quá 128 ký tự."
    return None


def _mask_email(email: str) -> str:
    if "@" not in email:
        return email
    local, domain = email.split("@", 1)
    if len(local) <= 2:
        return f"{local[0]}***@{domain}"
    return f"{local[:2]}***@{domain}"


def _resolve_auth_email(identifier: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """
    Phân giải SĐT hoặc Email thành email đăng nhập trên Supabase Auth.
    Trả về: (auth_email, normalized_phone, error_message)
    """
    raw = (identifier or "").strip()
    if not raw:
        return None, None, "Vui lòng nhập số điện thoại hoặc email."
    if len(raw) > 120:
        return None, None, "Thông tin đăng nhập quá dài."

    if "@" in raw:
        if not EMAIL_REGEX.match(raw):
            return None, None, "Định dạng email không hợp lệ."
        return raw.lower(), None, None

    phone = normalize_vn_phone(raw)
    if not is_valid_vn_phone(phone):
        return None, None, "Số điện thoại không hợp lệ (VD: 0901234567)."

    # Tra cứu trong profiles xem SĐT này đã gắn với tài khoản Gmail cũ nào chưa
    try:
        prof = (
            supabase_admin.table("profiles")
            .select("id")
            .eq("phone", phone)
            .limit(1)
            .execute()
        )
        if prof.data:
            user_id = str(prof.data[0]["id"])
            user_resp = supabase_admin.auth.admin.get_user_by_id(user_id)
            user_obj = getattr(user_resp, "user", None)
            existing_email = getattr(user_obj, "email", None)
            if existing_email:
                return existing_email.lower(), phone, None
    except Exception:
        pass

    return f"{phone}@{PHONE_DOMAIN}", phone, None


def _safe_next_url(next_url: str) -> str:
    if next_url and next_url.startswith("/") and not next_url.startswith("//"):
        return next_url
    return "/"


def _get_base_url(request: Request) -> str:
    forwarded_proto = request.headers.get("x-forwarded-proto")
    forwarded_host = request.headers.get("x-forwarded-host") or request.headers.get("host")
    if forwarded_proto and forwarded_host:
        return f"{forwarded_proto}://{forwarded_host}".rstrip("/")

    req_base = str(request.base_url).rstrip("/")
    if req_base:
        return req_base
    return getattr(settings, "APP_BASE_URL", "http://127.0.0.1:8000").rstrip("/")


def _is_https(request: Request) -> bool:
    return (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").lower() == "https"
    )


def set_auth_cookies(
    request: Request,
    response: Response,
    access_token: str,
    refresh_token: str = "",
) -> None:
    """Gắn cặp token vào HttpOnly Cookie duy trì phiên 30 ngày (dùng chung cho auth.py và main.py)."""
    secure_cookie = _is_https(request)
    cookie_kwargs = {
        "httponly": True,
        "secure": secure_cookie,
        "max_age": SESSION_COOKIE_MAX_AGE,
        "expires": SESSION_COOKIE_MAX_AGE,
        "samesite": "lax",
        "path": "/",
    }
    response.set_cookie(key="access_token", value=access_token, **cookie_kwargs)
    if refresh_token:
        response.set_cookie(key="refresh_token", value=refresh_token, **cookie_kwargs)


def clear_auth_cookies(response: Response) -> None:
    """Xóa sạch cookie phiên đăng nhập."""
    response.delete_cookie(key="access_token", path="/")
    response.delete_cookie(key="refresh_token", path="/")


def _ensure_profile(
    user_id: str,
    email: str = "",
    metadata: Optional[Dict[str, Any]] = None,
) -> None:
    """Đảm bảo user luôn có bản ghi tương ứng trong public.profiles."""
    if not user_id:
        return
    meta = metadata or {}
    phone_val = normalize_vn_phone(str(meta.get("phone") or ""))
    try:
        existing = (
            supabase_admin.table("profiles")
            .select("id, owner_id, phone")
            .eq("id", user_id)
            .limit(1)
            .execute()
        )
        if existing.data:
            row = existing.data[0]
            updates: Dict[str, Any] = {}
            if not row.get("owner_id"):
                updates["owner_id"] = user_id
            if not row.get("phone") and phone_val:
                updates["phone"] = phone_val
            if updates:
                supabase_admin.table("profiles").update(updates).eq("id", user_id).execute()
            return

        default_name = (
            meta.get("full_name")
            or meta.get("name")
            or (phone_val if phone_val else (email.split("@")[0] if email else "Chủ Shop"))
        )
        supabase_admin.table("profiles").insert(
            {
                "id": user_id,
                "full_name": str(default_name).strip(),
                "phone": phone_val,
                "role": str(meta.get("role") or "owner"),
                "owner_id": user_id,
            }
        ).execute()
    except Exception:
        pass


def _translate_supabase_error(err_msg: str) -> str:
    msg = err_msg.lower()
    if "invalid login credentials" in msg:
        return "Số điện thoại/Email hoặc mật khẩu không chính xác."
    if "email not confirmed" in msg:
        return "Tài khoản chưa được kích hoạt. Vui lòng kiểm tra email xác nhận."
    if "user already registered" in msg or "already been registered" in msg or "already exists" in msg:
        return "Số điện thoại hoặc email này đã được đăng ký tài khoản."
    if "password should be at least" in msg:
        return "Mật khẩu phải có ít nhất 6 ký tự."
    if "rate limit" in msg:
        return "Bạn thao tác quá nhanh, vui lòng thử lại sau ít phút."
    return "Không thể xử lý yêu cầu. Vui lòng kiểm tra lại thông tin."


def _render_login_error(
    request: Request,
    *,
    error: str,
    mode: str,
    next_url: str = "/",
    form_data: Optional[Dict[str, str]] = None,
    field_errors: Optional[Dict[str, str]] = None,
    status_code: int = 400,
):
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={
            "error": error,
            "mode": mode,
            "next_url": next_url,
            "form_data": form_data or {},
            "field_errors_json": json.dumps(field_errors or {}, ensure_ascii=False),
        },
        status_code=status_code,
    )


# 1. Đăng nhập bằng Số điện thoại hoặc Email
@router.post("/login")
def login_submit(
    request: Request,
    identifier: str = Form(""),
    email: str = Form(""),  # Giữ tương thích ngược nếu form cũ gửi field 'email'
    password: str = Form(""),
    next_url: str = Form("/"),
):
    raw_identifier = (identifier or email).strip()
    target = _safe_next_url(next_url)
    form_data = {"identifier": raw_identifier}

    auth_email, normalized_phone, id_err = _resolve_auth_email(raw_identifier)
    if id_err or not auth_email:
        return _render_login_error(
            request,
            error=id_err or "Vui lòng nhập số điện thoại hoặc email hợp lệ.",
            mode="login",
            next_url=target,
            form_data=form_data,
            field_errors={"loginIdentifier": id_err or "Thông tin đăng nhập không hợp lệ."},
        )

    pass_err = validate_password_value(password)
    if pass_err:
        return _render_login_error(
            request,
            error=pass_err,
            mode="login",
            next_url=target,
            form_data=form_data,
            field_errors={"loginPassword": pass_err},
        )

    try:
        res = supabase.auth.sign_in_with_password({"email": auth_email, "password": password})
        if not res.user or not res.session:
            raise ValueError("Invalid login credentials")

        _ensure_profile(
            user_id=str(res.user.id),
            email=res.user.email or auth_email,
            metadata={
                **(res.user.user_metadata or {}),
                **({"phone": normalized_phone} if normalized_phone else {}),
            },
        )
        response = RedirectResponse(url=target, status_code=303)
        set_auth_cookies(request, response, res.session.access_token, res.session.refresh_token or "")
        return response
    except Exception as e:
        return _render_login_error(
            request,
            error=_translate_supabase_error(str(e)),
            mode="login",
            next_url=target,
            form_data=form_data,
        )


# 2. Đăng ký tài khoản mới (SĐT là định danh chính, Email không bắt buộc)
@router.post("/register")
def register_submit(
    request: Request,
    full_name: str = Form(""),
    phone: str = Form(""),
    email: str = Form(""),
    password: str = Form(""),
    confirm_password: str = Form(""),
    next_url: str = Form("/"),
):
    clean_name = re.sub(r"\s+", " ", full_name).strip()
    clean_phone = normalize_vn_phone(phone)
    clean_email = email.strip().lower()
    target = _safe_next_url(next_url)
    form_data = {
        "full_name": clean_name,
        "phone": clean_phone or phone.strip(),
        "email": clean_email,
    }

    field_errors: Dict[str, str] = {}

    if not clean_name:
        field_errors["regName"] = "Vui lòng nhập họ tên hoặc tên Shop."
    elif len(clean_name) < 2 or len(clean_name) > 120:
        field_errors["regName"] = "Tên phải có từ 2 đến 120 ký tự."
    elif not re.search(r"[a-zA-ZÀ-ỹ]", clean_name):
        field_errors["regName"] = "Tên phải chứa ít nhất một chữ cái."

    if not clean_phone:
        field_errors["regPhone"] = "Vui lòng nhập số điện thoại."
    elif not is_valid_vn_phone(clean_phone):
        field_errors["regPhone"] = "Số điện thoại Việt Nam không hợp lệ (VD: 0901234567)."

    if clean_email:
        if not EMAIL_REGEX.match(clean_email) or clean_email.endswith(f"@{PHONE_DOMAIN}"):
            field_errors["regEmail"] = "Địa chỉ email không hợp lệ."

    pass_err = validate_password_value(password)
    if pass_err:
        field_errors["regPassword"] = pass_err

    if not confirm_password:
        field_errors["regConfirm"] = "Vui lòng xác nhận lại mật khẩu."
    elif password != confirm_password:
        field_errors["regConfirm"] = "Mật khẩu xác nhận không khớp."

    if field_errors:
        first_error = next(iter(field_errors.values()))
        return _render_login_error(
            request,
            error=first_error,
            mode="register",
            next_url=target,
            form_data=form_data,
            field_errors=field_errors,
        )

    # Kiểm tra trùng SĐT trong bảng public.profiles
    try:
        dup_phone = (
            supabase_admin.table("profiles")
            .select("id")
            .eq("phone", clean_phone)
            .limit(1)
            .execute()
        )
        if dup_phone.data:
            msg = "Số điện thoại này đã được đăng ký. Vui lòng đăng nhập."
            return _render_login_error(
                request,
                error=msg,
                mode="register",
                next_url=target,
                form_data=form_data,
                field_errors={"regPhone": msg},
            )
    except Exception:
        pass

    auth_email = clean_email if clean_email else f"{clean_phone}@{PHONE_DOMAIN}"

    try:
        created = supabase_admin.auth.admin.create_user(
            {
                "email": auth_email,
                "password": password,
                "email_confirm": True,
                "user_metadata": {
                    "full_name": clean_name,
                    "phone": clean_phone,
                    "role": "owner",
                },
            }
        )
        user_obj = getattr(created, "user", None)
        user_id = str(getattr(user_obj, "id", "") or "")
        if not user_id:
            raise ValueError("Không thể khởi tạo tài khoản.")

        _ensure_profile(
            user_id=user_id,
            email=auth_email,
            metadata={"full_name": clean_name, "phone": clean_phone, "role": "owner"},
        )

        # Tự động đăng nhập ngay sau khi tạo tài khoản
        session_res = supabase.auth.sign_in_with_password(
            {"email": auth_email, "password": password}
        )
        if session_res and session_res.session:
            response = RedirectResponse(url=target, status_code=303)
            set_auth_cookies(
                request,
                response,
                session_res.session.access_token,
                session_res.session.refresh_token or "",
            )
            return response

        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={
                "success": "Đăng ký thành công! Vui lòng đăng nhập bằng số điện thoại vừa tạo.",
                "mode": "login",
                "next_url": target,
                "form_data": {"identifier": clean_phone},
            },
        )
    except Exception as e:
        err_text = _translate_supabase_error(str(e))
        f_errs: Dict[str, str] = {}
        if "email" in err_text.lower() and clean_email:
            f_errs["regEmail"] = err_text
        return _render_login_error(
            request,
            error=err_text,
            mode="register",
            next_url=target,
            form_data=form_data,
            field_errors=f_errs,
        )


# 3. Quên mật khẩu (nhận SĐT hoặc Email)
@router.post("/forgot-password")
def forgot_password(
    request: Request,
    identifier: str = Form(""),
    email: str = Form(""),
):
    raw_identifier = (identifier or email).strip()
    form_data = {"identifier": raw_identifier}

    auth_email, _, id_err = _resolve_auth_email(raw_identifier)
    if id_err or not auth_email:
        return _render_login_error(
            request,
            error=id_err or "Vui lòng nhập đúng số điện thoại hoặc email đã đăng ký.",
            mode="forgot",
            form_data=form_data,
            field_errors={"forgotIdentifier": id_err or "Thông tin không hợp lệ."},
        )

    if auth_email.endswith(f"@{PHONE_DOMAIN}"):
        msg = (
            "Tài khoản này đăng ký bằng SĐT và chưa liên kết Email khôi phục. "
            "Vui lòng liên hệ Hotline 1900 636 688 hoặc quản trị viên Shop để cấp lại mật khẩu."
        )
        return _render_login_error(
            request,
            error=msg,
            mode="forgot",
            form_data=form_data,
            field_errors={"forgotIdentifier": "Tài khoản chưa liên kết email khôi phục."},
        )

    base_url = _get_base_url(request)
    try:
        supabase.auth.reset_password_for_email(
            auth_email,
            {"redirect_to": f"{base_url}/auth/callback"},
        )
    except Exception:
        pass

    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={
            "success": f"Nếu tài khoản tồn tại, liên kết đặt lại mật khẩu đã được gửi tới {_mask_email(auth_email)}.",
            "mode": "login",
            "form_data": {"identifier": raw_identifier},
        },
    )


# 4. Đăng nhập qua Google / Facebook (Supabase OAuth)
@router.get("/oauth/{provider}")
def oauth_login(request: Request, provider: str, next: str = "/"):
    if provider not in ("google", "facebook"):
        raise HTTPException(status_code=400, detail="Nhà cung cấp không hợp lệ")

    base_url = _get_base_url(request)
    redirect_url = f"{base_url}/auth/callback"
    res = supabase.auth.sign_in_with_oauth({
        "provider": provider,
        "options": {"redirect_to": redirect_url},
    })
    response = RedirectResponse(url=res.url)
    response.set_cookie(key="oauth_next", value=_safe_next_url(next), httponly=True, max_age=600, path="/")
    return response


@router.get("/callback", response_class=HTMLResponse)
def oauth_callback_page(request: Request):
    err_desc = request.query_params.get("error_description") or request.query_params.get("error")
    if err_desc:
        return RedirectResponse(url=f"/login?error={quote(err_desc)}", status_code=303)

    code = request.query_params.get("code")
    if code:
        try:
            res = supabase.auth.exchange_code_for_session({"auth_code": code})
            if res.user:
                _ensure_profile(
                    user_id=str(res.user.id),
                    email=res.user.email or "",
                    metadata=res.user.user_metadata or {},
                )
            target = _safe_next_url(request.cookies.get("oauth_next", "/"))
            response = RedirectResponse(url=target, status_code=303)
            set_auth_cookies(request, response, res.session.access_token, res.session.refresh_token or "")
            response.delete_cookie("oauth_next", path="/")
            return response
        except Exception:
            return RedirectResponse(
                url=f"/login?error={quote('Liên kết xác thực đã hết hạn, vui lòng đăng nhập lại.')}",
                status_code=303,
            )

    return templates.TemplateResponse(request=request, name="auth_callback.html")


@router.post("/set-session")
def set_session_cookie(request: Request, payload: SessionPayload):
    try:
        user_resp = supabase_admin.auth.get_user(payload.access_token)
        if user_resp and user_resp.user:
            _ensure_profile(
                user_id=str(user_resp.user.id),
                email=user_resp.user.email or "",
                metadata=user_resp.user.user_metadata or {},
            )
    except Exception:
        pass

    target = _safe_next_url(request.cookies.get("oauth_next", "/"))
    response = JSONResponse(content={"status": "ok", "redirect_to": target})
    set_auth_cookies(request, response, payload.access_token, payload.refresh_token)
    response.delete_cookie("oauth_next", path="/")
    return response


# 5. Đăng xuất (hỗ trợ cả GET và POST, xóa cache session trong RAM)
@router.api_route("/logout", methods=["GET", "POST"])
def logout(request: Request):
    if request.cookies.get("access_token"):
        invalidate_prefix("auth_session:")
    response = RedirectResponse(url="/login", status_code=303)
    clear_auth_cookies(response)
    return response