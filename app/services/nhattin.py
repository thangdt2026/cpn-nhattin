import math
import random
import string
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
import httpx
from app.database import supabase_admin

# Phân vùng 34 tỉnh/thành mới theo Bảng giá Dịch vụ Tiết kiệm của chủ App
PROVINCE_REGION_MAP: Dict[str, Tuple[str, int, str]] = {
    # Miền Bắc 1 (MB - nhóm 1)
    "bắc ninh": ("MB", 1, "Miền Bắc 1"),
    "hà nội": ("MB", 1, "Miền Bắc 1"),
    "hải phòng": ("MB", 1, "Miền Bắc 1"),
    "hưng yên": ("MB", 1, "Miền Bắc 1"),
    "lạng sơn": ("MB", 1, "Miền Bắc 1"),
    "ninh bình": ("MB", 1, "Miền Bắc 1"),
    "phú thọ": ("MB", 1, "Miền Bắc 1"),
    "quảng ninh": ("MB", 1, "Miền Bắc 1"),
    "thái nguyên": ("MB", 1, "Miền Bắc 1"),
    "nghệ an": ("MB", 1, "Miền Bắc 1"),
    "thanh hóa": ("MB", 1, "Miền Bắc 1"),
    "thanh hoá": ("MB", 1, "Miền Bắc 1"),
    "hà tĩnh": ("MB", 1, "Miền Bắc 1"),

    # Miền Bắc 2 (MB - nhóm 2)
    "tuyên quang": ("MB", 2, "Miền Bắc 2"),
    "lào cai": ("MB", 2, "Miền Bắc 2"),
    "lai châu": ("MB", 2, "Miền Bắc 2"),
    "điện biên": ("MB", 2, "Miền Bắc 2"),
    "sơn la": ("MB", 2, "Miền Bắc 2"),
    "cao bằng": ("MB", 2, "Miền Bắc 2"),

    # Miền Trung 1 (MT - nhóm 1)
    "đà nẵng": ("MT", 1, "Miền Trung 1"),
    "huế": ("MT", 1, "Miền Trung 1"),
    "thừa thiên huế": ("MT", 1, "Miền Trung 1"),
    "khánh hòa": ("MT", 1, "Miền Trung 1"),
    "khánh hoà": ("MT", 1, "Miền Trung 1"),
    "quảng ngãi": ("MT", 1, "Miền Trung 1"),
    "quảng trị": ("MT", 1, "Miền Trung 1"),

    # Miền Trung 2 (MT - nhóm 2)
    "đắk lắk": ("MT", 2, "Miền Trung 2"),
    "đăk lăk": ("MT", 2, "Miền Trung 2"),
    "gia lai": ("MT", 2, "Miền Trung 2"),

    # Miền Nam 1 (MN - nhóm 1)
    "hồ chí minh": ("MN", 1, "Miền Nam 1"),
    "đồng nai": ("MN", 1, "Miền Nam 1"),
    "tây ninh": ("MN", 1, "Miền Nam 1"),
    "đồng tháp": ("MN", 1, "Miền Nam 1"),
    "vĩnh long": ("MN", 1, "Miền Nam 1"),
    "cần thơ": ("MN", 1, "Miền Nam 1"),

    # Miền Nam 2 (MN - nhóm 2)
    "an giang": ("MN", 2, "Miền Nam 2"),
    "cà mau": ("MN", 2, "Miền Nam 2"),
    "lâm đồng": ("MN", 2, "Miền Nam 2"),
}

