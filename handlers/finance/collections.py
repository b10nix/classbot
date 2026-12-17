# handlers/finance/collections.py
"""Opt-in Collection & Headcount System (/collect, /collection, /setchannel).

Separate from mandatory class funds (db.funds) and /vault.
Supports Channel posting (auto-forwarded to linked Discussion Group),
deep-link opt-in/opt-out, optional pricing, Quick Mark Paid, live edits,
auto-close background job, and unpaid/deadline reminders.
"""
from __future__ import annotations

import asyncio
import html
import logging
import os
import re
import secrets
from datetime import datetime, timedelta, timezone

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, ChatMigrated, Forbidden, RetryAfter, TelegramError
from telegram.ext import (
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

from database.db import get_db, get_shared_db
from services.audit_service import log_audit
from services.finance_service import extract_roll_number, get_short_roll
from services.major_service import (
    find_student_record_by_user_id,
    get_user_major,
    is_major_authorized,
    normalize_major,
    resolve_ec_nick_by_id_in_major,
)
from utils.auth import is_super_admin
from utils.constants import CLASS_GROUP_IDS, MAJOR_GROUP_IDS

logger = logging.getLogger(__name__)

MM_TZ = timezone(timedelta(hours=6, minutes=30))

# /collect wizard states
COL_TITLE, COL_PRICE, COL_DEADLINE, COL_CONFIRM = range(910, 914)
# /collection edit & quick-pay states
COL_EDIT_VALUE, COL_QUICK_PAY = range(920, 922)

PAGE_SIZE_LIST = 7
PAGE_SIZE_ENTRIES = 10
REMINDER_COOLDOWN_MINUTES = 30

_WIZARD_KEY = "__plumber_collect_wizard"
_INPUT_KEY = "__plumber_collection_input"


# ================= 🔧 HELPERS =================
def _esc(val) -> str:
    return html.escape(str(val if val is not None else ""))


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _as_mmt(dt: datetime) -> datetime:
    return _as_utc(dt).astimezone(MM_TZ)


def _fmt_dt(dt: datetime | None) -> str:
    if not isinstance(dt, datetime):
        return "မသတ်မှတ်ထား"
    return _as_mmt(dt).strftime("%d/%m/%Y %I:%M %p")


def _fmt_price(price: int | None) -> str:
    if price is None or price <= 0:
        return "လူစာရင်းသီးသန့် (ဈေးနှုန်းမပါ)"
    return f"{int(price):,} MMK"


def _clear_other_finance_flows(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Prevent group=1 fund_flow_text_handler from colliding with collection wizards."""
    context.user_data.pop("__plumber_fund_flow_v2", None)
    context.user_data.pop("__plumber_fund_manage_v1", None)


def _parse_deadline_input(raw: str) -> datetime | None:
    """Parse DD/MM/YYYY HH:MM, DD-MM-YYYY HH:MM, YYYY-MM-DD HH:MM, or date-only (23:59 MMT)."""
    text = raw.strip()
    patterns = [
        ("%d/%m/%Y %H:%M", False),
        ("%d-%m-%Y %H:%M", False),
        ("%Y-%m-%d %H:%M", False),
        ("%d/%m/%Y %I:%M %p", False),
        ("%d-%m-%Y %I:%M %p", False),
        ("%d/%m/%Y", True),
        ("%d-%m-%Y", True),
        ("%Y-%m-%d", True),
    ]
    for fmt, date_only in patterns:
        try:
            parsed = datetime.strptime(text, fmt)
            if date_only:
                parsed = parsed.replace(hour=23, minute=59)
            return parsed.replace(tzinfo=MM_TZ).astimezone(timezone.utc)
        except ValueError:
            continue
    return None


async def ensure_collection_indexes() -> None:
    """Create indexes for db.collections and db.collection_channels on startup."""
    db = get_shared_db()
    if db is None:
        return
    try:
        await db.collections.create_index([("col_id", 1)], unique=True)
        await db.collections.create_index([("major", 1), ("created_at", -1)])
        await db.collections.create_index([("status", 1), ("deadline_dt", 1)])
        await db.collection_channels.create_index([("major", 1)], unique=True)
        logger.info("Verified db.collections indexes.")
    except Exception:
        logger.exception("Failed creating db.collections indexes.")


def _parse_optional_int(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    raw = str(value).strip()
    if not raw:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _parse_thread_id(doc: dict | None) -> int | None:
    if not isinstance(doc, dict):
        return None
    for key in ("message_thread_id", "target_thread_id", "topic_id"):
        tid = _parse_optional_int(doc.get(key))
        if tid is not None and tid > 0:
            return tid
    return None


def _target_label(target_type: str | None) -> str:
    return "Group" if str(target_type or "").strip().lower() == "group" else "Channel"


async def get_major_channel_id(major: str) -> int | None:
    """Resolve target Channel ID from DB (/setchannel) first, then .env (<MAJOR>_CHANNEL)."""
    canon = normalize_major(major)
    if not canon:
        return None
    db = get_shared_db()
    if db is not None:
        channels_col = getattr(db, "collection_channels", None)
        doc = await channels_col.find_one({"major": canon}) if channels_col is not None else None
        if doc and doc.get("channel_id"):
            cid = _parse_optional_int(doc.get("channel_id"))
            if cid is not None:
                return cid
    env_val = os.getenv(f"{canon.upper()}_CHANNEL", "").strip()
    if env_val:
        cid = _parse_optional_int(env_val)
        if cid is not None:
            return cid
        logger.warning("Invalid %s_CHANNEL value in .env: %r", canon.upper(), env_val)
    return None


async def resolve_collection_target(major: str) -> dict | None:
    """Resolve where a major's new collection post should be published.

    Priority:
      1. Configured Channel (`db.collection_channels` or `<MAJOR>_CHANNEL`)
      2. Configured Major Group Chat fallback (`db.collection_channels.group_id`,
         `db.group_routes`, `<MAJOR>_MAJOR` in MAJOR_GROUP_IDS, or `<MAJOR>_GROUP_ID`),
         with optional `message_thread_id` for forum topics. Shared CLASS_GROUP_IDS are excluded.
      3. None if neither Channel nor Group is configured.
    """
    canon = normalize_major(major)
    if not canon:
        return None

    db = get_shared_db()
    channel_doc = None
    if db is not None:
        channels_col = getattr(db, "collection_channels", None)
        if channels_col is not None:
            channel_doc = await channels_col.find_one({"major": canon})

    if channel_doc and channel_doc.get("channel_id"):
        cid = _parse_optional_int(channel_doc.get("channel_id"))
        if cid is not None:
            return {
                "chat_id": cid,
                "target_type": "channel",
                "thread_id": None,
                "title": channel_doc.get("channel_title"),
            }

    env_channel = os.getenv(f"{canon.upper()}_CHANNEL", "").strip()
    if env_channel:
        cid = _parse_optional_int(env_channel)
        if cid is not None:
            return {
                "chat_id": cid,
                "target_type": "channel",
                "thread_id": None,
                "title": None,
            }
        logger.warning("Invalid %s_CHANNEL value in .env: %r", canon.upper(), env_channel)

    # 2. Fallback to Major Group Chat when no Channel is configured.
    if channel_doc and channel_doc.get("group_id"):
        gid = _parse_optional_int(channel_doc.get("group_id"))
        if gid is not None and gid not in CLASS_GROUP_IDS:
            return {
                "chat_id": gid,
                "target_type": "group",
                "thread_id": _parse_thread_id(channel_doc),
                "title": channel_doc.get("group_title"),
            }

    route_docs: list[dict] = []
    if db is not None:
        group_routes_col = getattr(db, "group_routes", None)
        if group_routes_col is not None:
            route_docs = await group_routes_col.find({}).to_list(length=None)

    route_by_gid: dict[int, dict] = {}
    for rdoc in route_docs:
        gid = _parse_optional_int(rdoc.get("group_id"))
        if gid is None or gid in CLASS_GROUP_IDS:
            continue
        route_by_gid[gid] = rdoc
        primary = normalize_major(rdoc.get("primary_major"))
        routed = [m for val in (rdoc.get("majors") or []) if (m := normalize_major(val))]
        if primary == canon or (primary is None and routed == [canon]):
            return {
                "chat_id": gid,
                "target_type": "group",
                "thread_id": _parse_thread_id(rdoc),
                "title": rdoc.get("group_title") or rdoc.get("title"),
            }

    for env_gid in MAJOR_GROUP_IDS.get(canon, []):
        gid = _parse_optional_int(env_gid)
        if gid is None or gid in CLASS_GROUP_IDS:
            continue
        rdoc = route_by_gid.get(gid)
        if rdoc:
            primary = normalize_major(rdoc.get("primary_major"))
            routed = [m for val in (rdoc.get("majors") or []) if (m := normalize_major(val))]
            if (primary and primary != canon) or (routed and canon not in routed):
                continue
        return {
            "chat_id": gid,
            "target_type": "group",
            "thread_id": _parse_thread_id(rdoc),
            "title": rdoc.get("group_title") if rdoc else None,
        }

    for env_key in (f"{canon.upper()}_GROUP_ID", f"{canon.upper()}_GROUP"):
        raw_env_gid = os.getenv(env_key, "").strip()
        if raw_env_gid:
            gid = _parse_optional_int(raw_env_gid)
            if gid is not None and gid not in CLASS_GROUP_IDS:
                thread_val = _parse_optional_int(os.getenv(f"{canon.upper()}_THREAD_ID", "").strip())
                return {
                    "chat_id": gid,
                    "target_type": "group",
                    "thread_id": thread_val if thread_val and thread_val > 0 else None,
                    "title": None,
                }
    return None


def _get_collection_target(col: dict) -> tuple[int | None, int | None, str, int | None]:
    """Read stored destination metadata without re-resolving major settings."""
    pub = col.get("published_post") or {}

    raw_chat_id = col.get("target_chat_id")
    if raw_chat_id is None:
        raw_chat_id = pub.get("chat_id")
    if raw_chat_id is None:
        raw_chat_id = col.get("channel_id")

    raw_msg_id = col.get("target_message_id")
    if raw_msg_id is None:
        raw_msg_id = pub.get("msg_id")

    raw_type = col.get("target_type") or pub.get("target_type") or "channel"
    target_type = str(raw_type).strip().lower()
    if target_type not in {"channel", "group"}:
        target_type = "channel"

    raw_thread_id = col.get("target_thread_id")
    if raw_thread_id is None:
        raw_thread_id = pub.get("thread_id")

    chat_id = _parse_optional_int(raw_chat_id)
    msg_id = _parse_optional_int(raw_msg_id)
    thread_id = _parse_optional_int(raw_thread_id)
    if thread_id is not None and thread_id <= 0:
        thread_id = None
    return chat_id, msg_id, target_type, thread_id


async def _persist_migrated_chat_id(db, col_id: str | None, major: str, old_chat_id: int, new_chat_id: int) -> None:
    """Update persisted chat IDs when Telegram reports ChatMigrated."""
    if db is None:
        return
    try:
        if col_id:
            cols = getattr(db, "collections", None)
            if cols is not None:
                await cols.update_one(
                    {"col_id": col_id},
                    {"$set": {
                        "target_chat_id": int(new_chat_id),
                        "published_post.chat_id": int(new_chat_id),
                    }},
                )
        routes = getattr(db, "group_routes", None)
        if routes is not None:
            await routes.update_one(
                {"group_id": int(old_chat_id)},
                {"$set": {"group_id": int(new_chat_id)}},
            )
    except Exception:
        logger.warning("Failed persisting migrated chat ID %s -> %s", old_chat_id, new_chat_id)


async def _get_bot_username(bot) -> str:
    username = getattr(bot, "username", None)
    if username:
        return str(username).lstrip("@")
    me = await bot.get_me()
    return (me.username or "").lstrip("@")


def _build_channel_post_content(col: dict, bot_username: str) -> tuple[str, InlineKeyboardMarkup | None]:
    major_label = str(col.get("major", "all")).upper()
    title = _esc(col.get("title", "Untitled"))
    price = col.get("price")
    deadline_str = _fmt_dt(col.get("deadline_dt"))
    entries = col.get("entries") or []
    is_open = col.get("status") == "open"

    price_line = f"💰 <b>ဈေးနှုန်း:</b> <b>{int(price):,} MMK</b>\n" if price else "📋 <b>အမျိုးအစား:</b> လူစာရင်းကောက်ခံမှု (ဈေးနှုန်းမပါ)\n"

    if is_open:
        text = (
            f"📢 <b>[{major_label}] စာရင်းကောက်ခံမှု</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📌 <b>အကြောင်းအရာ:</b> {title}\n"
            f"{price_line}"
            f"⏰ <b>နောက်ဆုံးအချိန်:</b> <code>{deadline_str}</code> (MMT)\n"
            f"👥 <b>လက်ရှိစာရင်းသွင်းပြီး:</b> <b>{len(entries)}</b> ဦး\n"
            f"🟢 <b>အခြေအနေ:</b> စာရင်းဖွင့်ထားသည်\n\n"
            f"<i>အောက်ပါခလုတ်ကိုနှိပ်၍ Bot DM တွင် စာရင်းသွင်း/ပြန်ဖျက်နိုင်ပါသည်။</i>"
        )
        url = f"https://t.me/{bot_username}?start=col_{col['col_id']}"
        markup = InlineKeyboardMarkup([
            [InlineKeyboardButton("📝 စာရင်းသွင်းမယ် / ပြန်ဖျက်မယ်", url=url)]
        ])
    else:
        text = (
            f"🔒 <b>[{major_label}] စာရင်းပိတ်ပါပြီ</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📌 <b>အကြောင်းအရာ:</b> {title}\n"
            f"{price_line}"
            f"⏰ <b>သတ်မှတ်ချိန်:</b> <code>{deadline_str}</code> (MMT)\n"
            f"👥 <b>စုစုပေါင်းစာရင်းသွင်းသူ:</b> <b>{len(entries)}</b> ဦး\n"
            f"🔴 <b>အခြေအနေ:</b> စာရင်းပိတ်သိမ်းပြီးပါပြီ"
        )
        markup = None

    return text, markup


async def sync_channel_post(bot, col: dict) -> bool:
    """Edit the persisted collection post (Channel or Group Chat) in place."""
    chat_id, msg_id, target_type, _thread_id = _get_collection_target(col)
    if not chat_id or not msg_id:
        return False
    col_id = col.get("col_id")
    major = str(col.get("major") or "")
    try:
        bot_username = await _get_bot_username(bot)
        text, markup = _build_channel_post_content(col, bot_username)
        try:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=msg_id,
                text=text,
                reply_markup=markup,
                parse_mode=ParseMode.HTML,
            )
            return True
        except ChatMigrated as mig:
            new_cid = int(mig.new_chat_id)
            await _persist_migrated_chat_id(get_shared_db(), col_id, major, chat_id, new_cid)
            col["target_chat_id"] = new_cid
            if isinstance(col.get("published_post"), dict):
                col["published_post"]["chat_id"] = new_cid
            await bot.edit_message_text(
                chat_id=new_cid,
                message_id=msg_id,
                text=text,
                reply_markup=markup,
                parse_mode=ParseMode.HTML,
            )
            return True
    except (BadRequest, Forbidden, TelegramError) as exc:
        if "message is not modified" in str(exc).lower():
            return True
        logger.warning(
            "Could not sync %s post for collection %s (chat=%s, msg=%s): %s",
            target_type, col_id, chat_id, msg_id, exc,
        )
        return False


async def _auto_close_if_expired(db, bot, col: dict) -> dict:
    """Close an open collection immediately if its deadline has passed."""
    if col.get("status") != "open":
        return col
    deadline_dt = col.get("deadline_dt")
    if not isinstance(deadline_dt, datetime):
        return col
    now_utc = datetime.now(timezone.utc)
    if now_utc < _as_utc(deadline_dt):
        return col

    res = await db.collections.update_one(
        {"col_id": col["col_id"], "status": "open"},
        {"$set": {"status": "closed", "closed_at": now_utc, "auto_closed": True}},
    )
    if res.modified_count == 1:
        col["status"] = "closed"
        col["closed_at"] = now_utc
        col["auto_closed"] = True
        await sync_channel_post(bot, col)
    return col


# ================= ⏰ BACKGROUND AUTO-CLOSE JOB =================
async def collections_autoclose_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Runs periodically to auto-close expired collections (survives PM2 restarts)."""
    db = get_shared_db()
    if db is None:
        return
    now_utc = datetime.now(timezone.utc)
    try:
        expired = await db.collections.find(
            {"status": "open", "deadline_dt": {"$lte": now_utc}}
        ).to_list(length=50)
        for col in expired:
            res = await db.collections.update_one(
                {"col_id": col["col_id"], "status": "open"},
                {"$set": {"status": "closed", "closed_at": now_utc, "auto_closed": True}},
            )
            if res.modified_count == 1:
                col["status"] = "closed"
                await sync_channel_post(context.bot, col)
                logger.info("Auto-closed expired collection %s (%s)", col["col_id"], col.get("title"))
    except Exception:
        logger.exception("Error in collections_autoclose_job")


# ================= ⚙️ /setchannel COMMAND =================
async def setchannel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Bind a Telegram Channel ID for /collect posts.
    Usage:
      /setchannel <channel_id>           (EC/Admin for active major)
      /setchannel <major> <channel_id>   (Super Admin)
    """
    user_id = update.effective_user.id
    args = context.args or []

    if len(args) == 2 and is_super_admin(user_id):
        major = normalize_major(args[0])
        raw_cid = args[1].strip()
    elif len(args) == 1:
        major = normalize_major(await get_user_major(user_id))
        raw_cid = args[0].strip()
    else:
        return await update.message.reply_text(
            "⚠️ <b>အသုံးပြုနည်း:</b>\n"
            "• <code>/setchannel -100xxxxxxxxxx</code> (မိမိ Major အတွက်)\n"
            "• <code>/setchannel ceit -100xxxxxxxxxx</code> (Super Admin)\n\n"
            "<i>Bot ကို အဆိုပါ Channel ထဲတွင် Admin (Post/Edit Messages) ပေးထားရန် လိုအပ်ပါသည်။</i>",
            parse_mode=ParseMode.HTML,
        )

    if not major or not await is_major_authorized(user_id, major):
        return await update.message.reply_text("⛔ သက်ဆိုင်ရာ Major EC သို့မဟုတ် Super Admin များသာ သတ်မှတ်နိုင်ပါသည်။")

    if not re.fullmatch(r"-100\d+", raw_cid):
        return await update.message.reply_text("❌ Channel ID သည် <code>-100...</code> ဖြင့်စသော ဂဏန်းဖြစ်ရပါမည်။", parse_mode=ParseMode.HTML)

    channel_id = int(raw_cid)
    try:
        chat = await context.bot.get_chat(channel_id)
        title = chat.title or str(channel_id)
    except TelegramError as exc:
        return await update.message.reply_text(
            f"❌ Channel (<code>{channel_id}</code>) ကို Bot မှ ဝင်ရောက်၍ မရပါ။\n"
            f"Bot ကို Channel Admin အဖြစ် အရင်ထည့်ပေးပါ။\n<code>{_esc(exc)}</code>",
            parse_mode=ParseMode.HTML,
        )

    db = get_shared_db()
    if db is None:
        return await update.message.reply_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
    await db.collection_channels.update_one(
        {"major": major},
        {"$set": {
            "major": major,
            "channel_id": channel_id,
            "channel_title": title,
            "updated_by": user_id,
            "updated_at": datetime.now(timezone.utc),
        }},
        upsert=True,
    )
    await update.message.reply_text(
        f"✅ <b>[{major.upper()}]</b> အတွက် Collection Channel ကို သတ်မှတ်ပြီးပါပြီ။\n"
        f"📢 Channel: <b>{_esc(title)}</b> (<code>{channel_id}</code>)",
        parse_mode=ParseMode.HTML,
    )


# ================= 🆕 /collect CREATION WIZARD =================
def _wizard_cancel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="colw:cancel")]])


def _wizard_price_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("⏭️ Skip (ဈေးနှုန်းမပါ / လူစာရင်းသီးသန့်)", callback_data="colw:skip_price")],
        [InlineKeyboardButton("❌ Cancel", callback_data="colw:cancel")],
    ])


def _wizard_deadline_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("⏰ မနက်ဖြန် ည ၁၀:၀၀", callback_data="colw:dl:tmr"),
            InlineKeyboardButton("📅 +၃ ရက် ည ၁၀:၀၀", callback_data="colw:dl:3d"),
        ],
        [InlineKeyboardButton("📅 +၇ ရက် ည ၁၀:၀၀", callback_data="colw:dl:7d")],
        [InlineKeyboardButton("❌ Cancel", callback_data="colw:cancel")],
    ])


def _wizard_confirm_kb(target_type: str = "channel") -> InlineKeyboardMarkup:
    btn_label = "✅ Group မှာ တင်မယ်" if target_type == "group" else "✅ Channel မှာ တင်မယ်"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(btn_label, callback_data="colw:confirm")],
        [InlineKeyboardButton("❌ Cancel", callback_data="colw:cancel")],
    ])


async def collect_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_id = update.effective_user.id
    if update.effective_chat.type != "private":
        await update.message.reply_text("⚠️ <code>/collect</code> ကို Bot Private Chat (DM) မှာ အသုံးပြုပေးပါ။", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    major = normalize_major(await get_user_major(user_id))
    if not major or not await is_major_authorized(user_id, major):
        await update.message.reply_text("⛔ သက်ဆိုင်ရာ Major EC သို့မဟုတ် Super Admin များသာ <code>/collect</code> သုံးနိုင်ပါသည်။", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    target = await resolve_collection_target(major)
    if not target:
        await update.message.reply_text(
            f"⚠️ <b>[{major.upper()}]</b> အတွက် Channel ID သို့မဟုတ် Major Group Chat ID မသတ်မှတ်ရသေးပါ။\n\n"
            f"• Channel ထည့်ရန်: Bot ကို Channel Admin ပေးပြီး <code>/setchannel -100xxxxxxxxxx</code> (သို့မဟုတ် <code>.env</code> ထဲတွင် <code>{major.upper()}_CHANNEL=-100...</code>)\n"
            f"• Group Chat fallback သုံးရန်: Super Admin မှ <code>/setgroupmajor {major} &lt;group_id&gt;</code> (သို့မဟုတ် <code>.env</code> ထဲတွင် <code>{major.upper()}_MAJOR=-100...</code>) သတ်မှတ်ပါ။",
            parse_mode=ParseMode.HTML,
        )
        return ConversationHandler.END

    _clear_other_finance_flows(context)
    context.user_data[_WIZARD_KEY] = {
        "major": major,
        "channel_id": target["chat_id"] if target["target_type"] == "channel" else None,
        "target_chat_id": target["chat_id"],
        "target_type": target["target_type"],
        "target_thread_id": target.get("thread_id"),
        "target_title": target.get("title"),
        "created_by": user_id,
    }

    target_note = (
        f"📢 Target: <b>Channel</b> (<code>{target['chat_id']}</code>)"
        if target["target_type"] == "channel"
        else f"👥 Target: <b>Group Chat</b> (<code>{target['chat_id']}</code>)"
    )
    if target.get("thread_id"):
        target_note += f" · Topic <code>{target['thread_id']}</code>"

    await update.message.reply_text(
        f"🆕 <b>[{major.upper()}] စာရင်းကောက်ခံမှု အသစ်ဖန်တီးခြင်း (1/4)</b>\n"
        f"{target_note}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"📌 <b>အကြောင်းအရာ (Title)</b> ကို ရိုက်ထည့်ပေးပါ။\n"
        f"<i>ဥပမာ — Data Structures စာအုပ်မှာရန် (သို့) Field Trip လိုက်မည့်သူစာရင်း</i>",
        reply_markup=_wizard_cancel_kb(),
        parse_mode=ParseMode.HTML,
    )
    return COL_TITLE


async def collect_receive_title(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    title = (update.message.text or "").strip()
    if not 2 <= len(title) <= 150:
        await update.message.reply_text(
            "❌ အကြောင်းအရာကို စာလုံး ၂ လုံးမှ ၁၅၀ အတွင်း ရိုက်ထည့်ပါ။",
            reply_markup=_wizard_cancel_kb(),
        )
        return COL_TITLE

    draft = context.user_data.setdefault(_WIZARD_KEY, {})
    draft["title"] = title
    await update.message.reply_text(
        f"✅ အကြောင်းအရာ: <b>{_esc(title)}</b>\n\n"
        f"💰 <b>ဈေးနှုန်း (Price - MMK) (2/4)</b>\n"
        f"တစ်ဦးချင်းပေးရမည့် ပမာဏကို ဂဏန်းသီးသန့် ရိုက်ထည့်ပါ (ဥပမာ <code>5000</code>)။\n\n"
        f"<i>ဈေးနှုန်းမပါသော လူစာရင်းကောက်ခြင်း (သို့) ဈေးနှုန်းမသေချာသေးပါက အောက်က Skip ခလုတ်ကို နှိပ်ပါ။</i>",
        reply_markup=_wizard_price_kb(),
        parse_mode=ParseMode.HTML,
    )
    return COL_PRICE


async def collect_receive_price(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    raw = (update.message.text or "").strip().replace(",", "")
    if not raw.isdigit() or not (1 <= int(raw) <= 100_000_000):
        await update.message.reply_text(
            "❌ ဈေးနှုန်းကို အပေါင်းဂဏန်းဖြင့် ရိုက်ထည့်ပါ (သို့မဟုတ် Skip ခလုတ်နှိပ်ပါ)။",
            reply_markup=_wizard_price_kb(),
        )
        return COL_PRICE

    draft = context.user_data.setdefault(_WIZARD_KEY, {})
    draft["price"] = int(raw)
    return await _prompt_deadline(update.message, draft, edit=False)


async def collect_skip_price(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    draft = context.user_data.setdefault(_WIZARD_KEY, {})
    draft["price"] = None
    return await _prompt_deadline(query, draft, edit=True)


async def _prompt_deadline(target, draft: dict, *, edit: bool) -> int:
    price_label = _fmt_price(draft.get("price"))
    text = (
        f"✅ ဈေးနှုန်း: <b>{price_label}</b>\n\n"
        f"⏰ <b>Deadline ရက်စွဲနှင့် အချိန် (3/4)</b>\n"
        f"အောက်က အမြန်ခလုတ်ကို ရွေးပါ (သို့မဟုတ်) ကိုယ်တိုင်ရိုက်ထည့်ပါ—\n"
        f"• <code>DD/MM/YYYY HH:MM</code> (ဥပမာ <code>10/12/2026 22:00</code>)\n"
        f"• <code>DD/MM/YYYY</code> (အချိန်မထည့်ပါက ည ၁၁:၅၉ အလိုအလျောက်ယူမည်)"
    )
    if edit:
        await target.edit_message_text(text, reply_markup=_wizard_deadline_kb(), parse_mode=ParseMode.HTML)
    else:
        await target.reply_text(text, reply_markup=_wizard_deadline_kb(), parse_mode=ParseMode.HTML)
    return COL_DEADLINE


async def collect_deadline_preset(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    code = query.data.split(":")[-1]
    days = {"tmr": 1, "3d": 3, "7d": 7}.get(code, 1)
    now_mmt = datetime.now(MM_TZ)
    target_mmt = (now_mmt + timedelta(days=days)).replace(hour=22, minute=0, second=0, microsecond=0)
    draft = context.user_data.setdefault(_WIZARD_KEY, {})
    draft["deadline_dt"] = target_mmt.astimezone(timezone.utc)
    return await _show_collect_preview(query, draft, edit=True)


async def collect_receive_deadline(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    dt_utc = _parse_deadline_input(update.message.text or "")
    if dt_utc is None:
        await update.message.reply_text(
            "❌ ရက်စွဲပုံစံ မှားနေပါသည်။\nဥပမာ: <code>10/12/2026 22:00</code> သို့မဟုတ် <code>10/12/2026</code>",
            reply_markup=_wizard_deadline_kb(),
            parse_mode=ParseMode.HTML,
        )
        return COL_DEADLINE

    if dt_utc <= datetime.now(timezone.utc) + timedelta(minutes=1):
        await update.message.reply_text(
            "❌ Deadline သည် အနာဂတ်အချိန် ဖြစ်ရပါမည်။ ပြန်ရိုက်ထည့်ပါ။",
            reply_markup=_wizard_deadline_kb(),
        )
        return COL_DEADLINE

    draft = context.user_data.setdefault(_WIZARD_KEY, {})
    draft["deadline_dt"] = dt_utc
    return await _show_collect_preview(update.message, draft, edit=False)


async def _show_collect_preview(target, draft: dict, *, edit: bool) -> int:
    major = str(draft.get("major", "")).upper()
    target_type = str(draft.get("target_type") or ("channel" if draft.get("channel_id") else "group")).lower()
    target_chat_id = draft.get("target_chat_id") if draft.get("target_chat_id") is not None else draft.get("channel_id")
    target_thread_id = draft.get("target_thread_id")
    target_title = draft.get("target_title")
    title_suffix = f" ({_esc(target_title)})" if target_title else ""

    if target_type == "group":
        target_line = f"👥 <b>Target: Group Chat</b>{title_suffix} (<code>{target_chat_id}</code>)"
        if target_thread_id:
            target_line += f" · Topic <code>{target_thread_id}</code>"
        preview_title = "Group Post Preview (4/4)"
        footer_note = "<i>Channel မသတ်မှတ်ထားသဖြင့် Major Group Chat ထဲသို့ Post တင်ပေးပါမည်။</i>"
    else:
        target_line = f"📢 <b>Target: Channel</b>{title_suffix} (<code>{target_chat_id}</code>)"
        preview_title = "Channel Post Preview (4/4)"
        footer_note = "<i>အတည်ပြုပြီးတာနဲ့ Channel ထဲကို Post တင်ပေးပါမယ် (Discussion Group ထဲ အလိုအလျောက် Forward ရောက်ပါမယ်)။</i>"

    text = (
        f"👁️ <b>{preview_title}</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🏛 <b>Major:</b> {major}\n"
        f"{target_line}\n"
        f"📌 <b>အကြောင်းအရာ:</b> {_esc(draft.get('title'))}\n"
        f"💰 <b>ဈေးနှုန်း:</b> {_fmt_price(draft.get('price'))}\n"
        f"⏰ <b>Deadline:</b> <code>{_fmt_dt(draft.get('deadline_dt'))}</code> (MMT)\n\n"
        f"{footer_note}"
    )
    kb = _wizard_confirm_kb(target_type)
    if edit:
        await target.edit_message_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    else:
        await target.reply_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    return COL_CONFIRM


async def collect_confirm_publish(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if query is None:
        return ConversationHandler.END
    try:
        await query.answer()
    except TelegramError:
        pass
    draft = context.user_data.get(_WIZARD_KEY)
    if not draft or not draft.get("title") or not draft.get("deadline_dt"):
        context.user_data.pop(_WIZARD_KEY, None)
        await query.edit_message_text("⚠️ Draft အချက်အလက် ပျောက်နေပါသည်။ <code>/collect</code> ဖြင့် ပြန်စပါ။", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    user_id = update.effective_user.id
    major = draft["major"]
    if not await is_major_authorized(user_id, major):
        context.user_data.pop(_WIZARD_KEY, None)
        await query.edit_message_text("⛔ Permission မရှိတော့ပါ။")
        return ConversationHandler.END

    raw_chat_id = draft.get("target_chat_id") if draft.get("target_chat_id") is not None else draft.get("channel_id")
    target_chat_id = _parse_optional_int(raw_chat_id)
    target_type = str(draft.get("target_type") or "channel").lower()
    if target_type not in {"channel", "group"}:
        target_type = "channel"
    target_thread_id = _parse_optional_int(draft.get("target_thread_id"))
    if target_thread_id is not None and target_thread_id <= 0:
        target_thread_id = None

    if target_chat_id is None:
        context.user_data.pop(_WIZARD_KEY, None)
        await query.edit_message_text("⚠️ Target Chat ID မတွေ့ပါ။ <code>/collect</code> ဖြင့် ပြန်စပါ။", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    db = get_shared_db()
    if db is None:
        context.user_data.pop(_WIZARD_KEY, None)
        await query.edit_message_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
        return ConversationHandler.END

    col_id = secrets.token_hex(4)
    now_utc = datetime.now(timezone.utc)
    col_doc = {
        "col_id": col_id,
        "major": major,
        "title": draft["title"],
        "price": draft.get("price"),
        "deadline_dt": draft["deadline_dt"],
        "status": "open",
        "created_by": user_id,
        "created_at": now_utc,
        "target_chat_id": target_chat_id,
        "target_message_id": None,
        "target_type": target_type,
        "target_thread_id": target_thread_id,
        "published_post": None,
        "last_reminded_at": None,
        "entries": [],
    }

    actual_chat_id = target_chat_id
    try:
        bot_username = await _get_bot_username(context.bot)
        post_text, post_markup = _build_channel_post_content(col_doc, bot_username)
        send_kwargs = {
            "chat_id": actual_chat_id,
            "text": post_text,
            "reply_markup": post_markup,
            "parse_mode": ParseMode.HTML,
        }
        if target_thread_id is not None:
            send_kwargs["message_thread_id"] = target_thread_id
        try:
            sent = await context.bot.send_message(**send_kwargs)
        except ChatMigrated as mig:
            actual_chat_id = int(mig.new_chat_id)
            send_kwargs["chat_id"] = actual_chat_id
            await _persist_migrated_chat_id(db, None, major, target_chat_id, actual_chat_id)
            sent = await context.bot.send_message(**send_kwargs)
    except (BadRequest, Forbidden, TelegramError) as exc:
        logger.exception("Failed posting collection to %s %s", target_type, target_chat_id)
        perm_hint = (
            "Bot ကို Channel Admin ပေးထားကြောင်း စစ်ဆေးပါ။"
            if target_type == "channel"
            else "Bot သည် အဆိုပါ Major Group ထဲတွင် စာပို့ခွင့် (Send Messages permission) ရှိကြောင်း စစ်ဆေးပါ။"
        )
        await query.edit_message_text(
            f"❌ {_target_label(target_type)} ထဲသို့ Post တင်၍ မရပါ။ {perm_hint}\n"
            f"<code>{_esc(exc)}</code>",
            parse_mode=ParseMode.HTML,
        )
        context.user_data.pop(_WIZARD_KEY, None)
        return ConversationHandler.END

    pin_warning = ""
    if target_type == "group":
        pin_fn = getattr(context.bot, "pin_chat_message", None)
        if callable(pin_fn):
            try:
                await pin_fn(
                    chat_id=actual_chat_id,
                    message_id=sent.message_id,
                    disable_notification=True,
                )
            except (BadRequest, Forbidden, TelegramError) as exc:
                logger.warning(
                    "Could not pin collection %s in group %s (published successfully): %s",
                    col_id, actual_chat_id, exc,
                )
                pin_warning = "\n⚠️ <i>Group ထဲတွင် Pin permission မရှိသဖြင့် Auto-Pin မလုပ်နိုင်ပါ (Post ကို အောင်မြင်စွာ တင်ပြီးပါပြီ)။</i>"

    col_doc["target_chat_id"] = actual_chat_id
    col_doc["target_message_id"] = sent.message_id
    col_doc["target_type"] = target_type
    col_doc["target_thread_id"] = target_thread_id
    col_doc["published_post"] = {
        "chat_id": actual_chat_id,
        "msg_id": sent.message_id,
        "target_type": target_type,
        "thread_id": target_thread_id,
    }
    await db.collections.insert_one(col_doc)
    try:
        audit_details = {
            "price": col_doc["price"],
            "target_chat_id": actual_chat_id,
            "target_type": target_type,
            "target_thread_id": target_thread_id,
        }
        if target_type == "channel":
            audit_details["channel_id"] = actual_chat_id
        await log_audit(
            db, major=major, actor_id=user_id, action="collection_created",
            entity_type="collection", entity_id=col_id, target_name=col_doc["title"],
            details=audit_details,
        )
    except Exception:
        logger.exception("Audit log failed for collection_created")

    context.user_data.pop(_WIZARD_KEY, None)
    dest_name = _target_label(target_type)
    await query.edit_message_text(
        f"✅ <b>[{major.upper()}] {dest_name} မှာ Post တင်ပြီးပါပြီ!</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"📌 {_esc(col_doc['title'])}\n"
        f"💰 {_fmt_price(col_doc['price'])}\n"
        f"⏰ Deadline: <code>{_fmt_dt(col_doc['deadline_dt'])}</code> (MMT){pin_warning}\n\n"
        f"စာရင်းစစ်ရန် / ပြင်ရန် / Remind လုပ်ရန် <code>/collection</code> ကို သုံးနိုင်ပါသည်။",
        parse_mode=ParseMode.HTML,
    )
    return ConversationHandler.END


async def collect_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.pop(_WIZARD_KEY, None)
    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.edit_message_text("🚫 စာရင်းကောက်ခံမှု ဖန်တီးခြင်းကို ပယ်ဖျက်လိုက်ပါပြီ။")
    elif update.message:
        await update.message.reply_text("🚫 စာရင်းကောက်ခံမှု ဖန်တီးခြင်းကို ပယ်ဖျက်လိုက်ပါပြီ။")
    return ConversationHandler.END


# ================= 🧑‍🎓 STUDENT DEEP-LINK OPT-IN / OPT-OUT =================
async def collect_deeplink_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle /start col_<col_id> from Channel/Discussion Group URL button."""
    if not update.message or not update.effective_user:
        return

    args = context.args or []
    payload = args[0].strip() if args else ""
    if not payload.startswith("col_"):
        return

    col_id = payload[4:].strip()
    user_id = update.effective_user.id
    db = get_shared_db()
    if db is None:
        return await update.message.reply_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")

    col = await db.collections.find_one({"col_id": col_id})
    if not col:
        return await update.message.reply_text("⚠️ ဤစာရင်းကောက်ခံမှုကို ရှာမတွေ့တော့ပါ။")

    col = await _auto_close_if_expired(db, context.bot, col)

    # 1. Check student registration
    student, student_major = await find_student_record_by_user_id(user_id)
    if not student:
        return await update.message.reply_text(
            "⚠️ <b>သင့်အကောင့်ကို ကျောင်းသားစာရင်း မသွင်းရသေးပါ။</b>\n\n"
            "အရင်ဆုံး <code>/register</code> ဖြင့် စာရင်းသွင်းပြီးမှ Channel ထဲက ခလုတ်ကို ပြန်နှိပ်ပေးပါ။",
            parse_mode=ParseMode.HTML,
        )

    # 2. Check Major scope
    col_major = col.get("major", "all")
    if col_major != "all" and student_major != col_major:
        return await update.message.reply_text(
            f"⛔ ဤစာရင်းကောက်ခံမှုသည် <b>[{col_major.upper()}]</b> မေဂျာအတွက်သာ ဖြစ်ပါသည်။\n"
            f"သင့်မေဂျာ: <b>{(student_major or 'Unknown').upper()}</b>",
            parse_mode=ParseMode.HTML,
        )

    entries = col.get("entries") or []
    existing = next((e for e in entries if e.get("user_id") == user_id), None)

    short_roll = get_short_roll(student)
    stu_name = _esc(student.get("name", "Unknown"))
    title = _esc(col.get("title", "Untitled"))
    price_str = _fmt_price(col.get("price"))
    deadline_str = _fmt_dt(col.get("deadline_dt"))

    if col.get("status") != "open":
        status_note = "✅ သင်စာရင်းသွင်းထားပြီး ဖြစ်ပါသည်။" if existing else "❌ သင်စာရင်းမသွင်းရသေးပါ။"
        if existing and col.get("price"):
            paid_note = "💰 ငွေပေးပြီး" if existing.get("paid") else "⏳ ငွေမပေးရသေး"
            status_note += f" ({paid_note})"
        return await update.message.reply_text(
            f"🔒 <b>စာရင်းပိတ်သိမ်းပြီးပါပြီ</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📌 {title}\n"
            f"💰 {price_str}\n\n"
            f"{status_note}",
            parse_mode=ParseMode.HTML,
        )

    # Already registered
    if existing:
        if existing.get("paid"):
            return await update.message.reply_text(
                f"✅ <b>စာရင်းသွင်းပြီး · 💰 ငွေပေးပြီး</b>\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"📌 {title}\n"
                f"👤 {short_roll} — {stu_name}\n"
                f"💰 {price_str}\n\n"
                f"<i>EC မှ ငွေပေးပြီးကြောင်း မှတ်သားထားပြီးဖြစ်၍ ကိုယ်တိုင်ပြန်ဖျက်ခွင့် ပိတ်ထားပါသည်။ ပြင်ဆင်လိုပါက EC ကို ဆက်သွယ်ပါ။</i>",
                parse_mode=ParseMode.HTML,
            )

        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ စာရင်းပြန်ဖျက်မယ် (Cancel Order)", callback_data=f"colu:leave:{col_id}")],
            [InlineKeyboardButton("🔙 ပိတ်မည်", callback_data="colu:close")],
        ])
        return await update.message.reply_text(
            f"✅ <b>သင်သည် ဤစာရင်းတွင် ပါဝင်ပြီးသား ဖြစ်ပါသည်</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📌 {title}\n"
            f"👤 {short_roll} — {stu_name}\n"
            f"💰 {price_str}\n"
            f"⏰ Deadline: <code>{deadline_str}</code> (MMT)\n\n"
            f"<i>မယူတော့ပါက Deadline မကျော်ခင် အောက်ကခလုတ်ဖြင့် ပြန်ဖျက်နိုင်ပါသည်။</i>",
            reply_markup=kb,
            parse_mode=ParseMode.HTML,
        )

    # Not yet registered
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ စာရင်းသွင်းမယ် (Confirm)", callback_data=f"colu:join:{col_id}")],
        [InlineKeyboardButton("❌ မလုပ်တော့ပါ", callback_data="colu:close")],
    ])
    await update.message.reply_text(
        f"📝 <b>စာရင်းသွင်းရန် အတည်ပြုပါ</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"📌 <b>အကြောင်းအရာ:</b> {title}\n"
        f"💰 <b>ဈေးနှုန်း:</b> {price_str}\n"
        f"⏰ <b>Deadline:</b> <code>{deadline_str}</code> (MMT)\n\n"
        f"👤 <b>သင့်အချက်အလက်:</b> Roll <code>{short_roll}</code> — {stu_name}\n\n"
        f"စာရင်းသွင်းရန် အောက်ကခလုတ်ကို နှိပ်ပါ။",
        reply_markup=kb,
        parse_mode=ParseMode.HTML,
    )


