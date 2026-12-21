"""Read-only /fundme: an EC's assigned students' Paid/Partial/Unpaid rolls.

Strictly read-only and self-contained: this module never writes to MongoDB
and does not alter any existing command. Callback data uses the dedicated
``fme:`` prefix and encodes only the owner user_id plus a short index into
the picker state kept in ``context.bot_data``, so it always stays well
under Telegram's 64-byte callback_data limit regardless of fund_id length.
"""
from __future__ import annotations

import html
import logging
import re
import time
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from database.db import get_db, get_shared_db
from services.finance_service import (
    build_fund_major_filter,
    build_major_filter,
    extract_paid_amount,
    extract_roll_number,
    get_paid_amount_for_fund,
    get_short_roll,
)
from services.fund_selection_service import list_fund_options
from services.major_service import get_user_major, is_major_authorized, normalize_major

logger = logging.getLogger(__name__)

_STATE_KEY = "__plumber_fundme_pickers_v1"
_STATE_TTL_SECONDS = 30 * 60
_PAGE_SIZE = 8
_OWNER_ALERT = "ဒီ button ကို ခေါ်ထားသူ EC ပဲ နှိပ်နိုင်ပါသည်။"
_INACTIVE_STUDENT_STATUSES = {"transferred", "inactive", "archived", "deleted", "dropout"}


# ============================ pure helpers ============================

def normalize_ec_name(value: Any) -> str:
    """Normalize an EC nickname/assigned_ec value for comparison."""
    return str(value or "").strip().lower().lstrip("@")


def is_active_student(student: dict) -> bool:
    """Repo convention: transferred students are excluded from finance views.

    Other explicitly inactive statuses are excluded too; a missing status
    (legacy records) counts as active, matching existing reports.
    """
    status = str(student.get("status") or "").strip().casefold()
    return status not in _INACTIVE_STUDENT_STATUSES


_GENERIC_EC_NAMES = {"", "ec", "unassigned"}


def _id_equals(value: Any, user_id: int) -> bool:
    if value is None:
        return False
    try:
        return int(value) == int(user_id)
    except (TypeError, ValueError):
        return str(value).strip() == str(user_id)


def _id_is_empty(value: Any) -> bool:
    return value is None or str(value).strip() in ("", "0")


def student_matches_ec(student: dict, user_id: int, nicknames: set[str]) -> bool:
    """Assigned-EC match, plus the caller's own unassigned student record.

    A student matches when explicitly assigned to the caller
    (``assigned_ec_id`` / ``assigned_ec``), or when the record is the
    caller's own (``tg_id`` / ``user_id``) and is not explicitly assigned
    to a different EC.
    """
    assigned_id = student.get("assigned_ec_id")
    assigned_name = normalize_ec_name(student.get("assigned_ec"))
    if _id_equals(assigned_id, user_id):
        return True
    if assigned_name not in _GENERIC_EC_NAMES and assigned_name in nicknames:
        return True
    own_id = student.get("tg_id")
    if own_id is None:
        own_id = student.get("user_id")
    if not _id_equals(own_id, user_id):
        return False
    # Own record: include only when not assigned to a different EC.
    if not (_id_is_empty(assigned_id) or _id_equals(assigned_id, user_id)):
        return False
    return assigned_name in _GENERIC_EC_NAMES or assigned_name in nicknames


def _dedupe_by_roll(students: list[dict], fund_id: str) -> list[dict]:
    """Collapse legacy duplicate records for the same roll into one row.

    Prefers the record with a payment for this fund, then a Telegram link,
    matching the spirit of existing report de-duplication.
    """
    by_roll: dict[int, dict] = {}
    others: list[dict] = []
    for student in students:
        roll = extract_roll_number(student)
        if roll == 9999 or roll < 1:
            others.append(student)
            continue
        current = by_roll.get(roll)
        if current is None:
            by_roll[roll] = student
            continue
        def score(row: dict) -> tuple:
            return (
                get_paid_amount_for_fund(row, fund_id) > 0,
                bool(row.get("tg_id") or row.get("user_id")),
            )
        if score(student) > score(current):
            by_roll[roll] = student
    return list(by_roll.values()) + others


