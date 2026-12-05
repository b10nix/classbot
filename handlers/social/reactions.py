"""Reaction buttons, creator reaction tools, and weekly post rankings.

Reaction counters are bot-managed, not Telegram-native reactions. Genuine user
votes live in ``reaction_votes``; creator-added counts live in each published
post's ``reaction_bonus`` object so the two sources remain distinguishable.
"""

from __future__ import annotations

import asyncio
import html
import logging
from collections import defaultdict
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from database.db import get_db
from utils.constants import OWNER_ID
from utils.helpers import get_safe_user_link

logger = logging.getLogger(__name__)

YANGON_TZ = ZoneInfo("Asia/Yangon")
REACTIONS = {
    "1": ("love", "❤️"),
    "2": ("fire", "🔥"),
    "3": ("skull", "💀"),
}
REACTION_LABELS = {value[0]: value[1] for value in REACTIONS.values()}
ZERO_COUNTS = {"love": 0, "fire": 0, "skull": 0}
_INDEXED_VOTE_COLLECTIONS: set[int] = set()
_INDEX_LOCK = asyncio.Lock()


def _utc_now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _is_creator(user_id: int | None) -> bool:
    """Strict Creator-only access, using the existing OWNER_ID constant."""
    return user_id is not None and str(user_id) == str(OWNER_ID)


def _nonnegative_int(value) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def get_reaction_counts(post: dict) -> dict[str, int]:
    """Return visible totals (genuine user votes + Creator-added bonus)."""
    real = post.get("reaction_counts") or {}
    bonus = post.get("reaction_bonus") or {}
    return {
        kind: _nonnegative_int(real.get(kind)) + _nonnegative_int(bonus.get(kind))
        for kind in ZERO_COUNTS
    }


def build_reaction_keyboard(
    post_id: str,
    signature: str,
    bot_username: str,
    group_id: int,
    counts: dict[str, int] | None = None,
) -> InlineKeyboardMarkup:
    """Build reaction buttons and preserve the existing Reply deep-link."""
    counts = counts or ZERO_COUNTS
    reaction_row = [
        InlineKeyboardButton(
            f"{emoji} { _nonnegative_int(counts.get(kind)) }",
            callback_data=f"rx:{post_id}:{kind}",
        )
        for kind, emoji in REACTION_LABELS.items()
    ]
    reply_label = str(signature or "User")[:40]
    reply_row = [
        InlineKeyboardButton(
            f"💬 Reply to {reply_label}",
            url=f"https://t.me/{bot_username}?start=reply_{post_id}_{group_id}",
        )
    ]
    return InlineKeyboardMarkup([reaction_row, reply_row])


async def create_published_post_record(
    db,
    *,
    post_id: str,
    signature: str,
    sender_id: int | None,
    sender_first_name: str | None,
    sender_username: str | None,
    msg: str,
    post_type: str,
) -> None:
    """Create a DB record before delivering the post, preventing click races."""
    await db.published_posts.update_one(
        {"post_id": post_id},
        {
            "$setOnInsert": {
                "post_id": post_id,
                "signature": signature,
                "sender_id": sender_id,
                "sender_first_name": sender_first_name,
                "sender_username": sender_username,
                "msg": msg or "",
                "type": post_type,
                "targets": [],
                "reaction_counts": dict(ZERO_COUNTS),
                "reaction_bonus": dict(ZERO_COUNTS),
                "creator_excluded": False,
                "created_at": datetime.now(timezone.utc).replace(tzinfo=None),
            }
        },
        upsert=True,
    )


async def add_published_target(db, post_id: str, target: dict) -> None:
    """Persist each successfully delivered copy of a post immediately."""
    await db.published_posts.update_one(
        {"post_id": post_id},
        {"$addToSet": {"targets": target}},
    )


async def _ensure_vote_index(db) -> None:
    collection = db.reaction_votes
    collection_key = id(collection)
    if collection_key in _INDEXED_VOTE_COLLECTIONS:
        return
    async with _INDEX_LOCK:
        if collection_key in _INDEXED_VOTE_COLLECTIONS:
            return
        await collection.create_index(
            [("post_id", 1), ("user_id", 1)],
            unique=True,
            name="uniq_post_reaction_user",
        )
        _INDEXED_VOTE_COLLECTIONS.add(collection_key)


