# main.py

import os
from dotenv import load_dotenv
from telegram.ext import ApplicationBuilder
import datetime
from datetime import timezone, timedelta

# 📌 အဟောင်းတွေကို ကျော်ပြီး .env အသစ်ကိုသာ အတင်းဖတ်ခိုင်းခြင်း (Override)
load_dotenv(override=True)

# 📌 Custom Logger ကို utils မှ ခေါ်ယူခြင်း
from utils.logger import get_logger
logger = get_logger(__name__)

# 📌 .env ထဲကနေ Super Admins တွေကို တကယ်ဖတ်မိလားဆိုတာ Log ထုတ်စစ်ဆေးခြင်း
logger.info(f"🟢 Loaded Super Admins: {os.getenv('SUPER_ADMINS')}")

from database.db import connect_db, close_db, get_db
from services.avatar_service import close_avatar_service, init_avatar_service
from services.finance_service import recover_pending_transfers
from services.major_service import ensure_multi_major_migration
from services.roll_mapping_service import (
    ensure_reserved_roll_indexes,
    recover_interrupted_roll_batches,
)

# 📌 Background Jobs အတွက် Imports
from handlers.academic.academic import tasks_reminder_job, class_reminder_job
from handlers.tools.weather import morning_weather_alert
from handlers.finance.collections import (
    ensure_collection_indexes,
    collections_autoclose_job,
)

# 📌 အသစ်ခွဲထုတ်ထားသော Handler Registration ဖိုင်ကို ခေါ်ယူခြင်း
from handlers.register import register_all_handlers

TOKEN = os.getenv("TELEGRAM_TOKEN")

async def on_startup(application):
    logger.info("Starting up Bot and connecting to Database...")
    await connect_db()
    # Idempotent schema/index check for the shared database.
    await ensure_multi_major_migration()
    await ensure_collection_indexes()
    await ensure_reserved_roll_indexes(get_db())
    recovery_summary = await recover_pending_transfers()
    if recovery_summary.get("checked"):
        logger.info("Pending transfer recovery summary: %s", recovery_summary)
    roll_recovery = await recover_interrupted_roll_batches()
    if roll_recovery.get("checked"):
        logger.info("Interrupted roll batch recovery summary: %s", roll_recovery)
    init_avatar_service(application)


async def on_shutdown(application):
    logger.info("Shutting down Bot and closing Database connection...")
    await close_avatar_service(application)
    await close_db()

def main():
    if not TOKEN:
        logger.error("❌ TELEGRAM_TOKEN is missing!")
        return

    app = (
        ApplicationBuilder()
        .token(TOKEN)
        .post_init(on_startup)
        .post_shutdown(on_shutdown)
        .build()
    )

    # 🚀 Background Jobs (guarded by name to prevent duplicate scheduling)
    if app.job_queue is not None:
        if not app.job_queue.get_jobs_by_name("class_reminder"):
            app.job_queue.run_repeating(class_reminder_job, interval=60, first=10, name="class_reminder")
        if not app.job_queue.get_jobs_by_name("tasks_reminder"):
            app.job_queue.run_repeating(tasks_reminder_job, interval=60, first=10, name="tasks_reminder")
        if not app.job_queue.get_jobs_by_name("collections_autoclose"):
            app.job_queue.run_repeating(
                collections_autoclose_job,
                interval=300,
                first=20,
                name="collections_autoclose",
            )

        # 📌 Morning Auto Weather Alert (Mon-Fri; PTB v20+ maps 0=Sun..6=Sat)
        if not app.job_queue.get_jobs_by_name("morning_weather_alert"):
            mm_tz = timezone(timedelta(hours=6, minutes=30))
            alert_time = datetime.time(hour=7, minute=30, tzinfo=mm_tz)
            app.job_queue.run_daily(
                morning_weather_alert,
                time=alert_time,
                days=(1, 2, 3, 4, 5),
                name="morning_weather_alert",
            )

    # ================= 📦 REGISTER ALL HANDLERS =================
    register_all_handlers(app)

    logger.info("🟢 CLASS BOT SYSTEM ONLINE...")
    app.run_polling()

if __name__ == '__main__':
    main()