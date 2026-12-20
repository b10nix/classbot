# tests/test_pay_undo_dm.py

import asyncio
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telegram.constants import ParseMode
from telegram.error import BadRequest, Forbidden, NetworkError

from handlers.finance import fund_admin, fund_selection
from services.payment_notification_service import (
    build_payment_confirmed_dm,
    build_payment_undone_dm,
    format_actor_ec_label,
    format_dm_status_line,
    format_mm_dm_timestamp,
    send_payment_notification_dm,
)


class _StrictTruthyCollection:
    def __init__(self, doc=None):
        self._doc = doc
        self.queries = []

    def __bool__(self):
        raise NotImplementedError("Collection objects do not implement truth value testing")

    async def find_one(self, query, *args, **kwargs):
        self.queries.append(query)
        return self._doc


class _StrictTruthyDB:
    def __init__(self, fund_doc=None):
        self.funds = _StrictTruthyCollection(fund_doc)
        self.audit_logs = _StrictTruthyCollection(None)
        self.student_info = _StrictTruthyCollection(None)

    def __bool__(self):
        raise NotImplementedError("Database objects do not implement truth value testing")


def test_build_payment_confirmed_dm_variants_and_escaping():
    ts = format_mm_dm_timestamp(datetime(2026, 12, 20, 12, 45, tzinfo=timezone.utc))
    assert ts == "20 Dec 2026, 07:15 PM"

    ec_with_user = format_actor_ec_label(
        SimpleNamespace(id=999001, full_name="Su <Su>", username="@susu_ec")
    )
    assert ec_with_user == "Su &lt;Su&gt; (@susu_ec)"
    assert "999001" not in ec_with_user

    ec_without_user = format_actor_ec_label(
        SimpleNamespace(id=888777, full_name="Mg <Admin>", username=None)
    )
    assert ec_without_user == '<a href="tg://user?id=888777">Mg &lt;Admin&gt;</a>'

    # Full payment
    full_msg = build_payment_confirmed_dm(
        student_name="Aung <Phyo>",
        fund_label="August <Fee>",
        amount_added=12000,
        target_amount=12000,
        total_paid=12000,
        ec_label=ec_with_user,
        timestamp=ts,
    )
    assert "✅ PAYMENT CONFIRMED (ငွေပေးသွင်းမှု အတည်ပြုချက်)" in full_msg
    assert "👤 အမည်: Aung &lt;Phyo&gt;" in full_msg
    assert "🏷️ ရန်ပုံငွေ: August &lt;Fee&gt;" in full_msg
    assert "💵 ယခုသွင်းငွေ: 12,000 MMK" in full_msg
    assert "🎯 သတ်မှတ်ထားသော ပမာဏ: 12,000 MMK" in full_msg
    assert "📥 စုစုပေါင်း သွင်းပြီးငွေ: 12,000 MMK" in full_msg
    assert "✨ အခြေအနေ: အပြည့်အစုံ ပေးသွင်းပြီးပါပြီ" in full_msg
    assert "⚠️ ထပ်မံသွင်းရန် လိုအပ်ငွေ:" not in full_msg
    assert f"🧑‍💼 လက်ခံသူ EC: {ec_with_user}" in full_msg
    assert "🕒 မှတ်တမ်းတင်ချိန်: 20 Dec 2026, 07:15 PM" in full_msg

    # Partial payment
    partial_msg = build_payment_confirmed_dm(
        student_name="Kyaw",
        fund_label="Lab Fee",
        amount_added=5000,
        target_amount=12000,
        total_paid=5000,
        ec_label=ec_with_user,
        timestamp=ts,
    )
    assert "⚠️ ထပ်မံသွင်းရန် လိုအပ်ငွေ: 7,000 MMK" in partial_msg
    assert "✨ အခြေအနေ:" not in partial_msg

    # Overpayment (never negative remaining)
    over_msg = build_payment_confirmed_dm(
        student_name="Kyaw",
        fund_label="Lab Fee",
        amount_added=5000,
        target_amount=12000,
        total_paid=15000,
        ec_label=ec_with_user,
        timestamp=ts,
    )
    assert "✨ အခြေအနေ: အပြည့်အစုံ ပေးသွင်းပြီးပါပြီ" in over_msg
    assert "-" not in over_msg

    # Zero target amount -> omit target/remaining lines
    no_target_msg = build_payment_confirmed_dm(
        student_name="Kyaw",
        fund_label="Donation",
        amount_added=3000,
        target_amount=0,
        total_paid=3000,
        ec_label=ec_with_user,
        timestamp=ts,
    )
    assert "🎯 သတ်မှတ်ထားသော ပမာဏ:" not in no_target_msg
    assert "⚠️ ထပ်မံသွင်းရန် လိုအပ်ငွေ:" not in no_target_msg
    assert "✨ အခြေအနေ:" not in no_target_msg
    assert "📥 စုစုပေါင်း သွင်းပြီးငွေ: 3,000 MMK" in no_target_msg