async def _update_post_keyboards(context: ContextTypes.DEFAULT_TYPE, post: dict) -> None:
    """Refresh the displayed counters on every published copy of a post."""
    counts = get_reaction_counts(post)
    bot_username = context.bot.username
    for target in post.get("targets") or []:
        try:
            markup = build_reaction_keyboard(
                post_id=str(post.get("post_id", "")),
                signature=str(post.get("signature", "User")),
                bot_username=bot_username,
                group_id=int(target["chat_id"]),
                counts=counts,
            )
            await context.bot.edit_message_reply_markup(
                chat_id=int(target["chat_id"]),
                message_id=int(target["msg_id"]),
                reply_markup=markup,
            )
        except Exception as exc:
            # One deleted/uneditable copy must not block updates to other groups.
            logger.debug(
                "Could not refresh reaction keyboard for post %s target %s: %s",
                post.get("post_id"),
                target,
                exc,
            )


async def _log_creator_action(db, actor_id: int, action: str, **details) -> None:
    await db.creator_action_log.insert_one(
        {
            "actor_id": actor_id,
            "action": action,
            "details": details,
            "undone": False,
            "created_at": datetime.now(timezone.utc).replace(tzinfo=None),
        }
    )


async def reaction_button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query is None or not query.data:
        return

    parts = query.data.split(":")
    if len(parts) != 3 or parts[0] != "rx" or parts[2] not in REACTION_LABELS:
        await query.answer("Invalid reaction.", show_alert=True)
        return

    post_id, kind = parts[1], parts[2]
    user = update.effective_user
    if user is None:
        await query.answer("Unable to identify your account.", show_alert=True)
        return

    db = get_db()
    if db is None:
        await query.answer("Database unavailable. Try again later.", show_alert=True)
        return

    try:
        post = await db.published_posts.find_one({"post_id": post_id})
        if not post:
            await query.answer("This post is no longer available.", show_alert=True)
            return

        await _ensure_vote_index(db)
        vote_filter = {"post_id": post_id, "user_id": user.id}
        current = await db.reaction_votes.find_one(vote_filter)

        if current and current.get("reaction") == kind:
            deleted = await db.reaction_votes.delete_one(vote_filter)
            if deleted.deleted_count:
                await db.published_posts.update_one(
                    {"post_id": post_id},
                    {"$inc": {f"reaction_counts.{kind}": -1}},
                )
                note = f"{REACTION_LABELS[kind]} reaction removed."
            else:
                note = "Your reaction could not be changed. Try again."
        elif current:
            old_kind = current.get("reaction")
            changed = await db.reaction_votes.update_one(
                {**vote_filter, "reaction": old_kind},
                {"$set": {
                    "reaction": kind,
                    "sender_first_name": user.first_name or "Unknown user",
                    "sender_last_name": user.last_name,
                    "sender_username": user.username,
                    "updated_at": datetime.now(timezone.utc).replace(tzinfo=None),
                }},
            )
            if changed.modified_count:
                await db.published_posts.update_one(
                    {"post_id": post_id},
                    {"$inc": {
                        f"reaction_counts.{old_kind}": -1,
                        f"reaction_counts.{kind}": 1,
                    }},
                )
                note = f"Reaction changed to {REACTION_LABELS[kind]}."
            else:
                note = "Your reaction changed elsewhere. Tap again if needed."
        else:
            # The unique index ensures one vote per user per post, regardless of group copy.
            try:
                await db.reaction_votes.insert_one(
                    {
                        "post_id": post_id,
                        "user_id": user.id,
                        "reaction": kind,
                        "sender_first_name": user.first_name or "Unknown user",
                        "sender_last_name": user.last_name,
                        "sender_username": user.username,
                        "created_at": datetime.now(timezone.utc).replace(tzinfo=None),
                    }
                )
            except Exception:
                # A simultaneous tap can race to insert the same unique key. Re-read and
                # let the user retry rather than risk incrementing the counter twice.
                duplicate = await db.reaction_votes.find_one(vote_filter)
                if duplicate:
                    await query.answer("Your reaction was already recorded.")
                    return
                raise
            await db.published_posts.update_one(
                {"post_id": post_id},
                {"$inc": {f"reaction_counts.{kind}": 1}},
            )
            note = f"{REACTION_LABELS[kind]} reaction recorded."

        # Acknowledge the tap before refreshing every mirrored group message.
        # This keeps the Telegram callback responsive even when there are many targets.
        await query.answer(note)
        refreshed = await db.published_posts.find_one({"post_id": post_id})
        if refreshed:
            await _update_post_keyboards(context, refreshed)
    except Exception:
        logger.exception("Reaction callback failed for post %s", post_id)
        try:
            await query.answer("Reaction failed. Please try again.", show_alert=True)
        except Exception:
            pass


