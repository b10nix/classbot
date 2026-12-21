# services/payment_notification_service.py

from __future__ import annotations

import asyncio
import html
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, Sequence

from telegram.constants import ParseMode
from telegram.error import (
    BadRequest,
    Forbidden,
    NetworkError,
    RetryAfter,
    TelegramError,
    TimedOut,
)

logger = logging.getLogger(__name__)

MM_TZ = timezone(timedelta(hours=6, minutes=30))
_MAX_RETRY_AFTER_SECONDS = 2.0


def format_mm_dm_timestamp(dt: Optional[datetime] = None) -> str:
    """Format a datetime in Myanmar time (UTC+06:30) like '20 Dec 2026, 07:15 PM'."""
    target = dt if dt is not None else datetime.now(MM_TZ)
    if target.tzinfo is None:
        target = target.replace(tzinfo=timezone.utc)
    return target.astimezone(MM_TZ).strftime("%d %b %Y, %I:%M %p")


def _coerce_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def format_actor_ec_label(user: Any, *, fallback_nick: Optional[str] = None) -> str:
    """Build an HTML-safe EC actor label from update.effective_user without exposing numeric tg_id."""
    username = str(getattr(user, "username", "") or "").strip().lstrip("@")
    full_name = str(getattr(user, "full_name", "") or "").strip()
    if not full_name:
        first = str(getattr(user, "first_name", "") or "").strip()
        last = str(getattr(user, "last_name", "") or "").strip()
        full_name = " ".join(part for part in (first, last) if part)

    nick = str(fallback_nick or "").strip()
    if not full_name and nick and nick.casefold() != "ec":
        full_name = nick

    if username:
        if full_name:
            return f"{html.escape(full_name)} (@{html.escape(username)})"
        return f"@{html.escape(username)}"

    display_name = full_name or nick or "EC"
    user_id = getattr(user, "id", None)
    try:
        uid_int = int(user_id)
    except (TypeError, ValueError):
        uid_int = 0

    if uid_int > 0:
        return f'<a href="tg://user?id={uid_int}">{html.escape(display_name)}</a>'
    return html.escape(display_name)


def build_payment_confirmed_dm(
    *,
    student_name: str,
    fund_label: str,
    amount_added: int,
    target_amount: int,
    total_paid: int,
    ec_label: str,
    timestamp: Optional[str] = None,
) -> str:
    """Build the Burmese HTML DM sent to a student after /pay commits."""
    safe_name = html.escape(str(student_name or "Student"))
    safe_fund = html.escape(str(fund_label or "Fund"))
    safe_ts = html.escape(str(timestamp or format_mm_dm_timestamp()))
    added_int = max(_coerce_int(amount_added), 0)
    target_int = max(_coerce_int(target_amount), 0)
    paid_int = max(_coerce_int(total_paid), 0)

    lines = [
        "✅ PAYMENT CONFIRMED (ငွေပေးသွင်းမှု အတည်ပြုချက်)",
        "━━━━━━━━━━━━━━━━━━",
        f"👤 အမည်: {safe_name}",
        f"🏷️ ရန်ပုံငွေ: {safe_fund}",
        "",
        f"💵 ယခုသွင်းငွေ: {added_int:,} MMK",
    ]
    if target_int > 0:
        lines.append(f"🎯 သတ်မှတ်ထားသော ပမာဏ: {target_int:,} MMK")
        lines.append(f"📥 စုစုပေါင်း သွင်းပြီးငွေ: {paid_int:,} MMK")
        if paid_int >= target_int:
            lines.append("✨ အခြေအနေ: အပြည့်အစုံ ပေးသွင်းပြီးပါပြီ")
        else:
            remaining = max(target_int - paid_int, 0)
            lines.append(f"⚠️ ထပ်မံသွင်းရန် လိုအပ်ငွေ: {remaining:,} MMK")
    else:
        lines.append(f"📥 စုစုပေါင်း သွင်းပြီးငွေ: {paid_int:,} MMK")

    lines.extend([
        "━━━━━━━━━━━━━━━━━━",
        f"🧑‍💼 လက်ခံသူ EC: {ec_label}",
        f"🕒 မှတ်တမ်းတင်ချိန်: {safe_ts}",
        "",
        "ငွေပေးသွင်းမှု အချက်အလက် လွဲမှားမှုရှိပါက အထက်ပါ EC ထံ ပြန်လည်ဆက်သွယ်နိုင်ပါတယ်။",
    ])
    return "\n".join(lines)


