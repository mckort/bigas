"""Unit tests for scripts/prune_secret_versions.py pruning logic."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from prune_secret_versions import (  # noqa: E402
    VersionRow,
    build_version_rows,
    destroy_versions,
    estimate_monthly_savings,
    estimate_weekly_savings,
    replica_count_from_replication,
    run_prune,
    versions_to_prune,
)


def _v(vid: str, day: int, state: str = "ENABLED", latest: bool = False) -> VersionRow:
    return VersionRow(
        resource_name=f"projects/p/secrets/s/versions/{vid}",
        version_id=vid,
        state=state,
        create_time=datetime(2025, 1, day, tzinfo=timezone.utc),
        is_latest_alias=latest,
    )


def test_versions_to_prune_keeps_newest_n():
    versions = [_v("1", 1), _v("2", 2), _v("3", 3), _v("4", 4), _v("5", 5)]
    kept, destroy = versions_to_prune(versions, keep=3)
    assert {x.version_id for x in kept} == {"5", "4", "3"}
    assert {x.version_id for x in destroy} == {"2", "1"}


def test_versions_to_prune_does_not_consider_destroyed_state_in_input():
    """Callers filter DESTROYED versions before pruning; only active rows are passed."""
    versions = [_v("2", 2), _v("3", 3), _v("4", 4)]
    kept, destroy = versions_to_prune(versions, keep=1)
    assert {x.version_id for x in kept} == {"4"}
    assert {x.version_id for x in destroy} == {"3", "2"}


def test_versions_to_prune_always_keeps_latest_alias():
    versions = [_v("1", 1), _v("2", 2, latest=True), _v("3", 3), _v("4", 4)]
    kept, destroy = versions_to_prune(versions, keep=2)
    assert {x.version_id for x in kept} == {"4", "3", "2"}
    assert {x.version_id for x in destroy} == {"1"}


def test_versions_to_prune_tie_breaks_on_numeric_version_id():
    same = datetime(2025, 1, 1, tzinfo=timezone.utc)
    versions = [
        VersionRow("projects/p/secrets/s/versions/2", "2", "ENABLED", same),
        VersionRow("projects/p/secrets/s/versions/9", "9", "ENABLED", same),
        VersionRow("projects/p/secrets/s/versions/5", "5", "ENABLED", same),
    ]
    kept, destroy = versions_to_prune(versions, keep=1)
    assert [x.version_id for x in kept] == ["9"]
    assert {x.version_id for x in destroy} == {"5", "2"}


def test_estimate_savings():
    monthly = estimate_monthly_savings(10, replica_count=2)
    assert monthly == pytest.approx(1.2)
    assert estimate_weekly_savings(monthly) == pytest.approx(monthly * 12 / 52)


def test_replica_count_automatic():
    repl = MagicMock()
    repl.automatic = MagicMock()
    repl.user_managed = None
    n, summary = replica_count_from_replication(repl)
    assert n == 1
    assert "automatic" in summary


def test_replica_count_user_managed():
    repl = MagicMock()
    repl.automatic = None
    rep_a = MagicMock(location="us-east1")
    rep_b = MagicMock(location="us-west1")
    repl.user_managed = MagicMock(replicas=[rep_a, rep_b])
    n, summary = replica_count_from_replication(repl)
    assert n == 2
    assert "user-managed" in summary


def test_replica_count_user_managed_wins_when_automatic_is_default_message():
    """Unset protobuf oneof arms can still be a non-None empty message."""
    repl = MagicMock()
    repl.automatic = MagicMock()
    rep_a = MagicMock(location="europe-west1")
    rep_b = MagicMock(location="us-central1")
    repl.user_managed = MagicMock(replicas=[rep_a, rep_b])
    n, summary = replica_count_from_replication(repl)
    assert n == 2
    assert summary.startswith("user-managed")


def test_build_version_rows_skips_destroyed_and_marks_latest():
    ver_old = MagicMock()
    ver_old.state = 1  # ENABLED in proto enum often 1
    ver_old.name = "projects/p/secrets/s/versions/7"
    ver_old.create_time = datetime(2025, 3, 1, tzinfo=timezone.utc)

    ver_gone = MagicMock()
    ver_gone.state = 3
    ver_gone.name = "projects/p/secrets/s/versions/6"
    ver_gone.create_time = datetime(2025, 2, 1, tzinfo=timezone.utc)

    rows = build_version_rows(
        [ver_old, ver_gone],
        latest_version_resource="projects/p/secrets/s/versions/7",
    )
    assert len(rows) == 1
    assert rows[0].version_id == "7"
    assert rows[0].is_latest_alias is True


def test_build_version_rows_matches_latest_by_version_id_not_project_prefix():
    ver = MagicMock()
    ver.state = 1
    ver.name = "projects/123456789/secrets/s/versions/7"
    ver.create_time = datetime(2025, 3, 1, tzinfo=timezone.utc)

    rows = build_version_rows(
        [ver],
        latest_version_resource="projects/my-proj/secrets/s/versions/7",
    )
    assert len(rows) == 1
    assert rows[0].is_latest_alias is True


def test_destroy_versions_dry_run_never_calls_client():
    client = MagicMock()
    destroy = [_v("1", 1)]
    n = destroy_versions(client, destroy, execute=False)
    assert n == 0
    client.destroy_secret_version.assert_not_called()


def test_destroy_versions_execute_calls_client():
    client = MagicMock()
    destroy = [_v("1", 1), _v("2", 2)]
    n = destroy_versions(client, destroy, execute=True)
    assert n == 2
    assert client.destroy_secret_version.call_count == 2


def test_run_prune_dry_run_lists_but_does_not_destroy():
    client = MagicMock()
    secret = MagicMock()
    secret.name = "projects/acme/secrets/API_KEY"
    secret.replication = MagicMock(automatic=MagicMock(), user_managed=None)

    ver_a = MagicMock()
    ver_a.state = 1
    ver_a.name = "projects/acme/secrets/API_KEY/versions/2"
    ver_a.create_time = datetime(2025, 6, 2, tzinfo=timezone.utc)
    ver_b = MagicMock()
    ver_b.state = 1
    ver_b.name = "projects/acme/secrets/API_KEY/versions/1"
    ver_b.create_time = datetime(2025, 6, 1, tzinfo=timezone.utc)

    client.list_secrets.return_value = [secret]
    client.list_secret_versions.return_value = [ver_a, ver_b]
    latest_ver = MagicMock()
    latest_ver.name = "projects/acme/secrets/API_KEY/versions/2"
    client.get_secret_version.return_value = latest_ver

    code = run_prune("acme", keep=1, execute=False, secret_filter=None, client=client)
    assert code == 0
    client.destroy_secret_version.assert_not_called()


def test_run_prune_execute_destroys_old_versions():
    client = MagicMock()
    secret = MagicMock()
    secret.name = "projects/acme/secrets/API_KEY"
    secret.replication = MagicMock(automatic=MagicMock(), user_managed=None)

    ver_a = MagicMock()
    ver_a.state = 1
    ver_a.name = "projects/acme/secrets/API_KEY/versions/2"
    ver_a.create_time = datetime(2025, 6, 2, tzinfo=timezone.utc)
    ver_b = MagicMock()
    ver_b.state = 1
    ver_b.name = "projects/acme/secrets/API_KEY/versions/1"
    ver_b.create_time = datetime(2025, 6, 1, tzinfo=timezone.utc)

    client.list_secrets.return_value = [secret]
    client.list_secret_versions.return_value = [ver_a, ver_b]
    latest_ver = MagicMock()
    latest_ver.name = "projects/acme/secrets/API_KEY/versions/2"
    client.get_secret_version.return_value = latest_ver

    code = run_prune("acme", keep=1, execute=True, secret_filter=None, client=client)
    assert code == 0
    client.destroy_secret_version.assert_called_once_with(
        request={"name": "projects/acme/secrets/API_KEY/versions/1"}
    )


def test_run_prune_resolves_latest_from_secret_resource_name():
    client = MagicMock()
    secret = MagicMock()
    secret.name = "projects/123456789/secrets/API_KEY"
    secret.replication = MagicMock(automatic=MagicMock(), user_managed=None)

    ver = MagicMock()
    ver.state = 1
    ver.name = "projects/123456789/secrets/API_KEY/versions/4"
    ver.create_time = datetime(2025, 6, 2, tzinfo=timezone.utc)

    client.list_secrets.return_value = [secret]
    client.list_secret_versions.return_value = [ver]
    latest_ver = MagicMock()
    latest_ver.name = "projects/my-proj/secrets/API_KEY/versions/4"
    client.get_secret_version.return_value = latest_ver

    code = run_prune("my-proj", keep=1, execute=False, secret_filter=None, client=client)
    assert code == 0
    client.get_secret_version.assert_called_once_with(
        request={"name": "projects/123456789/secrets/API_KEY/versions/latest"}
    )


def test_run_prune_secret_filter_accepts_full_resource_path():
    client = MagicMock()
    secret = MagicMock()
    secret.name = "projects/acme/secrets/API_KEY"
    secret.replication = MagicMock(automatic=MagicMock(), user_managed=None)

    ver = MagicMock()
    ver.state = 1
    ver.name = "projects/acme/secrets/API_KEY/versions/2"
    ver.create_time = datetime(2025, 6, 2, tzinfo=timezone.utc)

    client.list_secrets.return_value = [secret]
    client.list_secret_versions.return_value = [ver]
    client.get_secret_version.side_effect = Exception("no latest")

    code = run_prune(
        "acme",
        keep=1,
        execute=False,
        secret_filter="projects/acme/secrets/API_KEY",
        client=client,
    )
    assert code == 0
    client.list_secret_versions.assert_called_once()


def test_run_prune_execute_reports_destroy_versions_return_value(capsys, monkeypatch):
    client = MagicMock()
    secret = MagicMock()
    secret.name = "projects/acme/secrets/API_KEY"
    secret.replication = MagicMock(automatic=MagicMock(), user_managed=None)

    ver_a = MagicMock()
    ver_a.state = 1
    ver_a.name = "projects/acme/secrets/API_KEY/versions/2"
    ver_a.create_time = datetime(2025, 6, 2, tzinfo=timezone.utc)
    ver_b = MagicMock()
    ver_b.state = 1
    ver_b.name = "projects/acme/secrets/API_KEY/versions/1"
    ver_b.create_time = datetime(2025, 6, 1, tzinfo=timezone.utc)

    client.list_secrets.return_value = [secret]
    client.list_secret_versions.return_value = [ver_a, ver_b]
    latest_ver = MagicMock()
    latest_ver.name = "projects/acme/secrets/API_KEY/versions/2"
    client.get_secret_version.return_value = latest_ver

    monkeypatch.setattr(
        "prune_secret_versions.destroy_versions",
        lambda _client, _destroy, execute: 4 if execute else 0,
    )

    code = run_prune("acme", keep=1, execute=True, secret_filter=None, client=client)
    assert code == 0
    assert "Destroyed 4 secret version(s)." in capsys.readouterr().out