async def collection_user_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query or not query.data:
        return
    await query.answer()

    parts = query.data.split(":")
    action = parts[1] if len(parts) >= 2 else ""

    if action == "close":
        return await query.edit_message_text("✅ ပိတ်လိုက်ပါပြီ။")

    if len(parts) != 3 or action not in {"join", "leave"}:
        return await query.edit_message_text("⚠️ Action မမှန်ကန်ပါ။")

    col_id = parts[2]
    user_id = query.from_user.id
    db = get_shared_db()
    if db is None:
        return await query.edit_message_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")

    col = await db.collections.find_one({"col_id": col_id})
    if not col:
        return await query.edit_message_text("⚠️ ဤစာရင်းကောက်ခံမှုကို ရှာမတွေ့တော့ပါ။")

    col = await _auto_close_if_expired(db, context.bot, col)
    if col.get("status") != "open":
        return await query.edit_message_text("🔒 ဤစာရင်းကောက်ခံမှုသည် ပိတ်သိမ်းပြီးဖြစ်ပါသည်။")

    now_utc = datetime.now(timezone.utc)

    if action == "join":
        student, student_major = await find_student_record_by_user_id(user_id)
        if not student:
            return await query.edit_message_text(
                "⚠️ <code>/register</code> ဖြင့် အရင်စာရင်းသွင်းပြီးမှ ပြန်လုပ်ဆောင်ပါ။",
                parse_mode=ParseMode.HTML,
            )
        col_major = col.get("major", "all")
        if col_major != "all" and student_major != col_major:
            return await query.edit_message_text(
                f"⛔ ဤစာရင်းသည် <b>[{col_major.upper()}]</b> မေဂျာအတွက်သာ ဖြစ်ပါသည်။",
                parse_mode=ParseMode.HTML,
            )

        entry = {
            "user_id": user_id,
            "roll_no": student.get("roll_no", ""),
            "roll_number": extract_roll_number(student),
            "short_roll": get_short_roll(student),
            "name": student.get("name", "Unknown"),
            "tg_username": query.from_user.username or student.get("tg_username"),
            "paid": False,
            "paid_by": None,
            "paid_by_name": None,
            "paid_at": None,
            "joined_at": now_utc,
        }

        res = await db.collections.update_one(
            {
                "col_id": col_id,
                "status": "open",
                "deadline_dt": {"$gt": now_utc},
                "entries.user_id": {"$ne": user_id},
            },
            {"$push": {"entries": entry}},
        )
        if res.modified_count != 1:
            return await query.edit_message_text(
                "ℹ️ စာရင်းသွင်းပြီးသားဖြစ်နေသည် (သို့မဟုတ်) စာရင်းပိတ်သွားပါပြီ။"
            )

        updated = await db.collections.find_one({"col_id": col_id})
        if updated:
            await sync_channel_post(context.bot, updated)

        await query.edit_message_text(
            f"✅ <b>စာရင်းသွင်းပြီးပါပြီ!</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📌 {_esc(col.get('title'))}\n"
            f"👤 Roll <code>{_esc(entry['short_roll'])}</code> — {_esc(entry['name'])}\n"
            f"💰 {_fmt_price(col.get('price'))}\n\n"
            f"<i>ပြန်ဖျက်လိုပါက Deadline မကျော်ခင် Channel ခလုတ်ကို ပြန်နှိပ်၍ ဖျက်နိုင်ပါသည်။</i>",
            parse_mode=ParseMode.HTML,
        )
        return

    if action == "leave":
        res = await db.collections.update_one(
            {
                "col_id": col_id,
                "status": "open",
                "deadline_dt": {"$gt": now_utc},
                "entries": {"$elemMatch": {"user_id": user_id, "paid": {"$ne": True}}},
            },
            {"$pull": {"entries": {"user_id": user_id, "paid": {"$ne": True}}}},
        )
        if res.modified_count != 1:
            return await query.edit_message_text(
                "⚠️ ပြန်ဖျက်၍ မရပါ။ (ငွေပေးပြီးသားဖြစ်၍ Lock ချထားခြင်း သို့မဟုတ် စာရင်းပိတ်သွားခြင်း ဖြစ်နိုင်ပါသည်)"
            )

        updated = await db.collections.find_one({"col_id": col_id})
        if updated:
            await sync_channel_post(context.bot, updated)

        await query.edit_message_text(
            f"🗑️ <b>စာရင်းပြန်ဖျက်ပြီးပါပြီ။</b>\n📌 {_esc(col.get('title'))}",
            parse_mode=ParseMode.HTML,
        )


