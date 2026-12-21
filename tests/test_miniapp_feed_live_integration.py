# tests/test_miniapp_feed_live_integration.py

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from api.auth import MiniAppPrincipal
from services.miniapp_service import (
    _extract_post_body,
    add_post_comment,
    check_action_rate_limit,
    list_historical_feed,
    list_post_comments,
    submit_feed_post,
    toggle_feed_reaction,
)


def _match_query(doc: dict, filt: dict) -> bool:
    if not filt:
        return True
    for k, v in filt.items():
        if k == "$and":
            if not all(_match_query(doc, c) for c in v):
                return False
        elif k == "$or":
            if not any(_match_query(doc, c) for c in v):
                return False
        elif isinstance(v, dict):
            val = doc.get(k)
            for op, target in v.items():
                if op == "$exists" and ((k in doc) != bool(target)):
                    return False
                elif op == "$ne" and val == target:
                    return False
                elif op == "$in" and val not in target:
                    return False
                elif op == "$lt" and not (val is not None and val < target):
                    return False
                elif op == "$gte" and not (val is not None and val >= target):
                    return False
        else:
            if doc.get(k) != v:
                return False
    return True


class _Cursor:
    def __init__(self, docs):
        self._docs = list(docs)

    def sort(self, spec, direction=None):
        if isinstance(spec, str):
            spec = [(spec, direction or 1)]
        for field, order in reversed(spec):
            rev = order == -1
            self._docs.sort(
                key=lambda d: (d.get(field) is not None, str(d.get(field) or "")),
                reverse=rev,
            )
        return self

    async def to_list(self, length=None):
        return self._docs if length is None else self._docs[:length]


class _Col:
    def __init__(self, docs=None):
        self.docs = [dict(d) for d in (docs or [])]
        self._seq = 1

    def __bool__(self):
        raise NotImplementedError("Collection truthiness forbidden")

    async def count_documents(self, filt):
        return sum(1 for d in self.docs if _match_query(d, filt))

    def find(self, filt=None, *args, **kwargs):
        return _Cursor([d for d in self.docs if _match_query(d, filt or {})])

    async def find_one(self, filt):
        for d in self.docs:
            if _match_query(d, filt):
                return d
        return None

    async def insert_one(self, doc):
        row = dict(doc)
        if "_id" not in row:
            row["_id"] = f"id_{self._seq}"
            self._seq += 1
        self.docs.append(row)
        return type("InsertRes", (), {"inserted_id": row["_id"]})()

    async def update_one(self, filt, update, upsert=False):
        doc = await self.find_one(filt)
        if doc is None:
            if not upsert:
                return type("UpdRes", (), {"modified_count": 0})()
            doc = {k: v for k, v in filt.items() if not isinstance(v, dict)}
            doc.update(update.get("$setOnInsert", {}))
            doc.update(update.get("$set", {}))
            self.docs.append(doc)
            return type("UpdRes", (), {"modified_count": 1})()
        for path, delta in update.get("$inc", {}).items():
            if "." in path:
                root, leaf = path.split(".", 1)
                doc.setdefault(root, {})
                doc[root][leaf] = int(doc[root].get(leaf, 0)) + int(delta)
            else:
                doc[path] = int(doc.get(path, 0)) + int(delta)
        for k, v in update.get("$set", {}).items():
            doc[k] = v
        return type("UpdRes", (), {"modified_count": 1})()

    async def delete_one(self, filt):
        for i, d in enumerate(self.docs):
            if _match_query(d, filt):
                self.docs.pop(i)
                return type("DelRes", (), {"deleted_count": 1})()
        return type("DelRes", (), {"deleted_count": 0})()

    async def create_index(self, *args, **kwargs):
        return "idx"


class _FakeDB:
    def __init__(self, posts=None, students=None, votes=None, comments=None, pending=None):
        self.published_posts = _Col(posts)
        self.student_info = _Col(students)
        self.reaction_votes = _Col(votes)
        self.post_comments = _Col(comments)
        self.pending_posts = _Col(pending)
        self.miniapp_notifications = _Col()
        self.group_routes = _Col()
        self.user_settings = _Col()

    def __bool__(self):
        raise NotImplementedError("Database truthiness forbidden")


def test_legacy_content_extraction_and_unreadable_exclusion():
    assert _extract_post_body({"msg": "Hello"}) == "Hello"
    assert _extract_post_body({"text": "Legacy text"}) == "Legacy text"
    assert _extract_post_body({"caption": "Photo caption"}) == "Photo caption"
    assert _extract_post_body({"content": "Alt content"}) == "Alt content"
    assert _extract_post_body({"post_id": "x", "signature": "🦊", "targets": []}) is None
    assert _extract_post_body({"msg": "   "}) is None