async def add_reaction_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Creator-only bonus count: /add_reaction <1|2|3> <postid>."""
    user = update.effective_user
    if not _is_creator(user.id if user else None):
        await update.effective_message.reply_text("⛔ This command is restricted to the Creator.")
        return

    if len(context.args) != 2 or context.args[0] not in REACTIONS:
        await update.effective_message.reply_text(
            "Usage:\n"
            "`/add_reaction 1 <postid>` — ❤️ Love +1\n"
            "`/add_reaction 2 <postid>` — 🔥 Fire +1\n"
            "`/add_reaction 3 <postid>` — 💀 Skull +1",
            parse_mode=ParseMode.MARKDOWN,
        )
        return

    number, post_id = context.args
    kind, emoji = REACTIONS[number]
    db = get_db()
    if db is None:
        await update.effective_message.reply_text("Database unavailable.")
        return

    post = await db.published_posts.find_one({"post_id": post_id})
    if not post:
        await update.effective_message.reply_text(
            f"Post ID <code>{html.escape(post_id)}</code> not found.",
            parse_mode=ParseMode.HTML,
        )
        return

    old_bonus = _nonnegative_int((post.get("reaction_bonus") or {}).get(kind))
    await db.published_posts.update_one(
        {"post_id": post_id},
        {"$inc": {f"reaction_bonus.{kind}": 1}},
    )
    await _log_creator_action(
        db,
        user.id,
        "add_reaction",
        post_id=post_id,
        reaction=kind,
        delta=1,
        old_bonus=old_bonus,
    )
    refreshed = await db.published_posts.find_one({"post_id": post_id})
    if refreshed:
        await _update_post_keyboards(context, refreshed)
        counts = get_reaction_counts(refreshed)
        await update.effective_message.reply_text(
            f"✅ Added {emoji} to <code>{html.escape(post_id)}</code>.\n"
            f"❤️ {counts['love']}  🔥 {counts['fire']}  💀 {counts['skull']}",
            parse_mode=ParseMode.HTML,
        )


async def _reaction_voter_identity(db, context, vote: dict, user_cache: dict[int, dict]) -> tuple[int, str]:
    """Return a log-group-style linked display name and username for a voter.

    Current votes store the profile snapshot. For older votes, try user_settings and
    then Telegram getChat so the /whois output can still show a linked name where possible.
    """
    try:
        user_id = int(vote.get("user_id"))
    except (TypeError, ValueError):
        user_id = 0

    info = dict(user_cache.get(user_id) or {})
    first_name = (
        vote.get("sender_first_name")
        or vote.get("first_name")
        or info.get("sender_first_name")
        or info.get("first_name")
    )
    last_name = vote.get("sender_last_name") or vote.get("last_name") or info.get("last_name")
    username = (
        vote.get("sender_username")
        or vote.get("username")
        or info.get("sender_username")
        or info.get("username")
        or info.get("tg_username")
        or info.get("telegram_username")
    )

    if (not first_name or not username) and user_id:
        # Old vote entries don't include a profile snapshot. Use cached bot-known data first.
        try:
            user_doc = await db.user_settings.find_one({"user_id": user_id})
        except Exception:
            user_doc = None
        if user_doc:
            first_name = first_name or user_doc.get("sender_first_name") or user_doc.get("first_name")
            last_name = last_name or user_doc.get("last_name")
            username = (
                username
                or user_doc.get("sender_username")
                or user_doc.get("username")
                or user_doc.get("tg_username")
                or user_doc.get("telegram_username")
            )

    # This fallback is useful for older vote rows; unavailable profiles are normal for some users.
    if (not first_name or not username) and user_id:
        try:
            chat = await context.bot.get_chat(user_id)
            first_name = first_name or getattr(chat, "first_name", None)
            last_name = last_name or getattr(chat, "last_name", None)
            username = username or getattr(chat, "username", None)
        except Exception:
            pass

    first_name = str(first_name or "Unknown user")
    full_name = " ".join(part for part in (first_name, str(last_name or "")) if part).strip()
    username = str(username).lstrip("@") if username else ""

    # Reuse the same identity formatter as Master Log, which renders a tg:// link.
    log_record = {
        "sender_id": user_id,
        "sender_first_name": full_name,
        "sender_username": username or None,
    }
    try:
        linked_name = get_safe_user_link(log_record)
    except Exception:
        linked_name = f'<a href="tg://user?id={user_id}">{html.escape(full_name)}</a>'

    # Guarantee the name is linked even if a legacy helper version formats only plain names.
    if "tg://user?id=" not in linked_name and user_id:
        linked_name = f'<a href="tg://user?id={user_id}">{html.escape(full_name)}</a>'

    # Show the username explicitly; older helper versions may not append it itself.
    if username and f"@{html.escape(username)}" not in linked_name:
        linked_name += f" (@{html.escape(username)})"
    elif not username:
        linked_name += " (username မရှိပါ)"

    user_cache[user_id] = {
        "sender_first_name": first_name,
        "last_name": last_name,
        "sender_username": username or None,
    }
    return user_id, linked_name


async def whois_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Creator-only listing of reaction voters with Master Log-style user identities."""
    user = update.effective_user
    if not _is_creator(user.id if user else None):
        await update.effective_message.reply_text("⛔ This command is restricted to the Creator.")
        return
    if len(context.args) != 1:
        await update.effective_message.reply_text("Usage: /whois <post_id>")
        return

    post_id = context.args[0]
    db = get_db()
    if db is None:
        await update.effective_message.reply_text("Database unavailable.")
        return
    post = await db.published_posts.find_one({"post_id": post_id})
    if not post:
        await update.effective_message.reply_text(
            f"Post ID <code>{html.escape(post_id)}</code> not found.",
            parse_mode=ParseMode.HTML,
        )
        return

    try:
        await _ensure_vote_index(db)
        votes = await db.reaction_votes.find({"post_id": post_id}).sort("user_id", 1).to_list(length=None)
    except Exception:
        logger.exception("Could not retrieve reaction voters for %s", post_id)
        await update.effective_message.reply_text("Could not read reaction records.")
        return

    groups: dict[str, list[dict]] = defaultdict(list)
    for vote in votes:
        groups[str(vote.get("reaction", "unknown"))].append(vote)

    counts = get_reaction_counts(post)
    lines = [
        f"🧾 <b>WHO REACTED · {html.escape(post_id)}</b>",
        "<i>Actual voters only; Creator-added bonus counts do not map to user identities.</i>",
        f"Total visible counts: ❤️ {counts['love']} | 🔥 {counts['fire']} | 💀 {counts['skull']}",
    ]
    user_cache: dict[int, dict] = {}
    for kind in ("love", "fire", "skull"):
        reaction_votes = groups.get(kind, [])
        lines.append(f"\n<b>{REACTION_LABELS[kind]} · {len(reaction_votes)} voter(s)</b>")
        if not reaction_votes:
            lines.append("• None")
            continue
        for vote in reaction_votes:
            _, identity = await _reaction_voter_identity(db, context, vote, user_cache)
            lines.append(f"• {identity}")

    # Chunk only between complete lines so HTML links are never split across Telegram messages.
    chunks: list[str] = []
    current_lines: list[str] = []
    current_length = 0
    for line in lines:
        size = len(line) + 1
        if current_lines and current_length + size > 3500:
            chunks.append("\n".join(current_lines))
            current_lines = []
            current_length = 0
        current_lines.append(line)
        current_length += size
    if current_lines:
        chunks.append("\n".join(current_lines))

    for chunk in chunks:
        await update.effective_message.reply_text(
            chunk,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )


