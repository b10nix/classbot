"""EC/Admin /preroll staging dashboard and standalone /rollfill gap-fill wizard."""
from __future__ import annotations

import html
import logging
import math
import re
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import (
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

from database.db import get_db
from services.major_service import get_user_major, is_major_authorized, normalize_major
from services.roll_change_service import RollChangeError
from services.roll_mapping_service import (
    build_roll_projection,
    commit_roll_preview,
    create_roll_preview,
    format_roll_label,
    get_major_term_context,
    mark_notification_outbox_status,
    mark_student_transferred,
    record_notification_delivery,
    record_notification_failures,
    stage_batch_rolls,
    stage_manual_roll,
    upsert_notification_outbox,
)
from utils.auth import is_super_admin

logger = logging.getLogger(__name__)

PREROLL_BROWSE = 8901
PREROLL_EDIT_SINGLE = 8902
PREROLL_EDIT_BATCH = 8903

ROLLFILL_MENU = 8911
ROLLFILL_MANUAL_GAPS = 8912

_PAGE_SIZE = 10


# ================= 🧰 SHARED UI & NOTIFICATION HELPERS =================
def format_change_lines(changes: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for item in changes:
        name = html.escape(str(item.get("student_name") or "Unknown"))
        old_r = html.escape(str(item.get("old_roll_str") or "?"))
        new_r = html.escape(str(item.get("new_roll_str") or "?"))
        lines.append(f"• {name} — <code>{old_r} → {new_r}</code>")
    return lines


async def send_chunked_html(
    target_message,
    header: str,
    lines: list[str],
    *,
    footer: str = "",
    reply_markup: InlineKeyboardMarkup | None = None,
    max_chars: int = 3500,
) -> None:
    """Send long HTML summaries in multiple Telegram-safe chunks."""
    if not lines:
        body = header + (f"\n\n{footer}" if footer else "")
        await target_message.reply_text(body, reply_markup=reply_markup, parse_mode=ParseMode.HTML)
        return

    chunks: list[str] = []
    current = header
    for line in lines:
        addition = f"\n{line}"
        if len(current) + len(addition) > max_chars and current != header:
            chunks.append(current)
            current = f"<i>(ဆက်လက် — Roll Preview)</i>\n{line}"
        else:
            current += addition

    if footer:
        if len(current) + len(footer) + 2 > max_chars:
            chunks.append(current)
            chunks.append(footer)
        else:
            chunks.append(f"{current}\n\n{footer}")
    else:
        chunks.append(current)

    for idx, chunk_text in enumerate(chunks):
        kb = reply_markup if idx == len(chunks) - 1 else None
        await target_message.reply_text(chunk_text, reply_markup=kb, parse_mode=ParseMode.HTML)


def _build_roll_notification_text(
    *,
    major: str,
    semester: int,
    old_roll: str,
    new_roll: str,
    mode: str,
) -> str:
    safe_major = html.escape(major.upper())
    safe_old = html.escape(str(old_roll or "?"))
    safe_new = html.escape(str(new_roll or "?"))
    if mode == "unfill":
        return (
            "<b>Roll Number Update</b>\n\n"
            "သင့်ရဲ့ Roll Number ကို Semester စာရင်းပြင်ဆင်မှုကြောင့် ပြောင်းလဲထားပါတယ်။\n\n"
            f"• Major: <b>{safe_major}</b>\n"
            f"• Semester: <b>{semester}</b>\n"
            f"• Previous Roll: <code>{safe_old}</code>\n"
            f"• New Roll: <code>{safe_new}</code>\n\n"
            "ယခု Roll Number အသစ်ကိုသာ အသုံးပြုပေးပါ။\n\n"
            "ဤပြောင်းလဲမှုသည် ကျောင်းသားစာရင်းရှိ သတ်မှတ်ထားသော Roll နေရာလွတ်များကို "
            "ထိန်းသိမ်းရန် ပြုလုပ်ထားခြင်းဖြစ်ပါတယ်။"
        )
    return (
        "🎉 <b>သင့် Roll Number ပြောင်းလဲမှု အသက်ဝင်ပါပြီ။</b>\n"
        f"🏛 Major: <b>{safe_major}</b> (Sem {semester})\n"
        f"🔁 Old Roll: <code>{safe_old}</code>\n"
        f"✅ New Roll: <code>{safe_new}</code>\n\n"
        "ယခုမှစပြီး Roll အသစ်ကို အသုံးပြုနိုင်ပါပြီ။"
    )


async def dispatch_roll_notifications(
    bot,
    db,
    *,
    batch_id: str,
    major: str,
    semester: int,
    notifications: list[dict[str, Any]],
    mode: str = "rollfill",
) -> dict[str, Any]:
    """Idempotently deliver roll-change DMs via persistent outbox without rolling back commits."""
    outbox_entries = await upsert_notification_outbox(
        db,
        batch_id=batch_id,
        major=major,
        semester=semester,
        mode=mode,
        notifications=notifications,
    )
    sent_count = 0
    failed_count = 0
    skipped_count = 0
    failures: list[dict[str, Any]] = []

    for entry in outbox_entries:
        outbox_id = str(entry["_id"])
        if entry.get("status") == "sent":
            sent_count += 1
            continue

        student_id = entry.get("student_tg_id")
        if student_id is None or str(student_id).strip() == "":
            err = "Missing Telegram user ID on student record"
            await mark_notification_outbox_status(db, outbox_id, status="skipped_no_tg_id", error=err)
            skipped_count += 1
            failures.append({
                "outbox_id": outbox_id,
                "student_tg_id": None,
                "student_name": entry.get("student_name") or "Unknown",
                "error": err,
                "status": "skipped_no_tg_id",
            })
            continue

        msg_text = _build_roll_notification_text(
            major=major,
            semester=semester,
            old_roll=str(entry.get("old_roll_no") or "?"),
            new_roll=str(entry.get("new_roll_no") or "?"),
            mode=mode,
        )
        try:
            await bot.send_message(
                chat_id=int(student_id),
                text=msg_text,
                parse_mode=ParseMode.HTML,
            )
            await mark_notification_outbox_status(db, outbox_id, status="sent")
            sent_count += 1
        except (TelegramError, ValueError, TypeError) as exc:
            logger.warning("Could not notify student %s after batch %s: %s", student_id, batch_id, exc)
            await mark_notification_outbox_status(db, outbox_id, status="failed", error=str(exc))
            failed_count += 1
            failures.append({
                "outbox_id": outbox_id,
                "student_tg_id": student_id,
                "student_name": entry.get("student_name") or "Unknown",
                "error": str(exc),
                "status": "failed",
            })

    delivery_summary = {
        "total": len(outbox_entries),
        "sent": sent_count,
        "failed": failed_count,
        "skipped": skipped_count,
        "undelivered": failed_count + skipped_count,
    }
    await record_notification_delivery(db, batch_id, summary=delivery_summary, failures=failures)
    return {**delivery_summary, "failures": failures}


async def notify_roll_changes(
    bot,
    db,
    *,
    batch_id: str,
    major: str,
    semester: int,
    notifications: list[dict[str, Any]],
    mode: str = "rollfill",
) -> list[dict[str, Any]]:
    """Send non-fatal DM notifications to students whose rolls changed; record failures."""
    report = await dispatch_roll_notifications(
        bot,
        db,
        batch_id=batch_id,
        major=major,
        semester=semester,
        notifications=notifications,
        mode=mode,
    )
    return report["failures"]


async def _resolve_ec_major(update: Update, raw_arg: str | None = None) -> tuple[str | None, str | None]:
    user = update.effective_user
    if user is None:
        return None, "⛔ User identity မတွေ့ပါ။"

    if raw_arg:
        if not is_super_admin(user.id):
            return None, "⛔ Super Admin များသာ အခြား Major ကို arg ဖြင့် ရွေးနိုင်ပါသည်။"
        major = normalize_major(raw_arg)
        if not major:
            return None, "⚠️ Major code မမှန်ပါ။ CEIT, EC, EP, CIVIL, MECH, MC, ARCHI ထဲမှ ရွေးပါ။"
    else:
        major = await get_user_major(user.id)

    if not major or not await is_major_authorized(user.id, major):
        return None, "⛔ သက်ဆိုင်ရာ Major EC သို့မဟုတ် Super Admin များသာ အသုံးပြုနိုင်ပါသည်။"
    return major, None


async def _find_student_in_roster(db, major: str, semester: int, sid_str: str) -> dict[str, Any] | None:
    proj = await build_roll_projection(
        db,
        major=major,
        semester=semester,
        academic_year="__ignore__",
        mode="finalize_as_is",
    )
    for s in proj["active_roster"]:
        if str(s.get("_id")) == sid_str:
            return s
    return None


# ================= 🛠️ /preroll STAGING & REVIEW DASHBOARD =================
def _clear_preroll_ctx(context: ContextTypes.DEFAULT_TYPE) -> None:
    for key in ("preroll_major", "preroll_student_id", "preroll_actor_id"):
        context.user_data.pop(key, None)


def _preroll_dashboard_content(proj: dict[str, Any], major: str) -> tuple[str, InlineKeyboardMarkup]:
    conflicts = proj["conflicts"]
    staged_rows = proj["staged_rows"]
    pending_reqs = proj["pending_requests"]
    unchanged_rows = proj["unchanged_rows"]
    expected = proj["expected_count"]
    active = proj["active_count"]
    gaps = proj["detected_gaps"]

    exp_label = str(expected) if expected is not None else "မသတ်မှတ်ရသေး (/list)"
    gap_label = ", ".join(f"{g:02d}" for g in gaps[:12]) if gaps else "မရှိပါ"
    if len(gaps) > 12:
        gap_label += f" ... (+{len(gaps) - 12})"
    reserved = proj.get("reserved_rolls") or []
    res_label = ", ".join(f"{r:02d}" for r in reserved[:12]) if reserved else "မရှိပါ"
    if len(reserved) > 12:
        res_label += f" ... (+{len(reserved) - 12})"

    lines = [
        f"📋 <b>[{html.escape(major.upper())}] PRE-ROLL STAGING DASHBOARD</b>",
        f"📚 Semester {proj['semester']} ({html.escape(proj['academic_year'])})",
        "━━━━━━━━━━━━━━━━━━",
        f"👥 Active Students: <b>{active}</b> | `/list` Expected: <b>{html.escape(exp_label)}</b>",
        f"🕳️ Ordinary Gaps: <code>{html.escape(gap_label)}</code>",
        f"🔒 Reserved Positions: <code>{html.escape(res_label)}</code>",
        "",
        f"🔴 <b>Conflicts (Duplicate Targets):</b> <b>{len(conflicts)}</b>",
    ]
    for conf in conflicts[:6]:
        owner_parts = []
        for owner in conf["owners"]:
            nm = html.escape(str(owner["student"].get("name") or "?"))
            old_r = format_roll_label(owner["student"])
            owner_parts.append(f"{nm} ({old_r})")
        lines.append(f"   • Roll <code>{conf['roll_number']:02d}</code>: {' / '.join(owner_parts)}")

    lines.append(f"✅ <b>Approved / Staged Changes:</b> <b>{len(staged_rows)}</b>")
    for row in staged_rows[:6]:
        nm = html.escape(str(row["student"].get("name") or "?"))
        old_r = format_roll_label(row["student"])
        new_r = f"{int(row['base_roll']):02d}"
        lines.append(f"   • {nm}: <code>{old_r} → {new_r}</code>")
    if len(staged_rows) > 6:
        lines.append(f"   <i>... နှင့် အခြား {len(staged_rows) - 6} ဦး</i>")

    lines.append(f"⏳ <b>Pending Self-Service Requests:</b> <b>{len(pending_reqs)}</b>")
    lines.append(f"⚪ <b>Unchanged / Not Requested:</b> <b>{len(unchanged_rows)}</b>")
    lines.append("\n<i>Manual edits stage target rolls safely without altering student_info until /rollfinalize.</i>")

    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("👥 Browse Students", callback_data=f"pr:p:{major}:0"),
            InlineKeyboardButton("⚡ Quick Batch Edit", callback_data=f"pr:b:{major}"),
        ],
        [
            InlineKeyboardButton("🔄 Refresh", callback_data=f"pr:d:{major}"),
            InlineKeyboardButton("❌ Cancel", callback_data="pr:c"),
        ],
    ])
    return "\n".join(lines), kb


