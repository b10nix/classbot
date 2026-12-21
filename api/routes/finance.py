from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from api.auth import MiniAppPrincipal, get_current_user
from database.db import get_db, get_shared_db
from services.finance_service import (
    build_fund_major_filter,
    extract_paid_amount,
    get_paid_amount_for_fund,
)
from services.major_service import find_student_record_by_user_id, normalize_major
from services.miniapp_service import get_major_integration

router = APIRouter(prefix="/api/finance", tags=["finance"])


@router.get("/me")
async def my_funds(principal: MiniAppPrincipal = Depends(get_current_user)):
    shared = get_shared_db()
    if shared is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    student, major = await find_student_record_by_user_id(principal.telegram_user_id)
    if not student or not major:
        raise HTTPException(status_code=403, detail="Verified student record required for Funds.")
    integration = await get_major_integration(shared, major)
    if not integration or not integration["features"].get("finance"):
        raise HTTPException(status_code=403, detail="Finance integration is not enabled for this major.")

    db = get_db(major=major)
    if db is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")
    funds = await db.funds.find(
        {"$and": [build_fund_major_filter(major), {"status": {"$ne": "archived"}}]}
    ).to_list(length=50)

    rows = []
    for fund in funds:
        fid = str(fund.get("fund_id"))
        target = int(fund.get("target_amount") or 0)
        paid = extract_paid_amount(get_paid_amount_for_fund(student, fid))
        remaining = max(0, target - paid) if target > 0 else 0
        status = "paid" if (target > 0 and paid >= target) or (target == 0 and paid > 0) else ("partial" if paid > 0 else "unpaid")
        rows.append({
            "fund_id": fid,
            "title": fund.get("fund_name") or fund.get("title") or fid,
            "target_amount": target,
            "my_paid": paid,
            "remaining": remaining,
            "status": status,
        })

    return {
        "major": major.upper(),
        "roll_no": student.get("roll_no"),
        "funds": rows,
        "assigned_ec": {
            "name": student.get("assigned_ec") or None,
            "available": bool(student.get("assigned_ec") or student.get("assigned_ec_id")),
        },
        "receipts": list(student.get("payment_history") or [])[-20:],
    }
