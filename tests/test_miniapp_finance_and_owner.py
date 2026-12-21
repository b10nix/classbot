# tests/test_miniapp_finance_and_owner.py

import asyncio

from services.finance_service import compute_payment_delta
from services.miniapp_service import list_major_integrations, preview_ec_pay


class _FakeCursor:
    def __init__(self, docs):
        self._docs = list(docs)

    async def to_list(self, length=None):
        return self._docs if length is None else self._docs[:length]


class _FakeCol:
    def __init__(self, docs=None):
        self.docs = list(docs or [])

    def __bool__(self):
        raise NotImplementedError("Collection truthiness forbidden")

    def find(self, filt=None):
        return _FakeCursor(self.docs)

    async def find_one(self, filt):
        return self.docs[0] if self.docs else None


class _FakeFinanceDB:
    def __init__(self):
        self.major_integrations = _FakeCol([])
        self.ec_roles = _FakeCol([
            {"major": "ceit", "role": "ec", "user_id": 1},
            {"major": "ep", "role": "ec", "user_id": 2},
        ])
        self.academic_settings = _FakeCol([
            {"major": "ceit", "current_semester": 3, "list_total_students": 63},
            {"major": "ep", "current_semester": 3, "list_total_students": 57},
        ])
        self.group_routes = _FakeCol([{"primary_major": "ceit", "majors": ["ceit"]}])
        self.funds = _FakeCol([{"fund_id": "aug", "fund_name": "August Fee", "major": "ceit", "target_amount": 30000}])
        self.student_info = _FakeCol([
            {"major": "ceit", "roll_number": 1, "roll_no": "Sem-III-CEIT-01", "name": "Paid Stu", "paid_funds": {"aug": 30000}},
            {"major": "ceit", "roll_number": 2, "roll_no": "Sem-III-CEIT-02", "name": "Partial Stu", "paid_funds": {"aug": 25000}},
            {"major": "ceit", "roll_number": 3, "roll_no": "Sem-III-CEIT-03", "name": "Unpaid Stu", "paid_funds": {}},
        ])

    def __bool__(self):
        raise NotImplementedError("Database truthiness forbidden")


def test_major_integrations_default_ceit_ep_full_others_confession_only():
    async def _run():
        db = _FakeFinanceDB()
        items = await list_major_integrations(db)
        by_major = {i["major"]: i for i in items}
        assert by_major["CEIT"]["integration_mode"] == "full"
        assert by_major["CEIT"]["features"]["finance"] is True
        assert by_major["EP"]["integration_mode"] == "full"
        assert by_major["EP"]["features"]["finance"] is True
        for m in ("EC", "ARCHI", "MC", "MECH", "CIVIL"):
            assert by_major[m]["integration_mode"] == "confession_only"
            assert by_major[m]["features"]["finance"] is False
            assert by_major[m]["features"]["ec_operations"] is False

    asyncio.run(_run())


def test_preview_ec_pay_reuses_compute_payment_delta_cap_and_skip(monkeypatch):
    async def _run():
        fake_db = _FakeFinanceDB()
        monkeypatch.setattr("services.miniapp_service.get_db", lambda major=None: fake_db)
        assert compute_payment_delta(25000, 10000, 30000) == 5000

        res = await preview_ec_pay("ceit", "aug", ["1", "2", "3"], 10000)
        by_roll = {i["roll"]: i for i in res["items"]}
        assert by_roll[1]["skipped"] is True
        assert by_roll[1]["delta"] == 0
        assert by_roll[2]["delta"] == 5000
        assert by_roll[2]["old_paid"] == 25000
        assert by_roll[2]["new_paid"] == 30000
        assert by_roll[3]["delta"] == 10000
        assert res["total_delta"] == 15000

    asyncio.run(_run())