# ================= 📋 /collection MANAGEMENT DASHBOARD =================
async def collection_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    major = normalize_major(await get_user_major(user_id))
    if not major or not await is_major_authorized(user_id, major):
        return await update.message.reply_text("⛔ သက်ဆိုင်ရာ Major EC သို့မဟုတ် Super Admin များသာ <code>/collection</code> သုံးနိုင်ပါသည်။", parse_mode=ParseMode.HTML)

    _clear_other_finance_flows(context)
    await _render_collection_list(update.message, context, major, page=0, edit=False)


async def _render_collection_list(target, context: ContextTypes.DEFAULT_TYPE, major: str, page: int, *, edit: bool):
    db = get_shared_db()
    if db is None:
        text = "❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။"
        return await (target.edit_message_text(text) if edit else target.reply_text(text))

    cols = await db.collections.find({"major": major}).sort("created_at", -1).to_list(length=100)
    # Refresh any expired open items on view
    refreshed = []
    for c in cols:
        refreshed.append(await _auto_close_if_expired(db, context.bot, c))

    if not refreshed:
        text = f"📭 <b>[{major.upper()}]</b> တွင် စာရင်းကောက်ခံမှု မရှိသေးပါ။\nအသစ်ဖန်တီးရန် <code>/collect</code> ကို သုံးပါ။"
        return await (
            target.edit_message_text(text, parse_mode=ParseMode.HTML)
            if edit
            else target.reply_text(text, parse_mode=ParseMode.HTML)
        )

    total_pages = max(1, (len(refreshed) + PAGE_SIZE_LIST - 1) // PAGE_SIZE_LIST)
    page = max(0, min(page, total_pages - 1))
    page_items = refreshed[page * PAGE_SIZE_LIST : (page + 1) * PAGE_SIZE_LIST]

    rows = []
    for c in page_items:
        icon = "🟢" if c.get("status") == "open" else "🔒"
        title = str(c.get("title", "Untitled"))
        if len(title) > 26:
            title = title[:23] + "..."
        cnt = len(c.get("entries") or [])
        rows.append([
            InlineKeyboardButton(f"{icon} {title} ({cnt} ဦး)", callback_data=f"colm:view:{c['col_id']}")
        ])

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"colm:list:{page - 1}"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton("Next ➡️", callback_data=f"colm:list:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton("❌ ပိတ်မည်", callback_data="colm:closemenu")])

    text = (
        f"📋 <b>[{major.upper()}] Collections Dashboard</b>\n"
        f"စာမျက်နှာ {page + 1}/{total_pages} · စုစုပေါင်း {len(refreshed)} ခု\n\n"
        f"စီမံလိုသော Post ကို ရွေးချယ်ပါ—"
    )
    markup = InlineKeyboardMarkup(rows)
    if edit:
        await target.edit_message_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
    else:
        await target.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)


async def _render_collection_detail(target, context: ContextTypes.DEFAULT_TYPE, col: dict, *, edit: bool, notice: str | None = None):
    col_id = col["col_id"]
    major = str(col.get("major", "")).upper()
    title = _esc(col.get("title", "Untitled"))
    price = col.get("price")
    is_open = col.get("status") == "open"
    entries = col.get("entries") or []
    total_cnt = len(entries)

    target_chat_id, _, target_type, _ = _get_collection_target(col)
    dest_str = f"{_target_label(target_type)} (<code>{target_chat_id}</code>)" if target_chat_id else _target_label(target_type)
    status_badge = "🟢 ဖွင့်ထားသည် (Open)" if is_open else "🔒 ပိတ်ထားသည် (Closed)"
    lines = []
    if notice:
        lines.extend([f"ℹ️ <i>{_esc(notice)}</i>", ""])

    lines.extend([
        f"📋 <b>[{major}] Collection Dashboard</b>",
        "━━━━━━━━━━━━━━━━━━",
        f"📌 <b>အကြောင်းအရာ:</b> {title}",
        f"📍 <b>Target:</b> {dest_str}",
        f"💰 <b>ဈေးနှုန်း:</b> {_fmt_price(price)}",
        f"⏰ <b>Deadline:</b> <code>{_fmt_dt(col.get('deadline_dt'))}</code> (MMT)",
        f"📊 <b>အခြေအနေ:</b> {status_badge}",
        f"👥 <b>စာရင်းပေးသူ:</b> <b>{total_cnt}</b> ဦး",
    ])

    if price:
        paid_entries = [e for e in entries if e.get("paid")]
        unpaid_cnt = total_cnt - len(paid_entries)
        collected_amt = len(paid_entries) * int(price)
        lines.append(
            f"✅ <b>ပေးပြီး:</b> {len(paid_entries)} ဦး ({collected_amt:,} MMK) | ❌ <b>ကျန်:</b> {unpaid_cnt} ဦး"
        )
        # Per-EC collection breakdown
        ec_totals: dict[str, int] = {}
        for e in paid_entries:
            ec_label = str(e.get("paid_by_name") or e.get("paid_by") or "EC")
            ec_totals[ec_label] = ec_totals.get(ec_label, 0) + int(price)
        if ec_totals:
            ec_str = ", ".join(f"@{_esc(k)}: {v:,}" for k, v in ec_totals.items())
            lines.append(f"👤 <b>EC လက်ခံငွေ:</b> {ec_str}")

    rows = [
        [
            InlineKeyboardButton(f"👥 စာရင်းကြည့် ({total_cnt})", callback_data=f"colm:entries:{col_id}:0"),
            InlineKeyboardButton("📄 Copy List", callback_data=f"colm:export:{col_id}"),
        ],
    ]
    if price:
        rows.append([InlineKeyboardButton("⚡ Quick Mark Paid (Roll ရိုက်ထည့်)", callback_data=f"colm:quickpay:{col_id}")])

    rows.append([
        InlineKeyboardButton("✏️ ပြင်မယ် (Edit)", callback_data=f"colm:editmenu:{col_id}"),
        InlineKeyboardButton("🔔 Remind လုပ်မယ်", callback_data=f"colm:remindmenu:{col_id}"),
    ])
    if is_open:
        rows.append([InlineKeyboardButton("🔒 စာရင်းပိတ်မယ်", callback_data=f"colm:close:{col_id}")])
    else:
        rows.append([InlineKeyboardButton("🔓 စာရင်းပြန်ဖွင့်မယ်", callback_data=f"colm:reopen:{col_id}")])

    rows.append([InlineKeyboardButton("⬅️ စာရင်းအားလုံးသို့", callback_data="colm:list:0")])

    text = "\n".join(lines)
    markup = InlineKeyboardMarkup(rows)
    if edit:
        await target.edit_message_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
    else:
        await target.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)


