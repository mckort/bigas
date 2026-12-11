#!/usr/bin/env python3
"""Repair collapsed PR/merge stamps from GitHub. Dry run unless --apply.

Cockpit and ticket-list reads do not call GitHub. Run this once for historical
cards whose PR-open and merge stamps were written at the same moment.
"""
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


def _load_tickets(user_id: str | None) -> list:
    from bigas.tickets.store import get_ticket_store

    store = get_ticket_store()
    if hasattr(store, "list_tickets_for_user"):
        if user_id:
            return list(store.list_tickets_for_user(user_id))
        tickets = []
        if hasattr(store, "_tickets"):
            tickets = list(getattr(store, "_tickets").values())
        if not tickets and hasattr(store, "list_boards"):
            boards = store.list_boards(user_id or "dev-user")
            for board in boards:
                tickets.extend(
                    store.list_tickets(board["board_id"], user_id=board.get("user_id"))
                )
        return tickets
    return []


def repair(*, apply: bool, user_id: str | None, limit: int) -> int:
    from bigas.tickets.cycle_time import cycle_stamps_look_collapsed
    from bigas.tickets.review import repair_collapsed_cycle_stamps

    tickets = _load_tickets(user_id)
    if not apply:
        pending = sum(1 for ticket in tickets if cycle_stamps_look_collapsed(ticket))
        print(f"Scanned {len(tickets)} tickets; would check {pending}.")
        return 0

    result = repair_collapsed_cycle_stamps(tickets, limit=limit)
    print(
        f"Scanned {len(tickets)} tickets; "
        f"attempts {result['attempts']}, updated {result['updated']}, "
        f"failed {result['failed']}."
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Persist changes (default is dry run)")
    parser.add_argument("--user-id", default="", help="Optional board owner user id")
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Max GitHub checks this run, including failures (0 means no cap)",
    )
    args = parser.parse_args()
    return repair(
        apply=bool(args.apply),
        user_id=(args.user_id or "").strip() or None,
        limit=max(0, int(args.limit or 0)),
    )


if __name__ == "__main__":
    raise SystemExit(main())
