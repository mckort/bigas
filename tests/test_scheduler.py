"""Built-in module scheduler: mode, locks, and loopback dispatch."""
from __future__ import annotations

import json
import socket
import threading
import time

import requests
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from bigas.heartbeats import STOCKHOLM, _cron_matches, cron_next_after
from bigas.modules.registry import (
    ScheduleDeclaration,
    assign_schedule_job_ids,
    schedule_job_id,
)
from bigas.scheduler.config import get_scheduler_mode, get_scheduler_timezone
from bigas.scheduler.lock import FileSchedulerLock
from bigas.scheduler.runner import _CATCHUP_MINUTES, SchedulerRunner
from bigas.scheduler.schedules import RunnableSchedule, runnable_schedules_for_modules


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


def test_scheduler_timezone_blank_uses_default():
    blank = get_scheduler_timezone({"BIGAS_SCHEDULER_TIMEZONE": "   "})
    missing = get_scheduler_timezone({})
    padded = get_scheduler_timezone({"BIGAS_SCHEDULER_TIMEZONE": "  Europe/Stockholm  "})
    assert blank.key == missing.key == padded.key == "Europe/Stockholm"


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
    path.write_text(json.dumps(stale), encoding="utf-8")
    assert lock.acquire("job-b", "bucket", ttl_seconds=1800)
    meta = json.loads(path.read_text(encoding="utf-8"))
    assert meta["expires_at"] != "2020-01-01T00:00:01Z"


def test_empty_lock_file_reclaimed_once(tmp_path: Path):
    lock = FileSchedulerLock(tmp_path)
    path = tmp_path / "job-c_bucket.lock"
    path.write_bytes(b"")
    assert lock.acquire("job-c", "bucket")
    meta = json.loads(path.read_text(encoding="utf-8"))
    assert meta["job_id"] == "job-c"
    assert meta["expires_at"]
    assert not lock.acquire("job-c", "bucket")


def test_file_lock_prune_drops_expired_only(tmp_path: Path):
    lock = FileSchedulerLock(tmp_path)
    assert lock.acquire("live", "bucket")
    stale = tmp_path / "stale_bucket.lock"
    stale.write_text(
        json.dumps({"expires_at": "2020-01-01T00:00:00Z"}),
        encoding="utf-8",
    )
    assert lock.prune() == 1
    assert not stale.exists()
    assert (tmp_path / "live_bucket.lock").exists()
    assert lock.prune() == 0


def _acquire_into_queue(root: str, job_id: str, bucket: str, queue) -> None:
    lock = FileSchedulerLock(root)
    queue.put(bool(lock.acquire(job_id, bucket)))


def test_file_lock_expired_reclaim_one_winner(tmp_path: Path):
    import multiprocessing

    stale = tmp_path / "job-d_bucket.lock"
    stale.write_text(
        json.dumps({"expires_at": "2020-01-01T00:00:00Z"}),
        encoding="utf-8",
    )
    ctx = multiprocessing.get_context("fork")
    queue = ctx.Queue()
    procs = [
        ctx.Process(
            target=_acquire_into_queue,
            args=(str(tmp_path), "job-d", "bucket", queue),
        )
        for _ in range(4)
    ]
    for proc in procs:
        proc.start()
    for proc in procs:
        proc.join(10)
        assert proc.exitcode == 0
    results = [queue.get(timeout=5) for _ in procs]
    assert results.count(True) == 1


def test_file_lock_concurrent_threads(tmp_path: Path):
    lock = FileSchedulerLock(tmp_path)
    wins = {"count": 0}
    counter = threading.Lock()
    barrier = threading.Barrier(4)

    def attempt():
        barrier.wait(timeout=5)
        if lock.acquire("concurrent", "same"):
            with counter:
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


def _wait_for_calls(calls: list, expected: int, timeout: float = 5.0) -> None:
    deadline = time.time() + timeout
    while len(calls) < expected and time.time() < deadline:
        time.sleep(0.05)


def test_runner_tick_catches_up_missed_minutes(monkeypatch, tmp_path: Path):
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
            job_id="at-0859",
            module_name="test",
            path="/api/missed",
            cron="59 8 * * 1",
            body={},
        ),
        RunnableSchedule(
            job_id="at-0900",
            module_name="test",
            path="/api/current",
            cron="0 9 * * 1",
            body={},
        ),
    )
    runner = SchedulerRunner(
        active_modules={"core"},
        load_schedules=lambda _a: schedules,
        tick_seconds=300,
        lock=FileSchedulerLock(tmp_path),
        port="9090",
    )
    runner._last_minute = datetime(2026, 1, 5, 8, 58, tzinfo=tz)
    runner._tick()
    _wait_for_calls(calls, 2)
    assert set(calls) == {
        "http://127.0.0.1:9090/api/missed",
        "http://127.0.0.1:9090/api/current",
    }


