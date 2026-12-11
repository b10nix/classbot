"""Telegram-to-Supabase Storage avatar synchronization for Inline Search thumbnails.

Uses httpx.AsyncClient directly against the Supabase Storage REST API without
introducing external web servers, Caddy/Nginx, or heavy SDK dependencies.
"""
from __future__ import annotations

import asyncio
import logging
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

import httpx
from telegram.error import TelegramError

logger = logging.getLogger(__name__)

DEFAULT_AVATAR_BUCKET = "student-avatars"
DEFAULT_REFRESH_TTL_HOURS = 24.0
ERROR_BACKOFF_MINUTES = 30.0
MAX_AVATAR_BYTES = 512 * 1024  # 512 KB
MAX_TASKS_PER_QUERY = 4
CONCURRENCY_LIMIT = 3

_HTTP_CLIENT_KEY = "avatar_http_client"
_SEM_KEY = "avatar_semaphore"
_INFLIGHT_KEY = "avatar_inflight"
_SHUTDOWN_KEY = "avatar_shutting_down"


def is_valid_https_url(value: Any) -> bool:
    """Return True only for non-empty public HTTPS URLs without whitespace."""
    if not isinstance(value, str):
        return False
    clean = value.strip()
    return clean.startswith("https://") and len(clean) > len("https://a.b") and not any(ch.isspace() for ch in clean)


def get_avatar_config() -> dict[str, Any]:
    """Read Supabase avatar configuration dynamically from environment variables."""
    raw_url = (os.getenv("SUPABASE_URL") or "").strip().rstrip("/")
    supabase_url = raw_url if is_valid_https_url(raw_url) else None

    secret_key = (os.getenv("SUPABASE_SECRET_KEY") or "").strip()
    legacy_key = (os.getenv("SUPABASE_SERVICE_ROLE_KEY") or "").strip()
    api_key = secret_key or legacy_key or None
    key_kind = "secret" if secret_key else ("service_role_jwt" if legacy_key else None)

    bucket = (os.getenv("SUPABASE_AVATAR_BUCKET") or DEFAULT_AVATAR_BUCKET).strip().strip("/") or DEFAULT_AVATAR_BUCKET

    raw_default_url = (os.getenv("DEFAULT_AVATAR_URL") or "").strip()
    default_avatar_url = raw_default_url if is_valid_https_url(raw_default_url) else None

    try:
        ttl_hours = float(os.getenv("AVATAR_REFRESH_TTL_HOURS") or DEFAULT_REFRESH_TTL_HOURS)
        if ttl_hours <= 0:
            ttl_hours = DEFAULT_REFRESH_TTL_HOURS
    except (TypeError, ValueError):
        ttl_hours = DEFAULT_REFRESH_TTL_HOURS

    enabled = bool(supabase_url and api_key and bucket)
    return {
        "enabled": enabled,
        "supabase_url": supabase_url,
        "api_key": api_key,
        "key_kind": key_kind,
        "bucket": bucket,
        "default_avatar_url": default_avatar_url,
        "refresh_ttl_hours": ttl_hours,
    }


def build_supabase_headers(
    api_key: str,
    *,
    content_type: str | None = None,
    upsert: bool = False,
) -> dict[str, str]:
    """Build auth headers supporting modern `sb_secret_...` and legacy service_role JWTs."""
    headers: dict[str, str] = {"apikey": api_key}
    if not api_key.startswith("sb_secret_"):
        headers["Authorization"] = f"Bearer {api_key}"
    if content_type:
        headers["Content-Type"] = content_type
    if upsert:
        headers["x-upsert"] = "true"
    return headers


