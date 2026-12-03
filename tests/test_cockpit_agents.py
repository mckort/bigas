"""Cockpit agent-type averages (time + cost)."""
from __future__ import annotations

from bigas.cockpit_agents import build_agent_status
from bigas.providers.usage.cursor import _cursor_feature_for_name


def test_cursor_feature_splits_implement_and_autofix():
    assert _cursor_feature_for_name("Bigas autofix mckort/bigas#12 (1/3)") == "cto_autofix"
    assert _cursor_feature_for_name("Bigas implement BIG-12 Fix the thing") == "cto_implement"
    assert _cursor_feature_for_name("Random cloud agent") is None


def test_build_agent_status_joins_cost_and_implement_cycle():
    rows = build_agent_status(
        feature_costs={
            "jira_research": 1.5,
            "jira_design": 0.8,
            "cto_implement": 12.0,
            "cto_autofix": 4.0,
            "cto_pr_review": 2.25,
        },
        feature_calls={
            "jira_research": 3,
            "cto_implement": 2,
            "cto_autofix": 4,
            "cto_pr_review": 5,
        },
        feature_avg_hours={
            "jira_research": 0.05,
            "jira_design": 0.08,
            "cto_autofix": 0.4,
            "cto_pr_review": 0.02,
        },
        avg_hours_to_pr=4.5,
        avg_hours_to_merge=18.0,
        cycle_sample_count=6,
        cycle_pr_sample_count=6,
    )
    by_id = {row["id"]: row for row in rows}
    assert list(by_id) == ["research", "design", "implement", "autofix", "pr_review"]
    assert by_id["research"]["cost_usd"] == 1.5
    assert by_id["research"]["cost_per_call"] == 0.5
    assert by_id["research"]["avg_hours"] == 0.05
    assert by_id["research"]["avg_hours_to_merge"] is None
    assert by_id["design"]["avg_hours"] == 0.08
    assert by_id["autofix"]["avg_hours"] == 0.4
    assert by_id["pr_review"]["avg_hours"] == 0.02
    assert by_id["implement"]["cost_usd"] == 12.0
    assert by_id["implement"]["avg_hours"] is None
    assert by_id["implement"]["avg_hours_to_pr"] == 4.5
    assert by_id["implement"]["avg_hours_to_merge"] == 18.0
    assert by_id["implement"]["cycle_sample_count"] == 6
    assert by_id["implement"]["budget_usd"] is None


def test_build_agent_status_safe_cycle_counts():
    rows = build_agent_status(
        cycle_sample_count="6",
        cycle_pr_sample_count=4.0,
    )
    by_id = {row["id"]: row for row in rows}
    assert by_id["implement"]["cycle_sample_count"] == 6
    assert by_id["implement"]["cycle_pr_sample_count"] == 4
    assert by_id["research"]["cycle_sample_count"] is None

    zero = build_agent_status(cycle_sample_count=0, cycle_pr_sample_count=0)
    implement = {row["id"]: row for row in zero}["implement"]
    assert implement["cycle_sample_count"] == 0
    assert implement["cycle_pr_sample_count"] == 0

    bad = build_agent_status(
        cycle_sample_count="nope",
        cycle_pr_sample_count={"n": 1},
    )
    implement = {row["id"]: row for row in bad}["implement"]
    assert implement["cycle_sample_count"] is None
    assert implement["cycle_pr_sample_count"] is None

    flags = build_agent_status(
        cycle_sample_count=True,
        cycle_pr_sample_count=False,
    )
    implement = {row["id"]: row for row in flags}["implement"]
    assert implement["cycle_sample_count"] is None
    assert implement["cycle_pr_sample_count"] is None


def test_build_agent_status_accepts_budget_map():
    rows = build_agent_status(
        feature_costs={"cto_implement": 3.0},
        budgets={"implement": 100, "autofix": 50},
    )
    by_id = {row["id"]: row for row in rows}
    assert by_id["implement"]["budget_usd"] == 100.0
    assert by_id["autofix"]["budget_usd"] == 50.0
    assert by_id["research"]["budget_usd"] is None