def _post_score(post: dict) -> int:
    return sum(get_reaction_counts(post).values())


def _post_preview(post: dict, limit: int = 280) -> str:
    text = " ".join(str(post.get("msg") or "").split())
    if len(text) <= limit:
        return text
    excerpt = text[:limit]
    if " " in excerpt:
        excerpt = excerpt.rsplit(" ", 1)[0]
    return excerpt.rstrip() + "…"


def _rank_posts(posts: list[dict]) -> list[dict]:
    """Apply creator overrides while preserving organic score order otherwise."""
    eligible = [p for p in posts if not p.get("creator_excluded", False)]
    natural = [p for p in eligible if not isinstance(p.get("creator_rank"), int)]
    natural.sort(key=lambda p: (-_post_score(p), str(p.get("post_id", ""))))
    fixed = [p for p in eligible if isinstance(p.get("creator_rank"), int)]
    fixed.sort(key=lambda p: (p["creator_rank"], -_post_score(p), str(p.get("post_id", ""))))
    ranked = natural
    for post in fixed:
        position = max(0, min(int(post["creator_rank"]) - 1, len(ranked)))
        ranked.insert(position, post)
    return ranked


def _yangon_week_window(now: datetime | None = None) -> tuple[datetime, datetime, str]:
    local_now = now.astimezone(YANGON_TZ) if now else datetime.now(YANGON_TZ)
    monday = local_now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=local_now.weekday())
    next_monday = monday + timedelta(days=7)
    start_utc = monday.astimezone(timezone.utc).replace(tzinfo=None)
    end_utc = next_monday.astimezone(timezone.utc).replace(tzinfo=None)
    return start_utc, end_utc, monday.date().isoformat()


