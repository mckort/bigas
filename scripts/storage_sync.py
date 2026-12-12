#!/usr/bin/env python3
"""Bidirectional sync between Firestore/GCS and SQLite/local disk."""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any, Iterator, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Sync Bigas storage between cloud and local SQLite.")
    parser.add_argument(
        "--direction",
        required=True,
        choices=("firestore-to-sqlite", "sqlite-to-firestore"),
        help="Copy direction",
    )
    parser.add_argument("--data-dir", default=None, help="BIGAS_DATA_DIR for SQLite/disk (default ./data)")
    parser.add_argument("--docs-only", action="store_true", help="Sync document collections only")
    parser.add_argument("--files-only", action="store_true", help="Sync file blobs only")
    parser.add_argument("--dry-run", action="store_true", help="Print counts only; do not write")
    return parser.parse_args()


def _sqlite_iter(sqlite_docs: Any) -> Iterator[Tuple[str, str, dict]]:
    for coll in sqlite_docs.list_collections():
        for doc_id, data in sqlite_docs.iter_collection(coll):
            yield coll, doc_id, data


def _put_doc(dst: Any, coll: str, doc_id: str, data: dict) -> None:
    if hasattr(dst, "put_migration_document"):
        dst.put_migration_document(coll, doc_id, data)
    else:
        dst.put(coll, doc_id, data)


def main() -> int:
    args = _parse_args()
    if args.docs_only and args.files_only:
        print("Choose at most one of --docs-only and --files-only", file=sys.stderr)
        return 2

    sync_docs = not args.files_only
    sync_files = not args.docs_only

    if args.data_dir:
        os.environ["BIGAS_DATA_DIR"] = args.data_dir

    from bigas.storage.disk import DiskFileStore
    from bigas.storage.factory import default_data_dir
    from bigas.storage.firestore import FirestoreDocumentStore
    from bigas.storage.gcs import GcsFileStore
    from bigas.storage.sqlite import SQLiteDocumentStore
    from bigas.storage_mode import firestore_project_id

    project_id = firestore_project_id()
    if not project_id:
        print("GCP project id is required (FIREBASE_PROJECT_ID / GOOGLE_PROJECT_ID).", file=sys.stderr)
        return 1
    bucket = (os.environ.get("STORAGE_BUCKET_NAME") or "").strip()
    if sync_files and not bucket:
        print("STORAGE_BUCKET_NAME is required for file sync.", file=sys.stderr)
        return 1

    data_dir = default_data_dir()
    sqlite_docs = SQLiteDocumentStore(data_dir / "bigas.db")
    disk_files = DiskFileStore(data_dir / "files")
    firestore_docs = FirestoreDocumentStore(project_id)
    gcs_files = GcsFileStore(bucket) if bucket else None

    if args.direction == "firestore-to-sqlite":
        src_docs, dst_docs = firestore_docs, sqlite_docs
        src_files, dst_files = gcs_files, disk_files
    else:
        src_docs, dst_docs = sqlite_docs, firestore_docs
        src_files, dst_files = disk_files, gcs_files

    if sync_docs:
        counts: dict[str, int] = {}
        total = 0

        def _iter_docs() -> Iterator[Tuple[str, str, dict]]:
            if hasattr(src_docs, "iter_migration_documents"):
                yield from src_docs.iter_migration_documents()
            else:
                yield from _sqlite_iter(src_docs)

        for coll, doc_id, data in _iter_docs():
            counts[coll] = counts.get(coll, 0) + 1
            if not args.dry_run:
                _put_doc(dst_docs, coll, doc_id, data)
        for coll in sorted(counts):
            print(f"documents {coll}: {counts[coll]}")
        total = sum(counts.values())
        print(f"documents total: {total}")

    if sync_files and src_files and dst_files:
        paths = [path for path in src_files.list() if path and not path.endswith("/")]
        print(f"files: {len(paths)}")
        if args.dry_run:
            prefixes: dict[str, int] = {}
            for path in paths:
                prefix = path.split("/", 1)[0] if "/" in path else path or "(root)"
                prefixes[prefix] = prefixes.get(prefix, 0) + 1
            for prefix, count in sorted(prefixes.items()):
                print(f"  prefix {prefix}: {count}")
        else:
            for path in paths:
                payload = src_files.read(path)
                if payload is not None:
                    dst_files.write(path, payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())