"""Offline, read-only summaries of local JSON and SQLite session stores."""

from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import stat
import sys
from typing import TYPE_CHECKING, Iterator

from ..session_store import JsonSessionStore, SQLiteSessionStore
from .session_lookup import AmbiguousSessionID, resolve_session_id

if TYPE_CHECKING:
    import sqlite3


@dataclass(frozen=True)
class _SessionSummary:
    session_id: str
    created_at: str | None
    updated_at: str | None
    message_count: int
    run_count: int


def _timestamp(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    try:
        # Preserve the historical UTC assumption for timestamps without an
        # offset. A legacy record may not carry its original local timezone.
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError):
        return None


def _read_snapshot(path: Path) -> list[_SessionSummary]:
    # JsonSessionStore.get_session can create a directory/lock on reads.
    # Its writer replaces the JSON atomically, so open the existing snapshot
    # directly instead; no separate cache, lock or credential store is needed.
    with path.open(encoding="utf-8") as source:
        rows = json.load(source)
    if not isinstance(rows, list):
        raise ValueError("Expected an array of session records.")
    summaries = []
    ids = set()
    for index, row in enumerate(rows, 1):
        session_id = row.get("session_id") if isinstance(row, dict) else None
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError(f"Session record {index} has no valid ID.")
        if session_id in ids:
            raise ValueError(f"Session record {index} repeats an ID.")
        ids.add(session_id)
        messages, runs = row.get("messages", []), row.get("runs", [])
        if not isinstance(messages, list) or not isinstance(runs, list):
            raise ValueError(f"Session record {index} has invalid message or run data.")
        summaries.append(_SessionSummary(
            session_id=session_id,
            created_at=_timestamp(row.get("created_at")),
            updated_at=_timestamp(row.get("updated_at")),
            message_count=len(messages),
            run_count=len(runs),
        ))
    return summaries


class _InvalidSQLiteSnapshot(ValueError):
    """Safe diagnostics from opening or checking a closed session database."""


def _sqlite_snapshot_stamp(path: Path) -> tuple[int, ...]:
    for suffix in ("-journal", "-wal", "-shm"):
        if os.path.lexists(path.with_name(path.name + suffix)):
            raise _InvalidSQLiteSnapshot("SQLite inspection requires a closed database without journal sidecars.")
    status = path.stat()
    if not stat.S_ISREG(status.st_mode):
        raise _InvalidSQLiteSnapshot("SQLite inspection requires an ordinary database file.")
    return status.st_dev, status.st_ino, status.st_size, status.st_mtime_ns, status.st_ctime_ns


@contextmanager
def _open_sqlite_snapshot(path: Path) -> Iterator[sqlite3.Connection]:
    try:
        import sqlite3
    except ImportError as exc:
        raise _InvalidSQLiteSnapshot("SQLite inspection requires Python's sqlite3 module.") from exc

    before = _sqlite_snapshot_stamp(path)
    with path.open("rb") as source:
        header = source.read(20)
    if len(header) < 20 or header[:16] != b"SQLite format 3\0":
        raise _InvalidSQLiteSnapshot("The file is not a SQLite database.")
    if header[18:20] != b"\x01\x01":
        raise _InvalidSQLiteSnapshot("SQLite inspection requires a closed, non-WAL database.")

    # A plain read-only SQLite open can create WAL sidecars. Immutable mode
    # prohibits them, but callers must supply a quiescent file. The stamp
    # checks detect ordinary races without claiming to make live reads safe.
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True)) as conn:
            if conn.execute("PRAGMA application_id").fetchone()[0] != SQLiteSessionStore._APPLICATION_ID:
                raise _InvalidSQLiteSnapshot("Existing database is not an MTPX SQLite session store.")
            if conn.execute("PRAGMA user_version").fetchone()[0] != SQLiteSessionStore._SCHEMA_VERSION:
                raise _InvalidSQLiteSnapshot("Unsupported MTPX SQLite session schema version.")
            yield conn
    except sqlite3.Error as exc:
        # SQLite error details can contain file or schema text. Avoid echoing
        # them in the inspection command, including on malformed databases.
        raise _InvalidSQLiteSnapshot("SQLite session database is unreadable or has invalid session data.") from exc

    if _sqlite_snapshot_stamp(path) != before:
        raise _InvalidSQLiteSnapshot("Database changed during inspection; stop writers and retry.")


