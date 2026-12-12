from __future__ import annotations

from bigas.auth.crypto import hash_password, verify_password


def test_hash_and_verify_password_round_trip():
    stored = hash_password("hunter2-long-pass")
    assert stored.startswith("scrypt$")
    assert verify_password("hunter2-long-pass", stored)
    assert not verify_password("wrong", stored)


def test_verify_rejects_malformed_hash():
    assert not verify_password("secret", "not-a-hash")
    assert not verify_password("secret", "scrypt$1$2$3$dead$beef")