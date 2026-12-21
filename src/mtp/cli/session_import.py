"""Explicit, loss-averse import of one local MTPX JSON snapshot to a new SQLite file."""

from __future__ import annotations

import argparse
from contextlib import closing
from decimal import Decimal, InvalidOperation
import json
import math
import os
from pathlib import Path
import sys
import tempfile
from typing import Any

from ..session_store import SQLiteSessionStore, _publish_new_file

_COLUMNS = {"session_id", "user_id", "metadata", "messages", "runs", "created_at", "updated_at"}
_REQUIRED = _COLUMNS - {"user_id"}
_RUN_STRINGS = {"run_id", "input", "final_text", "created_at"}
_RUN_COLUMNS = _RUN_STRINGS | {"cancelled", "paused", "total_tool_calls"}


class _InvalidImport(ValueError):
    """A diagnostic safe to show without disclosing the source rows."""


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise _InvalidImport("Source contains a repeated JSON field.")
    return obj


def _finite_number(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value):
        raise _InvalidImport("Source contains an unsupported non-finite number.")
    # Re-encoding a JSON document must not round imported metadata to a
    # different decimal value. Ordinary json.dumps(float) values round-trip.
    try:
        exact = Decimal(raw) == Decimal(str(value))
    except InvalidOperation:
        exact = False
    if not exact:
        raise _InvalidImport("A JSON number cannot be imported without rounding.")
    return value


def _rows(source: Path) -> list[dict[str, Any]]:
    if not source.is_file():
        raise _InvalidImport("Source must be an existing regular JSON file.")
    with source.open(encoding="utf-8") as handle:
        try:
            records = json.load(handle, object_pairs_hook=_unique_object,
                                parse_constant=_finite_number, parse_float=_finite_number)
        except _InvalidImport:
            raise
        except (ValueError, RecursionError):
            raise _InvalidImport("Source is not a supported UTF-8 JSON snapshot.") from None
    if not isinstance(records, list):
        raise _InvalidImport("Source must contain an array of session records.")
    seen = set()
    for index, row in enumerate(records, 1):
        if not isinstance(row, dict) or not _REQUIRED <= row.keys() <= _COLUMNS:
            raise _InvalidImport(f"Record {index} has missing or unsupported fields.")
        sid = row["session_id"]
        if not isinstance(sid, str) or not sid.strip() or sid in seen:
            raise _InvalidImport(f"Record {index} has an empty, invalid or repeated session ID.")
        seen.add(sid)
        if any(not isinstance(row[key], str) or not row[key].strip() for key in ("created_at", "updated_at")):
            raise _InvalidImport(f"Record {index} needs original timestamps.")
        if row.get("user_id") is not None and not isinstance(row["user_id"], str):
            raise _InvalidImport(f"Record {index} has an invalid user ID.")
        for key in ("session_id", "user_id", "created_at", "updated_at"):
            try:
                if row.get(key) is not None:
                    row[key].encode("utf-8")
            except UnicodeEncodeError:
                raise _InvalidImport(f"Record {index} has a non-UTF-8 text column.") from None
        if not isinstance(row["metadata"], dict) or any(
            not isinstance(row[key], list) or any(not isinstance(item, dict) for item in row[key])
            for key in ("messages", "runs")
        ):
            raise _InvalidImport(f"Record {index} has invalid metadata, messages or runs.")
        for run in row["runs"]:
            if (not _RUN_STRINGS <= run.keys() <= _RUN_COLUMNS
                    or any(not isinstance(run[key], str) for key in _RUN_STRINGS)
                    or not run["created_at"].strip()
                    or any(type(run.get(key, False)) is not bool for key in ("cancelled", "paused"))
                    or type(run.get("total_tool_calls", 0)) is not int):
                raise _InvalidImport(f"Record {index} has unsupported run data.")
    return records


def _require_new_path(target: Path) -> None:
    # lexists also rejects dangling links. This check is not the exclusive create;
    # _publish_new_file is what prevents replacement if another creator races us.
    if not target.parent.is_dir():
        raise _InvalidImport("The destination directory must already exist.")
    if os.path.lexists(target) or any(os.path.lexists(str(target) + suffix) for suffix in ("-journal", "-wal", "-shm")):
        raise _InvalidImport("Destination or database sidecar already exists; choose a new file.")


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
    except _InvalidImport as exc:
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
