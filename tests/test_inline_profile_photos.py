"""Tests for Telegram-native cached profile photos in Inline Search."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from telegram import InlineQueryResultArticle, InlineQueryResultCachedPhoto, PhotoSize, UserProfilePhotos
from telegram.error import TelegramError

from handlers.student import student_data


class InMemoryStudentCol:
    def __init__(self, docs=None):
        self.docs = [dict(d) for d in (docs or [])]
        self.update_calls = []

    def find(self, filt=None):
        return SimpleNamespace(to_list=AsyncMock(return_value=[dict(d) for d in self.docs]))

    async def update_one(self, filt, update):
        self.update_calls.append((filt, update))
        target_id = filt.get("_id")
        for doc in self.docs:
            if doc.get("_id") == target_id:
                if "$set" in update:
                    doc.update(update["$set"])
                return SimpleNamespace(modified_count=1)
        return SimpleNamespace(modified_count=0)


class InlineProfilePhotoTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        student_data._PROFILE_PHOTO_MEM_CACHE.clear()

    def tearDown(self):
        student_data._PROFILE_PHOTO_MEM_CACHE.clear()

    def _make_photo_response(self, file_id: str, unique_id: str) -> UserProfilePhotos:
        small = PhotoSize(file_id=f"{file_id}_s", file_unique_id=f"{unique_id}_s", width=160, height=160)
        medium = PhotoSize(file_id=file_id, file_unique_id=unique_id, width=320, height=320)
        large = PhotoSize(file_id=f"{file_id}_l", file_unique_id=f"{unique_id}_l", width=640, height=640)
        return UserProfilePhotos(total_count=1, photos=((small, medium, large),))

    def _make_inline_update(self, query_text: str = "01", user_id: int = 999):
        iq = SimpleNamespace(
            from_user=SimpleNamespace(id=user_id),
            query=query_text,
            answer=AsyncMock(),
        )
        return SimpleNamespace(inline_query=iq), iq

    async def test_cached_photo_result_serialization_and_exact_labels(self):
        stu = {
            "_id": "stu_1",
            "major": "ceit",
            "current_semester": 3,
            "roll_number": 1,
            "roll_no": "01",
            "name": "Aung Thet Oo",
            "phone": "09972285277",
            "tg_id": 777001,
            "paid_funds": {"sports": 5000},
        }
        funds = [{"fund_id": "sports", "fund_name": "Sports", "target_amount": 5000}]
        primary, fallback = student_data.build_inline_student_result(
            stu, "ceit", funds, "AgACAgUAAxkBAAIBQProfilePhotoFileId"
        )

        self.assertIsInstance(primary, InlineQueryResultCachedPhoto)
        self.assertIsInstance(fallback, InlineQueryResultArticle)
        payload = primary.to_dict()
        self.assertEqual(payload["type"], "photo")
        self.assertEqual(payload["photo_file_id"], "AgACAgUAAxkBAAIBQProfilePhotoFileId")
        self.assertEqual(payload["title"], "01 · Aung Thet Oo")
        self.assertEqual(payload["description"], "CEIT · Semester 3 · Phone: 09972285277")
        self.assertNotIn("777001", payload["title"])
        self.assertNotIn("777001", payload["description"])
        self.assertIn("<b>Name:</b> Aung Thet Oo", payload["input_message_content"]["message_text"])
        self.assertIn("Sports:", payload["input_message_content"]["message_text"])

    async def test_inline_search_fetches_caches_and_maps_student_photos(self):
        s1 = {
            "_id": "s1", "major": "ceit", "current_semester": 3,
            "roll_number": 1, "roll_no": "01", "name": "Aung Thet Oo",
            "phone": "09972285277", "tg_id": 1111,
        }
        s2 = {
            "_id": "s2", "major": "ceit", "current_semester": 3,
            "roll_number": 2, "roll_no": "02", "name": "Bo Bo",
            "phone": "", "tg_id": 2222,  # Missing phone & no profile photo
        }
        col = InMemoryStudentCol([s1, s2])
        fake_db = SimpleNamespace(student_info=col)

        async def fake_get_photos(user_id, limit=1):
            self.assertEqual(limit, 1)
            if user_id == 1111:
                return self._make_photo_response("fid_student_1", "uid_1")
            return UserProfilePhotos(total_count=0, photos=())

        bot = SimpleNamespace(
            get_user_profile_photos=AsyncMock(side_effect=fake_get_photos),
            get_file=AsyncMock(),
        )
        ctx = SimpleNamespace(bot=bot)
        upd1, iq1 = self._make_inline_update("01")
        upd2, iq2 = self._make_inline_update("01")

        with (
            patch.object(student_data, "is_super_admin", return_value=True),
            patch.object(student_data, "get_user_major", new=AsyncMock(return_value="ceit")),
            patch.object(student_data, "is_major_authorized", new=AsyncMock(return_value=True)),
            patch.object(student_data, "get_db", return_value=fake_db),
            patch.object(student_data, "get_active_funds_for_major", new=AsyncMock(return_value=[])),
        ):
            await student_data.inline_search(upd1, ctx)
            # Second query should hit memory cache -> zero additional get_user_profile_photos calls
            await student_data.inline_search(upd2, ctx)

        self.assertEqual(bot.get_user_profile_photos.await_count, 2)
        bot.get_file.assert_not_called()

        results1 = iq1.answer.call_args.args[0]
        self.assertEqual(len(results1), 2)
        self.assertIsInstance(results1[0], InlineQueryResultCachedPhoto)
        self.assertEqual(results1[0].photo_file_id, "fid_student_1")
        self.assertEqual(results1[0].title, "01 · Aung Thet Oo")
        self.assertEqual(results1[0].description, "CEIT · Semester 3 · Phone: 09972285277")

        # Missing photo falls back cleanly to InlineQueryResultArticle; missing phone shows No Phone
        self.assertIsInstance(results1[1], InlineQueryResultArticle)
        self.assertEqual(results1[1].title, "02 · Bo Bo")
        self.assertEqual(results1[1].description, "CEIT · Semester 3 · Phone: No Phone")
        self.assertNotIn("2222", results1[1].description)

        # Verify persistent MongoDB profile_photo_cache written once for s1
        saved_s1 = next(d for d in col.docs if d["_id"] == "s1")
        self.assertEqual(saved_s1["profile_photo_cache"]["file_id"], "fid_student_1")
        self.assertEqual(saved_s1["profile_photo_cache"]["file_unique_id"], "uid_1")
        self.assertTrue(saved_s1["profile_photo_cache"]["has_photo"])

    async def test_db_photo_cache_reused_after_restart_and_refreshed_on_expiry(self):
        fresh_ts = datetime.now(timezone.utc).isoformat()
        stale_ts = (datetime.now(timezone.utc) - timedelta(hours=10)).isoformat()
        s_fresh = {
            "_id": "sf", "tg_id": 3333,
            "profile_photo_cache": {
                "file_id": "fid_from_db", "file_unique_id": "uid_db",
                "has_photo": True, "refreshed_at": fresh_ts,
            },
        }
        s_stale = {
            "_id": "ss", "tg_id": 4444,
            "profile_photo_cache": {
                "file_id": "fid_old", "file_unique_id": "uid_old",
                "has_photo": True, "refreshed_at": stale_ts,
            },
        }
        col = InMemoryStudentCol([s_fresh, s_stale])
        fake_db = SimpleNamespace(student_info=col)
        bot = SimpleNamespace(
            get_user_profile_photos=AsyncMock(return_value=self._make_photo_response("fid_new", "uid_new"))
        )

        # Fresh DB cache returns without API call
        fid_f = await student_data.get_student_profile_photo_file_id(bot, fake_db, s_fresh)
        self.assertEqual(fid_f, "fid_from_db")
        bot.get_user_profile_photos.assert_not_awaited()

        # Expired DB cache refreshes and detects updated file_unique_id
        fid_s = await student_data.get_student_profile_photo_file_id(bot, fake_db, s_stale)
        self.assertEqual(fid_s, "fid_new")
        bot.get_user_profile_photos.assert_awaited_once_with(4444, limit=1)
        self.assertEqual(col.docs[1]["profile_photo_cache"]["file_unique_id"], "uid_new")

    async def test_api_errors_and_rejected_cached_photo_fall_back_gracefully(self):
        stu = {
            "_id": "s1", "major": "ceit", "current_semester": 3,
            "roll_number": 1, "roll_no": "01", "name": "Test User",
            "phone": "09111111111", "tg_id": 5555,
        }
        col = InMemoryStudentCol([stu])
        fake_db = SimpleNamespace(student_info=col)

        # Case A: get_user_profile_photos raises TelegramError -> still returns Article result
        bot_fetch_err = SimpleNamespace(
            get_user_profile_photos=AsyncMock(side_effect=TelegramError("Flood control / timeout"))
        )
        upd_a, iq_a = self._make_inline_update("01")
        with (
            patch.object(student_data, "is_super_admin", return_value=True),
            patch.object(student_data, "get_user_major", new=AsyncMock(return_value="ceit")),
            patch.object(student_data, "is_major_authorized", new=AsyncMock(return_value=True)),
            patch.object(student_data, "get_db", return_value=fake_db),
            patch.object(student_data, "get_active_funds_for_major", new=AsyncMock(return_value=[])),
        ):
            await student_data.inline_search(upd_a, SimpleNamespace(bot=bot_fetch_err))

        res_a = iq_a.answer.call_args.args[0]
        self.assertIsInstance(res_a[0], InlineQueryResultArticle)

        # Case B: answerInlineQuery rejects CachedPhoto file_id -> retries automatically with Article fallback
        student_data._PROFILE_PHOTO_MEM_CACHE.clear()
        student_data._store_mem_photo_cache(5555, "bad_cached_fid", "uid_bad", 3600)
        iq_b = SimpleNamespace(
            from_user=SimpleNamespace(id=999),
            query="01",
            answer=AsyncMock(side_effect=[TelegramError("Bad Request: WEBPAGE_MEDIA_EMPTY"), None]),
        )
        upd_b = SimpleNamespace(inline_query=iq_b)
        with (
            patch.object(student_data, "is_super_admin", return_value=True),
            patch.object(student_data, "get_user_major", new=AsyncMock(return_value="ceit")),
            patch.object(student_data, "is_major_authorized", new=AsyncMock(return_value=True)),
            patch.object(student_data, "get_db", return_value=fake_db),
            patch.object(student_data, "get_active_funds_for_major", new=AsyncMock(return_value=[])),
        ):
            await student_data.inline_search(upd_b, SimpleNamespace(bot=SimpleNamespace()))

        self.assertEqual(iq_b.answer.await_count, 2)
        first_try = iq_b.answer.call_args_list[0].args[0]
        second_try = iq_b.answer.call_args_list[1].args[0]
        self.assertIsInstance(first_try[0], InlineQueryResultCachedPhoto)
        self.assertIsInstance(second_try[0], InlineQueryResultArticle)
        self.assertNotIn(5555, student_data._PROFILE_PHOTO_MEM_CACHE)
