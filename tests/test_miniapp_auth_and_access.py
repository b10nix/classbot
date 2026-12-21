# tests/test_miniapp_auth_and_access.py

import asyncio
import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

from fastapi import HTTPException

from api.auth import (
    MiniAppPrincipal,
    is_dev_auth_bypass_allowed,
    require_ec_for_major,
    require_owner,
    verify_telegram_init_data,
)
from services.miniapp_service import register_miniapp_major


def _sign_init_data(user_dict: dict, bot_token: str, auth_date: int) -> str:
    pairs = {
        "auth_date": str(auth_date),
        "user": json.dumps(user_dict, separators=(",", ":")),
    }
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    pairs["hash"] = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    return urlencode(pairs)


def test_verify_telegram_init_data_valid_invalid_expired():
    token = "123456:TEST_BOT_TOKEN"
    now_ts = int(time.time())
    user = {"id": 424242, "first_name": "Aung", "username": "aung_test"}
    signed = _sign_init_data(user, token, now_ts)

    verified = verify_telegram_init_data(signed, token, now_ts=now_ts)
    assert verified["id"] == 424242

    # Tampered hash rejected
    try:
        verify_telegram_init_data(signed + "0", token, now_ts=now_ts)
        raise AssertionError("Expected tampered hash to fail")
    except ValueError as exc:
        assert "signature" in str(exc).lower()

    # Expired auth_date rejected
    old_signed = _sign_init_data(user, token, now_ts - 90000)
    try:
        verify_telegram_init_data(old_signed, token, max_age_seconds=3600, now_ts=now_ts)
        raise AssertionError("Expected expired initData to fail")
    except ValueError as exc:
        assert "expired" in str(exc).lower()


def test_dev_auth_bypass_disabled_outside_development(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("MINIAPP_DEV_AUTH_BYPASS", "true")
    assert is_dev_auth_bypass_allowed() is False

    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("MINIAPP_DEV_AUTH_BYPASS", "false")
    assert is_dev_auth_bypass_allowed() is False

    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("MINIAPP_DEV_AUTH_BYPASS", "true")
    assert is_dev_auth_bypass_allowed() is True


def test_owner_and_ec_permission_guards():
    student = MiniAppPrincipal(telegram_user_id=10, first_name="Stu")
    ec_ceit = MiniAppPrincipal(
        telegram_user_id=20, first_name="EC", is_ec=True, authorized_majors=["ceit"]
    )
    super_admin = MiniAppPrincipal(
        telegram_user_id=30, first_name="SA", is_super_admin=True, is_owner=False, is_ec=True
    )
    owner = MiniAppPrincipal(
        telegram_user_id=40, first_name="Owner", is_owner=True, is_super_admin=True, is_ec=True
    )

    # Super Admin is NOT Owner
    for p in (student, ec_ceit, super_admin):
        try:
            require_owner(p)
            raise AssertionError("Expected 403 for non-owner")
        except HTTPException as exc:
            assert exc.status_code == 403
    require_owner(owner)

    # EC is strictly major-scoped
    assert require_ec_for_major(ec_ceit, "CEIT") == "ceit"
    try:
        require_ec_for_major(ec_ceit, "EP")
        raise AssertionError("Expected 403 for cross-major EC access")
    except HTTPException as exc:
        assert exc.status_code == 403


class _StrictCollection:
    def __init__(self, docs=None):
        self.docs = list(docs or [])
        self.inserted = []

    def __bool__(self):
        raise NotImplementedError("Collection truth value testing forbidden")

    async def find_one(self, query, *args, **kwargs):
        for d in self.docs:
            if all(d.get(k) == v for k, v in query.items() if not isinstance(v, dict)):
                return d
        return None

    async def update_one(self, filt, update, upsert=False):
        doc = await self.find_one(filt)
        if doc is None and upsert:
            doc = dict(filt)
            doc.update(update.get("$setOnInsert", {}))
            doc.update(update.get("$set", {}))
            self.docs.append(doc)
        elif doc is not None:
            doc.update(update.get("$set", {}))


class _StrictDB:
    def __init__(self):
        self.miniapp_users = _StrictCollection()
        self.user_settings = _StrictCollection()
        self.student_info = _StrictCollection()

    def __bool__(self):
        raise NotImplementedError("Database truth value testing forbidden")


def test_self_declared_registration_does_not_write_student_info(monkeypatch):
    async def _run():
        fake_db = _StrictDB()
        principal = MiniAppPrincipal(telegram_user_id=55555, first_name="Guest")
        async def _no_student(uid):
            return None, None
        monkeypatch.setattr("services.miniapp_service.find_student_record_by_user_id", _no_student)

        profile = await register_miniapp_major(fake_db, principal, major="mc", semester=3, roll="12")
        assert profile["selected_major"] == "MC"
        assert profile["verification_status"] == "unverified"
        assert profile["is_ec"] is False
        assert fake_db.student_info.docs == []

    asyncio.run(_run())