async def _render_preroll_student_page(db, major: str, semester: int, academic_year: str, page: int) -> tuple[str, InlineKeyboardMarkup]:
    proj = await build_roll_projection(
        db, major=major, semester=semester, academic_year=academic_year, mode="finalize_as_is"
    )
    roster = proj["active_roster"]
    staged_by_id = {r["student_id"]: r for r in proj["staged_rows"]}
    conflict_rolls = {c["roll_number"] for c in proj["conflicts"]}

    total_pages = max(1, math.ceil(len(roster) / _PAGE_SIZE))
    page = max(0, min(page, total_pages - 1))
    start = page * _PAGE_SIZE
    items = roster[start:start + _PAGE_SIZE]

    rows: list[list[InlineKeyboardButton]] = []
    for stu in items:
        sid = str(stu["_id"])
        old_r = format_roll_label(stu)
        name = str(stu.get("name") or "Unknown")[:20]
        staged = staged_by_id.get(sid)
        if staged:
            target_r = int(staged["base_roll"])
            badge = "🔴" if target_r in conflict_rolls else "✅"
            label = f"{badge} {old_r}→{target_r:02d} · {name}"
        else:
            cur = int(old_r) if old_r.isdigit() else None
            badge = "🔴" if cur in conflict_rolls else "⚪"
            label = f"{badge} {old_r} · {name}"
        rows.append([InlineKeyboardButton(label[:60], callback_data=f"pr:s:{major}:{sid}")])

    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"pr:p:{major}:{page - 1}"))
    nav.append(InlineKeyboardButton(f"{page + 1}/{total_pages}", callback_data=f"pr:d:{major}"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton("Next ➡️", callback_data=f"pr:p:{major}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([
        InlineKeyboardButton("⬅️ Dashboard", callback_data=f"pr:d:{major}"),
        InlineKeyboardButton("❌ Cancel", callback_data="pr:c"),
    ])

    text = (
        f"👥 <b>[{html.escape(major.upper())}] ACTIVE STUDENTS (Page {page + 1}/{total_pages})</b>\n"
        "Student တစ်ဦးကို နှိပ်၍ Target Roll သတ်မှတ်ခြင်း သို့မဟုတ် Transferred မှတ်သားခြင်း လုပ်နိုင်ပါသည်။"
    )
    return text, InlineKeyboardMarkup(rows)


async def preroll_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if message is None or user is None:
        return ConversationHandler.END
    if chat is not None and chat.type != "private":
        await message.reply_text("🔒 Student data လုံခြုံရေးအတွက် `/preroll` ကို Bot DM မှာသာ အသုံးပြုပါ။")
        return ConversationHandler.END

    args = list(context.args or [])
    if len(args) > 1:
        await message.reply_text("အသုံးပြုပုံ: <code>/preroll</code> သို့မဟုတ် <code>/preroll ceit</code> (Super Admin)", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    major, err = await _resolve_ec_major(update, args[0] if args else None)
    if err or not major:
        await message.reply_text(err or "⛔ ခွင့်ပြုချက်မရှိပါ။")
        return ConversationHandler.END

    db = get_db(major=major)
    if db is None:
        await message.reply_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
        return ConversationHandler.END

    try:
        major, semester, academic_year, _ = await get_major_term_context(db, major)
        proj = await build_roll_projection(
            db, major=major, semester=semester, academic_year=academic_year, mode="finalize_as_is"
        )
    except RollChangeError as exc:
        await message.reply_text(str(exc), parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    _clear_preroll_ctx(context)
    context.user_data["preroll_major"] = major
    context.user_data["preroll_actor_id"] = user.id

    text, kb = _preroll_dashboard_content(proj, major)
    await message.reply_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    return PREROLL_BROWSE


async def preroll_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    user = update.effective_user
    if query is None or user is None:
        return ConversationHandler.END

    data = query.data or ""
    if data == "pr:c":
        await query.answer()
        _clear_preroll_ctx(context)
        try:
            await query.edit_message_text("🚫 `/preroll` ကို ပိတ်လိုက်ပါပြီ။")
        except TelegramError:
            pass
        return ConversationHandler.END

    actor_id = context.user_data.get("preroll_actor_id")
    if actor_id is not None and int(actor_id) != int(user.id):
        await query.answer("⛔ ဤ session ကို မူလ EC/Admin သာ အသုံးပြုနိုင်ပါသည်။", show_alert=True)
        return PREROLL_BROWSE

    parts = data.split(":")
    action = parts[1] if len(parts) > 1 else ""
    major = normalize_major(parts[2]) if len(parts) > 2 else None
    if not major or not await is_major_authorized(user.id, major):
        await query.answer("⛔ ဒီ Major အတွက် ခွင့်ပြုချက်မရှိပါ။", show_alert=True)
        return ConversationHandler.END

    db = get_db(major=major)
    if db is None:
        await query.answer("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။", show_alert=True)
        return PREROLL_BROWSE

    try:
        major, semester, academic_year, _ = await get_major_term_context(db, major)
    except RollChangeError as exc:
        await query.answer()
        await query.edit_message_text(str(exc), parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    context.user_data["preroll_major"] = major
    context.user_data["preroll_actor_id"] = user.id
    await query.answer()

    if action == "d":
        proj = await build_roll_projection(
            db, major=major, semester=semester, academic_year=academic_year, mode="finalize_as_is"
        )
        text, kb = _preroll_dashboard_content(proj, major)
        await query.edit_message_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
        return PREROLL_BROWSE

    if action == "p":
        page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
        text, kb = await _render_preroll_student_page(db, major, semester, academic_year, page)
        await query.edit_message_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
        return PREROLL_BROWSE

    if action == "b":
        kb = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("⬅️ Dashboard", callback_data=f"pr:d:{major}"),
                InlineKeyboardButton("❌ Cancel", callback_data="pr:c"),
            ]
        ])
        await query.edit_message_text(
            f"⚡ <b>[{html.escape(major.upper())}] QUICK BATCH EDIT</b>\n\n"
            "<code>old:new</code> သို့မဟုတ် <code>tg_id:new</code> ပုံစံဖြင့် တစ်ကြိမ်တည်း ရိုက်ထည့်ပါ။\n"
            "ဥပမာ: <code>12:10 15:14 20:18</code>\n"
            "<i>Swaps (ဥပမာ <code>04:05 05:04</code>) ကိုလည်း တစ်ခါတည်း ထည့်နိုင်ပါသည်။</i>",
            reply_markup=kb,
            parse_mode=ParseMode.HTML,
        )
        return PREROLL_EDIT_BATCH

    sid = parts[3] if len(parts) > 3 else ""
    roster = await build_roll_projection(
        db, major=major, semester=semester, academic_year=academic_year, mode="finalize_as_is"
    )
    student = next((s for s in roster["active_roster"] if str(s["_id"]) == sid), None)
    if student is None:
        await query.edit_message_text(
            "⚠️ Student record ကို Active Roster တွင် မတွေ့တော့ပါ။",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Dashboard", callback_data=f"pr:d:{major}")]]),
        )
        return PREROLL_BROWSE

    name = html.escape(str(student.get("name") or "Unknown"))
    old_r = format_roll_label(student)
    staged_row = next((r for r in roster["staged_rows"] if r["student_id"] == sid), None)
    staged_label = f"<code>{int(staged_row['base_roll']):02d}</code>" if staged_row else "<i>မရှိသေး (Unchanged)</i>"

    if action == "s":
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("✏️ Set/Edit Target Roll", callback_data=f"pr:e:{major}:{sid}")],
            [InlineKeyboardButton("🚪 Mark Transferred / Dropout", callback_data=f"pr:x:{major}:{sid}")],
            [
                InlineKeyboardButton("⬅️ Student List", callback_data=f"pr:p:{major}:0"),
                InlineKeyboardButton("❌ Cancel", callback_data="pr:c"),
            ],
        ])
        await query.edit_message_text(
            f"👤 <b>{name}</b>\n"
            f"🏛 Major: <b>{html.escape(major.upper())}</b> (Sem {semester})\n"
            f"🔢 Current Roll: <code>{html.escape(old_r)}</code>\n"
            f"🎯 Staged Target Roll: {staged_label}\n"
            f"🆔 Telegram ID: <code>{html.escape(str(student.get('tg_id') or student.get('user_id') or 'N/A'))}</code>",
            reply_markup=kb,
            parse_mode=ParseMode.HTML,
        )
        return PREROLL_BROWSE

    if action == "e":
        context.user_data["preroll_student_id"] = sid
        kb = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("⬅️ Back", callback_data=f"pr:s:{major}:{sid}"),
                InlineKeyboardButton("❌ Cancel", callback_data="pr:c"),
            ]
        ])
        await query.edit_message_text(
            f"✏️ <b>{name}</b> (Current: <code>{html.escape(old_r)}</code>)\n\n"
            "Stage လုပ်လိုသော Roll Number အသစ် (1–999) ကို ရိုက်ထည့်ပါ။\n"
            "<i>လက်ရှိ Roll ပြန်ထည့်ပါက Staged Edit ကို ဖယ်ရှားပေးပါမည်။</i>",
            reply_markup=kb,
            parse_mode=ParseMode.HTML,
        )
        return PREROLL_EDIT_SINGLE

    if action == "x":
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Confirm Mark Transferred", callback_data=f"pr:xk:{major}:{sid}")],
            [
                InlineKeyboardButton("⬅️ Back", callback_data=f"pr:s:{major}:{sid}"),
                InlineKeyboardButton("❌ Cancel", callback_data="pr:c"),
            ],
        ])
        await query.edit_message_text(
            f"🚪 <b>Transferred / Dropout အဖြစ် သတ်မှတ်မည်လား?</b>\n\n"
            f"👤 Student: <b>{name}</b> (Roll <code>{html.escape(old_r)}</code>)\n"
            "• <code>status: transferred</code> အဖြစ် soft-mark လုပ်မည် (DB မှ မဖျက်ပါ)။\n"
            "• <code>paid_funds</code> နှင့် <code>payment_history</code> ကို မထိခိုက်ပါ။\n"
            "• Active roster နှင့် Gap Fill တွက်ချက်မှုမှ ဖယ်ထုတ်ပြီး <code>/list</code> count ကို 1 လျှော့ပါမည်။",
            reply_markup=kb,
            parse_mode=ParseMode.HTML,
        )
        return PREROLL_BROWSE

    if action == "xk":
        try:
            res = await mark_student_transferred(
                db,
                major=major,
                semester=semester,
                academic_year=academic_year,
                student_id=student["_id"],
                actor_id=user.id,
                actor_username=user.username or "",
            )
        except RollChangeError as exc:
            await query.edit_message_text(str(exc), parse_mode=ParseMode.HTML)
            return PREROLL_BROWSE

        note = "이미 Transferred ဖြစ်ပြီးသားပါ။" if res["already_transferred"] else (
            "✅ Transferred အဖြစ် သတ်မှတ်ပြီးပါပြီ။"
            + (" (`/list` count -1)" if res.get("decremented_list_total") else "")
        )
        kb = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("⬅️ Student List", callback_data=f"pr:p:{major}:0"),
                InlineKeyboardButton("📊 Dashboard", callback_data=f"pr:d:{major}"),
            ]
        ])
        await query.edit_message_text(
            f"🚪 <b>{name}</b>\n{html.escape(note)}",
            reply_markup=kb,
            parse_mode=ParseMode.HTML,
        )
        return PREROLL_BROWSE

    return PREROLL_BROWSE


