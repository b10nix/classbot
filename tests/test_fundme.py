import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telegram.error import BadRequest

from handlers.finance import fundme
from handlers.finance.fundme import (
    callback_data,
    classify_students,
    format_fundme_report,
    is_active_student,
    student_matches_ec,
)


def student(roll, paid=None, **kw):
    doc = {
        "roll_no": f"Sem-III-CEIT-{roll:02d}",
        "roll_number": roll,
        "major": "ceit",
        "assigned_ec_id": 111,
        "assigned_ec": "susu",
        "paid_funds": {},
    }
    if paid is not None:
        doc["paid_funds"] = {"aug": paid}
    doc.update(kw)
    return doc


class FakeCursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, *a, **k):
        return self

    async def to_list(self, length=None):
        return list(self.rows)


class FakeCollection:
    def __init__(self, rows):
        self.rows = rows

    def find(self, query=None):
        rows = self.rows
        # Mimic Mongo major scoping for student_info-shaped docs.
        if rows and "major" in rows[0]:
            rows = [r for r in rows if r.get("major") in ("ceit", None)]
        if query and "user_id" in query:
            rows = [r for r in rows if r.get("user_id") == query["user_id"]
                    and r.get("major") == query.get("major", r.get("major"))]
        return FakeCursor(rows)

    async def find_one(self, query=None):
        return self.rows[0] if self.rows else None


class FakeDB:
    def __init__(self, students=None, funds=None, roles=None):
        self.student_info = FakeCollection(students or [])
        self.funds = FakeCollection(funds or [])
        self.ec_roles = FakeCollection(roles or [])


