# handlers/finance/reports.py

import asyncio
import io
import csv
import re
import logging
import html
import secrets
from datetime import datetime, timedelta, timezone
from telegram import Update, InputFile, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes, ConversationHandler
from telegram.constants import ParseMode
from telegram.error import RetryAfter, TelegramError

from database.db import get_db
from utils.auth import is_super_admin
from utils.constants import MAJORS
from services.audit_service import log_audit
from services.major_service import get_user_major, is_major_authorized, normalize_major
from services.roll_mapping_service import (
    load_active_reserved_rolls,
    load_active_roster,
)
from services.roll_number_service import normalize_semester_input, parse_roll_number, RollNumberError
from services.finance_service import (
    build_major_filter,
    build_fund_major_filter,
    extract_roll_number,
    get_paid_amount_for_fund,
    compute_vault_summary,
    build_excel_fund_report,
    get_major_semester_context,
    fund_is_current_semester,
    sanitize_spreadsheet_cell,
)

logger = logging.getLogger(__name__)


# ================= 📋 ကျောင်းသားစာရင်းကြည့်ရန် (/list) =================
# Conversation state used only while an EC enters the official student count.
LIST_TOTAL_STUDENTS = 8801
_LIST_CONTEXT_KEYS = (
    "list_expected_major",
    "list_expected_semester",
    "list_expected_academic_year",
)


def _semester_key(value):
    """Normalize Arabic/Roman semester labels so stored list totals are term-scoped."""
    if value is None or str(value).strip() == "":
        return None
    try:
        return normalize_semester_input(value)[0]
    except (RollNumberError, TypeError, ValueError):
        return str(value).strip().upper()


def _year_key(value):
    if value is None or str(value).strip() == "":
        return None
    return str(value).strip()


def _expected_count_matches_context(settings: dict | None) -> int | None:
    """Return the saved total only if it belongs to the current semester/year."""
    if not settings or "list_total_students" not in settings:
        return None

    try:
        total = int(settings.get("list_total_students"))
    except (TypeError, ValueError):
        return None
    if not 1 <= total <= 999:
        return None

    current_semester = _semester_key(settings.get("current_semester"))
    saved_semester = _semester_key(settings.get("list_total_semester"))
    current_year = _year_key(settings.get("academic_year"))
    saved_year = _year_key(settings.get("list_total_academic_year"))
    if current_semester != saved_semester or current_year != saved_year:
        return None
    return total


def _student_matches_semester(student: dict, active_semester) -> bool:
    """Exclude records explicitly belonging to an older/different semester.

    Legacy numeric-only roll records without a semester field remain eligible,
    because their semester cannot be derived from the roll string itself.
    """
    if active_semester is None:
        return True

    student_semester = _semester_key(student.get("current_semester"))
    if student_semester is not None and student_semester != active_semester:
        return False

    raw_roll = student.get("roll_no") or student.get("roll_number_str") or student.get("roll_number")
    if raw_roll is not None:
        try:
            parsed = parse_roll_number(str(raw_roll))
            roll_semester = parsed.get("semester")
            if roll_semester is not None and _semester_key(roll_semester) != active_semester:
                return False
        except (RollNumberError, TypeError, ValueError):
            pass
    return True


def _prefer_student_record(records: list[dict]) -> dict:
    """Prefer the same-roll record connected to Telegram when legacy duplicates exist."""
    return sorted(
        records,
        key=lambda student: bool(student.get("tg_id") or student.get("user_id")),
        reverse=True,
    )[0]


async def _send_list_lines(message, title: str, lines: list[str], max_chars: int = 3500) -> None:
    """Send long roll/name sections in multiple Telegram-safe messages."""
    if not lines:
        return

    current_title = title
    chunk = [current_title]
    chunk_length = len(current_title)
    for line in lines:
        next_length = len(line) + 1
        if chunk_length + next_length > max_chars and len(chunk) > 1:
            await message.reply_text("\n".join(chunk))
            current_title = f"{title} (ဆက်လက်)"
            chunk = [current_title]
            chunk_length = len(current_title)
        chunk.append(line)
        chunk_length += next_length
    if len(chunk) > 1:
        await message.reply_text("\n".join(chunk))


async def list_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """First /list asks for the official student count; later calls show the report."""
    if not update.effective_user or not update.effective_message:
        return ConversationHandler.END

    user_id = update.effective_user.id
    major = await get_user_major(user_id)
    if not major or not await is_major_authorized(user_id, major):
        await update.effective_message.reply_text("⛔ သက်ဆိုင်ရာ Major EC/Admin များသာ /list ကို အသုံးပြုနိုင်ပါသည်။")
        return ConversationHandler.END

    db = get_db(major=major)
    if db is None:
        await update.effective_message.reply_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
        return ConversationHandler.END

    settings = await db.academic_settings.find_one({"major": major}) or {"major": major}
    expected_total = _expected_count_matches_context(settings)
    if expected_total is None:
        context.user_data["list_expected_major"] = major
        context.user_data["list_expected_semester"] = _semester_key(settings.get("current_semester"))
        context.user_data["list_expected_academic_year"] = _year_key(settings.get("academic_year"))
        semester_text = settings.get("current_semester")
        year_text = settings.get("academic_year")
        context_text = ""
        if semester_text is not None:
            context_text += f"\n📚 Semester: {html.escape(str(semester_text))}"
        if year_text:
            context_text += f"\n🗓 Academic Year: {html.escape(str(year_text))}"

        await update.effective_message.reply_text(
            f"📝 <b>[{html.escape(major.upper())}] မေဂျာအတွက် ကျောင်းသားဦးရေ သတ်မှတ်ရန်</b>\n\n"
            f"ဒီ Semester မှာ ကျောင်းသားစုစုပေါင်း ဘယ်နှယောက်ရှိပါသလဲ။{context_text}\n\n"
            "ကျောင်းသားဦးရေကို ဂဏန်းနဲ့ပဲ ပို့ပေးပါ။ ဥပမာ <code>75</code>\n"
            "ဒီအရေအတွက်ကို Roll <code>01</code> ကနေ နောက်ဆုံး Roll အထိ အခြေခံအဖြစ် သိမ်းထားပါမယ်။\n\n"
            "ပယ်ဖျက်ရန် /cancel ကိုနှိပ်ပါ။",
            parse_mode=ParseMode.HTML,
        )
        return LIST_TOTAL_STUDENTS

    await _show_list_report(update, context, major, db, settings, expected_total)
    return ConversationHandler.END


