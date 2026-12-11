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