async def _render_entries_page(query, col: dict, page: int, *, remove_mode: bool = False):
    col_id = col["col_id"]
    price = col.get("price")
    entries = sorted(
        col.get("entries") or [],
        key=lambda e: (e.get("roll_number") if isinstance(e.get("roll_number"), int) else 9999, str(e.get("short_roll", ""))),
    )

    if not entries:
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Dashboard သို့", callback_data=f"colm:view:{col_id}")]])
        return await query.edit_message_text(
            f"👥 <b>{_esc(col.get('title'))}</b>\n\nစာရင်းသွင်းထားသူ မရှိသေးပါ။",
            reply_markup=kb,
            parse_mode=ParseMode.HTML,
        )

    total_pages = max(1, (len(entries) + PAGE_SIZE_ENTRIES - 1) // PAGE_SIZE_ENTRIES)
    page = max(0, min(page, total_pages - 1))
    shown = entries[page * PAGE_SIZE_ENTRIES : (page + 1) * PAGE_SIZE_ENTRIES]

    rows = []
    for e in shown:
        uid = e["user_id"]
        roll = str(e.get("short_roll") or e.get("roll_no") or "?")
        name = str(e.get("name") or "Unknown")[:22]
        if remove_mode:
            label = f"🗑️ {roll} — {name}"
            cb = f"colm:remdo:{col_id}:{uid}:{page}"
        elif price:
            icon = "✅" if e.get("paid") else "❌"
            label = f"{icon} {roll} — {name}"
            cb = f"colm:toggle:{col_id}:{uid}:{page}"
        else:
            label = f"👤 {roll} — {name} (🗑️ ဖျက်)"
            cb = f"colm:remdo:{col_id}:{uid}:{page}"
        rows.append([InlineKeyboardButton(label, callback_data=cb)])

    nav = []
    prefix = "colm:remview" if remove_mode else "colm:entries"
    if page > 0:
        nav.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"{prefix}:{col_id}:{page - 1}"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton("Next ➡️", callback_data=f"{prefix}:{col_id}:{page + 1}"))
    if nav:
        rows.append(nav)

    if price:
        if remove_mode:
            rows.append([InlineKeyboardButton("💰 Paid/Unpaid Mode သို့ပြန်သွားရန်", callback_data=f"colm:entries:{col_id}:{page}")])
        else:
            rows.append([
                InlineKeyboardButton("⚡ Quick Paid", callback_data=f"colm:quickpay:{col_id}"),
                InlineKeyboardButton("🗑️ လူဖျက်ရန်", callback_data=f"colm:remview:{col_id}:{page}"),
            ])

    rows.append([InlineKeyboardButton("⬅️ Dashboard သို့", callback_data=f"colm:view:{col_id}")])

    if remove_mode or not price:
        hint = "စာရင်းထဲမှ ဖယ်ရှားလိုသော ကျောင်းသားကို နှိပ်ပါ။"
    else:
        hint = "ကျောင်းသားတစ်ဦးချင်းကို နှိပ်၍ ✅ Paid / ❌ Unpaid ပြောင်းနိုင်ပါသည်။"

    text = (
        f"👥 <b>{_esc(col.get('title'))}</b>\n"
        f"စုစုပေါင်း: <b>{len(entries)}</b> ဦး · စာမျက်နှာ {page + 1}/{total_pages}\n"
        f"<i>{hint}</i>"
    )
    await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(rows), parse_mode=ParseMode.HTML)