async def list_receive_total(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Persist the EC-provided total for this major and semester context."""
    if not update.effective_user or not update.effective_message:
        return ConversationHandler.END

    major_from_prompt = context.user_data.get("list_expected_major")
    user_id = update.effective_user.id
    current_major = await get_user_major(user_id)
    if (
        not major_from_prompt
        or current_major != major_from_prompt
        or not await is_major_authorized(user_id, current_major)
    ):
        for key in _LIST_CONTEXT_KEYS:
            context.user_data.pop(key, None)
        await update.effective_message.reply_text(
            "⚠️ Major သို့မဟုတ် Permission ပြောင်းလဲသွားပါသည်။ /list ကို ပြန်ခေါ်ပြီး စတင်ပါ။"
        )
        return ConversationHandler.END

    raw_value = (update.effective_message.text or "").strip()
    if not raw_value.isascii() or not raw_value.isdigit():
        await update.effective_message.reply_text(
            "⚠️ ကျောင်းသားဦးရေကို ဂဏန်းနဲ့ပဲ ထည့်ပါ။ ဥပမာ 75။\n/cancel ဖြင့် ပယ်ဖျက်နိုင်ပါတယ်။"
        )
        return LIST_TOTAL_STUDENTS

    total = int(raw_value)
    if not 1 <= total <= 999:
        await update.effective_message.reply_text("⚠️ ကျောင်းသားဦးရေကို 1 ကနေ 999 အတွင်း ထည့်ပါ။")
        return LIST_TOTAL_STUDENTS

    db = get_db(major=major_from_prompt)
    if db is None:
        await update.effective_message.reply_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။ ခဏနောက်မှ ပြန်စမ်းပါ။")
        return ConversationHandler.END

    settings = await db.academic_settings.find_one({"major": major_from_prompt}) or {"major": major_from_prompt}
    active_semester = _semester_key(settings.get("current_semester"))
    active_year = _year_key(settings.get("academic_year"))
    if (
        active_semester != context.user_data.get("list_expected_semester")
        or active_year != context.user_data.get("list_expected_academic_year")
    ):
        for key in _LIST_CONTEXT_KEYS:
            context.user_data.pop(key, None)
        await update.effective_message.reply_text(
            "⚠️ သင်အရေအတွက်ထည့်နေစဉ် Semester/Academic Year ပြောင်းသွားပါတယ်။ /list ကို ပြန်ခေါ်ပြီး အရေအတွက်အသစ် သတ်မှတ်ပါ။"
        )
        return ConversationHandler.END

    now = datetime.now(timezone.utc)
    await db.academic_settings.update_one(
        {"major": major_from_prompt},
        {"$set": {
            "major": major_from_prompt,
            "list_total_students": total,
            "list_total_semester": active_semester,
            "list_total_academic_year": active_year,
            "list_total_set_by": user_id,
            "list_total_set_at": now,
        }},
        upsert=True,
    )

    for key in _LIST_CONTEXT_KEYS:
        context.user_data.pop(key, None)

    await update.effective_message.reply_text(
        f"✅ <b>[{html.escape(major_from_prompt.upper())}] ကျောင်းသားဦးရေ သတ်မှတ်ပြီးပါပြီ။</b>\n\n"
        f"🎓 စုစုပေါင်းကျောင်းသား: <b>{total}</b> ယောက်\n"
        f"🔢 စစ်ဆေးမည့် Roll Range: <code>01–{total:02d}</code>\n\n"
        "Register ပြီးသူနဲ့ ကျန်နေတဲ့ Roll No. တွေကို ကြည့်ရန် <code>/list</code> ကို နောက်တစ်ကြိမ်နှိပ်ပါ။",
        parse_mode=ParseMode.HTML,
    )
    return ConversationHandler.END


async def list_cancel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    for key in _LIST_CONTEXT_KEYS:
        context.user_data.pop(key, None)
    if update.effective_message:
        await update.effective_message.reply_text("✅ /list အတွက် ကျောင်းသားဦးရေ သတ်မှတ်ခြင်းကို ပယ်ဖျက်လိုက်ပါပြီ။")
    return ConversationHandler.END


async def _show_list_report(update, context, major: str, db, settings: dict, expected_total: int) -> None:
    raw_students = await db.student_info.find(build_major_filter(major)).to_list(length=None)
    active_semester = _semester_key(settings.get("current_semester"))
    students = [
        student for student in raw_students
        if student.get("status") != "transferred" and _student_matches_semester(student, active_semester)
    ]

    records_by_roll: dict[int, list[dict]] = {}
    invalid_records: list[dict] = []
    for student in students:
        roll_number = extract_roll_number(student)
        if roll_number == 9999 or roll_number < 1:
            invalid_records.append(student)
            continue
        if 1 <= roll_number <= expected_total:
            records_by_roll.setdefault(roll_number, []).append(student)

    registered_rolls = sorted(records_by_roll)
    registered_set = set(registered_rolls)
    missing_rolls = [roll for roll in range(1, expected_total + 1) if roll not in registered_set]
    duplicate_rolls = sorted(roll for roll, rows in records_by_roll.items() if len(rows) > 1)
    out_of_range_rolls = sorted({
        roll for student in students
        if (roll := extract_roll_number(student)) != 9999 and roll > expected_total
    })
    telegram_linked_rolls = sum(
        1 for rows in records_by_roll.values()
        if any(row.get("tg_id") or row.get("user_id") for row in rows)
    )

    semester_text = f"Semester {settings.get('current_semester')}" if settings.get("current_semester") is not None else "Semester မသတ်မှတ်ထား"
    year_text = f" · Academic Year {settings.get('academic_year')}" if settings.get("academic_year") else ""
    summary = (
        f"📊 <b>[{html.escape(major.upper())}] Student Registration Status</b>\n"
        f"📚 {html.escape(semester_text + year_text)}\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🎓 သတ်မှတ်ထားသော ကျောင်းသားဦးရေ: <b>{expected_total}</b> ယောက်\n"
        f"✅ Roll No. register ပြီးသူ: <b>{len(registered_rolls)}</b> ယောက်\n"
        f"❌ Register မလုပ်ရသေးသူ: <b>{len(missing_rolls)}</b> ယောက်\n"
        f"📱 Telegram account ချိတ်ထားသော Roll: <b>{telegram_linked_rolls}</b> ခု\n"
        f"🔢 Roll Range: <code>01–{expected_total:02d}</code>\n"
        f"📄 စစ်ဆေးထားသော database records: <b>{len(students)}</b> ခု"
    )
    if duplicate_rolls:
        duplicate_label = ", ".join(f"{roll:02d}" for roll in duplicate_rolls[:30])
        if len(duplicate_rolls) > 30:
            duplicate_label += f" … (+{len(duplicate_rolls) - 30} ခု)"
        summary += f"\n⚠️ Duplicate Roll No. ({len(duplicate_rolls)}): <code>{html.escape(duplicate_label)}</code>"
    if out_of_range_rolls:
        out_of_range_label = ", ".join(f"{roll:02d}" for roll in out_of_range_rolls[:30])
        if len(out_of_range_rolls) > 30:
            out_of_range_label += f" … (+{len(out_of_range_rolls) - 30} ခု)"
        summary += f"\n⚠️ သတ်မှတ်ထားသော range ကျော်နေသော Roll ({len(out_of_range_rolls)}): <code>{html.escape(out_of_range_label)}</code>"
    if invalid_records:
        summary += f"\n⚠️ Roll Number မဖတ်နိုင်သော record: <b>{len(invalid_records)}</b> ခု"

    await update.effective_message.reply_text(summary, parse_mode=ParseMode.HTML)

    registered_lines = []
    for roll in registered_rolls:
        student = _prefer_student_record(records_by_roll[roll])
        name = str(student.get("name") or "အမည်မသိ")
        registered_lines.append(f"{roll:02d} — {name}")
    await _send_list_lines(
        update.effective_message,
        f"✅ Register ပြီးထားသော ကျောင်းသားများ ({len(registered_rolls)} Roll)",
        registered_lines,
    )

    missing_lines = []
    for start in range(0, len(missing_rolls), 20):
        missing_lines.append(", ".join(f"{roll:02d}" for roll in missing_rolls[start:start + 20]))
    if missing_rolls:
        await _send_list_lines(
            update.effective_message,
            f"❌ Register မလုပ်ရသေးသော Roll No. များ ({len(missing_rolls)} ခု)",
            missing_lines,
        )
    else:
        await update.effective_message.reply_text(
            f"🎉 Roll 01 မှ {expected_total:02d} အထိ အားလုံး Register လုပ်ပြီးပါပြီ။"
        )

    if missing_rolls:
        await update.effective_message.reply_text(
            "ℹ️ Database ထဲမှာ မရှိသေးတဲ့ ကျောင်းသားတွေရဲ့ အမည်ကို စုစုပေါင်းဦးရေတစ်ခုတည်းနဲ့ မသိနိုင်ပါ။ "
            "လက်ရှိပြထားတာက register မတွေ့သေးတဲ့ Roll No. များဖြစ်ပါတယ်။ အမည်နဲ့ပါ သိချင်ရင် Official Student Roll List ကို ထည့်သွင်းဖို့လိုပါတယ်။"
        )


# ================= 🔢 ကျောင်းသားဦးရေ ပြန်လည်သတ်မှတ်ရန် (/relist) =================
_RELIST_PREVIEW_TTL_SECONDS = 1800


def _relist_usage_html(is_sa: bool) -> str:
    msg = (
        "🔢 <b>/relist — Update Official Student Count</b>\n\n"
        "<b>အသုံးပြုနည်း:</b>\n"
        "• <code>/relist &lt;new_total&gt;</code> — မိမိ Major ၏ စုစုပေါင်းကျောင်းသားဦးရေ ပြင်ဆင်ရန်\n"
    )
    if is_sa:
        msg += (
            "• <code>/relist [major]</code> — လက်ရှိ သတ်မှတ်ထားသော ဦးရေ ကြည့်ရန်\n"
            "• <code>/relist &lt;major&gt; &lt;new_total&gt;</code> — သက်ဆိုင်ရာ Major ၏ ဦးရေ ပြင်ဆင်ရန်\n"
        )
    msg += "\n<i>ခွင့်ပြုထားသော ပမာဏ: 1 – 999 (Preview ပြပြီး Confirm လုပ်မှသာ သိမ်းပါမည်)</i>"
    return msg


async def _collect_relist_state(db, major: str) -> dict:
    """Load fresh academic settings, active roster count, highest roll, and reserved positions."""
    settings = await db.academic_settings.find_one({"major": major}) or {"major": major}
    active_semester = _semester_key(settings.get("current_semester"))
    active_year = _year_key(settings.get("academic_year"))
    old_total = _expected_count_matches_context(settings)

    if isinstance(active_semester, int):
        active_roster = await load_active_roster(db, major, active_semester)
    else:
        raw_students = await db.student_info.find(build_major_filter(major)).to_list(length=None)
        active_roster = [
            student for student in raw_students
            if student.get("status") != "transferred"
            and _student_matches_semester(student, active_semester)
        ]

    active_count = len(active_roster)
    occupied_rolls = [
        roll for student in active_roster
        if (roll := extract_roll_number(student)) != 9999 and 1 <= roll <= 999
    ]
    highest_occupied_roll = max(occupied_rolls) if occupied_rolls else 0

    reserved_docs: list[dict] = []
    if isinstance(active_semester, int) and active_year is not None:
        reserved_docs = await load_active_reserved_rolls(db, major, active_semester, active_year)
    else:
        reserved_col = getattr(db, "reserved_rolls", None)
        if reserved_col is not None:
            query: dict = {"major": major, "status": "active"}
            if active_semester is not None:
                query["semester"] = active_semester
            if active_year is not None:
                query["academic_year"] = active_year
            reserved_docs = await reserved_col.find(query).to_list(length=None)

    reserved_rolls = sorted({
        int(row["roll_number"]) for row in reserved_docs
        if row.get("roll_number") is not None
    })
    highest_reserved_roll = max(reserved_rolls) if reserved_rolls else 0
    min_allowed_total = max(active_count, highest_occupied_roll, highest_reserved_roll)

    return {
        "settings": settings,
        "semester": active_semester,
        "academic_year": active_year,
        "old_total": old_total,
        "active_count": active_count,
        "highest_occupied_roll": highest_occupied_roll,
        "reserved_rolls": reserved_rolls,
        "highest_reserved_roll": highest_reserved_roll,
        "min_allowed_total": min_allowed_total,
    }


def _format_relist_delta(old_total: int | None, new_total: int) -> str:
    if old_total is None:
        return "New"
    diff = new_total - old_total
    return f"{diff:+d}"


async def _parse_relist_args(args: list[str], user_id: int) -> tuple[str | None, int | None, str | None]:
    is_sa = is_super_admin(user_id)
    if not args:
        major = await get_user_major(user_id)
        if not major or not await is_major_authorized(user_id, major):
            return None, None, "⛔ သက်ဆိုင်ရာ Major EC သို့မဟုတ် Super Admin များသာ /relist ကို အသုံးပြုနိုင်ပါသည်။"
        return major, None, None

    if len(args) == 1:
        tok = args[0].strip()
        parsed_major = normalize_major(tok)
        if parsed_major:
            if not is_sa:
                assigned = await get_user_major(user_id)
                if parsed_major != assigned or not await is_major_authorized(user_id, parsed_major):
                    return None, None, (
                        f"⛔ သင်သည် <b>[{html.escape(parsed_major.upper())}]</b> Major အတွက် /relist လုပ်ပိုင်ခွင့် မရှိပါ။"
                    )
            elif not await is_major_authorized(user_id, parsed_major):
                return None, None, "⛔ ခွင့်ပြုချက် မရှိပါ။"
            return parsed_major, None, None

        major = await get_user_major(user_id)
        if not major or not await is_major_authorized(user_id, major):
            return None, None, "⛔ သက်ဆိုင်ရာ Major EC သို့မဟုတ် Super Admin များသာ /relist ကို အသုံးပြုနိုင်ပါသည်။"
        if not re.fullmatch(r"[+-]?\d+", tok, re.ASCII):
            return None, None, (
                f"❌ <code>{html.escape(tok)}</code> သည် မှန်ကန်သော Major code သို့မဟုတ် ကျောင်းသားဦးရေ မဟုတ်ပါ။\n\n"
                + _relist_usage_html(is_sa)
            )
        new_total = int(tok)
        if not 1 <= new_total <= 999:
            return None, None, "❌ ကျောင်းသားဦးရေသည် <code>1</code> မှ <code>999</code> အတွင်း ဖြစ်ရပါမည်။"
        return major, new_total, None

    if len(args) == 2:
        raw_major, raw_total = args[0].strip(), args[1].strip()
        parsed_major = normalize_major(raw_major)
        if not parsed_major:
            return None, None, (
                f"❌ Major code <code>{html.escape(raw_major)}</code> မမှန်ပါ။ "
                "CEIT, EC, EP, CIVIL, MECH, MC, ARCHI ထဲမှ ရွေးပါ။"
            )
        if not is_sa:
            assigned = await get_user_major(user_id)
            if parsed_major != assigned or not await is_major_authorized(user_id, parsed_major):
                return None, None, (
                    f"⛔ သင်သည် <b>[{html.escape(parsed_major.upper())}]</b> Major အတွက် /relist လုပ်ပိုင်ခွင့် မရှိပါ။"
                )
        elif not await is_major_authorized(user_id, parsed_major):
            return None, None, "⛔ ခွင့်ပြုချက် မရှိပါ။"

        if not re.fullmatch(r"[+-]?\d+", raw_total, re.ASCII):
            return None, None, (
                f"❌ ကျောင်းသားဦးရေ <code>{html.escape(raw_total)}</code> သည် ဂဏန်းအပြည့် မဟုတ်ပါ။"
            )
        new_total = int(raw_total)
        if not 1 <= new_total <= 999:
            return None, None, "❌ ကျောင်းသားဦးရေသည် <code>1</code> မှ <code>999</code> အတွင်း ဖြစ်ရပါမည်။"
        return parsed_major, new_total, None

    if not await is_major_authorized(user_id):
        return None, None, "⛔ သက်ဆိုင်ရာ Major EC သို့မဟုတ် Super Admin များသာ /relist ကို အသုံးပြုနိုင်ပါသည်။"
    return None, None, _relist_usage_html(is_sa)


async def relist_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """View or safely update `list_total_students` for a major with preview confirmation."""
    message = update.effective_message
    user = update.effective_user
    if message is None or user is None:
        return

    major, new_total, err_html = await _parse_relist_args(list(context.args or []), user.id)
    if err_html or not major:
        await message.reply_text(err_html or "⛔ ခွင့်ပြုချက် မရှိပါ။", parse_mode=ParseMode.HTML)
        return

    db = get_db(major=major)
    if db is None:
        await message.reply_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
        return

    state = await _collect_relist_state(db, major)
    sem_label = str(state["semester"]) if state["semester"] is not None else "Not Set"
    year_label = str(state["academic_year"] or "Not Set")
    old_total = state["old_total"]
    old_label = str(old_total) if old_total is not None else "မသတ်မှတ်ရသေး (/list)"
    res_label = (
        ", ".join(f"{r:02d}" for r in state["reserved_rolls"])
        if state["reserved_rolls"] else "မရှိပါ"
    )

    if new_total is None:
        is_sa = is_super_admin(user.id)
        update_hint = (
            f"<code>/relist {html.escape(major)} &lt;new_total&gt;</code>"
            if is_sa else
            "<code>/relist &lt;new_total&gt;</code>"
        )
        await message.reply_text(
            f"📊 <b>[{html.escape(major.upper())}] OFFICIAL STUDENT COUNT</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📚 Semester: <b>{html.escape(sem_label)}</b> · 🗓 Academic Year: <b>{html.escape(year_label)}</b>\n"
            f"🎓 Expected Total (<code>/list</code>): <b>{html.escape(old_label)}</b>\n"
            f"👥 Active Students: <b>{state['active_count']}</b>\n"
            f"🔢 Highest Occupied Roll: <code>{state['highest_occupied_roll']:02d}</code>\n"
            f"🔒 Active Reserved Rolls: <code>{html.escape(res_label)}</code>\n\n"
            f"ပြင်ဆင်လိုပါက: {update_hint}",
            parse_mode=ParseMode.HTML,
        )
        return

    if new_total < state["min_allowed_total"]:
        reasons: list[str] = []
        if new_total < state["active_count"]:
            reasons.append(f"• Active Students: <b>{state['active_count']}</b>")
        if new_total < state["highest_occupied_roll"]:
            reasons.append(f"• Highest Occupied Roll: <code>{state['highest_occupied_roll']:02d}</code>")
        if new_total < state["highest_reserved_roll"]:
            reasons.append(f"• Highest Reserved Roll: <code>{state['highest_reserved_roll']:02d}</code>")
        await message.reply_text(
            f"🚫 <b>[{html.escape(major.upper())}] /relist Blocked</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"တောင်းဆိုထားသော ဦးရေ (<b>{new_total}</b>) သည် လက်ရှိ Active/Reserved roll များထက် နည်းနေပါသည်-\n"
            + "\n".join(reasons)
            + f"\n🔒 Active Reserved Rolls: <code>{html.escape(res_label)}</code>\n\n"
            f"👉 အနည်းဆုံး <b>{state['min_allowed_total']}</b> သို့မဟုတ် ၎င်းထက်ကြီးသော ဂဏန်းကိုသာ သတ်မှတ်နိုင်ပါသည်။",
            parse_mode=ParseMode.HTML,
        )
        return

    if old_total is not None and new_total == old_total:
        await message.reply_text(
            f"ℹ️ <b>[{html.escape(major.upper())}]</b> Expected Total သည် လက်ရှိကတည်းက "
            f"<b>{old_total}</b> ဖြစ်နေပါသည်။ ပြောင်းလဲရန် မလိုအပ်ပါ။",
            parse_mode=ParseMode.HTML,
        )
        return

    token = secrets.token_hex(8)
    now = datetime.now(timezone.utc)
    preview_doc = {
        "_id": token,
        "token": token,
        "mode": "relist",
        "actor_id": int(user.id),
        "major": major,
        "semester": state["semester"],
        "academic_year": state["academic_year"],
        "old_total": old_total,
        "new_total": new_total,
        "active_count": state["active_count"],
        "highest_occupied_roll": state["highest_occupied_roll"],
        "highest_reserved_roll": state["highest_reserved_roll"],
        "reserved_rolls": list(state["reserved_rolls"]),
        "status": "pending",
        "created_at": now,
        "expires_at": now + timedelta(seconds=_RELIST_PREVIEW_TTL_SECONDS),
    }
    await db.roll_operation_previews.insert_one(preview_doc)

    delta_str = _format_relist_delta(old_total, new_total)
    old_display = str(old_total) if old_total is not None else "Unset"
    reserved_line = (
        f"\n🔒 Active Reserved Rolls: <code>{html.escape(res_label)}</code>"
        if state["reserved_rolls"] else ""
    )
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Confirm", callback_data=f"rl:ok:{token}"),
        InlineKeyboardButton("❌ Cancel", callback_data=f"rl:c:{token}"),
    ]])
    await message.reply_text(
        f"🔢 <b>RELIST PREVIEW</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🏛 Major: <b>{html.escape(major.upper())}</b>\n"
        f"📚 Semester: <b>{html.escape(sem_label)}</b>\n"
        f"🗓 Academic Year: <b>{html.escape(year_label)}</b>\n\n"
        f"🎓 Total Count: <b>{html.escape(old_display)} → {new_total}</b> (<code>{html.escape(delta_str)}</code>)\n"
        f"👥 Active Students: <b>{state['active_count']}</b>\n"
        f"🔢 Highest Occupied Roll: <code>{state['highest_occupied_roll']:02d}</code>"
        f"{reserved_line}\n\n"
        "<i>Student roll numbers, reserved rolls နှင့် finance records များကို မပြောင်းလဲပါ။</i>\n"
        "<b>Confirm this update?</b>",
        reply_markup=kb,
        parse_mode=ParseMode.HTML,
    )


async def relist_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle /relist preview confirmation and cancellation callbacks."""
    query = update.callback_query
    user = update.effective_user
    if query is None or user is None:
        return

    parts = (query.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""
    token = parts[2] if len(parts) > 2 else ""

    shared_db = get_db()
    if shared_db is None:
        try:
            await query.answer("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။", show_alert=True)
        except TelegramError:
            pass
        return

    preview = await shared_db.roll_operation_previews.find_one({"_id": token, "mode": "relist"}) if token else None
    if preview is None:
        try:
            await query.answer()
        except TelegramError:
            pass
        await query.edit_message_text("❌ Preview session ကို ရှာမတွေ့ပါ။ /relist ကို ပြန်စတင်ပါ။")
        return

    if int(preview.get("actor_id") or 0) != int(user.id):
        try:
            await query.answer("⛔ ဤ Confirmation button ကို မူလတင်သူ Admin/EC သာ နှိပ်နိုင်ပါသည်။", show_alert=True)
        except TelegramError:
            pass
        return

    major = normalize_major(preview.get("major"))
    if not major or not await is_major_authorized(user.id, major):
        try:
            await query.answer("⛔ ဒီ Major အတွက် ခွင့်ပြုချက်မရှိပါ။", show_alert=True)
        except TelegramError:
            pass
        return

    major_db = get_db(major=major)
    if major_db is None:
        try:
            await query.answer("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။", show_alert=True)
        except TelegramError:
            pass
        return

    try:
        await query.answer()
    except TelegramError:
        pass

    if action == "c":
        await major_db.roll_operation_previews.update_one(
            {"_id": token, "actor_id": user.id, "status": "pending"},
            {"$set": {"status": "cancelled"}},
        )
        await query.edit_message_text("🚫 <code>/relist</code> ကို ပယ်ဖျက်လိုက်ပါပြီ။", parse_mode=ParseMode.HTML)
        return

    if action != "ok":
        return

    status = preview.get("status")
    if status == "applied":
        old_val = preview.get("old_total")
        new_val = preview.get("new_total")
        await query.edit_message_text(
            f"ℹ️ <b>[{html.escape(major.upper())}]</b> <code>/relist</code> ပြောင်းလဲမှု "
            f"(<code>{html.escape(str(old_val if old_val is not None else 'Unset'))} → {new_val}</code>) "
            "ကို အတည်ပြုပြီးသား ဖြစ်ပါသည်။",
            parse_mode=ParseMode.HTML,
        )
        return
    if status == "cancelled":
        await query.edit_message_text("🚫 ဤ <code>/relist</code> Preview ကို ပယ်ဖျက်ပြီးဖြစ်ပါသည်။", parse_mode=ParseMode.HTML)
        return
    if status != "pending":
        await query.edit_message_text("⚠️ ဤ Preview သက်တမ်းကုန်သွားပါပြီ။ <code>/relist</code> ကို ပြန်ခေါ်ပါ။", parse_mode=ParseMode.HTML)
        return

    exp = preview.get("expires_at")
    if isinstance(exp, datetime):
        exp_utc = exp.replace(tzinfo=timezone.utc) if exp.tzinfo is None else exp.astimezone(timezone.utc)
        if datetime.now(timezone.utc) > exp_utc:
            await major_db.roll_operation_previews.update_one({"_id": token}, {"$set": {"status": "stale"}})
            await query.edit_message_text("⌛ Preview သက်တမ်းကုန်သွားပါပြီ။ <code>/relist</code> ကို ပြန်ခေါ်ပါ။", parse_mode=ParseMode.HTML)
            return

    live_state = await _collect_relist_state(major_db, major)
    new_total = int(preview["new_total"])
    old_total = preview.get("old_total")

    if (
        live_state["semester"] != preview.get("semester")
        or live_state["academic_year"] != preview.get("academic_year")
        or live_state["old_total"] != old_total
    ):
        await major_db.roll_operation_previews.update_one({"_id": token}, {"$set": {"status": "stale"}})
        await query.edit_message_text(
            "⚠️ Preview ထုတ်ပြီးနောက် Semester သို့မဟုတ် Expected Count ပြောင်းလဲသွားပါသည်။\n"
            "<code>/relist</code> ကို ပြန်ခေါ်ပြီး အသစ်စစ်ဆေးပါ။",
            parse_mode=ParseMode.HTML,
        )
        return

    if new_total < live_state["min_allowed_total"]:
        await major_db.roll_operation_previews.update_one({"_id": token}, {"$set": {"status": "stale"}})
        await query.edit_message_text(
            f"🚫 Active Students ({live_state['active_count']}) သို့မဟုတ် Highest Roll "
            f"({live_state['min_allowed_total']}) ပြောင်းလဲသွားသဖြင့် <b>{new_total}</b> သို့ မသတ်မှတ်နိုင်တော့ပါ။\n"
            "<code>/relist</code> ကို ပြန်ခေါ်ပါ။",
            parse_mode=ParseMode.HTML,
        )
        return

    claim = await major_db.roll_operation_previews.update_one(
        {"_id": token, "status": "pending"},
        {"$set": {"status": "applying"}},
    )
    if getattr(claim, "modified_count", 0) != 1:
        latest = await major_db.roll_operation_previews.find_one({"_id": token})
        if latest and latest.get("status") == "applied":
            await query.edit_message_text(
                f"ℹ️ <b>[{html.escape(major.upper())}]</b> <code>/relist</code> ပြောင်းလဲမှုကို အတည်ပြုပြီးသား ဖြစ်ပါသည်။",
                parse_mode=ParseMode.HTML,
            )
            return
        await query.edit_message_text("⚠️ Preview state ပြောင်းလဲသွားပါသည်။ <code>/relist</code> ကို ပြန်ခေါ်ပါ။", parse_mode=ParseMode.HTML)
        return

    now = datetime.now(timezone.utc)
    if old_total is not None:
        settings_filter = {
            "major": major,
            "list_total_students": old_total,
            "list_total_semester": preview.get("semester"),
            "list_total_academic_year": preview.get("academic_year"),
        }
        upsert_flag = False
    else:
        settings_filter = {"major": major}
        upsert_flag = True

    settings_update = {
        "$set": {
            "major": major,
            "list_total_students": new_total,
            "list_total_semester": preview.get("semester"),
            "list_total_academic_year": preview.get("academic_year"),
            "list_total_set_by": user.id,
            "list_total_set_at": now,
        }
    }
    res = await major_db.academic_settings.update_one(settings_filter, settings_update, upsert=upsert_flag)
    if getattr(res, "modified_count", 0) != 1 and getattr(res, "upserted_id", None) is None:
        # In RollMockCollection/Motor upsert=True when matching existing doc without prior list_total_students sets modified_count=1
        await major_db.roll_operation_previews.update_one({"_id": token}, {"$set": {"status": "stale"}})
        await query.edit_message_text(
            "⚠️ <code>list_total_students</code> ကို အခြားလုပ်ဆောင်ချက်က ပြောင်းလဲသွားသဖြင့် Abort လုပ်လိုက်ပါသည်။ "
            "<code>/relist</code> ကို ပြန်ခေါ်ပါ။",
            parse_mode=ParseMode.HTML,
        )
        return

    await major_db.roll_operation_previews.update_one(
        {"_id": token},
        {"$set": {"status": "applied", "applied_at": now}},
    )

    delta_str = _format_relist_delta(old_total, new_total)
    try:
        await log_audit(
            major_db,
            major=major,
            actor_id=user.id,
            action="relist_total_students",
            entity_type="academic_settings",
            entity_id=major,
            details={
                "old_total": old_total,
                "new_total": new_total,
                "delta": (new_total - old_total) if old_total is not None else None,
                "semester": preview.get("semester"),
                "academic_year": preview.get("academic_year"),
            },
            semester=preview.get("semester"),
        )
    except Exception:
        logger.exception("Audit log failed for relist %s", major)

    old_display = str(old_total) if old_total is not None else "Unset"
    sem_label = str(preview.get("semester")) if preview.get("semester") is not None else "Not Set"
    await query.edit_message_text(
        f"✅ <b>[{html.escape(major.upper())}] RELIST UPDATED</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"📚 Semester: <b>{html.escape(sem_label)}</b>\n"
        f"🎓 Total Students: <b>{html.escape(old_display)} → {new_total}</b> (<code>{html.escape(delta_str)}</code>)\n"
        f"🔢 Roll Range: <code>01–{new_total:02d}</code>\n\n"
        "<code>/list</code>, <code>/rollstatus</code> နှင့် <code>/preroll</code> တို့တွင် ချက်ချင်း အသက်ဝင်ပါမည်။",
        parse_mode=ParseMode.HTML,
    )

# ================= 🏠 အဆောင်နေ ကျောင်းသားများ (/hostel) =================
async def hostel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    major = await get_user_major(user_id)
    if not await is_major_authorized(user_id, major):
        return

    db = get_db(major=major)
    if db is None:
        return await update.message.reply_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
    query = {"$and": [build_major_filter(major), {"hostel": {"$in": ["Yes", "yes", True]}}]}
    students = await db.student_info.find(query).sort("roll_no", 1).to_list(length=None)
    if not students:
        return await update.message.reply_text(f"🏠 <b>[{major.upper()}]</b> တွင် အဆောင်နေ ကျောင်းသား မရှိသေးပါ။", parse_mode=ParseMode.HTML)

    msg = f"🏠 <b>[{major.upper()}] အဆောင်နေ ကျောင်းသားများ</b>\n━━━━━━━━━━━━━━\n"
    for s in students:
        msg += f"🔹 {html.escape(str(s.get('roll_no') or ''))} - {html.escape(str(s.get('name') or 'Unknown'))}\n"
    await update.message.reply_text(msg, parse_mode=ParseMode.HTML)


# ================= 🏦 ရန်ပုံငွေ အခြေအနေချုပ် (/vault) =================
async def vault_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    major = await get_user_major(user_id)

    if not major or not await is_major_authorized(user_id, major):
        return await update.message.reply_text(
            "⛔ သက်ဆိုင်ရာ Major EC/Admin များသာ Finance Vault ကို ကြည့်ခွင့်ရှိသည်။"
        )

    db = get_db(major=major)
    if db is None:
        return await update.message.reply_text(
            "❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။"
        )

    v = await compute_vault_summary(major)

    fund_name_map = v.get("fund_name_map", {})
    active_fund_totals = v.get("active_fund_totals", {})
    archived_fund_totals = v.get("archived_fund_totals", {})

    lines = [
        f"🏦 <b>[{html.escape(str(v['major']))}] VAULT · ရန်ပုံငွေ အခြေအနေ</b>",
        "━━━━━━━━━━━━━━━━━━",
        "",
        "🎯 <b>လက်ရှိ ရန်ပုံငွေ ရငွေစာရင်း</b>",
    ]

    if active_fund_totals:
        for fund_id, amount in sorted(
            active_fund_totals.items(),
            key=lambda item: str(
                fund_name_map.get(item[0], item[0])
            ).casefold(),
        ):
            name = html.escape(
                str(fund_name_map.get(fund_id, fund_id))
            )
            lines.append(f"💰 {name}: <b>{amount:,.0f} MMK</b>")
    else:
        lines.append("<i>လက်ရှိ ကောက်ခံထားသော ရန်ပုံငွေ မရှိသေးပါ။</i>")

    lines.extend([
        "",
        f"📥 <b>စုစုပေါင်း ကောက်ခံရငွေ: "
        f"{v.get('total_collected', 0):,.0f} MMK</b>",
    ])

    carry_over = v.get("carry_over_amount", 0)
    if carry_over:
        semester_label = html.escape(
            str(v.get("semester_label", "Current"))
        )
        lines.append(
            f"📦 ယခင်ကာလမှ လက်ကျန်ယူလာငွေ "
            f"({semester_label}): <b>{carry_over:,.0f} MMK</b>"
        )

    lines.extend([
        f"📤 <b>EC များ သုံးစွဲပြီးငွေ: "
        f"{v.get('total_spent', 0):,.0f} MMK</b>",
        f"💵 <b>လက်ကျန်ငွေ (Net Balance): "
        f"{v.get('net_balance', 0):,.0f} MMK</b>",
        "",
        "━━━━━━━━━━━━━━━━━━",
        "📦 <b>ဆရာမထံ အပ်နှံပြီးသော ရန်ပုံငွေများ</b>",
    ])

    if archived_fund_totals:
        for fund_id, amount in sorted(
            archived_fund_totals.items(),
            key=lambda item: str(
                fund_name_map.get(item[0], item[0])
            ).casefold(),
        ):
            name = html.escape(
                str(fund_name_map.get(fund_id, fund_id))
            )
            lines.append(f"📦 {name}: <b>{amount:,.0f} MMK</b>")

        lines.extend([
            "",
            f"📊 <b>အပ်နှံပြီး စုစုပေါင်း: "
            f"{v.get('archived_total', 0):,.0f} MMK</b>",
        ])
    else:
        lines.append("<i>အပ်နှံပြီးသော ရန်ပုံငွေ မှတ်တမ်းမရှိသေးပါ။</i>")

    return await update.effective_message.reply_text(
        "\n".join(lines),
        parse_mode=ParseMode.HTML,
    )

# ================= 📊 ရန်ပုံငွေ အခြေအနေခွဲကြည့်ရန် (/report) =================
async def report_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    major = await get_user_major(user_id)
    if not await is_major_authorized(user_id, major):
        return

    if not context.args:
        return await update.message.reply_text(
            "⚠️ <b>အသုံးပြုနည်း:</b> <code>/report &lt;FundID&gt;</code>",
            parse_mode=ParseMode.HTML
        )

    fund_id = context.args[0].lower()
    db = get_db(major=major)
    if db is None:
        return await update.message.reply_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
    m_filter = build_major_filter(major)

    fund = await db.funds.find_one({"$and": [build_fund_major_filter(major), {"fund_id": re.compile(f"^{re.escape(fund_id)}$", re.IGNORECASE)}]})
    if not fund:
        return await update.message.reply_text(f"⚠️ <b>[{major.upper()}]</b> တွင် ထိုအမည်ဖြင့် ရန်ပုံငွေ မရှိပါ။", parse_mode=ParseMode.HTML)

    target = fund.get("target_amount", 0)
    students = await db.student_info.find(m_filter).to_list(length=None)

    paid_list, partial_list, unpaid_list = [], [], []
    total = 0

    for s in students:
        paid_amount = get_paid_amount_for_fund(s, fund_id)
        roll = str(s.get("roll_no") or "Unknown")
        total += paid_amount

        data = {"roll": roll, "roll_num": extract_roll_number(roll), "paid": paid_amount}

        if paid_amount >= target and target > 0:
            paid_list.append(data)
        elif paid_amount > 0:
            partial_list.append(data)
        else:
            unpaid_list.append(data)

    paid_list.sort(key=lambda x: x["roll_num"])
    partial_list.sort(key=lambda x: x["roll_num"])
    unpaid_list.sort(key=lambda x: x["roll_num"])

    p_str = ', '.join([html.escape(x["roll"]) for x in paid_list])
    pt_str = ', '.join([f"{html.escape(x['roll'])} ({x['paid']:,})" for x in partial_list])
    up_str = ', '.join([html.escape(x["roll"]) for x in unpaid_list])

    fund_display = html.escape(str(fund.get('fund_name', fund_id.capitalize())))
    msg = f"📊 <b>[{major.upper()}] {fund_display} Report</b>\n━━━━━━━━━━━━━━\n"
    msg += f"🟢 <b>Paid ({len(paid_list)}):</b> {p_str if p_str else '-'}\n\n"
    msg += f"🟡 <b>Partial ({len(partial_list)}):</b> {pt_str if pt_str else '-'}\n\n"
    msg += f"🔴 <b>Unpaid ({len(unpaid_list)}):</b> {up_str if up_str else '-'}\n\n"
    msg += f"💰 <b>Total Collected:</b> {total:,} MMK"

    await update.message.reply_text(msg, parse_mode=ParseMode.HTML)


# ================= 🔔 ငွေမသွင်းရသေးသူများကို သတိပေးရန် (/remind) =================
def _clean_tg_username(value) -> str:
    clean = str(value or "").strip().lstrip("@")
    if not clean or clean.lower() in {"none", "null", "unknown"}:
        return ""
    return clean


def _clean_ec_display_name(value, *, raw_id: int | None = None) -> str:
    clean = str(value or "").strip()
    if not clean or clean.lower() in {"none", "null", "unknown", "unassigned"}:
        return ""
    if raw_id is not None and clean == str(raw_id):
        return ""
    return clean


def _normalize_roll_token_int(value) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if 1 <= value <= 999 else None
    num = extract_roll_number(str(value))
    return num if 1 <= num <= 999 else None


def _role_matches_student_roll(role_doc: dict, student_roll: int, major: str) -> bool:
    """Return True if an ec_roles document explicitly assigns `student_roll` for `major` fund collection."""
    doc_major = normalize_major(role_doc.get("major"))
    if doc_major != major:
        return False
    if role_doc.get("active") is False:
        return False
    alloc_type = str(
        role_doc.get("allocation_type")
        or role_doc.get("category")
        or role_doc.get("type")
        or "fund"
    ).strip().lower()
    if alloc_type != "fund":
        return False
    role_kind = str(role_doc.get("role") or "ec").strip().lower()
    if role_kind not in {"ec", "fund"}:
        return False

    raw_rolls = role_doc.get("rolls") if "rolls" in role_doc else role_doc.get("assigned_rolls")
    if not isinstance(raw_rolls, (list, tuple, set)):
        return False
    for entry in raw_rolls:
        if _normalize_roll_token_int(entry) == student_roll:
            return True
    return False


def _role_is_valid_major_fund_ec(role_doc: dict, major: str) -> bool:
    if normalize_major(role_doc.get("major")) != major:
        return False
    if role_doc.get("active") is False:
        return False
    alloc_type = str(
        role_doc.get("allocation_type")
        or role_doc.get("category")
        or role_doc.get("type")
        or "fund"
    ).strip().lower()
    if alloc_type != "fund":
        return False
    role_kind = str(role_doc.get("role") or "ec").strip().lower()
    return role_kind in {"ec", "fund"}


async def _resolve_ec_contact_label(
    ec_id: int | None,
    nickname: str,
    *,
    role_doc: dict | None,
    student_by_tg_id: dict[int, dict],
    ledger_by_ec_id: dict[int, dict],
    ledger_by_nick: dict[str, dict],
    bot,
    ec_profile_cache: dict[int, dict[str, str]],
) -> tuple[tuple[str, str], str]:
    """Resolve display name & @username for a matched EC without exposing raw tg_id."""
    cached = ec_profile_cache.get(ec_id) if ec_id is not None else None
    if cached is not None:
        display_name = cached["name"]
        username = cached["username"]
    else:
        local_name = ""
        local_username = ""

        if role_doc:
            local_name = _clean_ec_display_name(
                role_doc.get("name") or role_doc.get("display_name") or role_doc.get("full_name"),
                raw_id=ec_id,
            )
            local_username = _clean_tg_username(role_doc.get("tg_username") or role_doc.get("username"))

        if ec_id is not None and ec_id in student_by_tg_id:
            ec_stu = student_by_tg_id[ec_id]
            if not local_name:
                local_name = _clean_ec_display_name(ec_stu.get("name"), raw_id=ec_id)
            if not local_username:
                local_username = _clean_tg_username(ec_stu.get("tg_username") or ec_stu.get("username"))

        if not local_username:
            ledger = (ledger_by_ec_id.get(ec_id) if ec_id is not None else None) or (
                ledger_by_nick.get(nickname.lower()) if nickname else None
            )
            if ledger:
                cand_u = _clean_tg_username(ledger.get("username"))
                if cand_u and (ec_id is None or cand_u != str(ec_id)):
                    local_username = cand_u

        chat_name = ""
        chat_username = ""
        if (not local_username or not local_name) and ec_id is not None and ec_id > 0 and bot is not None:
            get_chat_fn = getattr(bot, "get_chat", None)
            if callable(get_chat_fn):
                try:
                    chat = await get_chat_fn(ec_id)
                    if not local_username:
                        chat_username = _clean_tg_username(getattr(chat, "username", None))
                    if not local_name:
                        full = getattr(chat, "full_name", None)
                        if not full:
                            parts = [getattr(chat, "first_name", None), getattr(chat, "last_name", None)]
                            full = " ".join(str(p).strip() for p in parts if p)
                        chat_name = _clean_ec_display_name(full or getattr(chat, "title", None), raw_id=ec_id)
                except Exception as exc:
                    logger.warning("Could not fetch Telegram profile for EC %s during /remind: %s", ec_id, exc)

        username = local_username or chat_username
        display_name = local_name or chat_name or _clean_ec_display_name(nickname, raw_id=ec_id)

        if ec_id is not None:
            ec_profile_cache[ec_id] = {"name": display_name, "username": username}

    dedupe_key = ("id", str(ec_id)) if ec_id is not None else ("name", f"{username.lower()}|{display_name.lower()}")
    if username:
        safe_uname = html.escape(username)
        formatted = f"{html.escape(display_name)} (@{safe_uname})" if display_name else f"@{safe_uname}"
    else:
        label = html.escape(display_name) if display_name else "EC"
        formatted = f"<a href='tg://user?id={ec_id}'>{label}</a>" if ec_id is not None and ec_id > 0 else label
    return dedupe_key, formatted


async def resolve_student_fund_ec_labels(
    student: dict,
    *,
    major: str,
    ec_roles_for_major: list[dict],
    other_major_ec_ids: set[int],
    student_by_tg_id: dict[int, dict],
    ledger_by_ec_id: dict[int, dict],
    ledger_by_nick: dict[str, dict],
    bot=None,
    ec_profile_cache: dict[int, dict[str, str]] | None = None,
) -> list[str]:
    """Return formatted HTML EC labels strictly matching this student's roll allocation in `major`."""
    student_roll = extract_roll_number(student)
    if student_roll == 9999 or student_roll < 1 or student_roll > 999:
        return []

    canonical_major = normalize_major(major)
    if not canonical_major:
        return []

    if ec_profile_cache is None:
        ec_profile_cache = {}

    role_by_id: dict[int, dict] = {}
    role_by_nick: dict[str, dict] = {}
    for row in ec_roles_for_major:
        if normalize_major(row.get("major")) != canonical_major:
            continue
        uid_val = row.get("user_id")
        if uid_val is not None and not isinstance(uid_val, bool):
            try:
                role_by_id.setdefault(int(uid_val), row)
            except (TypeError, ValueError):
                pass
        nick_val = str(row.get("nickname") or "").strip().lower().lstrip("@")
        if nick_val:
            role_by_nick.setdefault(nick_val, row)

    matched_candidates: list[tuple[int | None, str, dict | None]] = []

    # 1. Explicit discrete roll list on active major fund ec_roles docs (if used).
    for row in ec_roles_for_major:
        if _role_matches_student_roll(row, student_roll, canonical_major):
            uid_raw = row.get("user_id")
            try:
                ec_uid = int(uid_raw) if uid_raw is not None else None
            except (TypeError, ValueError):
                ec_uid = None
            nick = str(row.get("nickname") or "").strip().lstrip("@")
            matched_candidates.append((ec_uid, nick, row))

    # 2. Per-student allocation assigned via /assign_ec (`assigned_ec_id` / `assigned_ec`).
    raw_ec_id = student.get("assigned_ec_id")
    raw_ec_nick = str(student.get("assigned_ec") or "").strip().lstrip("@")
    if raw_ec_nick.lower() in {"unassigned", "none", "null"}:
        raw_ec_nick = ""

    assigned_id: int | None = None
    if raw_ec_id is not None and not isinstance(raw_ec_id, bool):
        try:
            assigned_id = int(raw_ec_id)
        except (TypeError, ValueError):
            assigned_id = None

    if assigned_id is not None or raw_ec_nick:
        matched_role = (
            role_by_id.get(assigned_id) if assigned_id is not None else None
        ) or (role_by_nick.get(raw_ec_nick.lower()) if raw_ec_nick else None)

        # Reject if ec_roles explicitly marks this record inactive/non-fund or exclusively another major.
        is_allowed = True
        if matched_role is not None:
            is_allowed = _role_is_valid_major_fund_ec(matched_role, canonical_major)
            if is_allowed and assigned_id is None and matched_role.get("user_id") is not None:
                try:
                    assigned_id = int(matched_role["user_id"])
                except (TypeError, ValueError):
                    pass
        elif assigned_id is not None and assigned_id in other_major_ec_ids:
            is_allowed = False

        if is_allowed:
            matched_candidates.append((assigned_id, raw_ec_nick, matched_role))

    labels: list[str] = []
    seen_keys: set[tuple[str, str]] = set()
    for ec_uid, nick, rdoc in matched_candidates:
        dkey, label = await _resolve_ec_contact_label(
            ec_uid,
            nick,
            role_doc=rdoc,
            student_by_tg_id=student_by_tg_id,
            ledger_by_ec_id=ledger_by_ec_id,
            ledger_by_nick=ledger_by_nick,
            bot=bot,
            ec_profile_cache=ec_profile_cache,
        )
        if dkey in seen_keys:
            continue
        seen_keys.add(dkey)
        labels.append(label)

    return labels


def build_fund_reminder_text(
    *,
    major: str,
    student_name: str,
    fund_name: str,
    target_amount: int,
    paid: int,
    remaining: int,
    ec_labels: list[str] | None = None,
) -> str:
    """Build the HTML FUND REMINDER message, showing only matched roll-assigned EC(s) when present."""
    ec_list = [label for label in (ec_labels or []) if label]
    body_lines = [
        f"🔔 <b>[{html.escape(major.upper())}] FUND REMINDER</b>",
        "━━━━━━━━━━━━━━━━━━",
        f"👤 အမည်: <b>{html.escape(str(student_name or 'Unknown'))}</b>",
        f"🏷️ ရန်ပုံငွေ: <b>{html.escape(str(fund_name))}</b>",
        "",
        f"🎯 သတ်မှတ်ထားသော ပမာဏ: {target_amount:,} MMK",
        f"📥 သွင်းပြီးထားသော ပမာဏ: {paid:,} MMK",
        f"⚠️ <b>ထပ်မံသွင်းရန် လိုအပ်ငွေ: {remaining:,} MMK</b>",
    ]
    if len(ec_list) == 1:
        body_lines.append(f"🧑‍💼 တာဝန်ခံ EC: {ec_list[0]}")
        closing = "ကျေးဇူးပြု၍ သတ်မှတ်ရက်အတွင်း အထက်ပါ EC ထံ အမြန်ဆုံး ပေးသွင်းပေးပါရန် မေတ္တာရပ်ခံအပ်ပါသည်။"
    elif len(ec_list) >= 2:
        body_lines.append(f"🧑‍💼 တာဝန်ခံ EC: {', '.join(ec_list)}")
        closing = "ကျေးဇူးပြု၍ သတ်မှတ်ရက်အတွင်း အထက်ပါ EC များထံ အမြန်ဆုံး ပေးသွင်းပေးပါရန် မေတ္တာရပ်ခံအပ်ပါသည်။"
    else:
        closing = "ကျေးဇူးပြု၍ သတ်မှတ်ရက်အတွင်း EC များထံအမြန်ဆုံး ပေးသွင်းပေးပါရန် မေတ္တာရပ်ခံအပ်ပါသည်။"

    body_lines.extend([
        "━━━━━━━━━━━━━━━━━━",
        f"<i>{closing}</i>",
    ])
    return "\n".join(body_lines)


async def remind_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    major = await get_user_major(user_id)
    if not await is_major_authorized(user_id, major):
        return

    if not context.args:
        return await update.message.reply_text(
            "⚠️ <b>အသုံးပြုနည်း:</b> <code>/remind &lt;FundID&gt;</code>\n(ဥပမာ - <code>/remind sports</code>)",
            parse_mode=ParseMode.HTML
        )

    fund_id = context.args[0].lower()
    db = get_db(major=major)
    if db is None:
        return await update.message.reply_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
    m_filter = build_major_filter(major)

    fund = await db.funds.find_one({"$and": [build_fund_major_filter(major), {"fund_id": re.compile(f"^{re.escape(fund_id)}$", re.IGNORECASE)}]})
    if not fund:
        return await update.message.reply_text(
            f"⚠️ <b>[{major.upper()}]</b> တွင် <code>{html.escape(fund_id)}</code> အမည်ဖြင့် ရန်ပုံငွေ မရှိပါ။",
            parse_mode=ParseMode.HTML
        )

    target_amount = fund.get("target_amount", 0)
    fund_name = fund.get("fund_name", fund_id)

    raw_students = await db.student_info.find(m_filter).to_list(length=None)
    if not raw_students:
        return await update.message.reply_text(f"⚠️ <b>[{major.upper()}]</b> Database တွင် ကျောင်းသားစာရင်း မရှိသေးပါ။", parse_mode=ParseMode.HTML)

    student_by_tg_id: dict[int, dict] = {}
    unique_students = {}
    for st in raw_students:
        for id_key in ("tg_id", "user_id"):
            uid_val = st.get(id_key)
            if uid_val is not None and not isinstance(uid_val, bool):
                try:
                    student_by_tg_id.setdefault(int(uid_val), st)
                except (TypeError, ValueError):
                    pass
        r_no = st.get("roll_no")
        if not r_no:
            continue
        existing = unique_students.get(r_no)
        has_id = bool(st.get("user_id") or st.get("tg_id"))
        existing_has_id = bool(existing.get("user_id") or existing.get("tg_id")) if existing else False
        if not existing or (not existing_has_id and has_id):
            unique_students[r_no] = st

    # Load EC role & ledger metadata once per /remind invocation (strictly major-scoped).
    canonical_major = normalize_major(major) or major
    shared_db = get_db()
    roles_db = shared_db if shared_db is not None else db
    ec_roles_col = getattr(roles_db, "ec_roles", None)
    all_roles = await ec_roles_col.find({}).to_list(length=None) if ec_roles_col is not None else []
    ec_roles_for_major = [
        row for row in all_roles
        if normalize_major(row.get("major")) == canonical_major
    ]
    major_ec_ids: set[int] = set()
    for row in ec_roles_for_major:
        if row.get("user_id") is not None and not isinstance(row.get("user_id"), bool):
            try:
                major_ec_ids.add(int(row["user_id"]))
            except (TypeError, ValueError):
                pass
    other_major_ec_ids: set[int] = set()
    for row in all_roles:
        rm = normalize_major(row.get("major"))
        if rm and rm != canonical_major and row.get("user_id") is not None and not isinstance(row.get("user_id"), bool):
            try:
                uid_int = int(row["user_id"])
                if uid_int not in major_ec_ids:
                    other_major_ec_ids.add(uid_int)
            except (TypeError, ValueError):
                pass

    ledger_by_ec_id: dict[int, dict] = {}
    ledger_by_nick: dict[str, dict] = {}
    ledgers_col = getattr(db, "ec_ledgers", None)
    if ledgers_col is not None:
        for ldoc in await ledgers_col.find(m_filter).to_list(length=None):
            l_uid = ldoc.get("ec_id") or ldoc.get("user_id")
            if l_uid is not None and not isinstance(l_uid, bool):
                try:
                    ledger_by_ec_id.setdefault(int(l_uid), ldoc)
                except (TypeError, ValueError):
                    pass
            l_uname = _clean_tg_username(ldoc.get("username"))
            if l_uname:
                ledger_by_nick.setdefault(l_uname.lower(), ldoc)

    ec_profile_cache: dict[int, dict[str, str]] = {}
    students = list(unique_students.values())
    await update.message.reply_text(f"⏳ <b>[{major.upper()}] {html.escape(str(fund_name))}</b> အတွက် သတိပေးစာ စတင်ပို့ဆောင်နေပါသည်...", parse_mode=ParseMode.HTML)

    success_count = 0
    failed_students = []

    for student in students:
        paid = get_paid_amount_for_fund(student, fund_id)
        remaining = target_amount - paid

        if remaining > 0:
            stu_uid = student.get("user_id") or student.get("tg_id")
            roll_no = str(student.get("roll_no") or "Unknown")
            tg_uname = student.get("tg_username") or ""
            display_fail = (
                f"{html.escape(roll_no)} (@{html.escape(str(tg_uname))})"
                if tg_uname else f"{html.escape(roll_no)} (No Username)"
            )

            if not stu_uid:
                failed_students.append(display_fail)
                continue

            ec_labels = await resolve_student_fund_ec_labels(
                student,
                major=canonical_major,
                ec_roles_for_major=ec_roles_for_major,
                other_major_ec_ids=other_major_ec_ids,
                student_by_tg_id=student_by_tg_id,
                ledger_by_ec_id=ledger_by_ec_id,
                ledger_by_nick=ledger_by_nick,
                bot=context.bot,
                ec_profile_cache=ec_profile_cache,
            )
            remind_text = build_fund_reminder_text(
                major=major,
                student_name=str(student.get("name") or "Unknown"),
                fund_name=str(fund_name),
                target_amount=target_amount,
                paid=paid,
                remaining=remaining,
                ec_labels=ec_labels,
            )

            delivered = False
            for attempt in range(3):
                try:
                    await context.bot.send_message(
                        chat_id=stu_uid, text=remind_text, parse_mode=ParseMode.HTML
                    )
                    delivered = True
                    break
                except RetryAfter as exc:
                    retry_after = getattr(exc, "retry_after", 1)
                    if hasattr(retry_after, "total_seconds"):
                        retry_delay = retry_after.total_seconds()
                    else:
                        retry_delay = float(retry_after)
                    logger.warning(
                        "Telegram rate limit while reminding user %s; retrying in %.2f seconds (attempt %s/3)",
                        stu_uid, retry_delay, attempt + 1,
                    )
                    if attempt < 2:
                        await asyncio.sleep(max(0.1, retry_delay) + 0.1)
                except Exception as exc:
                    logger.error("Failed to remind user %s: %s", stu_uid, exc)
                    break

            if delivered:
                success_count += 1
                # Keep a modest pacing delay between successful private messages.
                await asyncio.sleep(0.5)
            else:
                failed_students.append(display_fail)

    failed_count = len(failed_students)
    summary_msg = (
        f"✅ <b>[{major.upper()}] သတိပေးခြင်း ပြီးဆုံးပါပြီ။</b>\n\n"
        f"📩 အောင်မြင်စွာ ပို့ပြီးသူ: <b>{success_count}</b> ဦး\n"
        f"❌ ပို့၍မရသူ စုစုပေါင်း: <b>{failed_count}</b> ဦး"
    )
    if failed_count > 0:
        fail_list_str = "\n".join([f"• {fs}" for fs in failed_students])
        summary_msg += f"\n\n<b>[ ⚠️ ပို့၍မရသူများ စာရင်း ]</b>\n{fail_list_str}"

    await update.message.reply_text(summary_msg, parse_mode=ParseMode.HTML)


# ================= 📂 STUDENT MASTER EXPORT (.XLSX) =================
_EXPORT_PREFIX = "exportpick:"


def _hostel_truth(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value or "").strip().lower() in {"true", "yes", "y", "1", "နေသည်", "နေတယ်", "hostel"}


def _build_student_export(sheets: dict[str, list[dict]]) -> io.BytesIO:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    default = wb.active
    wb.remove(default)
    green = PatternFill(fill_type="solid", fgColor="E2F0D9")
    red = PatternFill(fill_type="solid", fgColor="FCE4D6")
    header_fill = PatternFill(fill_type="solid", fgColor="D9EAF7")
    for sheet_name, students in sheets.items():
        ws = wb.create_sheet((sheet_name or "Major")[:31])
        ws.append(["roll", "name", "ph", "hostel"])
        for cell in ws[1]:
            cell.font = Font(bold=True)
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center")
        students = sorted(students, key=lambda st: extract_roll_number(st.get("roll_no", "")))
        for student in students:
            is_hostel = _hostel_truth(student.get("hostel"))
            row_values = [
                sanitize_spreadsheet_cell(f"{extract_roll_number(student):02d}" if extract_roll_number(student) != 9999 and extract_roll_number(student) < 100 else (str(extract_roll_number(student)) if extract_roll_number(student) != 9999 else str(student.get("roll_no", "") or ""))),
                sanitize_spreadsheet_cell(str(student.get("name", "") or "")),
                sanitize_spreadsheet_cell(str(student.get("ph", student.get("phone", "")) or "")),
                is_hostel,
            ]
            ws.append(row_values)
            fill = green if is_hostel else red
            for cell in ws[ws.max_row]:
                cell.fill = fill
            ws.cell(row=ws.max_row, column=4).number_format = '"TRUE";[Red]"FALSE"'
        widths = [14, 32, 18, 12]
        for idx, width in enumerate(widths, start=1):
            ws.column_dimensions[get_column_letter(idx)].width = width
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return output


async def _send_student_export(message, context, major_choice: str, requested_by: int):
    if major_choice == "all" and not is_super_admin(requested_by):
        return await message.reply_text("⛔ All-Major export ကို Super Admin သာ သုံးနိုင်ပါတယ်။")
    if major_choice != "all" and major_choice not in MAJORS:
        return await message.reply_text("❌ Major မမှန်ပါ။")

    majors = MAJORS if major_choice == "all" else [major_choice]
    sheets: dict[str, list[dict]] = {}
    for major in majors:
        if not await is_major_authorized(requested_by, major):
            return await message.reply_text(f"⛔ [{major.upper()}] ကို Export လုပ်ခွင့်မရှိပါ။")
        db = get_db(major=major)
        if db is None:
            return await message.reply_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
        students = await db.student_info.find(build_major_filter(major)).to_list(length=None)
        # Sheet names identify the Major, keeping the four data columns exactly as requested.
        sheets[major.upper()] = students
    total = sum(len(rows) for rows in sheets.values())
    if total == 0:
        return await message.reply_text("📭 Export လုပ်ရန် ကျောင်းသားစာရင်း မရှိပါ။")
    output = await asyncio.to_thread(_build_student_export, sheets)
    filename = f"{major_choice.upper()}_Students_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    caption = (f"✅ <b>{'All Majors' if major_choice == 'all' else major_choice.upper()} Student Export</b>\n"
               f"👥 ကျောင်းသား: <b>{total}</b> ဦး\n"
               "📄 Columns: <code>roll · name · ph · hostel</code>\n"
               "🟩 Hostel TRUE / 🟥 Hostel FALSE")
    db_for_audit = get_db()
    try:
        await log_audit(db_for_audit, major=major_choice if major_choice != "all" else "all",
                        actor_id=requested_by, action="student_export", entity_type="student_info",
                        entity_id=major_choice, details={"student_count": total, "majors": majors})
    except Exception:
        logger.exception("Could not log student export")
    await message.reply_document(document=InputFile(output, filename=filename), caption=caption, parse_mode=ParseMode.HTML)


async def export_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if is_super_admin(user_id):
        if context.args:
            choice = context.args[0].lower()
            if choice == "all":
                return await _send_student_export(update.message, context, "all", user_id)
            major = normalize_export_major(choice)
            if not major:
                return await update.message.reply_text("အသုံးပြုပုံ: `/export` → inline ရွေးရန်၊ သို့မဟုတ် `/export all`၊ `/export ceit`", parse_mode=ParseMode.MARKDOWN)
            return await _send_student_export(update.message, context, major, user_id)
        rows = [[InlineKeyboardButton("🌐 All Majors", callback_data=f"{_EXPORT_PREFIX}all")]]
        for major in MAJORS:
            rows.append([InlineKeyboardButton(major.upper(), callback_data=f"{_EXPORT_PREFIX}{major}")])
        return await update.message.reply_text(
            "📤 <b>Student Export</b>\nExport အတွက် Major ရွေးပါ။ All Majors ကိုရွေးရင် Excel ထဲမှာ Major တစ်ခုစီ သီးခြား worksheet နဲ့ ထွက်ပါမယ်။",
            reply_markup=InlineKeyboardMarkup(rows), parse_mode=ParseMode.HTML)
    major = normalize_export_major(await get_user_major(user_id))
    if not major or not await is_major_authorized(user_id, major):
        return await update.message.reply_text("⛔ ကိုယ့် Major အတွက်သာ Export လုပ်ခွင့်ရှိပါတယ်။")
    return await _send_student_export(update.message, context, major, user_id)


def normalize_export_major(value):
    from services.major_service import normalize_major
    return normalize_major(str(value).strip()) if value is not None else None


async def export_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    choice = query.data[len(_EXPORT_PREFIX):]
    if not is_super_admin(user_id):
        return await query.edit_message_text("⛔ Export Major ရွေးချယ်ခွင့်ကို Super Admin သာ အသုံးပြုနိုင်ပါတယ်။")
    if choice != "all" and choice not in MAJORS:
        return await query.edit_message_text("Major မမှန်ပါ။ `/export` ကို ပြန်စပါ။")
    # Replace the picker message with a progress note, then send the workbook to the same chat.
    await query.edit_message_text("⏳ Excel export ပြင်ဆင်နေပါသည်။")
    return await _send_student_export(query.message, context, choice, user_id)


# ================= 📂 သတ်မှတ် Fund ID အလိုက် Excel (.xlsx) ထုတ်ယူခြင်း (/exportfund) =================
async def export_fund_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    major = await get_user_major(user_id)
    if not await is_major_authorized(user_id, major):
        return
    if len(context.args) < 1:
        return await update.message.reply_text("⚠️ <b>အသုံးပြုနည်း:</b> <code>/exportfund &lt;FundID&gt;</code>", parse_mode=ParseMode.HTML)

    fund_id = context.args[0].lower()
    db = get_db(major=major)
    if db is None:
        return await update.message.reply_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
    m_filter = build_major_filter(major)

    fund = await db.funds.find_one({"$and": [build_fund_major_filter(major), {"fund_id": re.compile(f"^{re.escape(fund_id)}$", re.IGNORECASE)}]})
    if not fund:
        return await update.message.reply_text(f"⚠️ <b>[{major.upper()}]</b> တွင် <code>{html.escape(fund_id)}</code> အမည်ဖြင့် ရန်ပုံငွေ မရှိပါ။", parse_mode=ParseMode.HTML)

    fund_name = fund.get("fund_name", fund_id)
    students = await db.student_info.find(m_filter).to_list(length=None)
    if not students:
        return await update.message.reply_text(f"⚠️ <b>[{major.upper()}]</b> Database ထဲတွင် ကျောင်းသား အချက်အလက် မရှိသေးပါ။", parse_mode=ParseMode.HTML)

    export_data, total_collected = [], 0
    for s in students:
        roll = s.get("roll_no", "➖")
        paid_amount = get_paid_amount_for_fund(s, fund_id)
        export_data.append({
            "roll": roll,
            "roll_num": extract_roll_number(roll),
            "name": s.get("name", "➖"),
            "status": "Paid" if paid_amount > 0 else "Unpaid",
            "paid": paid_amount
        })
        total_collected += paid_amount

    export_data.sort(key=lambda x: (-x["paid"], x["roll_num"]))
    output = await asyncio.to_thread(build_excel_fund_report, fund_name, export_data, total_collected)

    await update.message.reply_document(
        document=output,
        filename=f"{major.upper()}_{fund_name}_Report.xlsx",
        caption=f"✅ <b>[{major.upper()}] {html.escape(str(fund_name))} အတွက် စာရင်းထုတ်ပြီးပါပြီ။</b>\n\n🔹 စုစုပေါင်း ရငွေ: <b>{total_collected:,} MMK</b>",
        parse_mode=ParseMode.HTML
    )

# ================= 📚 OLD SEMESTER FINANCE HISTORY =================
_SEMHIST_PREFIX = "semhist:"


async def semhistory_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if is_super_admin(user_id):
        if context.args:
            choice = normalize_export_major(context.args[0])
            if not choice:
                return await update.message.reply_text("အသုံးပြုပုံ: `/semhistory` သို့မဟုတ် `/semhistory ceit`", parse_mode=ParseMode.MARKDOWN)
            return await _show_semester_history(update.message, choice, edit=False)
        rows = [[InlineKeyboardButton(m.upper(), callback_data=f"{_SEMHIST_PREFIX}{m}")] for m in MAJORS]
        return await update.message.reply_text("📚 အဟောင်း Semester finance history ကြည့်ရန် Major ရွေးပါ။", reply_markup=InlineKeyboardMarkup(rows))
    major = normalize_export_major(await get_user_major(user_id))
    if not major or not await is_major_authorized(user_id, major):
        return await update.message.reply_text("⛔ ကိုယ့် Major history ကိုသာ ကြည့်ခွင့်ရှိပါတယ်။")
    return await _show_semester_history(update.message, major, edit=False)


async def _show_semester_history(target, major: str, edit: bool):
    db = get_db(major=major)
    if db is None:
        return await (target.edit_message_text("❌ Database connection error.") if edit else target.reply_text("❌ Database connection error."))
    current_semester, current_year = await get_major_semester_context(major)
    funds = await db.funds.find({"$and": [build_fund_major_filter(major), {"type": {"$ne": "opening_balance"}}]}).sort("created_at", -1).to_list(length=None)
    old_funds = [f for f in funds if not fund_is_current_semester(f, current_semester, current_year)]
    if not old_funds:
        text = f"📭 [{major.upper()}] မှာ အရင် Semester finance history မရှိသေးပါ။"
        if edit: return await target.edit_message_text(text)
        return await target.reply_text(text)
    students = await db.student_info.find(build_major_filter(major)).to_list(length=None)
    lines = [f"📚 <b>[{major.upper()}] SEMESTER HISTORY</b>", "━━━━━━━━━━━━━━━━━━"]
    for fund in old_funds[:35]:
        fund_id = str(fund.get("fund_id") or "")
        fund_name = html.escape(str(fund.get("fund_name") or fund.get("title") or fund_id))
        amount = int(fund.get("target_amount") or 0)
        collected = sum(get_paid_amount_for_fund(st, fund_id) for st in students)
        semester = html.escape(str(fund.get("semester") or fund.get("closed_semester") or "legacy"))
        status = html.escape(str(fund.get("status", "legacy")))
        lines.append(f"• <b>{fund_name}</b> — {semester} · {status}\n  Fund ID: <code>{html.escape(fund_id)}</code>\n  တစ်ဦးချင်း: {amount:,} MMK · စုစုပေါင်းရငွေ: {collected:,} MMK")
    archives = await db.semester_archives.find({"major": major}).sort("closed_at", -1).to_list(length=5)
    for archive in archives:
        lines.append(f"\n📦 Close record: <b>{html.escape(str(archive.get('semester_name', 'semester')))}</b> — {html.escape(str(archive.get('closed_at', '')))}")
    text = "\n\n".join(lines)
    if len(text) > 3900:
        text = text[:3800] + "\n…\n<i>ကျန်စာရင်းကို အတိုချုံ့ထားသည်။</i>"
    if edit:
        return await target.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Back", callback_data=f"{_SEMHIST_PREFIX}back")]]))
    return await target.reply_text(text, parse_mode=ParseMode.HTML)


async def semhistory_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    choice = query.data[len(_SEMHIST_PREFIX):]
    if choice == "back":
        if is_super_admin(user_id):
            rows = [[InlineKeyboardButton(m.upper(), callback_data=f"{_SEMHIST_PREFIX}{m}")] for m in MAJORS]
            return await query.edit_message_text("📚 Major ရွေးပါ။", reply_markup=InlineKeyboardMarkup(rows))
        own_major = normalize_export_major(await get_user_major(user_id))
        if own_major and await is_major_authorized(user_id, own_major):
            return await query.edit_message_text("`/semhistory` ကို ပြန် run လုပ်ပါ။", parse_mode=ParseMode.MARKDOWN)
        return await query.edit_message_text("⛔ Permission မရှိပါ။")
    if choice not in MAJORS:
        return await query.edit_message_text("Major မမှန်ပါ။")
    if not is_super_admin(user_id):
        own_major = normalize_export_major(await get_user_major(user_id))
        if own_major != choice or not await is_major_authorized(user_id, choice):
            return await query.edit_message_text("⛔ ကိုယ့် Major history ကိုသာ ကြည့်ခွင့်ရှိပါတယ်။")
    return await _show_semester_history(query, choice, edit=True)
