"""Shared service adapters for the Plumber Satellite Telegram Mini App.

Reuses canonical MongoDB collections and existing bot business logic without
duplicating payment, undo, /fundme, nickname, or moderation rules.
"""
from __future__ import annotations

import html
import logging
import os
import re
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Any

from database.db import VALID_MAJOR_CODES, get_db, get_shared_db
from handlers.finance.fundme import (
    classify_students,
    is_active_student,
    normalize_ec_name,
    student_matches_ec,
)
from handlers.social.reactions import (
    REACTION_LABELS,
    ZERO_COUNTS,
    _ensure_vote_index,
    _get_current_week_posts,
    _post_score,
    get_reaction_counts,
)
from services.audit_service import log_audit
from services.finance_service import (
    build_fund_major_filter,
    build_major_filter,
    compute_payment_delta,
    extract_paid_amount,
    extract_roll_number,
    get_paid_amount_for_fund,
    get_short_roll,
    record_student_payment,
    undo_student_payment,
)
from services.major_service import (
    _build_major_group_mapping,
    find_student_record_by_user_id,
    normalize_major,
)
from services.roll_number_service import RollNumberError, parse_roll_number
from utils.auth import is_super_admin
from utils.constants import VIP_USERS
from utils.helpers import get_mm_time, get_user_identity
from utils.security import (
    check_daily_limit,
    check_user_cooldown,
    increment_daily_limit,
    update_user_cooldown,
)

logger = logging.getLogger(__name__)
MM_TZ = timezone(timedelta(hours=6, minutes=30))


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _format_relative_time(value: Any) -> str:
    if not isinstance(value, datetime):
        return ""
    now = _utc_now()
    dt = value.replace(tzinfo=None) if value.tzinfo is not None else value
    diff = max(0, int((now - dt).total_seconds()))
    if diff < 60:
        return "Now"
    if diff < 3600:
        return f"{diff // 60}m"
    if diff < 86400:
        return f"{diff // 3600}h"
    return f"{diff // 86400}d"


def _default_features(is_full: bool) -> dict[str, bool]:
    if is_full:
        return {
            "feed": True,
            "confessions": True,
            "campus": True,
            "timetable": True,
            "tasks": True,
            "attendance": True,
            "wifi": True,
            "group_matcher": True,
            "student_roster": True,
            "finance": True,
            "ec_operations": True,
        }
    return {
        "feed": True,
        "confessions": True,
        "campus": False,
        "timetable": False,
        "tasks": False,
        "attendance": False,
        "wifi": True,
        "group_matcher": False,
        "student_roster": False,
        "finance": False,
        "ec_operations": False,
    }


_READABLE_CONTENT_QUERY: dict[str, Any] = {
    "$or": [
        {"msg": {"$exists": True, "$ne": ""}},
        {"text": {"$exists": True, "$ne": ""}},
        {"caption": {"$exists": True, "$ne": ""}},
        {"content": {"$exists": True, "$ne": ""}},
    ]
}

_RATE_LIMIT_BUCKETS: dict[tuple[int, str], deque[float]] = defaultdict(deque)


def check_action_rate_limit(user_id: int, action: str, *, max_calls: int = 20, window_seconds: float = 60.0) -> int:
    """Sliding-window in-memory rate limiter. Returns retry_after seconds (0 if allowed)."""
    now = time.monotonic()
    key = (int(user_id), str(action))
    bucket = _RATE_LIMIT_BUCKETS[key]
    while bucket and (now - bucket[0]) >= window_seconds:
        bucket.popleft()
    if len(bucket) >= max_calls:
        return max(1, int(window_seconds - (now - bucket[0])) + 1)
    bucket.append(now)
    return 0


def _extract_post_body(doc: dict[str, Any]) -> str | None:
    """Extract recoverable text from canonical/legacy fields without inventing content."""
    for field in ("msg", "text", "caption", "content"):
        val = doc.get(field)
        if isinstance(val, str):
            stripped = val.strip()
            if stripped:
                return stripped
    return None


def _extract_post_timestamp(doc: dict[str, Any]) -> datetime | None:
    """Preserve original created_at; fallback to ObjectId generation time only when body exists."""
    created = doc.get("created_at")
    if isinstance(created, datetime):
        return created.replace(tzinfo=None) if created.tzinfo is not None else created
    if isinstance(created, str) and created.strip():
        try:
            parsed = datetime.fromisoformat(created.strip().replace("Z", "+00:00"))
            return parsed.astimezone(timezone.utc).replace(tzinfo=None) if parsed.tzinfo else parsed
        except ValueError:
            pass
    oid = doc.get("_id")
    gen_time = getattr(oid, "generation_time", None)
    if isinstance(gen_time, datetime):
        return gen_time.astimezone(timezone.utc).replace(tzinfo=None)
    return None


