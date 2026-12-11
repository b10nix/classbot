"""Tests for Inline Search InlineQueryResultArticle UI and formatting."""
from __future__ import annotations

from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from telegram import InlineQueryResultArticle, InlineQueryResultCachedPhoto

from handlers.student import student_data


class InMemoryStudentCol:
    def __init__(self, docs=None):
        self.docs = [dict(d) for d in (docs or [])]

    def find(self, filt=None):
        return SimpleNamespace(to_list=AsyncMock(return_value=[dict(d) for d in self.docs]))


class InlineArticleSearchTests(unittest.IsolatedAsyncioTestCase):
    def _make_inline_update(self, query_text: str = "01", user_id: int = 999):
        iq = SimpleNamespace(
            from_user=SimpleNamespace(id=user_id),
            query=query_text,
            answer=AsyncMock(),
        )
        return SimpleNamespace(inline_query=iq), iq

    async def test_build_inline_student_result_uses_article_with_exact_format(self):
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
        result = student_data.build_inline_student_result(stu, "ceit", funds)

        self.assertIsInstance(result, InlineQueryResultArticle)
        self.assertNotIsInstance(result, InlineQueryResultCachedPhoto)

        payload = result.to_dict()
        self.assertEqual(payload["type"], "article")
        self.assertEqual(payload["title"], "01 · Aung Thet Oo")
        self.assertEqual(payload["description"], "CEIT · Semester 3 · Phone: 09972285277")
        self.assertNotIn("[CEIT", payload["title"])
        self.assertNotIn("Sem 3]", payload["title"])
        self.assertNotIn("777001", payload["title"])
        self.assertNotIn("777001", payload["description"])
        self.assertIsNone(payload.get("thumbnail_url"))
        self.assertIn("<b>Name:</b> Aung Thet Oo", payload["input_message_content"]["message_text"])
        self.assertIn("Sports:", payload["input_message_content"]["message_text"])

    async def test_inline_search_returns_articles_and_handles_missing_phone_without_photo_calls(self):
        s1 = {
            "_id": "s1", "major": "ceit", "current_semester": 3,
            "roll_number": 1, "roll_no": "01", "name": "Aung Thet Oo",
            "phone": "09972285277", "tg_id": 1111,
        }
        s2 = {
            "_id": "s2", "major": "ep", "current_semester": 2,
            "roll_number": 2, "roll_no": "02", "name": "Bo Bo",
            "phone": "", "tg_id": 2222,
        }
        fake_db = SimpleNamespace(student_info=InMemoryStudentCol([s1, s2]))
        bot = SimpleNamespace(
            get_user_profile_photos=AsyncMock(),
            get_file=AsyncMock(),
        )
        ctx = SimpleNamespace(bot=bot)
        upd, iq = self._make_inline_update("01")

        with (
            patch.object(student_data, "is_super_admin", return_value=True),
            patch.object(student_data, "get_user_major", new=AsyncMock(return_value="ceit")),
            patch.object(student_data, "is_major_authorized", new=AsyncMock(return_value=True)),
            patch.object(student_data, "get_db", return_value=fake_db),
            patch.object(student_data, "get_active_funds_for_major", new=AsyncMock(return_value=[])),
        ):
            await student_data.inline_search(upd, ctx)

        bot.get_user_profile_photos.assert_not_called()
        bot.get_file.assert_not_called()

        results = iq.answer.call_args.args[0]
        self.assertEqual(len(results), 2)
        for res in results:
            self.assertIsInstance(res, InlineQueryResultArticle)
            self.assertIsNone(res.thumbnail_url)

        self.assertEqual(results[0].title, "01 · Aung Thet Oo")
        self.assertEqual(results[0].description, "CEIT · Semester 3 · Phone: 09972285277")
        self.assertEqual(results[1].title, "02 · Bo Bo")
        self.assertEqual(results[1].description, "EP · Semester 2 · Phone: No Phone")
        self.assertNotIn("1111", results[0].description)
        self.assertNotIn("2222", results[1].description)
