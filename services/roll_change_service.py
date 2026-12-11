"""Student self-service roll-change requests and EC approval workflow."""
from __future__ import annotations

import html
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from database.db import get_db
from services.finance_service import build_major_filter
from services.major_service import find_student_record_by_user_id, normalize_major, extract_major_from_roll
from services.roll_number_service import (
    RollNumberError,
    format_roll_number,
    get_mm_now_str,
    normalize_roll_input,
    parse_roll_number,
)

logger = logging.getLogger(__name__)

ROLL_CHANGE_WINDOW_DAYS_DEFAULT = 14
ROLL_CHANGE_WINDOW_DAYS_MAX = 60
ROLL_APPROVAL_MESSAGE_TTL_SECONDS = 300


class RollChangeError(RuntimeError):
    """An expected, user-displayable roll-change workflow error."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: Any) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _document_major(student: dict[str, Any]) -> str:
    stored = normalize_major(student.get("major"))
    if stored:
        return stored
    for field in ("roll_no", "legacy_roll_no"):
        inferred = extract_major_from_roll(str(student.get(field) or ""))
        if inferred:
            return inferred
    # Preserve the existing /forceroll compatibility rule for legacy numeric CEIT rows.
    return "ceit"


def _current_roll_number(student: dict[str, Any]) -> int | None:
    value = student.get("roll_number")
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    for field in ("roll_no", "roll_number_str", "legacy_roll_no"):
        raw = student.get(field)
        if raw is None:
            continue
        try:
            return parse_roll_number(str(raw))["roll_number"]
        except RollNumberError:
            continue
    return None


def _record_semester(student: dict[str, Any]) -> int | None:
    """Resolve the semester represented by the current student record, not its history."""
    raw_semester = student.get("current_semester")
    if raw_semester is not None:
        try:
            return int(raw_semester)
        except (TypeError, ValueError):
            pass
    for field in ("roll_no", "roll_number_str", "legacy_roll_no"):
        raw_roll = student.get(field)
        if raw_roll is None:
            continue
        try:
            parsed = parse_roll_number(str(raw_roll))
        except (RollNumberError, TypeError, ValueError):
            continue
        if parsed.get("semester") is not None:
            return int(parsed["semester"])
    return None


def _semester_context(settings: dict[str, Any] | None) -> tuple[int | None, str | None]:
    if not settings:
        return None, None
    try:
        semester = int(settings.get("current_semester"))
    except (TypeError, ValueError):
        semester = None
    year = str(settings.get("academic_year") or "").strip() or None
    return semester, year


def _period_marker_matches(student: dict[str, Any], semester: int, academic_year: str) -> bool:
    used_semester = student.get("roll_change_used_semester")
    used_year = student.get("roll_change_used_academic_year")
    if used_semester is None:
        return False
    try:
        same_semester = int(used_semester) == int(semester)
    except (TypeError, ValueError):
        same_semester = str(used_semester).strip().upper() == str(semester)
    return same_semester and (not used_year or str(used_year) == str(academic_year))


async def ensure_roll_change_indexes(db) -> None:
    """Create indexes required for single pending requests and delayed message cleanup."""
    await db.roll_change_requests.create_index(
        [("student_tg_id", 1), ("major", 1)],
        unique=True,
        partialFilterExpression={"active": True},
        name="one_active_roll_change_per_student_major",
    )
    await db.roll_change_requests.create_index(
        [("status", 1), ("delete_after", 1)],
        name="roll_change_message_cleanup",
    )
    await db.roll_change_requests.create_index(
        [("status", 1), ("decision_started_at", 1)],
        name="roll_change_processing_recovery",
    )
    await db.roll_change_requests.create_index(
        [("major", 1), ("semester", 1), ("academic_year", 1), ("new_roll_number", 1), ("status", 1)],
        name="roll_change_target_lookup",
    )


async def get_registered_student(user_id: int) -> tuple[dict[str, Any], str, Any]:
    student, major = await find_student_record_by_user_id(user_id)
    if not student or not major:
        raise RollChangeError(
            "❌ မှတ်ပုံတင်ထားတဲ့ Student record ကို မတွေ့ပါ။\n"
            "အရင်ဆုံး <code>/register</code> လုပ်ပြီးမှ Roll Change တင်နိုင်ပါတယ်။"
        )
    major = normalize_major(major)
    if not major:
        raise RollChangeError(
            "⚠️ သင့် Major ကို အတည်ပြုလို့မရပါ။ Major EC သို့မဟုတ် Super Admin ထံ ဆက်သွယ်ပါ။"
        )
    db = get_db(major=major)
    if db is None:
        raise RollChangeError("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
    return student, major, db


async def _roll_change_used_for_period(
    student: dict[str, Any],
    db,
    semester: int,
    academic_year: str,
) -> bool:
    """Return True only when this student already used /roll in this semester/year.

    New records store an explicit semester/year marker. Older records are resolved
    through their request document where possible, with current_semester as a
    conservative legacy fallback.
    """
    if student.get("roll_change_used") is not True:
        return False

    used_semester = student.get("roll_change_used_semester")
    used_year = student.get("roll_change_used_academic_year")
    if used_semester is not None:
        try:
            same_semester = int(used_semester) == int(semester)
        except (TypeError, ValueError):
            same_semester = str(used_semester).strip().upper() == str(semester)
        return same_semester and (not used_year or str(used_year) == str(academic_year))

    request_id = student.get("roll_change_used_request_id")
    if request_id:
        previous = await db.roll_change_requests.find_one({"_id": str(request_id)})
        if previous:
            try:
                previous_semester = int(previous.get("semester"))
            except (TypeError, ValueError):
                previous_semester = None
            return (
                previous_semester == int(semester)
                and str(previous.get("academic_year") or "") == str(academic_year)
            )

    # Legacy fallback: an old true flag without a request can only be trusted for
    # the semester currently stored on the student record.
    try:
        return int(student.get("current_semester")) == int(semester)
    except (TypeError, ValueError):
        return True


async def check_roll_change_eligibility(
    user_id: int,
    requested_roll: str | int | None = None,
) -> dict[str, Any]:
    """Load the student and validate window, one-time quota, request status and target roll."""
    student, major, db = await get_registered_student(user_id)
    if student.get("status") == "transferred":
        raise RollChangeError(
            "⛔ သင့် Student Record ကို Transferred/Dropout အဖြစ် သတ်မှတ်ထားသောကြောင့် "
            "Roll Change တင်ခွင့်မရှိပါ။"
        )
    await ensure_roll_change_indexes(db)

    settings = await db.academic_settings.find_one({"major": major})
    semester, academic_year = _semester_context(settings)
    if semester is None or not academic_year:
        raise RollChangeError(
            f"⚠️ [{major.upper()}] လက်ရှိ Semester / Academic Year မသတ်မှတ်ရသေးပါ။\n"
            f"Admin က <code>/setsemester {major} &lt;semester_no&gt;</code> ဖြင့် သတ်မှတ်ပေးရန် လိုအပ်ပါတယ်။"
        )

    # Older deployments may have left an active request from the previous
    # semester. Expire it before checking/creating the current-period request.
    now = utc_now()
    await db.roll_change_requests.update_many(
        {
            "major": major,
            "active": True,
            "$or": [
                {"semester": {"$ne": semester}},
                {"academic_year": {"$ne": academic_year}},
            ],
        },
        {"$set": {
            "status": "expired",
            "active": False,
            "decided_at": now,
            "delete_after": now + timedelta(seconds=ROLL_APPROVAL_MESSAGE_TTL_SECONDS),
            "decision_error": "Semester/Academic Year changed before the request was decided.",
        }},
    )

    active_request = await db.roll_change_requests.find_one({
        "student_tg_id": user_id,
        "major": major,
        "semester": semester,
        "academic_year": academic_year,
        "active": True,
    })
    if active_request:
        raise RollChangeError(
            "⌛ သင့် Roll Change Request တစ်ခု လုပ်ဆောင်နေဆဲ ဖြစ်ပါတယ်။\n"
            f"Request ID: <code>{active_request.get('_id')}</code>"
        )

    staged_request = await db.roll_change_requests.find_one({
        "student_tg_id": user_id,
        "major": major,
        "semester": semester,
        "academic_year": academic_year,
        "status": "approved",
        "finalization_status": "pending",
    })
    if staged_request:
        raise RollChangeError(
            "✅ EC က သင့် Roll Change ကို အတည်ပြုပြီးပါပြီ။\n"
            f"လက်ရှိ Roll <code>{staged_request.get('old_roll_no', '?')}</code> → "
            f"Roll အသစ် <code>{staged_request.get('new_roll_no', '?')}</code> ကို "
            "Admin က Roll Change အားလုံးကို Finalize လုပ်ပြီးမှ အသက်ဝင်ပါမယ်။"
        )

    if await _roll_change_used_for_period(student, db, semester, academic_year):
        raise RollChangeError(
            "⛔ ဒီ Semester အတွက် Self-service Roll Change ကို အောင်မြင်စွာ အသုံးပြုပြီးပါပြီ။\n"
            "လိုအပ်ပါက သက်ဆိုင်ရာ Major EC ထံ ဆက်သွယ်ပါ။"
        )

    window = (settings or {}).get("roll_change_window") or {}
    now = utc_now()
    starts_at = _as_utc(window.get("opens_at"))
    closes_at = _as_utc(window.get("closes_at"))
    if not window.get("active") or not starts_at or not closes_at:
        raise RollChangeError(
            f"🔒 [{major.upper()}] Roll Change Window လက်ရှိ ပိတ်ထားပါတယ်။\n"
            "Semester အစပိုင်း Window ဖွင့်တဲ့အချိန်မှ ပြန်တင်နိုင်ပါတယ်။"
        )
    if int(window.get("semester") or -1) != semester or str(window.get("academic_year") or "") != academic_year:
        raise RollChangeError(
            "🔒 ဒီ Roll Change Window က လက်ရှိ Semester နဲ့ မကိုက်ညီတော့ပါ။\n"
            "Admin က လက်ရှိ Semester အတွက် Window အသစ်ဖွင့်ပေးရန် လိုအပ်ပါတယ်။"
        )
    if now < starts_at or now >= closes_at:
        raise RollChangeError(
            "⌛ Roll Change တင်ခွင့်ကာလ ပြင်ပရောက်နေပါတယ်။\n"
            "Semester အစပိုင်း ခွင့်ပြုကာလအတွင်းမှာပဲ Request တင်နိုင်ပါတယ်။"
        )

    result: dict[str, Any] = {
        "student": student,
        "major": major,
        "db": db,
        "semester": semester,
        "academic_year": academic_year,
        "settings": settings,
    }
    if requested_roll is None:
        return result

    try:
        roll_number, roll_number_str = normalize_roll_input(requested_roll)
    except RollNumberError as exc:
        raise RollChangeError(
            "⚠️ Roll Number ကို ဂဏန်း 1 မှ 999 အတွင်း ထည့်ပါ။ ဥပမာ <code>43</code>"
        ) from exc

    current_number = _current_roll_number(student)
    if current_number == roll_number:
        raise RollChangeError("⚠️ ထည့်ထားတဲ့ Roll Number က သင့်လက်ရှိ Roll နံပါတ်နဲ့ တူနေပါတယ်။")

    # During the change window, another student may still own this number in the
    # live student table. Do not reject that: they may be moving away from it too.
    # Only reserve numbers already requested/approved by a different student.
    target_claim = await db.roll_change_requests.find_one({
        "major": major,
        "semester": semester,
        "academic_year": academic_year,
        "new_roll_number": roll_number,
        "student_tg_id": {"$ne": user_id},
        "status": {"$in": ["preparing", "pending", "processing", "approved"]},
    })
    if target_claim:
        raise RollChangeError(
            f"❌ Roll <code>{roll_number_str}</code> ကို အခြား Student တစ်ဦးက Roll အသစ်အဖြစ် တောင်းဆိုထားပြီးပါပြီ။\n"
            "အခြား Roll Number တစ်ခု ရွေးပါ။"
        )

    result["new_roll_number"] = roll_number
    result["new_roll_number_str"] = roll_number_str
    result["new_canonical_roll"] = format_roll_number(major, semester, roll_number)
    return result


async def create_roll_change_request(user_id: int, username: str | None, requested_roll: str | int) -> dict[str, Any]:
    """Validate again and create a preparing request before contacting every EC."""
    validated = await check_roll_change_eligibility(user_id, requested_roll)
    student = validated["student"]
    major = validated["major"]
    db = validated["db"]

    shared_db = get_db()
    if shared_db is None:
        raise RollChangeError("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
    roles = await shared_db.ec_roles.find({"major": major}).to_list(length=None)
    ec_targets: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    for role in roles:
        try:
            ec_id = int(role.get("user_id"))
        except (TypeError, ValueError):
            continue
        if ec_id in seen_ids:
            continue
        seen_ids.add(ec_id)
        ec_targets.append({"user_id": ec_id, "nickname": str(role.get("nickname") or "")})

    if not ec_targets:
        raise RollChangeError(
            f"⚠️ [{major.upper()}] အတွက် EC စာရင်းမရှိသေးလို့ Request မတင်နိုင်ပါ။\n"
            "Admin က <code>/addec</code> နဲ့ EC များကို မှတ်ပုံတင်ပေးရန် လိုအပ်ပါတယ်။"
        )

    current_number = _current_roll_number(student)
    current_roll_display = str(student.get("roll_no") or student.get("roll_number_str") or current_number or "?")
    request_id = uuid.uuid4().hex
    now = utc_now()
    request_doc = {
        "_id": request_id,
        "student_tg_id": user_id,
        "student_internal_id": student.get("internal_id"),
        "student_record_id": student.get("_id"),
        "student_name": str(student.get("name") or "Unknown"),
        "student_username": username or "",
        "major": major,
        "academic_year": validated["academic_year"],
        "semester": validated["semester"],
        "old_roll_no": current_roll_display,
        "old_roll_number": current_number,
        "old_roll_number_str": str(student.get("roll_number_str") or (f"{current_number:02d}" if current_number else "")),
        "old_student_semester": student.get("current_semester"),
        "old_student_roll_no_snapshot": student.get("roll_no"),
        "new_roll_no": validated["new_roll_number_str"],
        "new_roll_number": validated["new_roll_number"],
        "new_canonical_roll": validated["new_canonical_roll"],
        "status": "preparing",
        "active": True,
        "created_at": now,
        "created_at_mm": get_mm_now_str(),
        "approval_messages": [],
        "expected_ec_ids": [row["user_id"] for row in ec_targets],
        "notifications_failed_ec_ids": [],
    }
    try:
        await db.roll_change_requests.insert_one(request_doc)
    except DuplicateKeyError as exc:
        active = await db.roll_change_requests.find_one(
            {"student_tg_id": user_id, "major": major, "active": True}
        )
        raise RollChangeError(
            "⌛ သင့် Roll Change Request တစ်ခု လုပ်ဆောင်နေဆဲ ဖြစ်ပါတယ်။\n"
            + (f"Request ID: <code>{active.get('_id')}</code>" if active else "ကျေးဇူးပြု၍ ခဏစောင့်ပြီး ပြန်စမ်းပါ။")
        ) from exc
    return {"request": request_doc, "ec_targets": ec_targets}


async def set_roll_request_notifications(
    request_id: str,
    approval_messages: list[dict[str, Any]],
    failed_ec_ids: list[int],
) -> dict[str, Any]:
    """Mark a request pending only after the sent-message IDs have been stored."""
    db = get_db()
    if db is None:
        raise RollChangeError("Database connection unavailable.")
    if not approval_messages:
        await db.roll_change_requests.update_one(
            {"_id": request_id, "status": "preparing"},
            {"$set": {
                "status": "notification_failed",
                "active": False,
                "notifications_failed_ec_ids": failed_ec_ids,
                "updated_at": utc_now(),
            }},
        )
        raise RollChangeError(
            "❌ EC များထံ Notification မပို့နိုင်လို့ Request မတင်နိုင်ပါ။\n"
            "EC များကို Bot ကို အရင် Start လုပ်ထားရန် Admin က အသိပေးပေးပါ။"
        )

    await db.roll_change_requests.update_one(
        {"_id": request_id, "status": "preparing", "active": True},
        {"$set": {
            "status": "pending",
            "approval_messages": approval_messages,
            "notifications_failed_ec_ids": failed_ec_ids,
            "updated_at": utc_now(),
        }},
    )
    refreshed = await db.roll_change_requests.find_one({"_id": request_id})
    if not refreshed:
        raise RollChangeError("❌ Request record ကို ရှာမတွေ့တော့ပါ။")
    return refreshed


async def get_roll_request(request_id: str) -> dict[str, Any] | None:
    db = get_db()
    if db is None:
        return None
    return await db.roll_change_requests.find_one({"_id": request_id})


async def process_roll_request_decision(
    request_id: str,
    reviewer_id: int,
    reviewer_username: str | None,
    decision: str,
) -> dict[str, Any]:
    """Atomically reserve one EC's decision and apply approval/rejection once."""
    if decision not in {"approve", "reject"}:
        raise RollChangeError("Invalid decision.")
    db = get_db()
    if db is None:
        raise RollChangeError("Database connection unavailable.")
    request = await db.roll_change_requests.find_one({"_id": request_id})
    if not request:
        raise RollChangeError("ဒီ Roll Change Request ကို ရှာမတွေ့ပါ။")

    # Only an EC currently registered for this exact Major may decide this request.
    role = await db.ec_roles.find_one({"major": request.get("major"), "user_id": reviewer_id})
    if not role:
        raise RollChangeError("⛔ ဒီ Major ရဲ့ EC မဟုတ်တဲ့အတွက် ဒီ Request ကို ဆုံးဖြတ်ခွင့်မရှိပါ။")

    reserved = await db.roll_change_requests.find_one_and_update(
        {"_id": request_id, "status": "pending", "active": True},
        {"$set": {
            "status": "processing",
            "decision": decision,
            "reviewed_by": reviewer_id,
            "reviewed_by_username": reviewer_username or "",
            "decision_started_at": utc_now(),
        }},
        return_document=ReturnDocument.AFTER,
    )
    if not reserved:
        latest = await db.roll_change_requests.find_one({"_id": request_id})
        status = (latest or {}).get("status", "unknown")
        if status == "processing":
            raise RollChangeError("⌛ အခြား EC တစ်ဦးက ဒီ Request ကို ဆုံးဖြတ်နေပါတယ်။")
        raise RollChangeError("ဒီ Request ကို ဆုံးဖြတ်ပြီးပါပြီ။")

    if decision == "reject":
        await db.roll_change_requests.update_one(
            {"_id": request_id, "status": "processing"},
            {"$set": {
                "status": "rejected",
                "active": False,
                "decided_at": utc_now(),
                "delete_after": utc_now() + timedelta(seconds=ROLL_APPROVAL_MESSAGE_TTL_SECONDS),
            }},
        )
        return await db.roll_change_requests.find_one({"_id": request_id})

    try:
        return await _apply_approved_roll_change(reserved, reviewer_id, reviewer_username)
    except RollChangeError as exc:
        logger.info("Roll request %s became a conflict: %s", request_id, exc)
        await db.roll_change_requests.update_one(
            {"_id": request_id, "status": "processing"},
            {"$set": {
                "status": "conflict",
                "active": False,
                "decision_error": str(exc),
                "decided_at": utc_now(),
                "delete_after": utc_now() + timedelta(seconds=ROLL_APPROVAL_MESSAGE_TTL_SECONDS),
            }},
        )
        return await db.roll_change_requests.find_one({"_id": request_id})
    except Exception:
        logger.exception("Unexpected error approving roll-change request %s", request_id)
        latest_request = await db.roll_change_requests.find_one({"_id": request_id})
        if (latest_request and latest_request.get("status") == "approved"
                and latest_request.get("finalization_status") == "pending"):
            return latest_request
        # Reconcile legacy partial-success state if an earlier deployment committed it.
        # if the subsequent request-status update failed.
        scoped_major = normalize_major(reserved.get("major"))
        scoped_db = get_db(major=scoped_major) if scoped_major else None
        reconciled_student = None
        if scoped_db is not None:
            reconciled_student = await scoped_db.student_info.find_one({"_id": reserved.get("student_record_id")})
        if reconciled_student and reconciled_student.get("roll_change_used_request_id") == request_id:
            await db.roll_change_requests.update_one(
                {"_id": request_id},
                {"$set": {
                    "status": "approved",
                    "active": False,
                    "decided_at": utc_now(),
                    "delete_after": utc_now() + timedelta(seconds=ROLL_APPROVAL_MESSAGE_TTL_SECONDS),
                    "applied_roll_no": str(reconciled_student.get("roll_no") or reserved.get("new_roll_no") or ""),
                    "recovered_after_error": True,
                }},
            )
        else:
            await db.roll_change_requests.update_one(
                {"_id": request_id, "status": "processing"},
                {"$set": {
                    "status": "error",
                    "active": False,
                    "decision_error": "Unexpected processing error.",
                    "decided_at": utc_now(),
                    "delete_after": utc_now() + timedelta(seconds=ROLL_APPROVAL_MESSAGE_TTL_SECONDS),
                }},
            )
        return await db.roll_change_requests.find_one({"_id": request_id})


