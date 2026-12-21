# tests/test_pay_topup.py
"""Mixed partial + unpaid top-up payments in /pay (cap at fund target)."""
from __future__ import annotations

import asyncio
import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from handlers.finance import fund_admin
from services import finance_service
from services.finance_service import compute_payment_delta
from tests.test_phase2_reliability import InMemoryECCollection

TARGET = 30_000
FUND_ID = "monthly"


def _student(roll, paid_funds, history=None, tg_id=None):
    return {
        "_id": f"stu_{roll}",
        "major": "ceit",
        "roll_no": f"Sem-III-CEIT-{roll:02d}",
        "roll_number": roll,
        "name": f"Student {roll}",
        "tg_id": tg_id if tg_id is not None else 10_000 + roll,
        "assigned_ec": "ec_a",
        "assigned_ec_id": 100,
        "paid_funds": paid_funds,
        "payment_history": history or [],
    }


def _paid(amount, collected_by):
    return {FUND_ID: {"amount": amount, "collected_by": collected_by}}


def _history(amount, nick, tx_id):
    return [{
        "transaction_id": tx_id,
        "fund_id": FUND_ID,
        "amount": amount,
        "date": "20-Dec-2026 10:00 AM",
        "received_by": f"{nick} (100)",
        "collector_nick": nick,
    }]


class _TxCollection(InMemoryECCollection):
    async def find_one(self, filt=None, **kwargs):
        kwargs.pop("sort", None)
        return await super().find_one(filt, **kwargs)


def _make_db(students, target=TARGET):
    return SimpleNamespace(
        student_info=InMemoryECCollection(students),
        funds=InMemoryECCollection([{
            "fund_id": FUND_ID,
            "fund_name": "Monthly Fee",
            "major": "ceit",
            "status": "active",
            "target_amount": target,
            "semester": 3,
        }]),
        fund_transactions=_TxCollection([]),
        ec_ledgers=InMemoryECCollection([]),
        audit_logs=InMemoryECCollection([]),
    )


def _find_student(db):
    async def _find(roll_query, major, allow_cross_major=False):
        number = int(str(roll_query).lstrip("0") or "0")
        for doc in db.student_info.docs:
            if doc.get("roll_number") == number:
                return copy.deepcopy(doc)
        return None
    return _find


def _nick_by_id(user_id, major):
    return {100: "ec_a", 200: "ec_b"}.get(user_id, "ec")


def _service_patches(db):
    return (
        patch.object(finance_service, "get_db", return_value=db),
        patch.object(finance_service, "find_student_by_roll_in_major", side_effect=_find_student(db)),
        patch.object(finance_service, "resolve_ec_nick_by_id_in_major", side_effect=_nick_by_id),
    )


async def _record(db, roll, amount, admin_id=200, target=TARGET):
    patches = _service_patches(db)
    for p in patches:
        p.start()
    try:
        return await finance_service.record_student_payment(
            roll_query=str(roll), fund_id=FUND_ID, amount=amount,
            admin_id=admin_id, admin_name="EC B", major="ceit",
            target_amount=target,
        )
    finally:
        for p in patches:
            p.stop()


def _doc(db, roll):
    return next(d for d in db.student_info.docs if d["roll_number"] == roll)


def test_compute_payment_delta_rules():
    assert compute_payment_delta(25_000, 30_000, TARGET) == 5_000
    assert compute_payment_delta(0, 30_000, TARGET) == 30_000
    assert compute_payment_delta(30_000, 30_000, TARGET) == 0
    assert compute_payment_delta(35_000, 30_000, TARGET) == 0
    assert compute_payment_delta(25_000, 10_000, TARGET) == 5_000
    assert compute_payment_delta(0, 10_000, TARGET) == 10_000
    assert compute_payment_delta(25_000, 10_000, 0) == 10_000
    assert compute_payment_delta(25_000, 10_000, None) == 0  # legacy rule
    assert compute_payment_delta(0, 10_000, None) == 10_000


