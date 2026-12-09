"""Tests for scheduled social posts queue (BIG-47)."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path

import pytest

from bigas.providers.notifications.x import TWEET_MAX_CHARS
from bigas.social_posts.catalog import load_catalog
from bigas.social_posts.schedule import due_posts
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
    seen = {}

    class FakeX:
        def post_thread(self, account, tweets):
            assert account == "bigasmyaiteam"
            seen["status"] = service.get_post(post["post_id"])["status"]
            return ["999"]

        def configured_accounts(self):
            return ["bigasmyaiteam"]

    fake = FakeX()
    service._x = fake
    service.seed_series("ai-team-tips")
    post = service.list_posts(project_key="BIG")[0]
    service._store.patch_post(post["post_id"], {"scheduled_at": "2000-01-01T14:00:00+00:00"})
    result = service.publish_due(project_key="BIG", limit=1)
    assert result["posted"]
    assert seen["status"] == "publishing"
    loaded = service.get_post(post["post_id"])
    assert loaded["status"] == "posted"
    assert loaded["x_tweet_id"] == "999"
    again = service.publish_due(project_key="BIG", limit=1)
    assert again["posted"] == []


def test_summary_counts(service):
    service.seed_series("ai-team-tips")
    summary = service.summary()
    assert summary["configured"] is True
    big = next(p for p in summary["projects"] if p["project_key"] == "BIG")
    assert big["scheduled_count"] == 10


def test_summary_includes_every_project(service):
    service.seed_series("ai-team-tips")
    service._store.put_post(
        {
            "post_id": "aura-1",
            "project_key": "AURA",
            "text": "Aura tip",
            "status": "scheduled",
            "account": "auralearn",
            "scheduled_at": "2026-06-16T14:00:00+00:00",
        }
    )
    keys = {row["project_key"] for row in service.summary()["projects"]}
    assert keys == {"AURA", "BIG"}


def test_catalog_json_valid():
    path = Path(__file__).resolve().parents[1] / "data/social_post_catalogs/ai-team-tips.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert len(payload["posts"]) == 10


def test_vfa_product_updates_catalog():
    catalog = load_catalog("vfa-product-updates")
    assert catalog is not None
    assert catalog["project_key"] == "VFA"
    assert catalog["account"] == "vcfieldassistan"
    posts = catalog.get("posts") or []
    assert len(posts) == 9
    for item in posts:
        text = str(item.get("text") or "")
        assert text
        assert len(text) <= TWEET_MAX_CHARS, item.get("id")


def test_seed_vfa_product_updates(service):
    result = service.seed_series("vfa-product-updates")
    assert result["ok"] is True
    assert result["seeded"] == 9
    posts = service.list_posts(project_key="VFA")
    assert len(posts) == 9
    assert all(p["account"] == "vcfieldassistan" for p in posts)
    assert all(p["status"] == "scheduled" for p in posts)


def test_due_posts_skips_missing_or_invalid_schedule():
    now = datetime(2026, 6, 15, 12, 0, tzinfo=timezone.utc)
    rows = [
        {"status": "scheduled", "scheduled_at": "", "post_id": "blank", "sort_order": 0},
        {"status": "scheduled", "scheduled_at": "not-a-date", "post_id": "bad", "sort_order": 1},
        {
            "status": "scheduled",
            "scheduled_at": "2026-06-16T12:00:00+00:00",
            "post_id": "future",
            "sort_order": 2,
        },
        {
            "status": "scheduled",
            "scheduled_at": "2026-06-15T11:00:00+00:00",
            "post_id": "due",
            "sort_order": 3,
        },
        {
            "status": "paused",
            "scheduled_at": "2026-06-15T10:00:00+00:00",
            "post_id": "paused",
            "sort_order": 4,
        },
    ]
    assert [row["post_id"] for row in due_posts(rows, now=now)] == ["due"]


def test_publish_due_ignores_blank_schedule(service):
    class FakeX:
        def post_thread(self, account, tweets):
            raise AssertionError("blank schedule must not publish")

        def configured_accounts(self):
            return ["bigasmyaiteam"]

    service._x = FakeX()
    service.seed_series("ai-team-tips")
    post = service.list_posts(project_key="BIG")[0]
    service._store.patch_post(post["post_id"], {"scheduled_at": ""})
    out = service.publish_due(dry_run=True, limit=20)
    assert post["post_id"] not in [row["post_id"] for row in out["due"]]
    result = service.publish_due(project_key="BIG", limit=20)
    assert result["posted"] == []
    assert service.get_post(post["post_id"])["status"] == "scheduled"


def test_ensure_catalog_only_seeds_matching_project(service):
    assert service.list_posts(project_key="AURA", ensure_catalog=True) == []
    assert service.list_posts(project_key="BIG") == []
    seeded = service.list_posts(project_key="BIG", ensure_catalog=True)
    assert len(seeded) == 10
    assert service.list_posts(ensure_catalog=True)


def test_claim_post_single_winner(store):
    store.put_post(
        {
            "post_id": "race-1",
            "project_key": "BIG",
            "text": "Only one worker should claim this.",
            "status": "scheduled",
            "account": "bigasmyaiteam",
            "scheduled_at": "2000-01-01T14:00:00+00:00",
        }
    )
    winners = []

    def attempt():
        row = store.claim_post(
            "race-1",
            {"status": "publishing", "updated_at": "2026-01-01T00:00:00+00:00"},
            expect_status="scheduled",
        )
        if row:
            winners.append(row["post_id"])

    threads = [threading.Thread(target=attempt) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert winners == ["race-1"]
    assert store.get_post("race-1")["status"] == "publishing"