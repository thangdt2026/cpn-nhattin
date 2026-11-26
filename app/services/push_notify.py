import json
import os
from typing import Optional
from pywebpush import webpush, WebPushException
from app.database import supabase_admin

VAPID_PRIVATE_KEY = os.getenv("VAPID_PRIVATE_KEY", "")
VAPID_PUBLIC_KEY = os.getenv("VAPID_PUBLIC_KEY", "")
VAPID_SUBJECT = os.getenv("VAPID_SUBJECT", "mailto:admin@tllogistics.vn")


def notify_user_bill_event(
    user_id: str,
    title: str,
    body: str,
    bill_code: str = "",
    bill_id: Optional[str] = None,
    url: str = "/waybills",
) -> None:
    """Lưu thông báo vào DB (Realtime in-app) và bắn Web Push ra điện thoại Android/iOS."""
    try:
        supabase_admin.table("notifications").insert({
            "user_id": str(user_id),
            "bill_id": bill_id,
            "bill_code": bill_code,
            "title": title,
            "body": body,
            "url": url,
        }).execute()
    except Exception:
        pass

    if not (VAPID_PRIVATE_KEY and VAPID_PUBLIC_KEY):
        return

    try:
        subs_res = (
            supabase_admin.table("push_subscriptions")
            .select("id, endpoint, p256dh, auth")
            .eq("user_id", str(user_id))
            .execute()
        )
        payload = json.dumps({
            "title": title,
            "body": body,
            "url": url,
            "bill_code": bill_code,
        }, ensure_ascii=False)

        for sub in (subs_res.data or []):
            try:
                webpush(
                    subscription_info={
                        "endpoint": sub["endpoint"],
                        "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]},
                    },
                    data=payload,
                    vapid_private_key=VAPID_PRIVATE_KEY,
                    vapid_claims={"sub": VAPID_SUBJECT},
                )
            except WebPushException as ex:
                # Xóa token nếu thiết bị đã gỡ cài đặt hoặc thu hồi quyền
                if ex.response is not None and ex.response.status_code in (404, 410):
                    supabase_admin.table("push_subscriptions").delete().eq("id", sub["id"]).execute()
    except Exception:
        pass