"""Password hashing with stdlib scrypt."""
from __future__ import annotations

import hashlib
import hmac
import os
import re

_SCRYPT_RE = re.compile(
    r"^scrypt\$(?P<n>\d+)\$(?P<r>\d+)\$(?P<p>\d+)\$(?P<salt>[0-9a-f]+)\$(?P<digest>[0-9a-f]+)$"
)

_DEFAULT_N = 2**15
_DEFAULT_R = 8
_DEFAULT_P = 1
_SALT_BYTES = 16
_DKLEN = 64
# OpenSSL defaults to a ~32 MiB cap; n=2**15 needs more headroom.
_SCRYPT_MAXMEM = 128 * 1024 * 1024


def hash_password(plain_password: str) -> str:
    if not plain_password:
        raise ValueError("Password must not be empty")
    salt = os.urandom(_SALT_BYTES)
    digest = hashlib.scrypt(
        plain_password.encode("utf-8"),
        salt=salt,
        n=_DEFAULT_N,
        r=_DEFAULT_R,
        p=_DEFAULT_P,
        dklen=_DKLEN,
        maxmem=_SCRYPT_MAXMEM,
    )
    return (
        f"scrypt${_DEFAULT_N}${_DEFAULT_R}${_DEFAULT_P}$"
        f"{salt.hex()}${digest.hex()}"
    )


def verify_password(plain_password: str, stored_hash: str) -> bool:
    if not plain_password or not stored_hash:
        return False
    match = _SCRYPT_RE.match(stored_hash.strip())
    if not match:
        return False
    try:
        n = int(match.group("n"))
        r = int(match.group("r"))
        p = int(match.group("p"))
        salt = bytes.fromhex(match.group("salt"))
        expected = bytes.fromhex(match.group("digest"))
    except (ValueError, TypeError):
        return False
    try:
        digest = hashlib.scrypt(
            plain_password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            dklen=len(expected),
            maxmem=_SCRYPT_MAXMEM,
        )
    except ValueError:
        return False
    return hmac.compare_digest(digest, expected)