async def _apply_approved_roll_change(
    request: dict[str, Any],
    reviewer_id: int,
    reviewer_username: str | None,
) -> dict[str, Any]:
    """Stage an EC-approved target roll; live student records change at finalization."""
    request_id = str(request["_id"])
    major = normalize_major(request.get("major"))
    if not major:
        raise RollChangeError("Request ထဲမှာ Major မှန်ကန်စွာ မသိမ်းထားပါ။")
    db = get_db(major=major)
    if db is None:
        raise RollChangeError("Database connection unavailable.")

    student = await db.student_info.find_one({"_id": request.get("student_record_id")})
    if not student:
        raise RollChangeError("Student record မရှိတော့ပါ။ Roll ကို မပြောင်းနိုင်ပါ။")
    if _document_major(student) != major:
        raise RollChangeError("Student ရဲ့ Major ပြောင်းလဲနေတဲ့အတွက် EC က record ကို ပြန်စစ်ပေးရန် လိုပါတယ်။")

    settings = await db.academic_settings.find_one({"major": major})
    current_semester, current_year = _semester_context(settings)
    if current_semester != request.get("semester") or current_year != str(request.get("academic_year") or ""):
        raise RollChangeError("Request တင်ခဲ့တဲ့ Semester / Academic Year ပြောင်းလဲသွားပါပြီ။ Request အသစ်တင်ရန် လိုပါတယ်။")
    if await _roll_change_used_for_period(student, db, current_semester, current_year):
        raise RollChangeError("Student က ဒီ Semester အတွက် Self-service Roll Change quota ကို အသုံးပြုပြီးသားပါ။")

    current_number = _current_roll_number(student)
    if current_number != request.get("old_roll_number"):
        raise RollChangeError("Student ရဲ့ လက်ရှိ Roll Number ပြောင်းသွားပါပြီ။ EC က record ကို ပြန်စစ်ပေးရန် လိုပါတယ်။")
    if student.get("current_semester") != request.get("old_student_semester"):
        raise RollChangeError("Student ရဲ့ Semester record ပြောင်းသွားပါပြီ။ EC က record ကို ပြန်စစ်ပေးရန် လိုပါတယ်။")

    new_number, new_roll_str = normalize_roll_input(request["new_roll_number"])
    conflicting_request = await db.roll_change_requests.find_one({
        "_id": {"$ne": request_id},
        "major": major,
        "semester": current_semester,
        "academic_year": current_year,
        "new_roll_number": new_number,
        "status": {"$in": ["preparing", "pending", "processing", "approved"]},
    })
    if conflicting_request:
        raise RollChangeError("ဒီ Roll Number ကို အခြား Student ရဲ့ Request က ယူထားပြီးပါပြီ။")

    now = utc_now()
    result = await db.roll_change_requests.update_one(
        {"_id": request_id, "status": "processing", "active": True},
        {"$set": {
            "status": "approved",
            "active": False,
            "finalization_status": "pending",
            "approved_roll_no": new_roll_str,
            "approved_roll_number": new_number,
            "approved_by": reviewer_id,
            "approved_by_username": reviewer_username or "",
            "approved_at": now,
            "decided_at": now,
            "updated_at": now,
            "delete_after": now + timedelta(seconds=ROLL_APPROVAL_MESSAGE_TTL_SECONDS),
        }},
    )
    if result.modified_count != 1:
        raise RollChangeError("Request အခြေအနေ ပြောင်းလဲသွားတဲ့အတွက် Approval ကို မသိမ်းနိုင်ပါ။")
    return await db.roll_change_requests.find_one({"_id": request_id})


