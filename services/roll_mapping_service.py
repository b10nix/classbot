"""Shared roll-mapping, staging, gap-fill, preview, and crash-safe commit engine."""
from __future__ import annotations

import hashlib
import html
import json
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from pymongo.errors import DuplicateKeyError

from database.db import get_db
from services.finance_service import build_major_filter, _is_transaction_unsupported_error
from services.major_service import extract_major_from_roll, normalize_major
from services.roll_number_service import (
    RollNumberError,
    format_roll_number,
    get_mm_now_str,
    normalize_roll_input,
    normalize_semester_input,
    parse_roll_number,
)
from services.roll_change_service import (
    RollChangeError,
    _as_utc,
    utc_now,
)

logger = logging.getLogger(__name__)

LOCK_TTL_SECONDS = 300
PREVIEW_TTL_SECONDS = 1800


def semester_key(value: Any) -> int | str | None:
    """Normalize Arabic/Roman semester labels using the same convention as /list."""
    if value is None or str(value).strip() == "":
        return None
    try:
        return normalize_semester_input(value)[0]
    except (RollNumberError, TypeError, ValueError):
        return str(value).strip().upper()


def year_key(value: Any) -> str | None:
    if value is None or str(value).strip() == "":
        return None
    return str(value).strip()


def _document_major(student: dict[str, Any]) -> str:
    stored = normalize_major(student.get("major"))
    if stored:
        return stored
    for field in ("roll_no", "legacy_roll_no"):
        inferred = extract_major_from_roll(str(student.get(field) or ""))
        if inferred:
            return inferred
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
        except (RollNumberError, TypeError, ValueError):
            continue
    return None


def _record_semester(student: dict[str, Any]) -> int | str | None:
    """Return the active semester on the student document (never roll_history)."""
    raw_semester = student.get("current_semester")
    if raw_semester is not None and str(raw_semester).strip() != "":
        return semester_key(raw_semester)
    for field in ("roll_no", "roll_number_str"):
        raw_roll = student.get(field)
        if raw_roll is None:
            continue
        try:
            parsed = parse_roll_number(str(raw_roll))
        except (RollNumberError, TypeError, ValueError):
            continue
        if parsed.get("semester") is not None:
            return semester_key(parsed["semester"])
    return None


def _student_in_target_semester(student: dict[str, Any], target_semester: int) -> bool:
    """Include records belonging to target_semester (or untagged legacy records)."""
    rec_sem = _record_semester(student)
    target_key = semester_key(target_semester)
    return rec_sem is None or rec_sem == target_key


def get_configured_expected_count(settings: dict[str, Any] | None) -> int | None:
    """Return /list's expected active student count only when its term matches current context."""
    if not settings or "list_total_students" not in settings:
        return None
    try:
        total = int(settings.get("list_total_students"))
    except (TypeError, ValueError):
        return None
    if not 1 <= total <= 999:
        return None
    if semester_key(settings.get("current_semester")) != semester_key(settings.get("list_total_semester")):
        return None
    if year_key(settings.get("academic_year")) != year_key(settings.get("list_total_academic_year")):
        return None
    return total


async def get_major_term_context(db, major_raw: str) -> tuple[str, int, str, dict[str, Any]]:
    major = normalize_major(major_raw)
    if not major:
        raise RollChangeError("Major code မမှန်ပါ။")
    settings = await db.academic_settings.find_one({"major": major}) or {}
    sem = semester_key(settings.get("current_semester"))
    year = year_key(settings.get("academic_year"))
    if not isinstance(sem, int) or not year:
        raise RollChangeError(
            f"⚠️ [{major.upper()}] လက်ရှိ Semester / Academic Year မသတ်မှတ်ရသေးပါ။\n"
            f"Admin က <code>/setsemester {major} &lt;semester_no&gt;</code> ဖြင့် သတ်မှတ်ပေးရန် လိုအပ်ပါသည်။"
        )
    return major, sem, year, settings


async def load_active_roster(db, major: str, semester: int) -> list[dict[str, Any]]:
    """Return active, non-transferred students in the target major & semester."""
    raw_students = await db.student_info.find(build_major_filter(major)).to_list(length=None)
    active: list[dict[str, Any]] = []
    for student in raw_students:
        if student.get("status") == "transferred":
            continue
        if _document_major(student) != major:
            continue
        if not _student_in_target_semester(student, semester):
            continue
        active.append(student)
    active.sort(key=lambda s: (_current_roll_number(s) or 999999, str(s.get("name") or "")))
    return active


def format_roll_label(student: dict[str, Any]) -> str:
    roll_num = _current_roll_number(student)
    if roll_num is not None:
        return f"{roll_num:02d}"
    return str(student.get("roll_no") or student.get("roll_number_str") or "?")


