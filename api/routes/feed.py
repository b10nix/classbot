from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from api.auth import MiniAppPrincipal, get_current_user
from database.db import get_shared_db
from services.miniapp_service import (
    add_post_comment,
    check_action_rate_limit,
    get_or_create_miniapp_profile,
    get_weekly_trending_posts,
    list_historical_feed,
    list_post_comments,
    submit_feed_post,
    toggle_feed_reaction,
)

router = APIRouter(prefix="/api/feed", tags=["feed"])


class ReactPayload(BaseModel):
    reaction: str = Field(..., pattern="^(love|fire|skull)$")


class CreatePostPayload(BaseModel):
    type: str = Field(..., pattern="^(post|confess_anon|confess_custom)$")
    body: str = Field(..., min_length=1, max_length=3000)
    signature: Optional[str] = Field(default=None, max_length=32)
    media_url: Optional[str] = None


class CreateCommentPayload(BaseModel):
    text: str = Field(..., min_length=1, max_length=1000)
    parent_comment_id: Optional[str] = None


@router.get("")
async def get_feed(
    filter: str = Query("all", pattern="^(all|major|confessions)$"),
    cursor: Optional[str] = Query(None),
    skip: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=30),
    principal: MiniAppPrincipal = Depends(get_current_user),
):
    db = get_shared_db()
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    profile = await get_or_create_miniapp_profile(db, principal)
    try:
        return await list_historical_feed(
            db,
            viewer_id=principal.telegram_user_id,
            filter_mode=filter,
            user_major=profile.get("selected_major"),
            user_verified=profile.get("verification_status") == "verified",
            cursor=cursor,
            skip=skip,
            limit=limit,
        )
    except PermissionError as exc:
        raise HTTPException(
            status_code=403,
            detail=str(exc),
            headers={"X-Error-Code": "major_verification_required"},
        ) from exc


@router.get("/trending")
async def get_trending(principal: MiniAppPrincipal = Depends(get_current_user)):
    db = get_shared_db()
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    return {"posts": await get_weekly_trending_posts(db, principal.telegram_user_id)}


@router.post("")
async def create_post(
    payload: CreatePostPayload,
    principal: MiniAppPrincipal = Depends(get_current_user),
):
    db = get_shared_db()
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    try:
        return await submit_feed_post(
            db,
            principal,
            post_type=payload.type,
            body=payload.body,
            signature=payload.signature,
            media_url=payload.media_url,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{post_id}/react")
async def react_post(
    post_id: str,
    payload: ReactPayload,
    principal: MiniAppPrincipal = Depends(get_current_user),
):
    retry = check_action_rate_limit(principal.telegram_user_id, "react", max_calls=20, window_seconds=60.0)
    if retry > 0:
        raise HTTPException(status_code=429, detail=f"Too many reactions. Retry in {retry}s.")
    db = get_shared_db()
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    try:
        return await toggle_feed_reaction(db, post_id=post_id, principal=principal, kind=payload.reaction)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{post_id}/comments")
async def list_comments(
    post_id: str,
    limit: int = Query(100, ge=1, le=200),
    principal: MiniAppPrincipal = Depends(get_current_user),
):
    db = get_shared_db()
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    return {"comments": await list_post_comments(db, post_id=post_id, limit=limit)}


@router.post("/{post_id}/comments")
async def add_comment(
    post_id: str,
    payload: CreateCommentPayload,
    principal: MiniAppPrincipal = Depends(get_current_user),
):
    retry = check_action_rate_limit(principal.telegram_user_id, "comment", max_calls=10, window_seconds=60.0)
    if retry > 0:
        raise HTTPException(status_code=429, detail=f"Too many replies. Retry in {retry}s.")
    db = get_shared_db()
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    try:
        comment = await add_post_comment(
            db,
            post_id=post_id,
            principal=principal,
            text=payload.text,
            parent_comment_id=payload.parent_comment_id,
        )
        return {"comment": comment}
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
