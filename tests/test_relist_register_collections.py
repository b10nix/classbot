"""Unit tests for /relist headcount management, /register audit fixes, and Collection group fallback."""
from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from telegram.error import BadRequest, Forbidden
from telegram.ext import ConversationHandler

from handlers.finance import collections, reports
from handlers.student import user as register_user
from services import major_service, roll_mapping_service
from tests.test_roll_upgrade import RollMockCollection


def _make_relist_db(
    students=None,
    *,
    major="ceit",
    semester=3,
    academic_year="2026-2027",
    expected_total=None,
    reserved_rolls=None,
):
    setting = {
        "major": major,
        "current_semester": semester,
        "academic_year": academic_year,
    }
    if expected_total is not None:
        setting.update({
            "list_total_students": expected_total,
            "list_total_semester": semester,
            "list_total_academic_year": academic_year,
        })
    return SimpleNamespace(
        academic_settings=RollMockCollection([setting]),
        student_info=RollMockCollection(students or []),
        reserved_rolls=RollMockCollection(reserved_rolls or []),
        roll_operation_previews=RollMockCollection([]),
        roll_change_requests=RollMockCollection([]),
        audit_logs=RollMockCollection([]),
    )


def _stu(sid: str, roll: int, name: str = "Student", *, major: str = "ceit", sem=3, tg_id: int | None = None, status: str | None = None):
    doc = {
        "_id": sid,
        "major": major,
        "current_semester": sem,
        "roll_number": roll,
        "roll_number_str": f"{roll:02d}",
        "roll_no": f"{roll:02d}",
        "name": name,
        "tg_id": tg_id if tg_id is not None else (2000 + roll),
        "roll_history": [],
        "paid_funds": {"sports": 5000},
    }
    if status is not None:
        doc["status"] = status
    return doc