def test_runner_catchup_is_bounded(monkeypatch, tmp_path: Path):
    calls = []

    def fake_post(url, json, headers, timeout):
        calls.append(url)

        class Resp:
            status_code = 200
            text = ""

        return Resp()

    monkeypatch.setattr("bigas.scheduler.runner.requests.post", fake_post)
    tz = STOCKHOLM
    fixed = datetime(2026, 1, 5, 12, 0, tzinfo=tz)

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is not None:
                return fixed
            return super().now()

    monkeypatch.setattr("bigas.scheduler.runner.datetime", FakeDatetime)
    schedules = (
        RunnableSchedule(
            job_id="every-minute",
            module_name="test",
            path="/api/minute",
            cron="* * * * *",
            body={},
        ),
    )
    runner = SchedulerRunner(
        active_modules={"core"},
        load_schedules=lambda _a: schedules,
        tick_seconds=300,
        lock=FileSchedulerLock(tmp_path),
    )
    runner._last_minute = fixed - timedelta(minutes=_CATCHUP_MINUTES + 30)
    runner._tick()
    _wait_for_calls(calls, _CATCHUP_MINUTES, timeout=8.0)
    assert len(calls) == _CATCHUP_MINUTES


def test_minutes_to_eval_spring_forward_keeps_0300(tmp_path: Path):
    tz = STOCKHOLM
    runner = SchedulerRunner(
        active_modules=set(),
        load_schedules=lambda _mods: (),
        lock=FileSchedulerLock(tmp_path),
    )
    # 2026-03-29 Europe/Stockholm: 01:59+01 jumps to 03:00+02.
    runner._last_minute = datetime(2026, 3, 29, 1, 59, tzinfo=tz)
    now_local = datetime(2026, 3, 29, 3, 58, tzinfo=tz)
    minutes = runner._minutes_to_eval(now_local)
    labels = [(m.hour, m.minute, m.utcoffset()) for m in minutes]
    assert labels[0] == (3, 0, timedelta(hours=2))
    assert labels[-1] == (3, 58, timedelta(hours=2))
    assert all(hour == 3 for hour, _minute, _offset in labels)


def test_minutes_to_eval_fall_back_keeps_repeated_hour(tmp_path: Path):
    tz = STOCKHOLM
    runner = SchedulerRunner(
        active_modules=set(),
        load_schedules=lambda _mods: (),
        lock=FileSchedulerLock(tmp_path),
    )
    # 2026-10-25 Europe/Stockholm: 02:59+02 falls back to 02:00+01.
    runner._last_minute = datetime(2026, 10, 25, 2, 59, tzinfo=tz)
    now_local = datetime(2026, 10, 25, 2, 0, fold=1, tzinfo=tz)
    minutes = runner._minutes_to_eval(now_local)
    assert len(minutes) == 1
    minute = minutes[0]
    assert (minute.hour, minute.minute, minute.utcoffset()) == (
        2,
        0,
        timedelta(hours=1),
    )


def test_runner_tick_spring_forward_fires_0300(monkeypatch, tmp_path: Path):
    calls = []

    def fake_post(url, json, headers, timeout):
        calls.append(url)

        class Resp:
            status_code = 200
            text = ""

        return Resp()

    monkeypatch.setattr("bigas.scheduler.runner.requests.post", fake_post)
    tz = STOCKHOLM
    fixed = datetime(2026, 3, 29, 3, 0, tzinfo=tz)

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is not None:
                return fixed
            return super().now()

    monkeypatch.setattr("bigas.scheduler.runner.datetime", FakeDatetime)
    schedules = (
        RunnableSchedule(
            job_id="at-0300",
            module_name="test",
            path="/api/three",
            cron="0 3 * * *",
            body={},
        ),
        RunnableSchedule(
            job_id="at-0200",
            module_name="test",
            path="/api/two",
            cron="0 2 * * *",
            body={},
        ),
    )
    runner = SchedulerRunner(
        active_modules={"core"},
        load_schedules=lambda _a: schedules,
        tick_seconds=300,
        lock=FileSchedulerLock(tmp_path),
        port="9090",
    )
    runner._last_minute = datetime(2026, 3, 29, 1, 59, tzinfo=tz)
    runner._tick()
    _wait_for_calls(calls, 1)
    assert calls == ["http://127.0.0.1:9090/api/three"]
    assert runner._last_minute == datetime(2026, 3, 29, 1, 0, tzinfo=timezone.utc)


def test_runner_prunes_old_fired_and_expired_locks(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(
        "bigas.scheduler.runner.requests.post",
        lambda *args, **kwargs: None,
    )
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
            job_id="yearly",
            module_name="test",
            path="/api/yearly",
            cron="0 0 1 1 *",
            body={},
        ),
    )
    lock = FileSchedulerLock(tmp_path)
    stale = tmp_path / "old_202001010000.lock"
    stale.write_text(
        json.dumps({"expires_at": "2020-01-01T00:00:00Z"}),
        encoding="utf-8",
    )
    runner = SchedulerRunner(
        active_modules={"core"},
        load_schedules=lambda _a: schedules,
        lock=lock,
    )
    runner._fired.add(("yearly", "202001010000"))
    runner._fired.add(("yearly", "202601050900"))
    runner._tick()
    assert ("yearly", "202001010000") not in runner._fired
    assert ("yearly", "202601050900") in runner._fired
    assert not stale.exists()


