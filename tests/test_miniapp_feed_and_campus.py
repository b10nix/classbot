# tests/test_miniapp_feed_and_campus.py

import asyncio
from datetime import datetime

from api.auth import MiniAppPrincipal
from services.miniapp_service import list_historical_feed, toggle_feed_reaction


class _FakeCursor:
    def __init__(self, docs):
        self._docs = list(docs)

    def sort(self, *args, **kwargs):
        return self

    async def to_list(self, length=None):
        return self._docs if length is None else self._docs[:length]


class _FakeCol:
    def __init__(self, docs=None):
        self.docs = list(docs or [])

    def __bool__(self):
        raise NotImplementedError("Collection truthiness forbidden")

    async def count_documents(self, filt):
        if not filt:
            return len(self.docs)
        if "$or" in filt or "msg" in filt:
            return sum(
                1 for d in self.docs
                if any(str(d.get(k) or "").strip() for k in ("msg", "text", "caption", "content"))
            )
        return len(self.docs)

    def find(self, filt=None, *args, **kwargs):
        res = list(self.docs)
        if filt and ("$or" in filt or "msg" in filt):
            res = [
                d for d in res
                if any(str(d.get(k) or "").strip() for k in ("msg", "text", "caption", "content"))
            ]
        elif filt and "post_id" in filt and isinstance(filt["post_id"], dict):
            ids = set(filt["post_id"].get("$in", []))
            res = [d for d in res if str(d.get("post_id")) in ids]
        return _FakeCursor(res)

    async def find_one(self, filt):
        for d in self.docs:
            if all(d.get(k) == v for k, v in filt.items()):
                return d
        return None

    async def insert_one(self, doc):
        self.docs.append(dict(doc))

    async def update_one(self, filt, update):
        doc = await self.find_one(filt)
        if doc is None:
            return type("R", (), {"modified_count": 0})()
        for path, delta in update.get("$inc", {}).items():
            if "." in path:
                root, leaf = path.split(".", 1)
                doc.setdefault(root, {})
                doc[root][leaf] = int(doc[root].get(leaf, 0)) + int(delta)
        for k, v in update.get("$set", {}).items():
            doc[k] = v
        return type("R", (), {"modified_count": 1})()

    async def delete_one(self, filt):
        for i, d in enumerate(self.docs):
            if all(d.get(k) == v for k, v in filt.items()):
                self.docs.pop(i)
                return type("R", (), {"deleted_count": 1})()
        return type("R", (), {"deleted_count": 0})()


class _FakeFeedDB:
    def __init__(self, posts):
        self.published_posts = _FakeCol(posts)
        self.reaction_votes = _FakeCol()
        self.post_comments = _FakeCol()

    def __bool__(self):
        raise NotImplementedError("Database truthiness forbidden")


def test_historical_feed_hides_anonymous_sender_and_reports_retention():
    async def _run():
        posts = [
            {
                "post_id": "legacy1",
                "signature": "🦊",
                "targets": [],
            },
            {
                "post_id": "anon1",
                "type": "confess_anon",
                "signature": "Anonymous",
                "sender_id": 999888,
                "sender_username": "secret_user",
                "msg": "Confession text",
                "reaction_counts": {"love": 2, "fire": 1, "skull": 0},
                "reaction_bonus": {"love": 1, "fire": 0, "skull": 0},
                "created_at": datetime(2026, 12, 20, 10, 0),
            },
            # Duplicate post_id must be deduped
            {
                "post_id": "anon1",
                "type": "confess_anon",
                "msg": "Duplicate copy",
            },
        ]
        db = _FakeFeedDB(posts)
        res = await list_historical_feed(db, viewer_id=123, filter_mode="all", skip=0, limit=10)
        assert res["retention"]["total_records"] == 3
        assert res["retention"]["displayable_records"] == 2
        assert len(res["posts"]) == 1
        item = res["posts"][0]
        assert item["author"] == "Anonymous"
        assert "sender_id" not in item
        assert "secret_user" not in str(item)
        assert item["reactions"]["love"] == 3

    asyncio.run(_run())


def test_reaction_toggle_single_vote_per_user():
    async def _run():
        db = _FakeFeedDB([
            {
                "post_id": "p1",
                "type": "post",
                "msg": "Hello",
                "reaction_counts": {"love": 0, "fire": 0, "skull": 0},
                "reaction_bonus": {"love": 0, "fire": 0, "skull": 0},
            }
        ])
        principal = MiniAppPrincipal(telegram_user_id=777, first_name="Tester")

        r1 = await toggle_feed_reaction(db, post_id="p1", principal=principal, kind="love")
        assert r1["my_reaction"] == "love"
        assert r1["reactions"]["love"] == 1

        # Switch to fire -> love decrements, fire increments
        r2 = await toggle_feed_reaction(db, post_id="p1", principal=principal, kind="fire")
        assert r2["my_reaction"] == "fire"
        assert r2["reactions"]["love"] == 0
        assert r2["reactions"]["fire"] == 1

        # Toggle off fire
        r3 = await toggle_feed_reaction(db, post_id="p1", principal=principal, kind="fire")
        assert r3["my_reaction"] is None
        assert r3["reactions"]["fire"] == 0

    asyncio.run(_run())
