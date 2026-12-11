"""Tests for Supabase-backed Inline Search profile thumbnails and avatar lifecycle."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import os
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from telegram import InlineQueryResultArticle, InlineQueryResultCachedPhoto, PhotoSize, UserProfilePhotos
from telegram.error import TelegramError

from handlers.student import student_data
from services import avatar_service


class InMemoryAvatarStudentCol:
    def __init__(self, docs=None, *, fail_next_update: bool = False):
        self.docs = [dict(d) for d in (docs or [])]
        self.fail_next_update = fail_next_update

    def find(self, filt=None):
        return SimpleNamespace(to_list=AsyncMock(return_value=[dict(d) for d in self.docs]))

    def _matches(self, doc, filt):
        if not filt:
            return True
        if "$or" in filt:
            return any(self._matches(doc, sub) for sub in filt["$or"])
        for k, expected in filt.items():
            if k == "$or":
                continue
            val = doc.get(k)
            if isinstance(expected, dict) and "$exists" in expected:
                if (k in doc) != expected["$exists"]:
                    return False
            elif val != expected:
                return False
        return True

    async def update_one(self, filt, update):
        if self.fail_next_update:
            self.fail_next_update = False
            raise RuntimeError("Simulated Mongo failure")
        for doc in self.docs:
            if self._matches(doc, filt):
                if "$set" in update:
                    doc.update(update["$set"])
                if "$addToSet" in update:
                    for k, v in update["$addToSet"].items():
                        doc.setdefault(k, [])
                        if v not in doc[k]:
                            doc[k].append(v)
                return SimpleNamespace(modified_count=1)
        return SimpleNamespace(modified_count=0)


class FakeHttpClient:
    def __init__(self, *, post_status: int = 200, delete_status: int = 200):
        self.post_calls: list[dict] = []
        self.delete_calls: list[dict] = []
        self.post_status = post_status
        self.delete_status = delete_status
        self.is_closed = False

    async def post(self, url, *, content=b"", headers=None):
        self.post_calls.append({"url": url, "content": content, "headers": dict(headers or {})})
        return SimpleNamespace(status_code=self.post_status)

    async def delete(self, url, *, headers=None):
        self.delete_calls.append({"url": url, "headers": dict(headers or {})})
        return SimpleNamespace(status_code=self.delete_status)

    async def aclose(self):
        self.is_closed = True


class InlineSupabaseThumbnailTests(unittest.IsolatedAsyncioTestCase):
    def _env(self, **overrides):
        base = {
            "SUPABASE_URL": "https://projref.supabase.co",
            "SUPABASE_SECRET_KEY": "sb_secret_test_key_value",
            "SUPABASE_SERVICE_ROLE_KEY": "",
            "SUPABASE_AVATAR_BUCKET": "student-avatars",
            "DEFAULT_AVATAR_URL": "",
            "AVATAR_REFRESH_TTL_HOURS": "24",
        }
        base.update(overrides)
        return patch.dict(os.environ, base, clear=False)

    def _make_photo_bot(self, *, file_id="fid_1", unique_id="uid_1", payload=b"\xff\xd8\xff\xe0jpegbytes", photos=True):
        sizes = (
            PhotoSize(file_id=f"{file_id}_s", file_unique_id=f"{unique_id}_s", width=100, height=100),
            PhotoSize(file_id=file_id, file_unique_id=unique_id, width=160, height=160),
        )
        photo_resp = UserProfilePhotos(total_count=1, photos=(sizes,)) if photos else UserProfilePhotos(total_count=0, photos=())
        tg_file = SimpleNamespace(download_as_bytearray=AsyncMock(return_value=bytearray(payload)))
        return SimpleNamespace(
            get_user_profile_photos=AsyncMock(return_value=photo_resp),
            get_file=AsyncMock(return_value=tg_file),
        )

    def _make_inline_update(self, query_text="01", user_id=999):
        iq = SimpleNamespace(
            from_user=SimpleNamespace(id=user_id),
            query=query_text,
            answer=AsyncMock(),
        )
        return SimpleNamespace(inline_query=iq), iq

    async def test_supabase_auth_headers_support_both_key_types_and_https_validation(self):
        secret_headers = avatar_service.build_supabase_headers("sb_secret_abc123", content_type="image/jpeg", upsert=True)
        self.assertEqual(secret_headers["apikey"], "sb_secret_abc123")
        self.assertNotIn("Authorization", secret_headers)
        self.assertEqual(secret_headers["Content-Type"], "image/jpeg")
        self.assertEqual(secret_headers["x-upsert"], "true")

        jwt_headers = avatar_service.build_supabase_headers("eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.legacy")
        self.assertEqual(jwt_headers["apikey"], "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.legacy")
        self.assertEqual(jwt_headers["Authorization"], "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.legacy")

        # Prefer SUPABASE_SECRET_KEY when both are configured; reject non-HTTPS URLs
        with self._env(SUPABASE_SECRET_KEY="sb_secret_pref", SUPABASE_SERVICE_ROLE_KEY="legacy.jwt", SUPABASE_URL="http://insecure.example"):
            cfg = avatar_service.get_avatar_config()
            self.assertFalse(cfg["enabled"])
            self.assertEqual(cfg["key_kind"], "secret")

        with self._env(SUPABASE_SECRET_KEY="", SUPABASE_SERVICE_ROLE_KEY="legacy.jwt", SUPABASE_URL="https://proj.supabase.co/"):
            cfg = avatar_service.get_avatar_config()
            self.assertTrue(cfg["enabled"])
            self.assertEqual(cfg["supabase_url"], "https://proj.supabase.co")
            self.assertEqual(cfg["key_kind"], "service_role_jwt")

    async def test_cached_avatar_renders_article_thumbnail_without_api_calls(self):
        now_iso = datetime.now(timezone.utc).isoformat()
        stu = {
            "_id": "s1",
            "major": "ceit",
            "current_semester": 3,
            "roll_number": 1,
            "roll_no": "01",
            "name": "Aung Thet Oo",
            "phone": "09972285277",
            "tg_id": 777001,
            "avatar_url": "https://projref.supabase.co/storage/v1/object/public/student-avatars/opaque123.jpg",
            "avatar_file_unique_id": "uid_ok",
            "avatar_object_path": "opaque123.jpg",
            "avatar_checked_at": now_iso,
            "avatar_status": "ok",
        }
        fake_db = SimpleNamespace(student_info=InMemoryAvatarStudentCol([stu]))
        bot = self._make_photo_bot()
        created_tasks = []
        fake_app = SimpleNamespace(bot_data={}, create_task=MagicMock(side_effect=lambda c: created_tasks.append(c)))
        ctx = SimpleNamespace(bot=bot, application=fake_app)
        upd, iq = self._make_inline_update("01")

        with (
            self._env(),
            patch.object(student_data, "is_super_admin", return_value=True),
            patch.object(student_data, "get_user_major", new=AsyncMock(return_value="ceit")),
            patch.object(student_data, "is_major_authorized", new=AsyncMock(return_value=True)),
            patch.object(student_data, "get_db", return_value=fake_db),
            patch.object(student_data, "get_active_funds_for_major", new=AsyncMock(return_value=[])),
        ):
            await student_data.inline_search(upd, ctx)

        bot.get_user_profile_photos.assert_not_called()
        bot.get_file.assert_not_called()
        self.assertEqual(created_tasks, [])

        results = iq.answer.call_args.args[0]
        kwargs = iq.answer.call_args.kwargs
        self.assertEqual(kwargs["is_personal"], True)
        self.assertEqual(kwargs["cache_time"], student_data.INLINE_SEARCH_CACHE_TIME)
        self.assertIsInstance(results[0], InlineQueryResultArticle)
        self.assertNotIsInstance(results[0], InlineQueryResultCachedPhoto)
        self.assertEqual(results[0].title, "01 · Aung Thet Oo")
        self.assertEqual(results[0].description, "CEIT · Semester 3 · Phone: 09972285277")
        self.assertEqual(results[0].thumbnail_url, stu["avatar_url"])
        self.assertEqual(results[0].thumbnail_width, 160)
        self.assertEqual(results[0].thumbnail_height, 160)
        self.assertNotIn("777001", results[0].title)
        self.assertNotIn("777001", results[0].description)

    async def test_stale_or_missing_avatar_answers_instantly_and_schedules_bounded_deduped_tasks(self):
        students = [
            {"_id": f"s{i}", "major": "ceit", "current_semester": 3, "roll_number": i, "roll_no": f"{i:02d}",
             "name": f"Stu {i}", "phone": "09111111111", "tg_id": 2000 + i}
            for i in range(1, 7)
        ]
        fake_db = SimpleNamespace(student_info=InMemoryAvatarStudentCol(students))
        scheduled_coros = []

        def _capture_task(coro):
            # Track without running immediately so answer() ordering & dedup can be asserted
            scheduled_coros.append(coro)
            coro.close()

        fake_app = SimpleNamespace(bot_data={}, create_task=MagicMock(side_effect=_capture_task))
        ctx = SimpleNamespace(bot=self._make_photo_bot(), application=fake_app)
        upd1, iq1 = self._make_inline_update("Stu")

        with (
            self._env(DEFAULT_AVATAR_URL="https://cdn.example.com/default.jpg"),
            patch.object(student_data, "is_super_admin", return_value=True),
            patch.object(student_data, "get_user_major", new=AsyncMock(return_value="ceit")),
            patch.object(student_data, "is_major_authorized", new=AsyncMock(return_value=True)),
            patch.object(student_data, "get_db", return_value=fake_db),
            patch.object(student_data, "get_active_funds_for_major", new=AsyncMock(return_value=[])),
        ):
            await student_data.inline_search(upd1, ctx)

        # Inline query answered immediately with fallback thumbnail; max 4 background tasks queued
        results = iq1.answer.call_args.args[0]
        self.assertEqual(len(results), 6)
        self.assertEqual(results[0].thumbnail_url, "https://cdn.example.com/default.jpg")
        self.assertEqual(len(scheduled_coros), avatar_service.MAX_TASKS_PER_QUERY)
        self.assertEqual(fake_app.bot_data[avatar_service._INFLIGHT_KEY], {2001, 2002, 2003, 2004})

    async def test_sync_unchanged_skips_upload_and_changed_replaces_safely(self):
        # Unchanged file_unique_id -> skips download/upload
        s_same = {
            "_id": "s_same",
            "tg_id": 3001,
            "name": "Same User",
            "roll_no": "01",
            "avatar_url": "https://projref.supabase.co/storage/v1/object/public/student-avatars/oldfile.jpg",
            "avatar_file_unique_id": "uid_same",
            "avatar_object_path": "oldfile.jpg",
        }
        # Changed file_unique_id -> downloads, uploads opaque filename, updates DB, then deletes old object
        s_chg = {
            "_id": "s_chg",
            "tg_id": 3002,
            "name": "Changed User",
            "roll_no": "02",
            "avatar_url": "https://projref.supabase.co/storage/v1/object/public/student-avatars/prev_obj.jpg",
            "avatar_file_unique_id": "uid_old",
            "avatar_object_path": "prev_obj.jpg",
        }
        col = InMemoryAvatarStudentCol([s_same, s_chg])
        fake_db = SimpleNamespace(student_info=col)
        http = FakeHttpClient()

        with self._env():
            res_same = await avatar_service.sync_student_avatar(
                self._make_photo_bot(unique_id="uid_same"), fake_db, s_same, http_client=http
            )
            self.assertEqual(res_same["status"], "unchanged")
            self.assertEqual(len(http.post_calls), 0)

            res_chg = await avatar_service.sync_student_avatar(
                self._make_photo_bot(file_id="fid_new", unique_id="uid_new"), fake_db, s_chg, http_client=http
            )

        self.assertEqual(res_chg["status"], "updated")
        self.assertEqual(len(http.post_calls), 1)
        new_path = res_chg["object_path"]
        # Opaque filename & URL never expose tg_id, name, or roll
        self.assertTrue(new_path.endswith(".jpg"))
        self.assertNotIn("3002", new_path)
        self.assertNotIn("Changed", new_path)
        self.assertNotIn("3002", res_chg["avatar_url"])
        self.assertEqual(http.post_calls[0]["headers"]["apikey"], "sb_secret_test_key_value")
        self.assertNotIn("Authorization", http.post_calls[0]["headers"])
        self.assertEqual(http.post_calls[0]["headers"]["Content-Type"], "image/jpeg")

        # DB updated and previous object deleted only AFTER DB update
        updated_doc = next(d for d in col.docs if d["_id"] == "s_chg")
        self.assertEqual(updated_doc["avatar_file_unique_id"], "uid_new")
        self.assertEqual(updated_doc["avatar_object_path"], new_path)
        self.assertEqual(len(http.delete_calls), 1)
        self.assertIn("/prev_obj.jpg", http.delete_calls[0]["url"])

    async def test_failure_modes_and_cleanup_semantics(self):
        base_doc = {
            "_id": "s1",
            "tg_id": 4001,
            "avatar_url": "https://projref.supabase.co/storage/v1/object/public/student-avatars/keep.jpg",
            "avatar_file_unique_id": "uid_keep",
            "avatar_object_path": "keep.jpg",
            "avatar_status": "ok",
        }
        col = InMemoryAvatarStudentCol([base_doc])
        fake_db = SimpleNamespace(student_info=col)

        # 1. Upload failure preserves existing valid avatar and marks error backoff
        with self._env():
            r_up_fail = await avatar_service.sync_student_avatar(
                self._make_photo_bot(unique_id="uid_new"),
                fake_db,
                dict(col.docs[0]),
                http_client=FakeHttpClient(post_status=500),
            )
        self.assertEqual(r_up_fail["status"], "upload_error")
        self.assertEqual(col.docs[0]["avatar_url"], base_doc["avatar_url"])
        self.assertEqual(col.docs[0]["avatar_status"], "error")
        self.assertFalse(avatar_service.needs_avatar_refresh(col.docs[0], avatar_service.get_avatar_config()))

        # 2. DB failure after upload cleans up newly uploaded object and keeps old DB metadata
        col.docs[0]["avatar_status"] = "ok"
        col.fail_next_update = True
        http_db_fail = FakeHttpClient(post_status=200, delete_status=200)
        with self._env():
            r_db_fail = await avatar_service.sync_student_avatar(
                self._make_photo_bot(unique_id="uid_new2"),
                fake_db,
                dict(col.docs[0]),
                http_client=http_db_fail,
            )
        self.assertEqual(r_db_fail["status"], "db_error")
        self.assertEqual(len(http_db_fail.delete_calls), 1)
        self.assertNotIn("keep.jpg", http_db_fail.delete_calls[0]["url"])  # cleaned up the NEW object!
        self.assertEqual(col.docs[0]["avatar_object_path"], "keep.jpg")

        # 3. Old object delete failure keeps new avatar active and records avatar_cleanup_pending
        http_del_fail = FakeHttpClient(post_status=200, delete_status=500)
        with self._env():
            r_del_fail = await avatar_service.sync_student_avatar(
                self._make_photo_bot(unique_id="uid_new3"),
                fake_db,
                dict(col.docs[0]),
                http_client=http_del_fail,
            )
        self.assertEqual(r_del_fail["status"], "updated")
        self.assertEqual(col.docs[0]["avatar_cleanup_pending"], ["keep.jpg"])

        # 4. Telegram error preserves valid avatar and sets error backoff
        bot_tg_err = SimpleNamespace(get_user_profile_photos=AsyncMock(side_effect=TelegramError("Timeout")))
        prev_url = col.docs[0]["avatar_url"]
        with self._env():
            r_tg_err = await avatar_service.sync_student_avatar(
                bot_tg_err, fake_db, dict(col.docs[0]), http_client=FakeHttpClient()
            )
        self.assertEqual(r_tg_err["status"], "telegram_error")
        self.assertEqual(col.docs[0]["avatar_url"], prev_url)

        # 5. Confirmed zero photos clears metadata and deletes previous object
        http_clear = FakeHttpClient(delete_status=200)
        old_obj = col.docs[0]["avatar_object_path"]
        with self._env():
            r_clear = await avatar_service.sync_student_avatar(
                self._make_photo_bot(photos=False), fake_db, dict(col.docs[0]), http_client=http_clear
            )
        self.assertEqual(r_clear["status"], "cleared_no_photo")
        self.assertIsNone(col.docs[0]["avatar_url"])
        self.assertIsNone(col.docs[0]["avatar_file_unique_id"])
        self.assertEqual(len(http_clear.delete_calls), 1)
        self.assertIn(old_obj, http_clear.delete_calls[0]["url"])

    async def test_missing_env_disables_gracefully_and_shutdown_closes_client(self):
        stu = {"_id": "s1", "major": "ceit", "current_semester": 3, "roll_number": 1, "roll_no": "01", "name": "A", "tg_id": 111}
        fake_db = SimpleNamespace(student_info=InMemoryAvatarStudentCol([stu]))
        with self._env(SUPABASE_URL="", SUPABASE_SECRET_KEY="", SUPABASE_SERVICE_ROLE_KEY=""):
            self.assertFalse(avatar_service.get_avatar_config()["enabled"])
            self.assertEqual(
                avatar_service.schedule_avatar_refreshes(SimpleNamespace(bot=SimpleNamespace()), fake_db, [stu]),
                0,
            )

        app = SimpleNamespace(bot_data={})
        client = avatar_service.init_avatar_service(app)
        self.assertFalse(client.is_closed)
        await avatar_service.close_avatar_service(app)
        self.assertTrue(client.is_closed)
        with self._env():
            res = await avatar_service.sync_student_avatar(
                self._make_photo_bot(), fake_db, stu, application=app
            )
        self.assertEqual(res["status"], "shutting_down")