def init_avatar_service(application) -> httpx.AsyncClient:
    """Initialize application-scoped HTTP client, semaphore, and task tracking."""
    bot_data = getattr(application, "bot_data", None)
    if bot_data is None:
        return httpx.AsyncClient(
            timeout=httpx.Timeout(10.0, connect=5.0),
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
        )
    bot_data[_SHUTDOWN_KEY] = False
    client = bot_data.get(_HTTP_CLIENT_KEY)
    if client is None or getattr(client, "is_closed", False):
        client = httpx.AsyncClient(
            timeout=httpx.Timeout(10.0, connect=5.0),
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
        )
        bot_data[_HTTP_CLIENT_KEY] = client
    if not isinstance(bot_data.get(_SEM_KEY), asyncio.Semaphore):
        bot_data[_SEM_KEY] = asyncio.Semaphore(CONCURRENCY_LIMIT)
    if not isinstance(bot_data.get(_INFLIGHT_KEY), set):
        bot_data[_INFLIGHT_KEY] = set()
    return client


async def close_avatar_service(application) -> None:
    """Mark avatar service shutting down and cleanly close the shared HTTP client."""
    bot_data = getattr(application, "bot_data", None)
    if bot_data is None:
        return
    bot_data[_SHUTDOWN_KEY] = True
    client = bot_data.pop(_HTTP_CLIENT_KEY, None)
    inflight = bot_data.get(_INFLIGHT_KEY)
    if isinstance(inflight, set):
        inflight.clear()
    if client is not None and hasattr(client, "aclose"):
        try:
            await client.aclose()
        except Exception:
            logger.warning("Failed to close avatar HTTP client cleanly")


def _parse_utc(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip())
            return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
        except ValueError:
            return None
    return None


def get_effective_thumbnail_url(student: dict[str, Any], cfg: dict[str, Any] | None = None) -> str | None:
    """Return a validated HTTPS thumbnail URL from the student record or configured fallback."""
    avatar_url = student.get("avatar_url")
    if is_valid_https_url(avatar_url):
        return str(avatar_url).strip()
    resolved_cfg = cfg if cfg is not None else get_avatar_config()
    fallback = resolved_cfg.get("default_avatar_url")
    if is_valid_https_url(fallback):
        return str(fallback).strip()
    return None


def needs_avatar_refresh(student: dict[str, Any], cfg: dict[str, Any] | None = None) -> bool:
    """Determine if a student record needs a background Telegram/Supabase avatar sync."""
    resolved_cfg = cfg if cfg is not None else get_avatar_config()
    if not resolved_cfg.get("enabled"):
        return False

    raw_tg = student.get("tg_id") or student.get("user_id")
    try:
        tg_id = int(raw_tg)
    except (TypeError, ValueError):
        return False
    if tg_id <= 0:
        return False

    checked_at = _parse_utc(student.get("avatar_checked_at"))
    if checked_at is None:
        return True

    age = datetime.now(timezone.utc) - checked_at
    if student.get("avatar_status") == "error":
        return age >= timedelta(minutes=ERROR_BACKOFF_MINUTES)

    ttl_hours = float(resolved_cfg.get("refresh_ttl_hours") or DEFAULT_REFRESH_TTL_HOURS)
    return age >= timedelta(hours=ttl_hours)


def _select_thumbnail_photo_size(photos_obj):
    photos = getattr(photos_obj, "photos", None)
    if not photos or not photos[0]:
        return None
    sizes = list(photos[0])
    # Prefer a compact thumbnail-sized PhotoSize (160-320px) when available.
    for size in sizes:
        width = getattr(size, "width", 0) or 0
        if 160 <= width <= 320:
            return size
    return sizes[min(1, len(sizes) - 1)]


def _build_public_object_url(supabase_url: str, bucket: str, object_path: str) -> str:
    clean_path = object_path.lstrip("/")
    encoded_bucket = quote(bucket, safe="")
    encoded_path = "/".join(quote(part, safe="") for part in clean_path.split("/"))
    return f"{supabase_url}/storage/v1/object/public/{encoded_bucket}/{encoded_path}"


def _build_storage_object_endpoint(supabase_url: str, bucket: str, object_path: str) -> str:
    clean_path = object_path.lstrip("/")
    encoded_bucket = quote(bucket, safe="")
    encoded_path = "/".join(quote(part, safe="") for part in clean_path.split("/"))
    return f"{supabase_url}/storage/v1/object/{encoded_bucket}/{encoded_path}"


