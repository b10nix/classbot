"""Student /roll conversation, semester-window admin command and EC approval UI."""
from __future__ import annotations

import html
import logging
from datetime import datetime, timedelta, timezone

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes, ConversationHandler

from database.db import get_db
from services.roll_change_service import (
    RollChangeError,
    _period_marker_matches,
    check_roll_change_eligibility,
    cleanup_expired_roll_approval_messages,
    configure_roll_change_window,
    create_roll_change_request,
    get_roll_request,
    process_roll_request_decision,
    finalize_roll_change_requests,
    recover_stuck_roll_approvals,
    set_roll_request_notifications,
)
from services.roll_number_service import normalize_roll_input, parse_roll_number, RollNumberError
from services.finance_service import build_major_filter
from services.major_service import get_user_major, is_major_authorized, normalize_major
from services.roll_mapping_service import (
    build_roll_projection,
    commit_roll_preview,
    create_roll_preview,
    format_roll_label,
    get_major_term_context,
    load_active_reserved_rolls,
    _as_utc,
    utc_now,
)
from handlers.student.roll_preroll import (
    format_change_lines,
    notify_roll_changes,
    send_chunked_html,
)
from utils.auth import is_super_admin

logger = logging.getLogger(__name__)

ROLL_INPUT = 8701
ROLL_CONFIRM = 8702


def _mm_datetime(value) -> str:
    if not isinstance(value, datetime):
        return "?"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    mm_tz = timezone(timedelta(hours=6, minutes=30))
    return value.astimezone(mm_tz).strftime("%Y-%m-%d %I:%M %p")


def _student_current_roll(student: dict) -> str:
    return str(student.get("roll_no") or student.get("roll_number_str") or student.get("roll_number") or "?")


async def roll_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if message is None or user is None:
        return ConversationHandler.END
    if chat is not None and chat.type != "private":
        await message.reply_text("🔒 `/roll` ကို Student အချက်အလက် လုံခြုံစေရန် Bot DM ထဲမှာသာ အသုံးပြုပါ။")
        return ConversationHandler.END

    context.user_data.pop("roll_request_draft", None)
    try:
        info = await check_roll_change_eligibility(user.id)
    except RollChangeError as exc:
        await message.reply_text(str(exc), parse_mode=ParseMode.HTML)
        return ConversationHandler.END
    student = info["student"]
    major = info["major"]
    await message.reply_text(
        "🔁 <b>Student Roll Change Request</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"👤 Student: <b>{html.escape(str(student.get('name') or 'Unknown'))}</b>\n"
        f"🏛 Major: <b>{major.upper()}</b>\n"
        f"📚 Semester: <b>{info['semester']}</b> ({html.escape(info['academic_year'])})\n"
        f"🔢 လက်ရှိ Roll: <code>{html.escape(_student_current_roll(student))}</code>\n\n"
        "Roll အသစ်ကို ဂဏန်းသီးသန့် ထည့်ပါ။ ဥပမာ <code>10</code>\n"
        "မိမိရဲ့ လက်ရှိ Roll နံပါတ်ကို ပြန်တောင်းနိုင်ပါတယ်။\n"
        "⚠️ အောင်မြင်ပြီးသွားရင် Self-service နဲ့ တစ်ကြိမ်သာ ပြောင်းခွင့်ရှိပါတယ်။",
        parse_mode=ParseMode.HTML,
    )
    return ROLL_INPUT


async def roll_receive_new_number(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    user = update.effective_user
    if message is None or user is None or not message.text:
        return ROLL_INPUT
    raw = message.text.strip()
    try:
        roll_number, roll_number_str = normalize_roll_input(raw)
        info = await check_roll_change_eligibility(user.id, roll_number)
    except RollChangeError as exc:
        await message.reply_text(str(exc), parse_mode=ParseMode.HTML)
        return ROLL_INPUT
    except ValueError:
        await message.reply_text("⚠️ Roll Number ကို ဂဏန်း 1 မှ 999 အတွင်း ထည့်ပါ။ ဥပမာ <code>43</code>", parse_mode=ParseMode.HTML)
        return ROLL_INPUT

    context.user_data["roll_request_draft"] = {
        "new_roll_number": roll_number,
        "new_roll_number_str": roll_number_str,
        "major": info["major"],
    }
    student = info["student"]
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ အတည်ပြုတင်မယ်", callback_data="rollconfirm:yes"),
        InlineKeyboardButton("✖️ မတင်တော့ပါ", callback_data="rollconfirm:no"),
    ]])
    await message.reply_text(
        "📋 <b>Roll Change အတည်ပြုရန်</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"👤 Student: <b>{html.escape(str(student.get('name') or 'Unknown'))}</b>\n"
        f"🏛 Major: <b>{info['major'].upper()}</b>\n"
        f"🔢 လက်ရှိ Roll: <code>{html.escape(_student_current_roll(student))}</code>\n"
        f"🆕 တောင်းဆိုမည့် Roll: <code>{html.escape(roll_number_str)}</code>\n\n"
        "ဒီ Roll Change Request ကို သက်ဆိုင်ရာ Major EC များထံ ပို့မလား?",
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
    )
    return ROLL_CONFIRM