def test_build_payment_undone_dm_variants():
    ec_label = "Su (@susu_ec)"
    ts = "20 Dec 2026, 07:20 PM"

    due_msg = build_payment_undone_dm(
        student_name="Su",
        fund_label="Sports Fee",
        undone_amount=5000,
        target_amount=12000,
        current_paid=5000,
        ec_label=ec_label,
        timestamp=ts,
    )
    assert "↩️ PAYMENT UNDONE (ငွေပေးသွင်းမှု ပြန်ဖျက်ခြင်း)" in due_msg
    assert "🔄 ပြန်ဖျက်လိုက်သော ပမာဏ: 5,000 MMK" in due_msg
    assert "🎯 သတ်မှတ်ထားသော ပမာဏ: 12,000 MMK" in due_msg
    assert "📥 လက်ရှိ သွင်းပြီးငွေ: 5,000 MMK" in due_msg
    assert "⚠️ ထပ်မံသွင်းရန် လိုအပ်ငွေ: 7,000 MMK" in due_msg
    assert "🧑‍💼 ပြန်ဖျက်သူ EC: Su (@susu_ec)" in due_msg
    assert "🕒 ပြင်ဆင်ချိန်: 20 Dec 2026, 07:20 PM" in due_msg

    still_full_msg = build_payment_undone_dm(
        student_name="Su",
        fund_label="Sports Fee",
        undone_amount=12000,
        target_amount=12000,
        current_paid=12000,
        ec_label=ec_label,
        timestamp=ts,
    )
    assert "✨ အခြေအနေ: အပြည့်အစုံ ပေးသွင်းပြီးပါပြီ" in still_full_msg
    assert "⚠️ ထပ်မံသွင်းရန် လိုအပ်ငွေ:" not in still_full_msg

    no_target_msg = build_payment_undone_dm(
        student_name="Su",
        fund_label="Donation",
        undone_amount=2000,
        target_amount=0,
        current_paid=0,
        ec_label=ec_label,
        timestamp=ts,
    )
    assert "🎯 သတ်မှတ်ထားသော ပမာဏ:" not in no_target_msg
    assert "⚠️ ထပ်မံသွင်းရန် လိုအပ်ငွေ:" not in no_target_msg
    assert "📥 လက်ရှိ သွင်းပြီးငွေ: 0 MMK" in no_target_msg


def test_send_payment_notification_dm_statuses():
    async def _run():
        bot = SimpleNamespace(send_message=AsyncMock())
        assert await send_payment_notification_dm(bot, None, "hi") == "missing_tg_id"
        assert await send_payment_notification_dm(bot, "invalid", "hi") == "missing_tg_id"
        assert await send_payment_notification_dm(bot, 0, "hi") == "missing_tg_id"
        bot.send_message.assert_not_awaited()

        assert await send_payment_notification_dm(bot, 123456, "hello") == "sent"
        bot.send_message.assert_awaited_once_with(
            chat_id=123456, text="hello", parse_mode=ParseMode.HTML
        )

        bot.send_message = AsyncMock(side_effect=Forbidden("bot was blocked by the user"))
        assert await send_payment_notification_dm(bot, 123456, "hello") == "unreachable"

        bot.send_message = AsyncMock(side_effect=BadRequest("Chat not found"))
        assert await send_payment_notification_dm(bot, 123456, "hello") == "unreachable"

        bot.send_message = AsyncMock(side_effect=NetworkError("timeout"))
        assert await send_payment_notification_dm(bot, 123456, "hello") == "failed"

        assert format_dm_status_line(["sent"]) == "📩 ကျောင်းသားထံ DM အတည်ပြုချက် ပို့ပြီးပါပြီ။"
        assert format_dm_status_line(["sent", "unreachable"]) == "📩 DM ပို့ပြီး: 1/2 (မပို့နိုင်: 1)"

    asyncio.run(_run())


