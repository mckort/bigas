"""OKR plan: concrete work items, no KR clones, no GA4 wiring tickets."""

from __future__ import annotations

import json

from bigas.okr.plan import (
    _normalize_plan_tasks,
    already_in_evidence,
    apply_current_updates,
    ensure_plan_markdown_structure,
    enrich_task_proposal_scoring,
    heuristic_ga4_currents,
    is_duplicate_work,
    is_mechanical_okr_task,
    okr_plan_system,
    plan_includes_funnel_sections,
    proposal_impact_score,
    render_funnel_plan_markdown,
    run_okr_plan,
    sort_proposals_by_impact,
    titles_are_same_work,
)


class _FakeLlm:
    def __init__(self, payload, captured=None):
        self._payload = payload
        self.captured = captured if captured is not None else {}

    def complete(self, messages, **kwargs):
        self.captured["messages"] = messages
        self.captured["kwargs"] = kwargs
        return self._payload


def test_normalize_plan_tasks_accepts_existing_key_gate():
    krs = [{"id": "kr-abc", "title": "Increase add-to-cart from 1 to 3"}]
    tasks = _normalize_plan_tasks(
        [
            {
                "title": "Approve landing copy",
                "description": "Human gate blocking add-to-cart improvements.",
                "kr_id": "kr-abc",
                "ai_doable": False,
                "existing_key": "gpww-36",
            }
        ],
        key_results=krs,
        existing_titles=set(),
    )
    assert len(tasks) == 1
    assert tasks[0]["existing_key"] == "GPWW-36"
    assert tasks[0]["ai_doable"] is False


def test_normalize_plan_tasks_deduplicates_existing_key_gates():
    krs = [{"id": "kr-abc", "title": "Increase add-to-cart from 1 to 3"}]
    gate = {
        "title": "Approve landing copy",
        "description": "Human gate blocking add-to-cart improvements.",
        "kr_id": "kr-abc",
        "ai_doable": False,
        "existing_key": "GPWW-36",
    }
    tasks = _normalize_plan_tasks([gate, dict(gate)], key_results=krs, existing_titles=set())
    assert len(tasks) == 1


def test_plan_prompt_forbids_kr_clones_and_wiring():
    text = okr_plan_system().lower()
    assert "turn a kr into a ticket" in text
    assert "wire weekly" in text
    assert "do not invent currents" in text
    assert "ai_doable" in text
    assert "bottleneck" in text
    assert "ranked proposals" in text
    assert "metadata only" in text or "label only" in text
    assert "expected_effect" in text
    assert "confidence" in text


def test_plan_prompt_scores_by_impact_not_ai_doable():
    text = okr_plan_system().lower()
    assert "expected_effect" in text and "confidence" in text and "effort" in text
    assert "rank" in text
    assert "not" in text and "filter" in text or "never use" in text


def test_proposal_impact_score_and_ranking():
    high_human = {
        "title": "Launch LinkedIn ads for wholesale kits",
        "description": "Paid social test.",
        "kr_id": "kr-sess",
        "funnel_step": "traffic",
        "expected_effect": 300,
        "confidence": 0.7,
        "effort": 3,
        "execution_mode": "needs Marcus",
        "ai_doable": False,
    }
    low_cta = {
        "title": "Add homepage CTA banner for samples",
        "description": "Small tweak.",
        "kr_id": "kr-sess",
        "funnel_step": "store_visit",
        "expected_effect": 5,
        "confidence": 0.4,
        "effort": 1,
        "ai_doable": True,
    }
    ranked = sort_proposals_by_impact([low_cta, high_human])
    assert ranked[0]["title"].startswith("Launch LinkedIn")
    assert ranked[0]["execution_mode"].startswith("needs ")
    assert proposal_impact_score(300, 0.7, 3) > proposal_impact_score(5, 0.4, 1)


