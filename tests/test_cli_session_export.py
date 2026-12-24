"""Offline portability and source/destination safety for SQLite session export."""

from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path, PureWindowsPath
import sqlite3
import stat

import pytest

from mtp import File, Image, JsonSessionStore, SessionRecord, SessionRun, SQLiteSessionStore
from mtp.cli.main import main

_PRIVATE = "EXPORT_PRIVATE_"
_SELECT = "SELECT session_id,user_id,metadata,messages,runs,created_at,updated_at FROM mtp_sessions"


@pytest.fixture
def source(tmp_path: Path) -> Path:
    path = tmp_path / "closed # archive.sqlite3"
    store = SQLiteSessionStore(db_path=path)
    store.upsert_session(SessionRecord(
        session_id=_PRIVATE + "ID",
        user_id=_PRIVATE + "OWNER",
        metadata={"note": _PRIVATE + "METADATA", "numbers": [0.1, 2, -3.5]},
        messages=[{
            "role": "user", "content": "हॅलो " + _PRIVATE + "MESSAGE",
            "images": [Image(content=b"\x89PNG\x00\xff", mime_type="image/png")],
            "files": [File(content=b"%PDF\x00\xff", filename="synthetic.pdf")],
        }],
        runs=[SessionRun(run_id=_PRIVATE + "RUN", input=_PRIVATE + "INPUT", final_text=_PRIVATE + "OUTPUT",
                         cancelled=True, paused=True, total_tool_calls=2, created_at="2021-01-02T03:04:05+05:30")],
        created_at="2020-04-05T03:04:05+05:30",
    ))
    store.upsert_session(SessionRecord(session_id="second", messages=[{"role": "assistant", "content": "second"}]))
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("UPDATE mtp_sessions SET updated_at = '2022-07-08T09:10:11-03:30'")
    return path


def _invoke(source: Path, target: Path, *, apply: bool = False) -> int:
    args = ["sessions", "export-json", "--sqlite", str(source), "--output", str(target), "--json"]
    return main(args + (["--apply"] if apply else []))


def _rows(path: Path) -> dict:
    with closing(sqlite3.connect(path)) as conn:
        return {
            sid: {"session_id": sid, "user_id": owner, "metadata": json.loads(metadata),
                  "messages": json.loads(messages), "runs": json.loads(runs),
                  "created_at": created, "updated_at": updated}
            for sid, owner, metadata, messages, runs, created, updated in conn.execute(_SELECT)
        }


def _stamp(path: Path) -> tuple:
    info = path.stat()
    return path.read_bytes(), info.st_ino, info.st_mtime_ns


def _failed(status, capsys):
    result = capsys.readouterr()
    assert status == 1 and not result.out and result.err
    assert _PRIVATE not in result.err and "Traceback" not in result.err
    return result.err


def test_preview_apply_and_full_cross_format_round_trip(source, tmp_path, capsys):
    expected = _rows(source)
    before = _stamp(source)
    backup = tmp_path / "private # backup"
    backup.mkdir()
    target = backup / "mtp_sessions.json"
    assert _invoke(source, target) == 0
    capture = capsys.readouterr()
    assert json.loads(capture.out) == {"mode": "preview", "sessions": 2, "messages": 2, "runs": 1}
    assert not capture.err and _PRIVATE not in capture.out
    assert not list(backup.iterdir()) and _stamp(source) == before

    assert _invoke(source, target, apply=True) == 0
    capture = capsys.readouterr()
    assert json.loads(capture.out) == {"mode": "applied", "sessions": 2, "messages": 2, "runs": 1}
    assert not capture.err and _PRIVATE not in capture.out
    assert _stamp(source) == before and list(backup.iterdir()) == [target]
    if os.name != "nt":
        assert stat.S_IMODE(target.stat().st_mode) & 0o077 == 0
    assert {row["session_id"]: row for row in json.loads(target.read_text(encoding="utf-8"))} == expected

    restored = JsonSessionStore(db_path=backup).get_session(_PRIVATE + "ID", user_id=_PRIVATE + "OWNER")
    assert restored is not None
    assert restored.messages[0]["images"][0].get_content_bytes() == b"\x89PNG\x00\xff"
    assert restored.messages[0]["files"][0].get_content_bytes() == b"%PDF\x00\xff"
    assert restored.created_at == expected[_PRIVATE + "ID"]["created_at"]
    assert restored.updated_at == expected[_PRIVATE + "ID"]["updated_at"]
    assert JsonSessionStore(db_path=backup).get_session(_PRIVATE + "ID") is None

    copied = tmp_path / "restored.sqlite3"
    assert main(["sessions", "import-json", "--source", str(target), "--sqlite", str(copied), "--apply"]) == 0
    assert _PRIVATE not in capsys.readouterr().out
    assert _rows(copied) == expected
    assert _stamp(source) == before