def test_pay_confirmpay_sends_dms_after_commit_and_handles_failures():
    async def _run():
        flow_data = {
            "type": "pay",
            "step": "confirm_payment",
            "actor_id": 500,
            "major": "ceit",
            "fund_id": "aug_fee",
            "fund_name": "August Fee",
            "amount": 6000,
            "eligible_students": [
                {"roll": "CEIT-01", "query_roll": "1"},
                {"roll": "CEIT-02", "query_roll": "2"},
                {"roll": "CEIT-03", "query_roll": "3"},
            ],
        }
        fund_doc = {
            "fund_id": "aug_fee",
            "fund_name": "August Fee",
            "major": "ceit",
            "status": "active",
            "target_amount": 12000,
        }
        fake_db = _StrictTruthyDB(fund_doc=fund_doc)

        async def fake_find_student(query_roll, major):
            if str(query_roll) == "1":
                return {"roll_no": "CEIT-01", "roll_number": 1, "name": "Aye Aye", "tg_id": 11101, "paid_funds": {}}
            if str(query_roll) == "2":
                return {"roll_no": "CEIT-02", "roll_number": 2, "name": "Bo Bo", "tg_id": 11102, "paid_funds": {}}
            return {"roll_no": "CEIT-03", "roll_number": 3, "name": "Chit", "paid_funds": {}}

        async def fake_record_payment(**kwargs):
            rq = str(kwargs["roll_query"])
            if rq == "1":
                return True, "Success", {
                    "internal_id": "s1",
                    "tg_id": 11101,
                    "name": "Aye Aye",
                    "roll_no": "CEIT-01",
                    "major": "CEIT",
                    "amount": 6000,
                    "new_paid": 12000,
                    "date": "2026-12-20",
                }
            if rq == "2":
                return True, "Success", {
                    "internal_id": "s2",
                    "tg_id": 11102,
                    "name": "Bo Bo",
                    "roll_no": "CEIT-02",
                    "major": "CEIT",
                    "amount": 6000,
                    "new_paid": 6000,
                    "date": "2026-12-20",
                }
            return False, "DB error", {}

        sent_dms = []

        async def fake_send_message(chat_id, text, parse_mode=None):
            if chat_id == 11102:
                raise Forbidden("blocked")
            sent_dms.append((chat_id, text, parse_mode))

        query = SimpleNamespace(
            from_user=SimpleNamespace(id=500, full_name="Su Su", username="susu_ec"),
            data="fundflow:confirmpay",
            message=SimpleNamespace(chat=SimpleNamespace(id=500)),
            answer=AsyncMock(),
            edit_message_reply_markup=AsyncMock(),
            edit_message_text=AsyncMock(),
        )
        update = SimpleNamespace(callback_query=query, effective_user=query.from_user)
        context = SimpleNamespace(
            user_data={fund_admin._FLOW_KEY: flow_data},
            bot=SimpleNamespace(send_message=AsyncMock(side_effect=fake_send_message)),
        )

        with (
            patch.object(fund_admin, "get_user_major", AsyncMock(return_value="ceit")),
            patch.object(fund_admin, "is_major_authorized", AsyncMock(return_value=True)),
            patch.object(fund_admin, "get_db", return_value=fake_db),
            patch.object(fund_admin, "find_student_by_roll_in_major", AsyncMock(side_effect=fake_find_student)),
            patch.object(fund_admin, "record_student_payment", AsyncMock(side_effect=fake_record_payment)),
            patch.object(fund_admin, "resolve_ec_nick_by_id_in_major", AsyncMock(return_value="susu")),
            patch.object(fund_admin, "log_audit", AsyncMock()),
        ):
            await fund_admin.fund_flow_callback(update, context)

        # Only student 1 and 2 succeeded DB write -> student 3 must NEVER receive a DM.
        assert len(sent_dms) == 1
        assert sent_dms[0][0] == 11101
        assert "✅ PAYMENT CONFIRMED" in sent_dms[0][1]
        assert "✨ အခြေအနေ: အပြည့်အစုံ ပေးသွင်းပြီးပါပြီ" in sent_dms[0][1]
        assert "Su Su (@susu_ec)" in sent_dms[0][1]
        assert sent_dms[0][2] == ParseMode.HTML

        # EC summary was edited with DM count (1/2 sent because student 2 blocked the bot)
        edited_text = query.edit_message_text.await_args.args[0]
        assert "✅ <b>Batch Payment ပြီးပါပြီ</b>" in edited_text
        assert "📩 DM ပို့ပြီး: 1/2 (မပို့နိုင်: 1)" in edited_text

    asyncio.run(_run())


