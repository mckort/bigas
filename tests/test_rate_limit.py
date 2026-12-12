from __future__ import annotations

import os

import pytest

os.environ.setdefault("BIGAS_STORAGE", "memory")

from bigas.auth import rate_limit
from bigas.storage import reset_storage_for_tests


@pytest.fixture(autouse=True)
def _fresh_storage():
    reset_storage_for_tests()
    yield
    reset_storage_for_tests()


def test_rate_limit_locks_after_five_failures():
    ip = "203.0.113.9"
    email = "owner@example.com"
    for _ in range(5):
        allowed, _ = rate_limit.check_allowed(ip=ip, email=email)
        assert allowed
        rate_limit.record_failure(ip=ip, email=email)
    allowed, retry = rate_limit.check_allowed(ip=ip, email=email)
    assert not allowed
    assert retry and retry > 0


def test_rate_limit_resets_on_success_path():
    ip = "203.0.113.10"
    email = "owner@example.com"
    rate_limit.record_failure(ip=ip, email=email)
    rate_limit.reset_failures(ip=ip, email=email)
    allowed, _ = rate_limit.check_allowed(ip=ip, email=email)
    assert allowed