async def finalize_roll_change_requests(major_raw: str, admin_id: int) -> dict[str, Any]:
    """Apply all approved roll changes together after preflight duplicate validation."""
    major = normalize_major(major_raw)
    if not major:
        raise RollChangeError("Major code မမှန်ပါ။")
    db = get_db(major=major)
    if db is None:
        raise RollChangeError("Database connection unavailable.")

    settings = await db.academic_settings.find_one({"major": major}) or {}
    semester, academic_year = _semester_context(settings)
    if semester is None or not academic_year:
        raise RollChangeError(f"[{major.upper()}] လက်ရှိ Semester / Academic Year မသတ်မှတ်ရသေးပါ။")

    window = settings.get("roll_change_window") or {}
    closes_at = _as_utc(window.get("closes_at"))
    if window.get("active") and (closes_at is None or utc_now() < closes_at):
        raise RollChangeError(
            "🔒 Roll Change Window မပိတ်သေးပါ။ အရင် <code>/rollwindow " + major + " close</code> လုပ်ပါ။"
        )

    in_progress = await db.roll_change_requests.find_one({
        "major": major, "semester": semester, "academic_year": academic_year,
        "active": True, "status": {"$in": ["preparing", "pending", "processing"]},
    })
    if in_progress:
        raise RollChangeError(
            "⌛ EC Approval စောင့်နေတဲ့ Request ရှိနေသေးပါတယ်။ <code>/rollstatus " + major + "</code> နဲ့ စစ်ဆေးပါ။"
        )

    staged = await db.roll_change_requests.find({
        "major": major, "semester": semester, "academic_year": academic_year,
        "status": "approved", "finalization_status": "pending",
    }).to_list(length=None)
    if not staged:
        raise RollChangeError("📭 Finalize လုပ်ရန် EC Approved Roll Change မရှိသေးပါ။")

    raw_students = await db.student_info.find(build_major_filter(major)).to_list(length=None)
    students = [
        row for row in raw_students
        if row.get("status") != "transferred"
        and _document_major(row) == major
        and _record_semester(row) in (None, semester)
    ]
    student_by_id = {str(row.get("_id")): row for row in students}
    staged_by_student: dict[str, dict[str, Any]] = {}
    missing_students: list[str] = []
    for request in staged:
        record_id = str(request.get("student_record_id"))
        student = student_by_id.get(record_id)
        if not student:
            missing_students.append(str(request.get("student_name") or request.get("student_tg_id") or record_id))
            continue
        if _current_roll_number(student) != request.get("old_roll_number"):
            raise RollChangeError(
                f"⚠️ {html.escape(str(request.get('student_name') or 'Student'))} ရဲ့ လက်ရှိ Roll က Request တင်ချိန်နဲ့ မတူတော့ပါ။ Finalize မလုပ်နိုင်ပါ။"
            )
        if student.get("current_semester") != request.get("old_student_semester"):
            raise RollChangeError(
                f"⚠️ {html.escape(str(request.get('student_name') or 'Student'))} ရဲ့ Semester record ပြောင်းနေပါတယ်။ Finalize မလုပ်နိုင်ပါ။"
            )
        staged_by_student[record_id] = request

    if missing_students:
        names = ", ".join(missing_students[:10])
        raise RollChangeError("❌ Student record မတွေ့တဲ့ Approved Request ရှိပါတယ်: " + html.escape(names))

    staged_record_ids = set(staged_by_student)
    already_completed_ids = set()
    for student in students:
        if _period_marker_matches(student, semester, academic_year):
            already_completed_ids.add(str(student.get("_id")))
        elif student.get("roll_change_used") is True and student.get("roll_change_used_semester") is None:
            # Preserve compatibility with records changed by the previous release.
            request_id = str(student.get("roll_change_used_request_id") or "")
            legacy = await db.roll_change_requests.find_one({"_id": request_id}) if request_id else None
            if legacy:
                try:
                    legacy_semester = int(legacy.get("semester"))
                except (TypeError, ValueError):
                    legacy_semester = None
                if legacy_semester == semester and str(legacy.get("academic_year") or "") == academic_year:
                    already_completed_ids.add(str(student.get("_id")))

    not_submitted = []
    for student in students:
        record_id = str(student.get("_id"))
        telegram_id = student.get("tg_id") or student.get("user_id")
        if telegram_id and record_id not in staged_record_ids and record_id not in already_completed_ids:
            not_submitted.append(student)
    if not_submitted:
        examples = ", ".join(
            f"{html.escape(str(row.get('roll_no') or row.get('roll_number') or '?'))} — {html.escape(str(row.get('name') or 'Unknown'))}"
            for row in not_submitted[:12]
        )
        raise RollChangeError(
            f"⌛ {len(not_submitted)} ဦး Roll Change Request မတင်ရသေးပါ သို့မဟုတ် EC Approval မရသေးပါ။\n"
            + examples
            + "\n\n<code>/rollstatus " + major + "</code> နဲ့ စစ်ပြီး အားလုံး Approved ဖြစ်မှ Finalize လုပ်ပါ။"
        )

    # Build final roll ownership by (semester, number), not number alone.
    # A previous semester may legitimately contain the same numeric roll.
    final_owners: dict[tuple[int, int], list[tuple[dict[str, Any], bool]]] = {}
    for student in students:
        record_id = str(student.get("_id"))
        request = staged_by_student.get(record_id)
        if request:
            final_number = int(request.get("approved_roll_number", request.get("new_roll_number")))
            final_semester = semester
            is_staged = True
        else:
            final_number = _current_roll_number(student)
            final_semester = _record_semester(student) or semester
            is_staged = False
        if final_number is None:
            continue
        owner_key = (int(final_semester), int(final_number))
        final_owners.setdefault(owner_key, []).append((student, is_staged))

    conflicts: list[str] = []
    for (roll_semester, roll_number), owners in sorted(final_owners.items()):
        if len(owners) > 1 and any(is_staged for _, is_staged in owners):
            owner_labels = []
            for student, is_staged in owners:
                name = html.escape(str(student.get("name") or "Unknown"))
                old_roll = str(student.get("roll_no") or student.get("roll_number") or "?")
                request = staged_by_student.get(str(student.get("_id")))
                if request:
                    owner_labels.append(f"{name} ({old_roll} → {request.get('new_roll_no')})")
                else:
                    owner_labels.append(f"{name} (လက်ရှိ {old_roll}, မပြောင်းရသေး)")
            conflicts.append(f"Sem {roll_semester} · Roll {roll_number}: " + " / ".join(owner_labels))
    if conflicts:
        raise RollChangeError(
            "⚠️ Final Roll တွေမှာ Duplicate ဖြစ်နေပါတယ်။ Student အားလုံးရဲ့ Request မပြီးမချင်း Finalize မလုပ်ပါ။\n"
            + "\n".join(conflicts[:15])
            + "\n\nသက်ဆိုင်သူတွေကို Roll အသစ်တင်စေပြီး /rollstatus နဲ့ ပြန်စစ်ပါ။"
        )

    batch_id = uuid.uuid4().hex
    now = utc_now()
    now_mm = get_mm_now_str()
    changed: list[dict[str, Any]] = []
    tracked_fields = (
        "major", "current_semester", "roll_number", "roll_number_str", "roll_no",
        "updated_at", "roll_last_changed_by", "roll_last_changed_at",
        "roll_change_used", "roll_change_used_semester", "roll_change_used_academic_year",
        "roll_change_used_at", "roll_change_used_request_id", "roll_finalize_batch_id",
    )

    async def rollback_batch() -> list[str]:
        rollback_failed: list[str] = []
        try:
            await db.roll_change_requests.update_many(
                {"major": major, "semester": semester, "academic_year": academic_year, "finalization_batch_id": batch_id},
                {
                    "$set": {"finalization_status": "pending"},
                    "$unset": {
                        "finalized_at": "", "finalized_by": "",
                        "finalization_batch_id": "", "applied_roll_no": "",
                    },
                },
            )
        except Exception:
            logger.exception("Could not reset finalized request documents for batch %s", batch_id)
            rollback_failed.append("roll_change_requests")
        for item in reversed(changed):
            rollback_update: dict[str, Any] = {
                "$set": item["previous_values"],
                "$pull": {"roll_history": {"request_id": item["request_id"]}},
            }
            if item["previous_fields"]:
                rollback_update["$unset"] = item["previous_fields"]
            try:
                rollback = await db.student_info.update_one(
                    {"_id": item["student"]["_id"], "roll_finalize_batch_id": batch_id},
                    rollback_update,
                )
            except Exception:
                logger.exception("Could not roll back student record %s in batch %s", item["student"].get("_id"), batch_id)
                rollback_failed.append(str(item["student"].get("name") or item["student"].get("_id")))
                continue
            if rollback.modified_count != 1:
                rollback_failed.append(str(item["student"].get("name") or item["student"].get("_id")))
        return rollback_failed

    for record_id, request in staged_by_student.items():
        student = student_by_id[record_id]
        new_number = int(request.get("approved_roll_number", request.get("new_roll_number")))
        new_number, new_roll_str = normalize_roll_input(new_number)
        old_number = _current_roll_number(student) or int(request.get("old_roll_number") or 0)
        old_roll_number_str = str(student.get("roll_number_str") or (f"{old_number:02d}" if old_number else ""))
        old_roll_display = str(student.get("roll_no") or old_roll_number_str or old_number)

        guard: dict[str, Any] = {"_id": student["_id"]}
        for field in ("roll_no", "roll_number", "roll_number_str", "current_semester"):
            guard[field] = student[field] if field in student else {"$exists": False}
        guard["roll_finalize_batch_id"] = (
            student["roll_finalize_batch_id"]
            if "roll_finalize_batch_id" in student else {"$exists": False}
        )

        previous_values = {field: student[field] for field in tracked_fields if field in student}
        previous_fields = {field: "" for field in tracked_fields if field not in student}
        changed_item = {
            "student": student,
            "request_id": str(request["_id"]),
            "student_tg_id": request.get("student_tg_id"),
            "old_roll_no": old_roll_display,
            "new_roll_no": new_roll_str,
            "previous_values": previous_values,
            "previous_fields": previous_fields,
        }

        history_entry = {
            "semester": semester,
            "roll_no": old_roll_display,
            "roll_number": old_number,
            "roll_number_str": old_roll_number_str,
            "archived_at": now_mm,
            "changed_by": int(request.get("approved_by") or admin_id),
            "changed_by_username": str(request.get("approved_by_username") or ""),
            "change_source": "student_roll_request_finalization",
            "request_id": str(request["_id"]),
            "finalization_batch_id": batch_id,
        }
        try:
            update = await db.student_info.update_one(
                guard,
                {
                    "$set": {
                        "major": major,
                        "current_semester": semester,
                        "roll_number": new_number,
                        "roll_number_str": new_roll_str,
                        "roll_no": new_roll_str,
                        "updated_at": now_mm,
                        "roll_last_changed_by": int(request.get("approved_by") or admin_id),
                        "roll_last_changed_at": now_mm,
                        "roll_change_used": True,
                        "roll_change_used_semester": semester,
                        "roll_change_used_academic_year": academic_year,
                        "roll_change_used_at": now,
                        "roll_change_used_request_id": str(request["_id"]),
                        "roll_finalize_batch_id": batch_id,
                    },
                    "$push": {"roll_history": history_entry},
                },
            )
        except Exception:
            logger.exception("Student roll update raised during finalization of %s", request.get("_id"))
            try:
                committed = await db.student_info.find_one({"_id": student["_id"], "roll_finalize_batch_id": batch_id})
                if committed:
                    changed.append(changed_item)
            except Exception:
                logger.exception("Could not reconcile student %s after uncertain roll update", student.get("_id"))
                raise RollChangeError("🚨 Roll Update အခြေအနေကို အတည်မပြုနိုင်ပါ။ Database ကို ချက်ချင်းစစ်ဆေးပါ။")
            rollback_failed = await rollback_batch()
            if rollback_failed:
                logger.critical("Roll finalization rollback incomplete for %s: %s", major, rollback_failed)
                raise RollChangeError("🚨 Roll Finalization တစ်စိတ်တစ်ပိုင်း Update ဖြစ်ပြီး Rollback မပြည့်စုံပါ။ Database ကို ချက်ချင်းစစ်ဆေးပါ။")
            raise RollChangeError("⚠️ Finalization အတွင်း Database Connection ပြတ်သွားလို့ ပြောင်းထားတာတွေကို Rollback လုပ်ပြီးပါပြီ။ ပြန်စမ်းပါ။")
        if update.modified_count != 1:
            rollback_failed = await rollback_batch()
            if rollback_failed:
                logger.critical("Roll finalization rollback incomplete for %s: %s", major, rollback_failed)
                raise RollChangeError("🚨 Roll Finalization မှာ Update တစ်စိတ်တစ်ပိုင်း မအောင်မြင်ဘဲ Rollback လည်း မပြည့်စုံပါ။ Admin က Database ကို ချက်ချင်းစစ်ဆေးပါ။")
            raise RollChangeError("⚠️ Student record တစ်ခု ပြောင်းလဲသွားတာကြောင့် Finalization ကို ရပ်ပြီး ယခင်ပြောင်းထားတာတွေ Rollback လုပ်ပြီးပါပြီ။ ပြန်စစ်ဆေးပါ။")

        changed.append(changed_item)

    for request in staged:
        request_id = str(request["_id"])
        try:
            result = await db.roll_change_requests.update_one(
                {"_id": request_id, "status": "approved", "finalization_status": "pending"},
                {"$set": {
                    "finalization_status": "applied",
                    "finalized_at": now,
                    "finalized_by": admin_id,
                    "finalization_batch_id": batch_id,
                    "applied_roll_no": str(request.get("new_roll_no") or request.get("approved_roll_no") or ""),
                }},
            )
        except Exception:
            logger.exception("Could not mark roll request %s as finalized", request_id)
            rollback_failed = await rollback_batch()
            if rollback_failed:
                logger.critical("Roll finalization rollback incomplete for %s: %s", major, rollback_failed)
                raise RollChangeError("🚨 Roll Finalization တစ်စိတ်တစ်ပိုင်း Update ဖြစ်ပြီး Rollback မပြည့်စုံပါ။ Database ကို ချက်ချင်းစစ်ဆေးပါ။")
            raise RollChangeError("⚠️ Finalization အတွင်း Request Status သိမ်းဆည်းမှု မအောင်မြင်ပါ။ ပြောင်းထားသော Student Records အားလုံးကို Rollback လုပ်ပြီးပါပြီ။")
        if result.modified_count != 1:
            rollback_failed = await rollback_batch()
            if rollback_failed:
                logger.critical("Roll finalization rollback incomplete for %s: %s", major, rollback_failed)
                raise RollChangeError("🚨 Roll Finalization တစ်စိတ်တစ်ပိုင်း Update ဖြစ်ပြီး Rollback မပြည့်စုံပါ။ Database ကို ချက်ချင်းစစ်ဆေးပါ။")
            raise RollChangeError("⚠️ Request Status ပြောင်းလဲနေသောကြောင့် Finalization ကို ရပ်ပြီး Rollback လုပ်ပြီးပါပြီ။")

    try:
        await db.student_roll_audit.insert_many([
            {
                "action": "student_self_service_roll_change_finalized",
                "request_id": item["request_id"],
                "major": major,
                "student_tg_id": item.get("student_tg_id"),
                "student_name": item["student"].get("name"),
                "finalization_batch_id": batch_id,
                "finalized_by": admin_id,
                "timestamp": now_mm,
            }
            for item in changed
        ])
    except Exception:
        logger.exception("Roll changes finalized for %s but audit insert failed (batch %s)", major, batch_id)
    return {
        "major": major, "semester": semester, "academic_year": academic_year,
        "batch_id": batch_id, "count": len(changed),
        "students": [item["student"].get("name") or "Unknown" for item in changed],
        "notifications": [
            {
                "student_tg_id": item.get("student_tg_id"),
                "student_name": item["student"].get("name") or "Unknown",
                "old_roll_no": item.get("old_roll_no"),
                "new_roll_no": item.get("new_roll_no"),
            }
            for item in changed
        ],
    }


