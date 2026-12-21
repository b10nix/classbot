from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from api.auth import MiniAppPrincipal, get_current_user
from database.db import get_db, get_shared_db
from handlers.academic.academic import _get_timetable_query_majors
from services.finance_service import build_major_filter
from services.major_service import normalize_major
from services.miniapp_service import get_major_integration, get_or_create_miniapp_profile

router = APIRouter(prefix="/api/campus", tags=["campus"])


class CheckInPayload(BaseModel):
    pin_code: str = Field(..., pattern=r"^\d{6}$")


@router.get("/wifi")
async def list_wifi(principal: MiniAppPrincipal = Depends(get_current_user)):
    db = get_shared_db()
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    rows = await db.wifi_networks.find({}).to_list(length=50)
    return {
        "networks": [
            {"ssid": str(r.get("ssid") or ""), "password": str(r.get("password") or "")}
            for r in rows
        ]
    }


@router.get("/timetable")
async def get_timetable(principal: MiniAppPrincipal = Depends(get_current_user)):
    shared = get_shared_db()
    if shared is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    profile = await get_or_create_miniapp_profile(shared, principal)
    major = normalize_major(profile.get("selected_major"))
    if not major:
        raise HTTPException(status_code=403, detail="Major registration required.")
    integration = await get_major_integration(shared, major)
    if not integration or not integration["features"].get("timetable"):
        raise HTTPException(status_code=403, detail="Timetable not enabled for this major.")
    db = get_db(major=major)
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    docs = await db.timetable.find({"major": {"$in": _get_timetable_query_majors(major)}}).to_list(length=100)
    return {
        "major": major.upper(),
        "days": [
            {"day": d.get("day"), "periods": d.get("periods") or []}
            for d in docs
        ],
    }


@router.get("/tasks")
async def get_tasks(principal: MiniAppPrincipal = Depends(get_current_user)):
    shared = get_shared_db()
    if shared is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    profile = await get_or_create_miniapp_profile(shared, principal)
    major = normalize_major(profile.get("selected_major"))
    if not major:
        raise HTTPException(status_code=403, detail="Major registration required.")
    db = get_db(major=major)
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    docs = await db.tasks.find({}).sort("target_dt", 1).to_list(length=100)
    return {
        "items": [
            {
                "id": str(d.get("short_id") or d.get("_id")),
                "type": d.get("type", "task"),
                "subject": d.get("subject", ""),
                "title": d.get("content", ""),
                "due": d.get("date_str", ""),
            }
            for d in docs
        ]
    }


@router.post("/attendance/checkin")
async def attendance_checkin(
    payload: CheckInPayload,
    principal: MiniAppPrincipal = Depends(get_current_user),
):
    shared = get_shared_db()
    if shared is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    profile = await get_or_create_miniapp_profile(shared, principal)
    if profile.get("verification_status") != "verified":
        raise HTTPException(status_code=403, detail="Verified student registration required for roll call.")
    major = normalize_major(profile.get("selected_major"))
    if not major:
        raise HTTPException(status_code=403, detail="Major required.")
    db = get_db(major=major)
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    rec = await db.attendance_records.find_one(
        {"$and": [build_major_filter(major), {"pin_code": payload.pin_code, "status": "active"}]}
    )
    if not rec:
        raise HTTPException(status_code=404, detail="Invalid or closed attendance PIN.")
    await db.attendance_records.update_one(
        {"_id": rec["_id"]},
        {"$addToSet": {"present_users": int(principal.telegram_user_id)}},
    )
    return {"ok": True, "date": rec.get("date")}