def _encode_feed_cursor(dt: datetime | None, post_id: str) -> str | None:
    if dt is None or not post_id:
        return None
    return f"{dt.isoformat()}|{post_id}"


def _decode_feed_cursor(cursor: str | None) -> tuple[datetime, str] | None:
    if not cursor or "|" not in cursor:
        return None
    ts_part, pid = cursor.split("|", 1)
    if not pid:
        return None
    try:
        dt = datetime.fromisoformat(ts_part.replace("Z", "+00:00"))
        dt_naive = dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt
        return dt_naive, pid
    except ValueError:
        return None


def _build_telegram_reply_url(doc: dict[str, Any], bot_username: str | None = None) -> str | None:
    username = (bot_username or os.getenv("TELEGRAM_BOT_USERNAME") or "").strip().lstrip("@")
    targets = doc.get("targets") or []
    post_id = str(doc.get("post_id") or "")
    if not username or not post_id or not targets:
        return None
    first = targets[0] if isinstance(targets[0], dict) else None
    chat_id = first.get("chat_id") if first else None
    if chat_id is None:
        return None
    return f"https://t.me/{username}?start=reply_{post_id}_{chat_id}"


async def ensure_miniapp_indexes(db) -> None:
    if db is None:
        return
    try:
        await db.miniapp_users.create_index([("telegram_user_id", 1)], unique=True)
        await db.major_integrations.create_index([("major", 1)], unique=True)
        await db.published_posts.create_index([("created_at", -1), ("post_id", 1)])
        await db.reaction_votes.create_index([("post_id", 1), ("user_id", 1)], unique=True, name="uniq_post_reaction_user")
        await db.post_comments.create_index([("post_id", 1), ("created_at", 1)])
        await db.miniapp_notifications.create_index([("event_key", 1)], unique=True)
        await db.miniapp_notifications.create_index([("user_id", 1), ("created_at", -1)])
        await db.presentation_groups.create_index([("major", 1), ("semester", 1)])
    except Exception:
        logger.exception("Failed creating Mini App MongoDB indexes")


async def list_major_integrations(db) -> list[dict[str, Any]]:
    """Build integration config per major from `major_integrations` or live DB state."""
    if db is None:
        return []

    overrides = {}
    for doc in await db.major_integrations.find({}).to_list(length=50):
        m = normalize_major(doc.get("major"))
        if m:
            overrides[m] = doc

    ec_docs = await db.ec_roles.find({"active": {"$ne": False}}).to_list(length=None)
    ec_counts: dict[str, int] = {}
    for row in ec_docs:
        m = normalize_major(row.get("major"))
        if m:
            ec_counts[m] = ec_counts.get(m, 0) + 1

    ac_docs = await db.academic_settings.find({}).to_list(length=50)
    ac_by_major = {normalize_major(d.get("major")): d for d in ac_docs if normalize_major(d.get("major"))}

    route_docs = await db.group_routes.find({}).to_list(length=100)
    routed_majors: set[str] = set()
    for r in route_docs:
        pm = normalize_major(r.get("primary_major"))
        if pm:
            routed_majors.add(pm)
        for rm in r.get("majors") or []:
            nm = normalize_major(rm)
            if nm:
                routed_majors.add(nm)

    result: list[dict[str, Any]] = []
    for major in VALID_MAJOR_CODES:
        ov = overrides.get(major)
        ac = ac_by_major.get(major)
        active_ecs = ec_counts.get(major, 0)
        has_roster = ac is not None
        has_route = major in routed_majors
        default_full = has_roster and active_ecs > 0
        mode = str(ov.get("integration_mode") or ("full" if default_full else "confession_only")) if ov else (
            "full" if default_full else "confession_only"
        )
        is_full = mode == "full"
        features = dict(_default_features(is_full))
        if ov and isinstance(ov.get("features"), dict):
            for k, v in ov["features"].items():
                if k in features:
                    features[k] = bool(v)
        # Safety: never expose finance/ec_operations on confession-only mode.
        if not is_full:
            features["finance"] = False
            features["ec_operations"] = False

        result.append({
            "major": major.upper(),
            "integration_mode": mode,
            "features": features,
            "has_roster": has_roster,
            "active_ec_count": active_ecs,
            "has_group_route": has_route,
            "has_timetable": is_full,
            "student_count": int((ac or {}).get("list_total_students") or 0),
        })
    return result


async def get_major_integration(db, major: str | None) -> dict[str, Any] | None:
    norm = normalize_major(major)
    if not norm or db is None:
        return None
    for item in await list_major_integrations(db):
        if item["major"].lower() == norm:
            return item
    return None