def test_empty_store(source, tmp_path, capsys):
    with closing(sqlite3.connect(source)) as conn, conn:
        conn.execute("DELETE FROM mtp_sessions")
    target = tmp_path / "empty.json"
    assert _invoke(source, target, apply=True) == 0
    assert json.loads(capsys.readouterr().out)["sessions"] == 0
    assert json.loads(target.read_bytes()) == []


@pytest.mark.parametrize("apply", [False, True])
@pytest.mark.parametrize("kind", ["file", "directory", "link", "dangling-link", "same-source",
                                   "-journal", "-wal", "-shm", "case-alias", "missing-parent", "stdout"])
def test_refuses_unsafe_output_paths(source, tmp_path, capsys, apply, kind):
    target = tmp_path / "new.json"
    if kind == "file":
        target.write_bytes(b"keep")
    elif kind == "directory":
        target.mkdir()
    elif kind in {"link", "dangling-link"}:
        referent = source if kind == "link" else tmp_path / "not-there.json"
        try:
            target.symlink_to(referent)
        except OSError:
            pytest.skip("symlinks unavailable")
    elif kind == "same-source":
        target = source
    elif kind.startswith("-"):
        target = source.with_name(source.name + kind)
    elif kind == "case-alias":
        target = source.with_name(source.name.upper() + "-WAL")
    elif kind == "missing-parent":
        target = tmp_path / "missing" / "output.json"
    elif kind == "stdout":
        target = Path("-")
    entries = set(tmp_path.iterdir())
    before = _stamp(source)
    _failed(_invoke(source, target, apply=apply), capsys)
    assert set(tmp_path.iterdir()) == entries and _stamp(source) == before
    if kind == "file":
        assert target.read_bytes() == b"keep"
    if kind in {"link", "dangling-link"}:
        assert target.is_symlink()


def test_source_symlink_related_paths_refused(source, tmp_path, capsys):
    alias = tmp_path / "alias.sqlite3"
    try:
        alias.symlink_to(source)
    except OSError:
        pytest.skip("symlinks unavailable")
    target = alias.with_name(alias.name + "-wal")
    before = _stamp(source)
    _failed(_invoke(alias, target, apply=True), capsys)
    assert not target.exists() and _stamp(source) == before and alias.is_symlink()


@pytest.mark.parametrize("apply", [False, True])
@pytest.mark.parametrize("column,value", [
    ("session_id", "\u2003\t "), ("session_id", b"private bytes"), ("created_at", ""),
    ("user_id", b"private bytes"), ("metadata", b"{}"), ("metadata", "[]"),
    ("metadata", '{"key":1,"key":"EXPORT_PRIVATE_DUPLICATE"}'),
    ("metadata", '{"x":NaN}'), ("metadata", '{"x":1e999}'),
    ("metadata", '{"x":0.123456789012345678901}'), ("metadata", '{"x":1e-999}'),
    ("messages", "EXPORT_PRIVATE_TRUNCATED"), ("messages", "[1]"), ("runs", "{}"),
    ("runs", '[{"run_id":"r","input":"i","final_text":"f","created_at":"t","paused":1}]'),
    ("runs", '[{"run_id":"r","input":"i","final_text":"f","created_at":"t","unknown":0}]'),
])
def test_invalid_second_row_does_not_publish_or_leak(source, tmp_path, capsys, apply, column, value):
    with closing(sqlite3.connect(source)) as conn, conn:
        conn.execute(f"UPDATE mtp_sessions SET {column} = ? WHERE session_id = 'second'", (value,))
    before = _stamp(source)
    entries = set(tmp_path.iterdir())
    _failed(_invoke(source, tmp_path / "bad.json", apply=apply), capsys)
    assert _stamp(source) == before and set(tmp_path.iterdir()) == entries