async def _send_export_list(query, col: dict):
    entries = sorted(
        col.get("entries") or [],
        key=lambda e: (e.get("roll_number") if isinstance(e.get("roll_number"), int) else 9999, str(e.get("short_roll", ""))),
    )
    price = col.get("price")
    lines = [
        f"📋 <b>[{str(col.get('major', '')).upper()}] {_esc(col.get('title'))}</b>",
        f"👥 စုစုပေါင်း: {len(entries)} ဦး",
    ]
    if price:
        paid_cnt = sum(1 for e in entries if e.get("paid"))
        lines.append(f"💰 {int(price):,} MMK | ပေးပြီး: {paid_cnt}/{len(entries)} ({paid_cnt * int(price):,} MMK)")
    lines.append("━━━━━━━━━━━━━━━━━━")

    if not entries:
        lines.append("(စာရင်းသွင်းသူ မရှိသေးပါ)")
    else:
        for i, e in enumerate(entries, 1):
            roll = _esc(e.get("short_roll") or e.get("roll_no") or "?")
            name = _esc(e.get("name") or "Unknown")
            if price:
                mark = "✅" if e.get("paid") else "❌"
                lines.append(f"{i}. {mark} {roll} - {name}")
            else:
                lines.append(f"{i}. {roll} - {name}")

    # Chunk safely on line boundaries so HTML tags/entities are never split.
    chunks: list[str] = []
    current_lines: list[str] = []
    current_len = 0
    for line in lines:
        line_len = len(line) + 1
        if current_lines and current_len + line_len > 3800:
            chunks.append("\n".join(current_lines))
            current_lines = []
            current_len = 0
        current_lines.append(line)
        current_len += line_len
    if current_lines:
        chunks.append("\n".join(current_lines))
    for chunk in chunks:
        await query.message.reply_text(chunk, parse_mode=ParseMode.HTML)