class RelistTests(unittest.IsolatedAsyncioTestCase):
    async def test_ec_blocked_from_other_major_and_out_of_range(self):
        fake_db = _make_relist_db([_stu("s1", 1)], expected_total=5)
        reply = AsyncMock()
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=101),
            effective_message=SimpleNamespace(reply_text=reply),
        )
        with (
            patch.object(reports, "is_super_admin", return_value=False),
            patch.object(reports, "get_user_major", new=AsyncMock(return_value="ceit")),
            patch.object(reports, "is_major_authorized", new=AsyncMock(side_effect=lambda uid, m=None: m in (None, "ceit"))),
            patch.object(reports, "get_db", return_value=fake_db),
        ):
            await reports.relist_cmd(update, SimpleNamespace(args=["ep", "60"]))
            self.assertIn("မရှိပါ", reply.await_args.args[0])

            for bad_arg in ("0", "-3", "1000", "abc", "²"):
                await reports.relist_cmd(update, SimpleNamespace(args=[bad_arg]))
                self.assertIn("❌", reply.await_args.args[0])

    async def test_relist_blocks_below_active_occupied_or_reserved_roll(self):
        students = [_stu("s1", 1), _stu("s2", 2), _stu("s5", 5)]
        reserved = [{
            "_id": "res_8",
            "major": "ceit",
            "semester": 3,
            "academic_year": "2026-2027",
            "roll_number": 8,
            "status": "active",
        }]
        fake_db = _make_relist_db(students, expected_total=10, reserved_rolls=reserved)
        reply = AsyncMock()
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=101),
            effective_message=SimpleNamespace(reply_text=reply),
        )
        with (
            patch.object(reports, "is_super_admin", return_value=False),
            patch.object(reports, "get_user_major", new=AsyncMock(return_value="ceit")),
            patch.object(reports, "is_major_authorized", new=AsyncMock(return_value=True)),
            patch.object(reports, "get_db", return_value=fake_db),
        ):
            await reports.relist_cmd(update, SimpleNamespace(args=["7"]))

        msg = reply.await_args.args[0]
        self.assertIn("Blocked", msg)
        self.assertIn("8", msg)
        self.assertEqual(fake_db.roll_operation_previews.docs, [])
        self.assertEqual(fake_db.academic_settings.docs[0]["list_total_students"], 10)

    async def test_super_admin_view_and_preview_confirm_idempotent_with_audit(self):
        students = [_stu("s1", 1), _stu("s2", 2)]
        reserved = [{
            "_id": "res_4",
            "major": "ep",
            "semester": 3,
            "academic_year": "2026-2027",
            "roll_number": 4,
            "status": "active",
        }]
        fake_db = _make_relist_db(students, major="ep", expected_total=5, reserved_rolls=reserved)
        fake_db.student_info.docs[0]["major"] = "ep"
        fake_db.student_info.docs[1]["major"] = "ep"
        reply = AsyncMock()
        sa_update = SimpleNamespace(
            effective_user=SimpleNamespace(id=999),
            effective_message=SimpleNamespace(reply_text=reply),
        )

        with (
            patch.object(reports, "is_super_admin", return_value=True),
            patch.object(reports, "get_user_major", new=AsyncMock(return_value="ceit")),
            patch.object(reports, "is_major_authorized", new=AsyncMock(return_value=True)),
            patch.object(reports, "get_db", return_value=fake_db),
        ):
            # View mode (/relist ep)
            await reports.relist_cmd(sa_update, SimpleNamespace(args=["ep"]))
            self.assertIn("OFFICIAL STUDENT COUNT", reply.await_args.args[0])
            self.assertIn("04", reply.await_args.args[0])

            # Update preview (/relist ep 8)
            await reports.relist_cmd(sa_update, SimpleNamespace(args=["ep", "8"]))
            preview_text = reply.await_args.args[0]
            self.assertIn("5 → 8", preview_text)
            self.assertIn("+3", preview_text)
            self.assertEqual(len(fake_db.roll_operation_previews.docs), 1)
            token = fake_db.roll_operation_previews.docs[0]["_id"]

            # Confirm callback + duplicate click
            edit = AsyncMock()
            cb_update = SimpleNamespace(
                effective_user=SimpleNamespace(id=999),
                callback_query=SimpleNamespace(
                    data=f"rl:ok:{token}",
                    answer=AsyncMock(),
                    edit_message_text=edit,
                ),
            )
            await reports.relist_callback(cb_update, SimpleNamespace())
            self.assertEqual(fake_db.academic_settings.docs[0]["list_total_students"], 8)
            self.assertEqual(len(fake_db.audit_logs.docs), 1)
            self.assertEqual(fake_db.audit_logs.docs[0]["action"], "relist_total_students")
            self.assertEqual(fake_db.audit_logs.docs[0]["details"]["old_total"], 5)
            self.assertEqual(fake_db.audit_logs.docs[0]["details"]["new_total"], 8)
            self.assertEqual(fake_db.reserved_rolls.docs[0]["roll_number"], 4)

            # Second click is idempotent
            await reports.relist_callback(cb_update, SimpleNamespace())
            self.assertIn("အတည်ပြုပြီးသား", edit.await_args.args[0])

        # Projection immediately reflects new list_total_students (8)
        proj = await roll_mapping_service.build_roll_projection(
            fake_db, major="ep", semester=3, academic_year="2026-2027"
        )
        self.assertEqual(proj["expected_count"], 8)