DEFAULT_PRICING_CONFIG: Dict[str, Any] = {
    "id": "default",
    "service_id": 91,
    "service_name": "Chuyển phát Tiết kiệm",
    "volumetric_divisor": 5000,
    "base_weight_kg": 10.0,
    "round_step_kg": 0.5,
    "noi_tinh_base": 45000,
    "noi_mien_1_base": 50000,
    "noi_mien_2_base": 55000,
    "can_mien_1_base": 60000,
    "can_mien_2_base": 65000,
    "lien_mien_1_base": 70000,
    "lien_mien_2_base": 75000,
    "noi_tinh_step": 3000,
    "noi_mien_1_step": 3500,
    "noi_mien_2_step": 3500,
    "can_mien_1_step": 4000,
    "can_mien_2_step": 4000,
    "lien_mien_1_step": 4000,
    "lien_mien_2_step": 5000,
    "suburban_surcharge_pct": 10.0,
    "cod_free_limit": 10000000,
    "cod_fee_pct": 0.3,
    "insurance_fee_pct": 0.5,
    "insurance_min_fee": 5000,
    "return_doc_fee": 15000,
    "vat_pct": 0.0,
}


def _normalize_province(name: str) -> str:
    s = (name or "").strip().lower()
    for prefix in ("thành phố ", "tp. ", "tp ", "tỉnh "):
        if s.startswith(prefix):
            s = s[len(prefix):].strip()
    return s


def _lookup_region(province_name: str) -> Tuple[str, int, str]:
    norm = _normalize_province(province_name)
    if norm in PROVINCE_REGION_MAP:
        return PROVINCE_REGION_MAP[norm]
    for key, val in PROVINCE_REGION_MAP.items():
        if key in norm or norm in key:
            return val
    return ("MN", 1, "Miền Nam 1")


def _is_suburban_ward(ward_name: str) -> bool:
    """Theo bảng giá: Phường thuộc Tỉnh/TP = Nội thành; Xã thuộc Tỉnh/TP = Ngoại thành (+10%)."""
    w = (ward_name or "").strip().lower()
    return w.startswith("xã ") or w.startswith("x.")