async def get_or_create_miniapp_profile(db, principal) -> dict[str, Any]:
    """Ensure a `miniapp_users` record exists and link canonical `student_info` if verified."""
    uid = int(principal.telegram_user_id)
    now = _utc_now()
    existing = await db.miniapp_users.find_one({"telegram_user_id": uid}) if db is not None else None
    student, student_major = await find_student_record_by_user_id(uid)

    user_settings = await db.user_settings.find_one({"user_id": uid}) if db is not None else None
    community_nick = (user_settings or {}).get("nickname") or (user_settings or {}).get("emoji")
    nick_changed = bool((user_settings or {}).get("nick_changed", False))

    selected_major = student_major or (normalize_major(existing.get("selected_major")) if existing else None)
    selected_sem = (
        student.get("current_semester") if student else (existing.get("selected_semester") if existing else None)
    )
    selected_roll = student.get("roll_no") if student else (existing.get("selected_roll") if existing else None)
    roll_num = extract_roll_number(student) if student else None
    if roll_num == 9999:
        roll_num = None
    elif roll_num is None and selected_roll:
        m = re.search(r"(\d+)\s*$", str(selected_roll))
        roll_num = int(m.group(1)) if m else None

    if student is not None:
        reg_status = "registered"
        ver_status = "verified"
        stu_record_id = str(student.get("internal_id") or student.get("_id"))
        omni_id = f"OMNI-{(student_major or 'STU').upper()}-{roll_num}" if roll_num else stu_record_id
    elif existing and existing.get("selected_major"):
        reg_status = "registered"
        ver_status = str(existing.get("verification_status") or "unverified")
        stu_record_id = existing.get("student_record_id")
        omni_id = None
    else:
        reg_status = "confession_only"
        ver_status = "none"
        stu_record_id = None
        omni_id = None

    update_fields = {
        "telegram_username": principal.username,
        "first_name": principal.first_name,
        "last_name": principal.last_name,
        "miniapp_updated_at": now,
        "selected_major": selected_major.upper() if selected_major else None,
        "selected_semester": int(selected_sem) if selected_sem else None,
        "selected_roll": selected_roll,
        "registration_status": reg_status,
        "verification_status": ver_status,
        "student_record_id": stu_record_id,
        "avatar_url": (student or existing or {}).get("avatar_url"),
    }
    if db is not None:
        await db.miniapp_users.update_one(
            {"telegram_user_id": uid},
            {"$set": update_fields, "$setOnInsert": {"miniapp_created_at": now}},
            upsert=True,
        )

    display_name = " ".join(p for p in (principal.first_name, principal.last_name) if p).strip() or "User"
    initials = "".join(p[0].upper() for p in display_name.split()[:2]) or "U"
    return {
        "telegram_user_id": uid,
        "telegram_username": principal.username,
        "first_name": principal.first_name,
        "last_name": principal.last_name,
        "display_name": display_name,
        "initials": initials,
        "selected_major": selected_major.upper() if selected_major else None,
        "selected_semester": int(selected_sem) if selected_sem else None,
        "selected_roll": selected_roll,
        "roll_number": roll_num,
        "registration_status": reg_status,
        "verification_status": ver_status,
        "student_record_id": stu_record_id,
        "omni_id": omni_id,
        "avatar_url": update_fields["avatar_url"],
        "community_nickname": community_nick,
        "nick_changed": nick_changed,
        "is_vip_nick": (uid in VIP_USERS) or is_super_admin(uid),
        "is_ec": principal.is_ec,
        "is_super_admin": principal.is_super_admin,
        "is_owner": principal.is_owner,
        "authorized_majors": [m.upper() for m in principal.authorized_majors],
    }


async def register_miniapp_major(db, principal, *, major: str, semester: int, roll: str) -> dict[str, Any]:
    """Save optional Major registration strictly in `miniapp_users` (never writes fake `student_info`)."""
    norm_major = normalize_major(major)
    if not norm_major:
        raise ValueError("Invalid major code.")
    if not (1 <= int(semester) <= 12):
        raise ValueError("Semester must be between 1 and 12.")
    clean_roll = str(roll or "").strip()
    if not clean_roll:
        raise ValueError("Roll number is required.")

    try:
        parsed = parse_roll_number(clean_roll)
        roll_num = parsed.get("roll_number")
    except RollNumberError:
        m = re.search(r"(\d+)\s*$", clean_roll)
        if not m:
            raise ValueError("Roll number must end with a valid number.")
        roll_num = int(m.group(1))

    uid = int(principal.telegram_user_id)
    now = _utc_now()
    # Only verify if the official student record actually carries this user's Telegram ID.
    student, stu_major = await find_student_record_by_user_id(uid)
    if student and stu_major == norm_major:
        ver_status = "verified"
        stu_id = str(student.get("internal_id") or student.get("_id"))
    else:
        ver_status = "unverified"
        stu_id = None

    await db.miniapp_users.update_one(
        {"telegram_user_id": uid},
        {
            "$set": {
                "selected_major": norm_major.upper(),
                "selected_semester": int(semester),
                "selected_roll": clean_roll,
                "roll_number": roll_num,
                "registration_status": "registered",
                "verification_status": ver_status,
                "student_record_id": stu_id,
                "profile_completed_at": now,
                "miniapp_updated_at": now,
            },
            "$setOnInsert": {"miniapp_created_at": now},
        },
        upsert=True,
    )
    return await get_or_create_miniapp_profile(db, principal)