class TestClassification(unittest.TestCase):
    def test_paid_partial_unpaid_dict_and_legacy(self):
        data = classify_students([
            student(1, {"amount": 12000, "collected_by": "other_ec"}),
            student(2, 5000),
            student(3, 0),
            student(10, 20000.0),  # overpayment counts as Paid
            student(4),
        ], "aug", 12000)
        self.assertEqual([r["label"] for r in data["paid"]], ["01", "10"])
        self.assertEqual(data["partial"][0]["label"], "02")
        self.assertEqual(data["partial"][0]["remaining"], 7000)
        self.assertEqual([r["label"] for r in data["unpaid"]], ["03", "04"])
        self.assertEqual(data["remaining_total"], 7000 + 12000 + 12000)

    def test_numeric_roll_sorting(self):
        data = classify_students([student(10), student(2), student(1)], "aug", 100)
        self.assertEqual([r["label"] for r in data["unpaid"]], ["01", "02", "10"])

    def test_target_zero(self):
        data = classify_students([student(1, 500), student(2, 0)], "aug", 0)
        self.assertEqual(len(data["paid"]), 1)
        self.assertEqual(data["partial"], [])
        text = format_fundme_report(
            major="ceit", fund={"fund_name": "Free", "target_amount": 0},
            ec_label="susu", data=data)
        self.assertNotIn("Target:", text)
        self.assertNotIn("ကျန်ရှိငွေ", text)

    def test_ec_matching_includes_own_unassigned_record(self):
        own = student(1, assigned_ec_id=None, assigned_ec=None, tg_id=111)
        self.assertTrue(student_matches_ec(own, 111, {"susu"}))
        # user_id field / string ids work too.
        self.assertTrue(student_matches_ec(
            student(1, assigned_ec_id="", assigned_ec="unassigned", user_id="111"),
            111, {"susu"}))
        self.assertTrue(student_matches_ec(student(2, assigned_ec_id=None), 111, {"susu"}))
        self.assertTrue(student_matches_ec(student(3, assigned_ec="@SuSu"), 999, {"susu"}))
        # Generic assigned_ec with no own record stays excluded.
        self.assertFalse(student_matches_ec(student(4, assigned_ec="ec", assigned_ec_id=None), 111, {"susu"}))
        self.assertFalse(student_matches_ec(student(5, assigned_ec="other", assigned_ec_id=222), 111, {"susu"}))
        # Unassigned student belonging to someone else stays excluded.
        self.assertFalse(student_matches_ec(
            student(6, assigned_ec_id=None, assigned_ec=None, tg_id=999), 111, {"susu"}))
        # Own record explicitly assigned to a different EC is excluded.
        self.assertFalse(student_matches_ec(
            student(7, assigned_ec_id=222, assigned_ec="other", tg_id=111), 111, {"susu"}))
        self.assertFalse(student_matches_ec(
            student(7, assigned_ec_id=None, assigned_ec="other", tg_id=111), 111, {"susu"}))

    def _visible(self, students, user_id=111, nicknames=frozenset({"susu"})):
        return [s for s in students
                if s.get("major") == "ceit" and is_active_student(s)
                and student_matches_ec(s, user_id, set(nicknames))]

    def test_19_assigned_plus_unassigned_self_is_20(self):
        rows = [student(i, 12000) for i in range(1, 20)]
        rows.append(student(20, 5000, assigned_ec_id=None, assigned_ec=None, tg_id=111))
        data = classify_students(self._visible(rows), "aug", 12000)
        self.assertEqual(data["total_students"], 20)
        self.assertEqual([r["label"] for r in data["partial"]], ["20"])
        self.assertEqual(data["partial"][0]["remaining"], 7000)
        self.assertEqual(data["collected"], 19 * 12000 + 5000)
        self.assertEqual(data["remaining_total"], 7000)

    def test_19_assigned_plus_self_assigned_to_self_is_20(self):
        rows = [student(i, 12000) for i in range(1, 20)]
        rows.append(student(20, 0, tg_id=111))  # assigned_ec_id=111 by default
        data = classify_students(self._visible(rows), "aug", 12000)
        self.assertEqual(data["total_students"], 20)
        self.assertEqual([r["label"] for r in data["unpaid"]], ["20"])

    def test_self_other_major_or_inactive_excluded(self):
        rows = [
            student(1, assigned_ec_id=None, assigned_ec=None, tg_id=111, major="ep"),
            student(2, assigned_ec_id=None, assigned_ec=None, tg_id=111, status="transferred"),
            student(3, assigned_ec_id=None, assigned_ec=None, tg_id=111, status="inactive"),
        ]
        self.assertEqual(self._visible(rows), [])

    def test_callback_data_short_for_long_fund_ids(self):
        for action in ("p", "r", "pg", "list", "noop"):
            data = callback_data(action, 123456789012, 999)
            self.assertLessEqual(len(data.encode()), 64)
            self.assertTrue(data.startswith("fme:"))

    def test_format_escaping_single_manager_and_empty(self):
        data = classify_students([], "aug", 12000)
        text = format_fundme_report(
            major="ceit",
            fund={"fund_name": "A<B>&C", "target_amount": 12000,
                  "assignment_mode": "single_manager", "managed_by": "boss<x>"},
            ec_label="susu", data=data)
        self.assertIn("A&lt;B&gt;&amp;C", text)
        self.assertIn("Single Manager Fund", text)
        self.assertIn("/assign_ec", text)
        self.assertIn("မရှိပါ", text)

    def test_format_long_partial_is_safe(self):
        rows = [student(i, 100) for i in range(1, 400)]
        data = classify_students(rows, "aug", 12000)
        text = format_fundme_report(
            major="ceit", fund={"fund_name": "Aug", "target_amount": 12000},
            ec_label="susu", data=data)
        self.assertLessEqual(len(text), 4096)


