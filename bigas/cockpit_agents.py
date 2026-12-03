"""Cockpit agent-type status: average time + cost (and budget slot).

Agent *types* here are the board AI stages and CTO helpers — Research, Design,
Implement, Autofix, PR review — not individual gateway keys. Per-card cost is
noisy; averages over the last 7 days are the signal.

Time:
- Implement uses BIG-239 cycle stamps (hours to PR / merge).
- Research / Design use stage stamps when present, else usage run duration.
- Autofix / PR review use average usage-event duration (Cursor ``durationMs``
  or LLM wall clock).

Cost comes from usage features. ``budget_usd`` stays null until BIG-233
per-agent budgets land.
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence

# Stable order for the Cockpit table.
AGENT_TYPES: Sequence[Dict[str, Any]] = (
    {
        "id": "research",
        "label": "Research",
        "features": ("jira_research",),
        "cycle": False,
    },
    {
        "id": "design",
        "label": "Design",
        "features": ("jira_design",),
        "cycle": False,
    },
    {
        "id": "implement",
        "label": "Implement",
        "features": ("cto_implement",),
        "cycle": True,
    },
    {
        "id": "autofix",
        "label": "Autofix",
        "features": ("cto_autofix",),
        "cycle": False,
    },
    {
        "id": "pr_review",
        "label": "PR review",
        "features": ("cto_pr_review",),
        "cycle": False,
    },
)


def _num(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return round(float(value), 4)
    except (TypeError, ValueError):
        return None


def _calls(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def _count(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _avg_hours_for_features(
    features: Sequence[str],
    feature_avg_hours: Mapping[str, Any],
) -> Optional[float]:
    values: List[float] = []
    for feature in features:
        hours = _num(feature_avg_hours.get(feature))
        if hours is not None and hours >= 0:
            values.append(hours)
    if not values:
        return None
    return round(sum(values) / len(values), 4)


def build_agent_status(
    *,
    feature_costs: Optional[Mapping[str, Any]] = None,
    feature_calls: Optional[Mapping[str, Any]] = None,
    feature_avg_hours: Optional[Mapping[str, Any]] = None,
    avg_hours_to_pr: Optional[float] = None,
    avg_hours_to_merge: Optional[float] = None,
    cycle_sample_count: Optional[int] = None,
    cycle_pr_sample_count: Optional[int] = None,
    budgets: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """One row per agent type for Cockpit.

    ``budgets`` is optional ``{agent_id: usd}`` from BIG-233 when available.
    ``feature_avg_hours`` maps usage feature → average run hours.
    """
    costs = feature_costs if isinstance(feature_costs, Mapping) else {}
    calls = feature_calls if isinstance(feature_calls, Mapping) else {}
    avg_hours_map = feature_avg_hours if isinstance(feature_avg_hours, Mapping) else {}
    budget_map = budgets if isinstance(budgets, Mapping) else {}
    rows: List[Dict[str, Any]] = []
    for spec in AGENT_TYPES:
        cost_total = 0.0
        call_total = 0
        matched_cost = False
        for feature in spec["features"]:
            amount = _num(costs.get(feature))
            if amount is not None:
                cost_total += amount
                matched_cost = True
            n = _calls(calls.get(feature))
            if n is not None:
                call_total += n
        cost_usd = round(cost_total, 2) if matched_cost else None
        calls_n = call_total or None
        per_call = None
        if cost_usd is not None and calls_n:
            per_call = round(cost_usd / calls_n, 4)
        budget = _num(budget_map.get(spec["id"]))
        row: Dict[str, Any] = {
            "id": spec["id"],
            "label": spec["label"],
            "cost_usd": cost_usd,
            "calls": calls_n,
            "cost_per_call": per_call,
            "budget_usd": budget,
            "avg_hours": None,
            "avg_hours_to_pr": None,
            "avg_hours_to_merge": None,
            "cycle_sample_count": None,
            "cycle_pr_sample_count": None,
        }
        if spec.get("cycle"):
            row["avg_hours_to_pr"] = _num(avg_hours_to_pr)
            row["avg_hours_to_merge"] = _num(avg_hours_to_merge)
            row["cycle_sample_count"] = _count(cycle_sample_count)
            row["cycle_pr_sample_count"] = _count(cycle_pr_sample_count)
        else:
            row["avg_hours"] = _avg_hours_for_features(spec["features"], avg_hours_map)
        rows.append(row)
    return rows
