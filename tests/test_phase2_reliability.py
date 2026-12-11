"""Phase 2 reliability tests: finance concurrency, CSV sanitization, caches, and auth."""
from __future__ import annotations

import asyncio
import csv
import io
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import openpyxl

from handlers.finance import collections, finance_tools, reports
from services import finance_service
from utils import helpers


class InMemoryECCollection:
    """Minimal async MongoDB-like collection supporting atomic CAS + $inc/$push/$setOnInsert."""

    def __init__(self, initial_docs=None):
        self.docs = [dict(d) for d in (initial_docs or [])]

    def _get_field_values(self, doc, key):
        if "." not in key:
            return [doc.get(key)], key in doc
        parts = key.split(".")
        cur = [doc]
        for part in parts[:-1]:
            nxt = []
            for item in cur:
                if isinstance(item, dict) and part in item:
                    val = item[part]
                    if isinstance(val, list):
                        nxt.extend(val)
                    else:
                        nxt.append(val)
            cur = nxt
        leaf = parts[-1]
        vals = [item.get(leaf) for item in cur if isinstance(item, dict) and leaf in item]
        return vals, bool(vals)

    def _matches(self, doc, filt):
        if not filt:
            return True
        if "$and" in filt:
            return all(self._matches(doc, sub) for sub in filt["$and"])
        if "$or" in filt:
            return any(self._matches(doc, sub) for sub in filt["$or"])
        for key, expected in filt.items():
            vals, exists = self._get_field_values(doc, key)
            val = vals[0] if vals else None
            if isinstance(expected, dict):
                if "$exists" in expected:
                    if exists != expected["$exists"]:
                        return False
                if "$in" in expected:
                    if not any(v in expected["$in"] for v in (vals or [None])):
                        return False
                if "$ne" in expected:
                    if isinstance(val, list):
                        if expected["$ne"] in val:
                            return False
                    elif any(v == expected["$ne"] for v in (vals or [None])):
                        return False
            else:
                if not exists or not any(v == expected for v in vals):
                    return False
        return True

    def find(self, filt=None):
        matched = [dict(doc) for doc in self.docs if self._matches(doc, filt)]
        return SimpleNamespace(to_list=AsyncMock(return_value=matched))

    async def insert_one(self, doc):
        new_doc = dict(doc)
        new_doc.setdefault("_id", f"doc_{len(self.docs) + 1}")
        self.docs.append(new_doc)
        return SimpleNamespace(inserted_id=new_doc["_id"])

    async def find_one(self, filt=None):
        for doc in self.docs:
            if self._matches(doc, filt):
                return dict(doc)
        return None

    async def update_one(self, filt, update, upsert=False):
        for doc in self.docs:
            if self._matches(doc, filt):
                if "$set" in update:
                    for k, v in update["$set"].items():
                        if "." in k:
                            parent, child = k.split(".", 1)
                            doc.setdefault(parent, {})[child] = v
                        else:
                            doc[k] = v
                if "$inc" in update:
                    for k, v in update["$inc"].items():
                        doc[k] = doc.get(k, 0) + v
                if "$push" in update:
                    for k, v in update["$push"].items():
                        doc.setdefault(k, []).append(v)
                if "$addToSet" in update:
                    for k, v in update["$addToSet"].items():
                        arr = doc.setdefault(k, [])
                        if v not in arr:
                            arr.append(v)
                if "$pull" in update:
                    for k, cond in update["$pull"].items():
                        arr = doc.get(k)
                        if isinstance(arr, list) and isinstance(cond, dict):
                            doc[k] = [
                                item for item in arr
                                if not (isinstance(item, dict) and all(item.get(ck) == cv for ck, cv in cond.items()))
                            ]
                return SimpleNamespace(modified_count=1, matched_count=1)
        if upsert:
            new_doc = {"_id": f"doc_{len(self.docs) + 1}"}
            if "$setOnInsert" in update:
                new_doc.update(update["$setOnInsert"])
            if "$set" in update:
                new_doc.update(update["$set"])
            if "$inc" in update:
                for k, v in update["$inc"].items():
                    new_doc[k] = new_doc.get(k, 0) + v
            if "$addToSet" in update:
                for k, v in update["$addToSet"].items():
                    new_doc.setdefault(k, []).append(v)
            self.docs.append(new_doc)
            return SimpleNamespace(modified_count=1, matched_count=0)
        return SimpleNamespace(modified_count=0, matched_count=0)