class NhatTinService:
    """
    - Tính cước: Luôn dùng Bảng giá chung của chủ App (public.pricing_configs).
    - Đồng bộ vận đơn: Đẩy đơn qua tài khoản Nhất Tín của chủ App (public.carrier_connections).
    """

    def get_pricing_config(self) -> Dict[str, Any]:
        try:
            res = (
                supabase_admin.table("pricing_configs")
                .select("promo_badge, promo_title, promo_desc, promo_icon, promo_is_active")
                .limit(1)
                .execute()
            )
            if res.data:
                merged = dict(DEFAULT_PRICING_CONFIG)
                merged.update(res.data[0])
                return merged
        except Exception:
            pass
        return dict(DEFAULT_PRICING_CONFIG)

    def get_active_connection(self, owner_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Lấy cấu hình kết nối Nhất Tín dùng chung của chủ App."""
        try:
            res = (
                supabase_admin.table("carrier_connections")
                .select("*")
                .eq("carrier_code", "NTL")
                .eq("is_active", True)
                .order("updated_at", desc=True)
                .limit(1)
                .execute()
            )
            return res.data[0] if res.data else None
        except Exception:
            return None

    def log_api_call(
        self,
        owner_id: str,
        endpoint: str,
        request_payload: Dict[str, Any],
        response_payload: Dict[str, Any],
        http_status: int = 200,
        is_success: bool = True,
        bill_id: Optional[str] = None,
        bill_code: str = "",
        error_message: str = "",
        duration_ms: int = 0,
    ) -> None:
        try:
            supabase_admin.table("api_call_logs").insert({
                "owner_id": owner_id,
                "bill_id": bill_id,
                "bill_code": bill_code,
                "carrier_code": "NTL",
                "endpoint": endpoint,
                "http_method": "POST",
                "request_payload": request_payload,
                "response_payload": response_payload,
                "http_status": http_status,
                "is_success": is_success,
                "error_message": error_message,
                "duration_ms": duration_ms,
            }).execute()
        except Exception:
            pass

    @staticmethod
    def compute_chargeable_weight(
        weight_gram: int,
        length_cm: float,
        width_cm: float,
        height_cm: float,
        divisor: int = 5000,
    ) -> Dict[str, float]:
        actual_kg = max(0.05, round(float(weight_gram or 0) / 1000.0, 3))
        l_cm = float(length_cm or 0)
        w_cm = float(width_cm or 0)
        h_cm = float(height_cm or 0)
        div = int(divisor or 5000)
        dim_kg = round((l_cm * w_cm * h_cm) / div, 3) if (l_cm > 0 and w_cm > 0 and h_cm > 0) else 0.0
        chargeable_kg = max(actual_kg, dim_kg)
        return {
            "actual_kg": actual_kg,
            "dimension_kg": dim_kg,
            "chargeable_kg": chargeable_kg,
        }

    def _resolve_route_tier(self, params: Dict[str, Any], cfg: Dict[str, Any]) -> Dict[str, Any]:
        s_code = str(params.get("s_province_code") or "").strip()
        r_code = str(params.get("r_province_code") or "").strip()
        s_name = str(params.get("s_province_name") or "").strip()
        r_name = str(params.get("r_province_name") or "").strip()

        is_same_province = (s_code and r_code and s_code == r_code) or (
            _normalize_province(s_name) != "" and _normalize_province(s_name) == _normalize_province(r_name)
        )

        s_region, _, _ = _lookup_region(s_name)
        r_region, r_group, r_region_label = _lookup_region(r_name)

        if is_same_province:
            return {
                "zone_key": "noi_tinh",
                "zone_label": "Nội Tỉnh",
                "base_fee": float(cfg["noi_tinh_base"]),
                "step_fee": float(cfg["noi_tinh_step"]),
                "lead_days": 2,
                "lead_text": "1 - 2 ngày",
            }

        if s_region == r_region:
            if r_group == 1:
                return {
                    "zone_key": "noi_mien_1",
                    "zone_label": f"Nội Miền 1 ({r_region_label})",
                    "base_fee": float(cfg["noi_mien_1_base"]),
                    "step_fee": float(cfg["noi_mien_1_step"]),
                    "lead_days": 2,
                    "lead_text": "1 - 2 ngày",
                }
            return {
                "zone_key": "noi_mien_2",
                "zone_label": f"Nội Miền 2 ({r_region_label})",
                "base_fee": float(cfg["noi_mien_2_base"]),
                "step_fee": float(cfg["noi_mien_2_step"]),
                "lead_days": 3,
                "lead_text": "2 - 3 ngày",
            }

        # Cận miền: Bắc <-> Trung hoặc Trung <-> Nam
        is_adjacent = {s_region, r_region} in ({"MB", "MT"}, {"MT", "MN"})
        if is_adjacent:
            if r_group == 1:
                return {
                    "zone_key": "can_mien_1",
                    "zone_label": f"Cận Miền 1 ({r_region_label})",
                    "base_fee": float(cfg["can_mien_1_base"]),
                    "step_fee": float(cfg["can_mien_1_step"]),
                    "lead_days": 4,
                    "lead_text": "3 - 4 ngày",
                }
            return {
                "zone_key": "can_mien_2",
                "zone_label": f"Cận Miền 2 ({r_region_label})",
                "base_fee": float(cfg["can_mien_2_base"]),
                "step_fee": float(cfg["can_mien_2_step"]),
                "lead_days": 5,
                "lead_text": "4 - 5 ngày",
            }

        # Liên miền: Bắc <-> Nam
        if r_group == 1:
            return {
                "zone_key": "lien_mien_1",
                "zone_label": f"Liên Miền 1 ({r_region_label})",
                "base_fee": float(cfg["lien_mien_1_base"]),
                "step_fee": float(cfg["lien_mien_1_step"]),
                "lead_days": 5,
                "lead_text": "4 - 5 ngày",
            }
        return {
            "zone_key": "lien_mien_2",
            "zone_label": f"Liên Miền 2 ({r_region_label})",
            "base_fee": float(cfg["lien_mien_2_base"]),
            "step_fee": float(cfg["lien_mien_2_step"]),
            "lead_days": 6,
            "lead_text": "5 - 6 ngày",
        }

    async def calculate_fees(
        self,
        owner_id: str,
        params: Dict[str, Any],
        active_services: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        cfg = self.get_pricing_config()
        conn = self.get_active_connection()
        has_live_creds = bool(conn and conn.get("access_token") and conn.get("partner_id"))

        weights = self.compute_chargeable_weight(
            weight_gram=int(params.get("weight_gram") or 500),
            length_cm=float(params.get("length_cm") or 0),
            width_cm=float(params.get("width_cm") or 0),
            height_cm=float(params.get("height_cm") or 0),
            divisor=int(cfg.get("volumetric_divisor") or 5000),
        )

        tier = self._resolve_route_tier(params, cfg)
        charge_kg = weights["chargeable_kg"]
        base_limit_kg = float(cfg.get("base_weight_kg") or 10.0)
        round_step = float(cfg.get("round_step_kg") or 0.5)

        # Cước cơ bản + nấc trên 10kg (làm tròn lên 0.5kg)
        raw_main_fee = tier["base_fee"]
        billed_kg = charge_kg
        if charge_kg > base_limit_kg:
            excess_kg = charge_kg - base_limit_kg
            steps = math.ceil(round(excess_kg / round_step, 6))
            billed_kg = base_limit_kg + (steps * round_step)
            raw_main_fee += (steps * round_step) * tier["step_fee"]

        # Phụ phí ngoại thành (+10% cước chính nếu nơi lấy hoặc giao là Xã)
        is_suburban = _is_suburban_ward(params.get("s_ward_name", "")) or _is_suburban_ward(params.get("r_ward_name", ""))
        suburban_fee = round(raw_main_fee * (float(cfg.get("suburban_surcharge_pct") or 0) / 100.0)) if is_suburban else 0
        main_fee_before_vat = raw_main_fee + suburban_fee

        # VAT nếu chủ app bật > 0%
        vat_pct = float(cfg.get("vat_pct") or 0)
        vat_amount = round(main_fee_before_vat * (vat_pct / 100.0)) if vat_pct > 0 else 0
        main_fee = int(round(main_fee_before_vat + vat_amount))

        # Phí thu hộ COD: đến 10 triệu miễn phí, trên 10 triệu thu 0.3% tổng COD
        cod_amount = float(params.get("cod_amount") or 0)
        cod_free_limit = float(cfg.get("cod_free_limit") or 10000000)
        cod_fee_pct = float(cfg.get("cod_fee_pct") or 0.3)
        cod_fee = int(round(cod_amount * (cod_fee_pct / 100.0))) if cod_amount > cod_free_limit else 0

        # Bảo hiểm / Khai giá: 0.5% giá trị khai giá, tối thiểu 5.000đ
        cargo_value = float(params.get("cargo_value") or 0)
        ins_pct = float(cfg.get("insurance_fee_pct") or 0.5)
        ins_min = float(cfg.get("insurance_min_fee") or 5000)
        insurr_fee = int(max(ins_min, round(cargo_value * (ins_pct / 100.0)))) if cargo_value > 0 else 0

        # Thu hồi chứng từ: 15.000đ / vận đơn
        return_doc_fee = int(round(float(cfg.get("return_doc_fee") or 15000))) if int(params.get("is_return_doc") or 0) == 1 else 0
        install_fee = 20000 if int(params.get("is_installation") or 0) == 1 else 0
        other_fee = return_doc_fee + install_fee

        total_fee = main_fee + cod_fee + insurr_fee + other_fee
        lead_days = tier["lead_days"] + (1 if is_suburban else 0)
        expected_dt = datetime.now(timezone.utc) + timedelta(days=lead_days)

        # Chỉ dùng Dịch vụ Tiết kiệm (91) theo yêu cầu chủ app
        tk_service = next(
            (s for s in active_services if int(s.get("service_id", 0)) == 91),
            {"service_id": 91, "service_code": "TK", "name": cfg.get("service_name", "Chuyển phát Tiết kiệm")},
        )

        quote_item = {
            "service_id": int(tk_service.get("service_id") or 91),
            "service_code": tk_service.get("service_code") or "TK",
            "service_name": tk_service.get("name") or "Chuyển phát Tiết kiệm",
            "zone_label": tier["zone_label"] + (" • Ngoại thành (+10%)" if is_suburban else " • Nội thành"),
            "billed_kg": billed_kg,
            "main_fee": main_fee,
            "suburban_fee": suburban_fee,
            "cod_fee": cod_fee,
            "insurr_fee": insurr_fee,
            "other_fee": other_fee,
            "total_fee": total_fee,
            "lead_time_text": f"{lead_days - 1}-{lead_days} ngày" if lead_days > 1 else "1-2 ngày",
            "expected_at": expected_dt.isoformat(),
        }

        weights["billed_kg"] = billed_kg
        return {
            "is_mock": not has_live_creds,
            "pricing_source": "app_master_tariff",
            "weights": weights,
            "services": [quote_item],
        }

    async def create_waybill(
        self,
        owner_id: str,
        order_data: Dict[str, Any],
        active_services: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        conn = self.get_active_connection()
        has_live_creds = bool(conn and conn.get("access_token") and conn.get("partner_id"))
        quotes = await self.calculate_fees(owner_id, order_data, active_services)
        matched = quotes["services"][0]

        # Nếu lưu nháp hoặc chủ App chưa cấu hình Token Nhất Tín -> tạo mã nội bộ
        if order_data.get("is_draft") or not has_live_creds:
            prefix = "DRF" if order_data.get("is_draft") else "NTL"
            date_part = datetime.now().strftime("%y%m%d")
            rand_part = "".join(random.choices(string.digits, k=6))
            bill_code = f"{prefix}{date_part}{rand_part}"

            mock_response = {
                "mode": "draft" if order_data.get("is_draft") else "local_tariff",
                "bill_code": bill_code,
                "service_id": matched["service_id"],
                "fee_breakdown": matched,
            }
            return {
                "is_mock": True,
                "carrier_sync_status": "pending",
                "bill_id": 0,
                "bill_code": bill_code,
                "weights": quotes["weights"],
                "quote": matched,
                "endpoint": "local://app/bill/create",
                "request_payload": order_data,
                "response_payload": mock_response,
            }

        # Đẩy đơn qua tài khoản Nhất Tín của chủ App
        base_url = str(conn["base_url"]).rstrip("/")
        endpoint = f"{base_url}/v1/bill/create"
        headers = {
            "Authorization": f"Bearer {conn['access_token']}",
            "Content-Type": "application/json",
        }
        t0 = time.perf_counter()
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(endpoint, json=order_data, headers=headers)
            duration_ms = int((time.perf_counter() - t0) * 1000)
            raw = resp.json()
            if not resp.is_success:
                self.log_api_call(
                    owner_id=owner_id,
                    endpoint=endpoint,
                    request_payload=order_data,
                    response_payload=raw,
                    http_status=resp.status_code,
                    is_success=False,
                    error_message=str(raw.get("message") or resp.text),
                    duration_ms=duration_ms,
                )
                resp.raise_for_status()

            return {
                "is_mock": False,
                "carrier_sync_status": "synced",
                "bill_id": int(raw.get("bill_id") or 0),
                "bill_code": str(raw.get("bill_code") or ""),
                "weights": quotes["weights"],
                "quote": matched,
                "endpoint": endpoint,
                "request_payload": order_data,
                "response_payload": raw,
                "duration_ms": duration_ms,
            }


nhattin_service = NhatTinService()