async def _delete_storage_object(
    client: httpx.AsyncClient,
    *,
    supabase_url: str,
    api_key: str,
    bucket: str,
    object_path: str,
) -> bool:
    if not object_path:
        return True
    url = _build_storage_object_endpoint(supabase_url, bucket, object_path)
    headers = build_supabase_headers(api_key)
    try:
        resp = await client.delete(url, headers=headers)
        if 200 <= resp.status_code < 300 or resp.status_code == 404:
            return True
        logger.warning("Supabase Storage delete returned HTTP %s", resp.status_code)
        return False
    except Exception:
        logger.warning("Supabase Storage delete failed cleanly")
        return False


def _conditional_unique_id_filter(student_id: Any, previous_unique_id: str | None) -> dict[str, Any]:
    if previous_unique_id is None:
        return {
            "_id": student_id,
            "$or": [
                {"avatar_file_unique_id": {"$exists": False}},
                {"avatar_file_unique_id": None},
            ],
        }
    return {"_id": student_id, "avatar_file_unique_id": previous_unique_id}


async def _mark_error_backoff(db, student_id: Any) -> None:
    if db is None or student_id is None:
        return
    try:
        await db.student_info.update_one(
            {"_id": student_id},
            {"$set": {
                "avatar_checked_at": datetime.now(timezone.utc).isoformat(),
                "avatar_status": "error",
            }},
        )
    except Exception:
        logger.warning("Could not record avatar error backoff for student %s", student_id)


