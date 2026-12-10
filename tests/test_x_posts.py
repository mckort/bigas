"""Unit tests for automated X posts (BIG-4)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from flask import Flask

from bigas.providers.notifications.x import (
    XAccountCredentials,
    XProvider,
    account_env_suffix,
    clamp_tweet,
    load_account_credentials,
    parse_account_names,
)
from bigas.resources.product.x_posts.drafts import GcsDraftStore, InMemoryDraftStore, is_expired
from bigas.resources.product.x_posts.endpoints import x_posts_bp
from bigas.resources.product.x_posts.prompts import (
    build_x_posts_user_prompt,
    product_label_for_project_keys,
)
from bigas.resources.product.x_posts.accounts import (
    parse_account_project_map,
    project_keys_for_x_account,
    resolve_account_projects,
)
from bigas.resources.product.x_posts.service import (
    XPostsError,
    XPostsService,
    _extract_json,
    draft_posts,
    fallback_tweets_from_jira_features,
    format_discord_message,
)
from bigas.resources.product.x_posts.signing import sign_draft_id, verify_draft_token


def _clear_x_env(monkeypatch):
    for key in list(__import__("os").environ):
        if key.startswith("X_") or key in {"BIGAS_ACCESS_KEYS", "JIRA_AUTOMATION_WEBHOOK_SECRET"}:
            monkeypatch.delenv(key, raising=False)


def _creds(*names):
    return {
        name: XAccountCredentials(name, "k", "s", "t", "ts") for name in names
    }


def _patch_done(issues=None):
    return patch(
        "bigas.resources.product.x_posts.service.fetch_done_issues_for_projects",
        return_value=list(issues or []),
    )


def test_parse_account_names_and_suffix():
    assert parse_account_names("bigasmyaiteam, @other") == ["bigasmyaiteam", "other"]
    assert account_env_suffix("@bigas-my-ai") == "BIGAS_MY_AI"
    assert account_env_suffix("vcfieldassistan") == "VCFIELDASSISTAN"


def test_load_vcfieldassistan_legacy_suffix(monkeypatch):
    _clear_x_env(monkeypatch)
    monkeypatch.setenv("X_ACCOUNTS", "bigasmyaiteam,vcfieldassistan")
    monkeypatch.setenv("X_API_KEY_BIGASMYAITEAM", "k1")
    monkeypatch.setenv("X_API_SECRET_BIGASMYAITEAM", "s1")
    monkeypatch.setenv("X_ACCESS_TOKEN_BIGASMYAITEAM", "t1")
    monkeypatch.setenv("X_ACCESS_SECRET_BIGASMYAITEAM", "ts1")
    monkeypatch.setenv("X_API_KEY_VCFIELDASSISAN", "k2")
    monkeypatch.setenv("X_API_SECRET_VCFIELDASSISAN", "s2")
    monkeypatch.setenv("X_ACCESS_TOKEN_VCFIELDASSISAN", "t2")
    monkeypatch.setenv("X_ACCESS_SECRET_VCFIELDASSISAN", "ts2")
    creds = load_account_credentials()
    assert set(creds) == {"bigasmyaiteam", "vcfieldassistan"}
    assert creds["vcfieldassistan"].access_token == "t2"


def test_clamp_tweet():
    assert clamp_tweet("  hi  ") == "hi"
    long = "x" * 300
    out = clamp_tweet(long)
    assert len(out) == 280
    assert out.endswith("…")


def test_project_keys_for_x_account(monkeypatch):
    _clear_x_env(monkeypatch)
    assert project_keys_for_x_account("bigasmyaiteam") == ["BIG"]
    assert project_keys_for_x_account("@vcfieldassistan") == ["VFA"]
    assert project_keys_for_x_account("unknownhandle") == []
    monkeypatch.setenv("X_ACCOUNT_PROJECT_MAP", "customacct:GPWW")
    assert project_keys_for_x_account("customacct") == ["GPWW"]
    assert parse_account_project_map("a:BIG+VFA,b:GPWW") == {
        "a": ["BIG", "VFA"],
        "b": ["GPWW"],
    }
    assert resolve_account_projects("bigasmyaiteam", explicit_keys=["VFA", "BIG"]) == ["BIG"]
    assert resolve_account_projects("bigasmyaiteam", explicit_keys=["VFA"]) == []


def test_load_per_account_env(monkeypatch):
    _clear_x_env(monkeypatch)
    monkeypatch.setenv("X_ACCOUNTS", "bigasmyaiteam")
    monkeypatch.setenv("X_API_KEY_BIGASMYAITEAM", "k")
    monkeypatch.setenv("X_API_SECRET_BIGASMYAITEAM", "s")
    monkeypatch.setenv("X_ACCESS_TOKEN_BIGASMYAITEAM", "t")
    monkeypatch.setenv("X_ACCESS_SECRET_BIGASMYAITEAM", "ts")
    creds = load_account_credentials()
    assert "bigasmyaiteam" in creds
    assert creds["bigasmyaiteam"].api_key == "k"
    assert XProvider.is_configured()


def test_load_credentials_json(monkeypatch):
    _clear_x_env(monkeypatch)
    monkeypatch.setenv(
        "X_CREDENTIALS_JSON",
        json.dumps(
            {
                "bigasmyaiteam": {
                    "api_key": "k",
                    "api_secret": "s",
                    "access_token": "t",
                    "access_secret": "ts",
                }
            }
        ),
    )
    creds = load_account_credentials()
    assert creds["bigasmyaiteam"].access_token == "t"


def test_shared_user_tokens_not_reused_across_accounts(monkeypatch):
    _clear_x_env(monkeypatch)
    monkeypatch.setenv("X_ACCOUNTS", "one,two")
    monkeypatch.setenv("X_API_KEY", "k")
    monkeypatch.setenv("X_API_SECRET", "s")
    monkeypatch.setenv("X_ACCESS_TOKEN", "t")
    monkeypatch.setenv("X_ACCESS_SECRET", "ts")
    assert load_account_credentials() == {}


def test_post_thread_uses_reply_ids():
    calls = []

    class FakeClient:
        def create_tweet(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(data={"id": str(len(calls))})

    provider = XProvider(
        credentials={
            "demo": XAccountCredentials(
                account="demo",
                api_key="k",
                api_secret="s",
                access_token="t",
                access_secret="ts",
            )
        },
        client_factory=lambda _creds: FakeClient(),
    )
    ids = provider.post_thread("demo", ["first", "second"])
    assert ids == ["1", "2"]
    assert "in_reply_to_tweet_id" not in calls[0]
    assert calls[1]["in_reply_to_tweet_id"] == "1"


def test_post_thread_attaches_media_ids_to_first_tweet():
    calls = []

    class FakeClient:
        def create_tweet(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(data={"id": str(len(calls))})

    class FakeMediaApi:
        def media_upload(self, **kwargs):
            return SimpleNamespace(media_id_string="777")

    provider = XProvider(
        credentials={
            "demo": XAccountCredentials(
                account="demo",
                api_key="k",
                api_secret="s",
                access_token="t",
                access_secret="ts",
            )
        },
        client_factory=lambda _creds: FakeClient(),
        media_api_factory=lambda _creds: FakeMediaApi(),
    )
    media_id = provider.upload_media("demo", b"fake-bytes", filename="a.png")
    assert media_id == "777"
    ids = provider.post_thread("demo", ["hello", "reply"], media_ids=[media_id])
    assert ids == ["1", "2"]
    assert calls[0]["media_ids"] == ["777"]
    assert "media_ids" not in calls[1]


def test_upload_media_chunks_gif_and_sets_alt_text():
    uploads = []
    metadata = []

    class FakeMediaApi:
        def media_upload(self, **kwargs):
            uploads.append(kwargs)
            return SimpleNamespace(media_id_string="gif-1")

        def create_media_metadata(self, media_id, alt_text):
            metadata.append((media_id, alt_text))

    provider = XProvider(
        credentials={
            "demo": XAccountCredentials(
                account="demo",
                api_key="k",
                api_secret="s",
                access_token="t",
                access_secret="ts",
            )
        },
        media_api_factory=lambda _creds: FakeMediaApi(),
    )
    gif_id = provider.upload_media(
        "demo",
        b"GIF89a",
        filename="anim.gif",
        content_type="image/gif",
        alt_text="  A spinning logo  ",
    )
    assert gif_id == "gif-1"
    assert uploads[0]["chunked"] is True
    assert uploads[0]["media_category"] == "tweet_gif"
    assert metadata == [("gif-1", "A spinning logo")]

    photo_id = provider.upload_media(
        "demo",
        b"\x89PNG",
        filename="a.png",
        content_type="image/png",
    )
    assert photo_id == "gif-1"
    assert uploads[1].get("chunked") is not True
    assert uploads[1]["media_category"] == "tweet_image"
    assert metadata == [("gif-1", "A spinning logo")]


def test_extract_json_and_skip_draft():
    parsed = _extract_json('{"skip": true, "reason": "only chores", "tweets": []}')
    assert parsed["skip"] is True
    assert parsed["reason"] == "only chores"


def test_generate_skip_does_not_store():
    store = InMemoryDraftStore()
    provider = XProvider(credentials=_creds("bigasmyaiteam"))
    llm = SimpleNamespace(
        complete=lambda **_kwargs: json.dumps(
            {"skip": True, "reason": "Only minor bug fixes.", "tweets": []}
        )
    )
    service = XPostsService(x_provider=provider, draft_store=store)
    service._llm = llm
    service._model = "test-model"
    with patch(
        "bigas.resources.product.x_posts.service.fetch_commits_for_projects",
        return_value={"by_project": {}, "stats": {"BIG": {"total": 1}}, "errors": []},
    ), patch(
        "bigas.resources.product.x_posts.service.format_commits_for_prompt",
        return_value="- fix typo",
    ), patch(
        "bigas.resources.product.x_posts.service.project_repo_map_from_env",
        return_value={"BIG": "mckort/bigas"},
    ), _patch_done():
        result = service.generate(days=7, dry_run=False)
    assert result["skip"] is True
    assert store.load(result.get("draft_id") or "") is None
    assert "Only minor" in format_discord_message(result)


def test_generate_does_not_skip_when_model_lists_newsworthy_and_tweets(monkeypatch):
    monkeypatch.setenv("X_POST_SIGNING_SECRET", "secret")
    monkeypatch.setenv("BIGAS_PUBLIC_URL", "https://bigas.example")
    store = InMemoryDraftStore()
    provider = XProvider(credentials=_creds("vcfieldassistan"))
    llm = SimpleNamespace(
        complete=lambda **_kwargs: json.dumps(
            {
                "newsworthy": ["Add an articles of association section"],
                "skip": True,
                "reason": "Mostly chores",
                "tweets": ["VC Field Assistant now captures articles of association."],
            }
        )
    )
    service = XPostsService(x_provider=provider, draft_store=store)
    service._llm = llm
    service._model = "test-model"
    with patch(
        "bigas.resources.product.x_posts.service.fetch_commits_for_projects",
        return_value={"by_project": {}, "stats": {"VFA": {"total": 8}}, "errors": []},
    ), patch(
        "bigas.resources.product.x_posts.service.format_commits_for_prompt",
        return_value="- Add Articles of association section\n- Fix type pin",
    ), patch(
        "bigas.resources.product.x_posts.service.project_repo_map_from_env",
        return_value={"VFA": "mckort/vcfieldassistant"},
    ), _patch_done():
        result = service.generate(days=7, project_keys=["VFA"], dry_run=True)
    assert result["skip"] is False
    assert result["newsworthy"] == ["Add an articles of association section"]
    assert result["tweets"] == ["VC Field Assistant now captures articles of association."]


def test_generate_stores_draft_and_review_url(monkeypatch):
    monkeypatch.setenv("X_POST_SIGNING_SECRET", "secret")
    monkeypatch.setenv("BIGAS_PUBLIC_URL", "https://bigas.example")
    store = InMemoryDraftStore()
    provider = XProvider(credentials=_creds("bigasmyaiteam"))
    llm = SimpleNamespace(
        complete=lambda **_kwargs: json.dumps(
            {"skip": False, "reason": "", "tweets": ["We shipped weekly X posts."]}
        )
    )
    service = XPostsService(x_provider=provider, draft_store=store)
    service._llm = llm
    service._model = "test-model"
    with patch(
        "bigas.resources.product.x_posts.service.fetch_commits_for_projects",
        return_value={"by_project": {}, "stats": {}, "errors": []},
    ), patch(
        "bigas.resources.product.x_posts.service.format_commits_for_prompt",
        return_value="- add x posts",
    ), patch(
        "bigas.resources.product.x_posts.service.project_repo_map_from_env",
        return_value={"BIG": "mckort/bigas"},
    ), _patch_done():
        result = service.generate(days=7)
    assert result["skip"] is False
    draft_id = result["draft_id"]
    draft = store.load(draft_id)
    assert draft["posts"][0]["account"] == "bigasmyaiteam"
    assert draft["posts"][0]["tweets"] == ["We shipped weekly X posts."]
    assert draft["tweets"] == ["We shipped weekly X posts."]
    assert "/api/x-posts/" in result["review_url"]
    token = sign_draft_id(draft_id, secret="secret")
    assert token in result["review_url"]
    assert verify_draft_token(draft_id, token, secret="secret")


def test_product_label_and_x_prompt_discourages_skip():
    assert product_label_for_project_keys(["VFA"]) == "VC Field Assistant"
    assert product_label_for_project_keys(["BIG", "VFA"]) == "Bigas and VC Field Assistant"
    prompt = build_x_posts_user_prompt(
        days=7,
        git_commits_text="- Add Stripe Checkout trial",
        git_stats={"VFA": {"total": 1, "autofix_omitted": 23}},
        product_label="VC Field Assistant",
    )
    assert "VC Field Assistant" in prompt
    assert "newsworthy" in prompt
    assert "skip=true only if newsworthy is empty" in prompt
    assert "autofix" in prompt.lower()

    jira_prompt = build_x_posts_user_prompt(
        days=7,
        git_commits_text="- VFA-32: Add Pending rejection",
        git_stats={"VFA": {"total": 1}},
        product_label="VC Field Assistant",
        jira_features_text="- VFA-32: Add Pending rejection",
    )
    assert "Shipped Jira features" in jira_prompt
    assert "skip MUST be false" in jira_prompt


def test_generate_retries_when_jira_feature_commits_skipped(monkeypatch):
    monkeypatch.setenv("X_POST_SIGNING_SECRET", "secret")
    monkeypatch.setenv("BIGAS_PUBLIC_URL", "https://bigas.example")
    store = InMemoryDraftStore()
    provider = XProvider(credentials=_creds("vcfieldassistan"))
    responses = [
        json.dumps({"newsworthy": [], "skip": True, "reason": "No substantial features.", "tweets": []}),
        json.dumps(
            {
                "newsworthy": ["Pending rejection column on the pipeline"],
                "skip": False,
                "reason": "",
                "tweets": ["VC Field Assistant now has a pending rejection column on the pipeline."],
            }
        ),
    ]

    def complete(**_kwargs):
        return responses.pop(0)

    llm = SimpleNamespace(complete=complete)
    service = XPostsService(x_provider=provider, draft_store=store)
    service._llm = llm
    service._model = "test-model"
    with patch(
        "bigas.resources.product.x_posts.service.fetch_commits_for_projects",
        return_value={
            "by_project": {
                "VFA": [
                    {"subject": "Fix type pin", "is_autofix": False},
                    {"subject": "VFA-32: Add Pending rejection pipeline column", "is_autofix": False},
                ]
            },
            "stats": {"VFA": {"total": 2, "repo": "mckort/vcfieldassistant"}},
            "errors": [],
        },
    ), patch(
        "bigas.resources.product.x_posts.service.project_repo_map_from_env",
        return_value={"VFA": "mckort/vcfieldassistant"},
    ), _patch_done():
        result = service.generate(days=7, project_keys=["VFA"], dry_run=True)
    assert result["skip"] is False
    assert result["jira_features"] == ["VFA-32"]
    assert "pending rejection" in result["tweets"][0].lower()
    assert responses == []


def test_fallback_tweets_strip_jira_keys_and_group_by_product():
    tweets, news = fallback_tweets_from_jira_features(
        [
            {
                "project_key": "VFA",
                "jira_key": "VFA-32",
                "subject": "VFA-32: Add Pending rejection pipeline column",
            },
            {
                "project_key": "BIG",
                "jira_key": "BIG-19",
                "subject": "BIG-19 Instead of using Jira for ticket pipeline - build into bigas chat UI",
            },
            {
                "project_key": "BIG",
                "jira_key": "BIG-12",
                "subject": "BIG-12: Implement Proactive Goal Engine (Agentic Workflows)",
            },
        ]
    )
    assert len(tweets) == 2
    assert all("VFA-32" not in t and "BIG-19" not in t and "BIG-12" not in t for t in tweets)
    vfa = next(t for t in tweets if t.startswith("VC Field Assistant:"))
    bigas = next(t for t in tweets if t.startswith("Bigas:"))
    assert "Pending rejection pipeline column" in vfa
    assert "build into bigas chat UI" in bigas
    assert "Proactive Goal Engine" in bigas
    assert "Add Pending rejection pipeline column" in news
    assert all(len(t) <= 280 for t in tweets)


def test_generate_falls_back_when_model_skips_jira_features(monkeypatch):
    monkeypatch.setenv("X_POST_SIGNING_SECRET", "secret")
    monkeypatch.setenv("BIGAS_PUBLIC_URL", "https://bigas.example")
    store = InMemoryDraftStore()
    provider = XProvider(credentials=_creds("bigasmyaiteam", "vcfieldassistan"))
    llm = SimpleNamespace(
        complete=lambda **_kwargs: json.dumps(
            {
                "newsworthy": [],
                "skip": True,
                "reason": "No newsworthy user-facing changes this period.",
                "tweets": [],
            }
        )
    )
    service = XPostsService(x_provider=provider, draft_store=store)
    service._llm = llm
    service._model = "test-model"
    with patch(
        "bigas.resources.product.x_posts.service.fetch_commits_for_projects",
        return_value={
            "by_project": {
                "VFA": [
                    {"subject": "Fix type pin", "is_autofix": False},
                    {
                        "subject": "VFA-33: Generate automated Business Intelligence",
                        "is_autofix": False,
                    },
                ],
                "BIG": [
                    {
                        "subject": "BIG-19: Instead of using Jira for ticket pipeline - build into bigas chat UI",
                        "is_autofix": False,
                    },
                ],
            },
            "stats": {
                "VFA": {"total": 2, "repo": "mckort/vcfieldassistant"},
                "BIG": {"total": 1, "repo": "mckort/bigas"},
            },
            "errors": [],
        },
    ), patch(
        "bigas.resources.product.x_posts.service.project_repo_map_from_env",
        return_value={
            "VFA": "mckort/vcfieldassistant",
            "BIG": "mckort/bigas",
        },
    ), _patch_done():
        result = service.generate(days=7, project_keys=["VFA", "BIG"], dry_run=False)
    assert result["skip"] is False
    by_account = {p["account"]: p for p in result["posts"]}
    assert "Business Intelligence" in by_account["vcfieldassistan"]["tweets"][0]
    assert "chat UI" in by_account["bigasmyaiteam"]["tweets"][0]
    assert by_account["vcfieldassistan"]["jira_features"] == ["VFA-33"]
    assert by_account["bigasmyaiteam"]["jira_features"] == ["BIG-19"]
    assert all("VFA-33" not in t and "BIG-19" not in t for t in result["tweets"])
    draft = store.load(result["draft_id"])
    assert [p["account"] for p in draft["posts"]] == ["bigasmyaiteam", "vcfieldassistan"]
    assert "@bigasmyaiteam" in format_discord_message(result)
    assert "@vcfieldassistan" in format_discord_message(result)


def test_generate_omits_autofix_commits(monkeypatch):
    monkeypatch.setenv("X_POST_SIGNING_SECRET", "secret")
    monkeypatch.setenv("BIGAS_PUBLIC_URL", "https://bigas.example")
    store = InMemoryDraftStore()
    provider = XProvider(credentials=_creds("vcfieldassistan"))
    captured = {}

    def fake_fetch(**kwargs):
        captured.update(kwargs)
        return {
            "by_project": {
                "VFA": [{"subject": "Add Stripe trial", "is_autofix": False}]
            },
            "stats": {"VFA": {"total": 1, "autofix_omitted": 23, "repo": "mckort/vcfieldassistant"}},
            "errors": [],
        }

    llm = SimpleNamespace(
        complete=lambda **_kwargs: json.dumps(
            {"skip": False, "reason": "", "tweets": ["VC Field Assistant now has a Stripe trial."]}
        )
    )
    service = XPostsService(x_provider=provider, draft_store=store)
    service._llm = llm
    service._model = "test-model"
    with patch(
        "bigas.resources.product.x_posts.service.fetch_commits_for_projects",
        side_effect=fake_fetch,
    ), patch(
        "bigas.resources.product.x_posts.service.project_repo_map_from_env",
        return_value={"VFA": "mckort/vcfieldassistant"},
    ), _patch_done():
        result = service.generate(days=7, project_keys=["VFA"], dry_run=True)
    assert captured.get("exclude_autofix") is True
    assert result["skip"] is False


def test_generate_manual_tweets_skips_llm(monkeypatch):
    monkeypatch.setenv("X_POST_SIGNING_SECRET", "secret")
    monkeypatch.setenv("BIGAS_PUBLIC_URL", "https://bigas.example")
    store = InMemoryDraftStore()
    provider = XProvider(credentials=_creds("bigasmyaiteam"))
    service = XPostsService(x_provider=provider, draft_store=store)
    result = service.generate(
        days=7,
        tweets=["Bigas can now draft weekly X updates with Discord approval."],
    )
    assert result["skip"] is False
    assert result["model"] == "manual"
    assert result["tweets"] == [
        "Bigas can now draft weekly X updates with Discord approval."
    ]
    assert store.load(result["draft_id"])["tweets"] == result["tweets"]


class _FakeX:
    def __init__(self):
        self.threads = []

    def configured_accounts(self):
        return ["demo"]

    def post_thread(self, account, tweets):
        self.threads.append((account, tweets))
        return ["99"]


def test_approve_and_decline_flow():
    store = InMemoryDraftStore()
    fake_x = _FakeX()
    service = XPostsService(x_provider=fake_x, draft_store=store)
    store.save(
        "abc",
        {
            "id": "abc",
            "accounts": ["demo"],
            "tweets": ["Hello community"],
            "created_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    posted = service.approve("abc")
    assert posted["ok"] is True
    assert posted["posted"][0]["tweet_ids"] == ["99"]
    assert store.load("abc") is None
    assert fake_x.threads == [("demo", ["Hello community"])]

    store.save(
        "edit",
        {
            "id": "edit",
            "accounts": ["demo"],
            "tweets": ["Hello community"],
            "created_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    edited = service.approve("edit", tweets=["  Edited copy  ", ""])
    assert edited["ok"] is True
    assert fake_x.threads[-1] == ("demo", ["Edited copy"])
    assert store.load("edit") is None

    store.save(
        "empty-edit",
        {
            "id": "empty-edit",
            "accounts": ["demo"],
            "tweets": ["Keep me"],
            "created_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    try:
        service.approve("empty-edit", tweets=["   "])
        assert False, "expected empty-edit to fail"
    except Exception as e:
        assert "at least one tweet" in str(e).lower()
    assert store.load("empty-edit") is not None

    store.save(
        "too-long",
        {
            "id": "too-long",
            "accounts": ["demo"],
            "tweets": ["Keep me"],
            "created_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    try:
        service.approve("too-long", tweets=["x" * 281])
        assert False, "expected too-long to fail"
    except Exception as e:
        assert "280" in str(e)
    assert store.load("too-long") is not None

    store.save(
        "def",
        {
            "id": "def",
            "accounts": ["demo"],
            "tweets": ["Nope"],
            "created_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    declined = service.decline("def")
    assert declined["declined"] is True
    assert store.load("def") is None
    assert len(fake_x.threads) == 2


def test_expired_draft_is_deleted():
    payload = {
        "created_at": (datetime.now(timezone.utc) - timedelta(hours=49)).isoformat()
    }
    assert is_expired(payload, ttl_hours=48) is True
    store = InMemoryDraftStore()
    fake_x = _FakeX()
    service = XPostsService(x_provider=fake_x, draft_store=store)
    store.save("old", {**payload, "accounts": ["demo"], "tweets": ["x"]})
    try:
        service.load_draft("old")
        assert False, "expected expiry"
    except Exception as e:
        assert "expired" in str(e).lower()
    assert store.load("old") is None


def test_hitl_http_approve_and_decline(monkeypatch):
    monkeypatch.setenv("X_POST_SIGNING_SECRET", "secret")
    store = InMemoryDraftStore()
    fake_x = _FakeX()
    service = XPostsService(x_provider=fake_x, draft_store=store)
    store.save(
        "hitl1",
        {
            "id": "hitl1",
            "accounts": ["demo"],
            "tweets": ["Ship it"],
            "created_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    token = sign_draft_id("hitl1", secret="secret")
    app = Flask(__name__)
    app.register_blueprint(x_posts_bp)
    app.config["TESTING"] = True
    client = app.test_client()
    with patch("bigas.resources.product.x_posts.endpoints._service", return_value=service):
        preview = client.get(f"/api/x-posts/hitl1?token={token}")
        assert preview.status_code == 200
        assert b"Approve and post" in preview.data
        assert b"Skip" in preview.data
        assert b"@demo" in preview.data
        assert b'<textarea' in preview.data
        assert b"Ship it" in preview.data
        # GET must not publish
        assert fake_x.threads == []

        bad = client.post("/api/x-posts/hitl1/approve?token=nope")
        assert bad.status_code == 403
        assert fake_x.threads == []

        empty = client.post(
            f"/api/x-posts/hitl1/approve?token={token}",
            data={"tweets": "   ", "account": "demo"},
        )
        assert empty.status_code == 400
        assert store.load("hitl1") is not None
        assert fake_x.threads == []

        missing = client.post(
            f"/api/x-posts/hitl1/approve?token={token}",
            data={"account": "demo"},
        )
        assert missing.status_code == 400
        assert store.load("hitl1") is not None
        assert fake_x.threads == []

        ok = client.post(
            f"/api/x-posts/hitl1/approve?token={token}",
            data={"tweets": "Edited and approved", "account": "demo"},
        )
        assert ok.status_code == 200
        assert b"Posted to X" in ok.data
        assert fake_x.threads == [("demo", ["Edited and approved"])]
        assert store.load("hitl1") is None

        store.save(
            "hitl2",
            {
                "id": "hitl2",
                "accounts": ["demo"],
                "tweets": ["Manual instead"],
                "created_at": datetime.now(timezone.utc).isoformat(),
            },
        )
        token2 = sign_draft_id("hitl2", secret="secret")
        declined = client.post(
            f"/api/x-posts/hitl2/decline?token={token2}",
            data={"account": "demo"},
        )
        assert declined.status_code == 200
        assert b"Draft skipped" in declined.data
        assert store.load("hitl2") is None
        assert len(fake_x.threads) == 1


class _BoomX(_FakeX):
    def post_thread(self, account, tweets):
        self.threads.append((account, tweets))
        raise RuntimeError("402 Payment Required")


def test_approve_deletes_draft_before_post_so_retry_cannot_duplicate():
    store = InMemoryDraftStore()
    fake_x = _BoomX()
    service = XPostsService(x_provider=fake_x, draft_store=store)
    store.save(
        "dup",
        {
            "id": "dup",
            "accounts": ["demo"],
            "tweets": ["Hello once"],
            "created_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    result = service.approve("dup")
    assert result["ok"] is False
    assert result["posted"] == []
    assert result["failed"][0]["account"] == "demo"
    assert "402" in result["failed"][0]["error"]
    assert store.load("dup") is None
    assert fake_x.threads == [("demo", ["Hello once"])]
    try:
        service.approve("dup")
        assert False, "expected missing draft"
    except XPostsError as e:
        assert "not found" in str(e).lower()
    assert fake_x.threads == [("demo", ["Hello once"])]


def test_approve_one_account_keeps_the_other():
    store = InMemoryDraftStore()
    fake_x = _FakeX()
    service = XPostsService(x_provider=fake_x, draft_store=store)
    store.save(
        "partial",
        {
            "id": "partial",
            "posts": [
                {"account": "first", "tweets": ["Hello first"]},
                {"account": "second", "tweets": ["Hello second"]},
            ],
            "created_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    result = service.approve("partial", account="first")
    assert result["ok"] is True
    assert result["remaining"] == ["second"]
    assert fake_x.threads == [("first", ["Hello first"])]
    leftover = store.load("partial")
    assert [p["account"] for p in leftover["posts"]] == ["second"]

    skipped = service.decline("partial", account="second")
    assert skipped["remaining"] == []
    assert store.load("partial") is None
    assert len(fake_x.threads) == 1


def test_approve_requires_account_when_multiple_pending():
    store = InMemoryDraftStore()
    service = XPostsService(x_provider=_FakeX(), draft_store=store)
    store.save(
        "multi",
        {
            "id": "multi",
            "posts": [
                {"account": "first", "tweets": ["A"]},
                {"account": "second", "tweets": ["B"]},
            ],
            "created_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    try:
        service.approve("multi")
        assert False, "expected choose-account error"
    except XPostsError as e:
        assert "choose which account" in str(e).lower()
    assert store.load("multi") is not None


def test_post_thread_partial_tweet_failure():
    calls = []

    class FailOnSecondClient:
        def create_tweet(self, **kwargs):
            calls.append(kwargs)
            if len(calls) == 2:
                raise RuntimeError("rate limited")
            return SimpleNamespace(data={"id": str(len(calls))})

    provider = XProvider(
        credentials={
            "demo": XAccountCredentials(
                account="demo",
                api_key="k",
                api_secret="s",
                access_token="t",
                access_secret="ts",
            )
        },
        client_factory=lambda _creds: FailOnSecondClient(),
    )
    try:
        provider.post_thread("demo", ["first", "second"])
        assert False, "expected partial failure"
    except Exception as e:
        from bigas.providers.notifications.x import XProviderPartialPostError

        assert isinstance(e, XProviderPartialPostError)
        assert e.posted_ids == ["1"]
    assert len(calls) == 2


def test_hitl_http_approve_one_of_two(monkeypatch):
    monkeypatch.setenv("X_POST_SIGNING_SECRET", "secret")
    store = InMemoryDraftStore()
    fake_x = _FakeX()
    service = XPostsService(x_provider=fake_x, draft_store=store)
    store.save(
        "two",
        {
            "id": "two",
            "posts": [
                {"account": "first", "tweets": ["Ship first"]},
                {"account": "second", "tweets": ["Ship second"]},
            ],
            "created_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    token = sign_draft_id("two", secret="secret")
    app = Flask(__name__)
    app.register_blueprint(x_posts_bp)
    app.config["TESTING"] = True
    client = app.test_client()
    with patch("bigas.resources.product.x_posts.endpoints._service", return_value=service):
        preview = client.get(f"/api/x-posts/two?token={token}")
        assert b"@first" in preview.data
        assert b"@second" in preview.data
        resp = client.post(
            f"/api/x-posts/two/approve?token={token}",
            data={"tweets": "Ship first", "account": "first"},
        )
    assert resp.status_code == 200
    assert b"Posted to @first" in resp.data
    assert b"@second" in resp.data
    assert b"Ship second" in resp.data
    assert fake_x.threads == [("first", ["Ship first"])]
    leftover = store.load("two")
    assert [p["account"] for p in leftover["posts"]] == ["second"]


def test_draft_posts_legacy_payload():
    posts = draft_posts(
        {"accounts": ["one", "two"], "tweets": ["Shared copy"]}
    )
    assert posts == [
        {"account": "one", "tweets": ["Shared copy"]},
        {"account": "two", "tweets": ["Shared copy"]},
    ]


def test_generate_unmapped_account_errors():
    store = InMemoryDraftStore()
    provider = XProvider(credentials=_creds("notaproduct"))
    service = XPostsService(x_provider=provider, draft_store=store)
    try:
        service.generate(days=7, dry_run=True)
        assert False, "expected unmapped error"
    except XPostsError as e:
        assert "mapped" in str(e).lower()


def test_generate_uses_board_done_tickets(monkeypatch):
    monkeypatch.setenv("X_POST_SIGNING_SECRET", "secret")
    store = InMemoryDraftStore()
    provider = XProvider(credentials=_creds("bigasmyaiteam"))
    llm = SimpleNamespace(
        complete=lambda **_kwargs: json.dumps(
            {
                "newsworthy": [],
                "skip": True,
                "reason": "No newsworthy user-facing changes this period.",
                "tweets": [],
            }
        )
    )
    service = XPostsService(x_provider=provider, draft_store=store)
    service._llm = llm
    service._model = "test-model"
    done = [
        {
            "key": "BIG-19",
            "project_key": "BIG",
            "summary": "Build ticket pipeline into chat UI",
            "source": "board",
            "sources": ["board"],
        }
    ]
    with patch(
        "bigas.resources.product.x_posts.service.fetch_commits_for_projects",
        return_value={"by_project": {}, "stats": {"BIG": {"total": 0}}, "errors": []},
    ), patch(
        "bigas.resources.product.x_posts.service.format_commits_for_prompt",
        return_value="(No git commit activity fetched.)",
    ), patch(
        "bigas.resources.product.x_posts.service.project_repo_map_from_env",
        return_value={"BIG": "mckort/bigas"},
    ), _patch_done(done):
        result = service.generate(days=7, dry_run=True)
    assert result["skip"] is False
    assert result["posts"][0]["done_tickets"] == ["BIG-19"]
    assert "chat UI" in result["tweets"][0]
    assert "BIG-19" not in result["tweets"][0]


def test_generate_writes_separate_posts_per_account(monkeypatch):
    monkeypatch.setenv("X_POST_SIGNING_SECRET", "secret")
    store = InMemoryDraftStore()
    provider = XProvider(credentials=_creds("bigasmyaiteam", "vcfieldassistan"))

    def complete(**kwargs):
        text = kwargs["messages"][1]["content"]
        if "VC Field Assistant" in text:
            return json.dumps(
                {
                    "newsworthy": ["Pipeline column"],
                    "skip": False,
                    "reason": "",
                    "tweets": ["VC Field Assistant now has a pending rejection column."],
                }
            )
        return json.dumps(
            {
                "newsworthy": ["Dark mode"],
                "skip": False,
                "reason": "",
                "tweets": ["Bigas got a visual upgrade with dark mode."],
            }
        )

    service = XPostsService(x_provider=provider, draft_store=store)
    service._llm = SimpleNamespace(complete=complete)
    service._model = "test-model"
    with patch(
        "bigas.resources.product.x_posts.service.fetch_commits_for_projects",
        return_value={"by_project": {}, "stats": {}, "errors": []},
    ), patch(
        "bigas.resources.product.x_posts.service.format_commits_for_prompt",
        return_value="- tweak",
    ), patch(
        "bigas.resources.product.x_posts.service.project_repo_map_from_env",
        return_value={"BIG": "mckort/bigas", "VFA": "mckort/vcfieldassistant"},
    ), _patch_done():
        result = service.generate(days=7, dry_run=True)
    by_account = {p["account"]: p for p in result["posts"]}
    assert by_account["bigasmyaiteam"]["tweets"] == [
        "Bigas got a visual upgrade with dark mode."
    ]
    assert by_account["vcfieldassistan"]["tweets"] == [
        "VC Field Assistant now has a pending rejection column."
    ]


def test_cleanup_expired_drafts_keeps_fresh_ones():
    store = InMemoryDraftStore()
    service = XPostsService(x_provider=_FakeX(), draft_store=store)
    store.save(
        "old",
        {
            "id": "old",
            "created_at": (datetime.now(timezone.utc) - timedelta(hours=49)).isoformat(),
        },
    )
    store.save(
        "fresh",
        {
            "id": "fresh",
            "created_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    assert service.cleanup_expired_drafts() == 1
    assert store.load("old") is None
    assert store.load("fresh") is not None


def test_gcs_cleanup_expired_uses_blob_age():
    now = datetime.now(timezone.utc)

    class FakeBlob:
        def __init__(self, name, time_created):
            self.name = name
            self.time_created = time_created
            self.deleted = False

        def delete(self):
            self.deleted = True

    old = FakeBlob("x_drafts/old.json", now - timedelta(hours=72))
    fresh = FakeBlob("x_drafts/fresh.json", now - timedelta(hours=1))

    class FakeBucket:
        def list_blobs(self, prefix=""):
            return [old, fresh]

    store = GcsDraftStore(bucket=FakeBucket())
    assert store.cleanup_expired(ttl_hours=48) == 1
    assert old.deleted is True
    assert fresh.deleted is False


def test_generate_weekly_x_post_posts_to_product_chat(monkeypatch):
    from bigas.resources.product.endpoints import product_bp

    app = Flask(__name__)
    app.register_blueprint(product_bp)
    client = app.test_client()
    posted = {}

    def fake_generate(**_kwargs):
        return {
            "ok": True,
            "skip": False,
            "tweets": ["Shipped weekly X drafts"],
            "accounts": ["bigasmyaiteam"],
            "review_url": "https://bigas.example/api/x-posts/d1?token=abc",
            "expires_hours": 48,
        }

    def fake_post(agent_id, content, **kwargs):
        posted["agent_id"] = agent_id
        posted["content"] = content
        posted["metadata"] = kwargs.get("metadata")
        return {"message_id": "m1", "thread_id": "product-thread"}

    monkeypatch.delenv("DISCORD_WEBHOOK_URL_MARKETING", raising=False)
    monkeypatch.setattr(
        "bigas.resources.product.endpoints.XPostsService.generate",
        lambda self, **kwargs: fake_generate(**kwargs),
    )
    monkeypatch.setattr(
        "bigas.resources.product.endpoints.post_to_agent_thread",
        fake_post,
    )

    resp = client.post("/mcp/tools/generate_weekly_x_post", json={"days": 7})
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["posted_to_chat"] is True
    assert data["chat_thread_id"] == "product-thread"
    assert posted["agent_id"] == "product"
    assert "Approve" in posted["content"]


def test_generate_weekly_x_post_can_skip_chat(monkeypatch):
    from bigas.resources.product.endpoints import product_bp

    app = Flask(__name__)
    app.register_blueprint(product_bp)
    client = app.test_client()
    called = []

    monkeypatch.delenv("DISCORD_WEBHOOK_URL_MARKETING", raising=False)
    monkeypatch.setattr(
        "bigas.resources.product.endpoints.XPostsService.generate",
        lambda self, **kwargs: {"ok": True, "skip": True, "reason": "quiet week", "tweets": []},
    )
    monkeypatch.setattr(
        "bigas.resources.product.endpoints.post_to_agent_thread",
        lambda *a, **k: called.append(True),
    )

    resp = client.post(
        "/mcp/tools/generate_weekly_x_post",
        json={"days": 7, "post_to_chat": False},
    )
    assert resp.status_code == 200
    assert resp.get_json()["posted_to_chat"] is False
    assert called == []


def test_progress_updates_posts_to_product_chat(monkeypatch):
    from bigas.resources.product.endpoints import product_bp

    app = Flask(__name__)
    app.register_blueprint(product_bp)
    client = app.test_client()
    posted = {}

    class FakeService:
        def run(self, **kwargs):
            return {"message": "Shipped 3 cards this week", "days": 7}

    monkeypatch.delenv("DISCORD_WEBHOOK_URL_PRODUCT", raising=False)
    monkeypatch.setattr("bigas.resources.product.endpoints.ProgressUpdatesService", FakeService)
    monkeypatch.setattr(
        "bigas.resources.product.endpoints.post_to_agent_thread",
        lambda agent_id, content, **kwargs: posted.update(
            {"agent_id": agent_id, "content": content, "metadata": kwargs.get("metadata")}
        )
        or {"message_id": "m1", "thread_id": "product-thread"},
    )

    resp = client.post("/mcp/tools/progress_updates", json={"days": 7})
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["posted_to_chat"] is True
    assert data["chat_thread_id"] == "product-thread"
    assert posted["agent_id"] == "product"
    assert "Shipped 3 cards" in posted["content"]


def test_progress_updates_can_skip_chat(monkeypatch):
    from bigas.resources.product.endpoints import product_bp

    app = Flask(__name__)
    app.register_blueprint(product_bp)
    client = app.test_client()
    called = []

    class FakeService:
        def run(self, **kwargs):
            return {"message": "Shipped 3 cards this week", "days": 7}

    monkeypatch.delenv("DISCORD_WEBHOOK_URL_PRODUCT", raising=False)
    monkeypatch.setattr("bigas.resources.product.endpoints.ProgressUpdatesService", FakeService)
    monkeypatch.setattr(
        "bigas.resources.product.endpoints.post_to_agent_thread",
        lambda *a, **k: called.append(True),
    )

    resp = client.post(
        "/mcp/tools/progress_updates",
        json={"days": 7, "post_to_chat": False},
    )
    assert resp.status_code == 200
    assert resp.get_json()["posted_to_chat"] is False
    assert called == []
