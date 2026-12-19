"""Unit tests for per-student roll-assigned Fund EC resolution in /remind."""
from __future__ import annotations

import re
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from telegram.constants import ParseMode
from telegram.error import BadRequest

from handlers.finance import reports
from tests.test_roll_upgrade import RollMockCollection


def _student(
    sid: str,
    roll_no: str,
    roll_num: int | None,
    name: str,
    *,
    tg_id: int,
    major: str = "ceit",
    assigned_ec_id: int | None = None,
    assigned_ec: str | None = None,
    tg_username: str | None = None,
):
    doc = {
        "_id": sid,
        "major": major,
        "current_semester": 3,
        "roll_no": roll_no,
        "roll_number_str": roll_no,
        "name": name,
        "tg_id": tg_id,
        "tg_username": tg_username,
        "paid_funds": {},
    }
    if roll_num is not None:
        doc["roll_number"] = roll_num
    if assigned_ec_id is not None:
        doc["assigned_ec_id"] = assigned_ec_id
    if assigned_ec is not None:
        doc["assigned_ec"] = assigned_ec
    return doc


class RemindAssignedECTests(unittest.IsolatedAsyncioTestCase):
    async def test_per_roll_assigned_ec_isolation_and_unassigned_fallback(self):
        # Su Su (101) assigned to 01, 30, 40; Mg Mg (102) assigned to 02, 33, 44; Roll 05 unassigned.
        ec_roles = [
            {"major": "ceit", "user_id": 101, "nickname": "susu", "name": "Su Su", "tg_username": "susu_ec", "role": "ec"},
            {"major": "ceit", "user_id": 102, "nickname": "mgmg", "name": "Mg Mg", "tg_username": "@mgmg_ec", "role": "ec"},
            {"major": "ceit", "user_id": 103, "nickname": "other", "name": "Other EC", "tg_username": "other_ec", "role": "ec"},
        ]
        students = [
            _student("s1", "01", 1, "Stu 1", tg_id=1001, assigned_ec_id=101, assigned_ec="susu"),
            _student("s30", "30", 30, "Stu 30", tg_id=1030, assigned_ec_id=101, assigned_ec="susu"),
            _student("s40", "40", 40, "Stu 40", tg_id=1040, assigned_ec_id=101, assigned_ec="susu"),
            _student("s2", "02", 2, "Stu 2", tg_id=1002, assigned_ec_id=102, assigned_ec="mgmg"),
            _student("s33", "33", 33, "Stu 33", tg_id=1033, assigned_ec_id=102, assigned_ec="mgmg"),
            _student("s44", "44", 44, "Stu 44", tg_id=1044, assigned_ec_id=102, assigned_ec="mgmg"),
            _student("s5", "05", 5, "Stu 5", tg_id=1005),
        ]
        fake_db = SimpleNamespace(
            funds=RollMockCollection([{"major": "ceit", "fund_id": "aug", "fund_name": "August Fee", "target_amount": 12000}]),
            student_info=RollMockCollection(students),
            ec_roles=RollMockCollection(ec_roles),
            ec_ledgers=RollMockCollection([]),
        )
        sent_by_chat: dict[int, str] = {}

        async def _send_msg(*, chat_id, text, parse_mode=None):
            self.assertEqual(parse_mode, ParseMode.HTML)
            sent_by_chat[chat_id] = text
            return SimpleNamespace(message_id=chat_id)

        bot = SimpleNamespace(send_message=AsyncMock(side_effect=_send_msg), get_chat=AsyncMock())
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=999),
            message=SimpleNamespace(reply_text=AsyncMock()),
        )
        context = SimpleNamespace(args=["aug"], bot=bot)

        with (
            patch.object(reports, "get_user_major", new=AsyncMock(return_value="ceit")),
            patch.object(reports, "is_major_authorized", new=AsyncMock(return_value=True)),
            patch.object(reports, "get_db", return_value=fake_db),
            patch.object(reports.asyncio, "sleep", new=AsyncMock()),
        ):
            await reports.remind_cmd(update, context)

        # Rolls 1, 30, 40 -> ONLY Su Su (@susu_ec), singular closing line
        for uid in (1001, 1030, 1040):
            txt = sent_by_chat[uid]
            self.assertIn("🧑‍💼 တာဝန်ခံ EC: Su Su (@susu_ec)", txt)
            self.assertIn("အထက်ပါ EC ထံ အမြန်ဆုံး", txt)
            self.assertNotIn("Mg Mg", txt)
            self.assertNotIn("mgmg_ec", txt)
            self.assertNotIn("Other EC", txt)

        # Rolls 2, 33, 44 -> ONLY Mg Mg (@mgmg_ec), singular closing line
        for uid in (1002, 1033, 1044):
            txt = sent_by_chat[uid]
            self.assertIn("🧑‍💼 တာဝန်ခံ EC: Mg Mg (@mgmg_ec)", txt)
            self.assertIn("အထက်ပါ EC ထံ အမြန်ဆုံး", txt)
            self.assertNotIn("Su Su", txt)
            self.assertNotIn("susu_ec", txt)
            self.assertNotIn("Other EC", txt)

        # Unassigned Roll 5 -> preserves exact existing generic closing line, no EC names
        txt5 = sent_by_chat[1005]
        self.assertNotIn("တာဝန်ခံ EC:", txt5)
        self.assertNotIn("Su Su", txt5)
        self.assertNotIn("Mg Mg", txt5)
        self.assertIn("EC များထံအမြန်ဆုံး ပေးသွင်းပေးပါရန် မေတ္တာရပ်ခံအပ်ပါသည်။", txt5)

    async def test_missing_roll_ignores_ec_roles_and_non_fund_or_other_major_ignored(self):
        ec_roles = [
            # Non-fund allocation on Roll 1 must be ignored
            {"major": "ceit", "user_id": 201, "nickname": "att_ec", "name": "Attendance EC", "tg_username": "att_ec", "role": "ec", "allocation_type": "attendance", "rolls": [1]},
            # Different major's fund allocation on Roll 1 must be ignored
            {"major": "ep", "user_id": 202, "nickname": "ep_ec", "name": "EP EC", "tg_username": "ep_ec", "role": "ec", "allocation_type": "fund", "rolls": [1]},
        ]
        # Student with missing/invalid roll number
        no_roll_stu = _student("sx", "?", None, "No Roll", tg_id=3001, assigned_ec_id=201, assigned_ec="att_ec")
        labels_no_roll = await reports.resolve_student_fund_ec_labels(
            no_roll_stu,
            major="ceit",
            ec_roles_for_major=[r for r in ec_roles if r["major"] == "ceit"],
            other_major_ec_ids={202},
            student_by_tg_id={},
            ledger_by_ec_id={},
            ledger_by_nick={},
        )
        self.assertEqual(labels_no_roll, [])

        # Roll "01" student wrongly tagged with EP EC (202) or non-fund EC (201) -> ignored
        stu_r1_other = _student("s1", "01", 1, "Stu 1", tg_id=3002, assigned_ec_id=202, assigned_ec="ep_ec")
        labels_other = await reports.resolve_student_fund_ec_labels(
            stu_r1_other,
            major="ceit",
            ec_roles_for_major=[r for r in ec_roles if r["major"] == "ceit"],
            other_major_ec_ids={202},
            student_by_tg_id={},
            ledger_by_ec_id={},
            ledger_by_nick={},
        )
        self.assertEqual(labels_other, [])

        stu_r1_nonfund = _student("s2", "01", 1, "Stu 1", tg_id=3003, assigned_ec_id=201, assigned_ec="att_ec")
        labels_nonfund = await reports.resolve_student_fund_ec_labels(
            stu_r1_nonfund,
            major="ceit",
            ec_roles_for_major=[r for r in ec_roles if r["major"] == "ceit"],
            other_major_ec_ids={202},
            student_by_tg_id={},
            ledger_by_ec_id={},
            ledger_by_nick={},
        )
        self.assertEqual(labels_nonfund, [])

    async def test_two_fund_ecs_on_same_roll_deduplicated_with_plural_closing(self):
        ec_roles = [
            {"major": "ceit", "user_id": 101, "nickname": "ec1", "name": "EC One", "tg_username": "ec_one", "role": "ec", "rolls": ["01", 1]},
            {"major": "ceit", "user_id": 102, "nickname": "ec2", "name": "EC Two", "tg_username": "ec_two", "role": "ec", "rolls": [1]},
        ]
        stu = _student("s1", "01", 1, "Stu 1", tg_id=4001, assigned_ec_id=101, assigned_ec="ec1")
        labels = await reports.resolve_student_fund_ec_labels(
            stu,
            major="ceit",
            ec_roles_for_major=ec_roles,
            other_major_ec_ids=set(),
            student_by_tg_id={},
            ledger_by_ec_id={},
            ledger_by_nick={},
        )
        self.assertEqual(labels, ["EC One (@ec_one)", "EC Two (@ec_two)"])
        msg = reports.build_fund_reminder_text(
            major="ceit",
            student_name="Stu 1",
            fund_name="Aug",
            target_amount=5000,
            paid=0,
            remaining=5000,
            ec_labels=labels,
        )
        self.assertIn("🧑‍💼 တာဝန်ခံ EC: EC One (@ec_one), EC Two (@ec_two)", msg)
        self.assertIn("အထက်ပါ EC များထံ အမြန်ဆုံး", msg)

    async def test_username_underscore_html_escape_missing_username_fallback_and_get_chat_cache(self):
        ec_roles = [
            # EC 501 has no local username -> resolved once via bot.get_chat and cached across 1, 30, 40
            {"major": "ceit", "user_id": 501, "nickname": "su_nick", "name": "Su & Co", "role": "ec"},
            # EC 502 has no username even from get_chat (get_chat raises error) -> tg://user link, never raw tg_id
            {"major": "ceit", "user_id": 502, "nickname": "Ko Aye", "role": "ec"},
        ]
        students = [
            _student("s1", "01", 1, "Stu 1", tg_id=6001, assigned_ec_id=501, assigned_ec="su_nick"),
            _student("s30", "30", 30, "Stu 30", tg_id=6030, assigned_ec_id=501, assigned_ec="su_nick"),
            _student("s40", "40", 40, "Stu 40", tg_id=6040, assigned_ec_id=501, assigned_ec="su_nick"),
            _student("s2", "02", 2, "Stu 2", tg_id=6002, assigned_ec_id=502, assigned_ec="Ko Aye"),
        ]
        fake_db = SimpleNamespace(
            funds=RollMockCollection([{"major": "ceit", "fund_id": "aug", "fund_name": "August", "target_amount": 5000}]),
            student_info=RollMockCollection(students),
            ec_roles=RollMockCollection(ec_roles),
            ec_ledgers=RollMockCollection([]),
        )
        sent_by_chat: dict[int, str] = {}

        async def _send_msg(*, chat_id, text, parse_mode=None):
            sent_by_chat[chat_id] = text
            return SimpleNamespace(message_id=chat_id)

        async def _get_chat(uid):
            if uid == 501:
                return SimpleNamespace(username="su_su_ec", full_name="Su & Co")
            raise BadRequest("Chat not found")

        bot = SimpleNamespace(
            send_message=AsyncMock(side_effect=_send_msg),
            get_chat=AsyncMock(side_effect=_get_chat),
        )
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=999),
            message=SimpleNamespace(reply_text=AsyncMock()),
        )
        with (
            patch.object(reports, "get_user_major", new=AsyncMock(return_value="ceit")),
            patch.object(reports, "is_major_authorized", new=AsyncMock(return_value=True)),
            patch.object(reports, "get_db", return_value=fake_db),
            patch.object(reports.asyncio, "sleep", new=AsyncMock()),
        ):
            await reports.remind_cmd(update, SimpleNamespace(args=["aug"], bot=bot))

        # get_chat called ONCE for 501 (not 3 times for rolls 1, 30, 40) and once for 502
        called_ids = [call.args[0] for call in bot.get_chat.await_args_list]
        self.assertEqual(called_ids.count(501), 1)
        self.assertEqual(called_ids.count(502), 1)

        # Roll 1 shows HTML-escaped display name and underscore username untouched in HTML mode
        self.assertIn("Su &amp; Co (@su_su_ec)", sent_by_chat[6001])

        # Roll 2 failed get_chat -> reminder still sent, links to tg://user?id=502, never prints raw 502 as visible text
        txt2 = sent_by_chat[6002]
        self.assertIn("<a href='tg://user?id=502'>Ko Aye</a>", txt2)
        visible_only = re.sub(r"<[^>]+>", "", txt2)
        self.assertNotIn("502", visible_only)


if __name__ == "__main__":
    unittest.main()