async def _render_remind_menu(query, col: dict):
    col_id = col["col_id"]
    price = col.get("price")
    is_open = col.get("status") == "open"
    entries = col.get("entries") or []
    unpaid_cnt = sum(1 for e in entries if not e.get("paid"))

    lines = [
        f"🔔 <b>Reminder Options — {_esc(col.get('title'))}</b>",
        "━━━━━━━━━━━━━━━━━━",
    ]
    rows = []

    if price:
        lines.append(f"💰 <b>ငွေမပေးရသေးသူ (Unpaid):</b> <b>{unpaid_cnt}</b> ဦး")
        if unpaid_cnt > 0:
            rows.append([
                InlineKeyboardButton(
                    f"📩 ငွေမပေးရသေးသူ {unpaid_cnt} ဦးကို DM ပို့မယ်",
                    callback_data=f"colm:rem_unpaid:{col_id}",
                )
            ])
        else:
            lines.append("✅ စာရင်းပေးသူအားလုံး ငွေပေးပြီးပါပြီ။")
    else:
        lines.append("ℹ️ <i>ဈေးနှုန်းမပါသော လူစာရင်းကောက်ခံမှုဖြစ်၍ ငွေတောင်း DM မလိုအပ်ပါ။ (ဈေးနှုန်းထည့်လိုပါက Edit မှ ပြင်နိုင်ပါသည်)</i>")

    if is_open:
        _, _, target_type, _ = _get_collection_target(col)
        dest_name = _target_label(target_type)
        lines.append(f"\n📣 စာရင်းဖွင့်ထားဆဲဖြစ်၍ {dest_name} Post အောက်တွင် Deadline နှိုးဆော်စာ Reply တင်နိုင်ပါသည်။")
        rows.append([
            InlineKeyboardButton(f"📣 {dest_name} မှာ Deadline နှိုးဆော်မယ်", callback_data=f"colm:rem_chan:{col_id}")
        ])

    last_rem = col.get("last_reminded_at")
    if isinstance(last_rem, datetime):
        lines.append(f"\n🕒 နောက်ဆုံး Remind ပို့ချိန်: <code>{_fmt_dt(last_rem)}</code>")

    rows.append([InlineKeyboardButton("⬅️ Dashboard သို့", callback_data=f"colm:view:{col_id}")])
    await query.edit_message_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(rows), parse_mode=ParseMode.HTML)


async def _execute_unpaid_reminder(query, context: ContextTypes.DEFAULT_TYPE, db, col: dict, actor_id: int):
    col_id = col["col_id"]
    price = col.get("price")
    if not price:
        return await _render_collection_detail(query, context, col, edit=True, notice="ဈေးနှုန်းမသတ်မှတ်ရသေးပါ။")

    entries = col.get("entries") or []
    unpaid = [e for e in entries if not e.get("paid")]
    if not unpaid:
        return await _render_collection_detail(query, context, col, edit=True, notice="ငွေမပေးရသေးသူ မရှိတော့ပါ။")

    await query.edit_message_text(
        f"⏳ <b>{_esc(col.get('title'))}</b> — ငွေမပေးရသေးသူ {len(unpaid)} ဦးထံ DM ပို့နေပါသည်...",
        parse_mode=ParseMode.HTML,
    )

    major_label = str(col.get("major", "")).upper()
    title = _esc(col.get("title", ""))
    deadline_str = _fmt_dt(col.get("deadline_dt"))
    status_line = "⏰ Deadline: <code>" + deadline_str + "</code> (MMT)" if col.get("status") == "open" else "🔒 စာရင်းပိတ်ပြီးဖြစ်၍ ငွေအမြန်ပေးသွင်းပေးပါ"

    sent_cnt = 0
    failed = []
    for e in unpaid:
        uid = e.get("user_id")
        roll = e.get("short_roll") or e.get("roll_no") or "?"
        name = e.get("name") or "Unknown"
        dm_text = (
            f"🔔 <b>[{major_label}] ငွေပေးသွင်းရန် သတိပေးချက်</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"👤 <b>{_esc(roll)} — {_esc(name)}</b>\n"
            f"📌 အကြောင်းအရာ: <b>{title}</b>\n"
            f"💰 ပေးသွင်းရမည့်ပမာဏ: <b>{int(price):,} MMK</b>\n"
            f"{status_line}\n\n"
            f"<i>ကျေးဇူးပြု၍ သက်ဆိုင်ရာ EC များထံ ပေးသွင်းပေးပါရန် သတိပေးအပ်ပါသည်။</i>"
        )
        delivered = False
        for attempt in range(3):
            try:
                await context.bot.send_message(chat_id=int(uid), text=dm_text, parse_mode=ParseMode.HTML)
                delivered = True
                break
            except RetryAfter as exc:
                delay = exc.retry_after.total_seconds() if hasattr(exc.retry_after, "total_seconds") else float(exc.retry_after)
                if attempt < 2:
                    await asyncio.sleep(max(0.2, delay) + 0.2)
            except TelegramError:
                break
        if delivered:
            sent_cnt += 1
            await asyncio.sleep(0.25)
        else:
            uname = f" (@{_esc(e['tg_username'])})" if e.get("tg_username") else ""
            failed.append(f"• {_esc(roll)} — {_esc(name)}{uname}")

    now_utc = datetime.now(timezone.utc)
    await db.collections.update_one({"col_id": col_id}, {"$set": {"last_reminded_at": now_utc}})
    try:
        await log_audit(
            db, major=col["major"], actor_id=actor_id, action="collection_unpaid_reminder",
            entity_type="collection", entity_id=col_id, target_name=col.get("title"),
            details={"sent": sent_cnt, "failed": len(failed)},
        )
    except Exception:
        logger.exception("Audit log failed for collection reminder")

    report = (
        f"✅ <b>Unpaid DM Reminder ပို့ပြီးပါပြီ</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"📌 {title}\n"
        f"📩 ပို့ပြီးသူ: <b>{sent_cnt}</b> ဦး\n"
        f"❌ ပို့မရသူ (Bot Block/Error): <b>{len(failed)}</b> ဦး"
    )
    if failed:
        report += "\n\n<b>ပို့မရသူများစာရင်း:</b>\n" + "\n".join(failed[:40])
        if len(failed) > 40:
            report += f"\n... နှင့် နောက်ထပ် {len(failed) - 40} ဦး"

    kb = InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Dashboard သို့", callback_data=f"colm:view:{col_id}")]])
    await query.edit_message_text(report, reply_markup=kb, parse_mode=ParseMode.HTML)