async def roll_confirm_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user = update.effective_user
    if query is None or user is None:
        return ConversationHandler.END
    await query.answer()
    choice = (query.data or "").split(":", 1)[-1]
    draft = context.user_data.get("roll_request_draft")
    if choice != "yes":
        context.user_data.pop("roll_request_draft", None)
        await query.edit_message_text("Request မတင်တော့ပါ။ Roll Number ကို လက်ရှိအတိုင်းထားပါတယ်။")
        return ConversationHandler.END
    if not draft:
        await query.edit_message_text("⌛ ဒီအတည်ပြုချက် သက်တမ်းကုန်သွားပါပြီ။ `/roll` ကို ပြန်ခေါ်ပါ။")
        return ConversationHandler.END

    try:
        prepared = await create_roll_change_request(
            user.id,
            user.username,
            draft["new_roll_number"],
        )
        request = prepared["request"]
        ec_targets = prepared["ec_targets"]
    except RollChangeError as exc:
        context.user_data.pop("roll_request_draft", None)
        await query.edit_message_text(str(exc), parse_mode=ParseMode.HTML)
        return ConversationHandler.END
    except Exception:
        logger.exception("Unable to create roll-change request for Telegram user %s", user.id)
        context.user_data.pop("roll_request_draft", None)
        await query.edit_message_text("❌ Request ဖန်တီးစဉ် Error ဖြစ်သွားပါတယ်။ နောက်မှ ပြန်စမ်းပါ။")
        return ConversationHandler.END

    request_id = str(request["_id"])
    approval_messages: list[dict] = []
    failed_ec_ids: list[int] = []
    request_text = _format_ec_request_message(request)
    for target in ec_targets:
        ec_id = int(target["user_id"])
        try:
            # Send without buttons first. Message IDs are persisted before buttons are enabled,
            # so a fast EC decision can still update every EC's copy of the request.
            sent = await context.bot.send_message(
                chat_id=ec_id,
                text=request_text,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
            approval_messages.append({
                "ec_user_id": ec_id,
                "chat_id": ec_id,
                "message_id": sent.message_id,
            })
        except TelegramError as exc:
            failed_ec_ids.append(ec_id)
            logger.warning("Unable to send roll request %s to EC %s: %s", request_id, ec_id, exc)
        except Exception:
            failed_ec_ids.append(ec_id)
            logger.exception("Unexpected error sending roll request %s to EC %s", request_id, ec_id)

    try:
        request = await set_roll_request_notifications(request_id, approval_messages, failed_ec_ids)
    except RollChangeError as exc:
        context.user_data.pop("roll_request_draft", None)
        await query.edit_message_text(str(exc), parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Approve", callback_data=f"rolla:{request_id}:approve"),
        InlineKeyboardButton("❌ Reject", callback_data=f"rolla:{request_id}:reject"),
    ]])
    for item in approval_messages:
        latest = await get_roll_request(request_id)
        if not latest or latest.get("status") != "pending":
            break
        try:
            await context.bot.edit_message_reply_markup(
                chat_id=item["chat_id"],
                message_id=item["message_id"],
                reply_markup=keyboard,
            )
        except TelegramError:
            logger.exception("Unable to attach approval buttons for roll request %s", request_id)
        latest = await get_roll_request(request_id)
        if not latest or latest.get("status") != "pending":
            # A decision might have arrived as soon as the first keyboard appeared.
            await _sync_approval_messages(context, latest or request)
            break

    context.user_data.pop("roll_request_draft", None)
    sent_count = len(approval_messages)
    failed_text = ""
    if failed_ec_ids:
        failed_text = f"\n⚠️ EC {len(failed_ec_ids)} ဦးထံ DM မရောက်ပါ။ သူတို့က Bot ကို Start မလုပ်ထားနိုင်ပါ။"
    await query.edit_message_text(
        "✅ <b>Roll Change Request တင်ပြီးပါပြီ။</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"Request ID: <code>{request_id}</code>\n"
        f"Major: <b>{request['major'].upper()}</b>\n"
        f"တောင်းဆိုထားတဲ့ Roll: <code>{html.escape(request['new_roll_no'])}</code>\n"
        f"EC Notification: <b>{sent_count}/{len(ec_targets)}</b> ဦးထံ ပို့ပြီးပါပြီ။\n\n"
        "EC တစ်ဦးက ဆုံးဖြတ်ပြီးတာနဲ့ Request အားလုံးမှာ Button ပိတ်သွားပါမယ်။"
        f"{failed_text}",
        parse_mode=ParseMode.HTML,
    )
    return ConversationHandler.END


async def roll_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("roll_request_draft", None)
    message = update.effective_message
    if message:
        await message.reply_text("Roll Change Request ကို ပယ်ဖျက်လိုက်ပါတယ်။")
    return ConversationHandler.END


