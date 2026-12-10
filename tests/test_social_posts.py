"""Tests for scheduled social posts queue (BIG-47)."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from io import BytesIO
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