def test_loop_waits_for_listen_before_tick():
    order = []
    done = threading.Event()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    runner = SchedulerRunner(
        active_modules=set(),
        load_schedules=lambda _mods: (),
        tick_seconds=30,
        port=str(port),
    )

    def tick():
        order.append("tick")
        runner._stop.set()

    runner._tick = tick  # type: ignore[method-assign]

    def open_later():
        time.sleep(0.3)
        order.append("listen")
        sock.listen(8)
        done.set()

    def watchdog():
        if not done.wait(5):
            runner._stop.set()

    threading.Thread(target=open_later, daemon=True).start()
    threading.Thread(target=watchdog, daemon=True).start()
    try:
        runner._loop()
    finally:
        sock.close()
    assert order[0] == "listen"
    assert "tick" in order


def test_schedule_job_id_includes_cron_and_body():
    path = "/mcp/tools/weekly_okr_pulse"
    bare = schedule_job_id("product", path)
    assert bare == "bigas-monday-okr-pulse"
    first = schedule_job_id("product", path, "0 9 * * 1", {"propose_work": False})
    second = schedule_job_id("product", path, "30 9 * * 1", {"propose_work": False})
    third = schedule_job_id("product", path, "0 9 * * 1", {"propose_work": True})
    assert len({bare, first, second, third}) == 4
    assert schedule_job_id("product", path, "0 9 * * 1", {"propose_work": False}) == first


def test_assign_schedule_job_ids_unique_path_keeps_bare_id():
    rows = runnable_schedules_for_modules(["product"])
    assert any(row.job_id == "bigas-monday-okr-pulse" for row in rows)
    ids = assign_schedule_job_ids(
        [
            (
                "product",
                ScheduleDeclaration(
                    "/mcp/tools/weekly_okr_pulse",
                    "0 9 * * 1",
                    {"propose_work": False},
                ),
            )
        ]
    )
    assert ids == ("bigas-monday-okr-pulse",)


def test_assign_schedule_job_ids_same_path_do_not_collide():
    entries = [
        (
            "product",
            ScheduleDeclaration(
                "/mcp/tools/weekly_okr_pulse",
                "0 9 * * 1",
                {"propose_work": False},
            ),
        ),
        (
            "product",
            ScheduleDeclaration(
                "/mcp/tools/weekly_okr_pulse",
                "0 10 * * 1",
                {"propose_work": True},
            ),
        ),
        (
            "marketing",
            ScheduleDeclaration("/custom/hook", "0 1 * * *", {"x": 1}),
        ),
        (
            "marketing",
            ScheduleDeclaration("/custom/hook", "0 1 * * *", {"x": 2}),
        ),
    ]
    ids = assign_schedule_job_ids(entries)
    assert len(ids) == len(set(ids)) == 4
    assert "bigas-monday-okr-pulse" not in ids


def test_scheduler_run_cli_exit_status(monkeypatch):
    from bigas.modules.active import reset_active_modules_for_tests
    from bigas.scheduler.__main__ import _cli

    monkeypatch.setenv("BIGAS_MODULES", "product")
    reset_active_modules_for_tests()

    class Resp:
        def __init__(self, code: int):
            self.status_code = code
            self.text = "nope"

    state = {"code": 500}

    def fake_post(url, json, headers, timeout):
        if state["code"] == 0:
            raise requests.ConnectionError("refused")
        return Resp(state["code"])

    monkeypatch.setattr("bigas.scheduler.runner.requests.post", fake_post)
    assert _cli(["run", "bigas-monday-okr-pulse"]) == 1
    state["code"] = 0
    assert _cli(["run", "bigas-monday-okr-pulse"]) == 1
    state["code"] = 200
    assert _cli(["run", "bigas-monday-okr-pulse"]) == 0


def test_scheduler_run_cli_path_overrides_known_job(monkeypatch):
    from bigas.modules.active import reset_active_modules_for_tests
    from bigas.scheduler.__main__ import _cli

    monkeypatch.setenv("BIGAS_MODULES", "product")
    reset_active_modules_for_tests()
    captured = {}

    class Resp:
        status_code = 200
        text = "ok"

    def fake_post(url, json, headers, timeout):
        captured["url"] = url
        captured["json"] = json
        return Resp()

    monkeypatch.setattr("bigas.scheduler.runner.requests.post", fake_post)
    assert _cli(["run", "bigas-monday-okr-pulse", "--path", "/custom/override"]) == 0
    assert captured["url"].endswith("/custom/override")
    assert captured["json"] == {"propose_work": False, "post_to_discord": True}


def test_scheduler_list_does_not_create_lock_dir(monkeypatch, tmp_path: Path):
    from bigas.modules.active import reset_active_modules_for_tests
    from bigas.scheduler.__main__ import _cli

    monkeypatch.setenv("BIGAS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BIGAS_MODULES", "product")
    reset_active_modules_for_tests()
    assert _cli(["list"]) == 0
    assert not (tmp_path / "data" / "locks").exists()
    assert not (tmp_path / "data").exists()