async def _get_current_week_posts(db) -> tuple[list[dict], str]:
    start_utc, end_utc, week_key = _yangon_week_window()
    docs = await db.published_posts.find(
        {"created_at": {"$gte": start_utc, "$lt": end_utc}}
    ).to_list(length=None)
    return _rank_posts(docs), week_key


def _creator_picks(posts: list[dict]) -> list[dict]:
    return sorted(
        [p for p in posts if isinstance(p.get("creator_rank"), int) and not p.get("creator_excluded", False)],
        key=lambda p: (int(p.get("creator_rank", 999)), -_post_score(p)),
    )


def _near_miss_posts(ranked: list[dict]) -> list[tuple[dict, int]]:
    if len(ranked) < 3:
        return []
    third_score = _post_score(ranked[2])
    result = []
    for post in ranked[3:6]:
        to_pass = max(1, third_score - _post_score(post) + 1)
        if to_pass <= 5:
            result.append((post, to_pass))
    return result


def _score_line(post: dict, rank: int, preview_limit: int = 280) -> str:
    counts = get_reaction_counts(post)
    return (
        f"{rank}. <b>{html.escape(str(post.get('post_id', 'unknown')))}</b> — "
        f"{_post_score(post)} reactions "
        f"(❤️ {counts['love']} · 🔥 {counts['fire']} · 💀 {counts['skull']})\n"
        f"<i>{html.escape(_post_preview(post, preview_limit) or '[No text]')}</i>"
    )


async def _post_link_for_chat(context: ContextTypes.DEFAULT_TYPE, post: dict, chat_id: int) -> str | None:
    targets = post.get("targets") or []
    target = next((t for t in targets if int(t.get("chat_id", 0)) == int(chat_id)), None)
    if target is None and targets:
        target = targets[0]
    if not target:
        return None
    try:
        chat = await context.bot.get_chat(int(target["chat_id"]))
        message_id = int(target["msg_id"])
        username = getattr(chat, "username", None)
        if username:
            return f"https://t.me/{username}/{message_id}"
        text_chat_id = str(int(target["chat_id"]))
        if text_chat_id.startswith("-100"):
            return f"https://t.me/c/{text_chat_id[4:]}/{message_id}"
    except Exception as exc:
        logger.debug("Could not create link for post %s: %s", post.get("post_id"), exc)
    return None


async def _render_weekly_recap(context: ContextTypes.DEFAULT_TYPE, ranked: list[dict], chat_id: int) -> list[str]:
    top_three = ranked[:3]
    top_ids = {str(p.get("post_id")) for p in top_three}
    picks = [p for p in _creator_picks(ranked) if str(p.get("post_id")) not in top_ids][:3]
    heading = "🏆 <b>WEEKLY TOP 3 · PLUMBER SATELLITE</b>"
    sections = []
    if not ranked:
        sections.append("ဒီအပတ်အတွက် Post မရှိသေးပါ။")
    else:
        for index, post in enumerate(top_three, 1):
            parts = [_score_line(post, index, preview_limit=280)]
            link = await _post_link_for_chat(context, post, chat_id)
            if link:
                parts.append(f'<a href="{html.escape(link, quote=True)}">Open original post</a>')
            sections.append("\n".join(parts))
    if picks:
        sections.append("🌟 <b>CREATOR'S PICKS</b>")
        for post in picks:
            rank = int(post.get("creator_rank", 0))
            parts = [_score_line(post, rank or 0, preview_limit=100)]
            link = await _post_link_for_chat(context, post, chat_id)
            if link:
                parts.append(f'<a href="{html.escape(link, quote=True)}">Open original post</a>')
            sections.append("\n".join(parts))
    footer = "<i>Counts include user votes and separately recorded Creator-added bonus reactions.</i>"

    # Pack whole post sections into Telegram-sized messages; never slice escaped HTML.
    messages = []
    current = heading
    for section in sections:
        candidate = current + "\n\n" + section + "\n\n" + footer
        if current != heading and len(candidate) > 3800:
            messages.append(current + "\n\n" + footer)
            current = heading + " <i>(continued)</i>"
        current += "\n\n" + section
    messages.append(current + "\n\n" + footer)
    return messages


