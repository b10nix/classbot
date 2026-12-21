from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from api.auth import MiniAppPrincipal, get_current_user, require_owner
from database.db import get_shared_db
from handlers.social.reactions import ZERO_COUNTS
from services.audit_service import log_audit
from services.major_service import normalize_major
from services.miniapp_service import list_major_integrations

router = APIRouter(prefix="/api/owner", tags=["owner"])


class IntegrationTogglePayload(BaseModel):
    integration_mode: str = Field(..., pattern="^(full|confession_only)$")


class MaintenancePayload(BaseModel):
    enabled: bool


@router.get("/overview")
async def owner_overview(principal: MiniAppPrincipal = Depends(get_current_user)):
    require_owner(principal)
    db = get_shared_db()
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    integrations = await list_major_integrations(db)
    ec_roles = await db.ec_roles.find({}).to_list(length=200)
    routes = await db.group_routes.find({}).to_list(length=100)
    pending = await db.pending_posts.find({}).to_list(length=100)
    maint = await db.settings.find_one({"type": "maintenance_mode"})
    return {
        "integrations": integrations,
        "ec_roles": [
            {
                "id": str(r.get("_id")),
                "user_id": r.get("user_id"),
                "nickname": r.get("nickname"),
                "major": str(r.get("major") or "").upper(),
                "active": r.get("active", True) is not False,
            }
            for r in ec_roles
        ],
        "group_routes": [
            {
                "id": str(r.get("_id")),
                "group_id": str(r.get("group_id") or ""),
                "primary_major": r.get("primary_major"),
                "majors": r.get("majors") or [],
            }
            for r in routes
        ],
        "pending_count": len(pending),
        "maintenance_mode": bool((maint or {}).get("enabled", False)),
    }


@router.put("/integrations/{major}")
async def update_major_integration(
    major: str,
    payload: IntegrationTogglePayload,
    principal: MiniAppPrincipal = Depends(get_current_user),
):
    require_owner(principal)
    norm = normalize_major(major)
    if not norm:
        raise HTTPException(status_code=400, detail="Invalid major code.")
    db = get_shared_db()
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    await db.major_integrations.update_one(
        {"major": norm},
        {"$set": {"major": norm, "integration_mode": payload.integration_mode, "updated_by": principal.telegram_user_id}},
        upsert=True,
    )
    await log_audit(
        db,
        major=norm,
        actor_id=principal.telegram_user_id,
        action="owner_integration_update",
        entity_type="major_integration",
        entity_id=norm,
        details={"integration_mode": payload.integration_mode},
    )
    return {"major": norm.upper(), "integration_mode": payload.integration_mode}


@router.put("/maintenance")
async def set_maintenance_mode(
    payload: MaintenancePayload,
    principal: MiniAppPrincipal = Depends(get_current_user),
):
    require_owner(principal)
    db = get_shared_db()
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    await db.settings.update_one(
        {"type": "maintenance_mode"},
        {"$set": {"type": "maintenance_mode", "enabled": payload.enabled}},
        upsert=True,
    )
    await log_audit(
        db,
        major="all",
        actor_id=principal.telegram_user_id,
        action="maintenance_mode_toggle",
        entity_type="settings",
        details={"enabled": payload.enabled},
    )
    return {"enabled": payload.enabled}


@router.get("/audit")
async def owner_audit_log(
    major: str = Query("all"),
    limit: int = Query(50, ge=1, le=200),
    principal: MiniAppPrincipal = Depends(get_current_user),
):
    require_owner(principal)
    db = get_shared_db()
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    filt = {} if major.lower() == "all" else {"major": major.lower()}
    docs = await db.audit_logs.find(filt).sort("_id", -1).to_list(length=limit)
    return {
        "logs": [
            {
                "id": str(d.get("_id")),
                "actor_id": d.get("actor_id"),
                "major": str(d.get("major") or "").upper(),
                "action": d.get("action"),
                "target": d.get("target_name") or d.get("entity_id"),
                "timestamp": d.get("timestamp"),
            }
            for d in docs
        ]
    }


@router.post("/pending/{post_id}/{decision}")
async def moderate_pending_post(
    post_id: str,
    decision: str,
    principal: MiniAppPrincipal = Depends(get_current_user),
):
    require_owner(principal)
    if decision not in ("approve", "reject"):
        raise HTTPException(status_code=400, detail="Decision must be approve or reject.")
    db = get_shared_db()
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    post = await db.pending_posts.find_one_and_delete({"post_id": post_id})
    if not post:
        raise HTTPException(status_code=404, detail="Pending post not found.")
    if decision == "approve":
        sig = "Anonymous" if post.get("type") == "confess_anon" else (post.get("name") or post.get("signature") or "Anonymous")
        await db.published_posts.update_one(
            {"post_id": post_id},
            {
                "$setOnInsert": {
                    "post_id": post_id,
                    "type": post.get("type", "confess_anon"),
                    "signature": sig,
                    "sender_id": post.get("sender_id"),
                    "sender_first_name": post.get("sender_first_name"),
                    "sender_username": post.get("sender_username"),
                    "msg": post.get("msg", ""),
                    "major": post.get("major", "all"),
                    "targets": [],
                    "reaction_counts": dict(ZERO_COUNTS),
                    "reaction_bonus": dict(ZERO_COUNTS),
                    "creator_excluded": False,
                    "created_at": datetime.now(timezone.utc).replace(tzinfo=None),
                }
            },
            upsert=True,
        )
    await log_audit(
        db,
        major=str(post.get("major") or "all"),
        actor_id=principal.telegram_user_id,
        action=f"pending_post_{decision}",
        entity_type="pending_post",
        entity_id=post_id,
    )
    return {"post_id": post_id, "decision": decision}