@pytest.mark.parametrize("kind", ["duplicate", "null-id", "invalid-utf8", "extra-column", "view", "virtual"])
def test_invalid_table_or_ids(source, tmp_path, capsys, kind):
    with closing(sqlite3.connect(source)) as conn, conn:
        if kind in {"duplicate", "null-id"}:
            conn.execute("ALTER TABLE mtp_sessions RENAME TO original")
            conn.execute("CREATE TABLE mtp_sessions AS SELECT * FROM original")
            if kind == "duplicate":
                conn.execute("INSERT INTO mtp_sessions SELECT * FROM original LIMIT 1")
            else:
                conn.execute("UPDATE mtp_sessions SET session_id=NULL WHERE session_id='second'")
            conn.execute("DROP TABLE original")
        elif kind == "invalid-utf8":
            conn.execute("UPDATE mtp_sessions SET session_id=CAST(x'FF' AS TEXT) WHERE session_id='second'")
        elif kind == "extra-column":
            conn.execute("ALTER TABLE mtp_sessions ADD COLUMN unexpected TEXT")
        elif kind == "view":
            conn.execute("ALTER TABLE mtp_sessions RENAME TO original")
            conn.execute("CREATE VIEW mtp_sessions AS SELECT * FROM original")
        else:
            conn.execute("ALTER TABLE mtp_sessions RENAME TO original")
            try:
                conn.execute("CREATE VIRTUAL TABLE mtp_sessions USING fts5(session_id,user_id,metadata,messages,runs,created_at,updated_at)")
            except sqlite3.OperationalError as exc:
                if "no such module" in str(exc):
                    pytest.skip("FTS5 unavailable")
                raise
    before = _stamp(source)
    entries = set(tmp_path.iterdir())
    err = _failed(_invoke(source, tmp_path / "bad.json", apply=True), capsys)
    if kind == "duplicate":
        assert "repeated session ID" in err
    if kind in {"view", "virtual"}:
        assert "Unsupported MTPX session table" in err
    assert _stamp(source) == before and set(tmp_path.iterdir()) == entries


@pytest.mark.parametrize("kind", ["missing", "not-sqlite", "foreign", "future", "wal", "journal", "dangling-sidecar"])
def test_refuses_unsafe_source(source, tmp_path, capsys, kind):
    if kind == "missing":
        source = tmp_path / "absent.db"
    elif kind == "not-sqlite":
        source.write_bytes(b"EXPORT_PRIVATE_NOT_SQLITE")
    elif kind in {"foreign", "future", "wal"}:
        with closing(sqlite3.connect(source)) as conn, conn:
            if kind == "foreign":
                conn.execute("PRAGMA application_id=0")
            elif kind == "future":
                conn.execute("PRAGMA user_version=999")
            else:
                assert conn.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
    elif kind in {"journal", "dangling-sidecar"}:
        sidecar = source.with_name(source.name + "-journal")
        if kind == "journal":
            sidecar.write_bytes(b"keep journal")
        else:
            try:
                sidecar.symlink_to(tmp_path / "absent")
            except OSError:
                pytest.skip("symlinks unavailable")
    before = _stamp(source) if source.exists() else None
    entries = set(tmp_path.iterdir())
    err = _failed(_invoke(source, tmp_path / "bad.json", apply=True), capsys)
    if kind == "wal":
        assert "non-WAL" in err
    if kind in {"journal", "dangling-sidecar"}:
        assert "without journal sidecars" in err
    assert (_stamp(source) if source.exists() else None) == before
    assert set(tmp_path.iterdir()) == entries


@pytest.mark.parametrize("apply", [False, True])
def test_source_change_discards_staging(source, tmp_path, monkeypatch, capsys, apply):
    before = source.stat()
    original = source.read_bytes()
    connect = sqlite3.connect

    class ChangedConnection(sqlite3.Connection):
        def execute(self, statement, parameters=()):
            if statement.startswith("SELECT session_id, user_id, metadata"):
                os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns + 10_000_000_000))
            return super().execute(statement, parameters)

    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: connect(*a, **kw, factory=ChangedConnection))
    err = _failed(_invoke(source, tmp_path / "bad.json", apply=apply), capsys)
    assert "changed during inspection" in err
    assert list(tmp_path.iterdir()) == [source] and source.read_bytes() == original


def test_competing_destination_creator_never_overwritten(source, tmp_path, capsys, monkeypatch):
    from mtp.cli import session_export
    target = tmp_path / "race.json"
    before = _stamp(source)
    publish = session_export._publish_new_file

    def competitor(staging, destination):
        assert len(json.loads(staging.read_bytes())) == 2
        destination.write_bytes(b"competing file")
        publish(staging, destination)

    monkeypatch.setattr(session_export, "_publish_new_file", competitor)
    _failed(_invoke(source, target, apply=True), capsys)
    assert target.read_bytes() == b"competing file"
    assert set(tmp_path.iterdir()) == {source, target} and _stamp(source) == before


def test_mid_export_error_removes_private_staging(source, tmp_path, capsys, monkeypatch):
    from mtp.cli import session_export
    before = _stamp(source)
    encoder = json.dumps
    seen = []

    def fail_second(value, *args, **kwargs):
        if isinstance(value, list) and value and isinstance(value[0], dict):
            if seen:
                raise RecursionError(_PRIVATE + "ENCODER_ERROR")
            seen.append(True)
        return encoder(value, *args, **kwargs)

    monkeypatch.setattr(session_export.json, "dumps", fail_second)
    _failed(_invoke(source, tmp_path / "bad.json", apply=True), capsys)
    assert seen and list(tmp_path.iterdir()) == [source] and _stamp(source) == before