async def weekly_trending_job(context: ContextTypes.DEFAULT_TYPE):
    """Sunday 20:00 Yangon: publish Top 3 recap to groups containing posts."""
    db = get_db()
    if db is None:
        logger.error("Weekly trending skipped: database unavailable")
        return

    ranked, week_key = await _get_current_week_posts(db)
    event_id = f"weekly_recap:{week_key}"
    try:
        await db.creator_scheduled_events.insert_one(
            {"_id": event_id, "status": "running", "created_at": _utc_now_naive()}
        )
    except Exception:
        # An event with this week key already exists; avoid duplicate recaps.
        existing = await db.creator_scheduled_events.find_one({"_id": event_id})
        if existing:
            return
        logger.exception("Could not claim weekly recap event")
        return

    chat_ids = sorted({int(t["chat_id"]) for p in ranked for t in (p.get("targets") or []) if t.get("chat_id")})
    sent = 0
    for chat_id in chat_ids:
        try:
            recap_messages = await _render_weekly_recap(context, ranked, chat_id)
            for text in recap_messages:
                await context.bot.send_message(
                    chat_id=chat_id,
                    text=text,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                )
                sent += 1
        except Exception:
            logger.exception("Could not send weekly recap to chat %s", chat_id)

    await db.creator_scheduled_events.update_one(
        {"_id": event_id},
        {"$set": {"status": "complete", "sent_count": sent, "completed_at": _utc_now_naive()}},
    )


async def near_miss_job(context: ContextTypes.DEFAULT_TYPE):
    """Saturday 20:00 Yangon: alert each eligible author at most once that week."""
    db = get_db()
    if db is None:
        logger.error("Near-miss alert skipped: database unavailable")
        return

    ranked, week_key = await _get_current_week_posts(db)
    candidates = _near_miss_posts(ranked)
    by_user: dict[int, list[tuple[dict, int]]] = defaultdict(list)
    for post, gap in candidates:
        sender_id = post.get("sender_id")
        if sender_id is not None:
            try:
                by_user[int(sender_id)].append((post, gap))
            except (TypeError, ValueError):
                continue

    for user_id, own_posts in by_user.items():
        alert_id = f"near_miss:{week_key}:{user_id}"
        try:
            await db.creator_scheduled_events.insert_one(
                {
                    "_id": alert_id,
                    "status": "attempted",
                    "user_id": user_id,
                    "created_at": _utc_now_naive(),
                }
            )
        except Exception:
            # A prior attempt this week has already reserved this user's alert.
            continue

        lines = [
            "🔥 <b>NEAR-MISS ALERT</b>",
            "သင့် Post က Weekly Top 3 နားကို ရောက်နေပါတယ်။ ဒီအချက်အလက်က Saturday 8 PM snapshot ဖြစ်ပြီး နံပါတ်တွေ ပြောင်းနိုင်ပါတယ်။",
            "",
        ]
        for post, gap in own_posts:
            lines.append(
                f"• Post <code>{html.escape(str(post.get('post_id', '')))}</code> — "
                f"လက်ရှိ #{ranked.index(post) + 1}, {_post_score(post)} reactions; "
                f"Top 3 ကို ကျော်ဖို့ ခန့်မှန်း {gap} reaction ထပ်လိုနိုင်ပါတယ်။"
            )
            lines.append(f"<i>{html.escape(_post_preview(post, 180))}</i>")
        try:
            await context.bot.send_message(user_id, "\n".join(lines), parse_mode=ParseMode.HTML)
            await db.creator_scheduled_events.update_one(
                {"_id": alert_id}, {"$set": {"status": "sent", "sent_at": _utc_now_naive()}}
            )
        except Exception as exc:
            logger.info("Near-miss DM to user %s failed: %s", user_id, exc)
            await db.creator_scheduled_events.update_one(
                {"_id": alert_id}, {"$set": {"status": "failed", "error": str(exc)[:300]}}
            )