def _normalize_feed_post(
    doc: dict[str, Any],
    *,
    viewer_id: int,
    my_reaction: str | None = None,
    comment_count: int = 0,
    resolved_major: str | None = None,
    bot_username: str | None = None,
) -> dict[str, Any] | None:
    """Normalize legacy/modern `published_posts` documents without exposing anonymous identity."""
    body = _extract_post_body(doc)
    if not body:
        return None
    post_type = str(doc.get("type") or "post")
    is_anon = post_type == "confess_anon"
    raw_sig = html.unescape(str(doc.get("name") or doc.get("signature") or "Anonymous")).strip()
    author = "Anonymous" if is_anon else (raw_sig or "Anonymous")
    counts = get_reaction_counts(doc)
    initials = None if is_anon else (author[:2].upper() if author else "?")
    sender_id = doc.get("sender_id")
    is_mine = False
    if not is_anon and sender_id is not None:
        try:
            is_mine = int(sender_id) == int(viewer_id)
        except (TypeError, ValueError):
            is_mine = False

    ts = _extract_post_timestamp(doc)
    raw_major = resolved_major or doc.get("major")
    major_label = str(raw_major).upper() if raw_major and str(raw_major).lower() != "all" else "All"

    raw_media = doc.get("media_url")
    media_url = str(raw_media).strip() if isinstance(raw_media, str) and raw_media.strip().startswith("https://") else None

    return {
        "id": str(doc.get("post_id") or doc.get("_id")),
        "type": post_type if post_type in ("post", "confess_anon", "confess_custom") else "post",
        "anonymous": is_anon,
        "author": author,
        "initials": initials,
        "avatarBg": "#ECECEF" if is_anon else "#E6DDD5",
        "avatarInk": "#52525B" if is_anon else "#5C4B3E",
        "major": major_label,
        "time": _format_relative_time(ts),
        "created_at": ts.isoformat() + "Z" if ts is not None else None,
        "category": "confessions" if "confess" in post_type else "major",
        "body": body,
        "media_url": media_url,
        "reactions": counts,
        "my_reaction": my_reaction,
        "mine": is_mine,
        "comment_count": int(comment_count),
        "comments": [],
        "score": _post_score(doc),
        "telegram_reply_url": _build_telegram_reply_url(doc, bot_username),
    }


async def _batch_load_post_meta(db, viewer_id: int, post_ids: list[str]) -> tuple[dict[str, str], dict[str, int]]:
    """Load viewer reaction votes and comment counts for a page in two batched queries."""
    my_votes: dict[str, str] = {}
    comment_counts: dict[str, int] = {}
    if not post_ids or db is None:
        return my_votes, comment_counts
    for v in await db.reaction_votes.find({"post_id": {"$in": post_ids}, "user_id": int(viewer_id)}).to_list(length=None):
        my_votes[str(v.get("post_id"))] = str(v.get("reaction"))
    for c in await db.post_comments.find({"post_id": {"$in": post_ids}}, {"post_id": 1}).to_list(length=None):
        pid = str(c.get("post_id"))
        comment_counts[pid] = comment_counts.get(pid, 0) + 1
    return my_votes, comment_counts


