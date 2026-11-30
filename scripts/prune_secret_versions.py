#!/usr/bin/env python3
"""
Audit and prune obsolete Google Secret Manager versions to cut replica storage spend.

Dry-run by default; pass --execute to destroy versions. Keeps the newest ``--keep`` versions
per secret (including the one aliased as ``latest`` when present).

  python scripts/prune_secret_versions.py --project my-gcp-project
  python scripts/prune_secret_versions.py --project my-gcp-project --execute
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable, Sequence

# USD per secret version per replica location per month (Secret Manager storage SKU).
COST_PER_VERSION_MONTH_PER_REPLICA = 0.06


@dataclass(frozen=True)
class VersionRow:
    """Lightweight view of a secret version for pruning decisions and tests."""

    resource_name: str
    version_id: str
    state: str
    create_time: datetime
    is_latest_alias: bool = False


@dataclass(frozen=True)
class SecretAudit:
    secret_id: str
    replication_summary: str
    replica_count: int
    versions: tuple[VersionRow, ...]
    keep: tuple[VersionRow, ...]
    destroy: tuple[VersionRow, ...]


def replica_count_from_replication(replication) -> tuple[int, str]:
    """Return (replica_count, human-readable replication summary)."""
    if replication is None:
        return 1, "unknown (assume 1 replica)"
    # Protobuf may hand back an empty default submessage for an unset oneof arm.
    # Prefer user-managed replicas when they are present, then fall back to automatic.
    user = replication.user_managed
    if user and user.replicas:
        locations = [r.location for r in user.replicas if r.location]
        n = len(locations) or 1
        locs = ", ".join(sorted(locations)) if locations else "user-managed"
        return n, f"user-managed ({locs})"
    if replication.automatic is not None:
        # Automatic replication bills per managed replica; 1 is the usual minimum for costing.
        return 1, "automatic"
    return 1, "user-managed (no locations listed)"


def _parse_version_id(resource_name: str) -> str:
    # projects/p/secrets/s/versions/v
    return resource_name.rsplit("/", 1)[-1]


def _state_name(state) -> str:
    try:
        from google.cloud.secretmanager_v1.types import SecretVersion

        if state == SecretVersion.State.ENABLED:
            return "ENABLED"
        if state == SecretVersion.State.DISABLED:
            return "DISABLED"
        if state == SecretVersion.State.DESTROYED:
            return "DESTROYED"
    except Exception:
        pass
    name = getattr(state, "name", None) or str(state)
    if "DESTROYED" in name:
        return "DESTROYED"
    if "DISABLED" in name:
        return "DISABLED"
    return "ENABLED"


def _to_datetime(ts) -> datetime:
    if ts is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    if isinstance(ts, datetime):
        return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
    # protobuf Timestamp
    return ts.ToDatetime().replace(tzinfo=timezone.utc)


def versions_to_prune(
    versions: Sequence[VersionRow],
    keep: int,
) -> tuple[tuple[VersionRow, ...], tuple[VersionRow, ...]]:
    """
    Split versions into those to retain vs destroy.

    Retains the ``keep`` newest non-destroyed versions, and always retains any version
    marked ``is_latest_alias``.
    """
    if keep < 1:
        raise ValueError("keep must be at least 1")

    active = [v for v in versions if v.state != "DESTROYED"]
    # create_time alone is not unique; the numeric version id keeps the choice stable.
    active.sort(
        key=lambda v: (v.create_time, int(v.version_id) if v.version_id.isdigit() else 0),
        reverse=True,
    )

    kept_ids: set[str] = set()
    kept: list[VersionRow] = []
    for v in active[:keep]:
        kept.append(v)
        kept_ids.add(v.version_id)
    for v in active:
        if v.is_latest_alias and v.version_id not in kept_ids:
            kept.append(v)
            kept_ids.add(v.version_id)

    destroy = [v for v in active if v.version_id not in kept_ids]
    return tuple(kept), tuple(destroy)


def estimate_monthly_savings(destroy_count: int, replica_count: int) -> float:
    return destroy_count * replica_count * COST_PER_VERSION_MONTH_PER_REPLICA


def estimate_weekly_savings(monthly: float) -> float:
    return monthly * 12 / 52


def build_version_rows(
    raw_versions: Iterable,
    latest_version_resource: str | None,
) -> list[VersionRow]:
    rows: list[VersionRow] = []
    latest_vid = _parse_version_id(latest_version_resource) if latest_version_resource else None
    for ver in raw_versions:
        state = _state_name(ver.state)
        if state == "DESTROYED":
            continue
        resource = ver.name
        vid = _parse_version_id(resource)
        # Compare version ids. Secret names may use a project id or a project number.
        is_latest = bool(latest_vid and vid == latest_vid)
        rows.append(
            VersionRow(
                resource_name=resource,
                version_id=vid,
                state=state,
                create_time=_to_datetime(ver.create_time),
                is_latest_alias=is_latest,
            )
        )
    return rows


def _resolve_latest_version_name(client, secret_name: str) -> str | None:
    """Return the resource name of the version aliased as ``latest``, if any."""
    latest = f"{secret_name}/versions/latest"
    try:
        ver = client.get_secret_version(request={"name": latest})
        return ver.name
    except Exception:
        return None


def audit_secret(client, secret, keep: int) -> SecretAudit:
    secret_id = secret.name.rsplit("/", 1)[-1]
    replica_count, repl_summary = replica_count_from_replication(secret.replication)
    parent = secret.name
    raw = list(client.list_secret_versions(request={"parent": parent}))
    latest_name = _resolve_latest_version_name(client, parent)
    rows = build_version_rows(raw, latest_name)
    kept, destroy = versions_to_prune(rows, keep)
    return SecretAudit(
        secret_id=secret_id,
        replication_summary=repl_summary,
        replica_count=replica_count,
        versions=tuple(rows),
        keep=kept,
        destroy=destroy,
    )


def destroy_versions(client, destroy: Sequence[VersionRow], execute: bool) -> int:
    destroyed = 0
    for v in destroy:
        if not execute:
            continue
        client.destroy_secret_version(request={"name": v.resource_name})
        destroyed += 1
    return destroyed


def print_audit(audits: Sequence[SecretAudit], execute: bool) -> None:
    total_destroy = sum(len(a.destroy) for a in audits)
    total_replica_weighted = sum(len(a.destroy) * a.replica_count for a in audits)
    monthly = total_replica_weighted * COST_PER_VERSION_MONTH_PER_REPLICA
    weekly = estimate_weekly_savings(monthly)

    mode = "EXECUTE" if execute else "DRY-RUN"
    print(f"\n=== Secret version prune ({mode}) ===\n")
    for a in audits:
        if not a.versions:
            continue
        print(f"Secret: {a.secret_id}")
        print(f"  Replication: {a.replication_summary} ({a.replica_count} replica(s) for costing)")
        print(f"  Active versions: {len(a.versions)}  keep: {len(a.keep)}  to destroy: {len(a.destroy)}")
        if a.keep:
            keep_ids = ", ".join(v.version_id for v in sorted(a.keep, key=lambda x: x.create_time, reverse=True))
            print(f"  Keeping version id(s): {keep_ids}")
        for v in a.destroy:
            print(f"  - destroy {v.version_id} ({v.state}, created {v.create_time.isoformat()})")
        if a.destroy:
            m = estimate_monthly_savings(len(a.destroy), a.replica_count)
            print(f"  Est. savings if pruned: ${m:.2f}/month (${estimate_weekly_savings(m):.2f}/week)")
        print()

    print("--- Summary ---")
    print(f"Versions marked to destroy: {total_destroy}")
    print(f"Replica-weighted version slots freed: {total_replica_weighted}")
    print(f"Estimated savings: ${monthly:.2f}/month (${weekly:.2f}/week)")
    if not execute and total_destroy:
        print("\nNo changes made. Re-run with --execute to destroy the versions listed above.")


def resolve_project_id(explicit: str | None) -> str:
    if explicit and explicit.strip():
        return explicit.strip()
    import os

    for key in ("GOOGLE_PROJECT_ID", "GOOGLE_CLOUD_PROJECT", "GCLOUD_PROJECT"):
        val = (os.environ.get(key) or "").strip()
        if val:
            return val
    try:
        import google.auth

        _, project = google.auth.default()
        if project:
            return project
    except Exception:
        pass
    print(
        "No GCP project. Set --project or GOOGLE_PROJECT_ID / GOOGLE_CLOUD_PROJECT.",
        file=sys.stderr,
    )
    sys.exit(1)


def run_prune(
    project: str,
    keep: int,
    execute: bool,
    secret_filter: str | None,
    client=None,
) -> int:
    if client is None:
        from google.cloud import secretmanager

        client = secretmanager.SecretManagerServiceClient()

    parent = f"projects/{project}"
    secrets = list(client.list_secrets(request={"parent": parent}))
    if secret_filter:
        secret_filter = secret_filter.rsplit("/", 1)[-1]
        secrets = [s for s in secrets if s.name.rsplit("/", 1)[-1] == secret_filter]
        if not secrets:
            print(f"No secret named {secret_filter!r} in project {project}.", file=sys.stderr)
            return 1

    audits: list[SecretAudit] = []
    for secret in sorted(secrets, key=lambda s: s.name):
        audits.append(audit_secret(client, secret, keep))

    print_audit(audits, execute)
    if execute:
        total = 0
        for a in audits:
            total += destroy_versions(client, a.destroy, execute=True)
        print(f"\nDestroyed {total} secret version(s).")
    return 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Audit and prune old Secret Manager versions (dry-run by default).",
    )
    parser.add_argument(
        "--project",
        help="GCP project id (default: GOOGLE_PROJECT_ID or gcloud default)",
    )
    parser.add_argument(
        "--keep",
        type=int,
        default=3,
        help="Number of newest non-destroyed versions to retain per secret (default: 3)",
    )
    parser.add_argument(
        "--secret",
        help="Only process this secret id (name), not the whole project",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Destroy versions (default is dry-run only)",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    args = parse_args(argv)
    if args.keep < 1:
        print("--keep must be at least 1", file=sys.stderr)
        sys.exit(1)
    project = resolve_project_id(args.project)
    code = run_prune(
        project=project,
        keep=args.keep,
        execute=args.execute,
        secret_filter=args.secret,
    )
    sys.exit(code)


if __name__ == "__main__":
    main()