async def weekly_preview_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not _is_creator(user.id if user else None):
        await update.effective_message.reply_text("⛔ This command is restricted to the Creator.")
        return
    db = get_db()
    if db is None:
        await update.effective_message.reply_text("Database unavailable.")
        return

    ranked, week_key = await _get_current_week_posts(db)
    picks = _creator_picks(ranked)
    near = _near_miss_posts(ranked)
    lines = [f"🧪 <b>WEEKLY PREVIEW · {week_key}</b>", "", "<b>TOP 3</b>"]
    if ranked:
        for i, post in enumerate(ranked[:3], 1):
            text = str(post.get("msg") or "")
            flags = []
            if len(text) > 1000:
                flags.append("long text; review manually")
            if not text.strip():
                flags.append("empty text")
            line = _score_line(post, i) + f"\nLength: {len(text)} chars"
            if flags:
                line += "\n⚠️ " + ", ".join(flags)
            lines.append(line)
    else:
        lines.append("No posts in this week's date window.")

    lines.extend(["", "<b>CREATOR'S PICKS</b>"])
    lines.extend([f"• {html.escape(str(p.get('post_id')))} (forced rank {p.get('creator_rank')})" for p in picks[:5]] or ["None"])
    lines.extend(["", "<b>NEAR-MISS CANDIDATES (≤5 reactions to pass Top 3)</b>"])
    lines.extend([
        f"• {html.escape(str(p.get('post_id')))} — rank {ranked.index(p) + 1}, +{gap} needed"
        for p, gap in near
    ] or ["None"])
    excluded = await db.published_posts.count_documents({"created_at": {"$gte": _yangon_week_window()[0], "$lt": _yangon_week_window()[1]}, "creator_excluded": True})
    lines.extend(["", f"Excluded posts this week: {excluded}", "Moderation checks are limited to empty/long-text flags; there is no automatic content moderation rule configured here."])
    # Split only between lines so a chunk never cuts through an HTML tag/entity.
    chunks = []
    current_lines = []
    current_length = 0
    for line in lines:
        line_length = len(line) + 1
        if current_lines and current_length + line_length > 3500:
            chunks.append("\n".join(current_lines))
            current_lines = []
            current_length = 0
        current_lines.append(line)
        current_length += line_length
    if current_lines:
        chunks.append("\n".join(current_lines))
    for chunk in chunks:
        await update.effective_message.reply_text(chunk, parse_mode=ParseMode.HTML)


async def rig_trending_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Creator override: /rig_trending <post_id> <rank|exclude|clear>."""
    user = update.effective_user
    if not _is_creator(user.id if user else None):
        await update.effective_message.reply_text("⛔ This command is restricted to the Creator.")
        return
    if len(context.args) != 2:
        await update.effective_message.reply_text(
            "Usage:\n/rig_trending <post_id> <rank 1-100>\n/rig_trending <post_id> exclude\n/rig_trending <post_id> clear"
        )
        return

    post_id, value = context.args[0], context.args[1].lower()
    db = get_db()
    if db is None:
        await update.effective_message.reply_text("Database unavailable.")
        return
    post = await db.published_posts.find_one({"post_id": post_id})
    if not post:
        await update.effective_message.reply_text(f"Post ID {post_id} not found.")
        return

    old_state = {
        "creator_rank_present": "creator_rank" in post,
        "creator_rank": post.get("creator_rank"),
        "creator_excluded_present": "creator_excluded" in post,
        "creator_excluded": post.get("creator_excluded"),
    }
    if value == "exclude":
        update_doc = {"$set": {"creator_excluded": True}, "$unset": {"creator_rank": ""}}
        description = "excluded from weekly ranking"
    elif value == "clear":
        update_doc = {"$unset": {"creator_rank": "", "creator_excluded": ""}}
        description = "creator override cleared"
    else:
        try:
            rank = int(value)
        except ValueError:
            rank = 0
        if not 1 <= rank <= 100:
            await update.effective_message.reply_text("Rank must be an integer from 1 to 100, or `exclude`/`clear`.", parse_mode=ParseMode.MARKDOWN)
            return
        update_doc = {"$set": {"creator_rank": rank, "creator_excluded": False}}
        description = f"forced rank #{rank}"

    await db.published_posts.update_one({"post_id": post_id}, update_doc)
    await _log_creator_action(db, user.id, "rig_trending", post_id=post_id, old_state=old_state)
    await update.effective_message.reply_text(f"✅ Post {post_id}: {description}.")


async def fake_reply_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Creator-added seeded reply, explicitly disclosed as not a real-user reply."""
    user = update.effective_user
    if not _is_creator(user.id if user else None):
        await update.effective_message.reply_text("⛔ This command is restricted to the Creator.")
        return
    if len(context.args) < 3:
        await update.effective_message.reply_text("Usage: /fake_reply <post_id> <emoji_or_alias> <text>")
        return

    post_id, alias = context.args[0], context.args[1]
    text = " ".join(context.args[2:]).strip()
    if not text:
        await update.effective_message.reply_text("Reply text cannot be empty.")
        return
    db = get_db()
    if db is None:
        await update.effective_message.reply_text("Database unavailable.")
        return
    post = await db.published_posts.find_one({"post_id": post_id})
    if not post:
        await update.effective_message.reply_text(f"Post ID {post_id} not found.")
        return

    sent_targets = []
    reply_text = (
        "🧪 <b>Creator-added reply</b>\n\n"
        f"<pre>{html.escape(text)}</pre>\n\n"
        f"— {html.escape(alias)} <i>(seeded by Creator; not a real-user attribution)</i>"
    )
    for target in post.get("targets") or []:
        try:
            message = await context.bot.send_message(
                chat_id=int(target["chat_id"]),
                text=reply_text,
                reply_to_message_id=int(target["msg_id"]),
                parse_mode=ParseMode.HTML,
            )
            sent_targets.append({"chat_id": int(target["chat_id"]), "msg_id": message.message_id})
        except Exception as exc:
            logger.info("Seeded reply failed for target %s: %s", target, exc)
    await _log_creator_action(
        db,
        user.id,
        "fake_reply",
        post_id=post_id,
        targets=sent_targets,
    )
    await update.effective_message.reply_text(
        f"✅ Disclosed Creator-added reply sent to {len(sent_targets)} target(s)."
    )


