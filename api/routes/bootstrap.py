from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from api.auth import MiniAppPrincipal, get_current_user
from database.db import get_shared_db
from services.miniapp_service import (
    ensure_miniapp_indexes,
    get_major_integration,
    get_or_create_miniapp_profile,
    list_major_integrations,
    register_miniapp_major,
)
from utils.auth import is_super_admin
from utils.constants import VIP_USERS
import re

router = APIRouter(prefix="/api", tags=["bootstrap"])


class RegisterMajorPayload(BaseModel):
    major: str = Field(..., min_length=1, max_length=20)
    semester: int = Field(..., ge=1, le=12)
    roll: str = Field(..., min_length=1, max_length=40)


class NicknamePayload(BaseModel):
    nickname: str = Field(..., min_length=1, max_length=15)


@router.get("/bootstrap")
async def bootstrap(principal: MiniAppPrincipal = Depends(get_current_user)):
    db = get_shared_db()
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    await ensure_miniapp_indexes(db)
    profile = await get_or_create_miniapp_profile(db, principal)
    all_integrations = await list_major_integrations(db)
    user_integration = await get_major_integration(db, profile.get("selected_major"))
    maint_doc = await db.settings.find_one({"type": "maintenance_mode"})
    total_posts = await db.published_posts.count_documents({})
    with_msg = await db.published_posts.count_documents({"msg": {"$exists": True, "$ne": ""}})
    return {
        "user": profile,
        "integration": user_integration,
        "all_integrations": all_integrations,
        "maintenance_mode": bool((maint_doc or {}).get("enabled", False)),
        "data_mode": "live",
        "retention": {
            "total_records": int(total_posts),
            "displayable_records": int(with_msg),
            "legacy_without_text": max(0, int(total_posts) - int(with_msg)),
        },
    }


@router.post("/profile/register")
async def profile_register(
    payload: RegisterMajorPayload,
    principal: MiniAppPrincipal = Depends(get_current_user),
):
    db = get_shared_db()
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    try:
        profile = await register_miniapp_major(
            db, principal, major=payload.major, semester=payload.semester, roll=payload.roll
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    all_integrations = await list_major_integrations(db)
    user_integration = await get_major_integration(db, profile.get("selected_major"))
    return {
        "user": profile,
        "integration": user_integration,
        "all_integrations": all_integrations,
        "maintenance_mode": False,
        "data_mode": "live",
    }


@router.post("/profile/nickname")
async def profile_nickname(
    payload: NicknamePayload,
    principal: MiniAppPrincipal = Depends(get_current_user),
):
    db = get_shared_db()
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    uid = int(principal.telegram_user_id)
    new_nick = payload.nickname.strip()[:15]
    if not new_nick:
        raise HTTPException(status_code=400, detail="Nickname cannot be blank.")
    user_data = await db.user_settings.find_one({"user_id": uid})
    is_vip = (uid in VIP_USERS) or is_super_admin(uid)
    if not is_vip and user_data and user_data.get("nick_changed", False):
        raise HTTPException(status_code=403, detail="Nickname change quota already used.")

    escaped = re.escape(new_nick)
    conflict = await db.user_settings.find_one({
        "$or": [
            {"nickname": {"$regex": f"^{escaped}$", "$options": "i"}},
            {"emoji": {"$regex": f"^{escaped}$", "$options": "i"}},
        ],
        "user_id": {"$ne": uid},
    })
    if conflict:
        raise HTTPException(status_code=409, detail="This identity is already taken.")

    await db.user_settings.update_one(
        {"user_id": uid},
        {"$set": {"nickname": new_nick, "emoji": new_nick, "nick_changed": True}},
        upsert=True,
    )
    return {"nickname": new_nick, "nick_changed": True}


@router.delete("/profile/nickname")
async def profile_nickname_reset(principal: MiniAppPrincipal = Depends(get_current_user)):
    db = get_shared_db()
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    await db.user_settings.update_one(
        {"user_id": int(principal.telegram_user_id)},
        {"$unset": {"nickname": "", "emoji": "", "nick_changed": ""}},
    )
    return {"nickname": None, "nick_changed": False}


@router.get("/notifications")
async def list_notifications(principal: MiniAppPrincipal = Depends(get_current_user)):
    db = get_shared_db()
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    rows = await db.miniapp_notifications.find(
        {"user_id": int(principal.telegram_user_id)}
    ).sort("created_at", -1).to_list(length=50)
    return {
        "items": [
            {
                "id": str(r.get("_id")),
                "category": r.get("category", "system"),
                "title": r.get("title", ""),
                "desc": r.get("desc", ""),
                "time": "",
                "unread": bool(r.get("unread", False)),
                "post_id": r.get("post_id"),
            }
            for r in rows
        ]
    }


@router.post("/notifications/{notif_id}/read")
async def mark_notification_read(
    notif_id: str,
    principal: MiniAppPrincipal = Depends(get_current_user),
):
    db = get_shared_db()
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    from bson import ObjectId
    filt = {"user_id": int(principal.telegram_user_id)}
    filt["_id"] = ObjectId(notif_id) if ObjectId.is_valid(notif_id) else notif_id
    await db.miniapp_notifications.update_one(filt, {"$set": {"unread": False}})
    return {"ok": True}


@router.post("/notifications/read-all")
async def mark_all_notifications_read(principal: MiniAppPrincipal = Depends(get_current_user)):
    db = get_shared_db()
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    await db.miniapp_notifications.update_many(
        {"user_id": int(principal.telegram_user_id), "unread": True},
        {"$set": {"unread": False}},
    )
    return {"ok": True}
