import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

import httpx


NTL_HOSTS = {
    "sandbox": "https://apisandbox.ntlogistics.vn",
    "production": "https://apiws.ntlogistics.vn",
}


class NTLClientError(Exception):
    def __init__(self, message: str, status_code: int = 400, raw: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.raw = raw or {}


class NTLClient:
    """
    Client giao tiếp chuẩn API v3 Nhất Tín Logistics:
    - Quản lý JWT Token (sign-in / refresh-token) lưu trên bảng carrier_connections
    - Tự động ghi log mọi request/response vào bảng api_call_logs
    """

    def __init__(self, supabase_admin, owner_id: Optional[str] = None, environment: Optional[str] = None):
        self.db = supabase_admin
        self.owner_id = owner_id
        self.preferred_env = environment

    def get_connection(self) -> Dict[str, Any]:
        """
        Ưu tiên lấy cấu hình kết nối riêng của Shop (owner_id),
        nếu Shop chưa cấu hình riêng thì fallback sang cấu hình tổng của hệ thống (owner_id IS NULL).
        """
        if self.owner_id:
            q = (
                self.db.table("carrier_connections")
                .select("*")
                .eq("carrier_code", "NTL")
                .eq("owner_id", self.owner_id)
                .eq("is_active", True)
            )
            if self.preferred_env:
                q = q.eq("environment", self.preferred_env)
            res = q.order("updated_at", desc=True).limit(1).execute()
            if res.data:
                return res.data[0]

        q_global = (
            self.db.table("carrier_connections")
            .select("*")
            .eq("carrier_code", "NTL")
            .is_("owner_id", "null")
            .eq("is_active", True)
        )
        if self.preferred_env:
            q_global = q_global.eq("environment", self.preferred_env)
        res_global = q_global.order("updated_at", desc=True).limit(1).execute()
        if res_global.data:
            return res_global.data[0]

        raise NTLClientError("Chưa cấu hình tài khoản kết nối API Nhất Tín Logistics.", status_code=400)

    def _log_api_call(
        self,
        *,
        endpoint: str,
        method: str,
        req_payload: Dict[str, Any],
        res_payload: Dict[str, Any],
        http_status: int,
        is_success: bool,
        duration_ms: int,
        error_message: str = "",
        bill_id: Optional[str] = None,
        bill_code: str = "",
    ) -> None:
        try:
            # Ẩn mật khẩu nếu log ở endpoint sign-in
            safe_req = dict(req_payload)
            if "password" in safe_req:
                safe_req["password"] = "******"

            self.db.table("api_call_logs").insert(
                {
                    "owner_id": self.owner_id,
                    "bill_id": bill_id,
                    "bill_code": bill_code,
                    "endpoint": f"{method} {endpoint}",
                    "http_method": method,
                    "request_payload": safe_req,
                    "response_payload": res_payload,
                    "http_status": http_status,
                    "is_success": is_success,
                    "error_message": error_message,
                    "duration_ms": duration_ms,
                }
            ).execute()
        except Exception:
            pass

    async def _sign_in(self, conn: Dict[str, Any]) -> str:
        base_url = conn.get("base_url") or NTL_HOSTS.get(conn.get("environment", "sandbox"))
        url = f"{base_url.rstrip('/')}/v1/auth/sign-in"
        payload = {
            "username": conn["username"],
            "password": conn["password_secret"],
        }

        t0 = time.perf_counter()
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(url, json=payload, headers={"Content-Type": "application/json"})
        duration_ms = int((time.perf_counter() - t0) * 1000)

        data = resp.json() if resp.content else {}
        ok = resp.status_code == 200 and data.get("success") is True
        self._log_api_call(
            endpoint="/v1/auth/sign-in",
            method="POST",
            req_payload=payload,
            res_payload=data,
            http_status=resp.status_code,
            is_success=ok,
            duration_ms=duration_ms,
            error_message="" if ok else data.get("message", "Đăng nhập API Nhất Tín thất bại"),
        )

        if not ok:
            raise NTLClientError(
                data.get("message", "Sai tài khoản hoặc mật khẩu API Nhất Tín."),
                status_code=resp.status_code,
                raw=data,
            )

        token_data = data.get("data") or {}
        jwt_token = token_data.get("jwt_token", "")
        refresh_token = token_data.get("refresh_token", "")
        expires_at = (datetime.now(timezone.utc) + timedelta(seconds=50)).isoformat()

        self.db.table("carrier_connections").update(
            {
                "access_token": jwt_token,
                "refresh_token": refresh_token,
                "token_expires_at": expires_at,
            }
        ).eq("id", conn["id"]).execute()

        conn["access_token"] = jwt_token
        conn["refresh_token"] = refresh_token
        return jwt_token

    async def _refresh_access_token(self, conn: Dict[str, Any]) -> str:
        refresh_token = conn.get("refresh_token")
        if not refresh_token:
            return await self._sign_in(conn)

        base_url = conn.get("base_url") or NTL_HOSTS.get(conn.get("environment", "sandbox"))
        url = f"{base_url.rstrip('/')}/v1/auth/refresh-token"
        payload = {"refresh_token": refresh_token}

        t0 = time.perf_counter()
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(url, json=payload, headers={"Content-Type": "application/json"})
        duration_ms = int((time.perf_counter() - t0) * 1000)

        data = resp.json() if resp.content else {}
        ok = resp.status_code == 200 and data.get("success") is True
        self._log_api_call(
            endpoint="/v1/auth/refresh-token",
            method="POST",
            req_payload=payload,
            res_payload=data,
            http_status=resp.status_code,
            is_success=ok,
            duration_ms=duration_ms,
            error_message="" if ok else data.get("message", "Refresh token thất bại"),
        )

        if not ok:
            # Nếu refresh_token hết hạn, tự động đăng nhập lại từ đầu
            return await self._sign_in(conn)

        token_data = data.get("data") or {}
        jwt_token = token_data.get("jwt_token", "")
        new_refresh = token_data.get("refresh_token") or refresh_token
        expires_at = (datetime.now(timezone.utc) + timedelta(seconds=50)).isoformat()

        self.db.table("carrier_connections").update(
            {
                "access_token": jwt_token,
                "refresh_token": new_refresh,
                "token_expires_at": expires_at,
            }
        ).eq("id", conn["id"]).execute()

        conn["access_token"] = jwt_token
        conn["refresh_token"] = new_refresh
        return jwt_token

    async def _ensure_token(self, conn: Dict[str, Any]) -> str:
        token = conn.get("access_token")
        exp_raw = conn.get("token_expires_at")
        if token and exp_raw:
            try:
                exp_dt = datetime.fromisoformat(exp_raw.replace("Z", "+00:00"))
                if exp_dt > datetime.now(timezone.utc) + timedelta(seconds=5):
                    return token
            except Exception:
                pass
        if conn.get("refresh_token"):
            return await self._refresh_access_token(conn)
        return await self._sign_in(conn)

    async def request(
        self,
        method: str,
        endpoint: str,
        payload: Optional[Dict[str, Any]] = None,
        params: Optional[Dict[str, Any]] = None,
        bill_id: Optional[str] = None,
        bill_code: str = "",
    ) -> Dict[str, Any]:
        conn = self.get_connection()
        base_url = (conn.get("base_url") or NTL_HOSTS.get(conn.get("environment", "sandbox"))).rstrip("/")
        url = f"{base_url}{endpoint}"
        token = await self._ensure_token(conn)

        async def _do_call(jwt_str: str):
            headers = {
                "Authorization": f"Bearer {jwt_str}",
                "Content-Type": "application/json",
            }
            t0 = time.perf_counter()
            async with httpx.AsyncClient(timeout=20.0) as client:
                if method.upper() == "GET":
                    resp = await client.get(url, params=params or payload, headers=headers)
                else:
                    resp = await client.post(url, json=payload or {}, headers=headers)
            ms = int((time.perf_counter() - t0) * 1000)
            return resp, ms

        resp, duration_ms = await _do_call(token)

        # Nếu gặp 401 Token hết hạn -> refresh token và gọi lại 1 lần
        if resp.status_code == 401:
            token = await self._refresh_access_token(conn)
            resp, duration_ms = await _do_call(token)

        data = resp.json() if resp.content else {}
        is_ok = resp.status_code == 200 and data.get("success", True) is True

        self._log_api_call(
            endpoint=endpoint,
            method=method.upper(),
            req_payload=payload or params or {},
            res_payload=data,
            http_status=resp.status_code,
            is_success=is_ok,
            duration_ms=duration_ms,
            error_message="" if is_ok else str(data.get("message", f"HTTP {resp.status_code}")),
            bill_id=bill_id,
            bill_code=bill_code,
        )

        if not is_ok:
            raise NTLClientError(
                data.get("message") or f"Lỗi gọi API Nhất Tín ({resp.status_code})",
                status_code=resp.status_code,
                raw=data,
            )
        return data

    # =========================================================================
    # CÁC NGHIỆP VỤ API VẬN ĐƠN CHUẨN NHẤT TÍN v3
    # =========================================================================

    async def test_connection(self) -> Dict[str, Any]:
        conn = self.get_connection()
        token = await self._sign_in(conn)
        return {
            "connected": bool(token),
            "environment": conn.get("environment"),
            "base_url": conn.get("base_url"),
            "partner_id": conn.get("partner_id"),
        }

    async def calculate_fee(self, fee_input: Dict[str, Any]) -> Dict[str, Any]:
        """
        POST /v3/bill/calc-fee
        Lưu ý: API tính giá dùng s_province_id, s_ward_id, r_province_id, r_ward_id
        """
        conn = self.get_connection()
        payload = {
            "weight": float(fee_input.get("weight", 0.5)),
            "width": float(fee_input.get("width", 0)),
            "length": float(fee_input.get("length", 0)),
            "height": float(fee_input.get("height", 0)),
            "payment_method_id": int(fee_input.get("payment_method_id", 10)),
            "cod_amount": float(fee_input.get("cod_amount", 0)),
            "cargo_value": float(fee_input.get("cargo_value", 0)),
            "s_province_id": str(fee_input["s_province_code"]),
            "s_ward_id": str(fee_input["s_ward_code"]),
            "r_province_id": str(fee_input["r_province_code"]),
            "r_ward_id": str(fee_input["r_ward_code"]),
        }
        if conn.get("partner_id") and str(conn["partner_id"]).isdigit():
            payload["partner_id"] = int(conn["partner_id"])
        if fee_input.get("service_id"):
            payload["service_id"] = int(fee_input["service_id"])

        return await self.request("POST", "/v3/bill/calc-fee", payload=payload)

    async def create_bill(self, bill_payload: Dict[str, Any], bill_id: Optional[str] = None) -> Dict[str, Any]:
        """
        POST /v3/bill/create
        """
        return await self.request("POST", "/v3/bill/create", payload=bill_payload, bill_id=bill_id)

    async def update_bill(self, update_payload: Dict[str, Any], bill_id: Optional[str] = None, bill_code: str = "") -> Dict[str, Any]:
        """
        POST /v3/bill/update (Chỉ áp dụng khi đơn ở trạng thái 1 hoặc 2)
        """
        return await self.request("POST", "/v3/bill/update", payload=update_payload, bill_id=bill_id, bill_code=bill_code)

    async def cancel_bill(self, bill_code: str, reason: str = "", bill_id: Optional[str] = None) -> Dict[str, Any]:
        """
        POST /v3/bill/cancel
        """
        payload = {"bill_code": bill_code, "reason": reason}
        return await self.request("POST", "/v3/bill/cancel", payload=payload, bill_id=bill_id, bill_code=bill_code)

    async def return_bill(self, bill_code: str, reason: str = "", bill_id: Optional[str] = None) -> Dict[str, Any]:
        """
        POST /v3/bill/return
        """
        payload = {"bill_code": bill_code, "reason": reason}
        return await self.request("POST", "/v3/bill/return", payload=payload, bill_id=bill_id, bill_code=bill_code)

    async def track_bill(self, bill_code: str, bill_id: Optional[str] = None) -> Dict[str, Any]:
        """
        GET /v3/bill/tracking
        """
        return await self.request("GET", "/v3/bill/tracking", params={"bill_code": bill_code}, bill_id=bill_id, bill_code=bill_code)