def test_mixed_batch_topup_service_level():
    async def _run():
        db = _make_db([
            _student(14, _paid(25_000, {"ec_a": 25_000}), _history(25_000, "ec_a", "tx_a")),
            _student(15, {}),
            _student(16, _paid(30_000, {"ec_a": 30_000}), _history(30_000, "ec_a", "tx_full")),
        ])
        ok14, _, info14 = await _record(db, 14, 30_000)
        ok15, _, info15 = await _record(db, 15, 30_000)
        ok16, msg16, info16 = await _record(db, 16, 30_000)

        assert ok14 and info14["amount"] == 5_000
        assert info14["previous_paid"] == 25_000 and info14["new_paid"] == 30_000
        assert ok15 and info15["amount"] == 30_000 and info15["new_paid"] == 30_000
        assert not ok16 and info16 is None
        assert "အပြည့်ပေးပြီးသား" in msg16
        assert info14["amount"] + info15["amount"] == 35_000

        doc14 = _doc(db, 14)
        assert doc14["paid_funds"][FUND_ID]["amount"] == 30_000
        assert doc14["paid_funds"][FUND_ID]["collected_by"] == {"ec_a": 25_000, "ec_b": 5_000}
        assert [h["amount"] for h in doc14["payment_history"]] == [25_000, 5_000]
        assert _doc(db, 16)["paid_funds"][FUND_ID]["amount"] == 30_000
        assert len(_doc(db, 16)["payment_history"]) == 1
        tx_amounts = sorted(t["amount"] for t in db.fund_transactions.docs)
        assert tx_amounts == [5_000, 30_000]

    asyncio.run(_run())


def test_custom_amount_capping():
    async def _run():
        db = _make_db([
            _student(14, _paid(25_000, {"ec_a": 25_000}), _history(25_000, "ec_a", "tx_a")),
            _student(15, {}),
        ])
        ok14, _, info14 = await _record(db, 14, 10_000)
        ok15, _, info15 = await _record(db, 15, 10_000)
        assert ok14 and info14["amount"] == 5_000 and info14["new_paid"] == 30_000
        assert ok15 and info15["amount"] == 10_000 and info15["new_paid"] == 10_000
        assert info14["amount"] + info15["amount"] == 15_000

    asyncio.run(_run())


def test_legacy_int_paid_funds_topup():
    async def _run():
        db = _make_db([_student(14, {FUND_ID: 25_000})])
        ok, _, info = await _record(db, 14, 30_000)
        assert ok and info["amount"] == 5_000 and info["new_paid"] == 30_000
        entry = _doc(db, 14)["paid_funds"][FUND_ID]
        assert entry["amount"] == 30_000
        assert entry["collected_by"] == {"ec_a": 25_000, "ec_b": 5_000}

    asyncio.run(_run())


def test_zero_target_keeps_adding_without_cap():
    async def _run():
        db = _make_db([_student(14, _paid(25_000, {"ec_a": 25_000}))], target=0)
        ok, _, info = await _record(db, 14, 10_000, target=0)
        assert ok and info["amount"] == 10_000 and info["new_paid"] == 35_000

    asyncio.run(_run())


def test_multi_ec_topup_then_undo_returns_exactly_to_25000():
    async def _run():
        db = _make_db([
            _student(14, _paid(25_000, {"ec_a": 25_000}), _history(25_000, "ec_a", "tx_a")),
        ])
        ok, _, info = await _record(db, 14, 30_000, admin_id=200)
        assert ok and info["amount"] == 5_000
        doc = _doc(db, 14)
        assert doc["paid_funds"][FUND_ID]["collected_by"] == {"ec_a": 25_000, "ec_b": 5_000}

        patches = _service_patches(db)
        for p in patches:
            p.start()
        try:
            ok_undo, _, undo_info = await finance_service.undo_student_payment(
                roll_query="14", fund_id=FUND_ID, major="ceit", reversed_by_id=200,
            )
        finally:
            for p in patches:
                p.stop()

        assert ok_undo
        assert undo_info["revert_amount"] == 5_000
        assert undo_info["new_paid"] == 25_000
        doc = _doc(db, 14)
        assert doc["paid_funds"][FUND_ID]["amount"] == 25_000
        assert doc["paid_funds"][FUND_ID]["collected_by"] == {"ec_a": 25_000}
        assert [h["amount"] for h in doc["payment_history"]] == [25_000]
        reversed_txs = [t for t in db.fund_transactions.docs if t.get("status") == "reversed"]
        assert len(reversed_txs) == 1 and reversed_txs[0]["amount"] == 5_000

    asyncio.run(_run())


def _pay_flow_context(db, flow_data, bot):
    query = SimpleNamespace(
        from_user=SimpleNamespace(id=200, full_name="EC B", username="ec_b"),
        data="fundflow:confirmpay",
        message=SimpleNamespace(chat=SimpleNamespace(id=200)),
        answer=AsyncMock(),
        edit_message_reply_markup=AsyncMock(),
        edit_message_text=AsyncMock(),
    )
    update = SimpleNamespace(callback_query=query, effective_user=query.from_user)
    context = SimpleNamespace(user_data={fund_admin._FLOW_KEY: flow_data}, bot=bot)
    return update, context, query


