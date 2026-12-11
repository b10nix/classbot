import uuid
import html
import logging
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes, ConversationHandler
from telegram.constants import ParseMode

from database.db import get_db
# 📌 လိုအပ်မည့် Helper များနှင့် Constants များကို ထည့်သွင်းထားသည်
from utils.constants import FOOTER, LOG_GROUP_ID
from utils.helpers import get_user_identity, get_allowed_groups, get_safe_user_link, get_mm_time

logger = logging.getLogger(__name__)

REPLY_MSG = 1

async def reply_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args
    # 💡 လာသည့် Deep Link သည် reply_postID_groupID ဖြစ်ရမည်
    if not args or not args[0].startswith("reply_"):
        return ConversationHandler.END

    parts = args[0].split("_")
    if len(parts) < 3:
        return ConversationHandler.END

    post_id = parts[1]
    try:
        group_id = int(parts[2])
    except ValueError:
        return ConversationHandler.END

    db = get_db()
    if db is None:
        await update.message.reply_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
        return ConversationHandler.END
    pub_post = await db.published_posts.find_one({"post_id": post_id})
    if not pub_post:
        await update.message.reply_text("⚠️ ဤ Post အား Database တွင် ရှာမတွေ့တော့ပါ။", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    signature = pub_post.get('signature', 'Unknown')

    context.user_data['reply_target_id'] = post_id
    context.user_data['reply_group_id'] = group_id
    context.user_data['reply_signature'] = signature

    kb = [[InlineKeyboardButton("❌ Cancel", callback_data="cancel_reply")]]

    # 📌 Prompt ကို ပြမည်
    prompt = await update.message.reply_text(
        f"💬 <b>REPLY SYSTEM</b>\n<pre>Enter your reply message for {signature}:</pre>",
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode=ParseMode.HTML
    )
    context.user_data['reply_prompt_id'] = prompt.message_id
    return REPLY_MSG

async def reply_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message.text
    user_id = update.effective_user.id

    post_id = context.user_data.get('reply_target_id')
    group_id = context.user_data.get('reply_group_id')
    signature = context.user_data.get('reply_signature', 'Unknown')

    # Prompt အဟောင်းအား ဖျက်ခြင်း
    try: await context.bot.delete_message(chat_id=update.effective_chat.id, message_id=context.user_data.get('reply_prompt_id'))
    except Exception: pass

    allowed_groups = await get_allowed_groups(user_id, context)
    if group_id not in allowed_groups:
        await update.message.reply_text("⛔ <b>Access Denied:</b> သင်သည် ဤ Group ၏ Member မဟုတ်တော့ပါ။", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    db = get_db()
    if db is None:
        await update.message.reply_text("❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။")
        return ConversationHandler.END
    pub_post = await db.published_posts.find_one({"post_id": post_id})
    if not pub_post:
        await update.message.reply_text("⚠️ ဤ Post အား Database တွင် ရှာမတွေ့တော့ပါ။", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    # သက်ဆိုင်ရာ Group ၏ Message ID အား ရှာဖွေခြင်း
    target_info = next((t for t in pub_post.get('targets', []) if t['chat_id'] == group_id), None)
    if not target_info:
        await update.message.reply_text("⚠️ ဤ Group အတွက် မူလ Post ကို ရှာမတွေ့ပါ။", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    msg_to_reply = target_info['msg_id']
    identity = await get_user_identity(user_id)
    final_msg = f"💬 <b>REPLY</b> (to {signature})\n\n<pre>{html.escape(msg)}</pre>\n\n- {identity}{FOOTER}"

    try:
        # 📌 Native Reply သုံး၍ ပို့ခြင်း
        await context.bot.send_message(
            chat_id=group_id,
            text=final_msg,
            reply_to_message_id=msg_to_reply,
            parse_mode=ParseMode.HTML
        )

        # 📌 ဤနေရာမှစ၍ Log System အသစ်ကို ထည့်သွင်းထားသည်
        if LOG_GROUP_ID != 0:
            log_id = f"{str(uuid.uuid4())[:5].upper()}"
            display_user = get_safe_user_link(update.effective_user)

            # မူလ Post ၏ စာသားကို အစမ်းပြသရန် published_posts မှ ယူခြင်း
            orig_msg_text = pub_post.get("msg") or "Unknown Post"

            # စာကြောင်းရှည်နေပါက ပထမစာကြောင်းကိုသာ ဖြတ်ယူပြသမည့်စနစ်
            short_orig_msg = orig_msg_text.split('\n')[0]
            if len(short_orig_msg) > 35:
                short_orig_msg = short_orig_msg[:35] + "..."

            log_txt = (
                f"💬 <b>LOG #{log_id} • REPLY</b>\n\n"
                f"👤 {display_user}\n"
                f"🆔 <code>{user_id}</code>\n\n"
                f"↪ <b>Reply To</b>\n"
                f"🏷️ {signature}\n"
                f"📌 <i>{html.escape(short_orig_msg)}</i>\n\n"
                f"━━━━━━━━━━━━━━━━━━\n\n"
                f"{html.escape(msg)}\n\n"
                f"━━━━━━━━━━━━━━━━━━\n\n"
                f"🕒 {get_mm_time()}"
            )
            try:
                await context.bot.send_message(LOG_GROUP_ID, text=log_txt, parse_mode=ParseMode.HTML)
            except Exception as e:
                logger.error(f"Failed to send reply log to LOG_GROUP_ID: {e}")

        await update.message.reply_text("<pre>✅ REPLY DELIVERED SUCCESSFULLY.</pre>", parse_mode=ParseMode.HTML)
    except Exception as e:
        logger.error(f"Reply send failed for {group_id}: {e}")
        await update.message.reply_text("<pre>❌ Error: Could not deliver reply.</pre>", parse_mode=ParseMode.HTML)

    return ConversationHandler.END