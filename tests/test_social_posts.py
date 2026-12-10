"""Tests for scheduled social posts queue (BIG-47)."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from bigas.providers.notifications.x import TWEET_MAX_CHARS
from bigas.social_posts.catalog import load_catalog
from bigas.social_posts.models import SOCIAL_POST_TERMINAL_TTL_DAYS, normalize_post
from bigas.social_posts.schedule import due_posts
from bigas.social_posts.service import SocialPostsError, SocialPostsService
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


def test_load_catalog_rejects_path_traversal():
    probe = Path(__file__).resolve().parents[1] / "data" / "traversal-probe.json"
    probe.write_text('{"project_key": "NOPE", "posts": []}', encoding="utf-8")
    try:
        assert load_catalog("../traversal-probe") is None
        assert load_catalog("..\\traversal-probe") is None
        assert load_catalog("ai-team-tips/../../data/traversal-probe") is None
        assert load_catalog("") is None
    finally:
        probe.unlink(missing_ok=True)
    assert load_catalog("ai-team-tips")["project_key"] == "BIG"


def test_vfa_product_updates_catalog():
    catalog = load_catalog("vfa-product-updates")
    assert catalog is not None
    assert catalog["project_key"] == "VFA"
    assert catalog["account"] == "vcfieldassistan"
    posts = catalog.get("posts") or []
    assert len(posts) == 3
    assert [p.get("id") for p in posts] == ["kq-01", "adt-01", "pos-01"]
    for item in posts:
        text = str(item.get("text") or "")
        assert text
        assert len(text) <= TWEET_MAX_CHARS, item.get("id")


def test_seed_vfa_product_updates(service):
    result = service.seed_series("vfa-product-updates")
    assert result["ok"] is True
    assert result["seeded"] == 3
    posts = service.list_posts(project_key="VFA")
    assert len(posts) == 3
    assert all(p["account"] == "vcfieldassistan" for p in posts)
    assert all(p["status"] == "scheduled" for p in posts)


def test_myl_product_updates_catalog():
    catalog = load_catalog("myl-product-updates")
    assert catalog is not None
    assert catalog["project_key"] == "MYL"
    assert catalog["account"] == "mylifesdeed"
    posts = catalog.get("posts") or []
    assert len(posts) == 3
    assert [p.get("id") for p in posts] == ["life-01", "pdf-01", "kind-01"]
    for item in posts:
        text = str(item.get("text") or "")
        assert text
        assert len(text) <= TWEET_MAX_CHARS, item.get("id")


def test_seed_myl_product_updates(service):
    result = service.seed_series("myl-product-updates")
    assert result["ok"] is True
    assert result["seeded"] == 3
    posts = service.list_posts(project_key="MYL")
    assert len(posts) == 3
    assert all(p["account"] == "mylifesdeed" for p in posts)
    assert all(p["status"] == "scheduled" for p in posts)


def test_pof_product_updates_catalog():
    catalog = load_catalog("pof-product-updates")
    assert catalog is not None
    assert catalog["project_key"] == "POF"
    assert catalog["account"] == "passorfund"
    posts = catalog.get("posts") or []
    assert len(posts) == 3
    assert [p.get("id") for p in posts] == ["case-01", "guest-01", "vfa-01"]
    for item in posts:
        text = str(item.get("text") or "")
        assert text
        assert len(text) <= TWEET_MAX_CHARS, item.get("id")


def test_seed_pof_product_updates(service):
    result = service.seed_series("pof-product-updates")
    assert result["ok"] is True
    assert result["seeded"] == 3
    posts = service.list_posts(project_key="POF")
    assert len(posts) == 3
    assert all(p["account"] == "passorfund" for p in posts)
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


def _social_client(monkeypatch, *, mode="open"):
    monkeypatch.setenv("GA4_PROPERTY_ID", "test-property")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("CHAT_ENABLED", "true")
    monkeypatch.setenv("CHAT_STORAGE_MODE", "memory")
    monkeypatch.setenv("CHAT_AUTH_MODE", "dev")
    monkeypatch.setenv("CHAT_DEV_TOKEN", "test-dev-token")
    from app import create_app
    from bigas.social_posts import store as store_mod
    from bigas.social_posts.store import MemorySocialPostStore

    previous = store_mod._store
    store_mod._store = MemorySocialPostStore()
    app = create_app()
    app.config["TESTING"] = True
    app.config["BIGAS_ACCESS_MODE"] = mode
    app.config["BIGAS_ACCESS_KEYS"] = {"owner-key"}
    app.config["BIGAS_ACCESS_HEADER"] = "X-Bigas-Access-Key"
    return app.test_client(), store_mod, previous


def test_seed_mcp_requires_owner_key_even_when_access_mode_is_open(monkeypatch):
    client, store_mod, previous = _social_client(monkeypatch, mode="open")
    try:
        denied = client.post(
            "/mcp/tools/seed_social_posts",
            json={"series": "vfa-product-updates", "force": True},
        )
        assert denied.status_code == 401
        assert store_mod._store.list_posts() == []

        traversal = client.post(
            "/mcp/tools/seed_social_posts",
            json={"series": "../traversal-probe"},
            headers={"X-Bigas-Access-Key": "owner-key"},
        )
        assert traversal.status_code == 400
        assert "slug" in traversal.get_json()["error"]
        assert store_mod._store.list_posts() == []

        missing = client.post(
            "/mcp/tools/seed_social_posts",
            json={},
            headers={"X-Bigas-Access-Key": "owner-key"},
        )
        assert missing.status_code == 400

        seeded = client.post(
            "/mcp/tools/seed_social_posts",
            json={"series": "vfa-product-updates"},
            headers={"X-Bigas-Access-Key": "owner-key"},
        )
        assert seeded.status_code == 200
        body = seeded.get_json()
        assert body["seeded"] == 3
        assert body["project_key"] == "VFA"
    finally:
        store_mod._store = previous


def test_seed_api_uses_chat_auth_and_rejects_unsafe_series(monkeypatch):
    client, store_mod, previous = _social_client(monkeypatch, mode="restricted")
    try:
        denied = client.post("/api/social-posts/seed", json={"series": "ai-team-tips"})
        assert denied.status_code == 401

        bad = client.post(
            "/api/social-posts/seed",
            json={"series": "../secrets"},
            headers={"Authorization": "Bearer test-dev-token"},
        )
        assert bad.status_code == 400
        assert store_mod._store.list_posts() == []

        seeded = client.post(
            "/api/social-posts/seed",
            json={"series": "ai-team-tips"},
            headers={"Authorization": "Bearer test-dev-token"},
        )
        assert seeded.status_code == 200
        assert seeded.get_json()["seeded"] == 10
        assert seeded.get_json()["project_key"] == "BIG"
    finally:
        store_mod._store = previous


def test_list_and_update_social_posts_mcp(monkeypatch):
    client, store_mod, previous = _social_client(monkeypatch, mode="open")
    headers = {"X-Bigas-Access-Key": "owner-key"}
    try:
        denied = client.post("/mcp/tools/list_social_posts", json={"project_key": "VFA"})
        assert denied.status_code == 401

        seed = client.post(
            "/mcp/tools/seed_social_posts",
            json={"series": "vfa-product-updates"},
            headers=headers,
        )
        assert seed.status_code == 200

        bad_status = client.post(
            "/mcp/tools/list_social_posts",
            json={"project_key": "VFA", "status": "nope"},
            headers=headers,
        )
        assert bad_status.status_code == 400

        listed = client.post(
            "/mcp/tools/list_social_posts",
            json={"project_key": "VFA", "status": "scheduled"},
            headers=headers,
        )
        assert listed.status_code == 200
        body = listed.get_json()
        assert body["ok"] is True
        assert body["count"] == 3
        post_id = body["posts"][0]["post_id"]

        missing_fields = client.post(
            "/mcp/tools/update_social_post",
            json={"post_id": post_id},
            headers=headers,
        )
        assert missing_fields.status_code == 400

        cancelled = client.post(
            "/mcp/tools/update_social_post",
            json={"post_id": post_id, "status": "cancelled"},
            headers=headers,
        )
        assert cancelled.status_code == 200
        assert cancelled.get_json()["post"]["status"] == "cancelled"

        remaining = client.post(
            "/mcp/tools/list_social_posts",
            json={"project_key": "VFA", "status": "scheduled"},
            headers=headers,
        )
        assert remaining.get_json()["count"] == 2

        edited = client.post(
            "/mcp/tools/update_social_post",
            json={
                "post_id": remaining.get_json()["posts"][0]["post_id"],
                "text": "Edited VFA social post for MCP test.",
            },
            headers=headers,
        )
        assert edited.status_code == 200
        assert edited.get_json()["post"]["text"].startswith("Edited VFA")

        missing = client.post(
            "/mcp/tools/update_social_post",
            json={"post_id": "does-not-exist", "text": "Hello"},
            headers=headers,
        )
        assert missing.status_code == 404
        assert "not found" in missing.get_json()["error"].lower()

        def _reject_update(self, post_id, fields):
            raise SocialPostsError("text is too long")

        monkeypatch.setattr(SocialPostsService, "update_post", _reject_update)
        invalid = client.post(
            "/mcp/tools/update_social_post",
            json={"post_id": post_id, "text": "Hello"},
            headers=headers,
        )
        assert invalid.status_code == 400
        assert invalid.get_json()["error"] == "text is too long"

        listed_array = client.post(
            "/mcp/tools/list_social_posts",
            json=[],
            headers=headers,
        )
        assert listed_array.status_code == 200
        assert listed_array.get_json()["ok"] is True

        updated_array = client.post(
            "/mcp/tools/update_social_post",
            json=[],
            headers=headers,
        )
        assert updated_array.status_code == 400
        assert updated_array.get_json()["error"] == "post_id is required"
    finally:
        store_mod._store = previous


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
    assert store.get_post("race-1")["status_changed_at"]


def test_purge_stale_terminal_posts_keeps_scheduled_and_paused(service, store):
    now = datetime.now(timezone.utc)
    old = (now - timedelta(days=SOCIAL_POST_TERMINAL_TTL_DAYS + 1)).isoformat()
    recent = (now - timedelta(days=1)).isoformat()
    store.put_post(
        {
            "post_id": "keep-scheduled",
            "project_key": "BIG",
            "text": "Still queued",
            "status": "scheduled",
            "account": "bigasmyaiteam",
            "scheduled_at": (now + timedelta(days=5)).isoformat(),
            "status_changed_at": old,
        }
    )
    store.put_post(
        {
            "post_id": "keep-paused",
            "project_key": "BIG",
            "text": "On hold",
            "status": "paused",
            "account": "bigasmyaiteam",
            "scheduled_at": (now + timedelta(days=3)).isoformat(),
            "status_changed_at": old,
        }
    )
    store.put_post(
        {
            "post_id": "drop-posted",
            "project_key": "BIG",
            "text": "Already live",
            "status": "posted",
            "account": "bigasmyaiteam",
            "posted_at": old,
            "status_changed_at": old,
        }
    )
    store.put_post(
        {
            "post_id": "keep-recent-failed",
            "project_key": "BIG",
            "text": "Failed yesterday",
            "status": "failed",
            "account": "bigasmyaiteam",
            "status_changed_at": recent,
            "error": "boom",
        }
    )
    store.put_post(
        {
            "post_id": "drop-cancelled",
            "project_key": "BIG",
            "text": "Cancelled long ago",
            "status": "cancelled",
            "account": "bigasmyaiteam",
            "status_changed_at": old,
        }
    )
    purged = service.purge_stale_posts(now=now)
    assert set(purged["deleted"]) == {"drop-posted", "drop-cancelled"}
    ids = {row["post_id"] for row in store.list_posts(project_key="BIG")}
    assert ids == {"keep-scheduled", "keep-paused", "keep-recent-failed"}


def test_publish_due_dry_run_does_not_delete_stale_posts(service, store):
    now = datetime.now(timezone.utc)
    old = (now - timedelta(days=SOCIAL_POST_TERMINAL_TTL_DAYS + 2)).isoformat()
    store.put_post(
        {
            "post_id": "stale-posted",
            "project_key": "BIG",
            "text": "Already live and old",
            "status": "posted",
            "account": "bigasmyaiteam",
            "status_changed_at": old,
            "created_at": old,
            "updated_at": old,
        }
    )
    out = service.publish_due(dry_run=True, limit=1)
    assert out["dry_run"] is True
    assert out["purged"] == 0
    assert store.get_post("stale-posted") is not None


def test_list_and_summary_do_not_delete_stale_posts(service, store):
    now = datetime.now(timezone.utc)
    old = (now - timedelta(days=SOCIAL_POST_TERMINAL_TTL_DAYS + 2)).isoformat()
    store.put_post(
        {
            "post_id": "stale-failed",
            "project_key": "BIG",
            "text": "Failed long ago",
            "status": "failed",
            "account": "bigasmyaiteam",
            "status_changed_at": old,
            "error": "boom",
        }
    )
    listed = service.list_posts(project_key="BIG")
    assert any(row["post_id"] == "stale-failed" for row in listed)
    service.summary()
    assert store.get_post("stale-failed") is not None
    purged = service.purge_stale_posts(now=now)
    assert purged["deleted"] == ["stale-failed"]
    assert store.get_post("stale-failed") is None


def test_missing_updated_at_keeps_created_at_as_status_anchor(service, store):
    now = datetime.now(timezone.utc)
    old = (now - timedelta(days=SOCIAL_POST_TERMINAL_TTL_DAYS + 3)).isoformat()
    raw = {
        "post_id": "legacy-posted",
        "project_key": "BIG",
        "text": "No updated_at on the raw row",
        "status": "posted",
        "account": "bigasmyaiteam",
        "created_at": old,
    }
    normalized = normalize_post(raw)
    assert normalized["updated_at"] == old
    assert normalized["status_changed_at"] == old
    store.put_post(raw)
    purged = service.purge_stale_posts(now=now)
    assert purged["deleted"] == ["legacy-posted"]


def test_status_change_stamps_status_changed_at(service, store):
    store.put_post(
        {
            "post_id": "stamp-1",
            "project_key": "BIG",
            "text": "Pause me",
            "status": "scheduled",
            "account": "bigasmyaiteam",
            "scheduled_at": "2026-06-20T14:00:00+00:00",
            "status_changed_at": "2026-01-01T00:00:00+00:00",
        }
    )
    updated = service.update_post("stamp-1", {"status": "paused"})
    assert updated["status"] == "paused"
    assert updated["status_changed_at"] > "2026-01-01T00:00:00+00:00"
    same = service.update_post("stamp-1", {"text": "Pause me still"})
    assert same["status_changed_at"] == updated["status_changed_at"]