def test_traffic_bottleneck_fixture_not_cta_only():
    """When traffic is starved, ranked work must include acquisition, not only CTA tweaks."""
    krs = [{"id": "kr-sess", "title": "Increase website sessions from 12 to 500"}]
    tasks = _normalize_plan_tasks(
        [
            {
                "title": "Add hero CTA banner on homepage",
                "description": "Copy tweak.",
                "kr_id": "kr-sess",
                "funnel_step": "store_visit",
                "expected_effect": 3,
                "confidence": 0.3,
                "effort": 1,
                "ai_doable": True,
            },
            {
                "title": "Launch cold email outreach to 50 wholesale leads",
                "description": "Top-of-funnel.",
                "kr_id": "kr-sess",
                "funnel_step": "traffic",
                "expected_effect": 80,
                "confidence": 0.55,
                "effort": 4,
                "execution_mode": "needs Marcus",
                "ai_doable": False,
            },
            {
                "title": "Start Google Ads search campaign for kit keywords",
                "description": "Paid search.",
                "kr_id": "kr-sess",
                "funnel_step": "traffic",
                "expected_effect": 120,
                "confidence": 0.5,
                "effort": 3,
                "execution_mode": "needs Marcus",
                "ai_doable": False,
            },
        ],
        key_results=krs,
        existing_titles=set(),
    )
    assert "cold email" in tasks[0]["title"].lower() or "google ads" in tasks[0]["title"].lower()
    md = ensure_plan_markdown_structure(
        "",
        tasks,
        funnel_diagnosis={
            "bottleneck": "traffic",
            "stages": [{"step": "traffic", "metric": "sessions", "value": 12, "note": "GA4"}],
        },
    )
    assert plan_includes_funnel_sections(md)
    assert "traffic" in md.lower()


def test_normalize_plan_tasks_ranks_before_limits():
    krs = [
        {"id": "kr-a", "title": "KR A", "metric": "sessions", "source": "manual"},
        {"id": "kr-b", "title": "KR B", "metric": "orders", "source": "manual"},
    ]
    raw = [
        {
            "title": f"Early low {i}",
            "description": f"Small effect {i}.",
            "kr_id": "kr-a",
            "expected_effect": 1,
            "confidence": 0.2,
            "effort": 5,
            "ai_doable": True,
        }
        for i in range(3)
    ]
    raw.append(
        {
            "title": "Late high impact",
            "description": "Large effect on the bottleneck.",
            "kr_id": "kr-a",
            "expected_effect": 400,
            "confidence": 0.9,
            "effort": 1,
            "ai_doable": True,
        }
    )
    raw.append(
        {
            "title": "Other KR high impact",
            "description": "Also large, on the other KR.",
            "kr_id": "kr-b",
            "expected_effect": 200,
            "confidence": 0.8,
            "effort": 1,
            "ai_doable": True,
        }
    )
    tasks = _normalize_plan_tasks(raw, key_results=krs, existing_titles=set(), max_total=2)
    assert [task["title"] for task in tasks] == ["Late high impact", "Other KR high impact"]


def test_placeholder_existing_key_stays_ai_doable():
    krs = [{"id": "kr-a", "title": "KR A", "metric": "sessions", "source": "manual"}]
    tasks = _normalize_plan_tasks(
        [
            {
                "title": "Publish a wholesale page",
                "description": "Give buyers a page that can convert.",
                "kr_id": "kr-a",
                "ai_doable": True,
                "existing_key": "None",
            }
        ],
        key_results=krs,
        existing_titles=set(),
    )
    assert len(tasks) == 1
    assert "existing_key" not in tasks[0]
    assert tasks[0]["ai_doable"] is True
    assert tasks[0]["execution_mode"] == "ai_doable"


def test_confidence_percentage_is_clamped_and_stable():
    base = {"title": "Ads", "expected_effect": 10, "effort": 2, "ai_doable": True}
    percent = enrich_task_proposal_scoring({**base, "confidence": 80})
    again = enrich_task_proposal_scoring(percent)
    assert percent["confidence"] == 0.8
    assert again["confidence"] == 0.8
    assert again["impact_score"] == percent["impact_score"]
    rubric = enrich_task_proposal_scoring({**base, "confidence": 4})
    assert rubric["confidence"] == 0.8
    assert enrich_task_proposal_scoring(rubric)["confidence"] == 0.8


def test_non_finite_metrics_do_not_break_ranking():
    scored = enrich_task_proposal_scoring(
        {
            "title": "Broken",
            "expected_effect": float("inf"),
            "confidence": 0.0,
            "effort": 1,
            "ai_doable": True,
        }
    )
    assert scored["expected_effect"] == 0.0
    assert scored["impact_score"] == 0.0
    ranked = sort_proposals_by_impact(
        [
            scored,
            {"title": "Real", "expected_effect": 2, "confidence": 0.5, "effort": 1, "ai_doable": True},
        ]
    )
    assert ranked[0]["title"] == "Real"


