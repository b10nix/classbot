"""EC/Super Admin force-update workflow for a student's current roll number."""
from __future__ import annotations

import html
import logging
import re

from telegram import Update
from telegram.ext import ContextTypes
from telegram.constants import ParseMode

from database.db import get_db
from services.finance_service import build_major_filter
from services.major_service import get_user_major, is_major_authorized, normalize_major, extract_major_from_roll
from services.roll_number_service import (
    RollNumberError,
    SemesterNotConfiguredError,
    format_roll_number,
    get_current_semester,
    get_mm_now_str,
    normalize_roll_input,
    normalize_semester_input,
    parse_roll_number,
)

logger = logging.getLogger(__name__)


def _document_major(student: dict) -> str:
    """Resolve a record's Major without mistaking legacy non-CEIT records for CEIT."""
    stored = normalize_major(student.get("major"))
    if stored:
        return stored
    for field in ("roll_no", "legacy_roll_no"):
        inferred = extract_major_from_roll(str(student.get(field) or ""))
        if inferred:
            return inferred
    # Legacy numeric-only untagged records are treated as CEIT by the existing
    # build_major_filter compatibility rule.
    return "ceit"


def _current_roll_number(student: dict, fallback: int) -> int:
    value = student.get("roll_number")
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    try:
        return parse_roll_number(str(student.get("roll_no") or fallback))["roll_number"]
    except RollNumberError:
        return fallback


def _document_semester(student: dict) -> int | None:
    """Resolve the semester of a student's current roll record."""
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


def _matches_semester(student: dict, semester: int) -> bool:
    """Only active students occupying the exact target semester block a duplicate roll."""
    if student.get("status") == "transferred":
        return False
    record_semester = _document_semester(student)
    return record_semester == int(semester)


def _history_has_roll(student: dict, semester: int, roll_number: int) -> bool:
    """Return whether a previous-semester roll is archived in roll_history.

    /setsemester ... Advance Existing Roll Prefixes updates current_semester on
    the live student document and moves the old semester/roll into roll_history.
    Force-roll lookup must therefore search this history when an explicit source
    semester is supplied.
    """
    history = student.get("roll_history") or []
    if not isinstance(history, list):
        return False
    for entry in history:
        if not isinstance(entry, dict):
            continue
        try:
            history_semester = int(entry.get("semester"))
        except (TypeError, ValueError):
            continue
        if history_semester != int(semester):
            continue
        value = entry.get("roll_number")
        try:
            if value is not None and int(value) == int(roll_number):
                return True
        except (TypeError, ValueError):
            pass
        for field in ("roll_no", "roll_number_str", "legacy_roll_no"):
            raw = entry.get(field)
            if raw is None:
                continue
            try:
                if parse_roll_number(str(raw))["roll_number"] == int(roll_number):
                    return True
            except (RollNumberError, TypeError, ValueError):
                continue
    return False


def _has_live_roll(student: dict, roll_number: int) -> bool:
    """Check only the live roll fields, not archived history."""
    return _current_roll_number(student, -1) == int(roll_number)