async def preroll_receive_single_roll(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    message = update.effective_message
    user = update.effective_user
    if message is None or user is None:
        return ConversationHandler.END

    major = context.user_data.get("preroll_major")
    sid = context.user_data.get("preroll_student_id")
    if not major or not sid or not await is_major_authorized(user.id, major):
        _clear_preroll_ctx(context)
        await message.reply_text("⚠️ Session သက်တမ်းကုန်သွားပါသည်။ `/preroll` ကို ပြန်စပါ။")
        return ConversationHandler.END

    db = get_db(major=major)
    if db is None:
        await message.reply_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
        return ConversationHandler.END

    try:
        major, semester, academic_year, _ = await get_major_term_context(db, major)
        proj = await build_roll_projection(
            db, major=major, semester=semester, academic_year=academic_year, mode="finalize_as_is"
        )
        student = next((s for s in proj["active_roster"] if str(s["_id"]) == sid), None)
        if not student:
            raise RollChangeError("❌ Student ကို Active Roster တွင် မတွေ့တော့ပါ။")
        res = await stage_manual_roll(
            db,
            major=major,
            semester=semester,
            academic_year=academic_year,
            student=student,
            new_roll_raw=(message.text or "").strip(),
            actor_id=user.id,
            actor_username=user.username or "",
        )
    except RollChangeError as exc:
        await message.reply_text(
            str(exc) + "\n\nထပ်မံရိုက်ထည့်ပါ သို့မဟုတ် `/cancel` နှိပ်ပါ။",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="pr:c")]]),
        )
        return PREROLL_EDIT_SINGLE

    context.user_data.pop("preroll_student_id", None)
    await message.reply_text(
        f"✅ Staged update ({html.escape(res['action'])}): "
        f"<code>{html.escape(res['old_roll'])} → {html.escape(res['new_roll'])}</code>",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup([
            [
                InlineKeyboardButton("📊 Dashboard", callback_data=f"pr:d:{major}"),
                InlineKeyboardButton("👥 Students", callback_data=f"pr:p:{major}:0"),
            ]
        ]),
    )
    return PREROLL_BROWSE


