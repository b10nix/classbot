from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from api.auth import MiniAppPrincipal, get_current_user, require_ec_for_major
from services.miniapp_service import (
    commit_ec_pay,
    commit_ec_undo,
    get_ec_fundme_data,
    preview_ec_pay,
)

router = APIRouter(prefix="/api/ec", tags=["ec"])


class PayPreviewPayload(BaseModel):
    major: str
    fund_id: str
    rolls: list[str] = Field(..., min_length=1, max_length=100)
    amount: int = Field(..., ge=1)


class UndoPayload(BaseModel):
    major: str
    fund_id: str
    roll_query: str


@router.get("/fundme")
async def ec_fundme(
    major: str = Query(...),
    fund_id: Optional[str] = Query(None),
    principal: MiniAppPrincipal = Depends(get_current_user),
):
    norm = require_ec_for_major(principal, major)
    return await get_ec_fundme_data(principal.telegram_user_id, norm, fund_id=fund_id)


@router.post("/pay/preview")
async def ec_pay_preview(
    payload: PayPreviewPayload,
    principal: MiniAppPrincipal = Depends(get_current_user),
):
    norm = require_ec_for_major(principal, payload.major)
    try:
        return await preview_ec_pay(norm, payload.fund_id, payload.rolls, payload.amount)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/pay")
async def ec_pay_commit(
    payload: PayPreviewPayload,
    principal: MiniAppPrincipal = Depends(get_current_user),
):
    norm = require_ec_for_major(principal, payload.major)
    try:
        return await commit_ec_pay(
            principal,
            major=norm,
            fund_id=payload.fund_id,
            rolls=payload.rolls,
            requested_amount=payload.amount,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/undo")
async def ec_undo(
    payload: UndoPayload,
    principal: MiniAppPrincipal = Depends(get_current_user),
):
    norm = require_ec_for_major(principal, payload.major)
    try:
        return await commit_ec_undo(
            principal,
            major=norm,
            roll_query=payload.roll_query,
            fund_id=payload.fund_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
