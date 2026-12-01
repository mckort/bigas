#!/usr/bin/env python3
"""Backfill reporter and structured assignee on legacy board tickets."""
from __future__ import annotations

import argparse
import os
import sys

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

os.environ.setdefault("GA4_PROPERTY_ID", "test-property")
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("USE_INTERNAL_BOARD", "true")


def backfill(*, apply: bool, user_id: str | None) -> int:
    from bigas.tickets.actors import default_reporter, normalize_ticket_actors, parse_assignee_input
    from bigas.tickets.store import get_ticket_store

    store = get_ticket_store()
    reporter_default = default_reporter()
    updated = 0
    scanned = 0

    # Scan every ticket in the active store backend.
    if hasattr(store, "list_tickets_for_user"):
        if user_id:
            tickets = store.list_tickets_for_user(user_id)
        else:
            tickets = []
            if hasattr(store, "_tickets"):
                tickets = list(getattr(store, "_tickets").values())
            if not tickets and hasattr(store, "list_boards"):
                boards = store.list_boards(user_id or "dev-user")
                for board in boards:
                    tickets.extend(
                        store.list_tickets(board["board_id"], user_id=board.get("user_id"))
                    )
    else:
        tickets = []

    for ticket in tickets:
        scanned += 1
        normalized = normalize_ticket_actors(ticket)
        fields = {}
        if not ticket.get("reporter"):
            fields["reporter"] = reporter_default
        raw_assignee = ticket.get("assignee")
        if isinstance(raw_assignee, str):
            fields["assignee"] = parse_assignee_input(raw_assignee)
        elif "assignee" not in ticket:
            fields["assignee"] = None
        if not fields:
            continue
        updated += 1
        if apply:
            store.update_ticket(ticket["ticket_id"], **fields)

    mode = "updated" if apply else "would update"
    print(f"Scanned {scanned} tickets; {mode} {updated}.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Persist changes (default is dry run)")
    parser.add_argument("--user-id", default="", help="Optional board owner user id")
    args = parser.parse_args()
    return backfill(apply=bool(args.apply), user_id=(args.user_id or "").strip() or None)


if __name__ == "__main__":
    raise SystemExit(main())