async def configure_roll_change_window(
    major_raw: str,
    action: str,
    admin_id: int,
    days: int = ROLL_CHANGE_WINDOW_DAYS_DEFAULT,
) -> dict[str, Any]:
    """Open a semester-scoped request window or close the active window."""
    major = normalize_major(major_raw)
    if not major:
        raise RollChangeError("Major code မမှန်ပါ။ CEIT, EC, EP, CIVIL, ME/MECH, MC, ARCHI ထဲမှ ရွေးပါ။")
    db = get_db(major=major)
    if db is None:
        raise RollChangeError("Database connection unavailable.")
    settings = await db.academic_settings.find_one({"major": major})
    semester, academic_year = _semester_context(settings)
    if action == "open":
        if semester is None or not academic_year:
            raise RollChangeError(
                f"[{major.upper()}] Semester / Academic Year မသတ်မှတ်ရသေးပါ။ "
                f"အရင် <code>/setsemester {major} &lt;semester_no&gt;</code> လုပ်ပါ။"
            )
        if days < 1 or days > ROLL_CHANGE_WINDOW_DAYS_MAX:
            raise RollChangeError(f"Window ရက်အရေအတွက်ကို 1 မှ {ROLL_CHANGE_WINDOW_DAYS_MAX} အတွင်း ထည့်ပါ။")
        now = utc_now()
        closes = now + timedelta(days=days)
        window = {
            "active": True,
            "semester": semester,
            "academic_year": academic_year,
            "opens_at": now,
            "closes_at": closes,
            "opened_by": admin_id,
            "opened_at": now,
        }
        await db.academic_settings.update_one(
            {"major": major},
            {"$set": {"major": major, "roll_change_window": window}},
            upsert=True,
        )
        return {"major": major, "action": "open", "semester": semester, "academic_year": academic_year,
                "opens_at": now, "closes_at": closes, "days": days}

    if action == "close":
        if not settings or not settings.get("roll_change_window"):
            raise RollChangeError(f"[{major.upper()}] Roll Change Window မဖွင့်ထားပါ။")
        now = utc_now()
        await db.academic_settings.update_one(
            {"major": major},
            {"$set": {
                "roll_change_window.active": False,
                "roll_change_window.closed_at": now,
                "roll_change_window.closed_by": admin_id,
            }},
        )
        return {"major": major, "action": "close", "closed_at": now}

    raise RollChangeError("အသုံးပြုပုံ: <code>/rollwindow &lt;major&gt; open [days]</code> သို့မဟုတ် <code>/rollwindow &lt;major&gt; close</code>")