def test_undo_cmd_sends_dm_and_handles_no_op_and_blocked_user():
    async def _run():
        fund_doc = {"fund_id": "sports", "fund_name": "Sports Fee", "major": "ceit", "target_amount": 12000}
        fake_db = _StrictTruthyDB(fund_doc=fund_doc)

        # 1. Successful undo with DM sent
        update_ok = SimpleNamespace(
            effective_user=SimpleNamespace(id=501, full_name="Mg Admin", username=None),
            message=SimpleNamespace(reply_text=AsyncMock()),
        )
        context_ok = SimpleNamespace(
            args=["01", "sports"],
            user_data={},
            bot=SimpleNamespace(send_message=AsyncMock()),
        )
        undo_info = {
            "tg_id": 22201,
            "name": "Hla Hla",
            "roll_no": "CEIT-01",
            "major": "CEIT",
            "revert_amount": 6000,
            "tx_date": "2026-12-20",
            "new_paid": 6000,
        }

        with (
            patch.object(fund_admin, "get_user_major", AsyncMock(return_value="ceit")),
            patch.object(fund_admin, "is_major_authorized", AsyncMock(return_value=True)),
            patch.object(fund_admin, "undo_student_payment", AsyncMock(return_value=(True, "Success", undo_info))),
            patch.object(fund_admin, "get_db", return_value=fake_db),
            patch.object(fund_admin, "resolve_ec_nick_by_id_in_major", AsyncMock(return_value="mg")),
            patch.object(fund_admin, "log_audit", AsyncMock()),
        ):
            await fund_admin.undo_cmd(update_ok, context_ok)

        context_ok.bot.send_message.assert_awaited_once()
        dm_kwargs = context_ok.bot.send_message.await_args.kwargs
        assert dm_kwargs["chat_id"] == 22201
        assert dm_kwargs["parse_mode"] == ParseMode.HTML
        assert "↩️ PAYMENT UNDONE (ငွေပေးသွင်းမှု ပြန်ဖျက်ခြင်း)" in dm_kwargs["text"]
        assert "⚠️ ထပ်မံသွင်းရန် လိုအပ်ငွေ: 6,000 MMK" in dm_kwargs["text"]
        assert '<a href="tg://user?id=501">Mg Admin</a>' in dm_kwargs["text"]
        # Verify major isolation filter was passed to funds lookup
        assert any("major" in str(q) for q in fake_db.funds.queries)

        ec_reply = update_ok.message.reply_text.await_args.args[0]
        assert "📩 ကျောင်းသားထံ DM အတည်ပြုချက် ပို့ပြီးပါပြီ။" in ec_reply

        # 2. Failed/nothing-to-undo -> zero DMs
        context_noop = SimpleNamespace(
            args=["01", "sports"],
            user_data={},
            bot=SimpleNamespace(send_message=AsyncMock()),
        )
        update_noop = SimpleNamespace(
            effective_user=SimpleNamespace(id=501, full_name="Mg Admin", username=None),
            message=SimpleNamespace(reply_text=AsyncMock()),
        )
        with (
            patch.object(fund_admin, "get_user_major", AsyncMock(return_value="ceit")),
            patch.object(fund_admin, "is_major_authorized", AsyncMock(return_value=True)),
            patch.object(fund_admin, "undo_student_payment", AsyncMock(return_value=(False, "Nothing to undo", None))),
        ):
            await fund_admin.undo_cmd(update_noop, context_noop)

        context_noop.bot.send_message.assert_not_awaited()

        # 3. Blocked DM does not fail /undo
        context_blocked = SimpleNamespace(
            args=["01", "sports"],
            user_data={},
            bot=SimpleNamespace(send_message=AsyncMock(side_effect=Forbidden("blocked"))),
        )
        update_blocked = SimpleNamespace(
            effective_user=SimpleNamespace(id=501, full_name="Mg Admin", username="mgadmin"),
            message=SimpleNamespace(reply_text=AsyncMock()),
        )
        with (
            patch.object(fund_admin, "get_user_major", AsyncMock(return_value="ceit")),
            patch.object(fund_admin, "is_major_authorized", AsyncMock(return_value=True)),
            patch.object(fund_admin, "undo_student_payment", AsyncMock(return_value=(True, "Success", undo_info))),
            patch.object(fund_admin, "get_db", return_value=fake_db),
            patch.object(fund_admin, "resolve_ec_nick_by_id_in_major", AsyncMock(return_value="mg")),
            patch.object(fund_admin, "log_audit", AsyncMock()),
        ):
            await fund_admin.undo_cmd(update_blocked, context_blocked)

        blocked_reply = update_blocked.message.reply_text.await_args.args[0]
        assert "⚠️ ကျောင်းသားထံ DM ပို့၍မရပါ" in blocked_reply

    asyncio.run(_run())