async def list_historical_feed(
    db,
    *,
    viewer_id: int,
    filter_mode: str = "all",
    user_major: str | None = None,
    user_verified: bool = False,
    cursor: str | None = None,
    skip: int = 0,
    limit: int = 20,
) -> dict[str, Any]:
    if db is None:
        return {
            "posts": [],
            "next_cursor": None,
            "has_more": False,
            "total": 0,
            "retention": {"total_records": 0, "displayable_records": 0, "legacy_without_text": 0},
        }

    safe_limit = max(1, min(int(limit), 30))
    norm_major = normalize_major(user_major) if user_verified else None
    if filter_mode == "major" and (not user_verified or not norm_major):
        raise PermissionError("Verified major registration required for My Major feed.")

    clauses: list[dict[str, Any]] = [_READABLE_CONTENT_QUERY]
    if filter_mode == "confessions":
        clauses.append({"type": {"$in": ["confess_anon", "confess_custom"]}})

    decoded_cursor = _decode_feed_cursor(cursor)
    if decoded_cursor is not None:
        cursor_dt, cursor_pid = decoded_cursor
        clauses.append({
            "$or": [
                {"created_at": {"$lt": cursor_dt}},
                {"created_at": cursor_dt, "post_id": {"$lt": cursor_pid}},
            ]
        })

    query: dict[str, Any] = clauses[0] if len(clauses) == 1 else {"$and": clauses}
    fetch_cap = safe_limit + 1 if filter_mode != "major" else 200
    raw_docs = await db.published_posts.find(query).sort([("created_at", -1), ("post_id", -1)]).to_list(length=fetch_cap + (0 if decoded_cursor else skip))

    if filter_mode == "major" and norm_major:
        group_to_major = await _build_major_group_mapping(db)
        # Only inspect sender_id for NON-anonymous posts to preserve confession anonymity.
        sender_ids = sorted({
            int(d["sender_id"])
            for d in raw_docs
            if str(d.get("type") or "post") == "post" and d.get("sender_id") is not None
        })
        major_sender_ids: set[int] = set()
        if sender_ids and getattr(db, "student_info", None) is not None:
            stu_docs = await db.student_info.find(
                {
                    "$and": [
                        build_major_filter(norm_major),
                        {"$or": [{"tg_id": {"$in": sender_ids}}, {"user_id": {"$in": sender_ids}}]},
                    ]
                },
                {"tg_id": 1, "user_id": 1},
            ).to_list(length=None)
            for s in stu_docs:
                if s.get("tg_id") is not None:
                    major_sender_ids.add(int(s["tg_id"]))
                if s.get("user_id") is not None:
                    major_sender_ids.add(int(s["user_id"]))

        filtered_docs = []
        for doc in raw_docs:
            doc_major = normalize_major(doc.get("major"))
            if doc_major == norm_major:
                filtered_docs.append(doc)
                continue
            target_matches = any(
                isinstance(t, dict) and group_to_major.get(int(t.get("chat_id", 0))) == norm_major
                for t in (doc.get("targets") or [])
                if t.get("chat_id") is not None
            )
            if target_matches:
                filtered_docs.append(doc)
                continue
            if str(doc.get("type") or "post") == "post" and doc.get("sender_id") is not None:
                try:
                    if int(doc["sender_id"]) in major_sender_ids:
                        filtered_docs.append(doc)
                except (TypeError, ValueError):
                    pass
        raw_docs = filtered_docs

    seen_ids: set[str] = set()
    deduped: list[dict[str, Any]] = []
    for doc in raw_docs:
        pid = str(doc.get("post_id") or doc.get("_id"))
        if pid in seen_ids or _extract_post_body(doc) is None:
            continue
        seen_ids.add(pid)
        deduped.append(doc)

    if decoded_cursor is None and skip > 0:
        deduped = deduped[skip:]

    has_more = len(deduped) > safe_limit
    page_docs = deduped[:safe_limit]
    page_ids = [str(d.get("post_id") or d.get("_id")) for d in page_docs]
    my_votes, comment_counts = await _batch_load_post_meta(db, viewer_id, page_ids)

    posts = []
    for doc in page_docs:
        pid = str(doc.get("post_id") or doc.get("_id"))
        normalized = _normalize_feed_post(
            doc,
            viewer_id=viewer_id,
            my_reaction=my_votes.get(pid),
            comment_count=comment_counts.get(pid, 0),
            resolved_major=norm_major if filter_mode == "major" else None,
        )
        if normalized is not None:
            posts.append(normalized)

    next_cursor = None
    if has_more and page_docs:
        last_doc = page_docs[-1]
        next_cursor = _encode_feed_cursor(
            _extract_post_timestamp(last_doc),
            str(last_doc.get("post_id") or last_doc.get("_id")),
        )

    total_records = await db.published_posts.count_documents({})
    displayable_total = await db.published_posts.count_documents(_READABLE_CONTENT_QUERY)
    return {
        "posts": posts,
        "next_cursor": next_cursor,
        "has_more": has_more,
        "total": int(displayable_total) if filter_mode == "all" else len(posts) + (1 if has_more else 0),
        "retention": {
            "total_records": int(total_records),
            "displayable_records": int(displayable_total),
            "legacy_without_text": max(0, int(total_records) - int(displayable_total)),
        },
    }


async def get_weekly_trending_posts(db, viewer_id: int) -> list[dict[str, Any]]:
    if db is None:
        return []
    ranked, _ = await _get_current_week_posts(db)
    readable = [doc for doc in ranked if _extract_post_body(doc) is not None][:3]
    page_ids = [str(d.get("post_id") or d.get("_id")) for d in readable]
    my_votes, comment_counts = await _batch_load_post_meta(db, viewer_id, page_ids)
    out = []
    for doc in readable:
        pid = str(doc.get("post_id") or doc.get("_id"))
        item = _normalize_feed_post(
            doc,
            viewer_id=viewer_id,
            my_reaction=my_votes.get(pid),
            comment_count=comment_counts.get(pid, 0),
        )
        if item is not None:
            out.append(item)
    return out