async def roll_approval_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user = update.effective_user
    if query is None or user is None:
        return
    parts = (query.data or "").split(":")
    if len(parts) != 3:
        await query.answer("Invalid callback.", show_alert=True)
        return
    _, request_id, decision = parts
    try:
        result = await process_roll_request_decision(
            request_id,
            user.id,
            user.username,
            decision,
        )
    except RollChangeError as exc:
        await query.answer(str(exc).replace("<code>", "").replace("</code>", ""), show_alert=True)
        latest = await get_roll_request(request_id)
        if latest and latest.get("status") in {"approved", "rejected", "conflict", "error", "expired"}:
            await _sync_approval_messages(context, latest)
        return
    except Exception:
        logger.exception("EC decision failed for roll request %s", request_id)
        await query.answer("Error ဖြစ်သွားပါတယ်။ Request status ကို စစ်ဆေးပါ။", show_alert=True)
        return

    status = (result or {}).get("status", "unknown")
    if status == "approved":
        await query.answer("✅ EC Approved — Finalization စောင့်နေပါတယ်။")
    elif status == "rejected":
        await query.answer("Request ကို Reject လုပ်ပြီးပါပြီ။")
    else:
        await query.answer("Request ကို ဆက်လုပ်မရပါ။ Conflict ဖြစ်နေပါတယ်။", show_alert=True)
    await _sync_approval_messages(context, result or {})
    await _notify_student_of_decision(context, result or {})

    if status in {"approved", "rejected", "conflict", "error", "expired"} and context.job_queue:
        context.job_queue.run_once(
            cleanup_expired_roll_approval_messages,
            when=300,
            data={"request_id": request_id},
            name=f"delete_roll_request_{request_id}",
        )


async def _sync_approval_messages(context: ContextTypes.DEFAULT_TYPE, request: dict):
    if not request:
        return
    status = request.get("status")
    if status not in {"approved", "rejected", "conflict", "error", "expired"}:
        return
    status_text = _final_status_text(request)
    for item in request.get("approval_messages", []):
        try:
            await context.bot.edit_message_text(
                chat_id=int(item["chat_id"]),
                message_id=int(item["message_id"]),
                text=status_text,
                parse_mode=ParseMode.HTML,
                reply_markup=None,
                disable_web_page_preview=True,
            )
        except TelegramError as exc:
            # Already edited/deleted messages do not require further action.
            if "message is not modified" not in str(exc).lower() and "message to edit not found" not in str(exc).lower():
                logger.warning("Could not update EC notification for roll request %s: %s", request.get("_id"), exc)


async def _notify_student_of_decision(context: ContextTypes.DEFAULT_TYPE, request: dict):
    student_id = request.get("student_tg_id")
    if not student_id:
        return
    status = request.get("status")
    if status == "approved":
        text = (
            "✅ <b>Roll Change Request ကို EC က အတည်ပြုပြီးပါပြီ။</b>\n"
            f"Major: <b>{html.escape(str(request.get('major', '')).upper())}</b>\n"
            f"လက်ရှိ Roll: <code>{html.escape(str(request.get('old_roll_no') or '?'))}</code>\n"
            f"အတည်ပြုထားသော Roll အသစ်: <code>{html.escape(str(request.get('new_roll_no') or '?'))}</code>\n\n"
            "⚠️ Roll Change ကာလပြီးဆုံးပြီး Admin က Finalize လုပ်ပြီးမှ Roll အသစ် အသက်ဝင်ပါမယ်။ "
            "အဲဒီအချိန်အထိ လက်ရှိ Roll ကိုပဲ အသုံးပြုပါ။"
        )
    elif status == "rejected":
        text = (
            "❌ <b>Roll Change Request ကို Reject လုပ်လိုက်ပါတယ်။</b>\n"
            f"Major: <b>{html.escape(str(request.get('major', '')).upper())}</b>\n"
            f"တောင်းဆိုထားတဲ့ Roll: <code>{html.escape(str(request.get('new_roll_no') or '?'))}</code>\n"
            "Self-service quota မသုံးထားပါ။ Window ဖွင့်ထားချိန်မှာ ပြန်တင်နိုင်ပါတယ်။"
        )
    else:
        text = (
            "⚠️ <b>Roll Change Request ကို အတည်ပြုမပြီးနိုင်ပါ။</b>\n"
            "Student record သို့မဟုတ် Semester အချက်အလက် ပြောင်းလဲနေပါတယ်။\n"
            "သက်ဆိုင်ရာ EC ကို ဆက်သွယ်ပေးပါ။"
        )
    try:
        await context.bot.send_message(chat_id=int(student_id), text=text, parse_mode=ParseMode.HTML)
    except TelegramError as exc:
        logger.warning("Could not notify student %s about roll request %s: %s", student_id, request.get("_id"), exc)


def _format_ec_request_message(request: dict) -> str:
    return (
        "🔔 <b>ROLL CHANGE REQUEST</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"👤 Student: <b>{html.escape(str(request.get('student_name') or 'Unknown'))}</b>\n"
        f"🏛 Major: <b>{html.escape(str(request.get('major') or '').upper())}</b>\n"
        f"📚 Semester: <b>{html.escape(str(request.get('semester') or '?'))}</b> "
        f"({html.escape(str(request.get('academic_year') or '?'))})\n"
        f"🔢 Current Roll: <code>{html.escape(str(request.get('old_roll_no') or '?'))}</code>\n"
        f"🆕 Requested Roll: <code>{html.escape(str(request.get('new_roll_no') or '?'))}</code>\n"
        f"🆔 Request ID: <code>{html.escape(str(request.get('_id') or ''))}</code>\n\n"
        "Approve သို့မဟုတ် Reject လုပ်ရန် အောက်က Button ကိုနှိပ်ပါ။"
    )


