"""Regression tests for bugs identified and fixed during the repository audit."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from handlers.academic import academic, skip
from handlers.admin import admin_settings
from handlers.core import custom_cmds
from handlers.finance import finance_tools
from handlers.social import approval, posts, reply
from services import finance_service, roll_change_service, roll_number_service
from utils import helpers


class FakeCursor:
    def __init__(self, rows):
        self._rows = list(rows)

    def sort(self, *args, **kwargs):
        return self

    async def to_list(self, length=None):
        return list(self._rows)


class FakeCollection:
    def __init__(self, rows=None):
        self.rows = list(rows or [])
        self.find_calls = []
        self.find_one_calls = []
        self.update_one_calls = []
        self.update_many_calls = []
        self.insert_one_calls = []
        self.find_one_and_delete_calls = []

    def find(self, query=None, projection=None):
        self.find_calls.append(query)
        return FakeCursor(self.rows)

    async def find_one(self, query=None, *args, **kwargs):
        self.find_one_calls.append(query)
        return self.rows[0] if self.rows else None

    async def find_one_and_delete(self, query=None):
        self.find_one_and_delete_calls.append(query)
        return self.rows.pop(0) if self.rows else None

    async def update_one(self, query, update, upsert=False):
        self.update_one_calls.append((query, update, upsert))
        return SimpleNamespace(modified_count=1, matched_count=1)

    async def update_many(self, query, update):
        self.update_many_calls.append((query, update))
        return SimpleNamespace(modified_count=1)

    async def insert_one(self, doc):
        self.insert_one_calls.append(doc)
        return SimpleNamespace(inserted_id="fake")


class AuditRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_admin_approval_rejects_unauthorized_user(self):
        fake_db = SimpleNamespace(
            approvers=FakeCollection([]),
            pending_posts=FakeCollection([{"post_id": "abc123", "sender_id": 1}]),
        )
        query = SimpleNamespace(
            data="aprv_abc123",
            answer=AsyncMock(),
            edit_message_text=AsyncMock(),
            message=SimpleNamespace(text="Pending"),
        )
        update = SimpleNamespace(
            callback_query=query,
            effective_user=SimpleNamespace(id=999999, first_name="Intruder", username="intruder"),
        )
        context = SimpleNamespace(bot=SimpleNamespace())

        with (
            patch.object(approval, "get_db", return_value=fake_db),
            patch.object(approval, "is_owner", return_value=False),
            patch.object(approval, "is_super_admin", return_value=False),
        ):
            await approval.admin_approval_action(update, context)

        query.answer.assert_awaited_once()
        self.assertTrue(query.answer.await_args.kwargs.get("show_alert"))
        self.assertEqual(fake_db.pending_posts.find_one_and_delete_calls, [])

    async def test_post_action_blocks_unauthorized_target_group(self):
        query = SimpleNamespace(
            data="send_post_-100999",
            answer=AsyncMock(),
            edit_message_text=AsyncMock(),
            message=SimpleNamespace(chat_id=123, message_id=456),
        )
        update = SimpleNamespace(
            callback_query=query,
            effective_user=SimpleNamespace(id=42, first_name="User", username="u"),
        )
        context = SimpleNamespace(
            user_data={"post_msg": "hello"},
            bot=SimpleNamespace(username="testbot", send_message=AsyncMock()),
            job_queue=None,
        )

        with (
            patch.object(posts, "get_allowed_groups", new=AsyncMock(return_value=[-100111])),
            patch.object(posts, "update_user_cooldown", new=AsyncMock()) as cd_mock,
            patch.object(posts, "increment_daily_limit", new=AsyncMock()) as dl_mock,
        ):
            await posts.post_action(update, context)

        context.bot.send_message.assert_not_awaited()
        cd_mock.assert_not_awaited()
        dl_mock.assert_not_awaited()
        self.assertIn("Access Denied", query.edit_message_text.await_args.args[0])

    async def test_confess_action_does_not_consume_quota_when_db_unavailable(self):
        query = SimpleNamespace(
            data="send_confess_-100111",
            answer=AsyncMock(),
            edit_message_text=AsyncMock(),
            message=SimpleNamespace(chat_id=123, message_id=456),
        )
        update = SimpleNamespace(
            callback_query=query,
            effective_user=SimpleNamespace(id=42, first_name="User", username="u"),
        )
        context = SimpleNamespace(
            user_data={"msg": "secret"},
            bot=SimpleNamespace(edit_message_text=AsyncMock()),
            job_queue=None,
        )

        with (
            patch.object(posts, "get_db", return_value=None),
            patch.object(posts, "update_user_cooldown", new=AsyncMock()) as cd_mock,
            patch.object(posts, "increment_daily_limit", new=AsyncMock()) as dl_mock,
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            await posts.confess_action(update, context)

        cd_mock.assert_not_awaited()
        dl_mock.assert_not_awaited()
        self.assertIn("Database Unavailable", query.edit_message_text.await_args.args[0])

    async def test_spend_and_allocate_reject_non_positive_amounts(self):
        for amount_arg in ("0", "-5000"):
            with self.subTest(amount=amount_arg):
                reply_mock = AsyncMock()
                update = SimpleNamespace(
                    effective_user=SimpleNamespace(id=1, username="ec1"),
                    message=SimpleNamespace(reply_text=reply_mock),
                )
                context = SimpleNamespace(args=[amount_arg, "snacks"])
                with (
                    patch.object(finance_tools, "get_user_major", new=AsyncMock(return_value="ceit")),
                    patch.object(finance_tools, "is_major_authorized", new=AsyncMock(return_value=True)),
                    patch.object(finance_tools, "compute_ec_dashboard", new=AsyncMock()) as dash_mock,
                ):
                    await finance_tools.spend_cmd(update, context)
                dash_mock.assert_not_awaited()
                reply_mock.assert_awaited_once()

                alloc_reply = AsyncMock()
                alloc_update = SimpleNamespace(
                    effective_user=SimpleNamespace(id=1, username="ec1"),
                    message=SimpleNamespace(reply_text=alloc_reply),
                )
                alloc_context = SimpleNamespace(args=["ec2", amount_arg])
                with (
                    patch.object(finance_tools, "get_user_major", new=AsyncMock(return_value="ceit")),
                    patch.object(finance_tools, "is_major_authorized", new=AsyncMock(return_value=True)),
                    patch.object(finance_tools, "resolve_ec_in_major", new=AsyncMock()) as res_mock,
                ):
                    await finance_tools.allocate_fund(alloc_update, alloc_context)
                res_mock.assert_not_awaited()
                alloc_reply.assert_awaited_once()

    async def test_daily_limit_and_user_cooldown_reject_negative_values(self):
        reply_mock = AsyncMock()
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=1),
            message=SimpleNamespace(reply_text=reply_mock),
        )
        with (
            patch.object(admin_settings, "is_owner", return_value=True),
            patch.object(admin_settings, "get_db") as db_mock,
        ):
            await admin_settings.set_daily_limit_cmd(update, SimpleNamespace(args=["-1"]))
            await admin_settings.set_user_cooldown_cmd(update, SimpleNamespace(args=["123", "-5"]))
        db_mock.assert_not_called()
        self.assertEqual(reply_mock.await_count, 2)

    async def test_del_class_and_clear_day_usage_escape_html_tags(self):
        reply_del = AsyncMock()
        reply_clear = AsyncMock()
        await academic.del_class(
            SimpleNamespace(message=SimpleNamespace(reply_text=reply_del)),
            SimpleNamespace(args=[]),
        )
        await academic.clear_day(
            SimpleNamespace(message=SimpleNamespace(reply_text=reply_clear)),
            SimpleNamespace(args=[]),
        )
        del_text = reply_del.await_args.args[0]
        clear_text = reply_clear.await_args.args[0]
        self.assertIn("&lt;Day&gt;", del_text)
        self.assertIn("&lt;Time&gt;", del_text)
        self.assertIn("&lt;Day&gt;", clear_text)
        self.assertNotIn("<Day>", del_text)
        self.assertNotIn("<Day>", clear_text)

    async def test_skip_receive_missed_guards_zero_total(self):
        reply_mock = AsyncMock(return_value=SimpleNamespace(message_id=99))
        update = SimpleNamespace(
            effective_chat=SimpleNamespace(id=10),
            message=SimpleNamespace(message_id=11, text="1", reply_text=reply_mock),
        )
        context = SimpleNamespace(user_data={"skip_total": 0}, job_queue=None)
        state = await skip.skip_receive_missed(update, context)
        self.assertEqual(state, -1)  # ConversationHandler.END
        reply_mock.assert_awaited_once()

    async def test_add_custom_cmd_ignores_digits_in_bot_username(self):
        fake_db = SimpleNamespace(custom_cmds=FakeCollection())
        msg = SimpleNamespace(
            text="/addcmd3@mybot123 trigger caption",
            delete=AsyncMock(),
            reply_to_message=SimpleNamespace(photo=[SimpleNamespace(file_id="photo_123")]),
        )
        update = SimpleNamespace(
            message=msg,
            effective_chat=SimpleNamespace(id=-1001, type="supergroup"),
            effective_user=SimpleNamespace(id=1),
        )
        context = SimpleNamespace(
            args=["trigger", "caption"],
            bot=SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=5))),
            job_queue=None,
        )
        with (
            patch.object(custom_cmds, "is_admin_check", new=AsyncMock(return_value=True)),
            patch.object(custom_cmds, "get_db", return_value=fake_db),
        ):
            await custom_cmds.add_custom_cmd(update, context)

        self.assertEqual(len(fake_db.custom_cmds.update_one_calls), 1)
        saved_doc = fake_db.custom_cmds.update_one_calls[0][1]["$set"]
        self.assertEqual(saved_doc["style"], 3)
        self.assertEqual(saved_doc["file_id"], "photo_123")

    async def test_reconcile_legacy_records_scopes_by_major_in_shared_db(self):
        fake_db = SimpleNamespace(
            student_info=FakeCollection([]),
            academic_settings=FakeCollection([]),
        )
        with (
            patch.object(roll_number_service, "is_major_database_enabled", return_value=False),
            patch.object(roll_number_service, "get_db", return_value=fake_db),
        ):
            await roll_number_service.reconcile_legacy_student_records(dry_run=True, major="ep")

        self.assertEqual(fake_db.student_info.find_calls, [{"major": "ep"}])

    async def test_finalize_handles_legacy_roman_semester_without_crashing(self):
        students = [
            {
                "_id": "stu1",
                "tg_id": 1001,
                "name": "Student One",
                "major": "ceit",
                "roll_no": "01",
                "roll_number": 1,
                "current_semester": 3,
                "roll_change_used": True,
                "roll_change_used_request_id": "req_old",
            },
            {
                "_id": "stu2",
                "tg_id": 1002,
                "name": "Student Two",
                "major": "ceit",
                "roll_no": "02",
                "roll_number": 2,
                "current_semester": 3,
            },
        ]
        academic_settings_col = FakeCollection([
            {"major": "ceit", "current_semester": 3, "academic_year": "2026-2027", "roll_change_window": {"active": False}},
        ])
        roll_requests_col = MagicMock()
        roll_requests_col.find_one = AsyncMock(side_effect=[
            None,  # in_progress check
            {"_id": "req_old", "semester": "II", "academic_year": "2025-2026"},
        ])
        roll_requests_col.find = MagicMock(return_value=FakeCursor([
            {
                "_id": "req_staged",
                "student_record_id": "stu2",
                "student_tg_id": 1002,
                "student_name": "Student Two",
                "old_roll_number": 2,
                "old_student_semester": 3,
                "new_roll_number": 5,
                "approved_roll_number": 5,
                "new_roll_no": "05",
            }
        ]))
        fake_db = SimpleNamespace(
            academic_settings=academic_settings_col,
            roll_change_requests=roll_requests_col,
            student_info=FakeCollection(students),
        )

        with patch.object(roll_change_service, "get_db", return_value=fake_db):
            with self.assertRaises(roll_change_service.RollChangeError) as ctx:
                await roll_change_service.finalize_roll_change_requests("ceit", 99)

        self.assertIn("Roll Change Request မတင်ရသေးပါ", str(ctx.exception))

    async def test_username_sync_update_hook_caches_unchanged_username(self):
        helpers._USERNAME_SYNC_CACHE.clear()
        fake_db = SimpleNamespace(
            student_info=FakeCollection(),
            pending_posts=FakeCollection(),
        )
        user_v1 = SimpleNamespace(id=555, username="alpha")
        user_v2 = SimpleNamespace(id=555, username="beta")

        with patch.object(helpers, "get_db", return_value=fake_db):
            await helpers.sync_user_username_on_update(SimpleNamespace(effective_user=user_v1), None)
            await helpers.sync_user_username_on_update(SimpleNamespace(effective_user=user_v1), None)
            await helpers.sync_user_username_on_update(SimpleNamespace(effective_user=user_v2), None)

        self.assertEqual(len(fake_db.student_info.update_many_calls), 2)
        self.assertEqual(len(fake_db.pending_posts.update_many_calls), 2)

    async def test_compute_vault_summary_queries_funds_once(self):
        funds_col = FakeCollection([
            {"fund_id": "sports", "fund_name": "Sports", "major": "ceit", "status": "active", "semester": 3, "academic_year": "2026-2027"}
        ])
        fake_db = SimpleNamespace(
            funds=funds_col,
            sys_config=FakeCollection([]),
            fund_transactions=FakeCollection([]),
            student_info=FakeCollection([{"paid_funds": {"SPORTS": 5000}}]),
            ec_ledgers=FakeCollection([]),
        )
        with (
            patch.object(finance_service, "get_db", return_value=fake_db),
            patch.object(finance_service, "get_major_semester_context", new=AsyncMock(return_value=(3, "2026-2027"))),
        ):
            summary = await finance_service.compute_vault_summary("ceit")

        self.assertEqual(len(funds_col.find_calls), 1)
        self.assertEqual(summary["total_collected"], 5000.0)

    def test_get_paid_amount_for_fund_is_case_insensitive(self):
        student = {"paid_funds": {"SPORTS": {"amount": 3500}}}
        self.assertEqual(finance_service.get_paid_amount_for_fund(student, "sports"), 3500)

    async def test_reply_receive_uses_published_post_message_for_log(self):
        fake_db = SimpleNamespace(
            published_posts=FakeCollection([
                {
                    "post_id": "p1",
                    "msg": "Original post body",
                    "targets": [{"chat_id": -1001, "msg_id": 77}],
                }
            ]),
            pending_posts=FakeCollection([]),
        )
        reply_msg = AsyncMock()
        update = SimpleNamespace(
            message=SimpleNamespace(text="Nice post", reply_text=reply_msg),
            effective_user=SimpleNamespace(id=55, first_name="Tester", username="tester"),
            effective_chat=SimpleNamespace(id=55),
        )
        context = SimpleNamespace(
            user_data={"reply_target_id": "p1", "reply_group_id": -1001, "reply_signature": "Anon"},
            bot=SimpleNamespace(delete_message=AsyncMock(), send_message=AsyncMock()),
        )

        with (
            patch.object(reply, "get_db", return_value=fake_db),
            patch.object(reply, "get_allowed_groups", new=AsyncMock(return_value=[-1001])),
            patch.object(reply, "get_user_identity", new=AsyncMock(return_value="🦊")),
            patch.object(reply, "LOG_GROUP_ID", -100999),
        ):
            await reply.reply_receive(update, context)

        log_call = context.bot.send_message.await_args_list[1]
        self.assertIn("Original post body", log_call.kwargs["text"])


if __name__ == "__main__":
    unittest.main()
