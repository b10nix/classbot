"""Phase 3 stress & regression tests: financial integrity, transactions, recovery, caches, and jobs."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import main as bot_main
from services import finance_service
from tests.test_phase2_reliability import InMemoryECCollection
from utils import helpers


class FakeSession:
    def __init__(self):
        self.committed = False
        self.aborted = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def start_transaction(self):
        session = self

        class _Tx:
            async def __aenter__(self):
                return session

            async def __aexit__(self, exc_type, exc, tb):
                if exc_type is not None:
                    session.aborted = True
                else:
                    session.committed = True
                return False

        return _Tx()


class FakeSessionCollection(InMemoryECCollection):
    async def find_one(self, filt=None, **kwargs):
        return await super().find_one(filt)

    async def insert_one(self, doc, **kwargs):
        return await super().insert_one(doc)

    async def update_one(self, filt, update, upsert=False, **kwargs):
        return await super().update_one(filt, update, upsert=upsert)


class Phase3FinancialStressTests(unittest.IsolatedAsyncioTestCase):
    def _make_db(self, collected_amount: int, *, session_capable: bool = False):
        col_cls = FakeSessionCollection if session_capable else InMemoryECCollection
        ec_ledgers = col_cls([
            {
                "_id": "ledger_1",
                "major": "ceit",
                "ec_id": 100,
                "user_id": 100,
                "username": "ec1",
                "total_spent": 0,
                "transferred_in": 0,
                "transferred_out": 0,
                "expenses": [],
                "applied_transfer_ids": [],
            }
        ])
        students = col_cls([
            {
                "_id": "stu_1",
                "major": "ceit",
                "roll_no": "Sem-III-CEIT-01",
                "roll_number": 1,
                "name": "Student One",
                "assigned_ec": "ec1",
                "assigned_ec_id": 100,
                "paid_funds": {"sports": {"amount": collected_amount, "collected_by": {"ec1": collected_amount}}},
                "payment_history": [
                    {
                        "transaction_id": "tx_initial_1",
                        "fund_id": "sports",
                        "amount": collected_amount,
                        "date": "05-Dec-2026 10:00 AM",
                        "collector_nick": "ec1",
                    }
                ] if collected_amount > 0 else [],
            }
        ])
        funds = col_cls([
            {
                "fund_id": "sports",
                "fund_name": "Sports",
                "major": "ceit",
                "status": "active",
                "semester": 3,
                "academic_year": "2026-2027",
            }
        ])
        transfers = col_cls([])
        fund_transactions = col_cls([])
        sys_config = col_cls([])

        db_ns = SimpleNamespace(
            ec_ledgers=ec_ledgers,
            student_info=students,
            funds=funds,
            sys_config=sys_config,
            transfers=transfers,
            fund_transactions=fund_transactions,
        )
        if session_capable:
            session = FakeSession()
            db_ns.client = SimpleNamespace(start_session=AsyncMock(return_value=session))
            db_ns._last_session = session
        return db_ns

    async def test_five_simultaneous_spends_never_overdraw(self):
        fake_db = self._make_db(collected_amount=10_000)
        with (
            patch.object(finance_service, "get_db", return_value=fake_db),
            patch.object(finance_service, "resolve_ec_nick_by_id_in_major", new=AsyncMock(return_value="ec1")),
            patch.object(finance_service, "get_major_semester_context", new=AsyncMock(return_value=(3, "2026-2027"))),
        ):
            results = await asyncio.gather(*[
                finance_service.record_ec_spend(
                    major="ceit",
                    user_id=100,
                    username="ec1",
                    amount=3_000,
                    reason=f"Expense {i}",
                    expense_date="2026-12-05 10:00",
                    max_retries=8,
                )
                for i in range(5)
            ])

        succeeded = [r for r in results if r[0]]
        self.assertEqual(len(succeeded), 3)
        ledger = fake_db.ec_ledgers.docs[0]
        self.assertEqual(ledger["total_spent"], 9_000)
        self.assertLessEqual(ledger["total_spent"], 10_000)

    async def test_five_simultaneous_transfers_conserve_balances(self):
        fake_db = self._make_db(collected_amount=10_000)
        with (
            patch.object(finance_service, "get_db", return_value=fake_db),
            patch.object(finance_service, "resolve_ec_nick_by_id_in_major", new=AsyncMock(return_value="ec1")),
            patch.object(finance_service, "get_major_semester_context", new=AsyncMock(return_value=(3, "2026-2027"))),
        ):
            results = await asyncio.gather(*[
                finance_service.transfer_ec_allocation(
                    major="ceit",
                    sender_id=100,
                    sender_username="ec1",
                    receiver_id=200,
                    receiver_username="ec2",
                    amount=3_000,
                    transfer_date="2026-12-05",
                    max_retries=8,
                )
                for _ in range(5)
            ])

        succeeded = [r for r in results if r[0]]
        self.assertEqual(len(succeeded), 3)
        sender_ledger = next(d for d in fake_db.ec_ledgers.docs if d.get("ec_id") == 100)
        receiver_ledger = next(d for d in fake_db.ec_ledgers.docs if d.get("ec_id") == 200)
        self.assertEqual(sender_ledger["transferred_out"], 9_000)
        self.assertEqual(receiver_ledger["transferred_in"], 9_000)
        completed_txs = [t for t in fake_db.transfers.docs if t.get("status") == "completed"]
        self.assertEqual(len(completed_txs), 3)

    async def test_concurrent_payment_and_spend_remain_consistent(self):
        fake_db = self._make_db(collected_amount=5_000)
        fake_db.student_info.docs.append({
            "_id": "stu_2",
            "major": "ceit",
            "roll_no": "Sem-III-CEIT-02",
            "roll_number": 2,
            "name": "Student Two",
            "assigned_ec": "ec1",
            "assigned_ec_id": 100,
            "paid_funds": {},
            "payment_history": [],
        })
        with (
            patch.object(finance_service, "get_db", return_value=fake_db),
            patch.object(finance_service, "resolve_ec_nick_by_id_in_major", new=AsyncMock(return_value="ec1")),
            patch.object(finance_service, "get_major_semester_context", new=AsyncMock(return_value=(3, "2026-2027"))),
        ):
            pay_res, spend_res = await asyncio.gather(
                finance_service.record_student_payment(
                    roll_query="02",
                    fund_id="sports",
                    amount=5_000,
                    admin_id=100,
                    admin_name="EC1",
                    major="ceit",
                ),
                finance_service.record_ec_spend(
                    major="ceit",
                    user_id=100,
                    username="ec1",
                    amount=4_000,
                    reason="Supplies",
                    expense_date="2026-12-05 10:00",
                ),
            )
            dash = await finance_service.compute_ec_dashboard(100, ["ec1"], major="ceit")

        self.assertTrue(pay_res[0])
        self.assertTrue(spend_res[0])
        self.assertEqual(dash["grand_total_collected"], 10_000)
        self.assertEqual(dash["total_spent"], 4_000)
        self.assertEqual(dash["net_in_hand"], 6_000)

    async def test_concurrent_undo_during_spend_rolls_back_negative_balance(self):
        fake_db = self._make_db(collected_amount=10_000)
        original_compute = finance_service.compute_ec_dashboard
        call_count = 0

        async def compute_with_interleaved_undo(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 2:
                # Simulate an undo committing right after the CAS debit before post-check.
                fake_db.student_info.docs[0]["paid_funds"]["sports"]["amount"] = 0
            return await original_compute(*args, **kwargs)

        with (
            patch.object(finance_service, "get_db", return_value=fake_db),
            patch.object(finance_service, "resolve_ec_nick_by_id_in_major", new=AsyncMock(return_value="ec1")),
            patch.object(finance_service, "get_major_semester_context", new=AsyncMock(return_value=(3, "2026-2027"))),
            patch.object(finance_service, "compute_ec_dashboard", side_effect=compute_with_interleaved_undo),
        ):
            ok, msg, _ = await finance_service.record_ec_spend(
                major="ceit",
                user_id=100,
                username="ec1",
                amount=10_000,
                reason="Race spend",
                expense_date="2026-12-05 10:00",
            )

        self.assertFalse(ok)
        self.assertIn("ငွေမလုံလောက်ပါ", msg)
        ledger = fake_db.ec_ledgers.docs[0]
        self.assertEqual(ledger["total_spent"], 0)
        self.assertEqual(ledger["expenses"], [])

    async def test_interrupted_transfer_recovery_is_idempotent(self):
        fake_db = self._make_db(collected_amount=10_000)
        fake_db.ec_ledgers.docs[0]["transferred_out"] = 4_000
        fake_db.transfers.docs.append({
            "_id": "tx_doc_1",
            "transfer_id": "interrupted_tx_1",
            "major": "ceit",
            "from_id": 100,
            "from_username": "ec1",
            "to_id": 200,
            "to_username": "ec2",
            "amount": 4_000,
            "date": "2026-12-05",
            "status": "debited",
        })

        with patch.object(finance_service, "get_db", return_value=fake_db):
            first = await finance_service.recover_pending_transfers(major="ceit")
            second = await finance_service.recover_pending_transfers(major="ceit")

        self.assertEqual(first, {"checked": 1, "recovered": 1, "failed": 0})
        self.assertEqual(second, {"checked": 0, "recovered": 0, "failed": 0})
        receiver = next(d for d in fake_db.ec_ledgers.docs if d.get("ec_id") == 200)
        self.assertEqual(receiver["transferred_in"], 4_000)
        self.assertIn("interrupted_tx_1", receiver["applied_transfer_ids"])
        self.assertEqual(fake_db.transfers.docs[0]["status"], "completed")
        self.assertTrue(fake_db.transfers.docs[0]["recovered"])

    async def test_duplicate_idempotency_key_deduplicates_spend_and_transfer(self):
        fake_db = self._make_db(collected_amount=10_000)
        with (
            patch.object(finance_service, "get_db", return_value=fake_db),
            patch.object(finance_service, "resolve_ec_nick_by_id_in_major", new=AsyncMock(return_value="ec1")),
            patch.object(finance_service, "get_major_semester_context", new=AsyncMock(return_value=(3, "2026-2027"))),
        ):
            s1 = await finance_service.record_ec_spend(
                major="ceit", user_id=100, username="ec1",
                amount=2_000, reason="Tea", expense_date="2026-12-05 10:00",
                idempotency_key="tg_spend:1:10",
            )
            s2 = await finance_service.record_ec_spend(
                major="ceit", user_id=100, username="ec1",
                amount=2_000, reason="Tea", expense_date="2026-12-05 10:00",
                idempotency_key="tg_spend:1:10",
            )
            t1 = await finance_service.transfer_ec_allocation(
                major="ceit", sender_id=100, sender_username="ec1",
                receiver_id=200, receiver_username="ec2",
                amount=3_000, transfer_date="2026-12-05",
                idempotency_key="tg_alloc:1:11",
            )
            t2 = await finance_service.transfer_ec_allocation(
                major="ceit", sender_id=100, sender_username="ec1",
                receiver_id=200, receiver_username="ec2",
                amount=3_000, transfer_date="2026-12-05",
                idempotency_key="tg_alloc:1:11",
            )

        self.assertTrue(s1[0] and s2[0])
        self.assertTrue(s2[2].get("deduplicated"))
        self.assertTrue(t1[0] and t2[0])
        self.assertTrue(t2[2].get("deduplicated"))
        sender = next(d for d in fake_db.ec_ledgers.docs if d.get("ec_id") == 100)
        receiver = next(d for d in fake_db.ec_ledgers.docs if d.get("ec_id") == 200)
        self.assertEqual(sender["total_spent"], 2_000)
        self.assertEqual(sender["transferred_out"], 3_000)
        self.assertEqual(receiver["transferred_in"], 3_000)

    async def test_session_transaction_path_commits_atomically(self):
        fake_db = self._make_db(collected_amount=10_000, session_capable=True)
        with (
            patch.object(finance_service, "get_db", return_value=fake_db),
            patch.object(finance_service, "resolve_ec_nick_by_id_in_major", new=AsyncMock(return_value="ec1")),
            patch.object(finance_service, "get_major_semester_context", new=AsyncMock(return_value=(3, "2026-2027"))),
        ):
            ok, _, info = await finance_service.transfer_ec_allocation(
                major="ceit",
                sender_id=100,
                sender_username="ec1",
                receiver_id=200,
                receiver_username="ec2",
                amount=4_000,
                transfer_date="2026-12-05",
            )

        self.assertTrue(ok)
        self.assertTrue(fake_db._last_session.committed)
        self.assertFalse(fake_db._last_session.aborted)
        self.assertEqual(info["remaining"], 6_000)
        self.assertEqual(fake_db.transfers.docs[0]["status"], "completed")


class Phase3CacheAndJobStressTests(unittest.IsolatedAsyncioTestCase):
    async def test_group_name_cache_lru_eviction(self):
        helpers.GROUP_NAME_CACHE.clear()

        async def fake_get_chat(gid):
            return SimpleNamespace(title=f"Group {gid}")

        bot = SimpleNamespace(get_chat=AsyncMock(side_effect=fake_get_chat))
        with patch.object(helpers, "_GROUP_NAME_CACHE_MAX", 3):
            await helpers.get_group_name(bot, 1)
            await helpers.get_group_name(bot, 2)
            await helpers.get_group_name(bot, 3)
            # Touch 1 so 2 becomes least recently used.
            await helpers.get_group_name(bot, 1)
            await helpers.get_group_name(bot, 4)

        self.assertNotIn(2, helpers.GROUP_NAME_CACHE)
        self.assertEqual(set(helpers.GROUP_NAME_CACHE.keys()), {1, 3, 4})

    async def test_username_sync_invalidates_when_username_changes(self):
        helpers._USERNAME_SYNC_CACHE.clear()
        fake_db = SimpleNamespace(
            student_info=SimpleNamespace(update_many=AsyncMock()),
            pending_posts=SimpleNamespace(update_many=AsyncMock()),
        )
        with patch.object(helpers, "get_db", return_value=fake_db):
            await helpers.sync_user_username_on_update(
                SimpleNamespace(effective_user=SimpleNamespace(id=42, username="old_name")),
                None,
            )
            await helpers.sync_user_username_on_update(
                SimpleNamespace(effective_user=SimpleNamespace(id=42, username="old_name")),
                None,
            )
            await helpers.sync_user_username_on_update(
                SimpleNamespace(effective_user=SimpleNamespace(id=42, username="new_name")),
                None,
            )

        self.assertEqual(fake_db.student_info.update_many.await_count, 2)

    async def test_job_queue_duplicate_guard_and_graceful_shutdown(self):
        fake_job_queue = MagicMock()
        fake_job_queue.get_jobs_by_name.return_value = [SimpleNamespace(name="existing")]
        fake_app = SimpleNamespace(job_queue=fake_job_queue, run_polling=MagicMock())
        fake_builder = MagicMock()
        fake_builder.token.return_value = fake_builder
        fake_builder.post_init.return_value = fake_builder
        fake_builder.post_shutdown.return_value = fake_builder
        fake_builder.build.return_value = fake_app

        with (
            patch.object(bot_main, "TOKEN", "123456:TESTTOKEN"),
            patch.object(bot_main, "ApplicationBuilder", return_value=fake_builder),
            patch.object(bot_main, "register_all_handlers"),
        ):
            bot_main.main()

        fake_job_queue.run_repeating.assert_not_called()
        fake_job_queue.run_daily.assert_not_called()

        with patch.object(bot_main, "close_db", new=AsyncMock()) as mock_close:
            await bot_main.on_shutdown(fake_app)
        mock_close.assert_awaited_once()