def _final_status_text(request: dict) -> str:
    status = request.get("status")
    status_labels = {
        "approved": "✅ <b>EC က အတည်ပြုပြီးပါပြီ — Finalize စောင့်နေပါတယ်။</b>",
        "rejected": "❌ <b>Reject လုပ်ပြီးပါပြီ။</b>",
        "conflict": "⚠️ <b>Request ကို ဆက်လုပ်မရပါ — Record Conflict</b>",
        "error": "⚠️ <b>Request လုပ်ဆောင်ရာမှာ Error ဖြစ်သွားပါတယ်။</b>",
        "expired": "⌛ <b>Semester ပြောင်းလဲသွားတဲ့အတွက် Request သက်တမ်းကုန်သွားပါပြီ။</b>",
    }
    reviewer = request.get("reviewed_by_username") or request.get("reviewed_by") or "EC"
    extra = ""
    if status == "approved":
        extra = (
            f"\nApproved Roll: <code>{html.escape(str(request.get('new_roll_no') or '?'))}</code>"
            "\n⚠️ Finalize မလုပ်မချင်း Student ရဲ့ လက်ရှိ Roll မပြောင်းသေးပါ။"
        )
    elif status == "conflict":
        extra = "\nEC က Student record ကို ပြန်စစ်ပေးရန် လိုအပ်ပါတယ်။"
    return (
        "🔔 <b>ROLL CHANGE REQUEST</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"{status_labels.get(status, 'Request resolved')}\n"
        f"👤 Student: <b>{html.escape(str(request.get('student_name') or 'Unknown'))}</b>\n"
        f"🏛 Major: <b>{html.escape(str(request.get('major') or '').upper())}</b>\n"
        f"🔢 Old Roll: <code>{html.escape(str(request.get('old_roll_no') or '?'))}</code>\n"
        f"🆕 Requested Roll: <code>{html.escape(str(request.get('new_roll_no') or '?'))}</code>\n"
        f"👮 Decided by: <code>{html.escape(str(reviewer))}</code>{extra}\n\n"
        "ဒီ Message ကို ၅ မိနစ်အကြာ အလိုအလျောက် ဖျက်ပါမယ်။"
    )


def _roll_sort_key(student: dict) -> tuple[int, str]:
    raw = student.get("roll_number") or student.get("roll_number_str") or student.get("roll_no") or ""
    try:
        number = parse_roll_number(str(raw))["roll_number"]
    except (RollNumberError, TypeError, ValueError):
        number = 10000
    return number, str(student.get("name") or "").casefold()


async def _send_roll_status_lines(message, title: str, lines: list[str]) -> None:
    if not lines:
        return
    chunks: list[str] = []
    current = title + "\n"
    for line in lines:
        if len(current) + len(line) + 1 > 3500 and current.strip():
            chunks.append(current.rstrip())
            current = title + " (ဆက်ရန်)\n"
        current += line + "\n"
    if current.strip():
        chunks.append(current.rstrip())
    for chunk in chunks:
        await message.reply_text(chunk, parse_mode=ParseMode.HTML)