async def toggle_feed_reaction(db, *, post_id: str, principal, kind: str) -> dict[str, Any]:
    if kind not in REACTION_LABELS:
        raise ValueError("Invalid reaction type.")
    post = await db.published_posts.find_one({"post_id": post_id})
    if not post:
        raise LookupError("Post not found.")

    uid = int(principal.telegram_user_id)
    try:
        await _ensure_vote_index(db)
    except Exception:
        logger.debug("Could not ensure vote index", exc_info=True)

    vote_filter = {"post_id": post_id, "user_id": uid}
    current = await db.reaction_votes.find_one(vote_filter)
    my_reaction: str | None = kind

    if current and current.get("reaction") == kind:
        res = await db.reaction_votes.delete_one(vote_filter)
        if res.deleted_count:
            await db.published_posts.update_one({"post_id": post_id}, {"$inc": {f"reaction_counts.{kind}": -1}})
        my_reaction = None
    elif current:
        old_kind = str(current.get("reaction"))
        res = await db.reaction_votes.update_one(
            {**vote_filter, "reaction": old_kind},
            {
                "$set": {
                    "reaction": kind,
                    "sender_first_name": principal.first_name,
                    "sender_username": principal.username,
                    "updated_at": _utc_now(),
                }
            },
        )
        if res.modified_count:
            await db.published_posts.update_one(
                {"post_id": post_id},
                {"$inc": {f"reaction_counts.{old_kind}": -1, f"reaction_counts.{kind}": 1}},
            )
    else:
        try:
            await db.reaction_votes.insert_one({
                "post_id": post_id,
                "user_id": uid,
                "reaction": kind,
                "sender_first_name": principal.first_name,
                "sender_username": principal.username,
                "created_at": _utc_now(),
            })
        except Exception:
            duplicate = await db.reaction_votes.find_one(vote_filter)
            if duplicate:
                refreshed_dup = await db.published_posts.find_one({"post_id": post_id}) or post
                return {"reactions": get_reaction_counts(refreshed_dup), "my_reaction": duplicate.get("reaction")}
            raise
        await db.published_posts.update_one({"post_id": post_id}, {"$inc": {f"reaction_counts.{kind}": 1}})

    refreshed = await db.published_posts.find_one({"post_id": post_id}) or post
    return {"reactions": get_reaction_counts(refreshed), "my_reaction": my_reaction}


async def list_post_comments(db, *, post_id: str, limit: int = 100) -> list[dict[str, Any]]:
    if db is None:
        return []
    safe_limit = max(1, min(int(limit), 200))
    rows = await db.post_comments.find({"post_id": post_id}).sort("created_at", 1).to_list(length=safe_limit)
    out = []
    for r in rows:
        ts = _extract_post_timestamp(r)
        out.append({
            "id": str(r.get("_id")),
            "post_id": post_id,
            "parent_comment_id": str(r["parent_comment_id"]) if r.get("parent_comment_id") else None,
            "author": html.unescape(str(r.get("author") or "User")),
            "anonymous": bool(r.get("anonymous", False)),
            "time": _format_relative_time(ts),
            "created_at": ts.isoformat() + "Z" if ts is not None else None,
            "text": str(r.get("text") or ""),
        })
    return out


async def add_post_comment(
    db,
    *,
    post_id: str,
    principal,
    text: str,
    parent_comment_id: str | None = None,
) -> dict[str, Any]:
    clean_text = str(text or "").strip()
    if not clean_text:
        raise ValueError("Comment text is required.")
    post = await db.published_posts.find_one({"post_id": post_id})
    if not post:
        raise LookupError("Post not found.")

    parent_author_id = None
    if parent_comment_id:
        parent_doc = await db.post_comments.find_one({"post_id": post_id, "_id": parent_comment_id})
        if parent_doc is None:
            from bson import ObjectId
            if ObjectId.is_valid(parent_comment_id):
                parent_doc = await db.post_comments.find_one({"post_id": post_id, "_id": ObjectId(parent_comment_id)})
        if parent_doc is None:
            raise LookupError("Parent comment not found.")
        parent_author_id = parent_doc.get("author_id")

    uid = int(principal.telegram_user_id)
    author = html.unescape(await get_user_identity(uid))
    now = _utc_now()
    doc = {
        "post_id": post_id,
        "parent_comment_id": parent_comment_id or None,
        "author_id": uid,
        "author": author,
        "anonymous": False,
        "text": clean_text,
        "created_at": now,
    }
    res = await db.post_comments.insert_one(doc)
    comment_id = str(res.inserted_id)

    # Create idempotent in-app reply notification (never expose anonymous author identity).
    notify_uid = parent_author_id if parent_author_id is not None else post.get("sender_id")
    if notify_uid is not None:
        try:
            target_uid = int(notify_uid)
            if target_uid != uid:
                title = f"{author} replied to your comment" if parent_comment_id else f"{author} replied to your post"
                await db.miniapp_notifications.update_one(
                    {"event_key": f"reply:{comment_id}:{target_uid}"},
                    {
                        "$setOnInsert": {
                            "user_id": target_uid,
                            "category": "social",
                            "title": title,
                            "desc": clean_text[:120],
                            "post_id": post_id,
                            "unread": True,
                            "created_at": now,
                        }
                    },
                    upsert=True,
                )
        except Exception:
            logger.warning("Could not create reply notification for post %s", post_id)

    return {
        "id": comment_id,
        "post_id": post_id,
        "parent_comment_id": parent_comment_id or None,
        "author": author,
        "anonymous": False,
        "time": "Now",
        "created_at": now.isoformat() + "Z",
        "text": clean_text,
    }