async def creator_undo_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Undo the Creator's most recent supported action."""
    user = update.effective_user
    if not _is_creator(user.id if user else None):
        await update.effective_message.reply_text("⛔ This command is restricted to the Creator.")
        return
    db = get_db()
    if db is None:
        await update.effective_message.reply_text("Database unavailable.")
        return

    action = await db.creator_action_log.find_one(
        {"actor_id": user.id, "undone": {"$ne": True}}, sort=[("_id", -1)]
    )
    if not action:
        await update.effective_message.reply_text("Nothing to undo.")
        return

    details = action.get("details") or {}
    action_type = action.get("action")
    if action_type == "add_reaction":
        post_id = details["post_id"]
        kind = details["reaction"]
        post = await db.published_posts.find_one({"post_id": post_id})
        if not post:
            await update.effective_message.reply_text("Cannot undo: post was not found.")
            return
        current = _nonnegative_int((post.get("reaction_bonus") or {}).get(kind))
        if current <= 0:
            await update.effective_message.reply_text("Cannot undo: no Creator-added count remains to decrement.")
            return
        await db.published_posts.update_one({"post_id": post_id}, {"$inc": {f"reaction_bonus.{kind}": -1}})
        refreshed = await db.published_posts.find_one({"post_id": post_id})
        if refreshed:
            await _update_post_keyboards(context, refreshed)
    elif action_type == "rig_trending":
        post_id = details["post_id"]
        old_state = details.get("old_state") or {}
        set_fields = {}
        unset_fields = {}
        for field in ("creator_rank", "creator_excluded"):
            present_key = f"{field}_present"
            if old_state.get(present_key):
                set_fields[field] = old_state.get(field)
            else:
                unset_fields[field] = ""
        update_doc = {}
        if set_fields:
            update_doc["$set"] = set_fields
        if unset_fields:
            update_doc["$unset"] = unset_fields
        await db.published_posts.update_one({"post_id": post_id}, update_doc)
    elif action_type == "fake_reply":
        failed = 0
        for target in details.get("targets") or []:
            try:
                await context.bot.delete_message(
                    chat_id=int(target["chat_id"]),
                    message_id=int(target["msg_id"]),
                )
            except Exception:
                failed += 1
        if failed:
            await update.effective_message.reply_text(
                f"⚠️ Attempted to delete all seeded replies; {failed} could not be deleted (permissions/age may prevent it)."
            )
    else:
        await update.effective_message.reply_text(f"Undo not supported for action: {action_type}")
        return

    await db.creator_action_log.update_one({"_id": action["_id"]}, {"$set": {"undone": True, "undone_at": _utc_now_naive()}})
    await update.effective_message.reply_text(f"✅ Undid the most recent action: {action_type}.")


def setup_reaction_jobs(application) -> None:
    """Register Saturday near-miss and Sunday recap at 20:00 Yangon time."""
    job_queue = getattr(application, "job_queue", None)
    if job_queue is None:
        logger.warning(
            "JobQueue unavailable; install python-telegram-bot[job-queue] to enable scheduled reaction jobs."
        )
        return

    run_time = time(hour=20, minute=0, tzinfo=YANGON_TZ)
    if not any(job.name == "plumber_near_miss_weekly" for job in job_queue.jobs()):
        job_queue.run_daily(
            near_miss_job,
            time=run_time,
            days=(6,),  # python-telegram-bot weekday convention: Saturday = 6
            name="plumber_near_miss_weekly",
        )
    if not any(job.name == "plumber_weekly_trending" for job in job_queue.jobs()):
        job_queue.run_daily(
            weekly_trending_job,
            time=run_time,
            days=(0,),  # Sunday = 0
            name="plumber_weekly_trending",
        )