async def preroll_receive_batch(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    message = update.effective_message
    user = update.effective_user
    if message is None or user is None:
        return ConversationHandler.END

    major = context.user_data.get("preroll_major")
    if not major or not await is_major_authorized(user.id, major):
        _clear_preroll_ctx(context)
        await message.reply_text("⚠️ Session သက်တမ်းကုန်သွားပါသည်။ `/preroll` ကို ပြန်စပါ။")
        return ConversationHandler.END

    db = get_db(major=major)
    if db is None:
        await message.reply_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
        return ConversationHandler.END

    try:
        major, semester, academic_year, _ = await get_major_term_context(db, major)
        res = await stage_batch_rolls(
            db,
            major=major,
            semester=semester,
            academic_year=academic_year,
            raw_text=(message.text or ""),
            actor_id=user.id,
            actor_username=user.username or "",
        )
    except RollChangeError as exc:
        await message.reply_text(
            str(exc) + "\n\nပြင်ပြီး ပြန်ပို့ပါ သို့မဟုတ် `/cancel` နှိပ်ပါ။",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="pr:c")]]),
        )
        return PREROLL_EDIT_BATCH

    preview_lines = [
        f"• <code>{html.escape(item['old_roll'])} → {html.escape(item['new_roll'])}</code> ({html.escape(item['action'])})"
        for item in res["items"][:15]
    ]
    await message.reply_text(
        f"✅ <b>Batch Staged: {res['count']} ခု အောင်မြင်ပါသည်။</b>\n"
        + "\n".join(preview_lines)
        + ("\n<i>...</i>" if len(res["items"]) > 15 else ""),
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup([
            [
                InlineKeyboardButton("📊 Dashboard", callback_data=f"pr:d:{major}"),
                InlineKeyboardButton("👥 Students", callback_data=f"pr:p:{major}:0"),
            ]
        ]),
    )
    return PREROLL_BROWSE


