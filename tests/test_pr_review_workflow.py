"""Guardrails so every product repo can share the same PR review flow."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github/workflows/pr-review.yml").read_text()
CALLER = (ROOT / "docs/pr-review.caller.yml").read_text()


def test_canonical_workflow_is_reusable_and_moves_tickets_on_merge():
    assert "workflow_call:" in WORKFLOW
    assert "closed" in WORKFLOW
    assert "notify_merged:" in WORKFLOW
    assert "notify_pr_merged" in WORKFLOW
    assert "github.token" in WORKFLOW
    assert "retrying with GH_PAT_FOR_BIGAS" in WORKFLOW
    assert "permissions:" in WORKFLOW
    # A job `name:` is prefixed by the caller job (`bigas / bigas / review`).
    assert "name: bigas /" not in WORKFLOW
    assert "list_conflict_heal:" in WORKFLOW
    assert "heal_conflicted_pr:" in WORKFLOW
    assert "heal_base_conflicts" in WORKFLOW
    # Empty or skipped conflict lists must stay valid matrix JSON.
    assert "needs.list_conflict_heal.outputs.prs || '[0]'" in WORKFLOW
    assert "json.dumps(prs or [0])" in WORKFLOW
    assert 'github.event_name == \'push\'' in WORKFLOW or "github.event_name == 'push'" in WORKFLOW


def test_product_repos_should_call_canonical_workflow_not_copy_it():
    assert "uses: mckort/bigas/.github/workflows/pr-review.yml@main" in CALLER
    assert "notify_merged:" not in CALLER
    assert "pull_request:" in CALLER
    assert "closed" in CALLER
    assert "push:" in CALLER
    assert "staging-*" in CALLER


def test_autofix_poll_budget_is_at_least_60_minutes():
    # Main review loop: 120 × 30s. Conflict heal: 180 × 20s.
    assert "attempts = 120" in WORKFLOW
    assert "sleep_s = 30" in WORKFLOW
    assert "attempts = 180" in WORKFLOW
    assert "timeout-minutes: 180" in WORKFLOW
    assert "last-chance poll after timeout window" in WORKFLOW


def test_gate_recovers_orphaned_autofix_heads_without_inflight_owner():
    assert "no in-flight review owns followup" in WORKFLOW
    assert "CURRENT_RUN_ID" in WORKFLOW
    assert '.name == "Bigas PR review"' in WORKFLOW
