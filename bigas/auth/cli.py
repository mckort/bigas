"""``python -m bigas auth set-password``."""
from __future__ import annotations

import getpass
import sys

from bigas.auth import credentials
from bigas.auth.crypto import hash_password
from bigas.chat.auth import chat_admin_emails


def run_set_password(email: str) -> int:
    normalized = credentials.normalize_email(email)
    if not normalized:
        print("Email is required.", file=sys.stderr)
        return 1

    admins = chat_admin_emails()
    if admins and normalized not in admins:
        print(
            f"Warning: {normalized} is not listed in CHAT_ADMIN_EMAILS "
            f"({', '.join(sorted(admins))}).",
            file=sys.stderr,
        )

    first = getpass.getpass("New password: ")
    second = getpass.getpass("Confirm password: ")
    if not first:
        print("Password must not be empty.", file=sys.stderr)
        return 1
    if first != second:
        print("Passwords do not match.", file=sys.stderr)
        return 1

    record = credentials.set_password_hash(normalized, hash_password(first))
    print(f"Password set for {record['email']} (version {record['password_version']}).")
    return 0