def classify_students(students: list[dict], fund_id: str, target_amount: int) -> dict:
    """Group assigned students into Paid / Partial / Unpaid by roll."""
    paid: list[dict] = []
    partial: list[dict] = []
    unpaid: list[dict] = []
    collected = 0
    remaining_total = 0
    for student in _dedupe_by_roll(students, fund_id):
        amount = get_paid_amount_for_fund(student, fund_id)
        # extract_paid_amount is the shared legacy/dict parser; keep amounts sane.
        amount = extract_paid_amount(amount)
        roll = extract_roll_number(student)
        row = {
            "roll": roll,
            "label": get_short_roll(student) if roll != 9999 else str(student.get("roll_no") or "?"),
            "amount": amount,
        }
        collected += max(amount, 0)
        if target_amount > 0:
            remaining_total += max(target_amount - amount, 0)
            if amount >= target_amount:
                paid.append(row)
            elif amount > 0:
                row["remaining"] = target_amount - amount
                partial.append(row)
            else:
                unpaid.append(row)
        else:
            if amount > 0:
                paid.append(row)
            else:
                unpaid.append(row)
    for group in (paid, partial, unpaid):
        group.sort(key=lambda r: (r["roll"], r["label"]))
    return {
        "paid": paid,
        "partial": partial,
        "unpaid": unpaid,
        "total_students": len(paid) + len(partial) + len(unpaid),
        "collected": collected,
        "remaining_total": remaining_total,
    }


def _esc(value: Any) -> str:
    return html.escape(str(value if value is not None else ""))


def _roll_list(rows: list[dict]) -> str:
    if not rows:
        return "<i>မရှိပါ</i>"
    return _esc(", ".join(row["label"] for row in rows))


def format_fundme_report(*, major: str, fund: dict, ec_label: str, data: dict) -> str:
    """Render the Burmese HTML report, always within Telegram's limit."""
    target = int(fund.get("target_amount") or 0)
    fund_name = fund.get("fund_name") or fund.get("title") or fund.get("fund_id") or "Unnamed fund"
    lines = [
        f"📋 <b>[{_esc(major.upper())}] MY ASSIGNED FUND STATUS</b>",
        f"🏷️ <b>Fund:</b> {_esc(fund_name)}",
    ]
    if target > 0:
        lines.append(f"🎯 <b>Target:</b> {target:,} MMK / ဦး")
    lines.append(f"👤 <b>EC:</b> @{_esc(str(ec_label).lstrip('@'))}")
    if str(fund.get("assignment_mode") or "") == "single_manager":
        manager = fund.get("managed_by") or fund.get("manager_user_id") or "-"
        lines.append(f"ℹ️ Single Manager Fund — Manager: @{_esc(str(manager).lstrip('@'))}")
    lines += [
        "━━━━━━━━━━━━━━━━━━",
        f"👥 တာဝန်ယူထားသူ: <b>{data['total_students']} ဦး</b>",
        f"💰 ကောက်ခံပြီးစုစုပေါင်း: <b>{data['collected']:,} MMK</b>",
    ]
    if target > 0:
        lines.append(f"⚠️ ကျန်ရှိငွေ (ခန့်မှန်း): <b>{data['remaining_total']:,} MMK</b>")
    lines.append("━━━━━━━━━━━━━━━━━━")
    if data["total_students"] == 0:
        lines.append(
            "\n⚠️ ဒီ Major မှာ သင့်ထံ assign လုပ်ထားသော ကျောင်းသား မရှိသေးပါ။ "
            "<code>/assign_ec</code> ဖြင့် အရင် ခွဲဝေပေးပါ။"
        )

    def build(partial_compact: bool) -> str:
        body = list(lines)
        body += ["", f"✅ <b>ပေးပြီးသူ (Paid - {len(data['paid'])} ဦး):</b>", _roll_list(data["paid"])]
        body += ["", f"⏳ <b>တစ်စိတ်တစ်ပိုင်း (Partial - {len(data['partial'])} ဦး):</b>"]
        if not data["partial"]:
            body.append("<i>မရှိပါ</i>")
        elif partial_compact:
            body.append(_esc(", ".join(
                f"{r['label']} ({r['amount']:,}/{target:,}, ကျန် {r['remaining']:,})"
                for r in data["partial"]
            )))
        else:
            for r in data["partial"]:
                body.append(
                    f"• {_esc(r['label'])} — {r['amount']:,} / {target:,} MMK "
                    f"(ကျန် {r['remaining']:,})"
                )
        body += ["", f"❌ <b>မပေးရသေးသူ (Unpaid - {len(data['unpaid'])} ဦး):</b>", _roll_list(data["unpaid"])]
        return "\n".join(body)

    text = build(partial_compact=False)
    if len(text) > 3900:
        text = build(partial_compact=True)
    if len(text) > 3900:
        text = text[:3800].rstrip() + "\n…\n<i>စာသားရှည်လွန်းသဖြင့် အတိုချုံ့ပြထားသည်။</i>"
    return text