def test_ranked_table_escapes_pipes_and_newlines():
    md = render_funnel_plan_markdown(
        None,
        [
            {
                "title": "Line one\nLine | two",
                "predicted_effect": "up\n| down",
                "funnel_step": "traffic",
                "expected_effect": 1,
                "confidence": 0.5,
                "effort": 1,
                "ai_doable": True,
            }
        ],
    )
    assert "## Funnel diagnosis" not in md
    assert "Line one Line \\| two" in md
    assert "up \\| down" in md
    data_rows = [line for line in md.splitlines() if line.startswith("| ") and not line.startswith("| Rank") and not line.startswith("| ---")]
    assert len(data_rows) == 1


def test_empty_funnel_diagnosis_is_omitted_and_idempotent():
    tasks = [
        {
            "title": "Ship the page",
            "description": "Publish it.",
            "kr_id": "kr",
            "ai_doable": True,
            "expected_effect": 2,
            "confidence": 0.5,
            "effort": 1,
        }
    ]
    once = ensure_plan_markdown_structure("", tasks, funnel_diagnosis={"stages": [], "bottleneck": ""})
    twice = ensure_plan_markdown_structure(once, tasks)
    assert "## Funnel diagnosis" not in once
    assert once.count("## Ranked proposals") == 1
    assert twice == once


def test_plan_prompt_reads_founder_name_at_call_time(monkeypatch):
    monkeypatch.setenv("BIGAS_FOUNDER_NAME", "Ada")
    assert "needs Ada" in okr_plan_system()
    monkeypatch.setenv("BIGAS_FOUNDER_NAME", "Grace")
    assert "needs Grace" in okr_plan_system()
    assert "needs Ada" not in okr_plan_system()


def test_titles_are_same_work_catches_near_duplicates():
    assert titles_are_same_work(
        "Add 'Star on GitHub' CTA to bigas.me homepage",
        "Add 'Star on GitHub' CTA to the Bigas web interface",
    )
    assert titles_are_same_work(
        "Add X follow badge to bigas.me and chat UI",
        "Add X follow link and Twitter card metadata to web interface",
    )
    assert not titles_are_same_work(
        "Publish a wholesale kit landing page on /store",
        "Draft 10 AI Team Tips for automated X posting",
    )


def test_duplicate_work_includes_done_and_evidence():
    assert is_duplicate_work(
        "Add 'Star on GitHub' CTA to the Bigas web interface",
        {"Add 'Star on GitHub' CTA to bigas.me homepage"},
    )
    assert already_in_evidence(
        "Add 'Star on GitHub' CTA to the Bigas web interface",
        {"site": "Welcome to Bigas. Star on GitHub to follow along."},
    )
    assert not already_in_evidence(
        "Add 'Star on GitHub' CTA to the Bigas web interface",
        {"site": "Welcome. No repository mentions here."},
    )


def test_mechanical_task_detection():
    krs = [{"id": "kr-abc", "title": "Increase website sessions from 43 to 1000"}]
    assert is_mechanical_okr_task(
        {"title": "Increase website sessions from 43 to 1000"}, krs
    )
    assert is_mechanical_okr_task({"title": "Wire weekly snapshot for sessions"}, krs)
    assert is_mechanical_okr_task({"title": "Instrument: form submissions"}, krs)
    assert not is_mechanical_okr_task(
        {"title": "Publish a B2B landing page for merch kits"}, krs
    )


def test_heuristic_ga4_currents_from_traffic_and_pages():
    krs = [
        {"id": "kr-sess", "metric": "website sessions", "title": "Increase sessions", "source": "ga4"},
        {
            "id": "kr-store",
            "metric": "/store pageviews",
            "title": "Increase /store pageviews from 27 to 300",
            "source": "ga4",
        },
        {"id": "kr-manual", "metric": "wholesale orders", "title": "Orders", "source": "manual"},
    ]
    ga4 = (
        "Traffic: sessions 80 (prev 43), users 20 (prev 5), pageviews 120 (prev 27).\n"
        "Top pages:\n"
        "  - pagePath=/store, screenPageViews=40, sessions=12\n"
    )
    updates = {item["id"]: item["current"] for item in heuristic_ga4_currents(krs, ga4)}
    assert updates["kr-sess"] == 80
    assert updates["kr-store"] == 40
    assert "kr-manual" not in updates