async def roll_status_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show applied, EC-pending, EC-approved/staged and remaining roll changes."""
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if message is None or user is None:
        return
    if chat is not None and chat.type != "private":
        await message.reply_text("🔒 Student အချက်အလက်များကို ကာကွယ်ရန် `/rollstatus` ကို Bot DM ထဲမှာသာ အသုံးပြုပါ။")
        return

    args = list(context.args or [])
    if len(args) > 1:
        await message.reply_text("အသုံးပြုပုံ: `/rollstatus` သို့မဟုတ် `/rollstatus ceit` (Super Admin)")
        return
    if args:
        major = normalize_major(args[0])
        if not major:
            await message.reply_text("Major code မမှန်ပါ။ CEIT, EC, EP, CIVIL, ME, MC, ARCHI ထဲမှ ရွေးပါ။")
            return
    else:
        major = await get_user_major(user.id)

    if not major or not await is_major_authorized(user.id, major):
        await message.reply_text("⛔ သက်ဆိုင်ရာ Major EC သို့မဟုတ် Super Admin သာ `/rollstatus` ကို အသုံးပြုနိုင်ပါသည်။")
        return

    db = get_db(major=major)
    if db is None:
        await message.reply_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
        return
    settings = await db.academic_settings.find_one({"major": major}) or {}
    try:
        semester = int(settings.get("current_semester"))
    except (TypeError, ValueError):
        await message.reply_text(f"⚠️ [{major.upper()}] အတွက် လက်ရှိ Semester မသတ်မှတ်ရသေးပါ။")
        return
    academic_year = str(settings.get("academic_year") or "").strip()
    if not academic_year:
        await message.reply_text(f"⚠️ [{major.upper()}] အတွက် Academic Year မသတ်မှတ်ရသေးပါ။")
        return

    period_query = {"major": major, "semester": semester, "academic_year": academic_year}
    students = await db.student_info.find(build_major_filter(major)).to_list(length=None)
    if not students:
        await message.reply_text(f"📭 [{major.upper()}] အတွက် Student Record မတွေ့ပါ။")
        return
    students.sort(key=_roll_sort_key)

    period_requests = await db.roll_change_requests.find(period_query).to_list(length=None)
    active_requests = [
        row for row in period_requests
        if row.get("active") is True and row.get("status") in {"preparing", "pending", "processing"}
    ]
    staged_requests = [
        row for row in period_requests
        if row.get("status") == "approved" and row.get("finalization_status") == "pending"
    ]
    finalized_requests = [
        row for row in period_requests
        if row.get("status") == "approved" and row.get("finalization_status") == "applied"
    ]
    # Compatibility: old releases immediately changed the student record after EC approval.
    legacy_approved = [
        row for row in period_requests
        if row.get("status") == "approved" and "finalization_status" not in row
    ]

    def _request_tg_ids(rows):
        result = set()
        for row in rows:
            try:
                result.add(int(row.get("student_tg_id")))
            except (TypeError, ValueError):
                pass
        return result

    waiting_ids = _request_tg_ids(active_requests)
    staged_ids = _request_tg_ids(staged_requests)
    applied_ids = _request_tg_ids(finalized_requests + legacy_approved)

    used_request_ids = [
        str(row.get("roll_change_used_request_id"))
        for row in students if row.get("roll_change_used_request_id")
    ]
    legacy_used_requests = await db.roll_change_requests.find({"_id": {"$in": used_request_ids}}).to_list(length=None) if used_request_ids else []
    legacy_request_by_id = {str(row.get("_id")): row for row in legacy_used_requests}

    completed: list[dict] = []
    waiting: list[dict] = []
    staged: list[dict] = []
    remaining: list[dict] = []
    staged_by_record = {str(row.get("student_record_id")): row for row in staged_requests}

    for student in students:
        raw_tg_id = student.get("tg_id") or student.get("user_id")
        try:
            tg_id = int(raw_tg_id) if raw_tg_id is not None else None
        except (TypeError, ValueError):
            tg_id = None
        is_completed = tg_id is not None and tg_id in applied_ids
        if not is_completed and student.get("roll_change_used") is True:
            is_completed = _period_marker_matches(student, semester, academic_year)
            if not is_completed and student.get("roll_change_used_semester") is None:
                legacy_request = legacy_request_by_id.get(str(student.get("roll_change_used_request_id") or ""))
                if legacy_request:
                    try:
                        legacy_semester = int(legacy_request.get("semester"))
                    except (TypeError, ValueError):
                        legacy_semester = None
                    is_completed = legacy_semester == semester and str(legacy_request.get("academic_year") or "") == academic_year
                else:
                    try:
                        is_completed = int(student.get("current_semester")) == semester
                    except (TypeError, ValueError):
                        is_completed = False
        if is_completed:
            completed.append(student)
        elif str(student.get("_id")) in staged_by_record or (tg_id is not None and tg_id in staged_ids):
            staged.append(student)
        elif tg_id is not None and tg_id in waiting_ids:
            waiting.append(student)
        else:
            remaining.append(student)

    total = len(students)
    percent = len(completed) / total * 100 if total else 0.0
    window = settings.get("roll_change_window") or {}
    window_open = bool(window.get("active"))
    window_closes = window.get("closes_at")
    if isinstance(window_closes, datetime):
        if window_closes.tzinfo is None:
            window_closes = window_closes.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) >= window_closes.astimezone(timezone.utc):
            window_open = False
    reserved_docs = await load_active_reserved_rolls(db, major, semester, academic_year)
    reserved_label = (
        ", ".join(f"{int(r['roll_number']):02d}" for r in reserved_docs)
        if reserved_docs else "မရှိပါ"
    )
    window_state = "ဖွင့်ထား" if window_open else "ပိတ်ထား"
    await message.reply_text(
        f"📊 <b>[{html.escape(major.upper())}] ROLL CHANGE STATUS</b>\n"
        f"📚 Semester {semester} · {html.escape(academic_year)}\n"
        f"🔒 Roll Change Window: <b>{window_state}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"👥 စုစုပေါင်း Student: <b>{total}</b> ဦး\n"
        f"✅ Finalize ပြီး Roll ပြောင်းပြီး: <b>{len(completed)}</b> ဦး\n"
        f"🟢 EC Approved · Finalize စောင့်: <b>{len(staged)}</b> ဦး\n"
        f"⌛ EC Approval စောင့်: <b>{len(waiting)}</b> ဦး\n"
        f"🔁 Request မတင်ရသေး: <b>{len(remaining)}</b> ဦး\n"
        f"🔒 Reserved Empty Rolls: <code>{html.escape(reserved_label)}</code>\n"
        f"📈 အမှန်တကယ် ပြီးစီးမှု: <b>{percent:.1f}%</b>",
        parse_mode=ParseMode.HTML,
    )

    def student_line(student: dict, label: str, request: dict | None = None) -> str:
        roll = html.escape(_student_current_roll(student))
        name = html.escape(str(student.get("name") or "အမည်မသိ"))
        no_telegram = " · Telegram မချိတ်ထား" if not (student.get("tg_id") or student.get("user_id")) else ""
        if request:
            new_roll = html.escape(str(request.get("new_roll_no") or "?"))
            return f"🟢 <code>{roll}</code> → <code>{new_roll}</code> — {name} · Finalize စောင့်နေ"
        return f"{label} <code>{roll}</code> — {name}{no_telegram}"

    await _send_roll_status_lines(
        message, f"🟢 <b>EC Approved · Finalize စောင့်နေသူများ ({len(staged)})</b>",
        [student_line(row, "🟢", staged_by_record.get(str(row.get("_id")))) for row in staged],
    )
    await _send_roll_status_lines(
        message, f"⌛ <b>EC Approval စောင့်နေသူများ ({len(waiting)})</b>",
        [student_line(row, "⌛") for row in waiting],
    )
    await _send_roll_status_lines(
        message, f"🔁 <b>Roll Change Request မတင်ရသေးသူများ ({len(remaining)})</b>",
        [student_line(row, "🔁") for row in remaining],
    )
    if not waiting and not staged and not remaining:
        await message.reply_text("🎉 ဒီ Semester အတွက် Roll Change အားလုံး Finalize ပြီးပါပြီ။")


async def roll_finalize_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Preflight, preview (with optional gap-fill), and commit staged roll changes."""
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if message is None or user is None:
        return
    if chat is not None and chat.type != "private":
        await message.reply_text("🔒 Student Roll Data လုံခြုံရေးအတွက် `/rollfinalize` ကို Bot DM မှာသာ အသုံးပြုပါ။")
        return
    if not is_super_admin(user.id):
        await message.reply_text("⛔ Super Admin သာ Roll Finalization လုပ်နိုင်ပါတယ်။")
        return
    args = list(context.args or [])
    if len(args) != 1:
        await message.reply_text("အသုံးပြုပုံ: `/rollfinalize ceit` (Roll Change Window ပိတ်ပြီးမှ အသုံးပြုပါ။)")
        return

    major = normalize_major(args[0])
    if not major:
        await message.reply_text("⚠️ Major code မမှန်ပါ။")
        return
    db = get_db(major=major)
    if db is None:
        await message.reply_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
        return

    try:
        major, semester, academic_year, settings = await get_major_term_context(db, major)
    except RollChangeError as exc:
        await message.reply_text(str(exc), parse_mode=ParseMode.HTML)
        return

    window = settings.get("roll_change_window") or {}
    closes_at = _as_utc(window.get("closes_at"))
    if window.get("active") and (closes_at is None or utc_now() < closes_at):
        await message.reply_text(
            f"🔒 Roll Change Window မပိတ်သေးပါ။ အရင် <code>/rollwindow {major} close</code> လုပ်ပါ။",
            parse_mode=ParseMode.HTML,
        )
        return

    proj = await build_roll_projection(
        db, major=major, semester=semester, academic_year=academic_year, mode="finalize_as_is"
    )
    if proj["pending_requests"]:
        await message.reply_text(
            f"⏳ EC Approval စောင့်ဆိုင်းနေသော Pending Request <b>{len(proj['pending_requests'])}</b> ခု ရှိနေသေးပါသည်။\n"
            f"<code>/rollstatus {major}</code> သို့မဟုတ် <code>/preroll {major}</code> ဖြင့် အရင်စစ်ဆေးပါ။",
            parse_mode=ParseMode.HTML,
        )
        return

    if proj["conflicts"]:
        conflict_lines = []
        for conf in proj["conflicts"][:15]:
            owners_txt = " / ".join(
                f"{html.escape(str(o['student'].get('name') or '?'))} ({html.escape(format_roll_label(o['student']))})"
                for o in conf["owners"]
            )
            conflict_lines.append(f"• Roll <code>{conf['roll_number']:02d}</code>: {owners_txt}")
        await message.reply_text(
            f"🔴 <b>Roll Finalization Blocked — Duplicate Target Rolls ({len(proj['conflicts'])})</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            + "\n".join(conflict_lines)
            + f"\n\n👉 <code>/preroll {major}</code> ကို ဖွင့်ပြီး Conflict များကို အရင်ရှင်းလင်းပါ။",
            parse_mode=ParseMode.HTML,
        )
        return

    if not proj["plan_items"] and not proj["detected_gaps"]:
        await message.reply_text("📭 Finalize လုပ်ရန် Staged Roll Change သို့မဟုတ် ဖြည့်ရန် Gap မရှိသေးပါ။")
        return

    try:
        preview_doc, proj = await create_roll_preview(
            db,
            actor_id=user.id,
            major=major,
            semester=semester,
            academic_year=academic_year,
            mode="finalize_as_is",
        )
    except RollChangeError as exc:
        await message.reply_text(str(exc), parse_mode=ParseMode.HTML)
        return

    gaps = proj["detected_gaps"]
    gap_summary = ", ".join(f"{g:02d}" for g in gaps[:20]) if gaps else "မရှိပါ"
    if len(gaps) > 20:
        gap_summary += f" ... (+{len(gaps) - 20})"

    reserved = proj.get("reserved_rolls") or []
    res_summary = ", ".join(f"{r:02d}" for r in reserved[:20]) if reserved else "မရှိပါ"
    if len(reserved) > 20:
        res_summary += f" ... (+{len(reserved) - 20})"

    exp = proj["expected_count"]
    exp_label = str(exp) if exp is not None else "မသတ်မှတ်ရသေး (/list)"
    visible = proj["visible_changes"]
    header = (
        f"📋 <b>[{html.escape(major.upper())}] ROLL FINALIZE PREVIEW</b>\n"
        f"📚 Semester {semester} ({html.escape(academic_year)})\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"👥 Active Students: <b>{proj['active_count']}</b> | `/list` Expected: <b>{html.escape(exp_label)}</b>\n"
        f"🔁 Changed Rolls: <b>{len(visible)}</b> | Staged Requests: <b>{len(proj['staged_requests'])}</b>\n"
        f"🕳️ Ordinary Gaps: <code>{html.escape(gap_summary)}</code>\n"
        f"🔒 Reserved Positions (Preserved Empty): <code>{html.escape(res_summary)}</code>\n"
        f"🎫 Token: <code>{html.escape(preview_doc['token'])}</code>"
    )

    buttons: list[list[InlineKeyboardButton]] = []
    if proj["plan_items"]:
        buttons.append([InlineKeyboardButton("✅ Finalize As-Is (ဒီတိုင်းထားမယ်)", callback_data=f"rollfin:ok:{preview_doc['token']}")])
    if gaps:
        buttons.append([InlineKeyboardButton("🔢 Finalize + Fill Gaps (Roll လွတ်တွေပါ ဖြည့်မယ်)", callback_data=f"rollfin:gs:{major}")])
    buttons.append([InlineKeyboardButton("❌ Cancel", callback_data=f"rollfin:c:{preview_doc['token']}")])

    await send_chunked_html(
        message,
        header,
        format_change_lines(visible) if visible else ["<i>(Roll نံပါတ် ပြောင်းလဲမှု မရှိပါ)</i>"],
        reply_markup=InlineKeyboardMarkup(buttons),
    )


