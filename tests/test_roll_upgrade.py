"""Regression and integrity tests for /forceroll, /preroll, /rollfinalize, /rollfill, and roll_mapping_service."""
from __future__ import annotations

import copy
import re
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from pymongo.errors import DuplicateKeyError
from telegram.error import TelegramError

from handlers.student import roll_change, roll_preroll, roll_request
from services import roll_change_service, roll_mapping_service


class RollMockCollection:
    """In-memory async Mongo collection supporting queries, atomic guards, and DuplicateKeyError on _id."""

    def __init__(self, initial=None, *, unique_id: bool = True):
        self.docs: list[dict] = [copy.deepcopy(d) for d in (initial or [])]
        self.unique_id = unique_id

    def _matches(self, doc, filt):
        if not filt:
            return True
        if "$and" in filt:
            return all(self._matches(doc, sub) for sub in filt["$and"])
        if "$or" in filt:
            return any(self._matches(doc, sub) for sub in filt["$or"])
        for key, expected in filt.items():
            val = doc.get(key)
            if isinstance(expected, dict):
                if "$exists" in expected:
                    if (key in doc) != expected["$exists"]:
                        return False
                if "$in" in expected:
                    if val not in expected["$in"]:
                        return False
                if "$ne" in expected:
                    if val == expected["$ne"]:
                        return False
                if "$lte" in expected:
                    if val is None or val > expected["$lte"]:
                        return False
            elif isinstance(expected, re.Pattern):
                if val is None or not expected.search(str(val)):
                    return False
            else:
                if val != expected:
                    return False
        return True

    def find(self, filt=None):
        matched = [copy.deepcopy(d) for d in self.docs if self._matches(d, filt)]
        return SimpleNamespace(to_list=AsyncMock(return_value=matched))

    async def find_one(self, filt=None):
        for d in self.docs:
            if self._matches(d, filt):
                return copy.deepcopy(d)
        return None

    async def insert_one(self, doc):
        new_doc = copy.deepcopy(doc)
        if "_id" not in new_doc:
            new_doc["_id"] = f"gen_{len(self.docs) + 1}"
        if self.unique_id and any(d.get("_id") == new_doc["_id"] for d in self.docs):
            raise DuplicateKeyError(f"duplicate _id {new_doc['_id']}")
        self.docs.append(new_doc)
        return SimpleNamespace(inserted_id=new_doc["_id"])

    async def insert_many(self, docs):
        for d in docs:
            await self.insert_one(d)
        return SimpleNamespace(inserted_ids=[d.get("_id") for d in docs])

    def _apply_update(self, doc, update):
        if "$set" in update:
            for k, v in update["$set"].items():
                doc[k] = copy.deepcopy(v)
        if "$inc" in update:
            for k, v in update["$inc"].items():
                doc[k] = doc.get(k, 0) + v
        if "$push" in update:
            for k, v in update["$push"].items():
                doc.setdefault(k, []).append(copy.deepcopy(v))
        if "$unset" in update:
            for k in update["$unset"]:
                doc.pop(k, None)

    async def update_one(self, filt, update, upsert=False):
        for d in self.docs:
            if self._matches(d, filt):
                self._apply_update(d, update)
                return SimpleNamespace(modified_count=1, matched_count=1)
        if upsert:
            new_doc = {"_id": f"gen_{len(self.docs) + 1}"}
            if isinstance(filt, dict):
                for k, v in filt.items():
                    if not k.startswith("$") and not isinstance(v, dict):
                        new_doc[k] = v
            self._apply_update(new_doc, update)
            self.docs.append(new_doc)
            return SimpleNamespace(modified_count=1, matched_count=0)
        return SimpleNamespace(modified_count=0, matched_count=0)

    async def update_many(self, filt, update):
        count = 0
        for d in self.docs:
            if self._matches(d, filt):
                self._apply_update(d, update)
                count += 1
        return SimpleNamespace(modified_count=count, matched_count=count)

    async def delete_one(self, filt):
        for idx, d in enumerate(self.docs):
            if self._matches(d, filt):
                self.docs.pop(idx)
                return SimpleNamespace(deleted_count=1)
        return SimpleNamespace(deleted_count=0)


def _student(
    sid: str,
    roll_num: int,
    name: str,
    *,
    tg_id: int | None = None,
    semester: int = 3,
    status: str | None = None,
    paid_funds: dict | None = None,
    payment_history: list | None = None,
) -> dict:
    doc = {
        "_id": sid,
        "major": "ceit",
        "current_semester": semester,
        "roll_number": roll_num,
        "roll_number_str": f"{roll_num:02d}",
        "roll_no": f"{roll_num:02d}",
        "name": name,
        "tg_id": tg_id if tg_id is not None else (10000 + roll_num),
        "roll_history": [],
    }
    if status is not None:
        doc["status"] = status
    if paid_funds is not None:
        doc["paid_funds"] = paid_funds
    if payment_history is not None:
        doc["payment_history"] = payment_history
    return doc


def _make_fake_db(
    students: list[dict],
    *,
    expected_total: int | None = None,
    semester: int = 3,
    year: str = "2026-2027",
    requests: list[dict] | None = None,
    window_active: bool = False,
):
    setting = {
        "major": "ceit",
        "current_semester": semester,
        "academic_year": year,
        "roll_change_window": {"active": window_active},
    }
    if expected_total is not None:
        setting.update({
            "list_total_students": expected_total,
            "list_total_semester": semester,
            "list_total_academic_year": year,
        })
    return SimpleNamespace(
        student_info=RollMockCollection(students),
        academic_settings=RollMockCollection([setting]),
        roll_change_requests=RollMockCollection(requests or []),
        roll_operation_previews=RollMockCollection([]),
        roll_operation_locks=RollMockCollection([]),
        roll_commit_batches=RollMockCollection([]),
        student_roll_audit=RollMockCollection([]),
        reserved_rolls=RollMockCollection([]),
        roll_notification_outbox=RollMockCollection([]),
    )