class RegisterAuditTests(unittest.IsolatedAsyncioTestCase):
    async def test_transferred_student_does_not_block_roll_and_cannot_phone_update(self):
        transferred = _stu("s4", 4, "Dropped Stu", sem="III", tg_id=777, status="transferred")
        fake_db = _make_relist_db([transferred])

        # Active student slot 4 is NOT blocked by transferred record
        dup = await register_user._find_roll_in_semester(fake_db, "ceit", 4, "04", 3)
        self.assertIsNone(dup)

        # Transferred user running /register gets clear block message (not update_phone prompt)
        reply = AsyncMock()
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=777),
            effective_chat=SimpleNamespace(type="private"),
            message=SimpleNamespace(reply_text=reply),
        )
        context = SimpleNamespace(user_data={})
        with patch.object(register_user, "find_student_record_by_user_id", new=AsyncMock(return_value=(transferred, "ceit"))):
            state = await register_user.user_register_start(update, context)
        self.assertEqual(state, ConversationHandler.END)
        self.assertIn("Transferred/Dropout", reply.await_args.args[0])

    async def test_roman_semester_record_isolation(self):
        sem2_stu = _stu("s10", 10, "Old Sem Stu", sem="II", tg_id=888)
        fake_db = _make_relist_db([sem2_stu], semester=3)
        dup_sem3 = await register_user._find_roll_in_semester(fake_db, "ceit", 10, "10", 3)
        self.assertIsNone(dup_sem3)
        dup_sem2 = await register_user._find_roll_in_semester(fake_db, "ceit", 10, "10", 2)
        self.assertIsNotNone(dup_sem2)

    async def test_register_blocks_reserved_roll_at_lookup_and_confirm(self):
        fake_db = _make_relist_db(
            [],
            reserved_rolls=[{
                "_id": "r22",
                "major": "ceit",
                "semester": 3,
                "academic_year": "2026-2027",
                "roll_number": 22,
                "status": "active",
            }],
        )
        edit = AsyncMock()
        update = SimpleNamespace(
            callback_query=SimpleNamespace(edit_message_text=edit, answer=AsyncMock()),
            effective_user=SimpleNamespace(id=501, username="stu501"),
            message=None,
        )
        context = SimpleNamespace(user_data={"register_roll_int": 22, "register_roll_str": "22"})
        with (
            patch.object(register_user, "get_current_semester", new=AsyncMock(return_value=3)),
            patch.object(register_user, "get_db", return_value=fake_db),
        ):
            state = await register_user._ask_name_for_major(update, context, "ceit")
        self.assertEqual(state, ConversationHandler.END)
        self.assertIn("Reserved Gap", edit.await_args.args[0])

    async def test_concurrent_confirm_double_tap_and_avatar_failure_isolation(self):
        fake_db = _make_relist_db([], expected_total=60)

        async def _find_user(uid):
            for doc in fake_db.student_info.docs:
                if doc.get("tg_id") == uid:
                    return doc, "ceit"
            return None, None

        shared_user_data = {
            "register_mode": "new",
            "register_major": "ceit",
            "register_semester": 3,
            "register_roll_int": 60,
            "register_roll_str": "60",
            "register_name": "Aung Aung",
            "register_phone": "09123456789",
            "register_hostel": False,
        }
        q1 = SimpleNamespace(
            data="register_confirm",
            answer=AsyncMock(side_effect=BadRequest("Query is too old")),
            edit_message_text=AsyncMock(),
        )
        q2 = SimpleNamespace(
            data="register_confirm",
            answer=AsyncMock(),
            edit_message_text=AsyncMock(),
        )
        u1 = SimpleNamespace(callback_query=q1, effective_user=SimpleNamespace(id=505, username="aung"))
        u2 = SimpleNamespace(callback_query=q2, effective_user=SimpleNamespace(id=505, username="aung"))
        c1 = SimpleNamespace(user_data=shared_user_data)
        c2 = SimpleNamespace(user_data=shared_user_data)

        with (
            patch.object(register_user, "find_student_record_by_user_id", side_effect=_find_user),
            patch.object(register_user, "get_db", return_value=fake_db),
            patch.object(register_user, "get_active_funds_for_major", new=AsyncMock(return_value=[])),
            patch.object(register_user, "schedule_avatar_refreshes", side_effect=RuntimeError("Supabase down")),
        ):
            await asyncio.gather(
                register_user.user_register_confirm_callback(u1, c1),
                register_user.user_register_confirm_callback(u2, c2),
            )

        # Only one record inserted despite concurrent double-tap and avatar hook failure!
        self.assertEqual(len(fake_db.student_info.docs), 1)
        self.assertEqual(fake_db.student_info.docs[0]["roll_number"], 60)
        self.assertIn("အောင်မြင်ပါသည်", q1.edit_message_text.await_args.args[0])

    async def test_unicode_superscript_roll_rejected_cleanly(self):
        reply = AsyncMock()
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=506),
            message=SimpleNamespace(text="²", reply_text=reply),
        )
        state = await register_user.user_register_receive_roll(update, SimpleNamespace(user_data={}))
        self.assertEqual(state, register_user.REGISTER_ROLL)
        self.assertIn("ဂဏန်းသီးသန့်", reply.await_args.args[0])


class CollectionGroupFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_target_resolution_channel_first_then_group_with_thread_then_none(self):
        # 1. Major with configured channel -> selects channel
        db_with_channel = SimpleNamespace(
            collection_channels=RollMockCollection([{"major": "ceit", "channel_id": -100111, "channel_title": "CEIT Chan"}]),
            group_routes=RollMockCollection([{"group_id": -100222, "primary_major": "ceit"}]),
        )
        with (
            patch.object(collections, "get_shared_db", return_value=db_with_channel),
            patch.dict("os.environ", {"CEIT_CHANNEL": ""}, clear=False),
        ):
            tgt = await collections.resolve_collection_target("ceit")
        self.assertEqual(tgt["target_type"], "channel")
        self.assertEqual(tgt["chat_id"], -100111)

        # 2. Major without channel -> falls back to group chat + topic thread_id
        db_group_only = SimpleNamespace(
            collection_channels=RollMockCollection([]),
            group_routes=RollMockCollection([{
                "group_id": -100333,
                "primary_major": "ep",
                "message_thread_id": 42,
                "group_title": "EP GP",
            }]),
        )
        with (
            patch.object(collections, "get_shared_db", return_value=db_group_only),
            patch.object(collections, "MAJOR_GROUP_IDS", {}),
            patch.dict("os.environ", {"EP_CHANNEL": "", "EP_GROUP_ID": "", "EP_GROUP": ""}, clear=False),
        ):
            tgt_gp = await collections.resolve_collection_target("ep")
        self.assertEqual(tgt_gp["target_type"], "group")
        self.assertEqual(tgt_gp["chat_id"], -100333)
        self.assertEqual(tgt_gp["thread_id"], 42)

        # 3. Neither channel nor group -> returns None and /collect aborts gracefully
        db_none = SimpleNamespace(
            collection_channels=RollMockCollection([]),
            group_routes=RollMockCollection([]),
        )
        reply = AsyncMock()
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=10),
            effective_chat=SimpleNamespace(type="private"),
            message=SimpleNamespace(reply_text=reply),
        )
        with (
            patch.object(collections, "get_shared_db", return_value=db_none),
            patch.object(collections, "MAJOR_GROUP_IDS", {}),
            patch.object(collections, "get_user_major", new=AsyncMock(return_value="mc")),
            patch.object(collections, "is_major_authorized", new=AsyncMock(return_value=True)),
            patch.dict("os.environ", {"MC_CHANNEL": "", "MC_GROUP_ID": "", "MC_GROUP": ""}, clear=False),
        ):
            state = await collections.collect_start(update, SimpleNamespace(user_data={}))
        self.assertEqual(state, ConversationHandler.END)
        self.assertIn("Group Chat ID", reply.await_args.args[0])

    async def test_group_publish_pin_failure_does_not_abort_and_persisted_target_reused(self):
        fake_db = SimpleNamespace(
            collections=RollMockCollection([]),
            collection_channels=RollMockCollection([{"major": "ep", "channel_id": -100999}]),
            audit_logs=RollMockCollection([]),
        )
        sent_msg = SimpleNamespace(message_id=777)
        bot = SimpleNamespace(
            username="plumber_test_bot",
            send_message=AsyncMock(return_value=sent_msg),
            edit_message_text=AsyncMock(),
            pin_chat_message=AsyncMock(side_effect=Forbidden("Not enough rights to pin a message")),
        )
        query = SimpleNamespace(
            answer=AsyncMock(),
            edit_message_text=AsyncMock(),
        )
        deadline = datetime.now(timezone.utc) + timedelta(days=2)
        context = SimpleNamespace(
            bot=bot,
            user_data={
                collections._WIZARD_KEY: {
                    "major": "ep",
                    "channel_id": None,
                    "target_chat_id": -100333,
                    "target_type": "group",
                    "target_thread_id": 42,
                    "created_by": 10,
                    "title": "EP Lab Coat",
                    "price": 15000,
                    "deadline_dt": deadline,
                }
            },
        )
        update = SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=10))

        with (
            patch.object(collections, "is_major_authorized", new=AsyncMock(return_value=True)),
            patch.object(collections, "get_shared_db", return_value=fake_db),
        ):
            state = await collections.collect_confirm_publish(update, context)

        self.assertEqual(state, ConversationHandler.END)
        # Published to group topic with message_thread_id=42 even though pin_chat_message failed
        bot.send_message.assert_awaited_once()
        self.assertEqual(bot.send_message.await_args.kwargs["chat_id"], -100333)
        self.assertEqual(bot.send_message.await_args.kwargs["message_thread_id"], 42)
        bot.pin_chat_message.assert_awaited_once()

        saved = fake_db.collections.docs[0]
        self.assertEqual(saved["target_chat_id"], -100333)
        self.assertEqual(saved["target_message_id"], 777)
        self.assertEqual(saved["target_type"], "group")
        self.assertEqual(saved["target_thread_id"], 42)
        self.assertIn("Group မှာ Post တင်ပြီးပါပြီ", query.edit_message_text.await_args.args[0])

        # Later update/close MUST still edit stored group target (-100333), ignoring newly added channel (-100999)!
        await collections.sync_channel_post(bot, saved)
        self.assertEqual(bot.edit_message_text.await_args.kwargs["chat_id"], -100333)
        self.assertEqual(bot.edit_message_text.await_args.kwargs["message_id"], 777)

        # Reminder in group includes message_thread_id and reply_to_message_id
        rem_query = SimpleNamespace(
            data=f"colm:rem_chan:{saved['col_id']}",
            from_user=SimpleNamespace(id=10),
            answer=AsyncMock(),
            edit_message_text=AsyncMock(),
        )
        with (
            patch.object(collections, "get_user_major", new=AsyncMock(return_value="ep")),
            patch.object(collections, "is_major_authorized", new=AsyncMock(return_value=True)),
            patch.object(collections, "get_shared_db", return_value=fake_db),
        ):
            await collections.collection_callback(
                SimpleNamespace(callback_query=rem_query),
                SimpleNamespace(bot=bot),
            )
        self.assertEqual(bot.send_message.await_args.kwargs["chat_id"], -100333)
        self.assertEqual(bot.send_message.await_args.kwargs["reply_to_message_id"], 777)
        self.assertEqual(bot.send_message.await_args.kwargs["message_thread_id"], 42)

    async def test_legacy_collection_doc_backward_compatibility(self):
        legacy_published = {
            "col_id": "leg1",
            "major": "ceit",
            "title": "Legacy Event",
            "status": "open",
            "published_post": {"chat_id": -100555, "msg_id": 88},
            "entries": [],
        }
        self.assertEqual(
            collections._get_collection_target(legacy_published),
            (-100555, 88, "channel", None),
        )
        very_old = {"col_id": "old1", "major": "ceit", "channel_id": -100444}
        self.assertEqual(
            collections._get_collection_target(very_old),
            (-100444, None, "channel", None),
        )