def test_active_rollback_transaction_is_refused(source, tmp_path, capsys):
    before = source.read_bytes()
    journal = source.with_name(source.name + "-journal")
    with closing(sqlite3.connect(source)) as conn:
        conn.execute("UPDATE mtp_sessions SET metadata = ? WHERE session_id = 'second'", ('{"busy":true}',))
        contents = journal.read_bytes()
        err = _failed(_invoke(source, tmp_path / "bad.json", apply=True), capsys)
        assert "without journal sidecars" in err
        assert journal.read_bytes() == contents
        conn.rollback()
    assert list(tmp_path.iterdir()) == [source] and source.read_bytes() == before


def test_interrupted_export_cleans_private_staging(source, tmp_path, capsys, monkeypatch):
    from mtp.cli import session_export
    encoder = json.dumps
    calls = []

    def interrupt_second(value, *args, **kwargs):
        if isinstance(value, list) and value and isinstance(value[0], dict):
            if calls:
                raise KeyboardInterrupt
            calls.append(True)
        return encoder(value, *args, **kwargs)

    monkeypatch.setattr(session_export.json, "dumps", interrupt_second)
    before = _stamp(source)
    assert _invoke(source, tmp_path / "bad.json", apply=True) == 130
    captured = capsys.readouterr()
    assert not captured.out and "interrupted" in captured.err and _PRIVATE not in captured.err
    assert list(tmp_path.iterdir()) == [source] and _stamp(source) == before


@pytest.mark.parametrize("name", [
    "backup.json.", "backup.json ", " backup.json", "source.sqlite3-wal.", "source.sqlite3-wal ",
    "backup.json:stream", "backup.json::$DATA", "NUL.json", "CON .json", "prn", "AUX.txt",
    "COM1.json", "lpt9.data", "COM¹.json", "LPT².json", "CONIN$", "CONOUT$.json",
    "bad?name.json", "bad|name.json", "bad\x01name.json", r"C:backup.json", r"\\.\C:\backup.json",
])
def test_unsafe_windows_output_names(name):
    from mtp.cli.session_export import _unsafe_windows_output

    assert _unsafe_windows_output(PureWindowsPath(name))


@pytest.mark.parametrize("name", [
    "backup # data.json", "CONSOLE.json", "COM10.json", ".backup.json", "नमस्ते.json",
    r"C:\backups\mtp_sessions.json", r"\\server\share\backup.json",
])
def test_ordinary_windows_output_names(name):
    from mtp.cli.session_export import _unsafe_windows_output

    assert not _unsafe_windows_output(PureWindowsPath(name))


@pytest.mark.skipif(os.name != "nt", reason="exercises actual Windows path parsing")
def test_windows_cli_rejects_ambiguous_output_names(source, tmp_path, capsys):
    before = _stamp(source)
    for name in (source.name + "-wal.", source.name + "-wal ", "backup.json:stream", "NUL.json", " backup.json"):
        err = _failed(_invoke(source, tmp_path / name, apply=True), capsys)
        assert "ordinary Windows output filename" in err
    assert list(tmp_path.iterdir()) == [source] and _stamp(source) == before


@pytest.mark.skipif(os.name == "nt", reason="colon is an ordinary filename character on POSIX")
def test_posix_colon_filename_remains_supported(source, tmp_path, capsys):
    target = tmp_path / "backup:2026.json"
    assert _invoke(source, target, apply=True) == 0
    assert json.loads(capsys.readouterr().out)["sessions"] == 2
    assert len(json.loads(target.read_bytes())) == 2


def test_rounding_diagnostic_is_export_specific(source, tmp_path, capsys):
    with closing(sqlite3.connect(source)) as conn, conn:
        conn.execute("UPDATE mtp_sessions SET metadata = ? WHERE session_id = 'second'", ('{"x":1e-999}',))
    err = _failed(_invoke(source, tmp_path / "bad.json"), capsys)
    assert "cannot be exported without rounding" in err
    portable = tmp_path / "rounding.json"
    record = SessionRecord(session_id="test", metadata={"x": "NUMERIC_TOKEN"}).to_dict()
    portable.write_text(json.dumps([record]).replace('"NUMERIC_TOKEN"', "1e-999"), encoding="utf-8")
    status = main(["sessions", "import-json", "--source", str(portable),
                   "--sqlite", str(tmp_path / "rounding.sqlite3")])
    assert "cannot be imported without rounding" in _failed(status, capsys)