async def collection_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Main callback router for /collection dashboard (pattern ^colm:)."""
    query = update.callback_query
    if not query or not query.data:
        return
    user_id = query.from_user.id
    parts = query.data.split(":")
    action = parts[1] if len(parts) >= 2 else ""

    if action == "closemenu":
        await query.answer()
        return await query.edit_message_text("✅ Collections Dashboard ကို ပိတ်လိုက်ပါပြီ။")

    major = normalize_major(await get_user_major(user_id))
    if not major or not await is_major_authorized(user_id, major):
        return await query.answer("⛔ ခွင့်ပြုချက် မရှိပါ။", show_alert=True)

    db = get_shared_db()
    if db is None:
        return await query.answer("❌ Database Error", show_alert=True)

    if action == "list" and len(parts) == 3:
        await query.answer()
        page = int(parts[2]) if parts[2].isdigit() else 0
        return await _render_collection_list(query, context, major, page, edit=True)

    if len(parts) < 3:
        return await query.answer("⚠️ Action မမှန်ပါ။", show_alert=True)

    col_id = parts[2]
    col = await db.collections.find_one({"col_id": col_id, "major": major})
    if not col:
        await query.answer("ဒီ Collection ကို ရှာမတွေ့တော့ပါ။", show_alert=True)
        return await _render_collection_list(query, context, major, 0, edit=True)

    col = await _auto_close_if_expired(db, context.bot, col)

    if action == "view":
        await query.answer()
        return await _render_collection_detail(query, context, col, edit=True)

    if action == "entries" and len(parts) == 4:
        await query.answer()
        page = int(parts[3]) if parts[3].isdigit() else 0
        return await _render_entries_page(query, col, page, remove_mode=False)

    if action == "remview" and len(parts) == 4:
        await query.answer()
        page = int(parts[3]) if parts[3].isdigit() else 0
        return await _render_entries_page(query, col, page, remove_mode=True)

    if action == "toggle" and len(parts) == 5:
        try:
            target_uid = int(parts[3])
        except ValueError:
            return await query.answer("Invalid user ID.", show_alert=True)
        page = int(parts[4]) if parts[4].isdigit() else 0
        entry = next((e for e in (col.get("entries") or []) if e.get("user_id") == target_uid), None)
        if not entry:
            await query.answer("ကျောင်းသားကို မတွေ့တော့ပါ။", show_alert=True)
            return await _render_entries_page(query, col, page)

        new_paid = not bool(entry.get("paid"))
        now_utc = datetime.now(timezone.utc)
        ec_nick = await resolve_ec_nick_by_id_in_major(user_id, major)
        if ec_nick == "ec" and query.from_user.username:
            ec_nick = query.from_user.username

        await db.collections.update_one(
            {"col_id": col_id, "entries.user_id": target_uid},
            {"$set": {
                "entries.$.paid": new_paid,
                "entries.$.paid_by": user_id if new_paid else None,
                "entries.$.paid_by_name": ec_nick if new_paid else None,
                "entries.$.paid_at": now_utc if new_paid else None,
            }},
        )
        await query.answer("✅ Paid မှတ်ပြီးပါပြီ" if new_paid else "❌ Unpaid ပြန်ပြောင်းပြီးပါပြီ")
        fresh = await db.collections.find_one({"col_id": col_id})
        return await _render_entries_page(query, fresh, page, remove_mode=False)

    if action == "remdo" and len(parts) == 5:
        try:
            target_uid = int(parts[3])
        except ValueError:
            return await query.answer("Invalid user ID.", show_alert=True)
        page = int(parts[4]) if parts[4].isdigit() else 0
        await db.collections.update_one(
            {"col_id": col_id},
            {"$pull": {"entries": {"user_id": target_uid}}},
        )
        await query.answer("🗑️ စာရင်းမှ ဖယ်ရှားပြီးပါပြီ။")
        fresh = await db.collections.find_one({"col_id": col_id})
        if fresh:
            await sync_channel_post(context.bot, fresh)
            return await _render_entries_page(query, fresh, page, remove_mode=bool(fresh.get("price")))
        return

    if action == "export":
        await query.answer("📄 စာရင်းထုတ်ပေးနေပါသည်...")
        return await _send_export_list(query, col)

    if action == "editmenu":
        await query.answer()
        _, _, target_type, _ = _get_collection_target(col)
        dest_name = _target_label(target_type)
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("📝 အကြောင်းအရာ (Title) ပြင်မယ်", callback_data=f"colm:edit:title:{col_id}")],
            [InlineKeyboardButton("💰 ဈေးနှုန်း (Price) ပြင်မယ် / ထည့်မယ်", callback_data=f"colm:edit:price:{col_id}")],
            [InlineKeyboardButton("⏰ Deadline ပြင်မယ်", callback_data=f"colm:edit:deadline:{col_id}")],
            [InlineKeyboardButton("⬅️ Dashboard သို့", callback_data=f"colm:view:{col_id}")],
        ])
        return await query.edit_message_text(
            f"✏️ <b>ပြင်ဆင်လိုသောအပိုင်းကို ရွေးပါ</b>\n📌 {_esc(col.get('title'))}\n\n"
            f"<i>ပြင်ဆင်ပြီးတာနဲ့ {dest_name} Post ကိုပါ အလိုအလျောက် Update လုပ်ပေးပါမယ်။</i>",
            reply_markup=kb,
            parse_mode=ParseMode.HTML,
        )

    if action == "remindmenu":
        await query.answer()
        return await _render_remind_menu(query, col)

    if action == "rem_unpaid":
        await query.answer()
        entries = col.get("entries") or []
        unpaid_cnt = sum(1 for e in entries if not e.get("paid"))
        warn = ""
        last_rem = col.get("last_reminded_at")
        if isinstance(last_rem, datetime):
            diff_min = (datetime.now(timezone.utc) - _as_utc(last_rem)).total_seconds() / 60
            if diff_min < REMINDER_COOLDOWN_MINUTES:
                warn = f"\n⚠️ <i>သတိ: လွန်ခဲ့သော {int(diff_min)} မိနစ်ကမှ Remind ပို့ထားပါသည်။ ထပ်ပို့မှာ သေချာပါသလား?</i>\n"

        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(f"📩 အတည်ပြု · {unpaid_cnt} ဦးထံ DM ပို့မယ်", callback_data=f"colm:rem_unpaid_go:{col_id}")],
            [InlineKeyboardButton("⬅️ နောက်သို့", callback_data=f"colm:remindmenu:{col_id}")],
        ])
        return await query.edit_message_text(
            f"🔔 <b>Unpaid Reminder အတည်ပြုပါ</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"📌 {_esc(col.get('title'))}\n"
            f"💰 ပမာဏ: {_fmt_price(col.get('price'))}\n"
            f"👥 DM ပို့မည့် ငွေမပေးရသေးသူ: <b>{unpaid_cnt}</b> ဦး\n"
            f"{warn}",
            reply_markup=kb,
            parse_mode=ParseMode.HTML,
        )

    if action == "rem_unpaid_go":
        await query.answer("DM ပို့နေပါသည်...")
        return await _execute_unpaid_reminder(query, context, db, col, user_id)

    if action == "rem_chan":
        if col.get("status") != "open":
            return await query.answer("စာရင်းပိတ်ပြီးဖြစ်၍ Deadline နှိုးဆော်စာ ပို့မရပါ။", show_alert=True)
        chat_id, msg_id, target_type, thread_id = _get_collection_target(col)
        dest_name = _target_label(target_type)
        if not chat_id:
            return await query.answer(f"မူလ {dest_name} Post ကို ရှာမတွေ့ပါ။", show_alert=True)
        try:
            bot_username = await _get_bot_username(context.bot)
            url = f"https://t.me/{bot_username}?start=col_{col_id}"
            rem_text = (
                f"⏰ <b>[{major.upper()}] REMINDER — စာရင်းပိတ်ခါနီးပါပြီ!</b>\n\n"
                f"📌 <b>{_esc(col.get('title'))}</b>\n"
                f"💰 {_fmt_price(col.get('price'))}\n"
                f"⏳ Deadline: <code>{_fmt_dt(col.get('deadline_dt'))}</code> (MMT)\n"
                f"👥 လက်ရှိစာရင်းသွင်းပြီး: <b>{len(col.get('entries') or [])}</b> ဦး\n\n"
                f"<i>မသွင်းရသေးသူများ အချိန်မီ စာရင်းသွင်းပေးကြပါ။</i>"
            )
            rem_kwargs = {
                "chat_id": int(chat_id),
                "text": rem_text,
                "reply_markup": InlineKeyboardMarkup([[InlineKeyboardButton("📝 အမြန်စာရင်းသွင်းမယ်", url=url)]]),
                "parse_mode": ParseMode.HTML,
            }
            if msg_id is not None:
                rem_kwargs["reply_to_message_id"] = int(msg_id)
            if thread_id is not None:
                rem_kwargs["message_thread_id"] = int(thread_id)
            try:
                await context.bot.send_message(**rem_kwargs)
            except ChatMigrated as mig:
                new_cid = int(mig.new_chat_id)
                rem_kwargs["chat_id"] = new_cid
                await _persist_migrated_chat_id(db, col_id, major, chat_id, new_cid)
                await context.bot.send_message(**rem_kwargs)
            except BadRequest as exc:
                if "replied" in str(exc).lower() and "reply_to_message_id" in rem_kwargs:
                    rem_kwargs.pop("reply_to_message_id", None)
                    await context.bot.send_message(**rem_kwargs)
                else:
                    raise
            await db.collections.update_one({"col_id": col_id}, {"$set": {"last_reminded_at": datetime.now(timezone.utc)}})
            await query.answer(f"✅ {dest_name} မှာ နှိုးဆော်စာ တင်ပြီးပါပြီ!")
            return await _render_collection_detail(query, context, col, edit=True, notice=f"{dest_name} မှာ Deadline Reminder တင်ပြီးပါပြီ။")
        except (BadRequest, Forbidden, TelegramError) as exc:
            err_preview = str(exc)[:150]
            await query.answer(f"❌ ပို့မရပါ: {err_preview}", show_alert=True)
            return

    if action == "close":
        now_utc = datetime.now(timezone.utc)
        await db.collections.update_one(
            {"col_id": col_id},
            {"$set": {"status": "closed", "closed_at": now_utc, "closed_by": user_id}},
        )
        col["status"] = "closed"
        synced = await sync_channel_post(context.bot, col)
        _, _, target_type, _ = _get_collection_target(col)
        dest_name = _target_label(target_type)
        await query.answer("🔒 စာရင်းပိတ်ပြီးပါပြီ။")
        note = f"စာရင်းပိတ်ပြီး {dest_name} Post ကို Update လုပ်ပြီးပါပြီ။" if synced else f"စာရင်းပိတ်ပြီးပါပြီ ({dest_name} Post Edit မအောင်မြင်ပါ)။"
        return await _render_collection_detail(query, context, col, edit=True, notice=note)

    if action == "reopen":
        deadline_dt = col.get("deadline_dt")
        if isinstance(deadline_dt, datetime) and _as_utc(deadline_dt) <= datetime.now(timezone.utc):
            return await query.answer(
                "⚠️ Deadline ကျော်သွားပြီးဖြစ်၍ ပြန်ဖွင့်ရန် Edit မှ Deadline အသစ် အရင်တိုးပေးပါ။",
                show_alert=True,
            )
        await db.collections.update_one(
            {"col_id": col_id},
            {"$set": {"status": "open", "auto_closed": False}},
        )
        col["status"] = "open"
        synced = await sync_channel_post(context.bot, col)
        _, _, target_type, _ = _get_collection_target(col)
        dest_name = _target_label(target_type)
        await query.answer("🔓 စာရင်းပြန်ဖွင့်ပြီးပါပြီ။")
        note = f"စာရင်းပြန်ဖွင့်ပြီး {dest_name} Post ကို Update လုပ်ပြီးပါပြီ။" if synced else "စာရင်းပြန်ဖွင့်ပြီးပါပြီ။"
        return await _render_collection_detail(query, context, col, edit=True, notice=note)


# ================= ✏️ EDIT & ⚡ QUICK MARK PAID CONVERSATION =================
async def col_edit_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point for colm:edit:<field>:<col_id>."""
    query = update.callback_query
    user_id = query.from_user.id
    parts = query.data.split(":")
    if len(parts) != 4:
        await query.answer("Action မမှန်ပါ။", show_alert=True)
        return ConversationHandler.END

    field, col_id = parts[2], parts[3]
    major = normalize_major(await get_user_major(user_id))
    if not major or not await is_major_authorized(user_id, major):
        await query.answer("⛔ ခွင့်ပြုချက် မရှိပါ။", show_alert=True)
        return ConversationHandler.END

    db = get_shared_db()
    col = await db.collections.find_one({"col_id": col_id, "major": major})
    if not col:
        await query.answer("Collection မတွေ့ပါ။", show_alert=True)
        return ConversationHandler.END

    await query.answer()
    _clear_other_finance_flows(context)
    context.user_data[_INPUT_KEY] = {"col_id": col_id, "major": major, "field": field}

    rows = []
    if field == "title":
        prompt = f"✏️ <b>အကြောင်းအရာအသစ်</b> ရိုက်ထည့်ပါ။\nလက်ရှိ: <i>{_esc(col.get('title'))}</i>"
    elif field == "price":
        prompt = (
            f"💰 <b>ဈေးနှုန်းအသစ် (MMK)</b> ရိုက်ထည့်ပါ (ဥပမာ <code>5000</code>)။\n"
            f"လက်ရှိ: <b>{_fmt_price(col.get('price'))}</b>"
        )
        rows.append([InlineKeyboardButton("🚫 ဈေးနှုန်းဖြုတ်မယ် (လူစာရင်းသီးသန့်)", callback_data=f"colm:clearprice:{col_id}")])
    elif field == "deadline":
        prompt = (
            f"⏰ <b>Deadline အသစ်</b> ရိုက်ထည့်ပါ။\n"
            f"လက်ရှိ: <code>{_fmt_dt(col.get('deadline_dt'))}</code> (MMT)\n"
            f"Format: <code>DD/MM/YYYY HH:MM</code> (ဥပမာ <code>12/12/2026 22:00</code>)"
        )
    else:
        return ConversationHandler.END

    rows.append([InlineKeyboardButton("❌ Cancel", callback_data="colm:cancel_input")])
    await query.edit_message_text(prompt, reply_markup=InlineKeyboardMarkup(rows), parse_mode=ParseMode.HTML)
    return COL_EDIT_VALUE