def _handler_patches(db):
    return (
        patch.object(fund_admin, "is_major_authorized", AsyncMock(return_value=True)),
        patch.object(fund_admin, "get_db", return_value=db),
        patch.object(fund_admin, "find_student_by_roll_in_major", side_effect=_find_student(db)),
        patch.object(fund_admin, "resolve_ec_nick_by_id_in_major", side_effect=_nick_by_id),
        patch.object(fund_admin, "log_audit", AsyncMock()),
        patch.object(finance_service, "get_db", return_value=db),
        patch.object(finance_service, "find_student_by_roll_in_major", side_effect=_find_student(db)),
        patch.object(finance_service, "resolve_ec_nick_by_id_in_major", side_effect=_nick_by_id),
    )


def test_confirmpay_mixed_batch_total_and_dm_payload():
    async def _run():
        db = _make_db([
            _student(14, _paid(25_000, {"ec_a": 25_000}), _history(25_000, "ec_a", "tx_a")),
            _student(15, {}),
            _student(16, _paid(30_000, {"ec_a": 30_000}), _history(30_000, "ec_a", "tx_full")),
        ])
        flow_data = {
            "type": "pay", "step": "confirm_payment", "actor_id": 200,
            "major": "ceit", "fund_id": FUND_ID, "fund_name": "Monthly Fee",
            "amount": 30_000, "target_amount": TARGET,
            "eligible_students": [
                {"roll": "14", "query_roll": "14", "name": "Student 14", "current_paid": 25_000},
                {"roll": "15", "query_roll": "15", "name": "Student 15", "current_paid": 0},
                {"roll": "16", "query_roll": "16", "name": "Student 16", "current_paid": 30_000},
            ],
            "skipped": [],
        }
        sent = []

        async def fake_send(chat_id, text, parse_mode=None):
            sent.append((chat_id, text))

        bot = SimpleNamespace(send_message=AsyncMock(side_effect=fake_send))
        update, context, query = _pay_flow_context(db, flow_data, bot)
        patches = _handler_patches(db)
        for p in patches:
            p.start()
        try:
            await fund_admin.fund_flow_callback(update, context)
        finally:
            for p in patches:
                p.stop()

        summary = query.edit_message_text.await_args.args[0]
        assert "စုစုပေါင်း: <b>35,000 MMK</b>" in summary
        assert "+5,000 MMK (25,000 → 30,000 MMK)" in summary
        assert "+30,000 MMK (0 → 30,000 MMK)" in summary
        assert "16" in summary and "အပြည့်ပေးပြီးသား" in summary

        assert _doc(db, 14)["paid_funds"][FUND_ID]["amount"] == 30_000
        assert _doc(db, 15)["paid_funds"][FUND_ID]["amount"] == 30_000
        assert len(_doc(db, 16)["payment_history"]) == 1

        dm_by_chat = dict(sent)
        assert set(dm_by_chat) == {10_014, 10_015}
        assert "💵 ယခုသွင်းငွေ: 5,000 MMK" in dm_by_chat[10_014]
        assert "📥 စုစုပေါင်း သွင်းပြီးငွေ: 30,000 MMK" in dm_by_chat[10_014]
        assert "✨ အခြေအနေ: အပြည့်အစုံ ပေးသွင်းပြီးပါပြီ" in dm_by_chat[10_014]
        assert "💵 ယခုသွင်းငွေ: 30,000 MMK" in dm_by_chat[10_015]

    asyncio.run(_run())


def test_confirmpay_stale_preview_already_full_skips_without_dm_or_write():
    async def _run():
        # Preview thought roll 14 had 25,000; by commit time DB already has 30,000.
        db = _make_db([
            _student(14, _paid(30_000, {"ec_a": 25_000, "ec_c": 5_000}),
                     _history(25_000, "ec_a", "tx_a")),
        ])
        flow_data = {
            "type": "pay", "step": "confirm_payment", "actor_id": 200,
            "major": "ceit", "fund_id": FUND_ID, "fund_name": "Monthly Fee",
            "amount": 30_000, "target_amount": TARGET,
            "eligible_students": [
                {"roll": "14", "query_roll": "14", "name": "Student 14", "current_paid": 25_000},
            ],
            "skipped": [],
        }
        bot = SimpleNamespace(send_message=AsyncMock())
        update, context, query = _pay_flow_context(db, flow_data, bot)
        patches = _handler_patches(db)
        for p in patches:
            p.start()
        try:
            await fund_admin.fund_flow_callback(update, context)
        finally:
            for p in patches:
                p.stop()

        bot.send_message.assert_not_awaited()
        doc = _doc(db, 14)
        assert doc["paid_funds"][FUND_ID]["amount"] == 30_000
        assert doc["paid_funds"][FUND_ID]["collected_by"] == {"ec_a": 25_000, "ec_c": 5_000}
        assert len(doc["payment_history"]) == 1
        assert db.fund_transactions.docs == []
        summary = query.edit_message_text.await_args.args[0]
        assert "စုစုပေါင်း: <b>0 MMK</b>" in summary
        assert "အပြည့်ပေးပြီးသား" in summary

    asyncio.run(_run())