async def sync_student_avatar(
    bot,
    db,
    student: dict[str, Any],
    *,
    http_client: httpx.AsyncClient | None = None,
    application=None,
) -> dict[str, Any]:
    """Synchronize one student's Telegram profile photo into Supabase Storage safely."""
    cfg = get_avatar_config()
    if not cfg["enabled"]:
        return {"status": "disabled"}
    if db is None or bot is None or student.get("_id") is None:
        return {"status": "skipped"}

    bot_data = getattr(application, "bot_data", None) if application is not None else None
    if isinstance(bot_data, dict) and bot_data.get(_SHUTDOWN_KEY):
        return {"status": "shutting_down"}

    raw_tg = student.get("tg_id") or student.get("user_id")
    try:
        tg_id = int(raw_tg)
    except (TypeError, ValueError):
        return {"status": "no_tg_id"}
    if tg_id <= 0:
        return {"status": "no_tg_id"}

    owns_client = False
    client = http_client or (bot_data.get(_HTTP_CLIENT_KEY) if isinstance(bot_data, dict) else None)
    if client is None or getattr(client, "is_closed", False):
        if bot_data is not None and bot_data.get(_SHUTDOWN_KEY):
            return {"status": "shutting_down"}
        client = httpx.AsyncClient(
            timeout=httpx.Timeout(10.0, connect=5.0),
            limits=httpx.Limits(max_connections=5, max_keepalive_connections=2),
        )
        owns_client = True

    try:
        student_id = student["_id"]
        old_unique_id = student.get("avatar_file_unique_id")
        old_url = student.get("avatar_url")
        old_object_path = student.get("avatar_object_path")
        now_iso = datetime.now(timezone.utc).isoformat()

        # 1. Fetch latest profile photo from Telegram
        try:
            photos_obj = await bot.get_user_profile_photos(user_id=tg_id, limit=1)
        except TelegramError as exc:
            logger.warning("Telegram get_user_profile_photos failed cleanly (%s)", exc.__class__.__name__)
            await _mark_error_backoff(db, student_id)
            return {"status": "telegram_error"}
        except Exception:
            logger.warning("Unexpected error calling get_user_profile_photos cleanly")
            await _mark_error_backoff(db, student_id)
            return {"status": "telegram_error"}

        chosen = _select_thumbnail_photo_size(photos_obj)

        # 2. Confirmed zero photos on Telegram -> clear old avatar metadata & clean up old object
        if chosen is None or not getattr(chosen, "file_id", None):
            clear_res = await db.student_info.update_one(
                _conditional_unique_id_filter(student_id, old_unique_id),
                {"$set": {
                    "avatar_url": None,
                    "avatar_file_unique_id": None,
                    "avatar_object_path": None,
                    "avatar_status": "none",
                    "avatar_checked_at": now_iso,
                    "avatar_updated_at": now_iso,
                }},
            )
            if getattr(clear_res, "modified_count", 0) == 1 and old_object_path:
                deleted = await _delete_storage_object(
                    client,
                    supabase_url=cfg["supabase_url"],
                    api_key=cfg["api_key"],
                    bucket=cfg["bucket"],
                    object_path=str(old_object_path),
                )
                if not deleted:
                    await db.student_info.update_one(
                        {"_id": student_id},
                        {"$addToSet": {"avatar_cleanup_pending": str(old_object_path)}},
                    )
            return {"status": "cleared_no_photo"}

        new_unique_id = getattr(chosen, "file_unique_id", None)

        # 3. Unchanged photo & valid existing URL -> refresh checked_at only
        if (
            new_unique_id
            and new_unique_id == old_unique_id
            and is_valid_https_url(old_url)
        ):
            await db.student_info.update_one(
                {"_id": student_id},
                {"$set": {"avatar_checked_at": now_iso, "avatar_status": "ok"}},
            )
            return {"status": "unchanged", "avatar_url": old_url}

        # 4. Download photo bytes from Telegram
        try:
            tg_file = await bot.get_file(chosen.file_id)
            photo_bytes = bytes(await tg_file.download_as_bytearray())
        except TelegramError as exc:
            logger.warning("Telegram get_file/download failed cleanly (%s)", exc.__class__.__name__)
            await _mark_error_backoff(db, student_id)
            return {"status": "download_error"}
        except Exception:
            logger.warning("Unexpected error downloading Telegram avatar cleanly")
            await _mark_error_backoff(db, student_id)
            return {"status": "download_error"}

        if not photo_bytes or len(photo_bytes) > MAX_AVATAR_BYTES:
            logger.warning("Avatar rejected due to empty or oversized payload (%s bytes)", len(photo_bytes))
            await _mark_error_backoff(db, student_id)
            return {"status": "invalid_size"}

        # 5. Upload to Supabase Storage under an opaque non-guessable filename
        if isinstance(bot_data, dict) and bot_data.get(_SHUTDOWN_KEY):
            return {"status": "shutting_down"}

        filename = f"{secrets.token_hex(12)}.jpg"
        upload_url = _build_storage_object_endpoint(cfg["supabase_url"], cfg["bucket"], filename)
        upload_headers = build_supabase_headers(cfg["api_key"], content_type="image/jpeg", upsert=True)
        try:
            resp = await client.post(upload_url, content=photo_bytes, headers=upload_headers)
        except Exception:
            logger.warning("Supabase Storage upload request failed cleanly")
            await _mark_error_backoff(db, student_id)
            return {"status": "upload_error"}

        if not (200 <= resp.status_code < 300):
            logger.warning("Supabase Storage upload returned HTTP %s", resp.status_code)
            await _mark_error_backoff(db, student_id)
            return {"status": "upload_error"}

        public_url = _build_public_object_url(cfg["supabase_url"], cfg["bucket"], filename)
        if not is_valid_https_url(public_url):
            await _delete_storage_object(
                client,
                supabase_url=cfg["supabase_url"],
                api_key=cfg["api_key"],
                bucket=cfg["bucket"],
                object_path=filename,
            )
            await _mark_error_backoff(db, student_id)
            return {"status": "invalid_url"}

        # 6. Atomically update MongoDB avatar metadata (preserving old metadata on conflict/failure)
        try:
            db_res = await db.student_info.update_one(
                _conditional_unique_id_filter(student_id, old_unique_id),
                {"$set": {
                    "avatar_url": public_url,
                    "avatar_file_unique_id": new_unique_id,
                    "avatar_object_path": filename,
                    "avatar_status": "ok",
                    "avatar_checked_at": now_iso,
                    "avatar_updated_at": now_iso,
                }},
            )
        except Exception:
            logger.warning("MongoDB avatar metadata update failed; cleaning up newly uploaded object")
            await _delete_storage_object(
                client,
                supabase_url=cfg["supabase_url"],
                api_key=cfg["api_key"],
                bucket=cfg["bucket"],
                object_path=filename,
            )
            return {"status": "db_error"}

        if getattr(db_res, "modified_count", 0) != 1:
            # Concurrent refresh won the race; clean up our duplicate uploaded object.
            await _delete_storage_object(
                client,
                supabase_url=cfg["supabase_url"],
                api_key=cfg["api_key"],
                bucket=cfg["bucket"],
                object_path=filename,
            )
            return {"status": "stale_race"}

        # 7. Only after DB update succeeded, delete the previous Supabase object.
        if old_object_path and str(old_object_path) != filename:
            deleted = await _delete_storage_object(
                client,
                supabase_url=cfg["supabase_url"],
                api_key=cfg["api_key"],
                bucket=cfg["bucket"],
                object_path=str(old_object_path),
            )
            if not deleted:
                try:
                    await db.student_info.update_one(
                        {"_id": student_id},
                        {"$addToSet": {"avatar_cleanup_pending": str(old_object_path)}},
                    )
                except Exception:
                    pass

        return {"status": "updated", "avatar_url": public_url, "object_path": filename}
    finally:
        if owns_client and hasattr(client, "aclose"):
            try:
                await client.aclose()
            except Exception:
                pass