class RollUpgradeTests(unittest.IsolatedAsyncioTestCase):
    async def test_01_single_gap_fill_shifts_subsequent_rolls(self):
        students = [_student(f"s{r}", r, f"Stu {r}") for r in (1, 2, 3, 5, 6)]
        db = _make_fake_db(students, expected_total=5)
        preview, proj = await roll_mapping_service.create_roll_preview(
            db, actor_id=99, major="ceit", semester=3, academic_year="2026-2027",
            mode="rollfill", fill_all=True, roster_verified=True,
        )
        res = await roll_mapping_service.commit_roll_preview(db, token=preview["token"], actor_id=99)

        self.assertEqual(proj["detected_gaps"], [4])
        self.assertEqual(res["count"], 2)
        by_id = {d["_id"]: d for d in db.student_info.docs}
        self.assertEqual(by_id["s1"]["roll_number"], 1)
        self.assertEqual(by_id["s3"]["roll_number"], 3)
        self.assertEqual(by_id["s5"]["roll_number"], 4)
        self.assertEqual(by_id["s6"]["roll_number"], 5)
        self.assertEqual(by_id["s5"]["roll_no"], "04")
        self.assertEqual(by_id["s6"]["roll_no"], "05")

    async def test_02_two_selected_gaps_cumulative_shift(self):
        rolls = [1, 2, 3, 5, 17, 19, 20]  # gaps 4 and 18 (+ others, test manual 4 and 18)
        students = [_student(f"s{r}", r, f"Stu {r}") for r in rolls]
        db = _make_fake_db(students)
        preview, proj = await roll_mapping_service.create_roll_preview(
            db, actor_id=99, major="ceit", semester=3, academic_year="2026-2027",
            mode="rollfill", selected_gaps=[4, 18], fill_all=False,
        )
        await roll_mapping_service.commit_roll_preview(db, token=preview["token"], actor_id=99)
        by_id = {d["_id"]: d for d in db.student_info.docs}
        self.assertEqual(by_id["s3"]["roll_number"], 3)
        self.assertEqual(by_id["s5"]["roll_number"], 4)
        self.assertEqual(by_id["s17"]["roll_number"], 16)
        self.assertEqual(by_id["s19"]["roll_number"], 17)
        self.assertEqual(by_id["s20"]["roll_number"], 18)

    async def test_03_same_roll_in_different_semester_not_false_duplicate(self):
        old_sem_student = _student("s_old", 5, "Old Sem Stu", tg_id=20001, semester=2)
        active_student = _student("s_cur", 4, "Current Stu", tg_id=20002, semester=3)
        db = _make_fake_db([old_sem_student, active_student], semester=3)

        # Projection must exclude Sem 2 record and allow moving s_cur to 05.
        await roll_mapping_service.stage_manual_roll(
            db, major="ceit", semester=3, academic_year="2026-2027",
            student=active_student, new_roll_raw=5, actor_id=99,
        )
        proj = await roll_mapping_service.build_roll_projection(
            db, major="ceit", semester=3, academic_year="2026-2027", mode="finalize_as_is"
        )
        self.assertEqual(proj["conflicts"], [])

        # Also test /forceroll directly moving s_cur -> 05 does not block on Sem 2 s_old.
        msg = SimpleNamespace(reply_text=AsyncMock())
        update = SimpleNamespace(
            effective_message=msg,
            effective_user=SimpleNamespace(id=99, username="admin"),
            effective_chat=SimpleNamespace(type="private"),
        )
        ctx = SimpleNamespace(args=["ceit", "4", "5"])
        with (
            patch.object(roll_change, "is_major_authorized", new=AsyncMock(return_value=True)),
            patch.object(roll_change, "get_current_semester", new=AsyncMock(return_value=3)),
            patch.object(roll_change, "get_db", return_value=db),
        ):
            await roll_change.force_roll_cmd(update, ctx)

        replied = msg.reply_text.call_args.args[0]
        self.assertIn("အောင်မြင်ပါသည်", replied)
        updated_cur = await db.student_info.find_one({"_id": "s_cur"})
        self.assertEqual(updated_cur["roll_number"], 5)

    async def test_04_two_active_students_same_roll_blocks_finalization(self):
        s1 = _student("s1", 4, "Alice", tg_id=1001, semester=3)
        s2 = _student("s2", 4, "Bob", tg_id=1002, semester=3)
        db = _make_fake_db([s1, s2], semester=3)
        with self.assertRaises(roll_mapping_service.RollChangeError) as ctx:
            await roll_mapping_service.create_roll_preview(
                db, actor_id=99, major="ceit", semester=3, academic_year="2026-2027",
                mode="finalize_as_is",
            )
        self.assertIn("Conflicts", str(ctx.exception))

    async def test_05_staged_swap_succeeds_cleanly(self):
        s4 = _student("s4", 4, "Student Four", tg_id=1004, semester=3)
        s5 = _student("s5", 5, "Student Five", tg_id=1005, semester=3)
        db = _make_fake_db([s4, s5], semester=3)

        await roll_mapping_service.stage_batch_rolls(
            db, major="ceit", semester=3, academic_year="2026-2027",
            raw_text="04:05 05:04", actor_id=99,
        )
        preview, _ = await roll_mapping_service.create_roll_preview(
            db, actor_id=99, major="ceit", semester=3, academic_year="2026-2027",
            mode="finalize_as_is",
        )
        res = await roll_mapping_service.commit_roll_preview(db, token=preview["token"], actor_id=99)

        self.assertEqual(res["count"], 2)
        by_id = {d["_id"]: d for d in db.student_info.docs}
        self.assertEqual(by_id["s4"]["roll_number"], 5)
        self.assertEqual(by_id["s5"]["roll_number"], 4)

    async def test_06_pending_request_is_never_committed_automatically(self):
        s1 = _student("s1", 1, "One", tg_id=1001, semester=3)
        s2 = _student("s2", 2, "Two", tg_id=1002, semester=3)
        pending_req = {
            "_id": "req_pend",
            "student_record_id": "s1",
            "student_tg_id": 1001,
            "major": "ceit",
            "semester": 3,
            "academic_year": "2026-2027",
            "new_roll_number": 9,
            "status": "pending",
            "active": True,
        }
        approved_req = {
            "_id": "req_app",
            "student_record_id": "s2",
            "student_tg_id": 1002,
            "major": "ceit",
            "semester": 3,
            "academic_year": "2026-2027",
            "new_roll_number": 3,
            "approved_roll_number": 3,
            "status": "approved",
            "finalization_status": "pending",
            "active": False,
        }
        db = _make_fake_db([s1, s2], semester=3, requests=[pending_req, approved_req])
        preview, _ = await roll_mapping_service.create_roll_preview(
            db, actor_id=99, major="ceit", semester=3, academic_year="2026-2027",
            mode="finalize_as_is",
        )
        await roll_mapping_service.commit_roll_preview(db, token=preview["token"], actor_id=99)

        by_id = {d["_id"]: d for d in db.student_info.docs}
        self.assertEqual(by_id["s1"]["roll_number"], 1)  # Pending was NOT applied
        self.assertEqual(by_id["s2"]["roll_number"], 3)
        pend = await db.roll_change_requests.find_one({"_id": "req_pend"})
        self.assertEqual(pend["status"], "pending")

    async def test_07_approved_staged_request_committed_once(self):
        s1 = _student("s1", 1, "One", tg_id=1001, semester=3)
        db = _make_fake_db([s1], semester=3)
        await roll_mapping_service.stage_manual_roll(
            db, major="ceit", semester=3, academic_year="2026-2027",
            student=s1, new_roll_raw=2, actor_id=99,
        )
        p1, _ = await roll_mapping_service.create_roll_preview(
            db, actor_id=99, major="ceit", semester=3, academic_year="2026-2027",
            mode="finalize_as_is",
        )
        await roll_mapping_service.commit_roll_preview(db, token=p1["token"], actor_id=99)

        req = db.roll_change_requests.docs[0]
        self.assertEqual(req["finalization_status"], "applied")
        self.assertEqual(len(db.student_info.docs[0]["roll_history"]), 1)

        # Second projection must find zero remaining staged changes.
        proj2 = await roll_mapping_service.build_roll_projection(
            db, major="ceit", semester=3, academic_year="2026-2027", mode="finalize_as_is"
        )
        self.assertEqual(proj2["plan_items"], [])

    async def test_08_manual_batch_rejects_ambiguous_old_roll_and_accepts_tg_id(self):
        s1 = _student("s1", 4, "Dup A", tg_id=50001, semester=3)
        s2 = _student("s2", 4, "Dup B", tg_id=50002, semester=3)
        db = _make_fake_db([s1, s2], semester=3)

        with self.assertRaises(roll_mapping_service.RollChangeError) as ctx:
            await roll_mapping_service.stage_batch_rolls(
                db, major="ceit", semester=3, academic_year="2026-2027",
                raw_text="04:08", actor_id=99,
            )
        self.assertIn("Ambiguous", str(ctx.exception))
        self.assertEqual(db.roll_change_requests.docs, [])

        res = await roll_mapping_service.stage_batch_rolls(
            db, major="ceit", semester=3, academic_year="2026-2027",
            raw_text="tg:50002:08", actor_id=99,
        )
        self.assertEqual(res["count"], 1)
        self.assertEqual(db.roll_change_requests.docs[0]["student_record_id"], "s2")

    async def test_09_partial_fill_preserves_unselected_gaps(self):
        # Active rolls: 1, 2, 3, [gap 4], 5, 6, 7, [gap 8], 9 -> manual fill ONLY gap 4
        students = [_student(f"s{r}", r, f"Stu {r}") for r in (1, 2, 3, 5, 6, 7, 9)]
        db = _make_fake_db(students)
        preview, _ = await roll_mapping_service.create_roll_preview(
            db, actor_id=99, major="ceit", semester=3, academic_year="2026-2027",
            mode="rollfill", selected_gaps=[4], fill_all=False,
        )
        await roll_mapping_service.commit_roll_preview(db, token=preview["token"], actor_id=99)

        final_rolls = sorted(d["roll_number"] for d in db.student_info.docs)
        # Gap 8 shifted to 7 (preserving 1 gap instead of compacting both gaps!).
        self.assertEqual(final_rolls, [1, 2, 3, 4, 5, 6, 8])

    async def test_10_count_mismatch_blocks_automatic_fill_all(self):
        # Expected count is 57 in /list, but only 4 active students are registered.
        students = [_student(f"s{r}", r, f"Stu {r}") for r in (1, 2, 3, 5)]
        db = _make_fake_db(students, expected_total=57)
        with self.assertRaises(roll_mapping_service.RollChangeError) as ctx:
            await roll_mapping_service.create_roll_preview(
                db, actor_id=99, major="ceit", semester=3, academic_year="2026-2027",
                mode="rollfill", fill_all=True, roster_verified=True,
            )
        self.assertIn("57", str(ctx.exception))

    async def test_11_transferred_student_excluded_and_preserves_finance_history(self):
        finance_data = {"sports": {"amount": 5000}}
        pay_hist = [{"transaction_id": "tx1", "fund_id": "sports", "amount": 5000}]
        s1 = _student("s1", 1, "Active", tg_id=1001)
        s2 = _student("s2", 2, "Moving Out", tg_id=1002, paid_funds=finance_data, payment_history=pay_hist)
        s3 = _student("s3", 3, "Shifting", tg_id=1003)
        db = _make_fake_db([s1, s2, s3], expected_total=3)

        r1 = await roll_mapping_service.mark_student_transferred(
            db, major="ceit", semester=3, academic_year="2026-2027",
            student_id="s2", actor_id=99,
        )
        # Marking already-transferred student a second time must not decrement list_total_students twice.
        r2 = await roll_mapping_service.mark_student_transferred(
            db, major="ceit", semester=3, academic_year="2026-2027",
            student_id="s2", actor_id=99,
        )
        self.assertFalse(r1["already_transferred"])
        self.assertTrue(r1["decremented_list_total"])
        self.assertTrue(r2["already_transferred"])
        self.assertFalse(r2["decremented_list_total"])
        self.assertEqual(db.academic_settings.docs[0]["list_total_students"], 2)

        s2_doc = await db.student_info.find_one({"_id": "s2"})
        self.assertEqual(s2_doc["status"], "transferred")
        self.assertEqual(s2_doc["paid_funds"], finance_data)
        self.assertEqual(s2_doc["payment_history"], pay_hist)

        # Now Fill All sees 2 active == 2 expected and fills gap 02 (s3 -> 02).
        prev, _ = await roll_mapping_service.create_roll_preview(
            db, actor_id=99, major="ceit", semester=3, academic_year="2026-2027",
            mode="rollfill", fill_all=True, roster_verified=True,
        )
        await roll_mapping_service.commit_roll_preview(db, token=prev["token"], actor_id=99)
        self.assertEqual((await db.student_info.find_one({"_id": "s3"}))["roll_number"], 2)

    async def test_12_stale_preview_rejected_when_data_changes(self):
        students = [_student(f"s{r}", r, f"Stu {r}") for r in (1, 2, 4)]
        db = _make_fake_db(students, expected_total=3)
        preview, _ = await roll_mapping_service.create_roll_preview(
            db, actor_id=99, major="ceit", semester=3, academic_year="2026-2027",
            mode="rollfill", fill_all=True, roster_verified=True,
        )
        # Mutate roster after preview generation.
        db.student_info.docs[0]["roll_number"] = 10
        with self.assertRaises(roll_mapping_service.RollChangeError) as ctx:
            await roll_mapping_service.commit_roll_preview(db, token=preview["token"], actor_id=99)
        self.assertIn("ပြောင်းလဲသွားပါသည်", str(ctx.exception))

    async def test_13_repeated_confirmation_callback_is_idempotent(self):
        students = [_student(f"s{r}", r, f"Stu {r}") for r in (1, 3)]
        db = _make_fake_db(students, expected_total=2)
        preview, _ = await roll_mapping_service.create_roll_preview(
            db, actor_id=99, major="ceit", semester=3, academic_year="2026-2027",
            mode="rollfill", fill_all=True, roster_verified=True,
        )
        first = await roll_mapping_service.commit_roll_preview(db, token=preview["token"], actor_id=99)
        second = await roll_mapping_service.commit_roll_preview(db, token=preview["token"], actor_id=99)

        self.assertFalse(first["deduplicated"])
        self.assertTrue(second["deduplicated"])
        s3 = await db.student_info.find_one({"_id": "s3"})
        self.assertEqual(s3["roll_number"], 2)
        self.assertEqual(len(s3["roll_history"]), 1)

    async def test_14_interrupted_commit_batch_recovers_cleanly(self):
        students = [_student(f"s{r}", r, f"Stu {r}") for r in (1, 3, 4)]
        db = _make_fake_db(students, expected_total=3)
        # Simulate s3 already updated under batch_1 before crash, s4 not yet updated.
        batch_id = "crash_batch_1"
        db.student_info.docs[1].update({
            "roll_number": 2, "roll_number_str": "02", "roll_no": "02", "roll_finalize_batch_id": batch_id
        })
        db.roll_commit_batches.docs.append({
            "_id": batch_id,
            "major": "ceit",
            "semester": 3,
            "academic_year": "2026-2027",
            "mode": "rollfill",
            "actor_id": 99,
            "fill_all": True,
            "status": "applying",
            "plan": [
                {
                    "student_record_id": "s3",
                    "student_tg_id": 1003,
                    "student_name": "Stu 3",
                    "old_roll_number": 3,
                    "old_roll_no": "03",
                    "new_roll_number": 2,
                    "new_roll_no": "02",
                    "change_source": "roll_fill",
                    "set_fields": {"roll_number": 2, "roll_number_str": "02", "roll_no": "02", "roll_finalize_batch_id": batch_id},
                    "history_entry": {"semester": 3, "roll_no": "03", "finalization_batch_id": batch_id},
                },
                {
                    "student_record_id": "s4",
                    "student_tg_id": 1004,
                    "student_name": "Stu 4",
                    "old_roll_number": 4,
                    "old_roll_no": "04",
                    "new_roll_number": 3,
                    "new_roll_no": "03",
                    "change_source": "roll_fill",
                    "set_fields": {"roll_number": 3, "roll_number_str": "03", "roll_no": "03", "roll_finalize_batch_id": batch_id},
                    "history_entry": {"semester": 3, "roll_no": "04", "finalization_batch_id": batch_id},
                },
            ],
        })

        with patch.object(roll_mapping_service, "get_db", return_value=db):
            rec = await roll_mapping_service.recover_interrupted_roll_batches("ceit")
        self.assertEqual(rec, {"checked": 1, "recovered": 1, "failed": 0})
        self.assertEqual((await db.student_info.find_one({"_id": "s4"}))["roll_number"], 3)
        self.assertEqual((await db.roll_commit_batches.find_one({"_id": batch_id}))["status"], "committed")

    async def test_15_telegram_notification_failure_does_not_rollback_commit(self):
        students = [_student("s1", 1, "One", tg_id=1001), _student("s3", 3, "Three", tg_id=1003)]
        db = _make_fake_db(students, expected_total=2)
        preview, _ = await roll_mapping_service.create_roll_preview(
            db, actor_id=99, major="ceit", semester=3, academic_year="2026-2027",
            mode="rollfill", fill_all=True, roster_verified=True,
        )
        res = await roll_mapping_service.commit_roll_preview(db, token=preview["token"], actor_id=99)

        bot = SimpleNamespace(send_message=AsyncMock(side_effect=TelegramError("Bot blocked by user")))
        failures = await roll_preroll.notify_roll_changes(
            bot,
            db,
            batch_id=res["batch_id"],
            major="ceit",
            semester=3,
            notifications=res["notifications"],
        )
        self.assertEqual(len(failures), 1)
        self.assertEqual((await db.student_info.find_one({"_id": "s3"}))["roll_number"], 2)
        batch_doc = await db.roll_commit_batches.find_one({"_id": res["batch_id"]})
        self.assertEqual(batch_doc["status"], "committed")
        self.assertEqual(len(batch_doc["notification_failures"]), 1)

    async def test_16_concurrent_operation_lock_blocks_second_commit(self):
        students = [_student("s1", 1, "One"), _student("s3", 3, "Three")]
        db = _make_fake_db(students, expected_total=2)
        preview, _ = await roll_mapping_service.create_roll_preview(
            db, actor_id=99, major="ceit", semester=3, academic_year="2026-2027",
            mode="rollfill", fill_all=True, roster_verified=True,
        )
        await db.roll_operation_locks.insert_one({
            "_id": "ceit:3",
            "owner_token": "other_runner",
            "expires_at": roll_mapping_service.utc_now() + roll_mapping_service.timedelta(minutes=5),
        })
        with self.assertRaises(roll_mapping_service.RollChangeError) as ctx:
            await roll_mapping_service.commit_roll_preview(db, token=preview["token"], actor_id=99)
        self.assertIn("လုပ်ဆောင်နေဆဲ", str(ctx.exception))


