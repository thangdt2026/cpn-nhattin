import os
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from app.database import supabase_admin
from app.dependencies import get_current_user

router = APIRouter()


class PushSubPayload(BaseModel):
    endpoint: str
    keys: dict


@router.get("/api/notifications/vapid-public-key")
async def get_vapid_key():
    return {"public_key": os.getenv("VAPID_PUBLIC_KEY", "")}


@router.post("/api/notifications/subscribe")
def subscribe_push(payload: PushSubPayload, request: Request, user: dict = Depends(get_current_user)):
    supabase_admin.table("push_subscriptions").upsert(
        {
            "user_id": str(user["id"]),
            "endpoint": payload.endpoint,
            "p256dh": payload.keys.get("p256dh", ""),
            "auth": payload.keys.get("auth", ""),
            "user_agent": request.headers.get("user-agent", "")[:250],
        },
        on_conflict="endpoint",
    ).execute()
    return {"ok": True}


@router.get("/api/notifications")
def list_notifications(user: dict = Depends(get_current_user)):
    res = (
        supabase_admin.table("notifications")
        .select("*")
        .eq("user_id", str(user["id"]))
        .order("created_at", desc=True)
        .limit(30)
        .execute()
    )
    items = res.data or []
    unread = sum(1 for x in items if not x.get("is_read"))
    return {"items": items, "unread_count": unread}


@router.post("/api/notifications/read-all")
def mark_all_read(user: dict = Depends(get_current_user)):
    supabase_admin.table("notifications").update({"is_read": True}).eq("user_id", str(user["id"])).eq("is_read", False).execute()
    return {"ok": True}