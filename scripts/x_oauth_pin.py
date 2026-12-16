#!/usr/bin/env python3
"""PIN-based OAuth 1.0a for an extra X account used by Bigas auto-posting.

When adding a new handle to weekly drafts or `/social-posts` publishing, run this
script (do not invent tokens). Agents: see AGENTS.md → "Add an X account for
auto-posting" and docs/marketing/x-tips.md.

Usage:
  export X_API_KEY=...          # or: gcloud secrets versions access latest --secret=X_API_KEY --project=bigas-503008
  export X_API_SECRET=...
  export X_OAUTH_ACCOUNT=greenpromowear   # handle without @
  .venv/bin/python scripts/x_oauth_pin.py

  # Or pass the handle as the first arg:
  .venv/bin/python scripts/x_oauth_pin.py greenpromowear

Then store X_ACCESS_TOKEN_<SUFFIX> / X_ACCESS_SECRET_<SUFFIX> in Secret Manager,
append the handle to X_ACCOUNTS, set X_ACCOUNT_PROJECT_MAP=handle:PROJECT_KEY,
add the secret names to SECRET_MANAGER_SECRET_NAMES, sync, and redeploy.
"""
from __future__ import annotations

import os
import sys

import tweepy


def main() -> int:
    api_key = (os.environ.get("X_API_KEY") or "").strip()
    api_secret = (os.environ.get("X_API_SECRET") or "").strip()
    if not api_key or not api_secret:
        print("Set X_API_KEY and X_API_SECRET in the environment first.", file=sys.stderr)
        return 1

    account = (
        (sys.argv[1] if len(sys.argv) > 1 else "")
        or (os.environ.get("X_OAUTH_ACCOUNT") or "")
    ).strip().lstrip("@")
    if not account:
        print("Pass a handle: python scripts/x_oauth_pin.py greenpromowear", file=sys.stderr)
        return 1
    suffix = "".join(ch if ch.isalnum() else "_" for ch in account).strip("_").upper()
    if not suffix:
        print(
            "Handle must include a letter or number: "
            "python scripts/x_oauth_pin.py greenpromowear",
            file=sys.stderr,
        )
        return 1

    auth = tweepy.OAuth1UserHandler(api_key, api_secret, callback="oob")
    url = auth.get_authorization_url()
    print("1) Open this URL in the browser:")
    print(url)
    print(f"\n2) Switch to / sign in as @{account} (wrong account = wrong tokens)")
    print("3) Approve the app, then paste the PIN below\n")

    pin = input("PIN: ").strip()
    if not pin:
        print("PIN is required.", file=sys.stderr)
        return 1
    access_token, access_secret = auth.get_access_token(pin)
    print(f"\nX_ACCESS_TOKEN_{suffix}={access_token}")
    print(f"X_ACCESS_SECRET_{suffix}={access_secret}")
    print("\nDo not paste these into chat. Store in Secret Manager (values need not stay in .env):")
    print(f"  - create/update secrets X_ACCESS_TOKEN_{suffix} and X_ACCESS_SECRET_{suffix}")
    print("  - append the handle to the X_ACCOUNTS secret value")
    print(f"  - add X_ACCESS_TOKEN_{suffix},X_ACCESS_SECRET_{suffix} to SECRET_MANAGER_SECRET_NAMES")
    print("  - set X_ACCOUNT_PROJECT_MAP to include handle:PROJECT_KEY (e.g. greenpromowear:GPWW)")
    print("  - update Cloud Run / redeploy so the new secret names load")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
