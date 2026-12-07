"""Map portfolio project keys to X handles."""
from __future__ import annotations

from typing import List, Optional

from bigas.portfolio import DEFAULT_PROJECT_ALIASES
from bigas.resources.product.x_posts.accounts import parse_account_project_map


def account_for_project(project_key: str) -> Optional[str]:
    """Best-effort X handle for a board project key."""
    key = (project_key or "").strip().upper()
    if not key:
        return None
    env_map = parse_account_project_map()
    for account, keys in env_map.items():
        if key in [k.upper() for k in keys]:
            return account
    for proj, aliases in DEFAULT_PROJECT_ALIASES.items():
        if proj != key:
            continue
        needles = [str(a).lower().replace(" ", "") for a in aliases if str(a).strip()]
        for account in _accounts_from_env():
            folded = account.lower().replace(" ", "")
            if any(n and n in folded for n in needles):
                return account
        if "bigas" in needles or key == "BIG":
            for account in _accounts_from_env():
                if "bigas" in account.lower():
                    return account
    return None


def _accounts_from_env() -> List[str]:
    from bigas.providers.notifications.x import parse_account_names

    return parse_account_names()