def _pick_latest_staged_map(staged_docs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    by_student: dict[str, dict[str, Any]] = {}
    for doc in staged_docs:
        sid = str(doc.get("student_record_id") or "")
        if not sid:
            continue
        existing = by_student.get(sid)
        if existing is None:
            by_student[sid] = doc
            continue
        prev_ts = _as_utc(existing.get("updated_at") or existing.get("approved_at")) or datetime.min.replace(tzinfo=timezone.utc)
        cur_ts = _as_utc(doc.get("updated_at") or doc.get("approved_at")) or datetime.min.replace(tzinfo=timezone.utc)
        if cur_ts >= prev_ts:
            by_student[sid] = doc
    return by_student


async def stage_manual_roll(
    db,
    *,
    major: str,
    semester: int,
    academic_year: str,
    student: dict[str, Any],
    new_roll_raw: int | str,
    actor_id: int,
    actor_username: str = "",
) -> dict[str, Any]:
    """Stage or update an EC/Admin-approved roll target without mutating live student_info."""
    if student.get("status") == "transferred":
        raise RollChangeError("⛔ Transferred/Dropout ဖြစ်ပြီးသား Student ကို Roll Stage လုပ်၍ မရပါ။")

    try:
        new_number, new_roll_str = normalize_roll_input(new_roll_raw)
    except RollNumberError as exc:
        raise RollChangeError("⚠️ Roll Number ကို 1 မှ 999 အတွင်း ဂဏန်းဖြင့် ထည့်ပါ။") from exc

    reserved_col = getattr(db, "reserved_rolls", None)
    if reserved_col is not None:
        reserved_doc = await reserved_col.find_one({
            "major": major,
            "semester": semester,
            "academic_year": academic_year,
            "roll_number": new_number,
            "status": "active",
        })
        if reserved_doc is not None:
            raise RollChangeError(
                f"🔒 Roll <code>{new_roll_str}</code> သည် Reserved Gap အဖြစ် သတ်မှတ်ထားသောကြောင့် "
                "Target Roll အဖြစ် Stage လုပ်၍ မရပါ။"
            )

    old_number = _current_roll_number(student)
    old_roll_str = f"{old_number:02d}" if old_number is not None else "?"
    student_record_id = student.get("_id")

    existing_staged = await db.roll_change_requests.find_one({
        "student_record_id": student_record_id,
        "major": major,
        "semester": semester,
        "academic_year": academic_year,
        "status": "approved",
        "finalization_status": "pending",
    })

    # If the EC sets the target roll back to the student's current roll, cancel staging.
    if old_number is not None and new_number == old_number:
        if existing_staged:
            await db.roll_change_requests.update_one(
                {"_id": existing_staged["_id"]},
                {"$set": {
                    "status": "cancelled",
                    "finalization_status": "cancelled",
                    "updated_at": utc_now(),
                    "cancelled_by": actor_id,
                }},
            )
            return {"action": "cleared", "old_roll": old_roll_str, "new_roll": new_roll_str}
        return {"action": "unchanged", "old_roll": old_roll_str, "new_roll": new_roll_str}

    now = utc_now()
    canonical = format_roll_number(major, semester, new_number)
    payload = {
        "student_tg_id": student.get("tg_id") or student.get("user_id"),
        "student_internal_id": student.get("internal_id"),
        "student_record_id": student_record_id,
        "student_name": str(student.get("name") or "Unknown"),
        "student_username": str(student.get("tg_username") or student.get("username") or ""),
        "major": major,
        "semester": semester,
        "academic_year": academic_year,
        "old_roll_no": str(student.get("roll_no") or old_roll_str),
        "old_roll_number": old_number,
        "old_roll_number_str": old_roll_str,
        "old_student_semester": student.get("current_semester"),
        "new_roll_no": new_roll_str,
        "new_roll_number": new_number,
        "new_canonical_roll": canonical,
        "approved_roll_no": new_roll_str,
        "approved_roll_number": new_number,
        "status": "approved",
        "active": False,
        "finalization_status": "pending",
        "approved_by": actor_id,
        "approved_by_username": actor_username or "",
        "approved_at": now,
        "updated_at": now,
        "staged_by": actor_id,
        "staged_source": "ec_preroll",
    }

    if existing_staged:
        await db.roll_change_requests.update_one(
            {"_id": existing_staged["_id"]},
            {"$set": payload},
        )
        req_id = str(existing_staged["_id"])
        action = "updated"
    else:
        req_id = uuid.uuid4().hex
        payload["_id"] = req_id
        payload["created_at"] = now
        payload["created_at_mm"] = get_mm_now_str()
        await db.roll_change_requests.insert_one(payload)
        action = "created"

    return {
        "action": action,
        "request_id": req_id,
        "old_roll": old_roll_str,
        "new_roll": new_roll_str,
        "student_name": payload["student_name"],
    }


def _resolve_batch_student(identifier: str, active_roster: list[dict[str, Any]]) -> dict[str, Any]:
    token = identifier.strip()
    if not token:
        raise RollChangeError("Identifier မပါဝင်ပါ။")

    lower = token.lower()
    if lower.startswith("tg:"):
        raw_tg = token[3:].strip()
        if not raw_tg.isdigit():
            raise RollChangeError(f"Telegram ID မမှန်ပါ: <code>{html.escape(token)}</code>")
        matches = [
            s for s in active_roster
            if str(s.get("tg_id") or s.get("user_id") or "") == raw_tg
        ]
        if not matches:
            raise RollChangeError(f"Active roster တွင် <code>{html.escape(token)}</code> ကို ရှာမတွေ့ပါ။")
        if len(matches) > 1:
            raise RollChangeError(f"<code>{html.escape(token)}</code> နဲ့ Student အများအပြားတွေ့နေပါသည်။")
        return matches[0]

    # Plain large integer (> 999) is treated as stable Telegram ID.
    if token.isdigit() and int(token) > 999:
        matches = [
            s for s in active_roster
            if str(s.get("tg_id") or s.get("user_id") or "") == token
        ]
        if not matches:
            raise RollChangeError(f"Telegram ID <code>{html.escape(token)}</code> ကို Active roster တွင် မတွေ့ပါ။")
        if len(matches) > 1:
            raise RollChangeError(f"Telegram ID <code>{html.escape(token)}</code> နဲ့ Student အများအပြားတွေ့နေပါသည်။")
        return matches[0]

    try:
        parsed = parse_roll_number(token)
    except RollNumberError as exc:
        raise RollChangeError(f"Roll identifier မမှန်ပါ: <code>{html.escape(token)}</code>") from exc

    old_num = parsed["roll_number"]
    matches = [s for s in active_roster if _current_roll_number(s) == old_num]
    if not matches:
        raise RollChangeError(f"Active roster တွင် Roll <code>{old_num:02d}</code> ကို ရှာမတွေ့ပါ။")
    if len(matches) > 1:
        ids_hint = ", ".join(
            f"<code>tg:{html.escape(str(s.get('tg_id') or s.get('user_id') or s.get('_id')))}</code>"
            for s in matches[:4]
        )
        raise RollChangeError(
            f"⚠️ Roll <code>{old_num:02d}</code> ကို Student {len(matches)} ဦး မျှသုံးနေသဖြင့် Ambiguous ဖြစ်နေပါသည်။\n"
            f"Telegram ID ဖြင့် ထည့်ပါ: {ids_hint}"
        )
    return matches[0]


async def stage_batch_rolls(
    db,
    *,
    major: str,
    semester: int,
    academic_year: str,
    raw_text: str,
    actor_id: int,
    actor_username: str = "",
) -> dict[str, Any]:
    """Validate an entire batch of `old:new` or `tg_id:new` edits before writing any."""
    tokens = [t.strip() for t in re.split(r"[\s,;]+", raw_text or "") if t.strip()]
    if not tokens:
        raise RollChangeError("⚠️ Edit pairs များ ထည့်ပါ။ ဥပမာ: <code>12:10 15:14</code>")

    active_roster = await load_active_roster(db, major, semester)
    validated_ops: list[tuple[dict[str, Any], int]] = []
    seen_student_ids: set[str] = set()
    errors: list[str] = []

    for tok in tokens:
        if ":" not in tok:
            errors.append(f"• Invalid format: <code>{html.escape(tok)}</code> (use <code>old:new</code>)")
            continue
        lhs, rhs = tok.rsplit(":", 1)
        if not lhs.strip() or not rhs.strip() or (":" in lhs and not lhs.strip().lower().startswith("tg:")):
            errors.append(f"• Invalid format: <code>{html.escape(tok)}</code>")
            continue
        try:
            student = _resolve_batch_student(lhs, active_roster)
            target_num, _ = normalize_roll_input(rhs)
        except RollChangeError as exc:
            errors.append(f"• {exc}")
            continue
        except RollNumberError:
            errors.append(f"• Target Roll မမှန်ပါ: <code>{html.escape(tok)}</code>")
            continue

        sid = str(student["_id"])
        if sid in seen_student_ids:
            errors.append(f"• Student <code>{html.escape(str(student.get('name') or sid))}</code> ကို တစ်ကြိမ်ထက်ပို၍ ထည့်ထားပါသည်။")
            continue
        seen_student_ids.add(sid)
        validated_ops.append((student, target_num))

    if errors:
        raise RollChangeError("❌ Batch validation မအောင်မြင်ပါ (မည်သည့် edit မှ မသိမ်းရသေးပါ):\n" + "\n".join(errors[:12]))

    results: list[dict[str, Any]] = []
    for student, target_num in validated_ops:
        res = await stage_manual_roll(
            db,
            major=major,
            semester=semester,
            academic_year=academic_year,
            student=student,
            new_roll_raw=target_num,
            actor_id=actor_id,
            actor_username=actor_username,
        )
        results.append(res)
    return {"count": len(results), "items": results}


async def mark_student_transferred(
    db,
    *,
    major: str,
    semester: int,
    academic_year: str,
    student_id: Any,
    actor_id: int,
    actor_username: str = "",
    reason: str = "",
) -> dict[str, Any]:
    """Soft-mark a student as transferred, audit it, and decrement /list expected count once."""
    student = await db.student_info.find_one({"_id": student_id})
    if not student:
        raise RollChangeError("❌ Student record ကို ရှာမတွေ့ပါ။")

    if student.get("status") == "transferred":
        return {"already_transferred": True, "decremented_list_total": False, "student": student}

    now = utc_now()
    now_mm = get_mm_now_str()
    prev_roll_num = _current_roll_number(student)
    prev_roll_display = str(student.get("roll_no") or format_roll_label(student))

    res = await db.student_info.update_one(
        {"_id": student["_id"], "status": {"$ne": "transferred"}},
        {"$set": {
            "status": "transferred",
            "transferred_at": now_mm,
            "transferred_at_utc": now,
            "transferred_by": actor_id,
            "transferred_by_username": actor_username or "",
            "transfer_reason": reason or "marked_transferred_via_preroll",
            "updated_at": now_mm,
        }},
    )
    if getattr(res, "modified_count", 0) != 1:
        refreshed = await db.student_info.find_one({"_id": student["_id"]})
        if refreshed and refreshed.get("status") == "transferred":
            return {"already_transferred": True, "decremented_list_total": False, "student": refreshed}
        raise RollChangeError("⚠️ Student record ပြောင်းလဲသွားသောကြောင့် Transferred မလုပ်နိုင်ပါ။")

    # Cancel any open/staged roll-change requests for this student in current term.
    await db.roll_change_requests.update_many(
        {
            "student_record_id": student["_id"],
            "major": major,
            "semester": semester,
            "academic_year": academic_year,
            "status": {"$in": ["preparing", "pending", "processing", "approved"]},
        },
        {"$set": {
            "status": "cancelled",
            "active": False,
            "finalization_status": "cancelled",
            "updated_at": now,
            "decision_error": "Student marked transferred.",
        }},
    )

    try:
        await db.student_roll_audit.insert_one({
            "action": "student_marked_transferred",
            "major": major,
            "semester": semester,
            "academic_year": academic_year,
            "internal_id": student.get("internal_id"),
            "student_record_id": student["_id"],
            "student_tg_id": student.get("tg_id") or student.get("user_id"),
            "student_name": student.get("name"),
            "previous_roll_no": prev_roll_display,
            "previous_roll_number": prev_roll_num,
            "transferred_by": actor_id,
            "transferred_by_username": actor_username or "",
            "transferred_at": now_mm,
            "reason": reason or "marked_transferred_via_preroll",
            "timestamp": now_mm,
        })
    except Exception:
        logger.exception("Failed to insert student_roll_audit for transfer of %s", student.get("_id"))

    decremented = False
    settings = await db.academic_settings.find_one({"major": major})
    expected_total = get_configured_expected_count(settings)
    if expected_total is not None and expected_total > 1:
        sem_k = semester_key(settings.get("current_semester"))
        yr_k = year_key(settings.get("academic_year"))
        dec_res = await db.academic_settings.update_one(
            {
                "major": major,
                "list_total_students": expected_total,
                "list_total_semester": sem_k,
                "list_total_academic_year": yr_k,
            },
            {"$inc": {"list_total_students": -1}},
        )
        decremented = getattr(dec_res, "modified_count", 0) == 1

    return {
        "already_transferred": False,
        "decremented_list_total": decremented,
        "previous_roll": prev_roll_display,
        "student": student,
    }


def calculate_unfilled_roll(old_roll: int, gaps: list[int]) -> int:
    """Shift an existing roll upward across sorted target empty gap positions."""
    new_roll = int(old_roll)
    for gap in sorted(set(int(g) for g in gaps)):
        if new_roll >= gap:
            new_roll += 1
    return new_roll


def _shift_with_reservations(base_num: int, applied_gaps: list[int], reserved_set: set[int]) -> int:
    """Shift a roll downward to close `applied_gaps` while skipping every `reserved_set` slot."""
    if not reserved_set:
        return base_num - sum(1 for g in applied_gaps if g < base_num)
    non_res_index = base_num - sum(1 for res in reserved_set if res < base_num)
    gap_shift = sum(1 for g in applied_gaps if g < base_num)
    target_index = non_res_index - gap_shift
    if target_index < 1:
        raise RollChangeError("⚠️ Roll gap calculation producing roll < 1; active roster inconsistency detected.")
    pos = 0
    seen = 0
    while seen < target_index:
        pos += 1
        if pos not in reserved_set:
            seen += 1
    return pos


async def ensure_reserved_roll_indexes(db) -> None:
    """Create indexes required for active persistent roll reservations."""
    if db is None:
        return
    reserved_col = getattr(db, "reserved_rolls", None)
    if reserved_col is None or not hasattr(reserved_col, "create_index"):
        return
    try:
        await reserved_col.create_index(
            [("major", 1), ("semester", 1), ("academic_year", 1), ("roll_number", 1)],
            unique=True,
            partialFilterExpression={"status": "active"},
            name="uniq_active_reserved_roll_per_term",
        )
        await reserved_col.create_index(
            [("major", 1), ("semester", 1), ("academic_year", 1), ("status", 1)],
            name="reserved_roll_term_lookup",
        )
    except Exception:
        logger.exception("Could not ensure reserved_rolls indexes")


async def load_active_reserved_rolls(
    db,
    major: str,
    semester: int,
    academic_year: str,
    *,
    session=None,
) -> list[dict[str, Any]]:
    """Return active persistent reserved-roll documents sorted ascending."""
    if db is None:
        return []
    reserved_col = getattr(db, "reserved_rolls", None)
    if reserved_col is None:
        return []
    kwargs = {"session": session} if session is not None else {}
    rows = await reserved_col.find(
        {
            "major": major,
            "semester": semester,
            "academic_year": academic_year,
            "status": "active",
        },
        **kwargs,
    ).to_list(length=None)
    rows.sort(key=lambda r: int(r.get("roll_number") or 0))
    return rows


async def build_roll_projection(
    db,
    *,
    major: str,
    semester: int,
    academic_year: str,
    mode: str = "finalize_as_is",
    selected_gaps: list[int] | None = None,
    fill_all: bool = False,
) -> dict[str, Any]:
    """Build projected roll mappings, conflict diagnostics, gaps, reservations, and snapshot digest."""
    settings = await db.academic_settings.find_one({"major": major}) or {}
    expected_count = get_configured_expected_count(settings)
    active_roster = await load_active_roster(db, major, semester)
    active_reserved = await load_active_reserved_rolls(db, major, semester, academic_year)
    reserved_rolls = sorted(int(r["roll_number"]) for r in active_reserved if r.get("roll_number") is not None)
    reserved_set = set(reserved_rolls)

    staged_docs = await db.roll_change_requests.find({
        "major": major,
        "semester": semester,
        "academic_year": academic_year,
        "status": "approved",
        "finalization_status": "pending",
    }).to_list(length=None)
    pending_docs = await db.roll_change_requests.find({
        "major": major,
        "semester": semester,
        "academic_year": academic_year,
        "active": True,
        "status": {"$in": ["preparing", "pending", "processing"]},
    }).to_list(length=None)

    staged_by_student = _pick_latest_staged_map(staged_docs)
    pending_by_student = {str(p.get("student_record_id") or ""): p for p in pending_docs if p.get("student_record_id")}

    use_staged = mode in {"finalize_as_is", "finalize_fill_gaps"}

    base_rows: list[dict[str, Any]] = []
    owners_by_roll: dict[int, list[dict[str, Any]]] = {}
    unchanged_rows: list[dict[str, Any]] = []
    staged_rows: list[dict[str, Any]] = []

    for student in active_roster:
        sid = str(student["_id"])
        old_num = _current_roll_number(student)
        req = staged_by_student.get(sid)
        pend = pending_by_student.get(sid)
        if use_staged and req is not None:
            base_num = int(req.get("approved_roll_number", req.get("new_roll_number")))
        else:
            base_num = old_num

        row = {
            "student": student,
            "student_id": sid,
            "old_roll": old_num,
            "base_roll": base_num,
            "staged_request": req,
            "pending_request": pend,
        }
        base_rows.append(row)
        if base_num is not None:
            owners_by_roll.setdefault(base_num, []).append(row)
        if req is not None:
            staged_rows.append(row)
        elif pend is None:
            unchanged_rows.append(row)

    conflicts: list[dict[str, Any]] = []
    for r_num, owners in sorted(owners_by_roll.items()):
        if len(owners) > 1 or r_num in reserved_set:
            conflicts.append({
                "roll_number": r_num,
                "owners": owners,
                "reserved_conflict": r_num in reserved_set,
            })

    occupied_rolls = sorted(owners_by_roll.keys())
    max_roll = max([occupied_rolls[-1] if occupied_rolls else 0] + [reserved_rolls[-1] if reserved_rolls else 0])
    # Ordinary vacant positions strictly exclude explicitly reserved roll positions.
    detected_gaps = [r for r in range(1, max_roll + 1) if r not in owners_by_roll and r not in reserved_set]

    fill_all_blocked_reason: str | None = None
    if mode == "finalize_fill_gaps" or fill_all:
        if pending_docs and mode == "finalize_fill_gaps":
            fill_all_blocked_reason = (
                f"⏳ EC Approval စောင့်ဆိုင်းနေသော Pending Request {len(pending_docs)} ခု ရှိနေသေးပါသည်။"
            )
        elif conflicts:
            fill_all_blocked_reason = "🔴 Target Roll Conflict များ ရှိနေသေးသဖြင့် Gap Fill မလုပ်နိုင်ပါ။"
        elif expected_count is None:
            fill_all_blocked_reason = (
                "⚠️ /list တွင် ယခု Semester အတွက် သတ်မှတ်ထားသော ကျောင်းသားဦးရေ မရှိသေးပါ။\n"
                "အရင်ဆုံး <code>/list</code> ကိုခေါ်၍ ကျောင်းသားဦးရေ သတ်မှတ်ပြီး Register စစ်ဆေးပါ။"
            )
        elif expected_count != len(active_roster):
            fill_all_blocked_reason = (
                f"⚠️ /list သတ်မှတ်ကျောင်းသားဦးရေ (<b>{expected_count}</b>) နှင့် Active Registered Student ဦးရေ "
                f"(<b>{len(active_roster)}</b>) မကိုက်ညီပါ (ကွာဟချက်: {expected_count - len(active_roster):+d})။\n"
                "Register မလုပ်ရသေးသော ကျောင်းသားများ ကျန်နေနိုင်သဖြင့် Automatic Fill All ကို ပိတ်ထားပါသည်။"
            )
        elif len(occupied_rolls) != len(active_roster):
            fill_all_blocked_reason = (
                f"⚠️ Active Student ({len(active_roster)}) နှင့် Unique Roll ({len(occupied_rolls)}) အရေအတွက် မတူညီပါ။"
            )

    applied_gaps: list[int] = []
    if fill_all:
        if fill_all_blocked_reason:
            applied_gaps = []
        else:
            applied_gaps = list(detected_gaps)
    elif selected_gaps:
        cleaned_gaps = sorted({int(g) for g in selected_gaps})
        for g in cleaned_gaps:
            if g < 1:
                raise RollChangeError(f"⚠️ Roll Gap <code>{g}</code> သည် 1 ထက်ငယ်နေပါသည်။")
            if g in reserved_set:
                raise RollChangeError(
                    f"🔒 Roll <code>{g:02d}</code> သည် Persistent Reserved Position ဖြစ်သဖြင့် "
                    "Gap Fill ဖြင့် ဖယ်ရှား၍ မရပါ။"
                )
            if g in owners_by_roll:
                raise RollChangeError(
                    f"❌ Roll <code>{g:02d}</code> သည် Active Student တစ်ဦး လက်ရှိယူထားသော Roll ဖြစ်သဖြင့် "
                    "Gap အဖြစ် ဖြည့်၍ မရပါ။"
                )
        applied_gaps = cleaned_gaps

    plan_items: list[dict[str, Any]] = []
    visible_changes: list[dict[str, Any]] = []
    projected_final_rolls: list[int] = []

    for row in base_rows:
        base_num = row["base_roll"]
        old_num = row["old_roll"]
        if base_num is None:
            continue
        final_num = _shift_with_reservations(base_num, applied_gaps, reserved_set)
        projected_final_rolls.append(final_num)

        req = row["staged_request"]
        if req is not None or final_num != old_num:
            item = {
                "student": row["student"],
                "student_id": row["student_id"],
                "student_record_id": row["student"]["_id"],
                "student_tg_id": row["student"].get("tg_id") or row["student"].get("user_id"),
                "student_name": str(row["student"].get("name") or "Unknown"),
                "old_roll_number": old_num,
                "old_roll_str": format_roll_label(row["student"]),
                "new_roll_number": final_num,
                "new_roll_str": f"{final_num:02d}",
                "staged_request": req,
                "request_id": str(req["_id"]) if req else None,
            }
            plan_items.append(item)
            if final_num != old_num:
                visible_changes.append(item)

    # Validate strict compact non-reserved invariant for Fill All when not blocked.
    if fill_all and not fill_all_blocked_reason and not conflicts:
        expected_slots: list[int] = []
        pos = 1
        while len(expected_slots) < len(active_roster):
            if pos not in reserved_set:
                expected_slots.append(pos)
            pos += 1
        if len(projected_final_rolls) != len(active_roster) or set(projected_final_rolls) != set(expected_slots):
            fill_all_blocked_reason = (
                "⚠️ Gap Fill တွက်ချက်မှုရလဒ်သည် compact non-reserved sequence မဖြစ်ပါ။ "
                "Student roll များနှင့် Reserved roll များကို ပြန်စစ်ဆေးပါ။"
            )

    digest_payload = {
        "major": major,
        "semester": semester,
        "academic_year": academic_year,
        "mode": mode,
        "expected_count": expected_count,
        "applied_gaps": applied_gaps,
        "reserved_rolls": [
            [str(r.get("_id")), int(r.get("roll_number") or 0)]
            for r in active_reserved
        ],
        "roster": [
            [
                str(s["_id"]),
                _current_roll_number(s),
                str(s.get("current_semester")),
                str(s.get("status") or ""),
            ]
            for s in sorted(active_roster, key=lambda x: str(x["_id"]))
        ],
        "staged": [
            [
                str(req["_id"]),
                str(req.get("student_record_id")),
                int(req.get("approved_roll_number", req.get("new_roll_number"))),
            ]
            for req in sorted(staged_by_student.values(), key=lambda x: str(x["_id"]))
        ],
        "pending_ids": sorted(str(p["_id"]) for p in pending_docs),
    }
    snapshot_hash = hashlib.sha256(
        json.dumps(digest_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    return {
        "major": major,
        "semester": semester,
        "academic_year": academic_year,
        "mode": mode,
        "expected_count": expected_count,
        "active_count": len(active_roster),
        "unique_roll_count": len(occupied_rolls),
        "active_roster": active_roster,
        "staged_requests": staged_docs,
        "staged_rows": staged_rows,
        "pending_requests": pending_docs,
        "unchanged_rows": unchanged_rows,
        "conflicts": conflicts,
        "detected_gaps": detected_gaps,
        "reserved_rolls": reserved_rolls,
        "active_reserved_docs": active_reserved,
        "applied_gaps": applied_gaps,
        "fill_all_blocked_reason": fill_all_blocked_reason,
        "plan_items": plan_items,
        "visible_changes": visible_changes,
        "snapshot_hash": snapshot_hash,
    }


async def build_unfill_projection(
    db,
    *,
    major: str,
    semester: int,
    academic_year: str,
    requested_gaps: list[int],
) -> dict[str, Any]:
    """Validate and project persistent reserved-roll insertion (/unfill)."""
    if not requested_gaps:
        raise RollChangeError("⚠️ Reserve လုပ်လိုသော Roll Number အနည်းဆုံး 1 ခု ထည့်ပါ။")

    cleaned_ints: list[int] = []
    for raw_g in requested_gaps:
        if isinstance(raw_g, bool) or not isinstance(raw_g, int) or raw_g < 1:
            raise RollChangeError(f"⚠️ Roll Number <code>{html.escape(str(raw_g))}</code> သည် 0 ထက်ကြီးသော ဂဏန်းဖြစ်ရပါမည်။")
        cleaned_ints.append(int(raw_g))
    gaps = sorted(set(cleaned_ints))

    settings = await db.academic_settings.find_one({"major": major}) or {}
    expected_count = get_configured_expected_count(settings)
    active_roster = await load_active_roster(db, major, semester)
    if not active_roster:
        raise RollChangeError(f"⚠️ [{major.upper()}] Semester {semester} တွင် Active Student မရှိပါ။")

    active_reserved = await load_active_reserved_rolls(db, major, semester, academic_year)
    reserved_by_roll: dict[int, dict[str, Any]] = {}
    for res_doc in active_reserved:
        r_num = res_doc.get("roll_number")
        if not isinstance(r_num, int) or r_num < 1:
            raise RollChangeError("⚠️ Reserved Roll data မမှန်ကန်သဖြင့် /unfill ကို ရပ်ဆိုင်းလိုက်ပါသည်။")
        if r_num in reserved_by_roll:
            raise RollChangeError(f"⚠️ Reserved Roll <code>{r_num:02d}</code> တွင် Duplicate ဖြစ်နေပါသည်။")
        reserved_by_roll[r_num] = res_doc

    owners_by_roll: dict[int, list[dict[str, Any]]] = {}
    for stu in active_roster:
        r_num = _current_roll_number(stu)
        if r_num is None or r_num < 1 or r_num > 999:
            raise RollChangeError(
                f"❌ Active student <code>{html.escape(str(stu.get('name') or stu.get('_id')))}</code> "
                "တွင် Roll Number မမှန်ကန်ပါ။ Database ကို အရင်စစ်ဆေးပါ။"
            )
        owners_by_roll.setdefault(r_num, []).append(stu)

    dupes = {r: len(rows) for r, rows in owners_by_roll.items() if len(rows) > 1}
    if dupes:
        dupe_str = ", ".join(f"{r:02d} ({cnt})" for r, cnt in sorted(dupes.items()))
        raise RollChangeError(
            f"❌ Active Roster တွင် Roll Duplicate များ ရှိနေသဖြင့် /unfill မလုပ်နိုင်ပါ: <code>{dupe_str}</code>"
        )

    overlap = sorted(set(owners_by_roll.keys()) & set(reserved_by_roll.keys()))
    if overlap:
        ov_str = ", ".join(f"{r:02d}" for r in overlap)
        raise RollChangeError(
            f"❌ Active Student နှင့် Reserved Position ထပ်နေပါသည် ({ov_str})။ Database ကို အရင်စစ်ပါ။"
        )

    all_current_positions = set(owners_by_roll.keys()) | set(reserved_by_roll.keys())
    max_current_roll = max(all_current_positions)
    max_allowed = min(999, max_current_roll + len(gaps))

    for gap in gaps:
        if gap < 1 or gap > max_allowed:
            raise RollChangeError(
                f"❌ Roll <code>{gap:02d}</code> သည် ခွင့်ပြုထားသော Range (<code>01–{max_allowed:02d}</code>) ပြင်ပရောက်နေပါသည်။"
            )
        if gap in reserved_by_roll:
            raise RollChangeError(
                f"🔒 Roll <code>{gap:02d}</code> သည် Reserve လုပ်ထားပြီးသား ဖြစ်ပါသည်။ ထပ်မံ Reserve မလုပ်နိုင်ပါ။"
            )
        if gap not in owners_by_roll:
            raise RollChangeError(
                f"⚠️ Roll <code>{gap:02d}</code> သည် လက်ရှိကတည်းက လွတ်နေသော (Empty) Roll ဖြစ်ပါသည်။\n"
                "Occupied ဖြစ်နေသော Roll Position ကိုသာ /unfill ဖြင့် Reserve လုပ်နိုင်ပါသည်။"
            )

    shifted_reservations: list[dict[str, Any]] = []
    final_reserved_positions: set[int] = set(gaps)
    for res_doc in active_reserved:
        old_res = int(res_doc["roll_number"])
        new_res = calculate_unfilled_roll(old_res, gaps)
        if new_res > 999:
            raise RollChangeError("❌ Reserved roll shift သည် 999 ထက် ကျော်လွန်နေပါသည်။")
        if new_res in final_reserved_positions:
            raise RollChangeError(f"❌ Reserved position collision at <code>{new_res:02d}</code>.")
        final_reserved_positions.add(new_res)
        shifted_reservations.append({
            "doc": res_doc,
            "reservation_id": res_doc["_id"],
            "old_roll": old_res,
            "old_roll_str": f"{old_res:02d}",
            "new_roll": new_res,
            "new_roll_str": f"{new_res:02d}",
            "changed": new_res != old_res,
        })

    plan_items: list[dict[str, Any]] = []
    visible_changes: list[dict[str, Any]] = []
    final_student_rolls: set[int] = set()
    highest_after = max(final_reserved_positions) if final_reserved_positions else 0

    for stu in active_roster:
        old_num = _current_roll_number(stu)
        assert old_num is not None
        new_num = calculate_unfilled_roll(old_num, gaps)
        if new_num > 999:
            raise RollChangeError("❌ Shift လုပ်ပြီးနောက် Roll Number 999 ကျော်သွားသဖြင့် လုပ်ဆောင်၍ မရပါ။")
        if new_num in final_student_rolls or new_num in final_reserved_positions:
            raise RollChangeError(f"❌ Projected collision at Roll <code>{new_num:02d}</code>.")
        final_student_rolls.add(new_num)
        highest_after = max(highest_after, new_num)
        if new_num != old_num:
            item = {
                "student": stu,
                "student_id": str(stu["_id"]),
                "student_record_id": stu["_id"],
                "student_tg_id": stu.get("tg_id") or stu.get("user_id"),
                "student_name": str(stu.get("name") or "Unknown"),
                "old_roll_number": old_num,
                "old_roll_str": format_roll_label(stu),
                "new_roll_number": new_num,
                "new_roll_str": f"{new_num:02d}",
                "staged_request": None,
                "request_id": None,
            }
            plan_items.append(item)
            visible_changes.append(item)

    digest_payload = {
        "major": major,
        "semester": semester,
        "academic_year": academic_year,
        "mode": "unfill",
        "expected_count": expected_count,
        "applied_gaps": gaps,
        "reserved_rolls": [
            [str(r.get("_id")), int(r.get("roll_number") or 0)]
            for r in active_reserved
        ],
        "roster": [
            [
                str(s["_id"]),
                _current_roll_number(s),
                str(s.get("current_semester")),
                str(s.get("status") or ""),
            ]
            for s in sorted(active_roster, key=lambda x: str(x["_id"]))
        ],
    }
    snapshot_hash = hashlib.sha256(
        json.dumps(digest_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    return {
        "major": major,
        "semester": semester,
        "academic_year": academic_year,
        "mode": "unfill",
        "expected_count": expected_count,
        "active_count": len(active_roster),
        "highest_before": max_current_roll,
        "highest_after": highest_after,
        "requested_gaps": gaps,
        "applied_gaps": gaps,
        "existing_reserved": [int(r["roll_number"]) for r in active_reserved],
        "shifted_reservations": shifted_reservations,
        "new_reservations": gaps,
        "final_reserved_positions": sorted(final_reserved_positions),
        "conflicts": [],
        "fill_all_blocked_reason": None,
        "plan_items": plan_items,
        "visible_changes": visible_changes,
        "snapshot_hash": snapshot_hash,
    }


async def create_roll_preview(
    db,
    *,
    actor_id: int,
    major: str,
    semester: int,
    academic_year: str,
    mode: str,
    selected_gaps: list[int] | None = None,
    fill_all: bool = False,
    roster_verified: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if mode == "unfill":
        projection = await build_unfill_projection(
            db,
            major=major,
            semester=semester,
            academic_year=academic_year,
            requested_gaps=list(selected_gaps or []),
        )
    else:
        projection = await build_roll_projection(
            db,
            major=major,
            semester=semester,
            academic_year=academic_year,
            mode=mode,
            selected_gaps=selected_gaps,
            fill_all=fill_all,
        )
        if fill_all and projection["fill_all_blocked_reason"]:
            raise RollChangeError(projection["fill_all_blocked_reason"])
        if projection["conflicts"]:
            raise RollChangeError("🔴 Roll Conflicts ရှိနေသေးသဖြင့် Preview မတည်ဆောက်နိုင်ပါ။ /preroll တွင် အရင်ပြင်ပါ။")

    token = uuid.uuid4().hex[:16]
    now = utc_now()
    preview_doc = {
        "_id": token,
        "token": token,
        "actor_id": int(actor_id),
        "major": major,
        "semester": semester,
        "academic_year": academic_year,
        "mode": mode,
        "selected_gaps": list(projection["applied_gaps"]),
        "fill_all": bool(fill_all),
        "roster_verified": bool(roster_verified),
        "snapshot_hash": projection["snapshot_hash"],
        "status": "pending",
        "created_at": now,
        "expires_at": now + timedelta(seconds=PREVIEW_TTL_SECONDS),
    }
    await db.roll_operation_previews.insert_one(preview_doc)
    return preview_doc, projection


async def _acquire_roll_lock(db, major: str, semester: int, actor_id: int, owner_token: str) -> None:
    lock_id = f"{major}:{semester}"
    now = utc_now()
    expires_at = now + timedelta(seconds=LOCK_TTL_SECONDS)

    # Clear genuinely expired lock first so crashed processes do not permanently wedge a major.
    existing = await db.roll_operation_locks.find_one({"_id": lock_id})
    if existing is not None:
        exp = _as_utc(existing.get("expires_at"))
        if exp is None or exp > now:
            raise RollChangeError(
                "⏳ ဤ Major နှင့် Semester အတွက် Roll Operation တစ်ခု လုပ်ဆောင်နေဆဲ ဖြစ်ပါသည်။ ခဏစောင့်ပြီး ပြန်စမ်းပါ။"
            )
        await db.roll_operation_locks.delete_one({"_id": lock_id, "owner_token": existing.get("owner_token")})

    try:
        await db.roll_operation_locks.insert_one({
            "_id": lock_id,
            "major": major,
            "semester": semester,
            "actor_id": actor_id,
            "owner_token": owner_token,
            "acquired_at": now,
            "expires_at": expires_at,
        })
    except DuplicateKeyError as exc:
        raise RollChangeError(
            "⏳ ဤ Major နှင့် Semester အတွက် Roll Operation တစ်ခု လုပ်ဆောင်နေဆဲ ဖြစ်ပါသည်။"
        ) from exc


async def _release_roll_lock(db, major: str, semester: int, owner_token: str) -> None:
    try:
        await db.roll_operation_locks.delete_one({"_id": f"{major}:{semester}", "owner_token": owner_token})
    except Exception:
        logger.warning("Could not release roll lock for %s:%s", major, semester)


def _change_source_for_mode(mode: str, has_staged_request: bool) -> str:
    if mode == "unfill":
        return "roll_unfill"
    if mode == "rollfill":
        return "roll_fill"
    if mode == "finalize_fill_gaps" and not has_staged_request:
        return "roll_finalize_gap_fill"
    return "student_roll_request_finalization"


def _build_plan_specs(
    projection: dict[str, Any],
    *,
    major: str,
    semester: int,
    academic_year: str,
    actor_id: int,
    actor_username: str,
    batch_id: str,
    now: datetime,
    now_mm: str,
    mode: str,
) -> list[dict[str, Any]]:
    specs: list[dict[str, Any]] = []
    for item in projection["plan_items"]:
        student = item["student"]
        req = item.get("staged_request")
        old_num = item["old_roll_number"]
        new_num = item["new_roll_number"]
        new_str = item["new_roll_str"]
        old_str = item["old_roll_str"]
        old_display = str(student.get("roll_no") or old_str)
        change_source = _change_source_for_mode(mode, req is not None)
        changed_by = int((req or {}).get("approved_by") or actor_id)
        changed_by_uname = str((req or {}).get("approved_by_username") or actor_username or "")

        history_entry = {
            "semester": semester,
            "roll_no": old_display,
            "roll_number": old_num,
            "roll_number_str": old_str,
            "archived_at": now_mm,
            "changed_by": changed_by,
            "changed_by_username": changed_by_uname,
            "change_source": change_source,
            "request_id": item.get("request_id"),
            "finalization_batch_id": batch_id,
        }
        set_fields: dict[str, Any] = {
            "major": major,
            "current_semester": semester,
            "roll_number": new_num,
            "roll_number_str": new_str,
            "roll_no": new_str,
            "updated_at": now_mm,
            "roll_last_changed_by": changed_by,
            "roll_last_changed_at": now_mm,
            "roll_finalize_batch_id": batch_id,
        }
        # Only mark self-service quota used when applying an actual student /roll request.
        if req is not None and req.get("staged_source") != "ec_preroll":
            set_fields.update({
                "roll_change_used": True,
                "roll_change_used_semester": semester,
                "roll_change_used_academic_year": academic_year,
                "roll_change_used_at": now,
                "roll_change_used_request_id": str(req["_id"]),
            })

        specs.append({
            "student_record_id": student["_id"],
            "student_tg_id": item.get("student_tg_id"),
            "student_name": item["student_name"],
            "internal_id": student.get("internal_id"),
            "old_roll_number": old_num,
            "old_roll_no": old_display,
            "new_roll_number": new_num,
            "new_roll_no": new_str,
            "request_id": item.get("request_id"),
            "change_source": change_source,
            "set_fields": set_fields,
            "history_entry": history_entry,
        })
    return specs


def _build_unfill_reservation_ops(
    projection: dict[str, Any],
    *,
    major: str,
    semester: int,
    academic_year: str,
    actor_id: int,
    actor_username: str,
    batch_id: str,
    now: datetime,
    now_mm: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    shift_ops: list[dict[str, Any]] = []
    for item in projection.get("shifted_reservations") or []:
        if not item.get("changed"):
            continue
        shift_ops.append({
            "reservation_id": item["reservation_id"],
            "old_roll": item["old_roll"],
            "new_roll": item["new_roll"],
            "new_roll_str": item["new_roll_str"],
            "history_entry": {
                "roll_number": item["old_roll"],
                "roll_number_str": item["old_roll_str"],
                "new_roll_number": item["new_roll"],
                "new_roll_number_str": item["new_roll_str"],
                "action": "shifted_by_unfill",
                "batch_id": batch_id,
                "actor_id": actor_id,
                "timestamp": now_mm,
            },
        })

    new_docs: list[dict[str, Any]] = []
    for r_num in projection.get("new_reservations") or []:
        r_str = f"{int(r_num):02d}"
        new_docs.append({
            "_id": uuid.uuid4().hex,
            "major": major,
            "semester": semester,
            "academic_year": academic_year,
            "roll_number": int(r_num),
            "roll_number_str": r_str,
            "status": "active",
            "created_by": actor_id,
            "created_by_username": actor_username or "",
            "created_at": now,
            "created_at_mm": now_mm,
            "updated_at": now,
            "updated_at_mm": now_mm,
            "reason": "reserved_via_unfill",
            "source_command": "unfill",
            "batch_id": batch_id,
            "position_history": [
                {
                    "roll_number": int(r_num),
                    "roll_number_str": r_str,
                    "action": "created",
                    "batch_id": batch_id,
                    "actor_id": actor_id,
                    "timestamp": now_mm,
                }
            ],
        })
    return shift_ops, new_docs


async def _verify_post_commit_invariants(
    db,
    *,
    major: str,
    semester: int,
    academic_year: str,
    specs: list[dict[str, Any]],
    fill_all: bool,
    mode: str = "",
    expected_reserved_positions: list[int] | None = None,
    session=None,
) -> None:
    kwargs = {"session": session} if session is not None else {}
    raw_students = await db.student_info.find(build_major_filter(major), **kwargs).to_list(length=None)
    roster = [
        s for s in raw_students
        if s.get("status") != "transferred"
        and _document_major(s) == major
        and _student_in_target_semester(s, semester)
    ]
    by_id = {str(s["_id"]): s for s in roster}

    for spec in specs:
        stu = by_id.get(str(spec["student_record_id"]))
        if stu is None or _current_roll_number(stu) != spec["new_roll_number"]:
            raise RollChangeError(
                f"🚨 Post-commit verification failed for {html.escape(spec['student_name'])} "
                f"(expected {spec['new_roll_no']})."
            )

    seen_rolls: dict[int, list[str]] = {}
    for s in roster:
        r_num = _current_roll_number(s)
        if r_num is not None:
            seen_rolls.setdefault(r_num, []).append(str(s.get("name") or s["_id"]))
    dupes = {r: names for r, names in seen_rolls.items() if len(names) > 1}
    if dupes:
        raise RollChangeError(f"🚨 Post-commit duplicate roll detected: {dupes}")

    active_reserved = await load_active_reserved_rolls(db, major, semester, academic_year, session=session)
    reserved_set = {int(r["roll_number"]) for r in active_reserved if r.get("roll_number") is not None}
    overlap = set(seen_rolls.keys()) & reserved_set
    if overlap:
        raise RollChangeError(f"🚨 Post-commit active student placed in reserved roll(s): {sorted(overlap)}")

    if mode == "unfill" and expected_reserved_positions is not None:
        if reserved_set != set(int(x) for x in expected_reserved_positions):
            raise RollChangeError(
                f"🚨 Post-commit reserved rolls mismatch: expected {sorted(expected_reserved_positions)}, got {sorted(reserved_set)}"
            )

    if fill_all:
        expected_slots: list[int] = []
        pos = 1
        while len(expected_slots) < len(roster):
            if pos not in reserved_set:
                expected_slots.append(pos)
            pos += 1
        if set(seen_rolls.keys()) != set(expected_slots) or len(roster) != sum(len(v) for v in seen_rolls.values()):
            raise RollChangeError("🚨 Post-commit compact non-reserved sequence verification failed.")


async def _commit_via_session(
    db,
    *,
    major: str,
    semester: int,
    academic_year: str,
    actor_id: int,
    batch_id: str,
    now: datetime,
    now_mm: str,
    mode: str,
    fill_all: bool,
    specs: list[dict[str, Any]],
    shift_reservations: list[dict[str, Any]],
    new_reservations: list[dict[str, Any]],
    expected_reserved_positions: list[int] | None,
    preview_token: str,
    summary: dict[str, Any],
) -> bool:
    """Attempt atomic multi-document transaction; return False if transactions are unsupported."""
    client = getattr(db, "client", None)
    if client is None or not hasattr(client, "start_session"):
        return False

    try:
        async with await client.start_session() as session:
            async with session.start_transaction():
                for spec in specs:
                    await db.student_info.update_one(
                        {"_id": spec["student_record_id"], "roll_finalize_batch_id": {"$ne": batch_id}},
                        {"$set": spec["set_fields"], "$push": {"roll_history": spec["history_entry"]}},
                        session=session,
                    )
                    if spec["request_id"]:
                        await db.roll_change_requests.update_one(
                            {"_id": spec["request_id"], "finalization_status": "pending"},
                            {"$set": {
                                "finalization_status": "applied",
                                "finalized_at": now,
                                "finalized_by": actor_id,
                                "finalization_batch_id": batch_id,
                                "applied_roll_no": spec["new_roll_no"],
                            }},
                            session=session,
                        )
                reserved_col = getattr(db, "reserved_rolls", None)
                if reserved_col is not None:
                    for op in shift_reservations:
                        await reserved_col.update_one(
                            {"_id": op["reservation_id"], "batch_id": {"$ne": batch_id}},
                            {
                                "$set": {
                                    "roll_number": op["new_roll"],
                                    "roll_number_str": op["new_roll_str"],
                                    "updated_at": now,
                                    "updated_at_mm": now_mm,
                                    "batch_id": batch_id,
                                },
                                "$push": {"position_history": op["history_entry"]},
                            },
                            session=session,
                        )
                    for rdoc in new_reservations:
                        await reserved_col.insert_one(rdoc, session=session)

                await _verify_post_commit_invariants(
                    db,
                    major=major,
                    semester=semester,
                    academic_year=academic_year,
                    specs=specs,
                    fill_all=fill_all,
                    mode=mode,
                    expected_reserved_positions=expected_reserved_positions,
                    session=session,
                )
                audit_rows = [
                    {
                        "action": spec["change_source"],
                        "request_id": spec["request_id"],
                        "major": major,
                        "semester": semester,
                        "academic_year": academic_year,
                        "student_tg_id": spec["student_tg_id"],
                        "student_name": spec["student_name"],
                        "old_roll_no": spec["old_roll_no"],
                        "new_roll_no": spec["new_roll_no"],
                        "finalization_batch_id": batch_id,
                        "finalized_by": actor_id,
                        "timestamp": now_mm,
                    }
                    for spec in specs
                ]
                for rdoc in new_reservations:
                    audit_rows.append({
                        "action": "roll_reserved",
                        "major": major,
                        "semester": semester,
                        "academic_year": academic_year,
                        "roll_number": rdoc["roll_number"],
                        "new_roll_no": rdoc["roll_number_str"],
                        "reservation_id": rdoc["_id"],
                        "finalization_batch_id": batch_id,
                        "finalized_by": actor_id,
                        "timestamp": now_mm,
                    })
                if audit_rows:
                    await db.student_roll_audit.insert_many(audit_rows, session=session)
                await db.roll_operation_previews.update_one(
                    {"_id": preview_token},
                    {"$set": {"status": "applied", "applied_at": now, "batch_id": batch_id, "result": summary}},
                    session=session,
                )
        return True
    except Exception as exc:
        if _is_transaction_unsupported_error(exc):
            logger.info("MongoDB transactions unsupported; falling back to two-phase roll journal.")
            return False
        raise


async def _apply_journal_batch(db, batch_doc: dict[str, Any]) -> None:
    """Idempotently execute or recover a two-phase roll commit batch."""
    batch_id = str(batch_doc["_id"])
    major = str(batch_doc["major"])
    semester = int(batch_doc["semester"])
    academic_year = str(batch_doc["academic_year"])
    actor_id = int(batch_doc["actor_id"])
    mode = str(batch_doc.get("mode") or "")
    fill_all = bool(batch_doc.get("fill_all"))
    now = _as_utc(batch_doc.get("created_at")) or utc_now()
    now_mm = str(batch_doc.get("created_at_mm") or get_mm_now_str())
    specs = list(batch_doc.get("plan") or [])
    shift_reservations = list(batch_doc.get("shift_reservations") or [])
    new_reservations = list(batch_doc.get("new_reservations") or [])
    expected_reserved_positions = batch_doc.get("expected_reserved_positions")

    for spec in specs:
        await db.student_info.update_one(
            {"_id": spec["student_record_id"], "roll_finalize_batch_id": {"$ne": batch_id}},
            {"$set": spec["set_fields"], "$push": {"roll_history": spec["history_entry"]}},
        )
        if spec.get("request_id"):
            await db.roll_change_requests.update_one(
                {"_id": spec["request_id"], "finalization_status": "pending"},
                {"$set": {
                    "finalization_status": "applied",
                    "finalized_at": now,
                    "finalized_by": actor_id,
                    "finalization_batch_id": batch_id,
                    "applied_roll_no": spec["new_roll_no"],
                }},
            )

    reserved_col = getattr(db, "reserved_rolls", None)
    if reserved_col is not None:
        for op in shift_reservations:
            await reserved_col.update_one(
                {"_id": op["reservation_id"], "batch_id": {"$ne": batch_id}},
                {
                    "$set": {
                        "roll_number": op["new_roll"],
                        "roll_number_str": op["new_roll_str"],
                        "updated_at": now,
                        "updated_at_mm": now_mm,
                        "batch_id": batch_id,
                    },
                    "$push": {"position_history": op["history_entry"]},
                },
            )
        for rdoc in new_reservations:
            existing_res = await reserved_col.find_one({"_id": rdoc["_id"]})
            if existing_res is None:
                try:
                    await reserved_col.insert_one(rdoc)
                except DuplicateKeyError:
                    pass

    await _verify_post_commit_invariants(
        db,
        major=major,
        semester=semester,
        academic_year=academic_year,
        specs=specs,
        fill_all=fill_all,
        mode=mode,
        expected_reserved_positions=expected_reserved_positions,
    )

    audit_rows = [
        {
            "action": spec["change_source"],
            "request_id": spec.get("request_id"),
            "major": major,
            "semester": semester,
            "academic_year": academic_year,
            "student_tg_id": spec.get("student_tg_id"),
            "student_name": spec.get("student_name"),
            "old_roll_no": spec.get("old_roll_no"),
            "new_roll_no": spec.get("new_roll_no"),
            "finalization_batch_id": batch_id,
            "finalized_by": actor_id,
            "timestamp": now_mm,
        }
        for spec in specs
    ]
    for rdoc in new_reservations:
        audit_rows.append({
            "action": "roll_reserved",
            "major": major,
            "semester": semester,
            "academic_year": academic_year,
            "roll_number": rdoc["roll_number"],
            "new_roll_no": rdoc["roll_number_str"],
            "reservation_id": rdoc["_id"],
            "finalization_batch_id": batch_id,
            "finalized_by": actor_id,
            "timestamp": now_mm,
        })
    if audit_rows:
        try:
            await db.student_roll_audit.insert_many(audit_rows)
        except Exception:
            logger.exception("Roll audit insert failed for batch %s", batch_id)

    await db.roll_commit_batches.update_one(
        {"_id": batch_id},
        {"$set": {"status": "committed", "committed_at": utc_now(), "committed_at_mm": get_mm_now_str()}},
    )


async def commit_roll_preview(
    db,
    *,
    token: str,
    actor_id: int,
    actor_username: str = "",
) -> dict[str, Any]:
    """Verify preview freshness, acquire lock, commit crash-safely, and verify invariants."""
    preview = await db.roll_operation_previews.find_one({"_id": token})
    if not preview:
        raise RollChangeError("❌ Preview session ကို ရှာမတွေ့ပါ။ အစမှ ပြန်စတင်ပါ။")
    if int(preview.get("actor_id") or 0) != int(actor_id):
        raise RollChangeError("⛔ ဤ Confirmation button ကို မူလစတင်သူ Admin/EC သာ နှိပ်နိုင်ပါသည်။")

    status = preview.get("status")
    if status == "applied" and isinstance(preview.get("result"), dict):
        return {**preview["result"], "deduplicated": True}
    if status == "cancelled":
        raise RollChangeError("🚫 ဤ Preview ကို ပယ်ဖျက်ပြီးဖြစ်ပါသည်။")
    if status == "stale":
        raise RollChangeError("⚠️ Data ပြောင်းလဲသွားသောကြောင့် ဤ Preview သက်တမ်းကုန်သွားပါပြီ။ Preview အသစ်ပြန်ထုတ်ပါ။")

    exp = _as_utc(preview.get("expires_at"))
    if exp is not None and utc_now() > exp:
        await db.roll_operation_previews.update_one({"_id": token}, {"$set": {"status": "stale"}})
        raise RollChangeError("⌛ Preview သက်တမ်းကုန်သွားပါပြီ။ Command ကို ပြန်ခေါ်ပြီး Preview အသစ်ထုတ်ပါ။")

    major = str(preview["major"])
    semester = int(preview["semester"])
    academic_year = str(preview["academic_year"])
    mode = str(preview["mode"])
    fill_all = bool(preview.get("fill_all"))
    selected_gaps = list(preview.get("selected_gaps") or [])

    lock_owner = uuid.uuid4().hex
    await _acquire_roll_lock(db, major, semester, actor_id, lock_owner)
    try:
        # Re-read inside lock for idempotency & staleness verification.
        latest_preview = await db.roll_operation_previews.find_one({"_id": token})
        if latest_preview and latest_preview.get("status") == "applied" and isinstance(latest_preview.get("result"), dict):
            return {**latest_preview["result"], "deduplicated": True}

        if mode == "unfill":
            fresh_proj = await build_unfill_projection(
                db,
                major=major,
                semester=semester,
                academic_year=academic_year,
                requested_gaps=selected_gaps,
            )
        else:
            fresh_proj = await build_roll_projection(
                db,
                major=major,
                semester=semester,
                academic_year=academic_year,
                mode=mode,
                selected_gaps=None if fill_all else selected_gaps,
                fill_all=fill_all,
            )
        if fresh_proj["snapshot_hash"] != preview.get("snapshot_hash"):
            await db.roll_operation_previews.update_one({"_id": token}, {"$set": {"status": "stale"}})
            raise RollChangeError(
                "⚠️ Preview ထုတ်ပြီးနောက် Student/Roll data ပြောင်းလဲသွားပါသည်။\n"
                "လုံခြုံရေးအတွက် ဤ Preview ကို ငြင်းပယ်လိုက်ပါသည်။ Command ကို ပြန်ခေါ်ပြီး Preview အသစ်စစ်ပါ။"
            )
        if fill_all and fresh_proj["fill_all_blocked_reason"]:
            raise RollChangeError(fresh_proj["fill_all_blocked_reason"])
        if fresh_proj["conflicts"]:
            raise RollChangeError("🔴 Roll Conflicts ရှိနေသေးသဖြင့် Commit မလုပ်နိုင်ပါ။ /preroll တွင် အရင်ပြင်ပါ။")

        batch_id = uuid.uuid4().hex
        now = utc_now()
        now_mm = get_mm_now_str()
        specs = _build_plan_specs(
            fresh_proj,
            major=major,
            semester=semester,
            academic_year=academic_year,
            actor_id=actor_id,
            actor_username=actor_username,
            batch_id=batch_id,
            now=now,
            now_mm=now_mm,
            mode=mode,
        )
        shift_reservations: list[dict[str, Any]] = []
        new_reservations: list[dict[str, Any]] = []
        expected_reserved_positions: list[int] | None = None
        if mode == "unfill":
            shift_reservations, new_reservations = _build_unfill_reservation_ops(
                fresh_proj,
                major=major,
                semester=semester,
                academic_year=academic_year,
                actor_id=actor_id,
                actor_username=actor_username,
                batch_id=batch_id,
                now=now,
                now_mm=now_mm,
            )
            expected_reserved_positions = list(fresh_proj["final_reserved_positions"])

        notifications = [
            {
                "student_record_id": s["student_record_id"],
                "student_tg_id": s["student_tg_id"],
                "student_name": s["student_name"],
                "old_roll_no": s["old_roll_no"],
                "new_roll_no": s["new_roll_no"],
            }
            for s in specs
            if s["old_roll_number"] != s["new_roll_number"]
        ]
        summary = {
            "major": major,
            "semester": semester,
            "academic_year": academic_year,
            "mode": mode,
            "batch_id": batch_id,
            "count": len(notifications),
            "planned_count": len(specs),
            "fill_all": fill_all,
            "applied_gaps": list(fresh_proj["applied_gaps"]),
            "new_reservations": list(fresh_proj.get("new_reservations") or []),
            "reserved_rolls": (
                list(fresh_proj["final_reserved_positions"])
                if mode == "unfill"
                else list(fresh_proj.get("reserved_rolls") or [])
            ),
            "notifications": notifications,
            "deduplicated": False,
        }

        used_tx = await _commit_via_session(
            db,
            major=major,
            semester=semester,
            academic_year=academic_year,
            actor_id=actor_id,
            batch_id=batch_id,
            now=now,
            now_mm=now_mm,
            mode=mode,
            fill_all=fill_all,
            specs=specs,
            shift_reservations=shift_reservations,
            new_reservations=new_reservations,
            expected_reserved_positions=expected_reserved_positions,
            preview_token=token,
            summary=summary,
        )
        if not used_tx:
            batch_doc = {
                "_id": batch_id,
                "major": major,
                "semester": semester,
                "academic_year": academic_year,
                "mode": mode,
                "actor_id": actor_id,
                "fill_all": fill_all,
                "selected_gaps": list(fresh_proj["applied_gaps"]),
                "plan": specs,
                "shift_reservations": shift_reservations,
                "new_reservations": new_reservations,
                "expected_reserved_positions": expected_reserved_positions,
                "status": "applying",
                "created_at": now,
                "created_at_mm": now_mm,
            }
            await db.roll_commit_batches.insert_one(batch_doc)
            await _apply_journal_batch(db, batch_doc)
            await db.roll_operation_previews.update_one(
                {"_id": token},
                {"$set": {"status": "applied", "applied_at": now, "batch_id": batch_id, "result": summary}},
            )

        return summary
    finally:
        await _release_roll_lock(db, major, semester, lock_owner)


async def recover_interrupted_roll_batches(major: str | None = None) -> dict[str, int]:
    """Recover any two-phase roll commit batches left in `applying` state after a crash."""
    m = normalize_major(major) if major else None
    db = get_db(major=m) if m else get_db()
    if db is None:
        return {"checked": 0, "recovered": 0, "failed": 0}

    query: dict[str, Any] = {"status": "applying"}
    if m:
        query["major"] = m
    batches = await db.roll_commit_batches.find(query).to_list(length=None)
    recovered = 0
    failed = 0
    for batch_doc in batches:
        try:
            await _apply_journal_batch(db, batch_doc)
            recovered += 1
        except Exception:
            logger.exception("Failed to recover roll commit batch %s", batch_doc.get("_id"))
            failed += 1
    return {"checked": len(batches), "recovered": recovered, "failed": failed}


async def upsert_notification_outbox(
    db,
    *,
    batch_id: str,
    major: str,
    semester: int,
    mode: str,
    notifications: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Create or load idempotent outbox records for affected students in a committed batch."""
    now = utc_now()
    now_mm = get_mm_now_str()
    outbox_col = getattr(db, "roll_notification_outbox", None) if db is not None else None
    entries: list[dict[str, Any]] = []

    for item in notifications:
        target_key = item.get("student_record_id") or item.get("student_tg_id") or uuid.uuid4().hex
        outbox_id = f"{batch_id}:{target_key}"
        if outbox_col is not None:
            existing = await outbox_col.find_one({"_id": outbox_id})
            if existing is not None:
                entries.append(existing)
                continue

        doc = {
            "_id": outbox_id,
            "batch_id": batch_id,
            "major": major,
            "semester": semester,
            "mode": mode,
            "student_record_id": item.get("student_record_id"),
            "student_tg_id": item.get("student_tg_id"),
            "student_name": item.get("student_name") or "Unknown",
            "old_roll_no": item.get("old_roll_no"),
            "new_roll_no": item.get("new_roll_no"),
            "status": "pending",
            "attempts": 0,
            "last_error": None,
            "created_at": now,
            "created_at_mm": now_mm,
            "updated_at": now,
        }
        if outbox_col is not None:
            try:
                await outbox_col.insert_one(doc)
            except DuplicateKeyError:
                existing = await outbox_col.find_one({"_id": outbox_id})
                if existing is not None:
                    entries.append(existing)
                    continue
        entries.append(doc)
    return entries


async def mark_notification_outbox_status(
    db,
    outbox_id: str,
    *,
    status: str,
    error: str | None = None,
) -> None:
    if db is None:
        return
    outbox_col = getattr(db, "roll_notification_outbox", None)
    if outbox_col is None:
        return
    now = utc_now()
    set_fields: dict[str, Any] = {
        "status": status,
        "last_error": error,
        "updated_at": now,
        "updated_at_mm": get_mm_now_str(),
    }
    if status == "sent":
        set_fields["sent_at"] = now
    try:
        await outbox_col.update_one(
            {"_id": outbox_id},
            {"$set": set_fields, "$inc": {"attempts": 1}},
        )
    except Exception:
        logger.warning("Could not update notification outbox %s", outbox_id)


async def record_notification_delivery(
    db,
    batch_id: str,
    *,
    summary: dict[str, Any],
    failures: list[dict[str, Any]],
) -> None:
    if db is None:
        return
    try:
        await db.roll_commit_batches.update_one(
            {"_id": batch_id},
            {"$set": {
                "notification_summary": summary,
                "notification_failures": failures,
                "notifications_updated_at": utc_now(),
            }},
        )
    except Exception:
        logger.warning("Could not store notification summary for roll batch %s", batch_id)


async def record_notification_failures(db, batch_id: str, failures: list[dict[str, Any]]) -> None:
    if db is None or not failures:
        return
    try:
        await db.roll_commit_batches.update_one(
            {"_id": batch_id},
            {"$set": {"notification_failures": failures}},
        )
    except Exception:
        logger.warning("Could not store notification_failures for roll batch %s", batch_id)