async def preroll_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    _clear_preroll_ctx(context)
    if update.effective_message:
        await update.effective_message.reply_text("🚫 `/preroll` ကို ပယ်ဖျက်လိုက်ပါပြီ။")
    return ConversationHandler.END


def build_preroll_conversation() -> ConversationHandler:
    cb = CallbackQueryHandler(preroll_callback, pattern=r"^pr:")
    return ConversationHandler(
        entry_points=[CommandHandler("preroll", preroll_start), cb],
        states={
            PREROLL_BROWSE: [cb],
            PREROLL_EDIT_SINGLE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, preroll_receive_single_roll),
                cb,
            ],
            PREROLL_EDIT_BATCH: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, preroll_receive_batch),
                cb,
            ],
        },
        fallbacks=[CommandHandler("cancel", preroll_cancel), cb],
        allow_reentry=True,
        name="ec_preroll_staging",
        persistent=False,
    )


# ================= 🔢 /rollfill STANDALONE GAP FILL TOOL =================
def _clear_rollfill_ctx(context: ContextTypes.DEFAULT_TYPE) -> None:
    for key in ("rollfill_major", "rollfill_actor_id"):
        context.user_data.pop(key, None)


async def _send_rollfill_preview(
    target_message,
    db,
    *,
    actor_id: int,
    major: str,
    semester: int,
    academic_year: str,
    selected_gaps: list[int] | None,
    fill_all: bool,
    roster_verified: bool,
) -> int:
    preview_doc, proj = await create_roll_preview(
        db,
        actor_id=actor_id,
        major=major,
        semester=semester,
        academic_year=academic_year,
        mode="rollfill",
        selected_gaps=selected_gaps,
        fill_all=fill_all,
        roster_verified=roster_verified,
    )
    changes = proj["visible_changes"]
    if not changes:
        await db.roll_operation_previews.update_one(
            {"_id": preview_doc["_id"]}, {"$set": {"status": "cancelled"}}
        )
        await target_message.reply_text("ℹ️ ရွှေ့ပြောင်းရမည့် Roll Number မရှိပါ (ရွေးထားသော Gap အထက်တွင် Student မရှိပါ)။")
        return ConversationHandler.END

    gaps_txt = ", ".join(f"{g:02d}" for g in proj["applied_gaps"])
    reserved = proj.get("reserved_rolls") or []
    res_txt = ", ".join(f"{r:02d}" for r in reserved) if reserved else "မရှိပါ"
    header = (
        f"🔢 <b>[{html.escape(major.upper())}] ROLL FILL PREVIEW</b> (Sem {semester})\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🕳️ Closing Ordinary Gaps: <code>{html.escape(gaps_txt)}</code>\n"
        f"🔒 Reserved (Preserved Empty): <code>{html.escape(res_txt)}</code>\n"
        f"👥 Total Affected Students: <b>{len(changes)}</b> ဦး\n"
        f"🎫 Token: <code>{html.escape(preview_doc['token'])}</code>"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Confirm Roll Fill", callback_data=f"rf:ok:{preview_doc['token']}")],
        [InlineKeyboardButton("❌ Cancel", callback_data=f"rf:c:{preview_doc['token']}")],
    ])
    await send_chunked_html(target_message, header, format_change_lines(changes), reply_markup=kb)
    return ROLLFILL_MENU


async def rollfill_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if message is None or user is None:
        return ConversationHandler.END
    if chat is not None and chat.type != "private":
        await message.reply_text("🔒 Student data လုံခြုံရေးအတွက် `/rollfill` ကို Bot DM မှာသာ အသုံးပြုပါ။")
        return ConversationHandler.END

    args = list(context.args or [])
    if len(args) > 1:
        await message.reply_text("အသုံးပြုပုံ: <code>/rollfill</code> သို့မဟုတ် <code>/rollfill ceit</code> (Super Admin)", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    major, err = await _resolve_ec_major(update, args[0] if args else None)
    if err or not major:
        await message.reply_text(err or "⛔ ခွင့်ပြုချက်မရှိပါ။")
        return ConversationHandler.END

    db = get_db(major=major)
    if db is None:
        await message.reply_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
        return ConversationHandler.END

    try:
        major, semester, academic_year, _ = await get_major_term_context(db, major)
        proj = await build_roll_projection(
            db, major=major, semester=semester, academic_year=academic_year, mode="rollfill"
        )
    except RollChangeError as exc:
        await message.reply_text(str(exc), parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    if not proj["detected_gaps"]:
        res_list = proj.get("reserved_rolls") or []
        res_note = (
            f"\n🔒 Preserved Reserved Positions: <code>{html.escape(', '.join(f'{r:02d}' for r in res_list))}</code>"
            if res_list else ""
        )
        await message.reply_text(
            f"✅ <b>[{html.escape(major.upper())}]</b> Active Roster တွင် ဖြည့်ရမည့် Ordinary Roll Gap မရှိပါ (Active: {proj['active_count']})။"
            + res_note,
            parse_mode=ParseMode.HTML,
        )
        return ConversationHandler.END

    _clear_rollfill_ctx(context)
    context.user_data["rollfill_major"] = major
    context.user_data["rollfill_actor_id"] = user.id

    gaps_txt = ", ".join(f"{g:02d}" for g in proj["detected_gaps"])
    reserved = proj.get("reserved_rolls") or []
    res_txt = ", ".join(f"{r:02d}" for r in reserved) if reserved else "မရှိပါ"
    exp = proj["expected_count"]
    exp_label = str(exp) if exp is not None else "မသတ်မှတ်ရသေး (/list)"
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔢 တွေ့ထားတဲ့ Gap အကုန် Fill မယ်", callback_data=f"rf:all:{major}")],
        [InlineKeyboardButton("✏️ Fill လုပ်မည့် Roll No. ကိုယ်တိုင်ရိုက်ထည့်မယ်", callback_data=f"rf:man:{major}")],
        [InlineKeyboardButton("❌ Cancel", callback_data="rf:c")],
    ])
    await message.reply_text(
        f"🔢 <b>[{html.escape(major.upper())}] STANDALONE ROLL FILL</b> (Sem {semester})\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"👥 Active Registered: <b>{proj['active_count']}</b> | `/list` Expected: <b>{html.escape(exp_label)}</b>\n"
        f"🕳️ Ordinary Gaps: <code>{html.escape(gaps_txt)}</code>\n"
        f"🔒 Reserved Positions (Unchanged): <code>{html.escape(res_txt)}</code>\n\n"
        "<i>Reserved positions များကို ကျော်၍သာ တွက်ချက်မည်ဖြစ်ပြီး Register မလုပ်ရသေးသော ကျောင်းသားများ ကျန်နေနိုင်ပါက Manual gap selection ကိုသာ သုံးပါ။</i>",
        reply_markup=kb,
        parse_mode=ParseMode.HTML,
    )
    return ROLLFILL_MENU