async def col_clear_price_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    state = context.user_data.pop(_INPUT_KEY, None)
    if not state:
        await query.edit_message_text("⚠️ Session သက်တမ်းကုန်သွားပါပြီ။")
        return ConversationHandler.END

    user_id = query.from_user.id
    major = state["major"]
    if not await is_major_authorized(user_id, major):
        await query.edit_message_text("⛔ ခွင့်ပြုချက် မရှိတော့ပါ။")
        return ConversationHandler.END

    db = get_shared_db()
    if db is None:
        await query.edit_message_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
        return ConversationHandler.END

    col_id = state["col_id"]
    await db.collections.update_one({"col_id": col_id, "major": major}, {"$set": {"price": None}})
    col = await db.collections.find_one({"col_id": col_id, "major": major})
    if col:
        await sync_channel_post(context.bot, col)
        _, _, target_type, _ = _get_collection_target(col)
        dest_name = _target_label(target_type)
        await _render_collection_detail(query, context, col, edit=True, notice=f"ဈေးနှုန်းဖြုတ်ပြီး {dest_name} Post ကို Update လုပ်ပြီးပါပြီ။")
    return ConversationHandler.END


async def col_edit_receive(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    state = context.user_data.get(_INPUT_KEY)
    if not state:
        return ConversationHandler.END

    user_id = update.effective_user.id
    col_id = state["col_id"]
    major = state["major"]
    if not await is_major_authorized(user_id, major):
        context.user_data.pop(_INPUT_KEY, None)
        await update.message.reply_text("⛔ ခွင့်ပြုချက် မရှိတော့ပါ။")
        return ConversationHandler.END

    field = state["field"]
    raw = (update.message.text or "").strip()
    cancel_kb = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="colm:cancel_input")]])

    update_set = {}
    if field == "title":
        if not 2 <= len(raw) <= 150:
            await update.message.reply_text("❌ စာလုံး ၂ လုံးမှ ၁၅၀ အတွင်း ရိုက်ထည့်ပါ။", reply_markup=cancel_kb)
            return COL_EDIT_VALUE
        update_set["title"] = raw
    elif field == "price":
        cleaned = raw.replace(",", "")
        if not cleaned.isdigit() or not (1 <= int(cleaned) <= 100_000_000):
            await update.message.reply_text("❌ ဈေးနှုန်းကို အပေါင်းဂဏန်းဖြင့် ရိုက်ထည့်ပါ။", reply_markup=cancel_kb)
            return COL_EDIT_VALUE
        update_set["price"] = int(cleaned)
    elif field == "deadline":
        dt_utc = _parse_deadline_input(raw)
        if not dt_utc or dt_utc <= datetime.now(timezone.utc) + timedelta(minutes=1):
            await update.message.reply_text(
                "❌ အနာဂတ်ရက်စွဲ/အချိန် မှန်ကန်စွာ ထည့်ပါ (ဥပမာ <code>12/12/2026 22:00</code>)။",
                reply_markup=cancel_kb,
                parse_mode=ParseMode.HTML,
            )
            return COL_EDIT_VALUE
        update_set["deadline_dt"] = dt_utc
    else:
        context.user_data.pop(_INPUT_KEY, None)
        return ConversationHandler.END

    db = get_shared_db()
    if db is None:
        context.user_data.pop(_INPUT_KEY, None)
        await update.message.reply_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
        return ConversationHandler.END

    await db.collections.update_one({"col_id": col_id, "major": major}, {"$set": update_set})
    col = await db.collections.find_one({"col_id": col_id, "major": major})
    context.user_data.pop(_INPUT_KEY, None)

    if col:
        await sync_channel_post(context.bot, col)
        _, _, target_type, _ = _get_collection_target(col)
        dest_name = _target_label(target_type)
        await _render_collection_detail(
            update.message, context, col, edit=False, notice=f"ပြင်ဆင်ပြီး {dest_name} Post ကိုပါ Update လုပ်ပြီးပါပြီ။"
        )
    return ConversationHandler.END


async def col_quickpay_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point for colm:quickpay:<col_id>."""
    query = update.callback_query
    user_id = query.from_user.id
    parts = query.data.split(":")
    if len(parts) != 3:
        await query.answer("Action မမှန်ပါ။", show_alert=True)
        return ConversationHandler.END

    col_id = parts[2]
    major = normalize_major(await get_user_major(user_id))
    if not major or not await is_major_authorized(user_id, major):
        await query.answer("⛔ ခွင့်ပြုချက် မရှိပါ။", show_alert=True)
        return ConversationHandler.END

    db = get_shared_db()
    col = await db.collections.find_one({"col_id": col_id, "major": major})
    if not col or not col.get("price"):
        await query.answer("ဈေးနှုန်းမရှိသော Collection ဖြစ်ပါသည်။", show_alert=True)
        return ConversationHandler.END

    await query.answer()
    _clear_other_finance_flows(context)
    context.user_data[_INPUT_KEY] = {"col_id": col_id, "major": major}

    kb = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="colm:cancel_input")]])
    await query.edit_message_text(
        f"⚡ <b>Quick Mark Paid — {_esc(col.get('title'))}</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"ငွေပေးပြီးသော ကျောင်းသားများ၏ <b>Roll No</b> များကို Space ခြား၍ တစ်ကြောင်းတည်း ရိုက်ထည့်ပါ။\n\n"
        f"<i>ဥပမာ: <code>01 05 12 24</code></i>",
        reply_markup=kb,
        parse_mode=ParseMode.HTML,
    )
    return COL_QUICK_PAY


async def col_quickpay_receive(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    state = context.user_data.get(_INPUT_KEY)
    if not state:
        return ConversationHandler.END

    col_id = state["col_id"]
    major = state["major"]
    user_id = update.effective_user.id
    if not await is_major_authorized(user_id, major):
        context.user_data.pop(_INPUT_KEY, None)
        await update.message.reply_text("⛔ ခွင့်ပြုချက် မရှိတော့ပါ။")
        return ConversationHandler.END

    raw = (update.message.text or "").strip()
    tokens = re.split(r"[\s,]+", raw)
    roll_nums = []
    invalid = []
    for tok in tokens:
        if not tok:
            continue
        if tok.isdigit() and 1 <= int(tok) <= 999:
            num = int(tok)
            if num not in roll_nums:
                roll_nums.append(num)
        else:
            invalid.append(tok)

    if not roll_nums:
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="colm:cancel_input")]])
        await update.message.reply_text("❌ Roll ဂဏန်းများကို Space ခြား၍ ထည့်ပါ (ဥပမာ <code>01 05 12</code>)။", reply_markup=kb, parse_mode=ParseMode.HTML)
        return COL_QUICK_PAY

    db = get_shared_db()
    if db is None:
        context.user_data.pop(_INPUT_KEY, None)
        await update.message.reply_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
        return ConversationHandler.END

    col = await db.collections.find_one({"col_id": col_id, "major": major})
    if not col:
        context.user_data.pop(_INPUT_KEY, None)
        await update.message.reply_text("⚠️ Collection ကို ရှာမတွေ့တော့ပါ။")
        return ConversationHandler.END

    ec_nick = await resolve_ec_nick_by_id_in_major(user_id, major)
    if ec_nick == "ec" and update.effective_user.username:
        ec_nick = update.effective_user.username

    entries = col.get("entries") or []
    entry_by_roll: dict[int, dict] = {}
    for e in entries:
        rnum = e.get("roll_number")
        if not isinstance(rnum, int) or rnum == 9999:
            rnum = extract_roll_number(e.get("roll_no") or e.get("short_roll") or "")
        if rnum != 9999:
            entry_by_roll[rnum] = e

    marked, already_paid, not_in_list = [], [], []
    now_utc = datetime.now(timezone.utc)
    for rnum in roll_nums:
        label = f"{rnum:02d}" if rnum < 100 else str(rnum)
        e = entry_by_roll.get(rnum)
        if not e:
            not_in_list.append(label)
            continue
        if e.get("paid"):
            already_paid.append(label)
            continue
        await db.collections.update_one(
            {"col_id": col_id, "entries.user_id": e["user_id"]},
            {"$set": {
                "entries.$.paid": True,
                "entries.$.paid_by": user_id,
                "entries.$.paid_by_name": ec_nick,
                "entries.$.paid_at": now_utc,
            }},
        )
        marked.append(label)

    context.user_data.pop(_INPUT_KEY, None)

    summary_lines = [
        f"⚡ <b>Quick Mark Paid ရလဒ်</b>",
        "━━━━━━━━━━━━━━━━━━",
        f"✅ Paid မှတ်ပြီး ({len(marked)}): <code>{', '.join(marked) if marked else '-'}</code>",
    ]
    if already_paid:
        summary_lines.append(f"ℹ️ Paid ပြီးသား ({len(already_paid)}): <code>{', '.join(already_paid)}</code>")
    if not_in_list:
        summary_lines.append(f"⚠️ ဤစာရင်းတွင် မပါသူ ({len(not_in_list)}): <code>{', '.join(not_in_list)}</code>")
    if invalid:
        summary_lines.append(f"❌ မမှန်သော Input: <code>{', '.join(_esc(x) for x in invalid[:15])}</code>")

    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("⚡ ထပ်မှတ်မယ်", callback_data=f"colm:quickpay:{col_id}")],
        [InlineKeyboardButton("⬅️ Dashboard သို့", callback_data=f"colm:view:{col_id}")],
    ])
    await update.message.reply_text("\n".join(summary_lines), reply_markup=kb, parse_mode=ParseMode.HTML)
    return ConversationHandler.END


async def col_input_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    state = context.user_data.pop(_INPUT_KEY, None)
    if update.callback_query:
        await update.callback_query.answer()
        if state and state.get("col_id"):
            db = get_shared_db()
            col = await db.collections.find_one({"col_id": state["col_id"]}) if db is not None else None
            if col:
                await _render_collection_detail(update.callback_query, context, col, edit=True, notice="လုပ်ဆောင်ချက်ကို ပယ်ဖျက်လိုက်ပါပြီ။")
                return ConversationHandler.END
        await update.callback_query.edit_message_text("🚫 ပယ်ဖျက်လိုက်ပါပြီ။")
    elif update.message:
        await update.message.reply_text("🚫 ပယ်ဖျက်လိုက်ပါပြီ။")
    return ConversationHandler.END


# ================= 📦 CONVERSATION BUILDERS =================
def build_collect_conversation() -> ConversationHandler:
    return ConversationHandler(
        entry_points=[CommandHandler("collect", collect_start)],
        states={
            COL_TITLE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, collect_receive_title),
            ],
            COL_PRICE: [
                CallbackQueryHandler(collect_skip_price, pattern=r"^colw:skip_price$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, collect_receive_price),
            ],
            COL_DEADLINE: [
                CallbackQueryHandler(collect_deadline_preset, pattern=r"^colw:dl:(tmr|3d|7d)$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, collect_receive_deadline),
            ],
            COL_CONFIRM: [
                CallbackQueryHandler(collect_confirm_publish, pattern=r"^colw:confirm$"),
            ],
        },
        fallbacks=[
            CommandHandler("cancel", collect_cancel),
            CallbackQueryHandler(collect_cancel, pattern=r"^colw:cancel$"),
        ],
        allow_reentry=True,
        name="optin_collect_wizard",
    )


def build_collection_input_conversation() -> ConversationHandler:
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(col_edit_entry, pattern=r"^colm:edit:(title|price|deadline):[0-9a-f]+$"),
            CallbackQueryHandler(col_quickpay_entry, pattern=r"^colm:quickpay:[0-9a-f]+$"),
        ],
        states={
            COL_EDIT_VALUE: [
                CallbackQueryHandler(col_clear_price_callback, pattern=r"^colm:clearprice:[0-9a-f]+$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, col_edit_receive),
            ],
            COL_QUICK_PAY: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, col_quickpay_receive),
            ],
        },
        fallbacks=[
            CommandHandler("cancel", col_input_cancel),
            CallbackQueryHandler(col_input_cancel, pattern=r"^colm:cancel_input$"),
        ],
        allow_reentry=True,
        name="optin_collection_input",
    )