def test_heuristic_ga4_weekly_active_founder_event():
    krs = [
        {
            "id": "kr-demo01aa",
            "metric": "Weekly active founders",
            "title": "40 weekly active founders",
            "source": "ga4",
        },
        {"id": "kr-sess", "metric": "website sessions", "title": "Sessions", "source": "ga4"},
    ]
    ga4 = (
        "Traffic: sessions 999 (prev 1), users 1 (prev 0), pageviews 1 (prev 0).\n"
        "Key events:\n"
        "  - eventName=weekly_active_founder, keyEvents=24\n"
    )
    updates = {item["id"]: item["current"] for item in heuristic_ga4_currents(krs, ga4)}
    assert updates["kr-demo01aa"] == 24
    assert updates["kr-sess"] == 999


def test_apply_current_updates_overwrites_measurable_only():
    krs = [
        {"id": "kr-a", "measurable": True, "current": 1},
        {"id": "kr-b", "measurable": False, "current": 0},
    ]
    apply_current_updates(krs, [{"id": "kr-a", "current": 9}, {"id": "kr-b", "current": 3}])
    assert krs[0]["current"] == 9
    assert krs[1]["current"] == 0


def test_run_okr_plan_drops_clones_and_wiring(monkeypatch):
    captured = {}
    payload = json.dumps(
        {
            "briefing": "Work toward traffic and meetings.",
            "plan_markdown": "Sessions are 43. Open a landing page and a meeting CTA.",
            "key_result_updates": [{"id": "kr-sess", "current": 43}],
            "tasks_to_create": [
                {
                    "title": "Increase website sessions from 43 to 1000",
                    "description": "Clone — should be dropped.",
                    "kr_id": "kr-sess",
                    "ai_doable": False,
                },
                {
                    "title": "Wire weekly snapshot for sessions",
                    "description": "Wiring — should be dropped.",
                    "kr_id": "kr-sess",
                    "ai_doable": True,
                },
                {
                    "title": "Publish a wholesale kit landing page on /store",
                    "description": "Give B2B buyers a page that can convert sessions into inquiries.",
                    "kr_id": "kr-sess",
                    "ai_doable": True,
                },
            ],
        }
    )
    ticket = {
        "title": "10 paying customers before the end of the year",
        "key": "GPWW-17",
        "key_results": [
            {
                "id": "kr-sess",
                "title": "Increase website sessions from 43 to 1000",
                "metric": "sessions",
                "source": "ga4",
                "measurable": True,
                "baseline": 43,
                "target": 1000,
                "current": 43,
            }
        ],
    }
    result = run_okr_plan(
        ticket,
        key_results=ticket["key_results"],
        existing_tasks=[],
        evidence={"brand": "Green Promo Wear", "ga4": "(unused)"},
        llm=_FakeLlm(payload, captured),
        model="test-model",
    )
    titles = [t["title"] for t in result.tasks]
    assert titles == ["Publish a wholesale kit landing page on /store"]
    assert result.tasks[0]["kr_id"] == "kr-sess"
    assert result.tasks[0]["ai_doable"] is True
    assert result.used_llm
    prompt = captured["messages"][0]["content"].lower()
    assert "turn a kr into a ticket" in prompt


def test_run_okr_plan_evidence_failure_returns_fallback(monkeypatch):
    def _boom(_ticket):
        raise TimeoutError("GA4 timeout")

    monkeypatch.setattr("bigas.okr.plan.gather_okr_evidence", _boom)
    ticket = {
        "title": "10 paying customers before the end of the year",
        "key": "GPWW-17",
        "key_results": [
            {
                "id": "kr-sess",
                "title": "Increase website sessions from 43 to 1000",
                "metric": "sessions",
                "source": "ga4",
                "measurable": True,
                "baseline": 43,
                "target": 1000,
                "current": 43,
            }
        ],
    }
    result = run_okr_plan(ticket, key_results=ticket["key_results"], existing_tasks=[])
    assert result.tasks == []
    assert not result.used_llm
    assert "after sources work" in result.briefing
    assert "### Plan failed" in result.plan_markdown