class PartialMajorOnboardingTests(unittest.IsolatedAsyncioTestCase):
    def _make_shared_db(self, route_docs=None):
        return SimpleNamespace(
            user_settings=RollMockCollection([]),
            ec_roles=RollMockCollection([]),
            group_routes=RollMockCollection(route_docs or []),
            student_info=RollMockCollection([]),
        )

    async def test_partial_config_single_match_proceeds_and_skips_unconfigured_groups(self):
        # Only 3 of 7 majors configured (CEIT, EP via default map; MC via group_routes); zero/None ignored.
        default_groups = {
            -100101: {"ceit"},
            -100102: {"ep"},
        }
        shared = self._make_shared_db([
            {"group_id": -100103, "primary_major": "mc"},
            {"group_id": 0, "primary_major": "ec"},
            {"group_id": None, "primary_major": "civil"},
        ])
        checked_chat_ids: list[int] = []

        async def _get_member(*, chat_id, user_id):
            checked_chat_ids.append(chat_id)
            return SimpleNamespace(status="member" if chat_id == -100101 else "left")

        bot = SimpleNamespace(get_chat_member=AsyncMock(side_effect=_get_member))
        major_service._LAST_UNCONFIGURED_LOG_STATE = None

        with (
            patch.object(major_service, "get_shared_db", return_value=shared),
            patch.object(major_service, "is_super_admin", return_value=False),
            patch.object(major_service, "find_student_record_by_user_id", new=AsyncMock(return_value=(None, None))),
            patch.object(major_service, "GROUP_DEFAULT_MAJORS", default_groups),
        ):
            majors, err = await major_service.resolve_user_major_candidates_from_groups(555, bot)

        self.assertIsNone(err)
        self.assertEqual(majors, ["ceit"])
        self.assertEqual(set(checked_chat_ids), {-100101, -100102, -100103})
        self.assertNotIn(0, checked_chat_ids)
        self.assertNotIn(None, checked_chat_ids)

    async def test_partial_config_multi_match_returns_all_matched_candidates(self):
        default_groups = {-100101: {"ceit"}, -100102: {"ep"}}
        shared = self._make_shared_db([{"group_id": -100103, "primary_major": "mc"}])
        bot = SimpleNamespace(
            get_chat_member=AsyncMock(
                side_effect=lambda *, chat_id, user_id: SimpleNamespace(
                    status="member" if chat_id in (-100101, -100103) else "left"
                )
            )
        )
        with (
            patch.object(major_service, "get_shared_db", return_value=shared),
            patch.object(major_service, "is_super_admin", return_value=False),
            patch.object(major_service, "find_student_record_by_user_id", new=AsyncMock(return_value=(None, None))),
            patch.object(major_service, "GROUP_DEFAULT_MAJORS", default_groups),
        ):
            majors, err = await major_service.resolve_user_major_candidates_from_groups(555, bot)

        self.assertIsNone(err)
        self.assertEqual(majors, ["ceit", "mc"])

    async def test_partial_config_zero_matches_shows_helpful_user_message(self):
        default_groups = {-100101: {"ceit"}, -100102: {"ep"}}
        shared = self._make_shared_db()
        bot = SimpleNamespace(get_chat_member=AsyncMock(return_value=SimpleNamespace(status="left")))

        with (
            patch.object(major_service, "get_shared_db", return_value=shared),
            patch.object(major_service, "is_super_admin", return_value=False),
            patch.object(major_service, "find_student_record_by_user_id", new=AsyncMock(return_value=(None, None))),
            patch.object(major_service, "GROUP_DEFAULT_MAJORS", default_groups),
        ):
            majors, err = await major_service.resolve_user_major_candidates_from_groups(555, bot)

        self.assertEqual(majors, [])
        self.assertIsNotNone(err)
        self.assertNotIn("Major Group mapping မပြည့်စုံသေးပါ", err)
        self.assertIn("Member မဖြစ်သေးခြင်း", err)

    async def test_zero_configured_majors_fails_closed_with_admin_error(self):
        shared = self._make_shared_db()
        bot = SimpleNamespace(get_chat_member=AsyncMock())

        with (
            patch.object(major_service, "get_shared_db", return_value=shared),
            patch.object(major_service, "is_super_admin", return_value=False),
            patch.object(major_service, "find_student_record_by_user_id", new=AsyncMock(return_value=(None, None))),
            patch.object(major_service, "GROUP_DEFAULT_MAJORS", {}),
        ):
            majors, err = await major_service.resolve_user_major_candidates_from_groups(555, bot)

        self.assertEqual(majors, [])
        self.assertIn("Major Group များကို မသတ်မှတ်ရသေးပါ", err)
        bot.get_chat_member.assert_not_awaited()

    async def test_configured_group_api_error_fails_closed_without_misassigning(self):
        default_groups = {-100101: {"ceit"}, -100102: {"ep"}}
        shared = self._make_shared_db()

        async def _flaky_get_member(*, chat_id, user_id):
            if chat_id == -100101:
                return SimpleNamespace(status="member")
            raise BadRequest("Chat not found or bot lacks permission")

        bot = SimpleNamespace(get_chat_member=AsyncMock(side_effect=_flaky_get_member))
        with (
            patch.object(major_service, "get_shared_db", return_value=shared),
            patch.object(major_service, "is_super_admin", return_value=False),
            patch.object(major_service, "find_student_record_by_user_id", new=AsyncMock(return_value=(None, None))),
            patch.object(major_service, "GROUP_DEFAULT_MAJORS", default_groups),
        ):
            majors, err = await major_service.resolve_user_major_candidates_from_groups(555, bot)

        self.assertEqual(majors, [])
        self.assertIn("စစ်ဆေးမှု မပြည့်စုံပါ", err)

    async def test_throttled_unconfigured_major_warning_does_not_spam(self):
        default_groups = {-100101: {"ceit"}}
        shared = self._make_shared_db()
        bot = SimpleNamespace(get_chat_member=AsyncMock(return_value=SimpleNamespace(status="member")))
        major_service._LAST_UNCONFIGURED_LOG_STATE = None

        with (
            patch.object(major_service, "get_shared_db", return_value=shared),
            patch.object(major_service, "is_super_admin", return_value=False),
            patch.object(major_service, "find_student_record_by_user_id", new=AsyncMock(return_value=(None, None))),
            patch.object(major_service, "GROUP_DEFAULT_MAJORS", default_groups),
            patch.object(major_service.logger, "warning") as warn_mock,
        ):
            await major_service.resolve_user_major_candidates_from_groups(555, bot)
            await major_service.resolve_user_major_candidates_from_groups(556, bot)

        self.assertEqual(warn_mock.call_count, 1)


if __name__ == "__main__":
    unittest.main()
