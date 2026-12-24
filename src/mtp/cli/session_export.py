"""Explicit export of a closed local SQLite session store to a new JSON file."""

from __future__ import annotations

import argparse
from functools import partial
import json
import os
from pathlib import Path, PureWindowsPath
import sys
import tempfile
import unicodedata
from typing import Any, TextIO

from ..session_store import _publish_new_file
from .session_snapshot import _COLUMNS, _InvalidSnapshot, _finite_number, _unique_object, _validate_record
from .sessions import _InvalidSQLiteSnapshot, _open_sqlite_snapshot


_WINDOWS_DEVICES = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
_export_number = partial(_finite_number, operation="exported")


def _unsafe_windows_output(path: PureWindowsPath) -> bool:
    """Reject names Win32 may treat as another file, stream or device."""
    name = path.name
    if not name or (path.drive and not path.is_absolute()) or path.as_posix().startswith("//./"):
        return True
    if name.startswith(" ") or name.endswith((" ", ".")) or any(ord(ch) < 32 or ch in '<>:"|?*' for ch in name):
        return True
    stem = name.partition(".")[0].rstrip(" ").upper()
    return stem in _WINDOWS_DEVICES or (
        len(stem) == 4 and stem[:3] in {"COM", "LPT"} and stem[3] in "123456789¹²³"
    )


def _target_path(requested: Path, source: Path, supplied_source: Path) -> Path:
    if requested == Path("-"):
        raise _InvalidSnapshot("Choose a new local output file, not stdout.")
    if os.name == "nt" and _unsafe_windows_output(PureWindowsPath(requested)):
        raise _InvalidSnapshot("Choose an ordinary Windows output filename, not a reserved name, stream or ambiguous path.")
    target = requested.absolute()
    if not target.parent.is_dir():
        raise _InvalidSnapshot("The destination directory must already exist.")
    target = target.parent.resolve() / target.name
    related = {source, supplied_source}
    related.update(path.with_name(path.name + suffix) for path in (source, supplied_source)
                   for suffix in ("-journal", "-wal", "-shm"))
    # Also reject case/normalization aliases in the same directory, where
    # a case-insensitive filesystem could treat a new name as a DB sidecar.
    name = unicodedata.normalize("NFC", target.name).casefold()
    if any(unicodedata.normalize("NFC", path.name).casefold() == name
           and target.parent.samefile(path.parent) for path in related if path.parent.is_dir()):
        raise _InvalidSnapshot("Destination must not be the source database or one of its sidecars.")
    if os.path.lexists(target):
        raise _InvalidSnapshot("Destination already exists; choose a new file.")
    return target


def _decode_column(raw: object) -> Any:
    if not isinstance(raw, str):
        raise _InvalidSnapshot("Session JSON fields must be stored as text.")
    try:
        return json.loads(raw, object_pairs_hook=_unique_object,
                          parse_constant=_export_number, parse_float=_export_number)
    except _InvalidSnapshot:
        raise
    except (ValueError, RecursionError):
        raise _InvalidSnapshot("Session contains invalid JSON data.") from None


def _copy_snapshot(source: Path, stream: TextIO | None = None) -> dict[str, int]:
    counts = {"sessions": 0, "messages": 0, "runs": 0}
    seen: set[str] = set()
    with _open_sqlite_snapshot(source) as conn:
        conn.execute("PRAGMA trusted_schema = OFF")
        # Only the ordinary MTPX session table may be exported; do not use
        # views, virtual tables, generated fields, or silently drop extra columns.
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND rootpage > 0 AND name = 'mtp_sessions'"
        ).fetchone() is None:
            raise _InvalidSnapshot("Unsupported MTPX session table.")
        columns = conn.execute("PRAGMA table_xinfo(mtp_sessions)").fetchall()
        if not columns:  # SQLite before table_xinfo and generated columns
            columns = conn.execute("PRAGMA table_info(mtp_sessions)").fetchall()
        if {column[1] for column in columns} != _COLUMNS or any(len(column) > 6 and column[6] for column in columns):
            raise _InvalidSnapshot("Unsupported MTPX session columns.")
        if stream is not None:
            stream.write("[")
        for index, (sid, owner, metadata, messages, runs, created, updated) in enumerate(conn.execute(
            "SELECT session_id, user_id, metadata, messages, runs, created_at, updated_at FROM mtp_sessions"
        ), 1):
            row = {"session_id": sid, "user_id": owner, "metadata": _decode_column(metadata),
                   "messages": _decode_column(messages), "runs": _decode_column(runs),
                   "created_at": created, "updated_at": updated}
            _validate_record(row, index, seen)
            counts["sessions"] += 1
            counts["messages"] += len(row["messages"])
            counts["runs"] += len(row["runs"])
            # Validate serialization during preview too. The extra array is
            # the actual portable format's outer level; each encoded record is
            # released before the next row, even for a very large store.
            encoded = json.dumps([row], ensure_ascii=True, allow_nan=False, separators=(",", ":"))
            if stream is not None:
                if index > 1:
                    stream.write(",\n")
                stream.write(encoded[1:-1])
        if stream is not None:
            stream.write("]\n")
    return counts


def _apply_export(source: Path, target: Path, supplied_source: Path) -> dict[str, int]:
    with tempfile.TemporaryDirectory(prefix=".mtp-export-", dir=target.parent) as temp:
        staging = Path(temp) / "sessions.json"
        staging.touch(mode=0o600, exist_ok=False)
        with staging.open("w", encoding="utf-8", newline="\n") as stream:
            counts = _copy_snapshot(source, stream)
            stream.flush()
            os.fsync(stream.fileno())
        _target_path(target, source, supplied_source)
        _publish_new_file(staging, target)
    return counts


def run_session_export(args: argparse.Namespace) -> int:
    try:
        supplied = args.sqlite.expanduser().absolute()
        supplied = supplied.parent.resolve() / supplied.name
        source = supplied.resolve()
        target = _target_path(args.output.expanduser(), source, supplied)
        counts = (_apply_export(source, target, supplied) if args.apply else _copy_snapshot(source))
    except KeyboardInterrupt:
        print("Session export interrupted.", file=sys.stderr)
        return 130
    except (_InvalidSnapshot, _InvalidSQLiteSnapshot) as exc:
        print(f"Cannot export sessions: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, RecursionError, RuntimeError):
        # Do not include paths, SQLite diagnostics or submitted values.
        print("Cannot export sessions: check the closed SQLite source, its schema and local file access.", file=sys.stderr)
        return 1
    output = {"mode": "applied" if args.apply else "preview", **counts}
    if args.json:
        print(json.dumps(output))
    else:
        print("{mode}: {sessions} sessions, {messages} messages, {runs} runs.".format(**output))
        if not args.apply:
            print("No files changed. Add --apply to create a new private JSON snapshot.")
    return 0
