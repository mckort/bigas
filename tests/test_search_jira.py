"""Unit tests for search_jira MCP tool (no network)."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("GA4_PROPERTY_ID", "test-property")
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("CHAT_ENABLED", "true")
os.environ.setdefault("CHAT_STORAGE_MODE", "memory")
os.environ.setdefault("CHAT_AUTH_MODE", "dev")
os.environ.setdefault("CHAT_DEV_TOKEN", "test-dev-token")

from bigas.resources.product.search_jira.service import (
    SearchJiraError,
    SearchJiraService,
    extract_jql_project_keys,
    scope_jql_to_portfolio,
)


def test_parse_internal_filters_stops_at_and():
    from bigas.resources.product.search_jira.internal import parse_internal_filters

    filters = parse_internal_filters(
        'project = VFA AND statusCategory = Done AND text ~ "news"'
    )
    assert filters["project_keys"] == ["VFA"]
    assert filters["status_category"].lower() == "done"
    assert filters["text"] == "news"


def test_parse_internal_filters_keeps_quoted_actor_names():
    from bigas.resources.product.search_jira.internal import parse_internal_filters

    filters = parse_internal_filters(
        'project = BIG AND assignee = "Marcus Aurelius" AND reporter = \'Chief of Staff\''
    )
    assert filters["assignee"] == "Marcus Aurelius"
    assert filters["reporter"] == "Chief of Staff"
    bare = parse_internal_filters("assignee = grok AND reporter = marcus")
    assert bare["assignee"] == "grok"
    assert bare["reporter"] == "marcus"


def test_extract_jql_project_keys():
    assert extract_jql_project_keys('project = VFA AND type = Bug') == ["VFA"]
    assert extract_jql_project_keys('project in (VFA, WAYW)') == ["VFA", "WAYW"]
    assert extract_jql_project_keys("project in ('BIG', \"GPWW\")") == ["BIG", "GPWW"]
    assert extract_jql_project_keys('project = "GPW-PROD" AND statusCategory != Done') == [
        "GPW-PROD"
    ]
    assert extract_jql_project_keys("project = GPW-PROD AND type = Bug") == ["GPW-PROD"]
    assert extract_jql_project_keys("type = Bug") == []


def test_scope_jql_wraps_without_project():
    jql = scope_jql_to_portfolio(
        'type = Bug AND text ~ "Stripe"',
        allowed=["VFA", "WAYW"],
    )
    assert jql == '(type = Bug AND text ~ "Stripe") AND project in (VFA, WAYW)'


def test_scope_jql_preserves_order_by():
    jql = scope_jql_to_portfolio("type = Bug ORDER BY created DESC", allowed=["VFA"])
    assert jql == "(type = Bug) AND project in (VFA) ORDER BY created DESC"


def test_scope_jql_keeps_allowed_project():
    assert (
        scope_jql_to_portfolio("project = VFA AND type = Bug", allowed=["VFA", "WAYW"])
        == "(project = VFA AND type = Bug) AND project in (VFA)"
    )


def test_scope_jql_hyphenated_project():
    jql = scope_jql_to_portfolio(
        'project = "GPW-PROD" AND statusCategory != Done',
        allowed=["VFA", "GPW-PROD"],
    )
    assert "GPW-PROD" in jql
    assert "GPW)" not in jql


def test_scope_jql_project_key_argument():
    jql = scope_jql_to_portfolio(
        "statusCategory != Done",
        allowed=["VFA", "GPW-PROD"],
        project_key="GPW-PROD",
    )
    assert jql == "(statusCategory != Done) AND project in (GPW-PROD)"


def test_scope_jql_project_key_conflicts_with_jql():
    with pytest.raises(SearchJiraError, match="conflicts"):
        scope_jql_to_portfolio(
            'project = "GPW-PROD" AND status = Open',
            allowed=["VFA", "BIG"],
            project_key="BIG",
        )


def test_scope_jql_rejects_unknown_project():
    with pytest.raises(SearchJiraError, match=r"outside the portfolio.*Allowed: VFA") as exc:
        scope_jql_to_portfolio("project = SECRET AND type = Bug", allowed=["VFA"])
    assert "SECRET" in str(exc.value)


def test_scope_jql_requires_query():
    with pytest.raises(SearchJiraError, match="jql is required"):
        scope_jql_to_portfolio("  ", allowed=["VFA"])


def test_search_jira_internal_board(monkeypatch):
    from datetime import datetime, timezone

    from bigas.tickets.store import MemoryTicketStore

    store = MemoryTicketStore()
    board = store.create_board("u1", name="VFA Board", project_key="VFA")
    done = store.create_ticket(board["board_id"], title="News tab", description="weekly company news")
    store.update_ticket(done["ticket_id"], status="Done")
    open_ticket = store.create_ticket(board["board_id"], title="Pending rejection column")
    monkeypatch.setattr("bigas.tickets.config.use_internal_board", lambda: True)
    monkeypatch.setattr(
        "bigas.resources.product.search_jira.internal.get_ticket_store",
        lambda: store,
    )
    monkeypatch.setattr(
        "bigas.resources.product.search_jira.service.allowed_project_keys",
        lambda: ["VFA", "WAYW"],
    )
    result = SearchJiraService().search(
        jql='project = VFA AND statusCategory = Done AND text ~ "news"',
        max_results=10,
    )
    assert result["ok"] is True
    assert result["source"] == "internal_board"
    assert result["count"] == 1
    assert result["issues"][0]["key"] == done["key"]
    assert result["issues"][0]["summary"] == "News tab"
    skipped = SearchJiraService().search(jql="project = VFA AND status = \"To Do\"")
    assert skipped["issues"][0]["key"] == open_ticket["key"]
    dated = SearchJiraService().search(
        jql=f'project = VFA AND updated >= {datetime.now(timezone.utc).strftime("%Y-%m-%d")}'
    )
    assert dated["count"] >= 1


def test_search_jira_internal_board_project_key_scopes(monkeypatch):
    from bigas.tickets.store import MemoryTicketStore

    store = MemoryTicketStore()
    vfa_board = store.create_board("u1", name="VFA Board", project_key="VFA")
    gpw_board = store.create_board("u2", name="GPW Prod", project_key="GPW-PROD")
    vfa_ticket = store.create_ticket(vfa_board["board_id"], title="VFA only")
    gpw_ticket = store.create_ticket(gpw_board["board_id"], title="GPW prod only")
    monkeypatch.setattr("bigas.tickets.config.use_internal_board", lambda: True)
    monkeypatch.setattr(
        "bigas.resources.product.search_jira.internal.get_ticket_store",
        lambda: store,
    )
    monkeypatch.setattr(
        "bigas.resources.product.search_jira.service.allowed_project_keys",
        lambda: ["VFA", "GPW-PROD"],
    )
    result = SearchJiraService().search(
        jql="statusCategory != Done",
        project_key="GPW-PROD",
        max_results=25,
    )
    keys = {row["key"] for row in result["issues"]}
    assert gpw_ticket["key"] in keys
    assert vfa_ticket["key"] not in keys


def test_search_jira_returns_compact_issues(monkeypatch):
    captured = {}

    class FakeClient:
        def __init__(self, config):
            self._config = config

        def search_jql(self, *, jql, fields=None, max_results_per_page=25, max_pages=1):
            captured["jql"] = jql
            captured["max_results"] = max_results_per_page
            return [
                {
                    "key": "VFA-1",
                    "fields": {
                        "summary": "Stripe webhook",
                        "issuetype": {"name": "Bug"},
                        "status": {"name": "To Do"},
                        "project": {"key": "VFA"},
                    },
                }
            ]

    monkeypatch.setattr("bigas.tickets.config.use_internal_board", lambda: False)
    monkeypatch.setattr(
        "bigas.resources.product.search_jira.service.JiraClient",
        FakeClient,
    )
    monkeypatch.setattr(
        "bigas.resources.product.search_jira.service.JiraConfig",
        type(
            "C",
            (),
            {
                "from_env": staticmethod(
                    lambda: type("Cfg", (), {"base_url": "https://example.atlassian.net"})()
                )
            },
        )(),
    )
    monkeypatch.setattr(
        "bigas.resources.product.search_jira.service.allowed_project_keys",
        lambda: ["VFA", "WAYW"],
    )

    result = SearchJiraService().search(
        jql='type = Bug AND text ~ "Stripe"',
        max_results=10,
    )
    assert result["ok"] is True
    assert result["count"] == 1
    assert result["issues"][0]["key"] == "VFA-1"
    assert result["issues"][0]["summary"] == "Stripe webhook"
    assert "project in (VFA, WAYW)" in captured["jql"]
    assert captured["max_results"] == 10


def test_search_jira_clamps_max_results(monkeypatch):
    captured = {}

    class FakeClient:
        def __init__(self, config):
            self._config = config

        def search_jql(self, *, jql, fields=None, max_results_per_page=25, max_pages=1):
            captured["max_results"] = max_results_per_page
            return []

    monkeypatch.setattr("bigas.tickets.config.use_internal_board", lambda: False)
    monkeypatch.setattr(
        "bigas.resources.product.search_jira.service.JiraClient",
        FakeClient,
    )
    monkeypatch.setattr(
        "bigas.resources.product.search_jira.service.JiraConfig",
        type(
            "C",
            (),
            {
                "from_env": staticmethod(
                    lambda: type("Cfg", (), {"base_url": "https://example.atlassian.net"})()
                )
            },
        )(),
    )
    monkeypatch.setattr(
        "bigas.resources.product.search_jira.service.allowed_project_keys",
        lambda: ["VFA"],
    )
    result = SearchJiraService().search(jql="type = Bug", max_results=999)
    assert result["ok"] is True
    assert result["issues"] == []
    assert captured["max_results"] == 50


def test_search_jira_appends_assignee_and_reporter(monkeypatch):
    captured = {}

    class FakeClient:
        def __init__(self, config):
            self._config = config

        def search_jql(self, *, jql, fields=None, max_results_per_page=25, max_pages=1):
            captured["jql"] = jql
            return []

    monkeypatch.setattr("bigas.tickets.config.use_internal_board", lambda: False)
    monkeypatch.setattr(
        "bigas.resources.product.search_jira.service.JiraClient",
        FakeClient,
    )
    monkeypatch.setattr(
        "bigas.resources.product.search_jira.service.JiraConfig",
        type(
            "C",
            (),
            {
                "from_env": staticmethod(
                    lambda: type("Cfg", (), {"base_url": "https://example.atlassian.net"})()
                )
            },
        )(),
    )
    monkeypatch.setattr(
        "bigas.resources.product.search_jira.service.allowed_project_keys",
        lambda: ["VFA"],
    )
    result = SearchJiraService().search(
        jql="type = Bug ORDER BY created DESC",
        assignee='Marcus Aurelius',
        reporter='Chief of Staff',
    )
    assert result["ok"] is True
    jql = captured["jql"]
    assert 'assignee = "Marcus Aurelius"' in jql
    assert 'reporter = "Chief of Staff"' in jql
    assert jql.endswith("ORDER BY created DESC")
    assert "project in (VFA)" in jql

    SearchJiraService().search(
        jql="type = Bug",
        assignee='Say "hi"',
        reporter="   ",
    )
    quoted = captured["jql"]
    assert 'assignee = "Say \\"hi\\""' in quoted
    assert "reporter" not in quoted