def test_inline_undo_picker_confirm_sends_student_dm():
    async def _run():
        token = "u123"
        selected_opt = {
            "fund_id": "lab",
            "fund_name": "Lab Fund",
            "transaction_id": "tx1",
            "transaction_fingerprint": "fp1",
            "last_date": "2026-12-20",
            "last_amount": 5000,
        }
        flow = {
            "actor_id": 600,
            "created_at": time.time(),
            "expires_at": time.time() + 300,
            "action": "undo",
            "major": "ceit",
            "roll_query": "05",
            "selected_index": 0,
            "options": [selected_opt],
        }
        query = SimpleNamespace(
            from_user=SimpleNamespace(id=600, full_name="EC Picker", username="ec_picker"),
            data=f"finpick:confirm:{token}",
            message=SimpleNamespace(chat=SimpleNamespace(id=600), reply_text=AsyncMock()),
            answer=AsyncMock(),
            edit_message_text=AsyncMock(),
        )
        update = SimpleNamespace(callback_query=query, effective_user=query.from_user)
        context = SimpleNamespace(
            user_data={fund_selection._STATE_KEY: {token: flow}},
            args=[],
            bot=SimpleNamespace(send_message=AsyncMock()),
        )
        fake_db = _StrictTruthyDB(fund_doc={"fund_id": "lab", "fund_name": "Lab Fund", "major": "ceit", "target_amount": 5000})
        undo_info = {
            "tg_id": 33305,
            "name": "Min Min",
            "roll_no": "CEIT-05",
            "major": "CEIT",
            "revert_amount": 5000,
            "tx_date": "2026-12-20",
            "new_paid": 0,
        }

        with (
            patch.object(fund_selection, "is_major_authorized", AsyncMock(return_value=True)),
            patch.object(fund_selection, "get_db", return_value=fake_db),
            patch.object(fund_selection, "_find_student_for_undo", AsyncMock(return_value={"roll_no": "CEIT-05"})),
            patch.object(fund_selection, "list_fund_options", AsyncMock(return_value=[{"fund_id": "lab", "fund_name": "Lab Fund"}])),
            patch.object(fund_selection, "build_undo_options", return_value=[selected_opt]),
            patch.object(fund_admin, "get_user_major", AsyncMock(return_value="ceit")),
            patch.object(fund_admin, "is_major_authorized", AsyncMock(return_value=True)),
            patch.object(fund_admin, "undo_student_payment", AsyncMock(return_value=(True, "Success", undo_info))),
            patch.object(fund_admin, "get_db", return_value=fake_db),
            patch.object(fund_admin, "resolve_ec_nick_by_id_in_major", AsyncMock(return_value="ec")),
            patch.object(fund_admin, "log_audit", AsyncMock()),
        ):
            await fund_selection.fund_selection_callback(update, context)

        context.bot.send_message.assert_awaited_once()
        dm_kwargs = context.bot.send_message.await_args.kwargs
        assert dm_kwargs["chat_id"] == 33305
        assert "↩️ PAYMENT UNDONE" in dm_kwargs["text"]
        assert "EC Picker (@ec_picker)" in dm_kwargs["text"]

    asyncio.run(_run())
