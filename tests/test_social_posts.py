"""Tests for scheduled social posts queue (BIG-47)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bigas.providers.notifications.x import TWEET_MAX_CHARS
from bigas.social_posts.catalog import load_catalog
from bigas.social_posts.service import SocialPostsService
from bigas.social_posts.store import MemorySocialPostStore


@pytest.fixture
def store():
    return MemorySocialPostStore()


@pytest.fixture
def service(store):
    return SocialPostsService(store=store)


def test_catalog_posts_under_x_limit():
    catalog = load_catalog("ai-team-tips")
    assert catalog is not None
    for item in catalog.get("posts") or []:
        text = str(item.get("text") or "")
        assert len(text) <= TWEET_MAX_CHARS, item.get("id")


def test_seed_series_creates_scheduled_posts(service):
    result = service.seed_series("ai-team-tips")
    assert result["ok"] is True
    assert result["seeded"] == 10
    posts = service.list_posts(project_key="BIG")
    assert len(posts) == 10
    assert all(p["status"] == "scheduled" for p in posts)
    assert all(p["scheduled_at"] for p in posts)
    again = service.seed_series("ai-team-tips")
    assert again.get("skipped") is True
    assert again["seeded"] == 0


def test_update_post_text(service):
    service.seed_series("ai-team-tips")
    post = service.list_posts(project_key="BIG")[0]
    updated = service.update_post(post["post_id"], {"text": "Hello from tests #BuildInPublic"})
    assert updated["text"].startswith("Hello from tests")
    assert updated["char_count"] == len(updated["text"])


def test_publish_due_dry_run(service):
    service.seed_series("ai-team-tips")
    post = service.list_posts(project_key="BIG")[0]
    service._store.patch_post(post["post_id"], {"scheduled_at": "2000-01-01T14:00:00+00:00"})
    out = service.publish_due(dry_run=True, limit=2)
    assert out["dry_run"] is True
    assert len(out["due"]) >= 1


def test_publish_due_posts_via_fake_x(service):
    class FakeX:
        def post_thread(self, account, tweets):
            assert account == "bigasmyaiteam"
            return ["999"]

        def configured_accounts(self):
            return ["bigasmyaiteam"]

    service._x = FakeX()
    service.seed_series("ai-team-tips")
    post = service.list_posts(project_key="BIG")[0]
    service._store.patch_post(post["post_id"], {"scheduled_at": "2000-01-01T14:00:00+00:00"})
    result = service.publish_due(project_key="BIG", limit=1)
    assert result["posted"]
    loaded = service.get_post(post["post_id"])
    assert loaded["status"] == "posted"
    assert loaded["x_tweet_id"] == "999"


def test_summary_counts(service):
    service.seed_series("ai-team-tips")
    summary = service.summary()
    assert summary["configured"] is True
    big = next(p for p in summary["projects"] if p["project_key"] == "BIG")
    assert big["scheduled_count"] == 10


def test_catalog_json_valid():
    path = Path(__file__).resolve().parents[1] / "data/social_post_catalogs/ai-team-tips.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert len(payload["posts"]) == 10