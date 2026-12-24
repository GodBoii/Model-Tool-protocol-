"""Explicit, loss-averse import of one local MTPX JSON snapshot to a new SQLite file."""

from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Any

from ..session_store import SQLiteSessionStore, _publish_new_file
from .session_snapshot import _InvalidSnapshot, _finite_number, _unique_object, _validate_record


def _rows(source: Path) -> list[dict[str, Any]]:
    if not source.is_file():
        raise _InvalidSnapshot("Source must be an existing regular JSON file.")
    with source.open(encoding="utf-8") as handle:
        try:
            records = json.load(handle, object_pairs_hook=_unique_object,
                                parse_constant=_finite_number, parse_float=_finite_number)
        except _InvalidSnapshot:
            raise
        except (ValueError, RecursionError):
            raise _InvalidSnapshot("Source is not a supported UTF-8 JSON snapshot.") from None
    if not isinstance(records, list):
        raise _InvalidSnapshot("Source must contain an array of session records.")
    seen: set[str] = set()
    for index, row in enumerate(records, 1):
        _validate_record(row, index, seen)
    return records


def _require_new_path(target: Path) -> None:
    # lexists also rejects dangling links. This check is not the exclusive create;
    # _publish_new_file is what prevents replacement if another creator races us.
    if not target.parent.is_dir():
        raise _InvalidSnapshot("The destination directory must already exist.")
    if os.path.lexists(target) or any(os.path.lexists(str(target) + suffix) for suffix in ("-journal", "-wal", "-shm")):
        raise _InvalidSnapshot("Destination or database sidecar already exists; choose a new file.")


def _sql_row(row: dict) -> tuple:
    blobs = (json.dumps(row[key], ensure_ascii=True, allow_nan=False) for key in ("metadata", "messages", "runs"))
    return (row["session_id"], row.get("user_id"), *blobs, row["created_at"], row["updated_at"])


def _write_snapshot(target: Path, records: list[dict]) -> None:
    # Populate a scratch file in the destination filesystem. An error or competing
    # creator never leaves a partially imported database at the requested path.
    with tempfile.TemporaryDirectory(prefix=".mtp-import-", dir=target.parent) as temp:
        path = Path(temp) / "import.sqlite3"
        store = SQLiteSessionStore(db_path=path)
        with closing(store._connect()) as conn, conn:
            conn.executemany(
                "INSERT INTO mtp_sessions (session_id,user_id,metadata,messages,runs,created_at,updated_at)"
                " VALUES (?,?,?,?,?,?,?)", map(_sql_row, records),
            )
        _require_new_path(target)
        _publish_new_file(path, target)


def run_session_import(args: argparse.Namespace) -> int:
    try:
        import sqlite3
    except ImportError:
        print("Session import requires Python's sqlite3 module.", file=sys.stderr)
        return 1
    try:
        target = args.sqlite.expanduser().absolute()
        _require_new_path(target)
        records = _rows(args.source.expanduser())
        if args.apply:
            _write_snapshot(target, records)
    except _InvalidSnapshot as exc:
        print(f"Cannot import sessions: {exc}", file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error, RecursionError, RuntimeError):
        print("Cannot import sessions: check local file access and SQLite availability.", file=sys.stderr)
        return 1
    counts = {"mode": "applied" if args.apply else "preview", "sessions": len(records),
              "messages": sum(len(r["messages"]) for r in records), "runs": sum(len(r["runs"]) for r in records)}
    if args.json:
        print(json.dumps(counts))
    else:
        print("{mode}: {sessions} sessions, {messages} messages, {runs} runs.".format(**counts))
        if not args.apply:
            print("No files changed. Add --apply to create a new SQLite database.")
    return 0