async def submit_feed_post(
    db,
    principal,
    *,
    post_type: str,
    body: str,
    signature: str | None = None,
    media_url: str | None = None,
) -> dict[str, Any]:
    clean_body = str(body or "").strip()
    if not clean_body:
        raise ValueError("Post body is required.")
    if post_type not in ("post", "confess_anon", "confess_custom"):
        raise ValueError("Invalid post type.")

    if media_url is not None and str(media_url).strip():
        if not str(media_url).strip().startswith("https://"):
            raise ValueError("Media URL must be a valid HTTPS URL.")
        safe_media: str | None = str(media_url).strip()
    else:
        safe_media = None

    uid = int(principal.telegram_user_id)
    daily_ok, limit_count = await check_daily_limit(uid)
    if not daily_ok:
        raise PermissionError(f"Daily limit ({limit_count}) reached.")
    remain = await check_user_cooldown(uid)
    if remain > 0:
        raise PermissionError(f"Please wait {remain}s before posting again.")

    # Never trust client-submitted major; derive from verified student record.
    student, verified_major = await find_student_record_by_user_id(uid)
    resolved_major = verified_major if (student and verified_major) else "all"

    post_id = str(uuid.uuid4())[:8]

    if post_type in ("confess_anon", "confess_custom"):
        clean_sig = (signature or "").strip()[:32]
        if post_type == "confess_custom" and not clean_sig:
            raise ValueError("Signature is required for named confessions.")
        pending_doc = {
            "post_id": post_id,
            "type": post_type,
            "msg": clean_body,
            "signature": clean_sig if post_type == "confess_custom" else None,
            "name": clean_sig if post_type == "confess_custom" else None,
            "major": resolved_major,
            "sender_id": uid,
            "sender_first_name": principal.first_name,
            "sender_username": principal.username,
            "media_url": safe_media,
            "time": get_mm_time(),
            "source": "miniapp",
        }
        await db.pending_posts.insert_one(pending_doc)
        await update_user_cooldown(uid)
        await increment_daily_limit(uid)
        return {"status": "pending", "pending_id": post_id}

    display_sig = html.unescape(await get_user_identity(uid))
    pub_doc = {
        "post_id": post_id,
        "type": "post",
        "signature": display_sig,
        "sender_id": uid,
        "sender_first_name": principal.first_name,
        "sender_username": principal.username,
        "msg": clean_body,
        "major": resolved_major,
        "media_url": safe_media,
        "targets": [],
        "reaction_counts": dict(ZERO_COUNTS),
        "reaction_bonus": dict(ZERO_COUNTS),
        "creator_excluded": False,
        "created_at": _utc_now(),
        "source": "miniapp",
    }
    await db.published_posts.insert_one(pub_doc)
    await update_user_cooldown(uid)
    await increment_daily_limit(uid)
    return {"status": "published", "post": _normalize_feed_post(pub_doc, viewer_id=uid)}


async def get_ec_fundme_data(user_id: int, major: str, fund_id: str | None = None) -> dict[str, Any]:
    """Reuse exact /fundme read-only logic from handlers/finance/fundme.py."""
    norm = normalize_major(major)
    db = get_db(major=norm)
    shared = get_shared_db()
    if db is None or shared is None or not norm:
        return {"funds": [], "active_fund": None, "classified": None}

    funds = await db.funds.find(
        {"$and": [build_fund_major_filter(norm), {"status": {"$ne": "archived"}}]}
    ).to_list(length=50)
    chosen = next(
        (f for f in funds if fund_id and str(f.get("fund_id")).casefold() == fund_id.casefold()),
        funds[0] if funds else None,
    )
    if not chosen:
        return {"funds": [], "active_fund": None, "classified": None}

    role_rows = await shared.ec_roles.find(
        {"user_id": int(user_id), "major": norm, "active": {"$ne": False}}
    ).to_list(length=None)
    nicknames = {normalize_ec_name(r.get("nickname")) for r in role_rows}
    nicknames.discard("")
    nicknames.discard("ec")

    raw_students = await db.student_info.find(build_major_filter(norm)).to_list(length=None)
    assigned = [
        s for s in raw_students if is_active_student(s) and student_matches_ec(s, int(user_id), nicknames)
    ]
    classified = classify_students(assigned, str(chosen["fund_id"]), int(chosen.get("target_amount") or 0))
    return {"funds": funds, "active_fund": chosen, "classified": classified}