class InMemoryListCollection:
    def __init__(self, rows=None):
        self.rows = list(rows or [])

    def find(self, filt=None):
        rows = list(self.rows)
        return SimpleNamespace(to_list=AsyncMock(return_value=rows))

    async def find_one(self, filt=None):
        return self.rows[0] if self.rows else None

    async def insert_one(self, doc):
        self.rows.append(dict(doc))
        return SimpleNamespace(inserted_id="tx_1")


class FinanceConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    def _make_db(self, collected_amount: int):
        ec_ledgers = InMemoryECCollection([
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
            }
        ])
        students = InMemoryListCollection([
            {
                "_id": "stu_1",
                "major": "ceit",
                "assigned_ec": "ec1",
                "assigned_ec_id": 100,
                "paid_funds": {"sports": {"amount": collected_amount}},
            }
        ])
        funds = InMemoryListCollection([
            {
                "fund_id": "sports",
                "fund_name": "Sports",
                "major": "ceit",
                "status": "active",
                "semester": 3,
                "academic_year": "2026-2027",
            }
        ])
        return SimpleNamespace(
            ec_ledgers=ec_ledgers,
            student_info=students,
            funds=funds,
            sys_config=InMemoryListCollection([]),
            transfers=InMemoryECCollection([]),
        )

    async def test_concurrent_spends_cannot_overdraw_balance(self):
        fake_db = self._make_db(collected_amount=10_000)

        with (
            patch.object(finance_service, "get_db", return_value=fake_db),
            patch.object(finance_service, "resolve_ec_nick_by_id_in_major", new=AsyncMock(return_value="ec1")),
            patch.object(finance_service, "get_major_semester_context", new=AsyncMock(return_value=(3, "2026-2027"))),
        ):
            r1, r2 = await asyncio.gather(
                finance_service.record_ec_spend(
                    major="ceit", user_id=100, username="ec1",
                    amount=7_000, reason="Item A", expense_date="2026-12-05 10:00",
                ),
                finance_service.record_ec_spend(
                    major="ceit", user_id=100, username="ec1",
                    amount=7_000, reason="Item B", expense_date="2026-12-05 10:00",
                ),
            )

        outcomes = [r1[0], r2[0]]
        self.assertEqual(sorted(outcomes), [False, True])
        ledger = fake_db.ec_ledgers.docs[0]
        self.assertEqual(ledger["total_spent"], 7_000)
        self.assertEqual(len(ledger["expenses"]), 1)

    async def test_concurrent_spends_within_balance_both_succeed_via_cas_retry(self):
        fake_db = self._make_db(collected_amount=10_000)

        with (
            patch.object(finance_service, "get_db", return_value=fake_db),
            patch.object(finance_service, "resolve_ec_nick_by_id_in_major", new=AsyncMock(return_value="ec1")),
            patch.object(finance_service, "get_major_semester_context", new=AsyncMock(return_value=(3, "2026-2027"))),
        ):
            r1, r2 = await asyncio.gather(
                finance_service.record_ec_spend(
                    major="ceit", user_id=100, username="ec1",
                    amount=4_000, reason="Item A", expense_date="2026-12-05 10:00",
                ),
                finance_service.record_ec_spend(
                    major="ceit", user_id=100, username="ec1",
                    amount=4_000, reason="Item B", expense_date="2026-12-05 10:00",
                ),
            )

        self.assertTrue(r1[0])
        self.assertTrue(r2[0])
        ledger = fake_db.ec_ledgers.docs[0]
        self.assertEqual(ledger["total_spent"], 8_000)
        self.assertEqual(len(ledger["expenses"]), 2)

    async def test_allocate_rejects_self_transfer_and_insufficient_balance(self):
        fake_db = self._make_db(collected_amount=5_000)
        with (
            patch.object(finance_service, "get_db", return_value=fake_db),
            patch.object(finance_service, "resolve_ec_nick_by_id_in_major", new=AsyncMock(return_value="ec1")),
            patch.object(finance_service, "get_major_semester_context", new=AsyncMock(return_value=(3, "2026-2027"))),
        ):
            ok_self, _, _ = await finance_service.transfer_ec_allocation(
                major="ceit", sender_id=100, sender_username="ec1",
                receiver_id=100, receiver_username="ec1",
                amount=1_000, transfer_date="2026-12-05",
            )
            ok_over, _, _ = await finance_service.transfer_ec_allocation(
                major="ceit", sender_id=100, sender_username="ec1",
                receiver_id=200, receiver_username="ec2",
                amount=6_000, transfer_date="2026-12-05",
            )

        self.assertFalse(ok_self)
        self.assertFalse(ok_over)
        self.assertEqual(fake_db.ec_ledgers.docs[0]["transferred_out"], 0)

    async def test_allocate_rolls_back_sender_debit_if_credit_fails(self):
        fake_db = self._make_db(collected_amount=10_000)
        orig_update_one = fake_db.ec_ledgers.update_one

        async def flaky_update(filt, update, upsert=False):
            if "$inc" in update and "transferred_in" in update["$inc"]:
                raise RuntimeError("Simulated DB failure on receiver credit")
            return await orig_update_one(filt, update, upsert=upsert)

        fake_db.ec_ledgers.update_one = flaky_update

        with (
            patch.object(finance_service, "get_db", return_value=fake_db),
            patch.object(finance_service, "resolve_ec_nick_by_id_in_major", new=AsyncMock(return_value="ec1")),
            patch.object(finance_service, "get_major_semester_context", new=AsyncMock(return_value=(3, "2026-2027"))),
        ):
            ok, _, _ = await finance_service.transfer_ec_allocation(
                major="ceit", sender_id=100, sender_username="ec1",
                receiver_id=200, receiver_username="ec2",
                amount=4_000, transfer_date="2026-12-05",
            )

        self.assertFalse(ok)
        self.assertEqual(fake_db.ec_ledgers.docs[0]["transferred_out"], 0)