async def rollfill_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    user = update.effective_user
    if query is None or user is None:
        return ConversationHandler.END

    data = query.data or ""
    parts = data.split(":")
    action = parts[1] if len(parts) > 1 else ""

    if action == "c":
        await query.answer()
        tok = parts[2] if len(parts) > 2 else ""
        major = context.user_data.get("rollfill_major")
        db = get_db(major=major) if major else get_db()
        if tok and db is not None:
            await db.roll_operation_previews.update_one(
                {"_id": tok, "actor_id": user.id, "status": "pending"},
                {"$set": {"status": "cancelled"}},
            )
        _clear_rollfill_ctx(context)
        try:
            await query.edit_message_text("🚫 `/rollfill` ကို ပယ်ဖျက်လိုက်ပါပြီ။")
        except TelegramError:
            pass
        return ConversationHandler.END

    actor_id = context.user_data.get("rollfill_actor_id")
    if actor_id is not None and int(actor_id) != int(user.id):
        await query.answer("⛔ ဤ action ကို မူလ Admin/EC သာ လုပ်နိုင်ပါသည်။", show_alert=True)
        return ROLLFILL_MENU

    await query.answer()

    if action == "ok":
        token = parts[2] if len(parts) > 2 else ""
        major = context.user_data.get("rollfill_major")
        db = get_db(major=major) if major else get_db()
        if db is None:
            await query.edit_message_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
            return ConversationHandler.END
        preview = await db.roll_operation_previews.find_one({"_id": token})
        if preview and preview.get("major"):
            major = preview.get("major")
            major_db = get_db(major=major)
            if major_db is None:
                await query.edit_message_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
                return ConversationHandler.END
            db = major_db
        if not major or not await is_major_authorized(user.id, major):
            await query.edit_message_text("⛔ ဒီ Major အတွက် ခွင့်ပြုချက်မရှိပါ။")
            return ConversationHandler.END
        try:
            result = await commit_roll_preview(db, token=token, actor_id=user.id, actor_username=user.username or "")
        except RollChangeError as exc:
            await query.edit_message_text(str(exc), parse_mode=ParseMode.HTML)
            return ConversationHandler.END

        _clear_rollfill_ctx(context)
        if result.get("deduplicated"):
            await query.edit_message_text(
                f"ℹ️ ဤ Roll Fill Batch (<code>{html.escape(result['batch_id'])}</code>) ကို Commit လုပ်ပြီးသားဖြစ်ပါသည်။",
                parse_mode=ParseMode.HTML,
            )
            return ConversationHandler.END

        failures = await notify_roll_changes(
            context.bot,
            db,
            batch_id=result["batch_id"],
            major=result["major"],
            semester=result["semester"],
            notifications=result.get("notifications") or [],
        )
        fail_note = f"\n⚠️ DM Notification မရသူ: <b>{len(failures)}</b> ဦး (Batch record တွင် မှတ်တမ်းတင်ထားပါသည်)" if failures else ""
        await query.edit_message_text(
            f"✅ <b>ROLL FILL COMPLETED</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"🏛 Major: <b>{html.escape(result['major'].upper())}</b> (Sem {result['semester']})\n"
            f"👥 Updated Students: <b>{result['count']}</b> ဦး\n"
            f"🆔 Batch ID: <code>{html.escape(result['batch_id'])}</code>"
            + fail_note,
            parse_mode=ParseMode.HTML,
        )
        return ConversationHandler.END

    major = normalize_major(parts[2]) if len(parts) > 2 else None
    if not major or not await is_major_authorized(user.id, major):
        await query.edit_message_text("⛔ ဒီ Major အတွက် ခွင့်ပြုချက်မရှိပါ။")
        return ConversationHandler.END

    db = get_db(major=major)
    if db is None:
        await query.edit_message_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
        return ConversationHandler.END

    try:
        major, semester, academic_year, _ = await get_major_term_context(db, major)
    except RollChangeError as exc:
        await query.edit_message_text(str(exc), parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    context.user_data["rollfill_major"] = major
    context.user_data["rollfill_actor_id"] = user.id

    if action == "all":
        proj = await build_roll_projection(
            db, major=major, semester=semester, academic_year=academic_year, mode="rollfill", fill_all=True
        )
        if proj["fill_all_blocked_reason"]:
            await query.edit_message_text(
                f"🚫 <b>Automatic Fill All ကို ပိတ်ထားပါသည်။</b>\n\n{proj['fill_all_blocked_reason']}\n\n"
                "👉 <b>Manual Roll Fill</b> ဖြင့် အမှန်တကယ် ထွက်သွားသော Roll များကိုသာ ရိုက်ထည့်နိုင်ပါသည်။",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("✏️ Fill လုပ်မည့် Roll No. ကိုယ်တိုင်ရိုက်ထည့်မယ်", callback_data=f"rf:man:{major}")],
                    [InlineKeyboardButton("❌ Cancel", callback_data="rf:c")],
                ]),
                parse_mode=ParseMode.HTML,
            )
            return ROLLFILL_MENU

        gaps_txt = ", ".join(f"{g:02d}" for g in proj["detected_gaps"])
        await query.edit_message_text(
            f"⚠️ <b>ROSTER COMPLETENESS CONFIRMATION</b>\n\n"
            f"`/list` Expected Count (<b>{proj['expected_count']}</b>) နှင့် Active Registered (<b>{proj['active_count']}</b>) ကိုက်ညီပါသည်။\n"
            f"ပိတ်သိမ်းမည့် Gaps: <code>{html.escape(gaps_txt)}</code>\n\n"
            "ကျောင်းသားအားလုံး Register စုံလင်ပြီး ဤ Gap များသည် တကယ်လစ်လပ်/ထွက်ခွာသွားသူများဖြစ်ကြောင်း အတည်ပြုပါသလား?",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ Roster စုံလင်ကြောင်း အတည်ပြုပြီး Preview ကြည့်မယ်", callback_data=f"rf:av:{major}")],
                [InlineKeyboardButton("❌ Cancel", callback_data="rf:c")],
            ]),
            parse_mode=ParseMode.HTML,
        )
        return ROLLFILL_MENU

    if action == "av":
        try:
            return await _send_rollfill_preview(
                query.message,
                db,
                actor_id=user.id,
                major=major,
                semester=semester,
                academic_year=academic_year,
                selected_gaps=None,
                fill_all=True,
                roster_verified=True,
            )
        except RollChangeError as exc:
            await query.edit_message_text(str(exc), parse_mode=ParseMode.HTML)
            return ConversationHandler.END

    if action == "man":
        await query.edit_message_text(
            f"✏️ <b>[{html.escape(major.upper())}] MANUAL GAP ENTRY</b>\n\n"
            "Fill လုပ်လိုသော လွတ်နေသည့် Roll No. များကို space ခြား၍ ရိုက်ထည့်ပါ။\n"
            "ဥပမာ: <code>4 18</code>\n"
            "<i>ထည့်ထားသော နံပါတ်များကိုသာ ကျုံ့မည်ဖြစ်ပြီး အခြား Roll အလွတ်များကို မထိပါ။</i>",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="rf:c")]]),
            parse_mode=ParseMode.HTML,
        )
        return ROLLFILL_MANUAL_GAPS

    return ROLLFILL_MENU


