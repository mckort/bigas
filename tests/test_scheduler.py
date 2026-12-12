"""Built-in module scheduler: mode, locks, and loopback dispatch."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from bigas.heartbeats import STOCKHOLM, _cron_matches, cron_next_after
from bigas.scheduler.config import get_scheduler_mode, get_scheduler_timezone
from bigas.scheduler.lock import FileSchedulerLock
from bigas.scheduler.runner import SchedulerRunner
from bigas.scheduler.schedules import RunnableSchedule


def test_scheduler_mode_explicit():
    assert get_scheduler_mode({"BIGAS_SCHEDULER": "internal"}) == "internal"
    assert get_scheduler_mode({"BIGAS_SCHEDULER": "external"}) == "external"
    assert get_scheduler_mode({"BIGAS_SCHEDULER": "off"}) == "off"


def test_scheduler_mode_defaults():
    assert get_scheduler_mode({}) == "internal"
    assert get_scheduler_mode({"K_SERVICE": "bigas"}) == "external"
    assert get_scheduler_mode({"BIGAS_SCHEDULER": "", "K_SERVICE": ""}) == "internal"


def test_scheduler_mode_invalid_raises():
    with pytest.raises(ValueError):
        get_scheduler_mode({"BIGAS_SCHEDULER": "maybe"})


def test_file_lock_single_winner(tmp_path: Path):
    lock = FileSchedulerLock(tmp_path)
    assert lock.acquire("job-a", "202601011200")
    assert not lock.acquire("job-a", "202601011200")
    assert lock.acquire("job-a", "202601011201")


def test_file_lock_stale_reclaim(tmp_path: Path):
    lock = FileSchedulerLock(tmp_path)
    assert lock.acquire("job-b", "bucket", ttl_seconds=1)
    path = tmp_path / "job-b_bucket.lock"
    stale = {
        "job_id": "job-b",
        "bucket": "bucket",
        "locked_at": "2020-01-01T00:00:00Z",
        "expires_at": "2020-01-01T00:00:01Z",
        "pid": 1,
    }
    path.write_text(__import__("json").dumps(stale), encoding="utf-8")
    assert lock.acquire("job-b", "bucket", ttl_seconds=1800)


def test_file_lock_concurrent_threads(tmp_path: Path):
    lock = FileSchedulerLock(tmp_path)
    wins = {"count": 0}
    barrier = threading.Barrier(4)

    def attempt():
        barrier.wait(timeout=5)
        if lock.acquire("concurrent", "same"):
            with threading.Lock():
                wins["count"] += 1

    threads = [threading.Thread(target=attempt) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
    assert wins["count"] == 1


def test_cron_matches_stockholm_monday():
    tz = get_scheduler_timezone({"BIGAS_SCHEDULER_TIMEZONE": "Europe/Stockholm"})
    # 2026-01-05 is a Monday
    stamp = datetime(2026, 1, 5, 9, 0, tzinfo=tz)
    assert _cron_matches("0 9 * * 1", stamp)


def test_cron_next_after_respects_timezone():
    tz = STOCKHOLM
    after = datetime(2026, 1, 4, 10, 0, tzinfo=timezone.utc)
    nxt = cron_next_after("0 9 * * 1", tz, after)
    assert nxt.weekday() == 0
    assert nxt.hour == 9 and nxt.minute == 0


def test_runner_dispatches_loopback(monkeypatch):
    captured = {}

    def fake_post(url, json, headers, timeout):
        captured["url"] = url
        captured["json"] = json
        captured["headers"] = headers

        class Resp:
            status_code = 200
            text = "ok"

        return Resp()

    monkeypatch.setattr("bigas.scheduler.runner.requests.post", fake_post)
    monkeypatch.setenv("BIGAS_ACCESS_KEYS", "scheduler-test-key")
    from bigas.core.settings import reset_core_config_for_tests

    reset_core_config_for_tests()

    schedules = (
        RunnableSchedule(
            job_id="test-job",
            module_name="test",
            path="/mcp/tools/weekly_okr_pulse",
            cron="0 9 * * 1",
            body={"propose_work": False},
        ),
    )
    runner = SchedulerRunner(
        active_modules={"product"},
        load_schedules=lambda _a: schedules,
        tick_seconds=60,
        port="9090",
    )
    runner._dispatch(schedules[0])
    assert captured["url"] == "http://127.0.0.1:9090/mcp/tools/weekly_okr_pulse"
    assert captured["json"] == {"propose_work": False}
    assert captured["headers"]["X-Bigas-Access-Key"] == "scheduler-test-key"


def test_runner_tick_skips_without_double_dispatch(monkeypatch, tmp_path: Path):
    calls = []

    def fake_post(url, json, headers, timeout):
        calls.append(url)

        class Resp:
            status_code = 200
            text = ""

        return Resp()

    monkeypatch.setattr("bigas.scheduler.runner.requests.post", fake_post)

    tz = STOCKHOLM
    fixed = datetime(2026, 1, 5, 9, 0, tzinfo=tz)

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is not None:
                return fixed
            return super().now()

    monkeypatch.setattr("bigas.scheduler.runner.datetime", FakeDatetime)

    schedules = (
        RunnableSchedule(
            job_id="tick-job",
            module_name="test",
            path="/api/health",
            cron="0 9 * * 1",
            body={},
        ),
    )
    runner = SchedulerRunner(
        active_modules={"core"},
        load_schedules=lambda _a: schedules,
        tick_seconds=60,
        lock=FileSchedulerLock(tmp_path),
    )
    runner._tick()
    runner._tick()
    deadline = time.time() + 2.0
    while len(calls) < 1 and time.time() < deadline:
        time.sleep(0.05)
    assert len(calls) == 1