async def force_roll_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Force a student's roll into the configured semester.

    Usage:
      /forceroll <old_roll> <new_roll>
      /forceroll <major> <old_roll> <new_roll>
      /forceroll <major> <old_roll> <new_roll> <source_semester>
      /forceroll <major> <old_roll> <new_roll> <source_semester> <student_tg_id>

    The duplicate check is scoped to the target (active) semester. Historical
    records from other semesters do not reserve the same numeric roll.
    """
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if message is None or user is None:
        return

    if chat is not None and chat.type != "private":
        await message.reply_text(
            "🔒 ဒီလုပ်ဆောင်ချက်ကို Student အချက်အလက်မပေါက်ကြားစေရန် Bot DM ထဲမှာပဲ အသုံးပြုပါ။"
        )
        return

    args = list(context.args or [])
    target_major = None
    old_raw = None
    new_raw = None
    source_semester = None
    target_tg_id = None

    if len(args) == 2:
        target_major = await get_user_major(user.id)
        old_raw, new_raw = args
        if target_major is None:
            await message.reply_text(
                "⚠️ သင့် Active Major မသတ်မှတ်ထားပါ သို့မဟုတ် Major အများအပြားအတွက် EC ဖြစ်နေပါသည်။\n"
                "အသုံးပြုရန်: <code>/forceroll &lt;major&gt; &lt;old_roll&gt; &lt;new_roll&gt;</code>",
                parse_mode=ParseMode.HTML,
            )
            return
    elif len(args) in (3, 4, 5):
        target_major = normalize_major(args[0])
        old_raw, new_raw = args[1], args[2]
        if target_major is None:
            await message.reply_text(
                "⚠️ Major code မမှန်ပါ။ CEIT, EC, EP, CIVIL, MECH/ME, MC, ARCHI ထဲမှ ရွေးပါ။"
            )
            return
        if len(args) >= 4:
            try:
                source_semester = normalize_semester_input(args[3])[0]
            except RollNumberError as exc:
                await message.reply_text(
                    f"⚠️ Source Semester မှားနေပါသည်: {html.escape(str(exc))}",
                    parse_mode=ParseMode.HTML,
                )
                return
        if len(args) == 5:
            try:
                target_tg_id = int(args[4])
                if target_tg_id <= 0:
                    raise ValueError
            except ValueError:
                await message.reply_text("⚠️ Student Telegram ID ကို ဂဏန်းအဖြစ် မှန်ကန်စွာ ထည့်ပါ။")
                return
    else:
        await message.reply_text(
            "🛠️ <b>EC Force Roll Change</b>\n\n"
            "မိမိတာဝန်ယူထားသော Major:\n"
            "<code>/forceroll &lt;old_roll&gt; &lt;new_roll&gt;</code>\n"
            "ဥပမာ: <code>/forceroll 43 28</code>\n\n"
            "Major သတ်မှတ်ရန်:\n"
            "<code>/forceroll &lt;major&gt; &lt;old_roll&gt; &lt;new_roll&gt;</code>\n"
            "ဥပမာ: <code>/forceroll ceit 38 42</code>\n\n"
            "Roll တူပြီး Semester မတူသော record ကို ရွေးရန်:\n"
            "<code>/forceroll &lt;major&gt; &lt;old_roll&gt; &lt;new_roll&gt; &lt;source_semester&gt;</code>\n"
            "ဥပမာ: <code>/forceroll ceit 38 38 2</code>\n\n"
            "တူညီသော Semester ထဲမှာလည်း record အများအပြားရှိပါက Telegram ID ထည့်ပါ:\n"
            "<code>/forceroll ceit 38 38 2 123456789</code>\n\n"
            "⚠️ သက်ဆိုင်ရာ Major EC သို့မဟုတ် Super Admin သာ သုံးနိုင်ပါသည်။",
            parse_mode=ParseMode.HTML,
        )
        return

    if not await is_major_authorized(user.id, target_major):
        await message.reply_text("⛔ ဒီ Major ရဲ့ Roll Number ကို ပြင်ဆင်ခွင့်မရှိပါ။")
        return

    try:
        parsed_old = parse_roll_number(old_raw)
        if parsed_old.get("major") and parsed_old["major"] != target_major:
            await message.reply_text(
                f"⛔ ထည့်ထားသော Old Roll သည် {parsed_old['major'].upper()} ဖြစ်ပြီး target Major က "
                f"{target_major.upper()} ဖြစ်နေပါသည်။"
            )
            return
        old_number = parsed_old["roll_number"]
        parsed_source_semester = parsed_old.get("semester")
        if source_semester is None and parsed_source_semester is not None:
            source_semester = int(parsed_source_semester)
        elif (
            source_semester is not None
            and parsed_source_semester is not None
            and int(source_semester) != int(parsed_source_semester)
        ):
            await message.reply_text("⚠️ Old Roll ထဲက Semester နဲ့ Source Semester မကိုက်ညီပါ။")
            return
        new_number, new_roll_str = normalize_roll_input(new_raw)
        semester = await get_current_semester(target_major, strict=True)
        canonical_new = format_roll_number(target_major, semester, new_number)
    except SemesterNotConfiguredError as exc:
        await message.reply_text(str(exc), parse_mode=ParseMode.HTML)
        return
    except RollNumberError as exc:
        await message.reply_text(f"⚠️ Roll Number မှားနေပါသည်: {html.escape(str(exc))}", parse_mode=ParseMode.HTML)
        return

    db = get_db(major=target_major)
    if db is None:
        await message.reply_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
        return

    major_filter = build_major_filter(target_major)
    old_roll_regex = re.compile(rf"(?:^|-)0*{old_number}$", re.IGNORECASE)
    live_roll_filter = {"$or": [
        {"roll_number": old_number},
        {"roll_number_str": old_roll_regex},
        {"roll_no": old_roll_regex},
        {"legacy_roll_no": old_roll_regex},
    ]}
    old_query = {"$and": [major_filter, live_roll_filter]}
    if source_semester is not None:
        # After "Advance Existing Roll Prefixes", current_semester is already
        # the new semester and the previous roll lives in roll_history. Search
        # both the live fields and the archived source-semester entry.
        old_query = {"$and": [
            major_filter,
            {"$or": [
                live_roll_filter,
                {"roll_history": {"$elemMatch": {
                    "semester": source_semester,
                    "$or": [
                        {"roll_number": old_number},
                        {"roll_no": old_roll_regex},
                        {"roll_number_str": old_roll_regex},
                    ],
                }}},
            ]},
        ]}
    candidates = await db.student_info.find(old_query).to_list(length=None)
    matches = [candidate for candidate in candidates if _document_major(candidate) == target_major]

    if source_semester is not None:
        matches = [
            candidate for candidate in matches
            if (
                (_document_semester(candidate) in (None, source_semester) and _has_live_roll(candidate, old_number))
                or _history_has_roll(candidate, source_semester, old_number)
            )
        ]
    else:
        matches = [candidate for candidate in matches if _has_live_roll(candidate, old_number)]
    if target_tg_id is not None:
        matches = [
            candidate for candidate in matches
            if str(candidate.get("tg_id") or candidate.get("user_id") or "") == str(target_tg_id)
        ]
    else:
        matches = [
            candidate for candidate in matches
            if candidate.get("status") != "transferred"
        ]

    if not matches:
        hint = (
            f"\nOld Semester ကို သိထားပါက <code>/forceroll {target_major} {old_number:02d} "
            f"{new_roll_str} &lt;source_semester&gt;</code> ကို သုံးပါ။"
        ) if source_semester is None else ""
        await message.reply_text(
            f"❌ [{target_major.upper()}] Roll <code>{html.escape(old_raw)}</code> နဲ့ သတ်မှတ်ထားတဲ့ Student မတွေ့ပါ။" + hint,
            parse_mode=ParseMode.HTML,
        )
        return

    if len(matches) > 1:
        details = []
        for candidate in matches[:8]:
            candidate_semester = _document_semester(candidate)
            candidate_roll = html.escape(str(candidate.get("roll_no") or candidate.get("roll_number_str") or old_number))
            candidate_name = html.escape(str(candidate.get("name") or "Unknown"))
            candidate_tg = html.escape(str(candidate.get("tg_id") or candidate.get("user_id") or "N/A"))
            details.append(f"• {candidate_name} — Roll {candidate_roll} · Sem {candidate_semester or '?'} · ID <code>{candidate_tg}</code>")
        await message.reply_text(
            f"⚠️ [{target_major.upper()}] Roll {old_number:02d} နဲ့ Student အများအပြားတွေ့ပါတယ်။\n"
            + "\n".join(details)
            + f"\n\nသက်ဆိုင်ရာ Student ရဲ့ Semester ကို ထည့်ပြီး ပြန်သုံးပါ: "
              f"<code>/forceroll {target_major} {old_number:02d} {new_roll_str} &lt;source_semester&gt;</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    student = matches[0]

    # Only an active record already occupying the target semester can block the
    # new roll. The same numeric roll in a previous semester is not a duplicate.
    new_roll_regex = re.compile(rf"(?:^|-)0*{new_number}$", re.IGNORECASE)
    duplicate_query = {
        "$and": [
            major_filter,
            {"_id": {"$ne": student["_id"]}},
            {"current_semester": semester},
            {"status": {"$ne": "transferred"}},
            {"$or": [
                {"roll_number": new_number},
                {"roll_number_str": new_roll_regex},
                {"roll_no": new_roll_regex},
            ]},
        ]
    }
    duplicate_candidates = await db.student_info.find(duplicate_query).to_list(length=None)
    duplicate = next((
        candidate for candidate in duplicate_candidates
        if _document_major(candidate) == target_major and _matches_semester(candidate, semester)
    ), None)
    if duplicate:
        await message.reply_text(
            f"❌ [{target_major.upper()}] Semester {semester} မှာ Roll <code>{new_roll_str}</code> ကို "
            f"{html.escape(str(duplicate.get('name') or 'အခြား Student'))} က အသုံးပြုထားပြီးသားပါ။",
            parse_mode=ParseMode.HTML,
        )
        return

    old_semester = student.get("current_semester")
    current_old_number = _current_roll_number(student, old_number)
    current_old_str = str(student.get("roll_number_str") or f"{current_old_number:02d}")
    old_roll_display = str(student.get("roll_no") or current_old_str)
    if current_old_number == new_number and _document_semester(student) == semester:
        historical_match = (
            source_semester is not None
            and source_semester != semester
            and _history_has_roll(student, source_semester, old_number)
        )
        if historical_match:
            detail = (
                f"ဒီ Student ရဲ့ Sem {source_semester} Roll {old_number:02d} ကို "
                f"/setsemester က Sem {semester} သို့ အရင်ကတည်းက Advance လုပ်ပြီး "
                f"လက်ရှိ Roll {new_roll_str} အဖြစ် သိမ်းထားပြီးပါပြီ။"
            )
        else:
            detail = "ဒီ Student ရဲ့ Roll Number နဲ့ Semester က လက်ရှိသတ်မှတ်ချက်နဲ့ တူနေပြီးသားပါ။"
        await message.reply_text(
            "ℹ️ ပြောင်းလဲရန် မလိုအပ်ပါ။\n"
            f"{html.escape(detail)}\n\n"
            "တကယ် Roll အသစ်ပြောင်းလိုပါက New Roll ကို လက်ရှိ Roll နဲ့ မတူအောင် ထည့်ပါ။",
            parse_mode=ParseMode.HTML,
        )
        return

    now = get_mm_now_str()
    history_entry = {
        "semester": old_semester,
        "roll_no": old_roll_display,
        "roll_number": current_old_number,
        "roll_number_str": current_old_str,
        "archived_at": now,
        "changed_by": user.id,
        "changed_by_username": user.username or "",
        "change_source": "ec_force_roll_change",
    }

    guard: dict = {"_id": student["_id"]}
    for field in ("current_semester", "roll_number", "roll_number_str", "roll_no"):
        guard[field] = student[field] if field in student else {"$exists": False}
    updated = await db.student_info.update_one(
        guard,
        {
            "$set": {
                "major": target_major,
                "current_semester": semester,
                "roll_number": new_number,
                "roll_number_str": new_roll_str,
                "roll_no": new_roll_str,
                "updated_at": now,
                "roll_last_changed_by": user.id,
                "roll_last_changed_at": now,
            },
            "$push": {"roll_history": history_entry},
        },
    )
    if updated.modified_count != 1:
        await message.reply_text(
            "⚠️ Student Record က ပြောင်းလဲသွားတဲ့အတွက် Roll Update မလုပ်နိုင်ပါ။ နောက်တစ်ကြိမ် ပြန်စစ်ပါ။"
        )
        return

    try:
        await db.student_roll_audit.insert_one({
            "action": "ec_force_roll_change",
            "major": target_major,
            "internal_id": student.get("internal_id"),
            "student_tg_id": student.get("tg_id") or student.get("user_id"),
            "student_name": student.get("name"),
            "old_roll_no": old_roll_display,
            "old_roll_number": current_old_number,
            "old_semester": old_semester,
            "new_roll_no": new_roll_str,
            "new_roll_number": new_number,
            "new_semester": semester,
            "changed_by": user.id,
            "changed_by_username": user.username or "",
            "timestamp": now,
        })
    except Exception:
        logger.exception("Could not create roll-change audit record for student %s", student.get("_id"))

    student_name = html.escape(str(student.get("name") or "Unknown"))
    old_display = html.escape(f"{old_roll_display} (Sem {old_semester or '?'})")
    await message.reply_text(
        "✅ <b>EC Force Roll Change အောင်မြင်ပါသည်။</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"👤 Student: <b>{student_name}</b>\n"
        f"🏛 Major: <b>{target_major.upper()}</b>\n"
        f"📚 Semester: <b>{semester}</b>\n"
        f"🔁 Old Roll: <code>{old_display}</code>\n"
        f"✅ New Roll: <code>{html.escape(canonical_new)}</code>\n\n"
        "Roll History မှာ အဟောင်းကို သိမ်းထားပြီး Fund/Payment history ကို မပြောင်းထားပါ။",
        parse_mode=ParseMode.HTML,
    )