async def rollfill_receive_manual_gaps(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    message = update.effective_message
    user = update.effective_user
    if message is None or user is None:
        return ConversationHandler.END

    major = context.user_data.get("rollfill_major")
    if not major or not await is_major_authorized(user.id, major):
        _clear_rollfill_ctx(context)
        await message.reply_text("⚠️ Session သက်တမ်းကုန်သွားပါသည်။ `/rollfill` ကို ပြန်စပါ။")
        return ConversationHandler.END

    raw_tokens = [t.strip() for t in re.split(r"[\s,;]+", message.text or "") if t.strip()]
    if not raw_tokens or not all(t.isdigit() for t in raw_tokens):
        await message.reply_text(
            "⚠️ Roll No. များကို ဂဏန်းများဖြင့် space ခြား၍ ထည့်ပါ (ဥပမာ `4 18`)။",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="rf:c")]]),
        )
        return ROLLFILL_MANUAL_GAPS

    selected_gaps = [int(t) for t in raw_tokens]
    db = get_db(major=major)
    if db is None:
        await message.reply_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
        return ConversationHandler.END

    try:
        major, semester, academic_year, _ = await get_major_term_context(db, major)
        return await _send_rollfill_preview(
            message,
            db,
            actor_id=user.id,
            major=major,
            semester=semester,
            academic_year=academic_year,
            selected_gaps=selected_gaps,
            fill_all=False,
            roster_verified=False,
        )
    except RollChangeError as exc:
        await message.reply_text(
            str(exc) + "\n\nပြန်ရိုက်ထည့်ပါ သို့မဟုတ် `/cancel` နှိပ်ပါ။",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="rf:c")]]),
        )
        return ROLLFILL_MANUAL_GAPS


async def rollfill_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    _clear_rollfill_ctx(context)
    if update.effective_message:
        await update.effective_message.reply_text("🚫 `/rollfill` ကို ပယ်ဖျက်လိုက်ပါပြီ။")
    return ConversationHandler.END


def build_rollfill_conversation() -> ConversationHandler:
    cb = CallbackQueryHandler(rollfill_callback, pattern=r"^rf:")
    return ConversationHandler(
        entry_points=[CommandHandler("rollfill", rollfill_start), cb],
        states={
            ROLLFILL_MENU: [cb],
            ROLLFILL_MANUAL_GAPS: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, rollfill_receive_manual_gaps),
                cb,
            ],
        },
        fallbacks=[CommandHandler("cancel", rollfill_cancel), cb],
        allow_reentry=True,
        name="ec_roll_fill",
        persistent=False,
    )


# ================= ⬆️ /unfill PERSISTENT RESERVED GAPS =================
def _is_integer_token(raw: str) -> bool:
    return bool(re.fullmatch(r"[+-]?\d+", raw.strip()))


def _format_unfill_preview_lines(changes: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for item in changes:
        name = html.escape(str(item.get("student_name") or "Unknown"))
        old_r = html.escape(str(item.get("old_roll_str") or "?"))
        new_r = html.escape(str(item.get("new_roll_str") or "?"))
        lines.append(f"Old <code>{old_r}</code> → New <code>{new_r}</code> ({name})")
    return lines


def _unfill_usage_message(is_sa: bool) -> str:
    msg = (
        "⬆️ <b>/unfill — Reserve Roll Positions</b>\n\n"
        "<b>အသုံးပြုပုံ:</b> <code>/unfill &lt;roll1&gt; [roll2 ...]</code>\n"
        "ဥပမာ: <code>/unfill 22 34</code>\n"
    )
    if is_sa:
        msg += (
            "\n<b>Super Admin Syntax:</b> <code>/unfill &lt;major&gt; &lt;roll1&gt; [roll2 ...]</code>\n"
            "ဥပမာ: <code>/unfill ceit 22 34</code>\n"
        )
    msg += "\n<i>သတ်မှတ်ထားသော Roll များကို အမြဲတမ်း Empty/Reserved အဖြစ် သိမ်းဆည်းပြီး နောက်မှ Student များကို အပေါ်သို့ ရွှေ့ပေးပါမည်။</i>"
    return msg


async def parse_unfill_command_args(args: list[str], user_id: int) -> tuple[str, list[int], bool]:
    """Validate `/unfill` arguments and enforce Major EC vs Super Admin authorization."""
    is_sa = is_super_admin(user_id)
    if not args:
        raise RollChangeError(_unfill_usage_message(is_sa))

    first = args[0].strip()
    major: str | None = None
    roll_tokens = args

    if not _is_integer_token(first):
        parsed_major = normalize_major(first)
        if not parsed_major:
            raise RollChangeError(
                f"❌ <code>{html.escape(first)}</code> သည် မှန်ကန်သော Major code သို့မဟုတ် Roll နံပါတ် မဟုတ်ပါ။\n\n"
                + _unfill_usage_message(is_sa)
            )
        if not is_sa:
            assigned = await get_user_major(user_id)
            if parsed_major != assigned:
                raise RollChangeError(
                    f"⛔ သင်သည် [{parsed_major.upper()}] Major အတွက် /unfill လုပ်ပိုင်ခွင့် မရှိပါ။"
                )
        major = parsed_major
        roll_tokens = args[1:]
        if not roll_tokens:
            raise RollChangeError(_unfill_usage_message(is_sa))
    else:
        major = await get_user_major(user_id)

    if not major or not await is_major_authorized(user_id, major):
        raise RollChangeError("⛔ သက်ဆိုင်ရာ Major EC သို့မဟုတ် Super Admin များသာ /unfill ကို အသုံးပြုနိုင်ပါသည်။")

    parsed_rolls: list[int] = []
    for tok in roll_tokens:
        clean = tok.strip()
        if not _is_integer_token(clean):
            raise RollChangeError(
                f"❌ Roll <code>{html.escape(clean)}</code> သည် ဂဏန်းအပြည့် မဟုတ်ပါ။ Positive integer များသာ ထည့်ပါ။"
            )
        val = int(clean)
        if val <= 0:
            raise RollChangeError(
                f"❌ Roll <code>{val}</code> မမှန်ပါ။ 1 နှင့်အထက် Positive integer များသာ ထည့်ပါ။"
            )
        parsed_rolls.append(val)

    deduped = sorted(set(parsed_rolls))
    had_duplicates = len(deduped) != len(parsed_rolls)
    return major, deduped, had_duplicates


async def unfill_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if message is None or user is None:
        return
    if chat is not None and chat.type != "private":
        await message.reply_text("🔒 Student data လုံခြုံရေးအတွက် `/unfill` ကို Bot DM မှာသာ အသုံးပြုပါ။")
        return

    args = list(context.args or [])
    try:
        major, requested_gaps, had_duplicates = await parse_unfill_command_args(args, user.id)
    except RollChangeError as exc:
        await message.reply_text(str(exc), parse_mode=ParseMode.HTML)
        return

    major_db = get_db(major=major)
    if major_db is None:
        await message.reply_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
        return

    try:
        major, semester, academic_year, _ = await get_major_term_context(major_db, major)
        preview_doc, proj = await create_roll_preview(
            major_db,
            actor_id=user.id,
            major=major,
            semester=semester,
            academic_year=academic_year,
            mode="unfill",
            selected_gaps=requested_gaps,
        )
    except RollChangeError as exc:
        await message.reply_text(str(exc), parse_mode=ParseMode.HTML)
        return

    req_txt = ", ".join(f"{g:02d}" for g in proj["requested_gaps"])
    new_res_txt = ", ".join(f"{g:02d}" for g in proj["new_reservations"])
    dup_note = "\nℹ️ <i>Duplicate roll argument များကို အလိုအလျောက် ဖယ်ရှားထားပါသည်။</i>" if had_duplicates else ""

    shifted_res_lines: list[str] = []
    for sr in proj.get("shifted_reservations") or []:
        if sr["changed"]:
            shifted_res_lines.append(f"<code>{sr['old_roll_str']} → {sr['new_roll_str']}</code>")
        else:
            shifted_res_lines.append(f"<code>{sr['old_roll_str']}</code> (unchanged)")
    existing_res_section = (
        f"\n🔒 Existing reserved: {', '.join(shifted_res_lines)}"
        if shifted_res_lines else ""
    )

    header = (
        f"⬆️ <b>UNFILL PREVIEW</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🏛 Major: <b>{html.escape(major.upper())}</b>\n"
        f"📚 Semester: <b>{semester}</b>\n"
        f"🗓 Academic Year: <b>{html.escape(academic_year)}</b>\n\n"
        f"📌 Requested gaps: <code>{html.escape(req_txt)}</code>{dup_note}\n"
        f"👥 Active students: <b>{proj['active_count']}</b> (Count unchanged)\n"
        f"🔁 Students to shift: <b>{len(proj['visible_changes'])}</b>\n"
        f"🔢 Highest roll: <code>{proj['highest_before']} → {proj['highest_after']}</code>"
        f"{existing_res_section}\n"
        f"🆕 New reserved positions: <code>{html.escape(new_res_txt)}</code>\n"
        f"🎫 Token: <code>{html.escape(preview_doc['token'])}</code>\n\n"
        "<b>Preview:</b>"
    )
    footer = "<b>Confirm this operation?</b>"
    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Confirm", callback_data=f"uf:ok:{preview_doc['token']}"),
            InlineKeyboardButton("❌ Cancel", callback_data=f"uf:c:{preview_doc['token']}"),
        ]
    ])
    await send_chunked_html(
        message,
        header,
        _format_unfill_preview_lines(proj["visible_changes"]),
        footer=footer,
        reply_markup=kb,
    )