class SpreadsheetSanitizationTests(unittest.IsolatedAsyncioTestCase):
    def test_sanitize_spreadsheet_cell_neutralizes_formulas_and_preserves_numbers(self):
        self.assertEqual(finance_service.sanitize_spreadsheet_cell("=CMD()"), "'=CMD()")
        self.assertEqual(finance_service.sanitize_spreadsheet_cell("+1+1"), "'+1+1")
        self.assertEqual(finance_service.sanitize_spreadsheet_cell("-1+1"), "'-1+1")
        self.assertEqual(finance_service.sanitize_spreadsheet_cell("@SUM(A1)"), "'@SUM(A1)")
        self.assertEqual(finance_service.sanitize_spreadsheet_cell(" \t=1"), "' \t=1")
        self.assertEqual(finance_service.sanitize_spreadsheet_cell("Aung Aung"), "Aung Aung")
        # Numeric values including negative integers/floats are preserved untouched.
        self.assertEqual(finance_service.sanitize_spreadsheet_cell(-250), -250)
        self.assertEqual(finance_service.sanitize_spreadsheet_cell(5000), 5000)
        self.assertIs(finance_service.sanitize_spreadsheet_cell(True), True)

    async def test_export_finance_report_sanitizes_malicious_csv_cells(self):
        fake_db = SimpleNamespace(
            student_info=InMemoryListCollection([
                {
                    "roll_no": "=01",
                    "name": "+EvilName",
                    "tg_username": "attacker",
                    "paid_funds": {"-bad_fund": 5000},
                }
            ]),
            ec_ledgers=InMemoryListCollection([
                {
                    "username": "ec_user",
                    "expenses": [{"date": "2026-12-05", "reason": "=HYPERLINK(\"http://x\")", "amount": 1000}],
                }
            ]),
        )
        send_doc = AsyncMock()
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=1),
            effective_chat=SimpleNamespace(id=99),
            message=SimpleNamespace(reply_text=AsyncMock()),
        )
        context = SimpleNamespace(bot=SimpleNamespace(send_document=send_doc))

        with (
            patch.object(finance_tools, "get_user_major", new=AsyncMock(return_value="ceit")),
            patch.object(finance_tools, "is_major_authorized", new=AsyncMock(return_value=True)),
            patch.object(finance_tools, "get_db", return_value=fake_db),
        ):
            await finance_tools.export_finance_report(update, context)

        input_file = send_doc.await_args.kwargs["document"]
        raw_bytes = input_file.input_file_content
        decoded = raw_bytes.decode("utf-8-sig")
        rows = list(csv.reader(io.StringIO(decoded)))
        student_row = rows[2]
        self.assertEqual(student_row, ["'=01", "'+EvilName", "'@attacker", "'-bad_fund", "5000"])
        expense_row = rows[7]
        self.assertEqual(expense_row[0], "'@ec_user")
        self.assertTrue(expense_row[2].startswith("'=HYPERLINK"))
        self.assertEqual(expense_row[3], "1000")

    def test_excel_exports_sanitize_formula_cells(self):
        buf = finance_service.build_excel_fund_report(
            "Sports",
            [{"roll": "=1", "name": "@Bob", "status": "Paid", "paid": 5000}],
            5000,
        )
        wb = openpyxl.load_workbook(buf)
        ws = wb.active
        self.assertEqual(ws.cell(row=2, column=1).value, "'=1")
        self.assertEqual(ws.cell(row=2, column=2).value, "'@Bob")
        self.assertEqual(ws.cell(row=2, column=4).value, 5000)

        stu_buf = reports._build_student_export({
            "CEIT": [{"roll_no": "01", "name": "=1+1", "phone": "+959123", "hostel": True}]
        })
        wb2 = openpyxl.load_workbook(stu_buf)
        ws2 = wb2["CEIT"]
        self.assertEqual(ws2.cell(row=2, column=2).value, "'=1+1")
        self.assertEqual(ws2.cell(row=2, column=3).value, "'+959123")