class TestHandlers(unittest.IsolatedAsyncioTestCase):
    def _context(self):
        return SimpleNamespace(bot_data={}, user_data={}, args=[])

    async def test_picker_only_active_funds(self):
        message = SimpleNamespace(reply_text=AsyncMock())
        update = SimpleNamespace(effective_user=SimpleNamespace(id=111), message=message)
        options = [
            {"fund_id": "x" * 200, "fund_name": "Active", "target_amount": 100, "status": "active"},
            {"fund_id": "old", "fund_name": "Archived", "target_amount": 100, "status": "archived"},
        ]
        with patch.object(fundme, "get_user_major", AsyncMock(return_value="ceit")), \
             patch.object(fundme, "is_major_authorized", AsyncMock(return_value=True)), \
             patch.object(fundme, "list_fund_options", AsyncMock(return_value=options)) as loader:
            await fundme.fundme_cmd(update, self._context())
        loader.assert_awaited_once_with("ceit", "report")
        markup = message.reply_text.await_args.kwargs["reply_markup"]
        buttons = [b for row in markup.inline_keyboard for b in row]
        self.assertEqual([b.text for b in buttons], ["Active"])
        self.assertTrue(all(len(b.callback_data.encode()) <= 64 for b in buttons))

    async def test_no_active_funds_notice(self):
        message = SimpleNamespace(reply_text=AsyncMock())
        update = SimpleNamespace(effective_user=SimpleNamespace(id=111), message=message)
        with patch.object(fundme, "get_user_major", AsyncMock(return_value="ceit")), \
             patch.object(fundme, "is_major_authorized", AsyncMock(return_value=True)), \
             patch.object(fundme, "list_fund_options", AsyncMock(return_value=[])):
            await fundme.fundme_cmd(update, self._context())
        self.assertIn("Fund မရှိသေးပါ", message.reply_text.await_args.args[0])

    async def _seeded_context(self):
        ctx = self._context()
        fundme._states(ctx)[111] = {
            "major": "ceit",
            "options": [{"fund_id": "aug", "fund_name": "August", "target_amount": 12000, "status": "active"}],
            "expires_at": 9999999999,
        }
        return ctx

    def _query(self, user_id=111, data="fme:p:111:0"):
        return SimpleNamespace(
            data=data,
            from_user=SimpleNamespace(id=user_id, username="susu"),
            answer=AsyncMock(),
            edit_message_text=AsyncMock(),
        )

    async def test_select_fund_isolation(self):
        students = [
            student(1, {"amount": 12000, "collected_by": "other"}),
            student(2, 5000),
            student(3, assigned_ec_id=222, assigned_ec="other"),
            student(4, assigned_ec_id=None, assigned_ec=None),
            student(5, status="transferred"),
            student(6, major="ep"),
            student(7, assigned_ec_id=None, assigned_ec=None, tg_id=111),
            student(8),
        ]
        db = FakeDB(students=students,
                    funds=[{"fund_id": "aug", "fund_name": "August", "target_amount": 12000, "major": "ceit"}],
                    roles=[{"user_id": 111, "major": "ceit", "nickname": "susu", "active": True}])
        query = self._query()
        update = SimpleNamespace(callback_query=query)
        with patch.object(fundme, "is_major_authorized", AsyncMock(return_value=True)), \
             patch.object(fundme, "get_db", return_value=db), \
             patch.object(fundme, "get_shared_db", return_value=db):
            await fundme.fundme_callback(update, await self._seeded_context())
        text = query.edit_message_text.await_args.args[0]
        # 01, 02, 08 assigned + 07 = caller's own unassigned record.
        self.assertIn("တာဝန်ယူထားသူ: <b>4 ဦး</b>", text)
        self.assertIn("01", text)
        self.assertIn("07", text)
        self.assertIn("ကျန် 7,000", text)
        self.assertIn("08", text)
        markup = query.edit_message_text.await_args.kwargs["reply_markup"]
        labels = [b.text for row in markup.inline_keyboard for b in row]
        self.assertIn("🔄 Refresh", labels)

    async def test_other_user_cannot_click(self):
        query = self._query(user_id=222)
        update = SimpleNamespace(callback_query=query)
        await fundme.fundme_callback(update, await self._seeded_context())
        query.answer.assert_awaited_once()
        self.assertTrue(query.answer.await_args.kwargs["show_alert"])
        query.edit_message_text.assert_not_awaited()

    async def test_refresh_not_modified_and_back(self):
        ctx = await self._seeded_context()
        db = FakeDB(students=[student(1, 12000)],
                    funds=[{"fund_id": "aug", "fund_name": "August", "target_amount": 12000}],
                    roles=[{"user_id": 111, "major": "ceit", "nickname": "susu"}])
        query = self._query(data="fme:r:111:0")
        query.edit_message_text = AsyncMock(side_effect=BadRequest("Message is not modified"))
        with patch.object(fundme, "is_major_authorized", AsyncMock(return_value=True)), \
             patch.object(fundme, "get_db", return_value=db), \
             patch.object(fundme, "get_shared_db", return_value=db):
            await fundme.fundme_callback(SimpleNamespace(callback_query=query), ctx)
            back = self._query(data="fme:list:111")
            with patch.object(fundme, "list_fund_options", AsyncMock(return_value=[
                    {"fund_id": "aug", "fund_name": "August", "target_amount": 1, "status": "active"}])):
                await fundme.fundme_callback(SimpleNamespace(callback_query=back), ctx)
        self.assertIn("Fund ကို ရွေးပါ", back.edit_message_text.await_args.args[0])

    async def test_query_too_old_ignored(self):
        query = SimpleNamespace(answer=AsyncMock(side_effect=BadRequest("Query is too old")))
        await fundme._safe_answer(query)  # must not raise


if __name__ == "__main__":
    unittest.main()