async def unfill_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    user = update.effective_user
    if query is None or user is None:
        return

    parts = (query.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""
    token = parts[2] if len(parts) > 2 else ""

    shared_db = get_db()
    if shared_db is None:
        await query.answer("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။", show_alert=True)
        return

    preview = await shared_db.roll_operation_previews.find_one({"_id": token}) if token else None
    if preview is None:
        await query.answer()
        await query.edit_message_text("❌ Preview session ကို ရှာမတွေ့ပါ။ /unfill ကို ပြန်စတင်ပါ။")
        return

    if int(preview.get("actor_id") or 0) != int(user.id):
        await query.answer("⛔ ဤ Confirmation button ကို မူလတင်သူ Admin/EC သာ နှိပ်နိုင်ပါသည်။", show_alert=True)
        return

    major = normalize_major(preview.get("major"))
    if not major or not await is_major_authorized(user.id, major):
        await query.answer("⛔ ဒီ Major အတွက် ခွင့်ပြုချက်မရှိပါ။", show_alert=True)
        return

    major_db = get_db(major=major)
    if major_db is None:
        await query.answer("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။", show_alert=True)
        return

    await query.answer()

    if action == "c":
        await major_db.roll_operation_previews.update_one(
            {"_id": token, "actor_id": user.id, "status": "pending"},
            {"$set": {"status": "cancelled"}},
        )
        await query.edit_message_text("🚫 `/unfill` ကို ပယ်ဖျက်လိုက်ပါပြီ။")
        return

    if action == "ok":
        try:
            result = await commit_roll_preview(
                major_db,
                token=token,
                actor_id=user.id,
                actor_username=user.username or "",
            )
        except RollChangeError as exc:
            await query.edit_message_text(str(exc), parse_mode=ParseMode.HTML)
            return

        if result.get("deduplicated"):
            await query.edit_message_text(
                f"ℹ️ ဤ Unfill Batch (<code>{html.escape(result['batch_id'])}</code>) ကို Commit လုပ်ပြီးသားဖြစ်ပါသည်။",
                parse_mode=ParseMode.HTML,
            )
            return

        report = await dispatch_roll_notifications(
            context.bot,
            major_db,
            batch_id=result["batch_id"],
            major=result["major"],
            semester=result["semester"],
            notifications=result.get("notifications") or [],
            mode="unfill",
        )
        res_txt = ", ".join(f"{r:02d}" for r in (result.get("reserved_rolls") or []))
        dm_status = (
            f"📨 DM Sent: <b>{report['sent']}</b> / {report['total']}\n"
            f"⚠️ Failed / Undelivered DMs: <b>{report['undelivered']}</b>"
        )
        if report["undelivered"] > 0:
            dm_status += (
                "\n<i>(Roll changes နှင့် Reserved positions များကို Database တွင် Commit လုပ်ပြီးဖြစ်ပါသည်; "
                "DM မရသူများကို Outbox record တွင် မှတ်တမ်းတင်ထားပါသည်)</i>"
            )
        await query.edit_message_text(
            f"✅ <b>UNFILL COMPLETED</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"🏛 Major: <b>{html.escape(result['major'].upper())}</b> (Sem {result['semester']})\n"
            f"🔒 Active Reserved Positions: <code>{html.escape(res_txt)}</code>\n"
            f"👥 Total Changed Students: <b>{result['count']}</b> ဦး\n"
            f"{dm_status}\n"
            f"🆔 Batch ID: <code>{html.escape(result['batch_id'])}</code>",
            parse_mode=ParseMode.HTML,
        )