async def roll_finalize_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle /rollfinalize confirmation, gap-fill verification, and cancellation callbacks."""
    query = update.callback_query
    user = update.effective_user
    if query is None or user is None:
        return
    if not is_super_admin(user.id):
        await query.answer("⛔ Super Admin သာ လုပ်ဆောင်နိုင်ပါတယ်။", show_alert=True)
        return

    parts = (query.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""
    arg = parts[2] if len(parts) > 2 else ""

    await query.answer()

    if action == "c":
        db = get_db()
        if db is not None and arg:
            await db.roll_operation_previews.update_one(
                {"_id": arg, "actor_id": user.id, "status": "pending"},
                {"$set": {"status": "cancelled"}},
            )
        await query.edit_message_text("🚫 `/rollfinalize` ကို ပယ်ဖျက်လိုက်ပါပြီ။")
        return

    if action == "gs":
        major = normalize_major(arg)
        if not major:
            await query.edit_message_text("⚠️ Major code မမှန်ပါ။")
            return
        db = get_db(major=major)
        if db is None:
            await query.edit_message_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
            return
        try:
            major, semester, academic_year, _ = await get_major_term_context(db, major)
        except RollChangeError as exc:
            await query.edit_message_text(str(exc), parse_mode=ParseMode.HTML)
            return

        proj = await build_roll_projection(
            db, major=major, semester=semester, academic_year=academic_year, mode="finalize_fill_gaps", fill_all=True
        )
        if proj["fill_all_blocked_reason"]:
            await query.edit_message_text(
                f"🚫 <b>Finalize + Fill Gaps ကို ပိတ်ထားပါသည်။</b>\n\n{proj['fill_all_blocked_reason']}\n\n"
                "👉 <code>/preroll</code> သို့မဟုတ် <code>/list</code> ကို အရင်စစ်ပါ၊ သို့မဟုတ် <code>/rollfinalize "
                + html.escape(major)
                + "</code> မှ Finalize As-Is ကို သုံးပါ။",
                parse_mode=ParseMode.HTML,
            )
            return

        gaps_txt = ", ".join(f"{g:02d}" for g in proj["detected_gaps"])
        await query.edit_message_text(
            f"⚠️ <b>ROSTER COMPLETENESS CONFIRMATION (Finalize + Fill Gaps)</b>\n\n"
            f"`/list` Expected Count (<b>{proj['expected_count']}</b>) နှင့် Active Registered (<b>{proj['active_count']}</b>) ကိုက်ညီပါသည်။\n"
            f"ပိတ်သိမ်းမည့် Gaps: <code>{html.escape(gaps_txt)}</code>\n\n"
            "ကျောင်းသားအားလုံး Register စုံလင်ပြီး ဤ Gap များကို Compact လုပ်မည်ဖြစ်ကြောင်း အတည်ပြုပါသလား?",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ Roster စုံလင်ကြောင်း အတည်ပြုပြီး Gap-Fill Preview ကြည့်မယ်", callback_data=f"rollfin:gv:{major}")],
                [InlineKeyboardButton("❌ Cancel", callback_data="rollfin:c:")],
            ]),
            parse_mode=ParseMode.HTML,
        )
        return

    if action == "gv":
        major = normalize_major(arg)
        if not major:
            await query.edit_message_text("⚠️ Major code မမှန်ပါ။")
            return
        db = get_db(major=major)
        if db is None:
            await query.edit_message_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
            return
        try:
            major, semester, academic_year, _ = await get_major_term_context(db, major)
            preview_doc, proj = await create_roll_preview(
                db,
                actor_id=user.id,
                major=major,
                semester=semester,
                academic_year=academic_year,
                mode="finalize_fill_gaps",
                fill_all=True,
                roster_verified=True,
            )
        except RollChangeError as exc:
            await query.edit_message_text(str(exc), parse_mode=ParseMode.HTML)
            return

        gaps_txt = ", ".join(f"{g:02d}" for g in proj["applied_gaps"])
        header = (
            f"🔢 <b>[{html.escape(major.upper())}] FINALIZE + FILL GAPS PREVIEW</b> (Sem {semester})\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"🕳️ Closing Gaps: <code>{html.escape(gaps_txt)}</code>\n"
            f"👥 Total Changed Rolls: <b>{len(proj['visible_changes'])}</b> ဦး\n"
            f"🎫 Token: <code>{html.escape(preview_doc['token'])}</code>"
        )
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Confirm Finalize + Fill Gaps", callback_data=f"rollfin:ok:{preview_doc['token']}")],
            [InlineKeyboardButton("❌ Cancel", callback_data=f"rollfin:c:{preview_doc['token']}")],
        ])
        await send_chunked_html(query.message, header, format_change_lines(proj["visible_changes"]), reply_markup=kb)
        return

    if action == "ok":
        db = get_db()
        if db is None:
            await query.edit_message_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
            return
        preview = await db.roll_operation_previews.find_one({"_id": arg})
        if preview and preview.get("major"):
            major_db = get_db(major=preview["major"])
            if major_db is None:
                await query.edit_message_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
                return
            db = major_db
        try:
            result = await commit_roll_preview(db, token=arg, actor_id=user.id, actor_username=user.username or "")
        except RollChangeError as exc:
            await query.edit_message_text(str(exc), parse_mode=ParseMode.HTML)
            return

        if result.get("deduplicated"):
            await query.edit_message_text(
                f"ℹ️ ဤ Roll Finalize Batch (<code>{html.escape(result['batch_id'])}</code>) ကို Commit လုပ်ပြီးသားဖြစ်ပါသည်။",
                parse_mode=ParseMode.HTML,
            )
            return

        failures = await notify_roll_changes(
            context.bot,
            db,
            batch_id=result["batch_id"],
            major=result["major"],
            semester=result["semester"],
            notifications=result.get("notifications") or [],
        )
        fail_note = f"\n⚠️ DM Notification မရသူ: <b>{len(failures)}</b> ဦး" if failures else ""
        await query.edit_message_text(
            "✅ <b>ROLL CHANGE FINALIZATION SUCCESS</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"🏛 Major: <b>{html.escape(result['major'].upper())}</b>\n"
            f"📚 Semester: <b>{result['semester']}</b> ({html.escape(result['academic_year'])})\n"
            f"👥 Roll ပြောင်းပြီး Student: <b>{result['count']}</b> ဦး\n"
            f"🆔 Batch: <code>{html.escape(result['batch_id'])}</code>\n\n"
            "Student Records အားလုံးကို Update လုပ်ပြီးပါပြီ။ Roll အသစ်တွေ အသက်ဝင်ပါပြီ။"
            + fail_note,
            parse_mode=ParseMode.HTML,
        )


async def roll_window_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    user = update.effective_user
    if message is None or user is None:
        return
    if not is_super_admin(user.id):
        await message.reply_text("⛔ Super Admin သာ Roll Change Window ကို ဖွင့်/ပိတ်နိုင်ပါတယ်။")
        return
    args = list(context.args or [])
    if len(args) < 2 or len(args) > 3:
        await message.reply_text(
            "အသုံးပြုပုံ:\n"
            "<code>/rollwindow &lt;major&gt; open [days]</code>\n"
            "<code>/rollwindow &lt;major&gt; close</code>\n"
            "ဥပမာ: <code>/rollwindow ceit open 14</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    major, action = args[0], args[1].lower()
    days = 14
    if action == "open" and len(args) == 3:
        try:
            days = int(args[2])
        except ValueError:
            await message.reply_text("⚠️ days ကို ဂဏန်းအဖြစ် ထည့်ပါ။")
            return
    elif action == "close" and len(args) == 3:
        await message.reply_text("⚠️ close command မှာ days မထည့်ရပါ။")
        return
    try:
        result = await configure_roll_change_window(major, action, user.id, days)
    except RollChangeError as exc:
        await message.reply_text(str(exc), parse_mode=ParseMode.HTML)
        return
    if action == "open":
        await message.reply_text(
            "✅ <b>Roll Change Window ဖွင့်ပြီးပါပြီ။</b>\n"
            f"Major: <b>{result['major'].upper()}</b>\n"
            f"Semester: <b>{result['semester']}</b> ({html.escape(result['academic_year'])})\n"
            f"ဖွင့်ချိန်: <code>{_mm_datetime(result['opens_at'])}</code>\n"
            f"ပိတ်ချိန်: <code>{_mm_datetime(result['closes_at'])}</code>",
            parse_mode=ParseMode.HTML,
        )
    else:
        await message.reply_text(
            f"🔒 [{result['major'].upper()}] Roll Change Window ပိတ်ပြီးပါပြီ။\n"
            f"Status စစ်ရန်: <code>/rollstatus {result['major']}</code>\n"
            f"အားလုံး EC Approved ဖြစ်ပြီးမှ Finalize လုပ်ရန်: <code>/rollfinalize {result['major']}</code>",
            parse_mode=ParseMode.HTML,
        )


async def roll_request_cleanup_job(context: ContextTypes.DEFAULT_TYPE):
    try:
        recovered = await recover_stuck_roll_approvals(context)
        for request in recovered:
            await _sync_approval_messages(context, request)
            await _notify_student_of_decision(context, request)
        await cleanup_expired_roll_approval_messages(context)
    except Exception:
        logger.exception("Roll request cleanup/recovery job failed")