def callback_data(action: str, owner_id: int, index: int | None = None) -> str:
    """Short, owner-checked callback data (always <= 64 bytes)."""
    data = f"fme:{action}:{int(owner_id)}"
    if index is not None:
        data += f":{int(index)}"
    assert len(data.encode("utf-8")) <= 64
    return data


# ============================ data loading ============================

async def _load_active_funds(major: str) -> list[dict]:
    options = await list_fund_options(major, "report")
    return [o for o in options if str(o.get("status") or "active").casefold() == "active"]


async def _ec_nicknames(user_id: int, major: str) -> set[str]:
    shared = get_shared_db()
    if shared is None:
        return set()
    rows = await shared.ec_roles.find(
        {"user_id": int(user_id), "major": major, "active": {"$ne": False}}
    ).to_list(length=None)
    names = {normalize_ec_name(row.get("nickname")) for row in rows}
    names.discard("")
    names.discard("ec")
    return names


async def _fetch_fund(major: str, option: dict) -> dict:
    db = get_db(major=major)
    if db is not None:
        fund = await db.funds.find_one({
            "$and": [
                build_fund_major_filter(major),
                {"fund_id": {"$regex": f"^{re.escape(str(option['fund_id']))}$", "$options": "i"}},
            ]
        })
        if fund is not None:
            return fund
    return dict(option)


async def _build_report(user_id: int, username: str, major: str, option: dict) -> str:
    fund = await _fetch_fund(major, option)
    fund_id = str(fund.get("fund_id") or option["fund_id"])
    nicknames = await _ec_nicknames(user_id, major)
    db = get_db(major=major)
    students: list[dict] = []
    if db is not None:
        raw = await db.student_info.find(build_major_filter(major)).to_list(length=None)
        students = [
            s for s in raw
            if is_active_student(s) and student_matches_ec(s, user_id, nicknames)
        ]
    data = classify_students(students, fund_id, int(fund.get("target_amount") or 0))
    ec_label = sorted(nicknames)[0] if nicknames else (username or str(user_id))
    return format_fundme_report(major=major, fund=fund, ec_label=ec_label, data=data)


# ============================ picker state ============================

def _states(context) -> dict:
    states = context.bot_data.get(_STATE_KEY)
    if not isinstance(states, dict):
        states = {}
        context.bot_data[_STATE_KEY] = states
    now = time.time()
    for owner in list(states):
        if float(states[owner].get("expires_at", 0)) <= now:
            states.pop(owner, None)
    return states


def _picker_keyboard(owner_id: int, options: list[dict], page: int) -> InlineKeyboardMarkup:
    page_count = max(1, (len(options) + _PAGE_SIZE - 1) // _PAGE_SIZE)
    page = min(max(page, 0), page_count - 1)
    rows = []
    for idx, option in enumerate(options[page * _PAGE_SIZE:(page + 1) * _PAGE_SIZE]):
        real_idx = page * _PAGE_SIZE + idx
        label = str(option.get("fund_name") or option.get("fund_id"))[:60]
        rows.append([InlineKeyboardButton(label, callback_data=callback_data("p", owner_id, real_idx))])
    if page_count > 1:
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton("⬅️ Prev", callback_data=callback_data("pg", owner_id, page - 1)))
        nav.append(InlineKeyboardButton(f"{page + 1}/{page_count}", callback_data=callback_data("noop", owner_id)))
        if page < page_count - 1:
            nav.append(InlineKeyboardButton("Next ➡️", callback_data=callback_data("pg", owner_id, page + 1)))
        rows.append(nav)
    return InlineKeyboardMarkup(rows)


def _report_keyboard(owner_id: int, index: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("🔄 Refresh", callback_data=callback_data("r", owner_id, index)),
        InlineKeyboardButton("⬅️ Fund ပြန်ရွေးရန်", callback_data=callback_data("list", owner_id)),
    ]])


async def _safe_answer(query, text: str | None = None, show_alert: bool = False) -> None:
    try:
        await query.answer(text, show_alert=show_alert)
    except BadRequest as exc:
        if "too old" in str(exc).casefold() or "query id is invalid" in str(exc).casefold():
            return
        raise


async def _safe_edit(query, text: str, reply_markup=None) -> None:
    try:
        await query.edit_message_text(text, reply_markup=reply_markup, parse_mode=ParseMode.HTML)
    except BadRequest as exc:
        if "message is not modified" in str(exc).casefold():
            return
        raise