def schedule_avatar_refreshes(
    context,
    db,
    students: list[dict[str, Any]],
    *,
    max_tasks: int = MAX_TASKS_PER_QUERY,
) -> int:
    """Schedule bounded, deduplicated non-blocking background avatar sync tasks."""
    if db is None or context is None or not students:
        return 0
    cfg = get_avatar_config()
    if not cfg["enabled"]:
        return 0

    application = getattr(context, "application", None)
    bot_data = getattr(application, "bot_data", None) if application is not None else None
    if isinstance(bot_data, dict):
        if bot_data.get(_SHUTDOWN_KEY):
            return 0
        sem = bot_data.get(_SEM_KEY)
        if not isinstance(sem, asyncio.Semaphore):
            sem = asyncio.Semaphore(CONCURRENCY_LIMIT)
            bot_data[_SEM_KEY] = sem
        inflight = bot_data.get(_INFLIGHT_KEY)
        if not isinstance(inflight, set):
            inflight = set()
            bot_data[_INFLIGHT_KEY] = inflight
        http_client = bot_data.get(_HTTP_CLIENT_KEY)
    else:
        sem = asyncio.Semaphore(CONCURRENCY_LIMIT)
        inflight = set()
        http_client = None

    bot = getattr(context, "bot", None)
    if bot is None:
        return 0

    scheduled = 0
    for stu in students:
        if scheduled >= max_tasks:
            break
        if not needs_avatar_refresh(stu, cfg):
            continue
        raw_tg = stu.get("tg_id") or stu.get("user_id")
        try:
            tg_id = int(raw_tg)
        except (TypeError, ValueError):
            continue
        if tg_id in inflight:
            continue
        inflight.add(tg_id)

        async def _runner(student_doc=dict(stu), target_tg_id=tg_id):
            try:
                async with sem:
                    await sync_student_avatar(
                        bot,
                        db,
                        student_doc,
                        http_client=http_client,
                        application=application,
                    )
            except Exception:
                logger.exception("Background avatar refresh failed for student record %s", student_doc.get("_id"))
            finally:
                inflight.discard(target_tg_id)

        if application is not None and hasattr(application, "create_task"):
            application.create_task(_runner())
        else:
            asyncio.create_task(_runner())
        scheduled += 1

    return scheduled