async def preview_ec_pay(major: str, fund_id: str, rolls: list[str], requested_amount: int) -> dict[str, Any]:
    """Compute exact partial top-up preview using `services.finance_service.compute_payment_delta`."""
    norm = normalize_major(major)
    db = get_db(major=norm)
    if db is None or not norm:
        raise RuntimeError("Database unavailable.")
    fund = await db.funds.find_one(
        {"$and": [build_fund_major_filter(norm), {"fund_id": re.compile(f"^{re.escape(fund_id)}$", re.IGNORECASE)}]}
    )
    if not fund:
        raise LookupError("Fund not found.")

    target_amount = int(fund.get("target_amount") or 0)
    students = await db.student_info.find(build_major_filter(norm)).to_list(length=None)
    by_roll = {extract_roll_number(s): s for s in students if is_active_student(s)}

    items = []
    total_delta = 0
    for r in rolls:
        try:
            r_num = int(str(r).strip())
        except ValueError:
            continue
        student = by_roll.get(r_num)
        if not student:
            continue
        old_paid = extract_paid_amount(get_paid_amount_for_fund(student, fund["fund_id"]))
        delta = compute_payment_delta(old_paid, requested_amount, target_amount)
        total_delta += delta
        items.append({
            "roll": r_num,
            "roll_label": get_short_roll(student),
            "name": student.get("name"),
            "old_paid": old_paid,
            "delta": delta,
            "new_paid": old_paid + delta,
            "skipped": delta <= 0,
        })
    return {
        "fund_id": fund["fund_id"],
        "fund_name": fund.get("fund_name") or fund["fund_id"],
        "target_amount": target_amount,
        "total_delta": total_delta,
        "items": items,
    }


async def commit_ec_pay(
    principal,
    *,
    major: str,
    fund_id: str,
    rolls: list[str],
    requested_amount: int,
) -> dict[str, Any]:
    """Commit payments strictly through existing `record_student_payment` (re-reads DB + CAS)."""
    norm = normalize_major(major)
    db = get_db(major=norm)
    if db is None or not norm:
        raise RuntimeError("Database unavailable.")
    fund = await db.funds.find_one(
        {"$and": [build_fund_major_filter(norm), {"fund_id": re.compile(f"^{re.escape(fund_id)}$", re.IGNORECASE)}]}
    )
    if not fund or fund.get("status", "active") != "active":
        raise LookupError("Active fund not found.")

    target_amount = int(fund.get("target_amount") or 0)
    admin_name = principal.username or principal.first_name or str(principal.telegram_user_id)
    results = []
    for r in rolls:
        ok, msg, info = await record_student_payment(
            roll_query=str(r),
            fund_id=str(fund["fund_id"]),
            amount=int(requested_amount),
            admin_id=principal.telegram_user_id,
            admin_name=admin_name,
            major=norm,
            allow_cross_major=False,
            fund_semester=fund.get("semester"),
            target_amount=target_amount,
        )
        results.append({"roll": str(r), "ok": ok, "message": msg, "info": info})
        if ok and info and info.get("tg_id"):
            try:
                await db.miniapp_notifications.update_one(
                    {"event_key": f"pay:{fund['fund_id']}:{info.get('roll_no')}:{info.get('date')}:{info.get('new_paid')}"},
                    {
                        "$setOnInsert": {
                            "user_id": int(info["tg_id"]),
                            "category": "finance",
                            "title": f"Payment Confirmed · {fund.get('fund_name') or fund['fund_id']}",
                            "desc": f"+{int(info.get('amount') or 0):,} MMK recorded",
                            "unread": True,
                            "created_at": _utc_now(),
                        }
                    },
                    upsert=True,
                )
            except Exception:
                logger.warning("Failed creating payment notification")

    await log_audit(
        db,
        major=norm,
        actor_id=principal.telegram_user_id,
        action="miniapp_batch_payment",
        entity_type="fund",
        entity_id=str(fund["fund_id"]),
        target_name=fund.get("fund_name"),
        details={"count": sum(1 for x in results if x["ok"])},
    )
    return {"results": results}


async def commit_ec_undo(principal, *, major: str, roll_query: str, fund_id: str) -> dict[str, Any]:
    """Reverse latest delta strictly through existing `undo_student_payment`."""
    ok, msg, info = await undo_student_payment(
        roll_query,
        fund_id,
        major=major,
        allow_cross_major=False,
        reversed_by_id=principal.telegram_user_id,
    )
    if not ok:
        raise ValueError(msg)
    db = get_db(major=major)
    if db is not None:
        await log_audit(
            db,
            major=major,
            actor_id=principal.telegram_user_id,
            action="miniapp_payment_undo",
            entity_type="student_payment",
            entity_id=f"{(info or {}).get('roll_no')}:{fund_id}",
            target_name=(info or {}).get("name"),
            details={"reverted_amount": (info or {}).get("revert_amount", 0)},
        )
    return {"ok": True, "info": info}