async def _show_picker(target, context, *, user_id: int, major: str, edit: bool, page: int = 0):
    options = await _load_active_funds(major)
    if not options:
        text = "လက်ရှိ စစ်ဆေးနိုင်သော Fund မရှိသေးပါ။"
        if edit:
            return await _safe_edit(target, text)
        return await target.reply_text(text)
    _states(context)[int(user_id)] = {
        "major": major,
        "options": options,
        "expires_at": time.time() + _STATE_TTL_SECONDS,
    }
    page_count = max(1, (len(options) + _PAGE_SIZE - 1) // _PAGE_SIZE)
    body = (
        f"<b>[{_esc(major.upper())}] ကိုယ့်တာဝန်ကျ ကျောင်းသားများ၏ ငွေပေးအခြေအနေ</b>\n\n"
        f"စစ်ဆေးမည့် Fund ကို ရွေးပါ။\nစာမျက်နှာ: {min(page, page_count - 1) + 1}/{page_count}"
    )
    markup = _picker_keyboard(user_id, options, page)
    if edit:
        return await _safe_edit(target, body, reply_markup=markup)
    return await target.reply_text(body, reply_markup=markup, parse_mode=ParseMode.HTML)


# ============================ handlers ============================

async def fundme_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user is None or update.message is None:
        return
    user_id = int(update.effective_user.id)
    major = normalize_major(await get_user_major(user_id))
    if not major:
        return await update.message.reply_text(
            "⚠️ သင်၏ Major ကို အတည်ပြု၍ မရပါ။ Admin ထံ ဆက်သွယ်ပါ။"
        )
    if not await is_major_authorized(user_id, major):
        return await update.message.reply_text("⛔ ဒီ Major အတွက် အသုံးပြုခွင့် မရှိပါ။")
    return await _show_picker(update.message, context, user_id=user_id, major=major, edit=False)


async def fundme_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query is None or query.from_user is None or not query.data:
        return
    parts = query.data.split(":")
    if len(parts) < 3 or parts[0] != "fme":
        return await _safe_answer(query, "Fund picker data မမှန်ပါ။", show_alert=True)
    action = parts[1]
    try:
        owner_id = int(parts[2])
        index = int(parts[3]) if len(parts) > 3 else None
    except ValueError:
        return await _safe_answer(query, "Fund picker data မမှန်ပါ။", show_alert=True)

    clicker_id = int(query.from_user.id)
    if clicker_id != owner_id:
        return await _safe_answer(query, _OWNER_ALERT, show_alert=True)

    state = _states(context).get(owner_id)
    if state is None:
        await _safe_answer(query)
        return await _safe_edit(query, "⚠️ ဒီရွေးချယ်မှု သက်တမ်းကုန်သွားပါပြီ။ <code>/fundme</code> ကို ပြန်စပါ။")
    major = state["major"]
    if not await is_major_authorized(clicker_id, major):
        _states(context).pop(owner_id, None)
        return await _safe_answer(query, "ဒီ Major အတွက် ခွင့်ပြုချက် မရှိတော့ပါ။", show_alert=True)
    state["expires_at"] = time.time() + _STATE_TTL_SECONDS

    await _safe_answer(query)
    if action == "noop":
        return
    if action == "list":
        return await _show_picker(query, context, user_id=owner_id, major=major, edit=True)
    if action == "pg":
        options = state["options"]
        page_count = max(1, (len(options) + _PAGE_SIZE - 1) // _PAGE_SIZE)
        page = min(max(index or 0, 0), page_count - 1)
        body = (
            f"<b>[{_esc(major.upper())}] ကိုယ့်တာဝန်ကျ ကျောင်းသားများ၏ ငွေပေးအခြေအနေ</b>\n\n"
            f"စစ်ဆေးမည့် Fund ကို ရွေးပါ။\nစာမျက်နှာ: {page + 1}/{page_count}"
        )
        return await _safe_edit(query, body, reply_markup=_picker_keyboard(owner_id, options, page))
    if action in {"p", "r"}:
        options = state["options"]
        if index is None or not (0 <= index < len(options)):
            return await _safe_edit(query, "⚠️ ဒီ Fund ကို မတွေ့တော့ပါ။ <code>/fundme</code> ကို ပြန်စပါ။")
        text = await _build_report(
            owner_id, query.from_user.username or "", major, options[index]
        )
        return await _safe_edit(query, text, reply_markup=_report_keyboard(owner_id, index))
    return await _safe_answer(query, "မသိသော action ဖြစ်ပါတယ်။", show_alert=True)