def _read_sqlite_snapshot(path: Path, *, query: str | None = None) -> list[_SessionSummary]:
    ambiguity = None
    with _open_sqlite_snapshot(path) as conn:
        if query is None:
            rows = _sqlite_counts(conn)
        else:
            try:
                selected = _sqlite_session_id(conn, query)
            except AmbiguousSessionID as exc:
                ambiguity = exc
                selected = None
            rows = [] if selected is None else _sqlite_counts(conn, session_id=selected)
    if ambiguity is not None:
        raise ambiguity
    summaries = []
    for index, (sid, created, updated, messages, runs) in enumerate(rows, 1):
        if not isinstance(sid, str) or not sid.strip():
            raise ValueError(f"Session record {index} has no valid ID.")
        if messages is None or runs is None:
            raise ValueError(f"Session record {index} has invalid message or run data.")
        summaries.append(_SessionSummary(sid, _timestamp(created), _timestamp(updated), messages, runs))
    return summaries


def _sqlite_session_id(conn: sqlite3.Connection, query: str) -> str | None:
    key = query.strip()
    try:
        exact = conn.execute(
            "SELECT session_id FROM mtp_sessions WHERE session_id = ? COLLATE BINARY LIMIT 1", (key,)
        ).fetchone() == (key,)
    except UnicodeEncodeError:
        # Unix argv may contain a surrogate that SQLite cannot bind as text.
        exact = False

    # Even an indexed hit must reject invalid IDs elsewhere in the snapshot.
    # Only the fallback resolver needs to retain IDs for suffix matching.
    ids = []
    invalid_id = False
    for (session_id,) in conn.execute("SELECT session_id FROM mtp_sessions"):
        if not isinstance(session_id, str) or not session_id.strip():
            invalid_id = True
        elif not exact:
            ids.append(session_id)
    if invalid_id:
        raise ValueError("SQLite session database has an invalid session ID.")
    return key if exact else resolve_session_id(ids, query)


def _sqlite_counts(conn: sqlite3.Connection, *, session_id: str | None = None) -> list[tuple]:
    import sqlite3

    try:
        conn.execute("SELECT json_type('[]'), json_array_length('[]')").fetchone()
    except sqlite3.OperationalError as exc:
        raise ValueError("SQLite inspection requires SQLite's JSON functions.") from exc
    sql = """
        SELECT session_id, created_at, updated_at,
            CASE WHEN json_type(messages) = 'array' THEN json_array_length(messages) END,
            CASE WHEN json_type(runs) = 'array' THEN json_array_length(runs) END
        FROM mtp_sessions
    """
    if session_id is not None:
        return conn.execute(sql + "WHERE session_id = ?", (session_id,)).fetchall()
    return conn.execute(sql).fetchall()


def run_sessions(args: argparse.Namespace) -> int:
    from .main import _print_table

    if args.sqlite is not None:
        path = args.sqlite.expanduser().absolute()
    else:
        path = JsonSessionStore(db_path=Path(args.session_db).expanduser()).file_path
    try:
        if args.sqlite is not None:
            query = args.session_id if args.sessions_command == "show" else None
            summaries = _read_sqlite_snapshot(path.resolve(), query=query)
        else:
            summaries = _read_snapshot(path)
    except AmbiguousSessionID as exc:
        print(exc, file=sys.stderr)
        return 2
    except FileNotFoundError:
        print(f"Session store not found: {str(path)!r}", file=sys.stderr)
        return 1
    except (ValueError, OSError) as exc:
        print(f"Cannot read session store: {exc}", file=sys.stderr)
        return 1

    if args.sessions_command == "show":
        if args.sqlite is not None:
            output = summaries[0] if summaries else None
        else:
            records = {item.session_id: item for item in summaries}
            try:
                session_id = resolve_session_id(records, args.session_id)
            except AmbiguousSessionID as exc:
                print(exc, file=sys.stderr)
                return 2
            output = records[session_id] if session_id is not None else None
        if output is None:
            print(f"Session not found: {args.session_id!r}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(asdict(output)))
            return 0
        summaries = [output]
    else:
        summaries.sort(key=lambda row: (row.updated_at or "", row.session_id), reverse=True)
        if args.json:
            print(json.dumps([asdict(item) for item in summaries]))
            return 0

    _print_table(
        ["session_id", "created_at", "updated_at", "messages", "runs"],
        [
            [
                json.dumps(item.session_id)[1:-1],
                item.created_at or "-",
                item.updated_at or "-",
                str(item.message_count),
                str(item.run_count),
            ]
            for item in summaries
        ],
    )
    return 0
