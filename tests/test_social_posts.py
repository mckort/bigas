"""Tests for scheduled social posts queue (BIG-47)."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

import pytest

from bigas.providers.notifications.x import TWEET_MAX_CHARS
from bigas.social_posts.catalog import load_catalog
from bigas.social_posts.models import (
    SOCIAL_POST_TERMINAL_TTL_DAYS,
    merge_schedule_update,
    normalize_post,
    normalize_schedule,
    normalize_source_urls,
)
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
        def post_thread(self, account, tweets, *, media_ids=None):
            assert account == "bigasmyaiteam"
            assert media_ids is None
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


def test_add_and_publish_with_images(service, monkeypatch):
    from bigas.social_posts.service import SocialPostsError
    from bigas.tickets.attachments import InMemoryAttachmentBlobStore

    blobs = InMemoryAttachmentBlobStore()
    monkeypatch.setattr(
        "bigas.social_posts.images.get_attachment_blob_store",
        lambda: blobs,
    )

    uploaded = []

    class FakeX:
        def upload_media(self, account, data, *, filename, content_type="", alt_text=""):
            assert account == "bigasmyaiteam"
            assert data.startswith(b"\x89PNG")
            mid = f"media-{len(uploaded) + 1}"
            uploaded.append({"filename": filename, "media_id": mid, "alt_text": alt_text})
            return mid

        def post_thread(self, account, tweets, *, media_ids=None):
            assert media_ids == ["media-1"]
            return ["42"]

        def configured_accounts(self):
            return ["bigasmyaiteam"]

    service._x = FakeX()
    service.seed_series("ai-team-tips")
    post = service.list_posts(project_key="BIG")[0]
    # Minimal PNG header is enough for our upload path (no image decode).
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    image = service.add_image(
        post["post_id"],
        filename="shot.png",
        content_type="image/png",
        data=png,
    )
    assert image["id"]
    loaded = service.get_post(post["post_id"])
    assert len(loaded["images"]) == 1
    record, data = service.get_image_bytes(post["post_id"], image["id"])
    assert record["filename"] == "shot.png"
    assert data == png

    service.delete_image(post["post_id"], image["id"])
    assert service.get_post(post["post_id"])["images"] == []
    image = service.add_image(
        post["post_id"],
        filename="shot.png",
        content_type="image/png",
        data=png,
    )

    service._store.patch_post(post["post_id"], {"scheduled_at": "2000-01-01T14:00:00+00:00"})
    result = service.publish_due(project_key="BIG", limit=1)
    assert result["posted"]
    assert uploaded[0]["filename"] == "shot.png"

    with pytest.raises(SocialPostsError, match="posted"):
        service.delete_image(post["post_id"], image["id"])
    assert len(service.get_post(post["post_id"])["images"]) == 1


def test_add_image_rejects_fifth(service, monkeypatch):
    from bigas.social_posts.service import SocialPostsError
    from bigas.tickets.attachments import InMemoryAttachmentBlobStore

    blobs = InMemoryAttachmentBlobStore()
    monkeypatch.setattr(
        "bigas.social_posts.images.get_attachment_blob_store",
        lambda: blobs,
    )
    service.seed_series("ai-team-tips")
    post = service.list_posts(project_key="BIG")[0]
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8
    for i in range(4):
        service.add_image(
            post["post_id"],
            filename=f"shot-{i}.png",
            content_type="image/png",
            data=png,
        )
    with pytest.raises(SocialPostsError) as exc:
        service.add_image(
            post["post_id"],
            filename="shot-5.png",
            content_type="image/png",
            data=png,
        )
    assert "At most 4" in str(exc.value)


def _png_bytes() -> bytes:
    return b"\x89PNG\r\n\x1a\n" + b"\x00" * 8


def _use_memory_blobs(monkeypatch):
    from bigas.tickets.attachments import InMemoryAttachmentBlobStore

    blobs = InMemoryAttachmentBlobStore()
    monkeypatch.setattr(
        "bigas.social_posts.images.get_attachment_blob_store",
        lambda: blobs,
    )
    return blobs


def test_add_image_rejects_webp(service, monkeypatch):
    from bigas.social_posts.service import SocialPostsError

    _use_memory_blobs(monkeypatch)
    service.seed_series("ai-team-tips")
    post = service.list_posts(project_key="BIG")[0]
    with pytest.raises(SocialPostsError, match="WebP"):
        service.add_image(
            post["post_id"],
            filename="shot.webp",
            content_type="image/webp",
            data=b"RIFF" + b"\x00" * 16,
        )
    with pytest.raises(SocialPostsError, match="WebP"):
        service.add_image(
            post["post_id"],
            filename="shot.webp",
            content_type="image/png",
            data=_png_bytes(),
        )
    assert service.get_post(post["post_id"])["images"] == []


def test_add_image_gif_must_be_alone(service, monkeypatch):
    from bigas.social_posts.service import SocialPostsError

    _use_memory_blobs(monkeypatch)
    service.seed_series("ai-team-tips")
    post = service.list_posts(project_key="BIG")[0]
    gif = b"GIF89a" + b"\x00" * 16
    service.add_image(
        post["post_id"],
        filename="loop.gif",
        content_type="image/gif",
        data=gif,
    )
    with pytest.raises(SocialPostsError, match="only image"):
        service.add_image(
            post["post_id"],
            filename="second.gif",
            content_type="image/gif",
            data=gif,
        )
    with pytest.raises(SocialPostsError, match="cannot be combined"):
        service.add_image(
            post["post_id"],
            filename="shot.png",
            content_type="image/png",
            data=_png_bytes(),
        )
    assert len(service.get_post(post["post_id"])["images"]) == 1

    other = service.list_posts(project_key="BIG")[1]
    service.add_image(
        other["post_id"],
        filename="shot.png",
        content_type="image/png",
        data=_png_bytes(),
    )
    with pytest.raises(SocialPostsError, match="only image"):
        service.add_image(
            other["post_id"],
            filename="loop.gif",
            content_type="image/gif",
            data=gif,
        )


def test_add_image_stores_alt_text_and_publish_passes_it(service, monkeypatch):
    blobs = _use_memory_blobs(monkeypatch)
    uploaded = []

    class FakeX:
        def upload_media(self, account, data, *, filename, content_type="", alt_text=""):
            uploaded.append({"filename": filename, "alt_text": alt_text, "content_type": content_type})
            return "media-alt"

        def post_thread(self, account, tweets, *, media_ids=None):
            assert media_ids == ["media-alt"]
            return ["7"]

        def configured_accounts(self):
            return ["bigasmyaiteam"]

    service._x = FakeX()
    service.seed_series("ai-team-tips")
    post = service.list_posts(project_key="BIG")[0]
    image = service.add_image(
        post["post_id"],
        filename="chart.png",
        content_type="image/png",
        data=_png_bytes(),
        alt_text="  Weekly   chart  " + ("x" * 1200),
    )
    assert image["alt_text"].startswith("Weekly chart ")
    assert len(image["alt_text"]) == 1000
    assert blobs.get(image["storage_path"]) == _png_bytes()
    service._store.patch_post(post["post_id"], {"scheduled_at": "2000-01-01T14:00:00+00:00"})
    result = service.publish_due(project_key="BIG", limit=1)
    assert result["posted"]
    assert uploaded[0]["alt_text"] == image["alt_text"]
    assert uploaded[0]["content_type"] == "image/png"


def test_image_changes_rejected_when_posted_or_publishing(service, monkeypatch):
    from bigas.social_posts.service import SocialPostsError

    _use_memory_blobs(monkeypatch)
    service.seed_series("ai-team-tips")
    post = service.list_posts(project_key="BIG")[0]
    image = service.add_image(
        post["post_id"],
        filename="shot.png",
        content_type="image/png",
        data=_png_bytes(),
    )
    service._store.patch_post(post["post_id"], {"status": "publishing"})
    with pytest.raises(SocialPostsError, match="publishing"):
        service.add_image(
            post["post_id"],
            filename="other.png",
            content_type="image/png",
            data=_png_bytes(),
        )
    with pytest.raises(SocialPostsError, match="publishing"):
        service.delete_image(post["post_id"], image["id"])
    service._store.patch_post(post["post_id"], {"status": "posted"})
    with pytest.raises(SocialPostsError, match="posted"):
        service.delete_image(post["post_id"], image["id"])
    assert len(service.get_post(post["post_id"])["images"]) == 1


def test_add_image_deletes_blob_when_patch_fails(service, monkeypatch):
    blobs = _use_memory_blobs(monkeypatch)
    service.seed_series("ai-team-tips")
    post = service.list_posts(project_key="BIG")[0]

    def boom(_post_id, _fields):
        raise RuntimeError("db down")

    monkeypatch.setattr(service._store, "patch_post", boom)
    with pytest.raises(RuntimeError, match="db down"):
        service.add_image(
            post["post_id"],
            filename="shot.png",
            content_type="image/png",
            data=_png_bytes(),
        )
    assert blobs._data == {}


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


def test_image_endpoint_rejects_webp_and_locked_posts(monkeypatch):
    blobs = _use_memory_blobs(monkeypatch)
    client, store_mod, previous = _social_client(monkeypatch)
    headers = {"Authorization": "Bearer test-dev-token"}
    try:
        seeded = client.post(
            "/api/social-posts/seed",
            json={"series": "ai-team-tips"},
            headers=headers,
        )
        assert seeded.status_code == 200
        post_id = store_mod._store.list_posts(project_key="BIG")[0]["post_id"]
        webp = client.post(
            f"/api/social-posts/{post_id}/images",
            data={"file": (BytesIO(b"RIFF" + b"\x00" * 8), "shot.webp")},
            headers=headers,
        )
        assert webp.status_code == 400
        assert "WebP" in webp.get_json()["error"]

        png = client.post(
            f"/api/social-posts/{post_id}/images",
            data={
                "file": (BytesIO(_png_bytes()), "chart.png"),
                "alt_text": "  Weekly chart  ",
            },
            headers=headers,
        )
        assert png.status_code == 201
        image = png.get_json()["image"]
        assert image["alt_text"] == "Weekly chart"
        assert blobs.get(image["storage_path"]) == _png_bytes()

        store_mod._store.patch_post(post_id, {"status": "posted"})
        removed = client.delete(
            f"/api/social-posts/{post_id}/images/{image['id']}",
            headers=headers,
        )
        assert removed.status_code == 400
        assert "posted" in removed.get_json()["error"]
        assert len(store_mod._store.get_post(post_id)["images"]) == 1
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


def test_create_post_rejects_long_text(service):
    with pytest.raises(SocialPostsError, match="280"):
        service.create_post(
            project_key="MYL",
            text="x" * (TWEET_MAX_CHARS + 1),
            scheduled_at="2030-01-01T12:00:00+00:00",
        )


@pytest.mark.parametrize("scheduled_at", ["tomorrow", "not-a-date", "2026-13-40"])
def test_create_post_rejects_non_iso_scheduled_at(service, scheduled_at):
    with pytest.raises(SocialPostsError, match="ISO-8601"):
        service.create_post(
            project_key="BIG",
            text="Will not queue.",
            scheduled_at=scheduled_at,
        )


def test_create_post_accepts_zulu_scheduled_at(service):
    row = service.create_post(
        project_key="BIG",
        text="Zulu timestamp is fine.",
        scheduled_at="2030-01-01T12:00:00Z",
    )
    assert row["scheduled_at"] == "2030-01-01T12:00:00Z"


def test_create_post_ids_unique_within_same_second(service, monkeypatch):
    fixed = datetime(2030, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed

    monkeypatch.setattr("bigas.social_posts.service.datetime", FrozenDateTime)
    first = service.create_post(
        project_key="BIG",
        text="First post in the same second.",
        scheduled_at="2030-01-02T12:00:00+00:00",
    )
    second = service.create_post(
        project_key="BIG",
        text="Second post in the same second.",
        scheduled_at="2030-01-02T12:00:00+00:00",
    )
    assert first["post_id"] != second["post_id"]
    assert service.get_post(first["post_id"])["text"].startswith("First")
    assert service.get_post(second["post_id"])["text"].startswith("Second")


def test_update_post_for_outside_agent_rejects_non_iso_scheduled_at(service):
    row = service.create_post(
        project_key="BIG",
        text="Editable queue row.",
        scheduled_at="2030-01-01T12:00:00+00:00",
    )
    with pytest.raises(SocialPostsError, match="ISO-8601"):
        service.update_post_for_outside_agent(row["post_id"], {"scheduled_at": "tomorrow"})
    with pytest.raises(SocialPostsError, match="non-empty ISO"):
        service.update_post_for_outside_agent(row["post_id"], {"scheduled_at": "  "})
    updated = service.update_post_for_outside_agent(
        row["post_id"], {"scheduled_at": "2031-02-03T04:05:06+00:00"}
    )
    assert updated["scheduled_at"] == "2031-02-03T04:05:06+00:00"


def test_update_post_for_outside_agent_strips_text(service):
    row = service.create_post(
        project_key="BIG",
        text="Editable queue row.",
        scheduled_at="2030-01-01T12:00:00+00:00",
    )
    updated = service.update_post_for_outside_agent(
        row["post_id"],
        {"text": "  Trimmed copy  "},
    )
    assert updated["text"] == "Trimmed copy"
    assert updated["char_count"] == len("Trimmed copy")


def test_update_post_for_outside_agent_rejects_non_x_channel(service):
    row = service.create_post(
        project_key="MYL",
        text="Queued on X, then retargeted.",
        scheduled_at="2030-01-01T12:00:00+00:00",
    )
    service._store._posts[row["post_id"]]["channel"] = "linkedin"
    with pytest.raises(SocialPostsError, match="only edit x"):
        service.update_post_for_outside_agent(row["post_id"], {"text": "Hijacked copy"})
    with pytest.raises(SocialPostsError, match="only edit x"):
        service.update_post_for_outside_agent(row["post_id"], {"status": "cancelled"})
    kept = service.get_post(row["post_id"])
    assert kept["channel"] == "linkedin"
    assert kept["text"].startswith("Queued on X")
    assert kept["status"] == "scheduled"


def test_update_post_for_outside_agent_uses_stored_channel(service, monkeypatch):
    """Firestore get_post rewrites unknown channels to x; the raw field still blocks edits."""
    row = service.create_post(
        project_key="MYL",
        text="Looks like X after normalize.",
        scheduled_at="2030-01-01T12:00:00+00:00",
    )
    monkeypatch.setattr(service._store, "stored_channel", lambda post_id: "linkedin")
    with pytest.raises(SocialPostsError, match="only edit x"):
        service.update_post_for_outside_agent(row["post_id"], {"status": "cancelled"})
    assert service.get_post(row["post_id"])["status"] == "scheduled"


def test_update_post_for_outside_agent_blocks_posted(service):
    service.create_post(
        project_key="MYL",
        text="Hello MYL",
        scheduled_at="2030-01-01T12:00:00+00:00",
    )
    post_id = service.list_posts(project_key="MYL")[0]["post_id"]
    service.update_post(post_id, {"status": "posted"})
    with pytest.raises(SocialPostsError, match="editable"):
        service.update_post_for_outside_agent(post_id, {"text": "Nope"})


_OUTSIDE_SOCIAL_AGENT = {
    "id": "grok-growth",
    "name": "Grok Growth",
    "kind": "agent",
    "level": "propose",
    "projects": {"MYL": "propose", "VFA": "off"},
}


def _post_bound_agent(client, path, payload, agent, *, headers=None):
    from bigas.tickets.claims import bound_gateway_agent

    hdrs = dict(headers or {})
    hdrs.setdefault("X-Bigas-Access-Key", "owner-key")
    with bound_gateway_agent(agent):
        return client.post(path, json=payload, headers=hdrs)


def test_outside_agent_social_post_mcp(monkeypatch):
    client, store_mod, previous = _social_client(monkeypatch, mode="restricted")
    headers = {"X-Bigas-Access-Key": "owner-key"}
    try:
        seed_denied = _post_bound_agent(
            client,
            "/mcp/tools/seed_social_posts",
            {"series": "myl-product-updates"},
            _OUTSIDE_SOCIAL_AGENT,
            headers=headers,
        )
        assert seed_denied.status_code == 403

        client.post(
            "/mcp/tools/seed_social_posts",
            json={"series": "myl-product-updates"},
            headers=headers,
        )

        created = _post_bound_agent(
            client,
            "/mcp/tools/create_social_post",
            {
                "project_key": "MYL",
                "text": "Queued by grok-growth for MYL.",
                "scheduled_at": "2031-06-01T14:00:00+00:00",
            },
            _OUTSIDE_SOCIAL_AGENT,
            headers=headers,
        )
        assert created.status_code == 200
        row = created.get_json()["post"]
        assert row["project_key"] == "MYL"
        assert row["status"] == "scheduled"
        assert row.get("created_by") == "agent:grok-growth"

        monkeypatch.setattr(
            "bigas.social_posts.service.account_for_project",
            lambda project_key: "projecthandle",
        )
        overridden = _post_bound_agent(
            client,
            "/mcp/tools/schedule_social_post",
            {
                "project_key": "MYL",
                "text": "Alias ignores a foreign handle.",
                "scheduled_at": "2031-06-02T14:00:00+00:00",
                "account": "@SomeoneElse",
            },
            _OUTSIDE_SOCIAL_AGENT,
            headers=headers,
        )
        assert overridden.status_code == 200
        assert overridden.get_json()["post"]["account"] == "projecthandle"

        bad_channel = _post_bound_agent(
            client,
            "/mcp/tools/create_social_post",
            {
                "project_key": "MYL",
                "text": "Wrong channel.",
                "scheduled_at": "2031-06-03T14:00:00+00:00",
                "channel": "linkedin",
            },
            _OUTSIDE_SOCIAL_AGENT,
            headers=headers,
        )
        assert bad_channel.status_code == 400
        assert bad_channel.get_json()["error"] == "channel must be x"

        bad_when = _post_bound_agent(
            client,
            "/mcp/tools/create_social_post",
            {
                "project_key": "MYL",
                "text": "Not a timestamp.",
                "scheduled_at": "tomorrow",
            },
            _OUTSIDE_SOCIAL_AGENT,
            headers=headers,
        )
        assert bad_when.status_code == 400
        assert "ISO-8601" in bad_when.get_json()["error"]

        denied_vfa = _post_bound_agent(
            client,
            "/mcp/tools/create_social_post",
            {
                "project_key": "VFA",
                "text": "Should not land.",
                "scheduled_at": "2031-06-01T14:00:00+00:00",
            },
            _OUTSIDE_SOCIAL_AGENT,
            headers=headers,
        )
        assert denied_vfa.status_code == 403

        listed = _post_bound_agent(
            client,
            "/mcp/tools/list_social_posts",
            {"status": "scheduled"},
            _OUTSIDE_SOCIAL_AGENT,
            headers=headers,
        )
        assert listed.status_code == 200
        posts = listed.get_json()["posts"]
        assert posts
        assert all(p["project_key"] == "MYL" for p in posts)

        post_id = row["post_id"]
        paused = _post_bound_agent(
            client,
            "/mcp/tools/update_social_post",
            {"post_id": post_id, "status": "paused"},
            _OUTSIDE_SOCIAL_AGENT,
            headers=headers,
        )
        assert paused.status_code == 200
        assert paused.get_json()["post"]["status"] == "paused"

        bad_status = _post_bound_agent(
            client,
            "/mcp/tools/update_social_post",
            {"post_id": post_id, "status": "posted"},
            _OUTSIDE_SOCIAL_AGENT,
            headers=headers,
        )
        assert bad_status.status_code == 400
        assert "cancelled" in bad_status.get_json()["error"]

        bad_update_when = _post_bound_agent(
            client,
            "/mcp/tools/update_social_post",
            {"post_id": post_id, "scheduled_at": "not-a-date"},
            _OUTSIDE_SOCIAL_AGENT,
            headers=headers,
        )
        assert bad_update_when.status_code == 400
        assert "ISO-8601" in bad_update_when.get_json()["error"]

        store_mod._store._posts["li-myl"] = {
            "post_id": "li-myl",
            "project_key": "MYL",
            "channel": "linkedin",
            "text": "LinkedIn queue row",
            "status": "scheduled",
            "scheduled_at": "2031-07-01T14:00:00+00:00",
            "account": "someone",
        }
        store_mod._store._posts["vfa-foreign"] = {
            "post_id": "vfa-foreign",
            "project_key": "VFA",
            "channel": "x",
            "text": "Another project's X post",
            "status": "scheduled",
            "scheduled_at": "2031-07-01T14:00:00+00:00",
            "account": "vfa",
        }

        scoped = _post_bound_agent(
            client,
            "/mcp/tools/list_social_posts",
            {"project_key": "MYL"},
            _OUTSIDE_SOCIAL_AGENT,
            headers=headers,
        )
        assert scoped.status_code == 200
        scoped_ids = [p["post_id"] for p in scoped.get_json()["posts"]]
        assert "li-myl" not in scoped_ids
        assert all(p["channel"] == "x" for p in scoped.get_json()["posts"])

        other_channel = _post_bound_agent(
            client,
            "/mcp/tools/list_social_posts",
            {"project_key": "MYL", "channel": "linkedin"},
            _OUTSIDE_SOCIAL_AGENT,
            headers=headers,
        )
        assert other_channel.status_code == 400
        assert other_channel.get_json()["error"] == "channel must be x"

        limited = _post_bound_agent(
            client,
            "/mcp/tools/list_social_posts",
            {"project_key": "MYL", "limit": 1},
            _OUTSIDE_SOCIAL_AGENT,
            headers=headers,
        )
        assert limited.status_code == 200
        assert limited.get_json()["count"] == 1

        blocked_edit = _post_bound_agent(
            client,
            "/mcp/tools/update_social_post",
            {"post_id": "li-myl", "text": "Should not land", "status": "cancelled"},
            _OUTSIDE_SOCIAL_AGENT,
            headers=headers,
        )
        assert blocked_edit.status_code == 400
        assert "only edit x" in blocked_edit.get_json()["error"]
        assert store_mod._store.get_post("li-myl")["text"] == "LinkedIn queue row"
        assert store_mod._store.get_post("li-myl")["status"] == "scheduled"

        hidden = _post_bound_agent(
            client,
            "/mcp/tools/update_social_post",
            {"post_id": "vfa-foreign", "status": "cancelled"},
            _OUTSIDE_SOCIAL_AGENT,
            headers=headers,
        )
        assert hidden.status_code == 404
        assert hidden.get_json()["error"] == "Post not found"
        assert store_mod._store.get_post("vfa-foreign")["status"] == "scheduled"

        missing_post = _post_bound_agent(
            client,
            "/mcp/tools/update_social_post",
            {"post_id": "does-not-exist", "text": "Hello"},
            _OUTSIDE_SOCIAL_AGENT,
            headers=headers,
        )
        assert missing_post.status_code == 404
        assert missing_post.get_json()["error"] == "Post not found"

        owner_listed = client.post(
            "/mcp/tools/list_social_posts",
            json={"project_key": "MYL"},
            headers=headers,
        )
        assert owner_listed.status_code == 200
        assert "li-myl" in [p["post_id"] for p in owner_listed.get_json()["posts"]]
    finally:
        store_mod._store = previous


def test_create_social_post_strips_text_before_length_check(monkeypatch):
    client, store_mod, previous = _social_client(monkeypatch, mode="restricted")
    try:
        padded = " " + ("x" * TWEET_MAX_CHARS) + " "
        created = client.post(
            "/mcp/tools/create_social_post",
            json={
                "project_key": "BIG",
                "text": padded,
                "scheduled_at": "2031-06-01T14:00:00+00:00",
            },
            headers={"X-Bigas-Access-Key": "owner-key"},
        )
        assert created.status_code == 200
        post = created.get_json()["post"]
        assert post["text"] == "x" * TWEET_MAX_CHARS
        assert post["char_count"] == TWEET_MAX_CHARS

        too_long = client.post(
            "/mcp/tools/create_social_post",
            json={
                "project_key": "BIG",
                "text": " " + ("y" * (TWEET_MAX_CHARS + 1)),
                "scheduled_at": "2031-06-01T15:00:00+00:00",
            },
            headers={"X-Bigas-Access-Key": "owner-key"},
        )
        assert too_long.status_code == 400
        assert "280" in too_long.get_json()["error"]
    finally:
        store_mod._store = previous


def test_owner_create_social_post_can_override_account(monkeypatch):
    monkeypatch.setattr(
        "bigas.social_posts.service.account_for_project",
        lambda project_key: "projecthandle",
    )
    client, store_mod, previous = _social_client(monkeypatch, mode="restricted")
    try:
        created = client.post(
            "/mcp/tools/create_social_post",
            json={
                "project_key": "BIG",
                "text": "Owner sets the handle.",
                "scheduled_at": "2031-06-01T14:00:00+00:00",
                "account": "@OwnerHandle",
                "channel": "x",
            },
            headers={"X-Bigas-Access-Key": "owner-key"},
        )
        assert created.status_code == 200
        assert created.get_json()["post"]["account"] == "ownerhandle"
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


def test_normalize_schedule_ai_instructions_and_source_urls():
    row = normalize_schedule(
        {
            "post_hour_utc": 9,
            "weekdays_only": False,
            "ai_instructions": "  Mix case and advice.  ",
            "source_urls": [
                "https://passorfund.com/",
                "http://insecure.example",
                "https://passorfund.com/",
                "not-a-url",
                "https://passorfund.com/advice",
            ],
        }
    )
    assert row["post_hour_utc"] == 9
    assert row["weekdays_only"] is False
    assert row["ai_instructions"] == "Mix case and advice."
    assert row["source_urls"] == [
        "https://passorfund.com/",
        "https://passorfund.com/advice",
    ]
    assert row["recent_posted_texts"] == []
    assert normalize_source_urls("https://a.example/\nhttps://b.example/x") == [
        "https://a.example/",
        "https://b.example/x",
    ]
    comma_url = "https://example.com/search?q=a,b"
    assert normalize_source_urls(comma_url) == [comma_url]
    assert normalize_source_urls(f"{comma_url}\nhttps://other.example/x") == [
        comma_url,
        "https://other.example/x",
    ]
    assert normalize_source_urls(
        [
            "https://example.com/Case",
            "https://example.com/case",
            "https://Example.com/Case/",
        ]
    ) == [
        "https://example.com/Case",
        "https://example.com/case",
    ]


def test_merge_schedule_update_preserves_brief_when_omitted():
    existing = normalize_schedule(
        {
            "ai_instructions": "Keep me",
            "source_urls": ["https://passorfund.com/"],
            "recent_posted_texts": [
                {"text": "Old post", "posted_at": "2026-01-01T00:00:00+00:00", "post_id": "p1"}
            ],
            "post_hour_utc": 14,
        }
    )
    merged = merge_schedule_update(existing, {"post_hour_utc": 11, "weekdays_only": True})
    assert merged["post_hour_utc"] == 11
    assert merged["ai_instructions"] == "Keep me"
    assert merged["source_urls"] == ["https://passorfund.com/"]
    assert merged["recent_posted_texts"][0]["text"] == "Old post"
    cleared = merge_schedule_update(existing, {"ai_instructions": "", "source_urls": []})
    assert cleared["ai_instructions"] == ""
    assert cleared["source_urls"] == []


def test_merge_schedule_update_preserves_omitted_cadence():
    existing = normalize_schedule(
        {
            "weekdays_only": False,
            "post_hour_utc": 0,
            "minutes_between_posts": 45,
            "ai_instructions": "Keep me",
        }
    )
    merged = merge_schedule_update(existing, {"ai_instructions": "Still here"})
    assert merged["weekdays_only"] is False
    assert merged["post_hour_utc"] == 0
    assert merged["minutes_between_posts"] == 45
    assert merged["ai_instructions"] == "Still here"
    changed = merge_schedule_update(existing, {"post_hour_utc": 11})
    assert changed["post_hour_utc"] == 11
    assert changed["minutes_between_posts"] == 45
    assert changed["weekdays_only"] is False


def test_seed_preserves_ai_instructions(service):
    service.update_schedule(
        "BIG",
        "x",
        {
            "ai_instructions": "Ship tips only",
            "source_urls": ["https://bigas.me/"],
            "post_hour_utc": 14,
        },
    )
    service.seed_series("ai-team-tips")
    sched = service.get_schedule("BIG", "x")
    assert sched["ai_instructions"] == "Ship tips only"
    assert sched["source_urls"] == ["https://bigas.me/"]


def test_posting_brief_and_publish_appends_history(service, monkeypatch):
    monkeypatch.setenv("X_ACCOUNTS", "bigasmyaiteam")
    monkeypatch.setenv("X_ACCOUNT_PROJECT_MAP", "bigasmyaiteam:BIG")
    service.update_schedule(
        "BIG",
        "x",
        {
            "ai_instructions": "Focus on MCP.",
            "source_urls": ["https://bigas.me/"],
        },
    )
    service.create_post(
        project_key="BIG",
        text="Queued unique line for brief test #MCP",
        scheduled_at="2026-12-20T14:00:00+00:00",
        account="bigasmyaiteam",
    )

    class FakeX:
        def post_thread(self, account, tweets, *, media_ids=None):
            return ["4242"]

        def configured_accounts(self):
            return ["bigasmyaiteam"]

    service._x = FakeX()
    due = service.create_post(
        project_key="BIG",
        text="Publish me for history #BuildInPublic",
        scheduled_at="2000-01-01T14:00:00+00:00",
        account="bigasmyaiteam",
    )
    out = service.publish_due(project_key="BIG", limit=1)
    assert out["posted"]
    hist = service.get_schedule("BIG", "x")["recent_posted_texts"]
    assert any(item["text"].startswith("Publish me for history") for item in hist)
    assert hist[-1]["post_id"] == due["post_id"]

    brief = service.posting_brief("BIG", limit=10)
    assert brief["ok"] is True
    assert brief["ai_instructions"] == "Focus on MCP."
    assert brief["source_urls"] == ["https://bigas.me/"]
    assert "hub/entry pages" in brief["guidance"]
    assert "same-host links" in brief["guidance"]
    assert "calendar date is enough" in brief["guidance"]
    texts = [row["text"] for row in brief["recent_texts"]]
    assert any("Publish me for history" in t for t in texts)
    assert any("Queued unique line for brief test" in t for t in texts)


def test_get_social_posting_brief_mcp(monkeypatch):
    client, store_mod, previous = _social_client(monkeypatch, mode="open")
    headers = {"X-Bigas-Access-Key": "owner-key"}
    try:
        missing = client.post(
            "/mcp/tools/get_social_posting_brief",
            json={},
            headers=headers,
        )
        assert missing.status_code == 400

        store_mod._store.put_schedule(
            "POF",
            "x",
            {
                "ai_instructions": "Mix case and advice from the site.",
                "source_urls": ["https://passorfund.com/", "https://passorfund.com/advice"],
                "post_hour_utc": 14,
                "weekdays_only": True,
            },
        )

        brief = client.post(
            "/mcp/tools/get_social_posting_brief",
            json={"project_key": "POF", "limit": 5},
            headers=headers,
        )
        assert brief.status_code == 200
        body = brief.get_json()
        assert body["ok"] is True
        assert "Mix case and advice" in body["ai_instructions"]
        assert "https://passorfund.com/" in body["source_urls"]
        assert body["guidance"]

        bad_channel = client.post(
            "/mcp/tools/get_social_posting_brief",
            json={"project_key": "POF", "channel": "linkedin"},
            headers=headers,
        )
        assert bad_channel.status_code == 400
        assert bad_channel.get_json()["error"] == "channel must be x"
    finally:
        store_mod._store = previous


def test_update_schedule_keeps_omitted_gap_and_rejects_bad_urls(service):
    service.update_schedule(
        "BIG",
        "x",
        {
            "post_hour_utc": 0,
            "weekdays_only": False,
            "minutes_between_posts": 25,
            "ai_instructions": "Keep",
            "source_urls": ["https://bigas.me/"],
        },
    )
    saved = service.update_schedule(
        "BIG",
        "x",
        {
            "post_hour_utc": 8,
            "weekdays_only": True,
            "ai_instructions": "Keep",
            "source_urls": ["https://bigas.me/docs"],
        },
    )
    assert saved["minutes_between_posts"] == 25
    assert saved["post_hour_utc"] == 8
    assert saved["weekdays_only"] is True
    with pytest.raises(SocialPostsError, match="https"):
        service.update_schedule(
            "BIG",
            "x",
            {"source_urls": ["http://insecure.example", "https://bigas.me/ok"]},
        )
    sched = service.get_schedule("BIG", "x")
    assert sched["source_urls"] == ["https://bigas.me/docs"]
    assert sched["minutes_between_posts"] == 25
    assert sched["post_hour_utc"] == 8
    with pytest.raises(SocialPostsError, match="at most 20"):
        service.update_schedule(
            "BIG",
            "x",
            {"source_urls": [f"https://example.com/{i}" for i in range(21)]},
        )
    comma_url = "https://example.com/search?q=a,b"
    kept = service.update_schedule("BIG", "x", {"source_urls": comma_url})
    assert kept["source_urls"] == [comma_url]
    assert kept["minutes_between_posts"] == 25


def test_seed_without_cadence_keeps_project_settings(service, monkeypatch):
    from bigas.social_posts.catalog import load_catalog as real_load

    service.update_schedule(
        "BIG",
        "x",
        {
            "post_hour_utc": 0,
            "weekdays_only": False,
            "minutes_between_posts": 40,
            "ai_instructions": "Stay",
            "source_urls": ["https://bigas.me/"],
        },
    )
    catalog = real_load("ai-team-tips")
    stripped = dict(catalog)
    stripped.pop("cadence", None)

    def _load(series):
        if series == "ai-team-tips":
            return stripped
        return real_load(series)

    monkeypatch.setattr("bigas.social_posts.service.load_catalog", _load)
    service.seed_series("ai-team-tips")
    sched = service.get_schedule("BIG", "x")
    assert sched["post_hour_utc"] == 0
    assert sched["weekdays_only"] is False
    assert sched["minutes_between_posts"] == 40
    assert sched["ai_instructions"] == "Stay"
    assert sched["source_urls"] == ["https://bigas.me/"]
    posts = service.list_posts(project_key="BIG")
    assert len(posts) >= 2
    first = datetime.fromisoformat(posts[0]["scheduled_at"])
    second = datetime.fromisoformat(posts[1]["scheduled_at"])
    assert first.hour == 0 and first.minute == 0
    assert (second - first) == timedelta(minutes=40)


def test_posting_brief_keeps_queue_when_history_fills_limit(service):
    history = [
        {
            "text": f"History line {i} for dedup",
            "posted_at": "2026-01-01T00:00:00+00:00",
            "post_id": f"h{i}",
        }
        for i in range(40)
    ]
    service.update_schedule(
        "BIG",
        "x",
        {
            "post_hour_utc": 0,
            "weekdays_only": False,
            "minutes_between_posts": 15,
            "recent_posted_texts": history,
            "ai_instructions": "Keep queue visible",
        },
    )
    service.create_post(
        project_key="BIG",
        text="Upcoming scheduled must stay visible",
        scheduled_at="2026-12-20T00:00:00+00:00",
        status="scheduled",
    )
    service.create_post(
        project_key="BIG",
        text="Paused draft must stay visible",
        scheduled_at="2026-12-21T00:00:00+00:00",
        status="paused",
    )
    brief = service.posting_brief("BIG", limit=30)
    assert brief["cadence"]["post_hour_utc"] == 0
    assert brief["cadence"]["weekdays_only"] is False
    assert brief["cadence"]["minutes_between_posts"] == 15
    assert "UTC 0" in brief["guidance"]
    texts = [row["text"] for row in brief["recent_texts"]]
    assert len(texts) == 30
    assert set(texts[:2]) == {
        "Upcoming scheduled must stay visible",
        "Paused draft must stay visible",
    }
    assert all(row["source"] == "queue" for row in brief["recent_texts"][:2])
    assert any(text.startswith("History line") for text in texts[2:])


def test_append_recent_posted_text_keeps_concurrent_entries(store):
    store.put_schedule(
        "BIG",
        "x",
        {
            "ai_instructions": "original",
            "post_hour_utc": 0,
            "minutes_between_posts": 15,
            "weekdays_only": False,
            "source_urls": ["https://bigas.me/"],
        },
    )
    barrier = threading.Barrier(8)

    def worker(i):
        barrier.wait()
        store.append_recent_posted_text(
            "BIG",
            "x",
            {
                "text": f"concurrent post {i}",
                "posted_at": "2026-06-01T00:00:00+00:00",
                "post_id": f"c{i}",
            },
        )

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    sched = store.get_schedule("BIG", "x")
    texts = {item["text"] for item in sched["recent_posted_texts"]}
    assert texts == {f"concurrent post {i}" for i in range(8)}
    assert sched["ai_instructions"] == "original"
    assert sched["post_hour_utc"] == 0
    assert sched["minutes_between_posts"] == 15
    assert sched["weekdays_only"] is False
    assert sched["source_urls"] == ["https://bigas.me/"]


def test_append_recent_posted_text_skips_duplicate_post_id(service):
    service.append_recent_posted_text(
        "BIG",
        text="Hello",
        post_id="p1",
        posted_at="2026-01-01T00:00:00+00:00",
    )
    service.append_recent_posted_text(
        "BIG",
        text="Hello again",
        post_id="p1",
        posted_at="2026-01-02T00:00:00+00:00",
    )
    service.append_recent_posted_text(
        "BIG",
        text="Other",
        post_id="p2",
        posted_at="2026-01-03T00:00:00+00:00",
    )
    hist = service.get_schedule("BIG", "x")["recent_posted_texts"]
    assert [item["post_id"] for item in hist] == ["p1", "p2"]
    assert hist[0]["text"] == "Hello"


def test_firestore_append_skips_duplicate_post_id(monkeypatch):
    from google.cloud import firestore as firestore_mod

    from bigas.social_posts.store import FirestoreSocialPostStore

    monkeypatch.setattr(firestore_mod, "transactional", lambda fn: fn)

    class Snapshot:
        def __init__(self, doc):
            self._doc = doc
            self.exists = doc.exists

        def to_dict(self):
            return dict(self._doc.data) if self._doc.data is not None else None

    class Document:
        def __init__(self, data, exists=True):
            self.data = data
            self.exists = exists

        def get(self, transaction=None):
            return Snapshot(self)

        def set(self, *args, **kwargs):
            raise AssertionError("schedule write must use a transaction")

    class Transaction:
        def __init__(self):
            self.sets = []

        def set(self, ref, payload, merge=False):
            self.sets.append(payload)
            ref.data = {**ref.data, **payload}
            ref.exists = True

    class Schedules:
        def document(self, doc_id):
            return doc

    class Database:
        def transaction(self):
            return tx

    doc = Document(
        {
            "project_key": "BIG",
            "channel": "x",
            "ai_instructions": "Keep",
            "post_hour_utc": 0,
            "recent_posted_texts": [
                {"text": "First", "posted_at": "2026-01-01T00:00:00+00:00", "post_id": "p1"}
            ],
        }
    )
    tx = Transaction()
    store = FirestoreSocialPostStore.__new__(FirestoreSocialPostStore)
    store._client = Database()
    store._schedules = Schedules()

    store.append_recent_posted_text(
        "BIG",
        "x",
        {"text": "Duplicate", "posted_at": "2026-01-02T00:00:00+00:00", "post_id": "p1"},
    )
    assert tx.sets == []
    assert doc.data["ai_instructions"] == "Keep"
    assert doc.data["recent_posted_texts"][0]["text"] == "First"

    store.append_recent_posted_text(
        "BIG",
        "x",
        {"text": "Second", "posted_at": "2026-01-03T00:00:00+00:00", "post_id": "p2"},
    )
    assert [item["post_id"] for item in doc.data["recent_posted_texts"]] == ["p1", "p2"]
    assert doc.data["ai_instructions"] == "Keep"
    assert doc.data["post_hour_utc"] == 0
    assert len(tx.sets) == 1


def test_schedule_patch_rejects_invalid_source_urls(monkeypatch):
    client, store_mod, previous = _social_client(monkeypatch, mode="open")
    headers = {
        "Authorization": "Bearer test-dev-token",
        "Content-Type": "application/json",
    }
    try:
        store_mod._store.put_schedule(
            "BIG",
            "x",
            {
                "minutes_between_posts": 30,
                "post_hour_utc": 0,
                "weekdays_only": False,
                "source_urls": ["https://bigas.me/"],
                "ai_instructions": "keep",
            },
        )
        bad = client.patch(
            "/api/social-posts/schedule",
            json={
                "project_key": "BIG",
                "channel": "x",
                "cadence": {
                    "post_hour_utc": 9,
                    "weekdays_only": True,
                    "ai_instructions": "keep",
                    "source_urls": ["http://insecure.example", "https://bigas.me/ok"],
                },
            },
            headers=headers,
        )
        assert bad.status_code == 400
        assert "https" in bad.get_json()["error"]
        sched = store_mod._store.get_schedule("BIG", "x")
        assert sched["source_urls"] == ["https://bigas.me/"]
        assert sched["minutes_between_posts"] == 30
        assert sched["post_hour_utc"] == 0

        too_many = client.patch(
            "/api/social-posts/schedule",
            json={
                "project_key": "BIG",
                "cadence": {
                    "source_urls": [f"https://example.com/{i}" for i in range(21)],
                },
            },
            headers=headers,
        )
        assert too_many.status_code == 400
        assert "at most 20" in too_many.get_json()["error"]

        comma_url = "https://bigas.me/q?x=1,2"
        ok = client.patch(
            "/api/social-posts/schedule",
            json={
                "project_key": "BIG",
                "cadence": {
                    "post_hour_utc": 9,
                    "weekdays_only": True,
                    "ai_instructions": "keep",
                    "source_urls": ["https://bigas.me/a", comma_url],
                },
            },
            headers=headers,
        )
        assert ok.status_code == 200
        saved = ok.get_json()
        assert saved["post_hour_utc"] == 9
        assert saved["minutes_between_posts"] == 30
        assert saved["source_urls"] == ["https://bigas.me/a", comma_url]
    finally:
        store_mod._store = previous