def build_payment_undone_dm(
    *,
    student_name: str,
    fund_label: str,
    undone_amount: int,
    target_amount: int,
    current_paid: int,
    ec_label: str,
    timestamp: Optional[str] = None,
) -> str:
    """Build the Burmese HTML DM sent to a student after /undo commits."""
    safe_name = html.escape(str(student_name or "Student"))
    safe_fund = html.escape(str(fund_label or "Fund"))
    safe_ts = html.escape(str(timestamp or format_mm_dm_timestamp()))
    undone_int = max(_coerce_int(undone_amount), 0)
    target_int = max(_coerce_int(target_amount), 0)
    paid_int = max(_coerce_int(current_paid), 0)

    lines = [
        "↩️ PAYMENT UNDONE (ငွေပေးသွင်းမှု ပြန်ဖျက်ခြင်း)",
        "━━━━━━━━━━━━━━━━━━",
        f"👤 အမည်: {safe_name}",
        f"🏷️ ရန်ပုံငွေ: {safe_fund}",
        "",
        f"🔄 ပြန်ဖျက်လိုက်သော ပမာဏ: {undone_int:,} MMK",
    ]
    if target_int > 0:
        lines.append(f"🎯 သတ်မှတ်ထားသော ပမာဏ: {target_int:,} MMK")
        lines.append(f"📥 လက်ရှိ သွင်းပြီးငွေ: {paid_int:,} MMK")
        if paid_int >= target_int:
            lines.append("✨ အခြေအနေ: အပြည့်အစုံ ပေးသွင်းပြီးပါပြီ")
        else:
            remaining_due = max(target_int - paid_int, 0)
            lines.append(f"⚠️ ထပ်မံသွင်းရန် လိုအပ်ငွေ: {remaining_due:,} MMK")
    else:
        lines.append(f"📥 လက်ရှိ သွင်းပြီးငွေ: {paid_int:,} MMK")

    lines.extend([
        "━━━━━━━━━━━━━━━━━━",
        f"🧑‍💼 ပြန်ဖျက်သူ EC: {ec_label}",
        f"🕒 ပြင်ဆင်ချိန်: {safe_ts}",
        "",
        "ယခင်မှတ်တမ်းကို ပြန်လည်ဖျက်သိမ်းထားပါသည်။ မရှင်းလင်းသည် သို့မဟုတ် လွဲမှားမှုရှိပါက အထက်ပါ EC ထံ ဆက်သွယ်နိုင်ပါတယ်။",
    ])
    return "\n".join(lines)


async def send_payment_notification_dm(bot: Any, tg_id: Any, text: str) -> str:
    """Safely send a payment confirmation/undo DM without raising or aborting the caller."""
    try:
        chat_id = int(tg_id)
    except (TypeError, ValueError):
        return "missing_tg_id"
    if chat_id <= 0:
        return "missing_tg_id"

    if bot is None or not hasattr(bot, "send_message"):
        logger.warning("Cannot send payment DM: bot instance unavailable (tg_id=%s)", chat_id)
        return "failed"

    for attempt in range(2):
        try:
            await bot.send_message(
                chat_id=chat_id,
                text=text,
                parse_mode=ParseMode.HTML,
            )
            return "sent"
        except (Forbidden, BadRequest) as exc:
            logger.warning("Payment DM unreachable for tg_id=%s: %s", chat_id, exc)
            return "unreachable"
        except RetryAfter as exc:
            if attempt == 0:
                delay = min(max(float(getattr(exc, "retry_after", 1.0) or 1.0), 0.1), _MAX_RETRY_AFTER_SECONDS)
                logger.warning("Payment DM rate-limited for tg_id=%s; retrying in %.2fs", chat_id, delay)
                await asyncio.sleep(delay)
                continue
            logger.warning("Payment DM retry failed after RetryAfter for tg_id=%s: %s", chat_id, exc)
            return "failed"
        except (TimedOut, NetworkError, TelegramError) as exc:
            logger.warning("Payment DM Telegram error for tg_id=%s: %s", chat_id, exc)
            return "failed"
        except Exception as exc:
            logger.warning("Payment DM unexpected error for tg_id=%s: %s", chat_id, exc)
            return "failed"

    return "failed"


def format_dm_status_line(results: Sequence[str]) -> str:
    """Format a concise Burmese delivery status line for EC confirmation messages."""
    if not results:
        return ""
    if len(results) == 1:
        status = results[0]
        if status == "sent":
            return "📩 ကျောင်းသားထံ DM အတည်ပြုချက် ပို့ပြီးပါပြီ။"
        if status == "missing_tg_id":
            return "ℹ️ ကျောင်းသား၏ Telegram ID မရှိသေးသောကြောင့် DM မပို့နိုင်ပါ။"
        if status == "unreachable":
            return "⚠️ ကျောင်းသားထံ DM ပို့၍မရပါ (Bot ကို Start မလုပ်ရသေး သို့မဟုတ် Block ထားနိုင်သည်)။"
        return "⚠️ ကျောင်းသားထံ DM ပို့ရာတွင် အခက်အခဲရှိခဲ့ပါသည်။"

    total = len(results)
    sent_count = sum(1 for item in results if item == "sent")
    if sent_count == total:
        return f"📩 DM ပို့ပြီး: {sent_count}/{total}"
    return f"📩 DM ပို့ပြီး: {sent_count}/{total} (မပို့နိုင်: {total - sent_count})"