class UnfillAndReservedRollsTests(unittest.IsolatedAsyncioTestCase):
    def _unfill_dm_update(self, user_id: int = 99, chat_type: str = "private", username: str = "ec_user"):
        msg = SimpleNamespace(reply_text=AsyncMock())
        update = SimpleNamespace(
            effective_message=msg,
            effective_user=SimpleNamespace(id=user_id, username=username),
            effective_chat=SimpleNamespace(type=chat_type),
        )
        return update, msg

    async def test_unfill_math_single_and_57_students_example(self):
        # Single gap: [1..5], gap 3 -> 3->4, 4->5, 5->6
        self.assertEqual(roll_mapping_service.calculate_unfilled_roll(2, [3]), 2)
        self.assertEqual(roll_mapping_service.calculate_unfilled_roll(3, [3]), 4)

        # Exact prompt example: 57 active students (1..57), /unfill 22 34 -> highest 59
        students = [_student(f"s{r}", r, f"Student {r}", tg_id=10000 + r) for r in range(1, 58)]
        db = _make_fake_db(students, expected_total=57)

        preview, proj = await roll_mapping_service.create_roll_preview(
            db,
            actor_id=99,
            major="ceit",
            semester=3,
            academic_year="2026-2027",
            mode="unfill",
            selected_gaps=[34, 22],  # unsorted input verified
        )
        self.assertEqual(proj["highest_before"], 57)
        self.assertEqual(proj["highest_after"], 59)
        self.assertEqual(proj["new_reservations"], [22, 34])
        self.assertEqual(len(proj["visible_changes"]), 36)  # 22..57 -> 36 students shifted

        res = await roll_mapping_service.commit_roll_preview(db, token=preview["token"], actor_id=99)
        self.assertEqual(res["count"], 36)

        by_id = {d["_id"]: d["roll_number"] for d in db.student_info.docs}
        self.assertEqual(by_id["s21"], 21)
        self.assertEqual(by_id["s22"], 23)
        self.assertEqual(by_id["s23"], 24)
        self.assertEqual(by_id["s32"], 33)
        self.assertEqual(by_id["s33"], 35)
        self.assertEqual(by_id["s34"], 36)
        self.assertEqual(by_id["s57"], 59)

        all_student_rolls = [d["roll_number"] for d in db.student_info.docs]
        self.assertEqual(len(all_student_rolls), 57)
        self.assertEqual(len(set(all_student_rolls)), 57)
        self.assertNotIn(22, all_student_rolls)
        self.assertNotIn(34, all_student_rolls)

    async def test_unfill_validation_errors(self):
        students = [_student("s1", 1, "One"), _student("s3", 3, "Three")]
        db = _make_fake_db(students, expected_total=2)

        # Already empty slot (2) rejected
        with self.assertRaises(roll_mapping_service.RollChangeError) as ctx_empty:
            await roll_mapping_service.build_unfill_projection(
                db, major="ceit", semester=3, academic_year="2026-2027", requested_gaps=[2]
            )
        self.assertIn("Empty", str(ctx_empty.exception))

        # Out-of-range rejected (max_current=3, len(gaps)=1 => max_allowed=4; 5 fails)
        with self.assertRaises(roll_mapping_service.RollChangeError):
            await roll_mapping_service.build_unfill_projection(
                db, major="ceit", semester=3, academic_year="2026-2027", requested_gaps=[5]
            )

        # Zero / negative rejected
        with self.assertRaises(roll_mapping_service.RollChangeError):
            await roll_mapping_service.build_unfill_projection(
                db, major="ceit", semester=3, academic_year="2026-2027", requested_gaps=[0]
            )

        # Already reserved rejected
        await db.reserved_rolls.insert_one({
            "_id": "res_2", "major": "ceit", "semester": 3, "academic_year": "2026-2027",
            "roll_number": 2, "status": "active",
        })
        with self.assertRaises(roll_mapping_service.RollChangeError) as ctx_res:
            await roll_mapping_service.build_unfill_projection(
                db, major="ceit", semester=3, academic_year="2026-2027", requested_gaps=[2]
            )
        self.assertIn("Reserve လုပ်ထားပြီးသား", str(ctx_res.exception))

        # Duplicate active student rolls in DB aborts
        db_dupes = _make_fake_db([_student("a", 1, "A"), _student("b", 1, "B")])
        with self.assertRaises(roll_mapping_service.RollChangeError):
            await roll_mapping_service.build_unfill_projection(
                db_dupes, major="ceit", semester=3, academic_year="2026-2027", requested_gaps=[1]
            )

        # Invalid roll on active student aborts
        bad_stu = _student("bad", 1, "Bad")
        bad_stu["roll_number"] = None
        bad_stu["roll_no"] = "invalid"
        bad_stu["roll_number_str"] = ""
        with self.assertRaises(roll_mapping_service.RollChangeError):
            await roll_mapping_service.build_unfill_projection(
                _make_fake_db([bad_stu]), major="ceit", semester=3, academic_year="2026-2027", requested_gaps=[1]
            )

    async def test_unfill_cli_args_and_authorization(self):
        # Missing args, non-int, negative, duplicate dedup, invalid major, EC cross-major, SA cross-major
        with (
            patch.object(roll_preroll, "is_super_admin", return_value=False),
            patch.object(roll_preroll, "get_user_major", new=AsyncMock(return_value="ceit")),
            patch.object(roll_preroll, "is_major_authorized", new=AsyncMock(return_value=True)),
        ):
            with self.assertRaises(roll_mapping_service.RollChangeError):
                await roll_preroll.parse_unfill_command_args([], 10)
            with self.assertRaises(roll_mapping_service.RollChangeError):
                await roll_preroll.parse_unfill_command_args(["abc"], 10)
            with self.assertRaises(roll_mapping_service.RollChangeError):
                await roll_preroll.parse_unfill_command_args(["-2"], 10)
            with self.assertRaises(roll_mapping_service.RollChangeError):
                await roll_preroll.parse_unfill_command_args(["invalidmajor", "2"], 10)
            # EC attempting another major (ep) rejected
            with self.assertRaises(roll_mapping_service.RollChangeError):
                await roll_preroll.parse_unfill_command_args(["ep", "2"], 10)

            major, gaps, had_dupes = await roll_preroll.parse_unfill_command_args(["34", "22", "34"], 10)
            self.assertEqual((major, gaps, had_dupes), ("ceit", [22, 34], True))

        # Super Admin can specify another major
        with (
            patch.object(roll_preroll, "is_super_admin", return_value=True),
            patch.object(roll_preroll, "is_major_authorized", new=AsyncMock(return_value=True)),
        ):
            major, gaps, had_dupes = await roll_preroll.parse_unfill_command_args(["ep", "5", "2"], 1)
            self.assertEqual((major, gaps, had_dupes), ("ep", [2, 5], False))

        # DM-only & unauthorized user tests
        upd_grp, msg_grp = self._unfill_dm_update(user_id=10, chat_type="group")
        await roll_preroll.unfill_cmd(upd_grp, SimpleNamespace(args=["2"]))
        self.assertIn("DM", msg_grp.reply_text.call_args.args[0])

        upd_unauth, msg_unauth = self._unfill_dm_update(user_id=777, chat_type="private")
        with (
            patch.object(roll_preroll, "is_super_admin", return_value=False),
            patch.object(roll_preroll, "get_user_major", new=AsyncMock(return_value="ceit")),
            patch.object(roll_preroll, "is_major_authorized", new=AsyncMock(return_value=False)),
        ):
            await roll_preroll.unfill_cmd(upd_unauth, SimpleNamespace(args=["2"]))
        self.assertIn("⛔", msg_unauth.reply_text.call_args.args[0])

    async def test_unfill_preview_confirm_cancel_expiry_staleness_and_ownership(self):
        students = [_student(f"s{r}", r, f"Stu {r}", tg_id=1000 + r) for r in (1, 2, 3, 4)]
        db = _make_fake_db(students, expected_total=4)

        upd, msg = self._unfill_dm_update(user_id=99, chat_type="private")
        with (
            patch.object(roll_preroll, "is_super_admin", return_value=False),
            patch.object(roll_preroll, "get_user_major", new=AsyncMock(return_value="ceit")),
            patch.object(roll_preroll, "is_major_authorized", new=AsyncMock(return_value=True)),
            patch.object(roll_preroll, "get_db", return_value=db),
        ):
            await roll_preroll.unfill_cmd(upd, SimpleNamespace(args=["2"]))

        preview_doc = db.roll_operation_previews.docs[0]
        token = preview_doc["token"]
        sent_text = msg.reply_text.call_args.args[0]
        self.assertIn("UNFILL PREVIEW", sent_text)
        self.assertIn("Old <code>02</code> → New <code>03</code>", sent_text)

        # Wrong user cannot confirm another user's preview
        q_other = SimpleNamespace(data=f"uf:ok:{token}", answer=AsyncMock(), edit_message_text=AsyncMock())
        with (
            patch.object(roll_preroll, "get_db", return_value=db),
            patch.object(roll_preroll, "is_major_authorized", new=AsyncMock(return_value=True)),
        ):
            await roll_preroll.unfill_callback(
                SimpleNamespace(callback_query=q_other, effective_user=SimpleNamespace(id=555, username="other")),
                SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock())),
            )
        self.assertIn("မူလတင်သူ", q_other.answer.call_args.args[0])

        # Cancel discards without changing student_info or reserved_rolls
        q_cancel = SimpleNamespace(data=f"uf:c:{token}", answer=AsyncMock(), edit_message_text=AsyncMock())
        with (
            patch.object(roll_preroll, "get_db", return_value=db),
            patch.object(roll_preroll, "is_major_authorized", new=AsyncMock(return_value=True)),
        ):
            await roll_preroll.unfill_callback(
                SimpleNamespace(callback_query=q_cancel, effective_user=SimpleNamespace(id=99, username="ec")),
                SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock())),
            )
        self.assertEqual([d["roll_number"] for d in db.student_info.docs], [1, 2, 3, 4])
        self.assertEqual(db.reserved_rolls.docs, [])

        # Confirm + duplicate callback idempotency + non-mutation of finance/count/history
        fin = {"sports": {"amount": 5000}}
        hist = [{"transaction_id": "t1", "amount": 5000}]
        db.student_info.docs[2]["paid_funds"] = copy.deepcopy(fin)
        db.student_info.docs[2]["payment_history"] = copy.deepcopy(hist)
        prev2, _ = await roll_mapping_service.create_roll_preview(
            db, actor_id=99, major="ceit", semester=3, academic_year="2026-2027",
            mode="unfill", selected_gaps=[2],
        )
        tok2 = prev2["token"]
        bot = SimpleNamespace(send_message=AsyncMock())
        q_ok = SimpleNamespace(data=f"uf:ok:{tok2}", answer=AsyncMock(), edit_message_text=AsyncMock())
        with (
            patch.object(roll_preroll, "get_db", return_value=db),
            patch.object(roll_preroll, "is_major_authorized", new=AsyncMock(return_value=True)),
        ):
            await roll_preroll.unfill_callback(
                SimpleNamespace(callback_query=q_ok, effective_user=SimpleNamespace(id=99, username="ec")),
                SimpleNamespace(bot=bot),
            )
            # Duplicate confirm callback must be idempotent
            await roll_preroll.unfill_callback(
                SimpleNamespace(callback_query=q_ok, effective_user=SimpleNamespace(id=99, username="ec")),
                SimpleNamespace(bot=bot),
            )
        self.assertIn("UNFILL COMPLETED", q_ok.edit_message_text.call_args_list[0].args[0])
        self.assertIn("Commit လုပ်ပြီးသား", q_ok.edit_message_text.call_args_list[1].args[0])
        self.assertEqual(db.academic_settings.docs[0]["list_total_students"], 4)  # Count unchanged
        s3 = await db.student_info.find_one({"_id": "s3"})
        self.assertEqual(s3["roll_number"], 4)
        self.assertEqual(s3["paid_funds"], fin)
        self.assertEqual(s3["payment_history"], hist)
        self.assertEqual(len(s3["roll_history"]), 1)
        self.assertEqual(s3["roll_history"][0]["change_source"], "roll_unfill")

        # Expired & stale previews rejected
        p_exp, _ = await roll_mapping_service.create_roll_preview(
            db, actor_id=99, major="ceit", semester=3, academic_year="2026-2027",
            mode="unfill", selected_gaps=[3],
        )
        await db.roll_operation_previews.update_one(
            {"_id": p_exp["token"]},
            {"$set": {"expires_at": roll_mapping_service.utc_now() - roll_mapping_service.timedelta(minutes=5)}},
        )
        with self.assertRaises(roll_mapping_service.RollChangeError):
            await roll_mapping_service.commit_roll_preview(db, token=p_exp["token"], actor_id=99)

        p_stale, _ = await roll_mapping_service.create_roll_preview(
            db, actor_id=99, major="ceit", semester=3, academic_year="2026-2027",
            mode="unfill", selected_gaps=[3],
        )
        db.student_info.docs[0]["name"] = db.student_info.docs[0]["name"]
        await db.student_info.update_one({"_id": "s1"}, {"$set": {"roll_number": 9}})
        with self.assertRaises(roll_mapping_service.RollChangeError):
            await roll_mapping_service.commit_roll_preview(db, token=p_stale["token"], actor_id=99)

    async def test_existing_reservation_shifts_and_survives_rollfill_and_rollfinalize(self):
        # 57 active students? Use compact 1..6 for clear verification + other semester/major + transferred untouched
        students = [_student(f"s{r}", r, f"Stu {r}") for r in range(1, 7)]
        other_sem = _student("s_sem2", 3, "Sem2 Stu", semester=2)
        other_major = _student("s_ep", 3, "EP Stu", semester=3)
        other_major["major"] = "ep"
        xfer_stu = _student("s_xfer", 4, "Transferred Stu", semester=3, status="transferred")
        db = _make_fake_db(students + [other_sem, other_major, xfer_stu], expected_total=6)

        # 1. /unfill 4 -> rolls become [1,2,3,5,6,7], reserved=[4]
        p1, _ = await roll_mapping_service.create_roll_preview(
            db, actor_id=99, major="ceit", semester=3, academic_year="2026-2027",
            mode="unfill", selected_gaps=[4],
        )
        await roll_mapping_service.commit_roll_preview(db, token=p1["token"], actor_id=99)
        self.assertEqual([r["roll_number"] for r in db.reserved_rolls.docs if r["status"] == "active"], [4])

        # 2. Simulate reload: run /unfill 2 -> existing reservation 4 must shift to 5!
        p2, _ = await roll_mapping_service.create_roll_preview(
            db, actor_id=99, major="ceit", semester=3, academic_year="2026-2027",
            mode="unfill", selected_gaps=[2],
        )
        await roll_mapping_service.commit_roll_preview(db, token=p2["token"], actor_id=99)
        res_rolls = sorted(r["roll_number"] for r in db.reserved_rolls.docs if r["status"] == "active")
        self.assertEqual(res_rolls, [2, 5])
        active_rolls = sorted(
            d["roll_number"] for d in db.student_info.docs
            if d["major"] == "ceit" and d["current_semester"] == 3 and d.get("status") != "transferred"
        )
        # 6 active students skipping 2 and 5 -> [1, 3, 4, 6, 7, 8]
        self.assertEqual(active_rolls, [1, 3, 4, 6, 7, 8])

        # 3. Verify other semester, other major, and transferred student remained completely untouched
        self.assertEqual((await db.student_info.find_one({"_id": "s_sem2"}))["roll_number"], 3)
        self.assertEqual((await db.student_info.find_one({"_id": "s_ep"}))["roll_number"], 3)
        self.assertEqual((await db.student_info.find_one({"_id": "s_xfer"}))["roll_number"], 4)

        # 4. Now suppose student s3 (at roll 4) transfers out -> ordinary gap at 4 opens while 2, 5 remain RESERVED
        await roll_mapping_service.mark_student_transferred(
            db, major="ceit", semester=3, academic_year="2026-2027", student_id="s3", actor_id=99
        )
        # Active students now at [1, 3, 6, 7, 8] (count=5 == expected_total=5).
        # /rollfill Fill All must close ONLY ordinary gap 4 and preserve reserved [2, 5] -> [1, 3, 4, 6, 7]
        p_rf, proj_rf = await roll_mapping_service.create_roll_preview(
            db, actor_id=99, major="ceit", semester=3, academic_year="2026-2027",
            mode="rollfill", fill_all=True, roster_verified=True,
        )
        self.assertEqual(proj_rf["detected_gaps"], [4])
        self.assertEqual(proj_rf["reserved_rolls"], [2, 5])
        await roll_mapping_service.commit_roll_preview(db, token=p_rf["token"], actor_id=99)
        active_after_rf = sorted(
            d["roll_number"] for d in db.student_info.docs
            if d["major"] == "ceit" and d["current_semester"] == 3 and d.get("status") != "transferred"
        )
        self.assertEqual(active_after_rf, [1, 3, 4, 6, 7])
        self.assertEqual(sorted(r["roll_number"] for r in db.reserved_rolls.docs if r["status"] == "active"), [2, 5])

        # 5. Also verify /rollfinalize + Fill Gaps preserves [2, 5] when s4 (at 6) transfers or moves
        # Move s1 from 1 -> 9 (ordinary gap 1 opens), then run finalize_fill_gaps
        s1_doc = await db.student_info.find_one({"_id": "s1"})
        await roll_mapping_service.stage_manual_roll(
            db, major="ceit", semester=3, academic_year="2026-2027",
            student=s1_doc, new_roll_raw=9, actor_id=99,
        )
        p_fin, _ = await roll_mapping_service.create_roll_preview(
            db, actor_id=99, major="ceit", semester=3, academic_year="2026-2027",
            mode="finalize_fill_gaps", fill_all=True, roster_verified=True,
        )
        await roll_mapping_service.commit_roll_preview(db, token=p_fin["token"], actor_id=99)
        active_after_fin = sorted(
            d["roll_number"] for d in db.student_info.docs
            if d["major"] == "ceit" and d["current_semester"] == 3 and d.get("status") != "transferred"
        )
        self.assertEqual(active_after_fin, [1, 3, 4, 6, 7])

    async def test_unfill_interrupted_commit_recovers_idempotently(self):
        students = [_student("s1", 1, "One"), _student("s2", 2, "Two")]
        db = _make_fake_db(students, expected_total=2)
        p_uf, proj_uf = await roll_mapping_service.create_roll_preview(
            db, actor_id=99, major="ceit", semester=3, academic_year="2026-2027",
            mode="unfill", selected_gaps=[1],
        )
        batch_id = "unfill_crash_batch"
        now = roll_mapping_service.utc_now()
        now_mm = "2026-12-11 12:00:00 PM"
        specs = roll_mapping_service._build_plan_specs(
            proj_uf, major="ceit", semester=3, academic_year="2026-2027",
            actor_id=99, actor_username="ec", batch_id=batch_id, now=now, now_mm=now_mm, mode="unfill",
        )
        shift_ops, new_res = roll_mapping_service._build_unfill_reservation_ops(
            proj_uf, major="ceit", semester=3, academic_year="2026-2027",
            actor_id=99, actor_username="ec", batch_id=batch_id, now=now, now_mm=now_mm,
        )
        # Simulate s1 updated before crash, s2 & reserved_rolls not yet applied
        await db.student_info.update_one(
            {"_id": "s1"}, {"$set": specs[0]["set_fields"], "$push": {"roll_history": specs[0]["history_entry"]}}
        )
        await db.roll_commit_batches.insert_one({
            "_id": batch_id,
            "major": "ceit",
            "semester": 3,
            "academic_year": "2026-2027",
            "mode": "unfill",
            "actor_id": 99,
            "fill_all": False,
            "plan": specs,
            "shift_reservations": shift_ops,
            "new_reservations": new_res,
            "expected_reserved_positions": proj_uf["final_reserved_positions"],
            "status": "applying",
            "created_at": now,
            "created_at_mm": now_mm,
        })

        with patch.object(roll_mapping_service, "get_db", return_value=db):
            rec1 = await roll_mapping_service.recover_interrupted_roll_batches("ceit")
            rec2 = await roll_mapping_service.recover_interrupted_roll_batches("ceit")
        self.assertEqual(rec1, {"checked": 1, "recovered": 1, "failed": 0})
        self.assertEqual(rec2, {"checked": 0, "recovered": 0, "failed": 0})
        self.assertEqual((await db.student_info.find_one({"_id": "s1"}))["roll_number"], 2)
        self.assertEqual((await db.student_info.find_one({"_id": "s2"}))["roll_number"], 3)
        self.assertEqual([r["roll_number"] for r in db.reserved_rolls.docs if r["status"] == "active"], [1])

    async def test_pymongo_database_truthiness_regression_and_static_ast_audit(self):
        import ast
        from pathlib import Path

        # 1. Runtime guard: custom Database-like object that raises NotImplementedError on __bool__
        class StrictDatabase:
            def __init__(self, real_db):
                self._real = real_db

            def __getattr__(self, name):
                return getattr(self._real, name)

            def __bool__(self):
                raise NotImplementedError("Database objects do not implement truth value testing or bool().")

        students = [_student("s1", 1, "One"), _student("s3", 3, "Three")]
        raw_db = _make_fake_db(students, expected_total=2)
        strict_db = StrictDatabase(raw_db)
        prev, _ = await roll_mapping_service.create_roll_preview(
            raw_db, actor_id=99, major="ceit", semester=3, academic_year="2026-2027",
            mode="rollfinalize" if False else "rollfill", fill_all=True, roster_verified=True,
        )
        q = SimpleNamespace(data=f"rollfin:ok:{prev['token']}", answer=AsyncMock(), edit_message_text=AsyncMock())
        with (
            patch.object(roll_request, "is_super_admin", return_value=True),
            patch.object(roll_request, "get_db", return_value=strict_db),
        ):
            await roll_request.roll_finalize_callback(
                SimpleNamespace(callback_query=q, effective_user=SimpleNamespace(id=99, username="sa")),
                SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock())),
            )
        self.assertIn("FINALIZATION SUCCESS", q.edit_message_text.call_args.args[0])

        # 2. Static AST check across all 3 audited files
        db_var_names = {"db", "major_db", "shared_db"}

        def is_db_expr(node: ast.AST) -> bool:
            if isinstance(node, ast.Name) and node.id in db_var_names:
                return True
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "get_db":
                return True
            return False

        violations: list[str] = []
        for rel_path in (
            "handlers/student/roll_request.py",
            "handlers/student/roll_preroll.py",
            "services/roll_mapping_service.py",
        ):
            src = Path(rel_path).read_text(encoding="utf-8")
            tree = ast.parse(src, filename=rel_path)
            for node in ast.walk(tree):
                if isinstance(node, ast.BoolOp):
                    for v in node.values:
                        if is_db_expr(v):
                            violations.append(f"{rel_path}:{node.lineno} BoolOp on DB")
                elif isinstance(node, (ast.If, ast.IfExp)):
                    if is_db_expr(node.test):
                        violations.append(f"{rel_path}:{node.lineno} bare If test on DB")
                elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
                    if is_db_expr(node.operand):
                        violations.append(f"{rel_path}:{node.lineno} `not db` check")

        self.assertEqual(violations, [], f"Unsafe Database truthiness found: {violations}")

    async def test_unfill_dm_notifications_targeting_privacy_and_cancel_preview(self):
        s1 = _student("s1", 1, "Unchanged Alice", tg_id=1001)
        s2 = _student("s2", 2, "Shifted Bob", tg_id=1002)
        s3 = _student("s3", 3, "Shifted Carol", tg_id=1003)
        s_xfer = _student("s_xfer", 2, "Transferred Eve", tg_id=9002, status="transferred")
        db = _make_fake_db([s1, s2, s3, s_xfer], expected_total=3)

        bot = SimpleNamespace(send_message=AsyncMock())
        upd, _ = self._unfill_dm_update(user_id=99, chat_type="private")
        with (
            patch.object(roll_preroll, "is_super_admin", return_value=False),
            patch.object(roll_preroll, "get_user_major", new=AsyncMock(return_value="ceit")),
            patch.object(roll_preroll, "is_major_authorized", new=AsyncMock(return_value=True)),
            patch.object(roll_preroll, "get_db", return_value=db),
        ):
            await roll_preroll.unfill_cmd(upd, SimpleNamespace(args=["2"]))

        # Preview must NOT send DMs
        bot.send_message.assert_not_awaited()
        token = db.roll_operation_previews.docs[0]["token"]

        # Cancel must NOT send DMs
        q_cancel = SimpleNamespace(data=f"uf:c:{token}", answer=AsyncMock(), edit_message_text=AsyncMock())
        with (
            patch.object(roll_preroll, "get_db", return_value=db),
            patch.object(roll_preroll, "is_major_authorized", new=AsyncMock(return_value=True)),
        ):
            await roll_preroll.unfill_callback(
                SimpleNamespace(callback_query=q_cancel, effective_user=SimpleNamespace(id=99, username="ec")),
                SimpleNamespace(bot=bot),
            )
        bot.send_message.assert_not_awaited()

        # Re-create and confirm: only s2 and s3 get DMs (NOT s1 unchanged, NOT s_xfer transferred)
        p2, _ = await roll_mapping_service.create_roll_preview(
            db, actor_id=99, major="ceit", semester=3, academic_year="2026-2027",
            mode="unfill", selected_gaps=[2],
        )
        q_ok = SimpleNamespace(data=f"uf:ok:{p2['token']}", answer=AsyncMock(), edit_message_text=AsyncMock())
        with (
            patch.object(roll_preroll, "get_db", return_value=db),
            patch.object(roll_preroll, "is_major_authorized", new=AsyncMock(return_value=True)),
        ):
            await roll_preroll.unfill_callback(
                SimpleNamespace(callback_query=q_ok, effective_user=SimpleNamespace(id=99, username="ec")),
                SimpleNamespace(bot=bot),
            )

        notified_chat_ids = [call.kwargs["chat_id"] for call in bot.send_message.call_args_list]
        self.assertEqual(notified_chat_ids, [1002, 1003])

        msg_bob = bot.send_message.call_args_list[0].kwargs["text"]
        self.assertIn("Roll Number Update", msg_bob)
        self.assertIn("CEIT", msg_bob)
        self.assertIn("<code>02</code>", msg_bob)
        self.assertIn("<code>03</code>", msg_bob)
        self.assertIn("နေရာလွတ်များကို ထိန်းသိမ်းရန်", msg_bob)
        # Strict privacy: must not expose any other student's name/ID/roll
        self.assertNotIn("Carol", msg_bob)
        self.assertNotIn("1003", msg_bob)
        self.assertNotIn("Alice", msg_bob)

        admin_text = q_ok.edit_message_text.call_args.args[0]
        self.assertIn("Total Changed Students: <b>2</b>", admin_text)
        self.assertIn("DM Sent: <b>2</b> / 2", admin_text)
        self.assertIn("Failed / Undelivered DMs: <b>0</b>", admin_text)

    async def test_unfill_dm_failures_and_outbox_idempotent_retry(self):
        s1 = _student("s1", 1, "One", tg_id=1001)
        s2 = _student("s2", 2, "Two Ok", tg_id=1002)
        s3 = _student("s3", 3, "Three Blocked", tg_id=1003)
        s4 = _student("s4", 4, "Four NoTg", tg_id=1004)
        s4["tg_id"] = None
        db = _make_fake_db([s1, s2, s3, s4], expected_total=4)

        p, _ = await roll_mapping_service.create_roll_preview(
            db, actor_id=99, major="ceit", semester=3, academic_year="2026-2027",
            mode="unfill", selected_gaps=[2],
        )

        blocked_once = True

        async def flaky_send_message(*, chat_id, text, parse_mode=None):
            if chat_id == 1003 and blocked_once:
                raise TelegramError("Forbidden: bot was blocked by the user")
            return SimpleNamespace(message_id=999)

        bot = SimpleNamespace(send_message=AsyncMock(side_effect=flaky_send_message))
        q_ok = SimpleNamespace(data=f"uf:ok:{p['token']}", answer=AsyncMock(), edit_message_text=AsyncMock())
        with (
            patch.object(roll_preroll, "get_db", return_value=db),
            patch.object(roll_preroll, "is_major_authorized", new=AsyncMock(return_value=True)),
        ):
            await roll_preroll.unfill_callback(
                SimpleNamespace(callback_query=q_ok, effective_user=SimpleNamespace(id=99, username="ec")),
                SimpleNamespace(bot=bot),
            )
            # Duplicate confirm callback must not re-send DM to s2
            await roll_preroll.unfill_callback(
                SimpleNamespace(callback_query=q_ok, effective_user=SimpleNamespace(id=99, username="ec")),
                SimpleNamespace(bot=bot),
            )

        # DB commit MUST remain intact despite DM failures
        self.assertEqual((await db.student_info.find_one({"_id": "s2"}))["roll_number"], 3)
        self.assertEqual((await db.student_info.find_one({"_id": "s3"}))["roll_number"], 4)
        self.assertEqual((await db.student_info.find_one({"_id": "s4"}))["roll_number"], 5)

        admin_text = q_ok.edit_message_text.call_args_list[0].args[0]
        self.assertIn("Total Changed Students: <b>3</b>", admin_text)
        self.assertIn("DM Sent: <b>1</b> / 3", admin_text)
        self.assertIn("Failed / Undelivered DMs: <b>2</b>", admin_text)
        self.assertIn("Database တွင် Commit လုပ်ပြီးဖြစ်ပါသည်", admin_text)

        outbox_by_stu = {d["student_record_id"]: d for d in db.roll_notification_outbox.docs}
        self.assertEqual(outbox_by_stu["s2"]["status"], "sent")
        self.assertEqual(outbox_by_stu["s3"]["status"], "failed")
        self.assertIn("blocked", outbox_by_stu["s3"]["last_error"])
        self.assertEqual(outbox_by_stu["s4"]["status"], "skipped_no_tg_id")

        batch_doc = db.roll_commit_batches.docs[0]
        self.assertEqual(batch_doc["notification_summary"]["sent"], 1)
        self.assertEqual(batch_doc["notification_summary"]["failed"], 1)
        self.assertEqual(batch_doc["notification_summary"]["skipped"], 1)

        # Safely retry outbox dispatch after s3 unblocks bot -> s2 is NOT sent again, s3 succeeds!
        bot.send_message.reset_mock()
        blocked_once = False
        retry_report = await roll_preroll.dispatch_roll_notifications(
            bot,
            db,
            batch_id=batch_doc["_id"],
            major="ceit",
            semester=3,
            notifications=batch_doc["plan"],
            mode="unfill",
        )
        retried_ids = [call.kwargs["chat_id"] for call in bot.send_message.call_args_list]
        self.assertEqual(retried_ids, [1003])
        self.assertEqual(retry_report["sent"], 2)  # s2 (already sent) + s3 (retried)
        self.assertEqual(retry_report["skipped"], 1)  # s4 still has no tg_id
        self.assertEqual(
            (await db.roll_notification_outbox.find_one({"_id": f"{batch_doc['_id']}:s3"}))["status"],
            "sent",
        )
