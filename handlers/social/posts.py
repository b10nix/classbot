import uuid
import logging
import asyncio
import html
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes, ConversationHandler
from telegram.constants import ParseMode
from database.db import get_db

from utils.constants import OWNER_ID, LOG_GROUP_ID, FOOTER
from utils.states import State
from utils.helpers import (
    get_mm_time, 
    schedule_delete, 
    build_target_keyboard, 
    get_user_identity, 
    get_safe_user_link, 
    get_allowed_groups,
    get_group_name
)
from utils.security import (
    check_daily_limit, 
    increment_daily_limit, 
    check_user_cooldown, 
    update_user_cooldown, 
    show_cooldown_warning
)
from .reactions import (
    build_reaction_keyboard,
    create_published_post_record,
    add_published_target,
)

logger = logging.getLogger(__name__)

async def enforce_private_chat_and_membership(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """
    Validates class group membership and ensures interaction only occurs in private chat (DM).
    If invoked in a public group, warns the user and schedules deletion of both the command 
    and the bot response within 10 seconds.
    """
    user_id = update.effective_user.id
    chat = update.effective_chat
    
    # 1. Class Group Member Authorization Check
    allowed_groups = await get_allowed_groups(user_id, context)
    if not allowed_groups:
        denied_msg = await update.message.reply_text(
            "⛔ <b>Access Denied:</b> ဤ Feature ကို Class Group Member များသာ အသုံးပြုခွင့်ရှိပါသည်။", 
            parse_mode=ParseMode.HTML
        )
        if chat.type != 'private':
            schedule_delete(context, chat.id, update.message.message_id, 10)
            schedule_delete(context, chat.id, denied_msg.message_id, 10)
        return False

    # 2. Private Chat (DM) Enforcement
    if chat.type != 'private':
        bot_username = context.bot.username
        dm_link = f"https://t.me/{bot_username}"
        warn_text = (
            f"⚠️ ဤ Command ကို Bot ၏ DM (Private Chat) တွင်သာ အသုံးပြုနိုင်ပါသည်။\n"
            f"👉 <a href='{dm_link}'>ဒီနေရာကိုနှိပ်၍ DM တွင် စတင်ပါ</a>"
        )
        warn_msg = await update.message.reply_text(
            warn_text, 
            parse_mode=ParseMode.HTML, 
            disable_web_page_preview=True
        )
        # Delete both user command and warning notification within 10 seconds
        schedule_delete(context, chat.id, update.message.message_id, 10)
        schedule_delete(context, chat.id, warn_msg.message_id, 10)
        return False

    return True


async def _check_posting_gates(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Enforce DM + membership, daily limit, and cooldown checks for social posting."""
    if not await enforce_private_chat_and_membership(update, context):
        return False

    user_id = update.effective_user.id
    daily_ok, limit_count = await check_daily_limit(user_id)
    if not daily_ok:
        warn = await update.message.reply_text(
            f"🚫 <b>DAILY LIMIT REACHED</b>\n\nယနေ့အတွက် သတ်မှတ်ထားသော ကန့်သတ်ချက် (<b>{limit_count}</b> ခု) ပြည့်သွားပါပြီ။",
            parse_mode=ParseMode.HTML,
        )
        schedule_delete(context, update.effective_chat.id, warn.message_id, 15)
        return False

    remain_sec = await check_user_cooldown(user_id)
    if remain_sec > 0:
        await show_cooldown_warning(update, remain_sec, context)
        return False

    return True


async def _resolve_target_destination(
    user_id: int, context: ContextTypes.DEFAULT_TYPE, target: str
) -> tuple[list[int], str] | tuple[None, None]:
    """Validate target group selection against the user's allowed groups."""
    allowed_groups = await get_allowed_groups(user_id, context)
    if target == "all":
        return allowed_groups, "All Class Groups"
    try:
        gid = int(target)
    except ValueError:
        return None, None
    if gid not in allowed_groups:
        return None, None
    target_name = await get_group_name(context.bot, gid)
    return [gid], target_name


async def _submit_pending_confession(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    target: str,
    msg: str,
    post_type: str,
    custom_name: str | None = None,
) -> None:
    """Persist a pending confession and notify master log + approvers."""
    query = update.callback_query
    chat_id = query.message.chat_id
    msg_id = query.message.message_id
    user = update.effective_user
    user_id = user.id

    await context.bot.edit_message_text(
        chat_id=chat_id,
        message_id=msg_id,
        text="<pre>🤖 AI ဖြင့် စစ်ဆေးနေပါသည်... [■■■■■]</pre>",
        parse_mode=ParseMode.HTML,
    )
    await asyncio.sleep(0.5)

    db = get_db()
    if db is None:
        await query.edit_message_text("<pre>❌ Error: Database Unavailable</pre>", parse_mode=ParseMode.HTML)
        schedule_delete(context, chat_id, msg_id, 5)
        return

    target_ids, target_name = await _resolve_target_destination(user_id, context, target)
    if target_ids is None:
        await query.edit_message_text("<pre>⛔ Access Denied: Invalid target group.</pre>", parse_mode=ParseMode.HTML)
        schedule_delete(context, chat_id, msg_id, 5)
        return

    safe_target_name = html.escape(target_name)
    post_id = str(uuid.uuid4())[:8]
    log_id = f"LOG #{post_id[:5].upper()}"
    admin_msgs = []
    log_msg_id = None
    display_user = get_safe_user_link(user)

    if LOG_GROUP_ID != 0:
        header = "CONFESSION (CUSTOM)" if post_type == "confess_custom" else "CONFESSION (ANON)"
        identity_line = f"🎭 {html.escape(custom_name or 'Anonymous')}" if post_type == "confess_custom" else "🎭 Anonymous"
        log_txt = (
            f"🟡 <b>{log_id} • {header}</b>\n\n"
            f"👤 {display_user}\n"
            f"🆔 <code>{user_id}</code>\n"
            f"📌 <b>Post ID:</b> <code>{post_id}</code>\n\n"
            f"{identity_line}\n"
            f"🎯 {safe_target_name}\n"
            f"🕒 {get_mm_time()}\n\n"
            f"━━━━━━━━━━━━━━━━━━\n\n"
            f"{html.escape(msg)}\n\n"
            f"━━━━━━━━━━━━━━━━━━\n\n"
            f"⏳ <i>Pending Review...</i>"
        )
        try:
            log_m = await context.bot.send_message(LOG_GROUP_ID, text=log_txt, parse_mode=ParseMode.HTML)
            log_msg_id = log_m.message_id
        except Exception as e:
            logger.error(f"Failed to send log to LOG_GROUP_ID: {e}")

    approvers = await db.approvers.find({}).to_list(length=None)
    approver_ids = [a['user_id'] for a in approvers if a.get('user_id') is not None]
    if OWNER_ID and OWNER_ID not in approver_ids:
        approver_ids.append(OWNER_ID)

    identity = await get_user_identity(user_id)
    if post_type == "confess_custom":
        dm_txt = (
            f"🚨 <b>PENDING CONFESSION (CUSTOM)</b>\n"
            f"👤 <b>Sender:</b> {identity}\n"
            f"🎯 <b>Target:</b> {safe_target_name}\n"
            f"🎭 <b>Signature:</b> {html.escape(custom_name or 'Anonymous')}\n\n"
            f"📝 <b>Message:</b>\n"
            f"<pre>{html.escape(msg)}</pre>"
        )
    else:
        dm_txt = (
            f"🚨 <b>PENDING CONFESSION</b>\n"
            f"👤 <b>Sender:</b> {identity}\n"
            f"🎯 <b>Target:</b> {safe_target_name}\n\n"
            f"📝 <b>Message:</b>\n"
            f"<pre>{html.escape(msg)}</pre>"
        )
    kb = [[
        InlineKeyboardButton("✅ APPROVE", callback_data=f"aprv_{post_id}"),
        InlineKeyboardButton("❌ REJECT", callback_data=f"rjct_{post_id}"),
    ]]

    for adm_id in approver_ids:
        try:
            m = await context.bot.send_message(
                adm_id, text=dm_txt, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML
            )
            admin_msgs.append({"chat_id": adm_id, "msg_id": m.message_id})
        except Exception:
            pass

    pending_doc = {
        "post_id": post_id,
        "type": post_type,
        "msg": msg,
        "target": target,
        "sender_id": user_id,
        "sender_first_name": user.first_name or "User",
        "sender_username": user.username,
        "time": get_mm_time(),
        "admin_msgs": admin_msgs,
        "log_msg_id": log_msg_id,
    }
    if post_type == "confess_custom":
        pending_doc["name"] = custom_name or "Anonymous"
    await db.pending_posts.insert_one(pending_doc)

    await update_user_cooldown(user_id)
    await increment_daily_limit(user_id)

    await context.bot.edit_message_text(
        chat_id=chat_id,
        message_id=msg_id,
        text="<pre>✅ AI အကဲဖြတ်မှု အောင်မြင်ပါသည်။ Admin ထံသို့ ပို့ပြီးပါပြီ။</pre>",
        parse_mode=ParseMode.HTML,
    )
    schedule_delete(context, chat_id, msg_id, 7)


# ================= ANONYMOUS CONFESSION (/confess1) =================
async def confess_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _check_posting_gates(update, context):
        return ConversationHandler.END

    kb = [[InlineKeyboardButton("❌ Cancel", callback_data="cancel_confess")]]
    prompt = await update.message.reply_text(
        "<b>🕵️ ANONYMOUS CONFESSION</b>\n<pre>Enter your message (Identity Hidden):</pre>",
        reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML
    )
    context.user_data['prompt_msg_id'] = prompt.message_id
    return State.CONFESS_MSG

async def confess_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['msg'] = update.message.text

    try:
        await context.bot.delete_message(chat_id=update.effective_chat.id, message_id=context.user_data.get('prompt_msg_id'))
    except Exception:
        pass

    markup = await build_target_keyboard(update.effective_user.id, context, "send_confess", "cancel_confess")
    await update.message.reply_text(
        f"<b>📝 VERIFY & SELECT TARGET</b>\n<pre>{html.escape(update.message.text)}</pre>",
        reply_markup=markup, parse_mode=ParseMode.HTML
    )
    return State.CONFESS_CONFIRM

async def confess_action(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    try:
        if query.data.startswith("send_confess_"):
            target = query.data[len("send_confess_"):]
            msg = context.user_data.get('msg', '')
            await _submit_pending_confession(
                update, context, target=target, msg=msg, post_type="confess_anon"
            )
        else:
            await query.edit_message_text("<pre>🚫 ABORTED.</pre>", parse_mode=ParseMode.HTML)
            schedule_delete(context, query.message.chat_id, query.message.message_id, 3)

    except Exception as e:
        logger.error(f"Error in confess_action: {e}")
        await query.edit_message_text("<pre>❌ Error: System Issue</pre>", parse_mode=ParseMode.HTML)
        schedule_delete(context, query.message.chat_id, query.message.message_id, 5)

    return ConversationHandler.END


# ================= CUSTOM CONFESSION (/confess) =================
async def c1_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _check_posting_gates(update, context):
        return ConversationHandler.END

    kb = [[InlineKeyboardButton("❌ Cancel", callback_data="cancel_c1")]]
    prompt = await update.message.reply_text(
        "<b>🎭 CONFESSION SYSTEM (NAME REQUIRED)</b>\n<pre>Enter your confession message:</pre>",
        reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML
    )
    context.user_data['prompt_msg_id'] = prompt.message_id
    return State.C1_MSG

async def c1_receive_msg(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['c1_msg'] = update.message.text

    try:
        await context.bot.delete_message(chat_id=update.effective_chat.id, message_id=context.user_data.get('prompt_msg_id'))
    except Exception:
        pass

    kb = [[InlineKeyboardButton("❌ Cancel", callback_data="cancel_c1")]]
    prompt = await update.message.reply_text(
        "<b>✍️ SIGNATURE</b>\n<pre>Enter the name/signature you want to show (e.g. Ben):</pre>",
        reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML
    )
    context.user_data['prompt_msg_id'] = prompt.message_id
    return State.C1_NAME

async def c1_receive_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['c1_name'] = update.message.text

    try:
        await context.bot.delete_message(chat_id=update.effective_chat.id, message_id=context.user_data.get('prompt_msg_id'))
    except Exception:
        pass

    markup = await build_target_keyboard(update.effective_user.id, context, "send_c1", "cancel_c1")
    await update.message.reply_text(
        f"<b>📝 PREVIEW & SELECT TARGET</b>\n<pre>{html.escape(context.user_data['c1_msg'])}</pre>\n\n<i>- {html.escape(context.user_data['c1_name'])}</i>",
        reply_markup=markup, parse_mode=ParseMode.HTML
    )
    return State.C1_CONFIRM

async def c1_action(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    try:
        if query.data.startswith("send_c1_"):
            target = query.data[len("send_c1_"):]
            msg = context.user_data.get('c1_msg', '')
            name = context.user_data.get('c1_name', 'Anonymous')
            await _submit_pending_confession(
                update, context, target=target, msg=msg, post_type="confess_custom", custom_name=name
            )
        else:
            await query.edit_message_text("<pre>🚫 ABORTED.</pre>", parse_mode=ParseMode.HTML)
            schedule_delete(context, query.message.chat_id, query.message.message_id, 3)

    except Exception as e:
        logger.error(f"Error in c1_action: {e}")
        await query.edit_message_text("<pre>❌ Error: System Issue</pre>", parse_mode=ParseMode.HTML)
        schedule_delete(context, query.message.chat_id, query.message.message_id, 5)

    return ConversationHandler.END


# ================= POST SYSTEM (/post) =================
async def post_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _check_posting_gates(update, context):
        return ConversationHandler.END

    kb = [[InlineKeyboardButton("❌ Cancel", callback_data="cancel_post")]]
    prompt = await update.message.reply_text(
        "<b>💬 SECURE POST SYSTEM</b>\n<pre>Enter your post message:</pre>",
        reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML
    )
    context.user_data['prompt_msg_id'] = prompt.message_id
    return State.POST_MSG

async def post_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['post_msg'] = update.message.text

    try:
        await context.bot.delete_message(chat_id=update.effective_chat.id, message_id=context.user_data.get('prompt_msg_id'))
    except Exception:
        pass

    markup = await build_target_keyboard(update.effective_user.id, context, "send_post", "cancel_post")
    await update.message.reply_text(
        f"<b>📝 VERIFY & SELECT TARGET</b>\n<pre>{html.escape(update.message.text)}</pre>",
        reply_markup=markup, parse_mode=ParseMode.HTML
    )
    return State.POST_CONFIRM

async def post_action(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    try:
        if query.data.startswith("send_post_"):
            target = query.data[len("send_post_"):]
            user = update.effective_user
            user_id = user.id

            target_ids, target_name = await _resolve_target_destination(user_id, context, target)
            if target_ids is None:
                await query.edit_message_text("<pre>⛔ Access Denied: Invalid target group.</pre>", parse_mode=ParseMode.HTML)
                schedule_delete(context, query.message.chat_id, query.message.message_id, 5)
                return ConversationHandler.END

            msg = context.user_data.get('post_msg', '')
            post_id = str(uuid.uuid4())[:8]
            log_id = f"LOG #{post_id[:5].upper()}"

            first_name = user.first_name or "User"
            username = user.username

            identity = await get_user_identity(user_id)
            final_msg = f"💬 <b>POST</b>\n\n<pre>{html.escape(msg)}</pre>\n\n- {identity}{FOOTER}"

            bot_username = context.bot.username
            db = get_db()
            published_targets = []

            # Create the database record before sending messages so an early button
            # click can already resolve the post. Each successful target is saved
            # immediately below.
            if db is not None:
                await create_published_post_record(
                    db,
                    post_id=post_id,
                    signature=identity,
                    sender_id=user_id,
                    sender_first_name=first_name,
                    sender_username=username,
                    msg=msg,
                    post_type="post",
                )

            if LOG_GROUP_ID != 0:
                display_user = get_safe_user_link(user)
                log_txt = (
                    f"🟢 <b>{log_id} • POST (DIRECT)</b>\n\n"
                    f"👤 {display_user}\n"
                    f"🆔 <code>{user_id}</code>\n"
                    f"📌 <b>Post ID:</b> <code>{post_id}</code>\n\n"
                    f"🏷️ {identity}\n"
                    f"🎯 {html.escape(target_name)}\n"
                    f"🕒 {get_mm_time()}\n\n"
                    f"━━━━━━━━━━━━━━━━━━\n\n"
                    f"{html.escape(msg)}\n\n"
                    f"━━━━━━━━━━━━━━━━━━\n\n"
                    f"✅ <i>Delivered</i>"
                )
                try:
                    await context.bot.send_message(LOG_GROUP_ID, text=log_txt, parse_mode=ParseMode.HTML)
                except Exception as e:
                    logger.error(f"Failed to send direct post log to LOG_GROUP_ID: {e}")

            for gid in target_ids:
                try:
                    reply_markup = build_reaction_keyboard(
                        post_id=post_id,
                        signature=identity,
                        bot_username=bot_username,
                        group_id=gid,
                    )
                    sent_msg = await context.bot.send_message(
                        chat_id=gid,
                        text=final_msg,
                        reply_markup=reply_markup,
                        parse_mode=ParseMode.HTML,
                    )
                    target_record = {"chat_id": gid, "msg_id": sent_msg.message_id}
                    published_targets.append(target_record)
                    if db is not None:
                        await add_published_target(db, post_id, target_record)
                except Exception as exc:
                    logger.error("Failed to deliver post %s to group %s: %s", post_id, gid, exc)

            if db is not None and not published_targets:
                await db.published_posts.delete_one({"post_id": post_id})

            await update_user_cooldown(user_id)
            await increment_daily_limit(user_id)
            await query.edit_message_text("<pre>✅ POST DELIVERED SUCCESSFULLY.</pre>", parse_mode=ParseMode.HTML)
            schedule_delete(context, query.message.chat_id, query.message.message_id, 7)
        else:
            await query.edit_message_text("<pre>🚫 ABORTED.</pre>", parse_mode=ParseMode.HTML)
            schedule_delete(context, query.message.chat_id, query.message.message_id, 3)

    except Exception as e:
        logger.error(f"Error in post_action: {e}")
        await query.edit_message_text("<pre>❌ Error: System Issue</pre>", parse_mode=ParseMode.HTML)
        schedule_delete(context, query.message.chat_id, query.message.message_id, 5)

    return ConversationHandler.END


# ================= 👻 HIDDEN FEATURE: GHOST POST (/post999) =================
async def post999_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Reserved command placeholder; ghost posting is not enabled in this build."""
    if update.message:
        await update.message.reply_text(
            "⚠️ Ghost Post feature ကို လက်ရှိ Version မှာ ဖွင့်မထားသေးပါ။\n"
            "ပုံမှန် Post တင်ရန် /post ကို အသုံးပြုပါ။"
        )