class CacheAndAuthTests(unittest.IsolatedAsyncioTestCase):
    async def test_group_name_cache_expires_after_ttl(self):
        helpers.GROUP_NAME_CACHE.clear()
        bot = SimpleNamespace(
            get_chat=AsyncMock(side_effect=[
                SimpleNamespace(title="Old Group"),
                SimpleNamespace(title="Renamed Group"),
            ])
        )
        with patch.object(helpers.time, "monotonic", side_effect=[100.0, 150.0, 2000.0]):
            first = await helpers.get_group_name(bot, -1001)
            second = await helpers.get_group_name(bot, -1001)
            third = await helpers.get_group_name(bot, -1001)

        self.assertEqual(first, "Old Group")
        self.assertEqual(second, "Old Group")
        self.assertEqual(third, "Renamed Group")
        self.assertEqual(bot.get_chat.await_count, 2)

    async def test_collection_edit_rejects_user_who_lost_major_authorization(self):
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=50),
            message=SimpleNamespace(text="New Title", reply_text=AsyncMock()),
        )
        context = SimpleNamespace(user_data={collections._INPUT_KEY: {"col_id": "c1", "major": "ceit", "field": "title"}})

        with patch.object(collections, "is_major_authorized", new=AsyncMock(return_value=False)):
            state = await collections.col_edit_receive(update, context)

        self.assertEqual(state, -1)
        self.assertNotIn(collections._INPUT_KEY, context.user_data)
        self.assertIn("ခွင့်ပြုချက်", update.message.reply_text.await_args.args[0])


if __name__ == "__main__":
    unittest.main()