def test_preview_shows_deltas_total_and_skipped():
    async def _run():
        data = {
            "major": "ceit", "fund_name": "Monthly Fee", "amount": 30_000,
            "target_amount": TARGET, "receiver_name": "ec_b",
            "eligible_students": [
                {"roll": "14", "query_roll": "14", "name": "Student 14", "current_paid": 25_000},
                {"roll": "15", "query_roll": "15", "name": "Student 15", "current_paid": 0},
                {"roll": "16", "query_roll": "16", "name": "Student 16", "current_paid": 30_000},
            ],
            "skipped": [],
        }
        query = SimpleNamespace(
            message=SimpleNamespace(chat=SimpleNamespace(id=200)),
            edit_message_text=AsyncMock(),
        )
        context = SimpleNamespace(user_data={}, bot=SimpleNamespace(send_message=AsyncMock()))
        await fund_admin._show_pay_confirmation(query, context, data)
        text = query.edit_message_text.await_args.args[0]
        assert "+5,000 MMK (25,000 → 30,000 MMK)" in text
        assert "+30,000 MMK (0 → 30,000 MMK)" in text
        assert "စုစုပေါင်း ကောက်ခံမည့်ငွေ: <b>35,000 MMK</b>" in text
        assert "ကျော်ထားသော roll များ" in text
        assert "အရင်က 30,000 MMK အပြည့်ပေးပြီးသား" in text
        assert data["step"] == "confirm_payment"

    asyncio.run(_run())


def test_rolls_step_all_full_returns_no_payable_and_writes_nothing():
    async def _run():
        db = _make_db([
            _student(14, _paid(30_000, {"ec_a": 30_000})),
            _student(15, _paid(35_000, {"ec_a": 35_000})),
        ])
        flow_data = {
            "type": "pay", "step": "rolls", "actor_id": 200, "major": "ceit",
            "fund_id": FUND_ID, "fund_name": "Monthly Fee", "target_amount": TARGET,
        }
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=200, username="ec_b", first_name="EC B"),
            message=SimpleNamespace(text="14 15", reply_text=AsyncMock()),
        )
        context = SimpleNamespace(user_data={fund_admin._FLOW_KEY: flow_data})
        with (
            patch.object(fund_admin, "is_major_authorized", AsyncMock(return_value=True)),
            patch.object(fund_admin, "get_db", return_value=db),
            patch.object(fund_admin, "find_student_by_roll_in_major", side_effect=_find_student(db)),
        ):
            await fund_admin.fund_flow_text_handler(update, context)

        reply = update.message.reply_text.await_args.args[0]
        assert reply.startswith("⚠️ Payment လုပ်နိုင်သူ မရှိပါ။")
        assert "အပြည့်ပေးပြီးသား" in reply
        assert fund_admin._FLOW_KEY not in context.user_data
        assert db.fund_transactions.docs == []
        assert all(len(d["payment_history"]) == 0 for d in db.student_info.docs)

    asyncio.run(_run())


def test_rolls_step_partial_stays_eligible():
    async def _run():
        db = _make_db([
            _student(14, _paid(25_000, {"ec_a": 25_000})),
            _student(15, {}),
            _student(16, _paid(30_000, {"ec_a": 30_000})),
        ])
        flow_data = {
            "type": "pay", "step": "rolls", "actor_id": 200, "major": "ceit",
            "fund_id": FUND_ID, "fund_name": "Monthly Fee", "target_amount": TARGET,
        }
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=200, username="ec_b", first_name="EC B"),
            message=SimpleNamespace(text="14 15 16", reply_text=AsyncMock()),
        )
        context = SimpleNamespace(user_data={fund_admin._FLOW_KEY: flow_data})
        with (
            patch.object(fund_admin, "is_major_authorized", AsyncMock(return_value=True)),
            patch.object(fund_admin, "get_db", return_value=db),
            patch.object(fund_admin, "find_student_by_roll_in_major", side_effect=_find_student(db)),
        ):
            await fund_admin.fund_flow_text_handler(update, context)

        eligible = flow_data["eligible_students"]
        assert [e["roll"] for e in eligible] == ["14", "15"]
        assert eligible[0]["current_paid"] == 25_000
        assert flow_data["skipped"][0]["roll"] == "16"
        assert "အပြည့်ပေးပြီးသား" in flow_data["skipped"][0]["reason"]
        assert flow_data["step"] == "amount_choice"

    asyncio.run(_run())