async def cleanup_expired_roll_approval_messages(context) -> None:
    """Delete EC approval messages after their five-minute retention period."""
    db = get_db()
    if db is None:
        return
    now = utc_now()
    requests = await db.roll_change_requests.find({
        "status": {"$in": ["approved", "rejected", "conflict", "error", "expired"]},
        "delete_after": {"$lte": now},
        "messages_deleted": {"$ne": True},
    }).to_list(length=100)

    for request in requests:
        all_done = True
        for item in request.get("approval_messages", []):
            try:
                await context.bot.delete_message(
                    chat_id=int(item["chat_id"]),
                    message_id=int(item["message_id"]),
                )
            except Exception as exc:
                # A missing message is already effectively deleted. Other failures are retried.
                text = str(exc).lower()
                if "message to delete not found" in text or "message can't be deleted" in text or "message_id_invalid" in text:
                    continue
                all_done = False
                logger.warning("Could not delete roll approval message for request %s: %s", request.get("_id"), exc)
        if all_done:
            await db.roll_change_requests.update_one(
                {"_id": request["_id"], "messages_deleted": {"$ne": True}},
                {"$set": {"messages_deleted": True, "messages_deleted_at": now}},
            )


async def recover_stuck_roll_approvals(context) -> list[dict[str, Any]]:
    """Recover a request if the process stopped while an EC's decision was in progress."""
    db = get_db()
    if db is None:
        return []
    cutoff = utc_now() - timedelta(minutes=10)
    stuck = await db.roll_change_requests.find({
        "status": "processing",
        "decision_started_at": {"$lte": cutoff},
    }).to_list(length=50)
    recovered: list[dict[str, Any]] = []
    for request in stuck:
        if request.get("decision") == "reject":
            await db.roll_change_requests.update_one(
                {"_id": request["_id"], "status": "processing"},
                {"$set": {
                    "status": "rejected", "active": False, "decided_at": utc_now(),
                    "delete_after": utc_now() + timedelta(seconds=ROLL_APPROVAL_MESSAGE_TTL_SECONDS),
                }},
            )
            changed = await db.roll_change_requests.find_one({"_id": request["_id"]})
            if changed:
                recovered.append(changed)
            continue
        major = normalize_major(request.get("major"))
        scoped_db = get_db(major=major) if major else None
        student = None
        if scoped_db is not None:
            student = await scoped_db.student_info.find_one({"_id": request.get("student_record_id")})
        if student and student.get("roll_change_used_request_id") == request.get("_id"):
            await db.roll_change_requests.update_one(
                {"_id": request["_id"], "status": "processing"},
                {"$set": {
                    "status": "approved", "active": False, "decided_at": utc_now(),
                    "applied_roll_no": str(student.get("roll_no") or request.get("new_roll_no") or ""),
                    "delete_after": utc_now() + timedelta(seconds=ROLL_APPROVAL_MESSAGE_TTL_SECONDS),
                }},
            )
            changed = await db.roll_change_requests.find_one({"_id": request["_id"]})
            if changed:
                recovered.append(changed)
        else:
            # If no student update was committed, allow the ECs to retry the same request.
            await db.roll_change_requests.update_one(
                {"_id": request["_id"], "status": "processing"},
                {"$set": {"status": "pending", "decision_recovered_at": utc_now()},
                 "$unset": {"decision": "", "reviewed_by": "", "reviewed_by_username": "", "decision_started_at": ""}},
            )
    return recovered
