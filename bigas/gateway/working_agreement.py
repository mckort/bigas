"""Working agreement shown to outside MCP agents.

Clients that support MCP initialize ``instructions`` inject this into the
agent system prompt. ``gateway_whoami`` tips repeat the same rules for
clients that ignore initialize instructions.
"""
from __future__ import annotations

from typing import List

# Short enough for system prompts; keep in sync with docs/agent-gateway.md.
def mcp_server_instructions() -> str:
    """Working agreement with this deployment's portfolio keys, not example keys."""
    from bigas.portfolio import portfolio_key_phrase

    keys = portfolio_key_phrase()
    return (
        "Bigas outside-agent working agreement (board cards):\n"
        "\n"
        "1. Card roles: Reporter created the card; Owner (assignee) drives the pipeline (comments, moves) without a claim; Implementer is claimed_by during research/plan/implement only. Call claim_ticket before exclusive AI work; release_ticket when that step finishes. update_ticket/comment_ticket set Owner if empty and return 409 if another Implementer holds the claim. Prefer search_tickets with unclaimed_only=true for free work.\n"
        "2. Open questions at Description/Design approval: as Owner, answer what you can decide from the brief, research, plan, comments, and tools — post a comment and clear or resolve those questions so Up next can advance (no claim needed). Escalate only true board-owner decisions (product scope, spend, irreversible deploy/release) via Needs you / _intent — do not leave solvable questions waiting for a human.\n"
        "3. Progress the pipeline end-to-end: Research → Design → Implement (In Progress (AI) / Cursor cloud opens the PR — do not implement those yourself in chat) → review/autofix until ready to merge. Do not stop after research or a single comment. Final approval stays manual for the board owner.\n"
        "4. Prefer run_up_next to start a project's Up next queue instead of walking columns by hand.\n"
        "5. Call gateway_whoami first if unsure what you may do. Add _intent (one sentence) on calls that need owner approval.\n"
        f"6. Board/JQL project keys are portfolio keys only ({keys}). Never invent SHARED or SHARED_VM as a board project. Pass project_key, an issue key, or repo on project-scoped tools (including search_tickets).\n"
        "7. Deploy helpers: get_deployment_status needs repo + run_id; check_website_health needs url; use fetch_github_action_logs for failed-run logs. "
        "Cloudflare AI crawler changes: get_cloudflare_crawler_policy / check_crawler_access (read); update_cloudflare_crawler_policy needs Operate approval. "
        "Do not call GitHub webhook endpoints as tools.\n"
        "8. Versioned ship: deploy of main alone does not close a board cut. After a green versioned deploy, call lookup_board_releases; if needs_mark_released is non-empty (or the cut is still released:false), call mark_project_release_released for each version. When the cut is not on prod yet, use ship_project_release first (creates vX.Y.Z and deploys that tag), then post-check, then mark if still open. Prefer mark_project_release_released over create_release_notes when you only need to close the cut.\n"
    )


def working_agreement_tips(*, intent_arg: str = "_intent") -> List[str]:
    """Tips appended to gateway_whoami for outside agents."""
    from bigas.portfolio import portfolio_key_phrase

    keys = portfolio_key_phrase()
    return [
        "Card roles: Owner drives comments/moves without a claim; claim_ticket only for research/plan/implement (Implementer); release when that step finishes; 409 if another Implementer holds the claim.",
        (
            "Open questions at Description/Design approval: as Owner, answer what you can "
            f"(comment + resolve, no claim); escalate only board-owner decisions via {intent_arg} / Needs you."
        ),
        (
            "Progress Research → Design → Implement (Cursor) → review/autofix until ready to merge; "
            "Final approval stays manual. Prefer run_up_next to start a queue."
        ),
        f"Portfolio project keys only ({keys}); never SHARED/SHARED_VM. Pass project_key, issue key, or repo on scoped tools.",
        "Deploy: get_deployment_status needs repo+run_id; check_website_health needs url; use fetch_github_action_logs — not webhooks.",
        "Cloudflare: get_cloudflare_crawler_policy / check_crawler_access to inspect; update_cloudflare_crawler_policy waits for owner approval.",
        (
            "Versioned ship: after green deploy, lookup_board_releases — if needs_mark_released "
            "lists a cut, call mark_project_release_released. Use ship_project_release when the "
            "cut is not on prod yet. Deploy of main alone does not close a board cut."
        ),
        f"Add an '{intent_arg}' argument (one sentence) to any call to tell the owner why.",
        "Tools that need approval return an approval_id at once; poll get_approval_status.",
    ]
