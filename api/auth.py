"""Authenticated FastAPI dependency & Telegram WebApp initData HMAC validation."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl

from fastapi import HTTPException, Request, status

from database.db import get_shared_db
from services.major_service import normalize_major
from utils.auth import is_owner, is_super_admin


@dataclass
class MiniAppPrincipal:
    telegram_user_id: int
    first_name: str
    last_name: str = ""
    username: str | None = None
    is_owner: bool = False
    is_super_admin: bool = False
    is_ec: bool = False
    authorized_majors: list[str] = field(default_factory=list)


def verify_telegram_init_data(
    init_data: str,
    bot_token: str,
    *,
    max_age_seconds: int = 86400,
    now_ts: int | None = None,
) -> dict[str, Any]:
    """Validate Telegram Mini App initData per official HMAC-SHA256 algorithm."""
    if not init_data or not isinstance(init_data, str):
        raise ValueError("Missing Telegram initData.")
    if not bot_token:
        raise ValueError("Server TELEGRAM_TOKEN is not configured.")

    pairs = parse_qsl(init_data, keep_blank_values=True)
    data = dict(pairs)
    received_hash = data.pop("hash", None)
    if not received_hash:
        raise ValueError("initData hash is missing.")

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(data.items(), key=lambda kv: kv[0]))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(expected_hash, received_hash):
        raise ValueError("Invalid initData signature.")

    auth_date_raw = data.get("auth_date")
    try:
        auth_date = int(auth_date_raw or 0)
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid auth_date.") from exc

    current = int(time.time()) if now_ts is None else int(now_ts)
    if auth_date <= 0 or (current - auth_date) > max_age_seconds or (auth_date - current) > 300:
        raise ValueError("initData has expired.")

    user_raw = data.get("user")
    if not user_raw:
        raise ValueError("initData user payload is missing.")
    try:
        user_obj = json.loads(user_raw)
    except json.JSONDecodeError as exc:
        raise ValueError("Invalid initData user JSON.") from exc

    if not isinstance(user_obj, dict) or not user_obj.get("id"):
        raise ValueError("initData user ID is missing.")
    return user_obj


def is_dev_auth_bypass_allowed() -> bool:
    """Only allow local dev bypass when BOTH explicit env flags are set."""
    app_env = (os.getenv("APP_ENV") or "").strip().lower()
    bypass = (os.getenv("MINIAPP_DEV_AUTH_BYPASS") or "").strip().lower()
    return app_env == "development" and bypass == "true"


async def build_principal(tg_user: dict[str, Any]) -> MiniAppPrincipal:
    user_id = int(tg_user["id"])
    owner = is_owner(user_id)
    super_admin = is_super_admin(user_id)
    authorized_majors: list[str] = []

    shared = get_shared_db()
    if shared is not None:
        role_docs = await shared.ec_roles.find(
            {"user_id": user_id, "active": {"$ne": False}}
        ).to_list(length=None)
        for doc in role_docs:
            norm = normalize_major(doc.get("major"))
            if norm and norm not in authorized_majors:
                authorized_majors.append(norm)

    if owner or super_admin:
        for default_m in ("ceit", "ep"):
            if default_m not in authorized_majors:
                authorized_majors.append(default_m)

    return MiniAppPrincipal(
        telegram_user_id=user_id,
        first_name=str(tg_user.get("first_name") or "User"),
        last_name=str(tg_user.get("last_name") or ""),
        username=(str(tg_user.get("username")).lstrip("@") if tg_user.get("username") else None),
        is_owner=owner,
        is_super_admin=super_admin,
        is_ec=bool(authorized_majors) or owner or super_admin,
        authorized_majors=authorized_majors,
    )


async def get_current_user(request: Request) -> MiniAppPrincipal:
    init_data = request.headers.get("X-Telegram-Init-Data", "").strip()
    if init_data:
        token = (os.getenv("TELEGRAM_TOKEN") or "").strip()
        try:
            tg_user = verify_telegram_init_data(init_data, token)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=str(exc),
            ) from exc
        return await build_principal(tg_user)

    if is_dev_auth_bypass_allowed():
        raw_id = request.headers.get("X-Dev-User-Id", "900001")
        try:
            dev_id = int(raw_id)
        except ValueError:
            dev_id = 900001
        return await build_principal({
            "id": dev_id,
            "first_name": request.headers.get("X-Dev-First-Name", "Dev"),
            "last_name": "User",
            "username": request.headers.get("X-Dev-Username", "dev_user"),
        })

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Telegram initData authentication required.",
    )


def require_owner(principal: MiniAppPrincipal) -> None:
    if not principal.is_owner:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Owner Master Control access required.",
        )


def require_ec_for_major(principal: MiniAppPrincipal, major: str) -> str:
    norm = normalize_major(major)
    if not norm:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid major code.")
    if principal.is_owner or principal.is_super_admin:
        return norm
    if not principal.is_ec or norm not in principal.authorized_majors:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Active EC authorization required for {norm.upper()}.",
        )
    return norm
