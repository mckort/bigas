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
    assert "/.github/workflows/pr-review.yml@" in CALLER
    assert "@main" not in CALLER.split("uses:", 1)[-1]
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
    # gh api does not accept jq's --argjson; the filter must run in jq.
    assert "--jq --argjson" not in WORKFLOW
    assert '| jq --argjson n "${PR_NUMBER}"' in WORKFLOW
    assert '--arg wf "${GITHUB_WORKFLOW}"' in WORKFLOW
    assert '.name == $wf or .name == "Bigas PR review"' in WORKFLOW
    # API failure must not look like "zero runs in flight".
    assert "|| echo 1" in WORKFLOW
    assert "|| echo 0" not in WORKFLOW


def test_heal_last_chance_poll_waits_before_retry():
    heal = WORKFLOW.split("heal_conflicted_pr:", 1)[1].split("gate:", 1)[0]
    else_block = heal.split("else:", 1)[1]
    before_poll = else_block.split('call("autofix_followup"', 1)[0]
    assert "time.sleep(20)" in before_poll


def test_autofix_finalize_retries_5xx_and_falls_back_to_rereview():
    # Cursor timeouts on finalize must not orphan [bigas-autofix] heads (BIG-331).
    assert "finalize_attempts = 5" in WORKFLOW
    assert "fallback_rereview" in WORKFLOW
    assert WORKFLOW.count("Finalize exhausted after agent done") == 2
    assert WORKFLOW.count("falling back to") == 2
    # Failed or no-push agents must not be treated as a pushed fix.
    assert 'out["fixes_pushed"] = True' not in WORKFLOW
    assert WORKFLOW.count('last.get("ok") is True') == 2
    assert WORKFLOW.count('out["fixes_pushed"] = bool(head_advanced)') == 2
    assert WORKFLOW.count("skipping fallback re-review.") == 2
    # Fallback re-review matches finalize: 5xx retry, already-merged / 404.
    assert WORKFLOW.count("fallback re-review attempt") == 2
    assert WORKFLOW.count("fallback re-review skipped after merge") == 4


def test_embedded_autofix_scripts_parse():
    import textwrap

    parts = WORKFLOW.split("python3 <<'PY'\n")
    assert len(parts) >= 3
    for index, part in enumerate(parts[1:], 1):
        body = part.split("\n          PY", 1)[0]
        compile(textwrap.dedent(body), f"pr-review-script-{index}", "exec")


def test_heal_finalize_comment_does_not_claim_poll_retries_5xx():
    heal = WORKFLOW.split("heal_conflicted_pr:", 1)[1].split("gate:", 1)[0]
    assert "Poll already retries 5xx" not in heal
    assert "This heal poll does not retry 5xx" in heal
    main = WORKFLOW.split("def wait_and_finalize(agent_id, run_id, *,", 1)[1]
    assert "Poll already retries 5xx" in main