def test_historical_feed_pagination_privacy_and_filters():
    async def _run():
        base = datetime(2026, 12, 20, 10, 0)
        posts = [
            # Unreadable legacy doc (must be excluded and counted)
            {"post_id": "leg_empty", "signature": "🦊", "targets": []},
            # Named bot post with HTML-escaped signature & sender in CEIT
            {
                "post_id": "p_03",
                "type": "post",
                "msg": "Third post",
                "signature": "Ben &amp; Co",
                "sender_id": 1001,
                "sender_username": "ceit_student",
                "created_at": base + timedelta(hours=3),
                "reaction_counts": {"love": 2, "fire": 1, "skull": 0},
                "reaction_bonus": {"love": 1, "fire": 0, "skull": 0},
            },
            # Legacy caption post
            {
                "post_id": "p_02",
                "type": "confess_custom",
                "caption": "Named confession caption",
                "name": "Night Owl",
                "sender_id": 1002,
                "created_at": base + timedelta(hours=2),
                "reaction_counts": {"love": 0, "fire": 4, "skull": 0},
            },
            # Anonymous confession (must NEVER leak sender_id or match major via sender_id)
            {
                "post_id": "p_01",
                "type": "confess_anon",
                "msg": "Secret confession",
                "signature": "LeakedName",
                "sender_id": 1001,
                "sender_username": "super_secret",
                "created_at": base + timedelta(hours=1),
                "reaction_counts": {"love": 5, "fire": 0, "skull": 2},
            },
        ]
        students = [{"major": "ceit", "tg_id": 1001, "roll_no": "Sem-III-CEIT-01"}]
        pending = [{"post_id": "pend_1", "type": "confess_anon", "msg": "Should NEVER show"}]
        db = _FakeDB(posts=posts, students=students, pending=pending)

        # Page 1 (limit=2)
        page1 = await list_historical_feed(db, viewer_id=999, filter_mode="all", limit=2)
        assert page1["retention"]["total_records"] == 4
        assert page1["retention"]["displayable_records"] == 3
        assert page1["retention"]["legacy_without_text"] == 1
        assert [p["id"] for p in page1["posts"]] == ["p_03", "p_02"]
        assert page1["posts"][0]["author"] == "Ben & Co"
        assert page1["posts"][0]["reactions"]["love"] == 3
        assert page1["has_more"] is True
        assert page1["next_cursor"] is not None
        assert "pend_1" not in str(page1)

        # Page 2 using stable cursor
        page2 = await list_historical_feed(db, viewer_id=999, filter_mode="all", cursor=page1["next_cursor"], limit=2)
        assert [p["id"] for p in page2["posts"]] == ["p_01"]
        assert page2["posts"][0]["author"] == "Anonymous"
        assert "super_secret" not in str(page2)
        assert "1001" not in str(page2)
        assert page2["has_more"] is False

        # Confessions filter works without major verification
        conf = await list_historical_feed(db, viewer_id=999, filter_mode="confessions", user_verified=False)
        assert {p["id"] for p in conf["posts"]} == {"p_02", "p_01"}

        # My Major rejects unverified user
        try:
            await list_historical_feed(db, viewer_id=999, filter_mode="major", user_major="ceit", user_verified=False)
            raise AssertionError("Expected PermissionError for unverified My Major request")
        except PermissionError:
            pass

        # My Major for verified CEIT includes p_03 (non-anon CEIT sender) and does NOT leak anon p_01!
        maj = await list_historical_feed(db, viewer_id=999, filter_mode="major", user_major="ceit", user_verified=True)
        assert [p["id"] for p in maj["posts"]] == ["p_03"]

    asyncio.run(_run())


def test_nested_comments_notifications_and_rate_limit():
    async def _run():
        db = _FakeDB(posts=[{"post_id": "p_1", "type": "post", "msg": "Post body", "sender_id": 200}])
        replier = MiniAppPrincipal(telegram_user_id=300, first_name="ReplyUser")

        with patch("services.miniapp_service.get_user_identity", AsyncMock(return_value="🦊")):
            c1 = await add_post_comment(db, post_id="p_1", principal=replier, text="Root reply")
            c2 = await add_post_comment(
                db, post_id="p_1", principal=replier, text="Nested reply", parent_comment_id=c1["id"]
            )
        assert c1["author"] == "🦊"
        assert c2["parent_comment_id"] == c1["id"]

        listed = await list_post_comments(db, post_id="p_1")
        assert len(listed) == 2
        assert "author_id" not in str(listed)

        # Reply notification created for post author (200)
        assert len(db.miniapp_notifications.docs) == 1
        assert db.miniapp_notifications.docs[0]["user_id"] == 200

        # Rate limit triggers cleanly after max_calls
        assert check_action_rate_limit(888111, "test_rx", max_calls=2, window_seconds=60) == 0
        assert check_action_rate_limit(888111, "test_rx", max_calls=2, window_seconds=60) == 0
        assert check_action_rate_limit(888111, "test_rx", max_calls=2, window_seconds=60) > 0

    asyncio.run(_run())


def test_new_confession_enters_pending_queue_and_rejects_bad_media():
    async def _run():
        db = _FakeDB()
        user = MiniAppPrincipal(telegram_user_id=501, first_name="Ben")
        with (
            patch("services.miniapp_service.check_daily_limit", AsyncMock(return_value=(True, 5))),
            patch("services.miniapp_service.check_user_cooldown", AsyncMock(return_value=0)),
            patch("services.miniapp_service.update_user_cooldown", AsyncMock()),
            patch("services.miniapp_service.increment_daily_limit", AsyncMock()),
            patch("services.miniapp_service.find_student_record_by_user_id", AsyncMock(return_value=(None, None))),
            patch("services.miniapp_service.get_user_identity", AsyncMock(return_value="🐼")),
        ):
            res = await submit_feed_post(db, user, post_type="confess_anon", body="Anonymous note")
            assert res["status"] == "pending"
            assert len(db.pending_posts.docs) == 1
            assert len(db.published_posts.docs) == 0

            # Normal post uses custom emoji identity
            pub = await submit_feed_post(db, user, post_type="post", body="Normal post")
            assert pub["status"] == "published"
            assert pub["post"]["author"] == "🐼"

            # Reject insecure non-HTTPS media URL
            try:
                await submit_feed_post(db, user, post_type="post", body="Bad img", media_url="http://evil.example/a.png")
                raise AssertionError("Expected ValueError for non-HTTPS media_url")
            except ValueError:
                pass

    asyncio.run(_run())
