from __future__ import annotations

import json
import os
from contextlib import closing

import pytest

from mtp import JsonSessionStore, SessionRecord, SessionRun, SQLiteSessionStore
from mtp.cli.main import main

sqlite3 = pytest.importorskip("sqlite3")


@pytest.fixture
def stores(tmp_path):
    sql = SQLiteSessionStore(db_path=tmp_path / "file # demo.sqlite3")
    js = JsonSessionStore(db_path=tmp_path / "json")
    for sid, when in (
        ("chat-deadbeef001", "2026-12-21T21:00:00+05:30"),
        ("chat-cafed00d002", "2026-12-21T16:00:00Z"),
    ):
        record = SessionRecord(
            session_id=sid,
            user_id="private-user",
            metadata={"api_key": "private-token"},
            messages=[{"role": "user", "content": "private-message"}],
            runs=[SessionRun(run_id="private-run", input="private-input", final_text="private-output")],
            created_at=when,
        )
        sql.upsert_session(record)
        js.upsert_session(record)
        with closing(sqlite3.connect(sql.db_path)) as conn, conn:
            conn.execute("UPDATE mtp_sessions SET updated_at = ? WHERE session_id = ?", (when, sid))
    rows = json.loads(js.file_path.read_text(encoding="utf-8"))
    for row in rows:
        row["updated_at"] = row["created_at"]
    js.file_path.write_text(json.dumps(rows), encoding="utf-8")
    return sql, js


def test_json_and_sqlite_output_match(stores, capsys):
    sql, js = stores
    original = sql.db_path.read_bytes()
    entries = sorted(sql.db_path.parent.iterdir())
    for command in (("list",), ("show", "deadbeef"), ("show", "chat-deadbeef001")):
        assert main(["sessions", *command, "--sqlite", str(sql.db_path), "--json"]) == 0
        sql_result = capsys.readouterr()
        assert main(["sessions", *command, "--session-db", str(js.db_path), "--json"]) == 0
        json_result = capsys.readouterr()
        assert json.loads(sql_result.out) == json.loads(json_result.out)
        assert "private-" not in sql_result.out
        assert sql_result.err == ""
        if command == ("list",):
            rows = json.loads(sql_result.out)
            assert [row["session_id"] for row in rows] == ["chat-cafed00d002", "chat-deadbeef001"]
            assert rows[0]["updated_at"] == "2026-12-21T16:00:00+00:00"
    assert sql.db_path.read_bytes() == original
    assert sorted(sql.db_path.parent.iterdir()) == entries


def test_sqlite_has_same_lookup_and_exit_behavior(stores, capsys):
    sql, _ = stores
    sql.upsert_session(SessionRecord(session_id="chat-deadbeef002"))
    opts = ["--sqlite", str(sql.db_path), "--json"]
    assert main(["sessions", "show", "deadbeef", *opts]) == 2
    error = capsys.readouterr()
    assert error.out == ""
    assert "Ambiguous session ID" in error.err
    assert "chat-deadbeef001" in error.err and "chat-deadbeef002" in error.err
    sql.upsert_session(SessionRecord(session_id="deadbeef"))
    assert main(["sessions", "show", "deadbeef", *opts]) == 0
    assert json.loads(capsys.readouterr().out)["session_id"] == "deadbeef"
    assert main(["sessions", "show", "unknown", *opts]) == 1
    assert "Session not found" in capsys.readouterr().err


def test_two_store_sources_are_mutually_exclusive(tmp_path, capsys):
    with pytest.raises(SystemExit) as error:
        main(["sessions", "list", "--sqlite", str(tmp_path / "unused.db"), "--session-db", str(tmp_path)])
    assert error.value.code == 2
    assert "not allowed with argument" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_sqlite_missing_does_not_create_anything(tmp_path, capsys):
    path = tmp_path / "directory" / "missing.db"
    assert main(["sessions", "list", "--sqlite", str(path), "--json"]) == 1
    assert "Session store not found" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("shape", ["not-sqlite", "foreign", "future", "malformed-json", "non-array"])
def test_sqlite_invalid_database_does_not_expose_payload_or_change_file(tmp_path, capsys, shape):
    path = tmp_path / "input.db"
    if shape == "not-sqlite":
        path.write_bytes(b"private-payload")
    elif shape == "foreign":
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("CREATE TABLE example(data TEXT)")
            conn.execute("INSERT INTO example VALUES (?)", ("private-payload",))
    else:
        store = SQLiteSessionStore(db_path=path)
        store.upsert_session(SessionRecord(session_id="test"))
        with closing(sqlite3.connect(path)) as conn, conn:
            if shape == "future":
                conn.execute("PRAGMA user_version = 999")
            else:
                data = 'private-payload' if shape == "malformed-json" else '{"secret":"private-payload"}'
                conn.execute("UPDATE mtp_sessions SET messages = ?", (data,))
    original = path.read_bytes()
    assert main(["sessions", "list", "--sqlite", str(path), "--json"]) == 1
    result = capsys.readouterr()
    assert result.out == ""
    assert "Cannot read session store" in result.err
    assert "private-payload" not in result.err
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


def test_wal_inspection_does_not_create_sidecars(tmp_path, capsys):
    path = tmp_path / "wal.db"
    SQLiteSessionStore(db_path=path)
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA journal_mode = WAL").fetchone() == ("wal",)
    original = path.read_bytes()
    assert list(tmp_path.iterdir()) == [path]
    assert main(["sessions", "list", "--sqlite", str(path)]) == 1
    assert "non-WAL" in capsys.readouterr().err
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


def test_active_rollback_journal_is_refused_and_left_in_place(tmp_path, capsys):
    path = tmp_path / "busy.db"
    store = SQLiteSessionStore(db_path=path)
    store.upsert_session(SessionRecord(session_id="test"))
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("UPDATE mtp_sessions SET metadata = ?", ('{"writing":true}',))
        journal = path.with_name(path.name + "-journal")
        original = journal.read_bytes()
        assert main(["sessions", "list", "--sqlite", str(path)]) == 1
        assert "without journal sidecars" in capsys.readouterr().err
        assert journal.read_bytes() == original


def test_no_json_capability_has_a_clear_diagnostic(stores, capsys, monkeypatch):
    sql, _ = stores
    original_connect = sqlite3.connect

    class NoJSONConnection(sqlite3.Connection):
        def execute(self, statement, parameters=()):
            if statement.startswith("SELECT json_type"):
                raise sqlite3.OperationalError("no such function: json_type")
            return super().execute(statement, parameters)

    monkeypatch.setattr(sqlite3, "connect", lambda *args, **kw: original_connect(*args, **kw, factory=NoJSONConnection))
    assert main(["sessions", "list", "--sqlite", str(sql.db_path), "--json"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "requires SQLite's JSON functions" in output.err


@pytest.mark.parametrize("command", [("list",), ("show", "chat-deadbeef001")])
def test_changed_db_discards_results(stores, capsys, monkeypatch, command):
    sql, _ = stores
    original = sqlite3.connect
    before = sql.db_path.stat()

    class ChangedConnection(sqlite3.Connection):
        def execute(self, statement, parameters=()):
            if "FROM mtp_sessions" in statement:
                os.utime(sql.db_path, ns=(before.st_atime_ns, before.st_mtime_ns + 10_000_000_000))
            return super().execute(statement, parameters)

    monkeypatch.setattr(sqlite3, "connect", lambda *args, **kw: original(*args, **kw, factory=ChangedConnection))
    assert main(["sessions", "list", "--sqlite", str(sql.db_path), "--json"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "changed during inspection" in output.err


def test_show_reads_only_selected_session_counts(stores, capsys, monkeypatch):
    sql, _ = stores
    # A malformed, sizeable history in another row must not block show.
    with closing(sqlite3.connect(sql.db_path)) as conn, conn:
        conn.execute(
            "UPDATE mtp_sessions SET messages = ? WHERE session_id = ?",
            ("private-history-" + "x" * 1_000_000, "chat-cafed00d002"),
        )
    original = sqlite3.connect
    counted = []

    class TraceProjection(sqlite3.Connection):
        def execute(self, statement, parameters=()):
            if "json_array_length(messages)" in statement:
                counted.append(parameters)
            return super().execute(statement, parameters)

    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: original(*a, **kw, factory=TraceProjection))
    opts = ["--sqlite", str(sql.db_path), "--json"]
    assert main(["sessions", "show", "deadbeef", *opts]) == 0
    assert json.loads(capsys.readouterr().out)["message_count"] == 1
    assert counted == [("chat-deadbeef001",)]
    assert main(["sessions", "list", *opts]) == 1
    output = capsys.readouterr()
    assert output.out == "" and "private-history" not in output.err
    assert "invalid session data" in output.err


def test_show_does_not_count_when_id_is_missing_or_ambiguous(stores, capsys, monkeypatch):
    sql, _ = stores
    sql.upsert_session(SessionRecord(session_id="chat-deadbeef002"))
    original = sqlite3.connect

    class NoCountsConnection(sqlite3.Connection):
        def execute(self, statement, parameters=()):
            assert "json_array_length" not in statement
            return super().execute(statement, parameters)

    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: original(*a, **kw, factory=NoCountsConnection))
    opts = ["--sqlite", str(sql.db_path), "--json"]
    assert main(["sessions", "show", "unknown", *opts]) == 1
    assert "Session not found" in capsys.readouterr().err
    assert main(["sessions", "show", "deadbeef", *opts]) == 2
    assert "Ambiguous session ID" in capsys.readouterr().err


def test_trimmed_exact_id_skips_fuzzy_matching(stores, capsys, monkeypatch):
    from mtp.cli import sessions

    sql, _ = stores

    def no_fuzzy_match(*_args):
        pytest.fail("An exact SQLite ID does not need fuzzy matching")

    monkeypatch.setattr(sessions, "resolve_session_id", no_fuzzy_match)
    opts = ["--sqlite", str(sql.db_path), "--json"]
    assert main(["sessions", "show", "  chat-deadbeef001  ", *opts]) == 0
    assert json.loads(capsys.readouterr().out)["session_id"] == "chat-deadbeef001"


@pytest.mark.parametrize("bad_id", ["\u2003\t ", b"not-a-text-id", None], ids=["blank", "blob", "invalid-utf8"])
def test_exact_show_still_checks_other_ids(stores, capsys, bad_id):
    sql, _ = stores
    with closing(sqlite3.connect(sql.db_path)) as conn, conn:
        if bad_id is None:
            conn.execute(
                "UPDATE mtp_sessions SET session_id = CAST(x'FF' AS TEXT) WHERE session_id = ?",
                ("chat-cafed00d002",),
            )
        else:
            conn.execute("UPDATE mtp_sessions SET session_id = ? WHERE session_id = ?", (bad_id, "chat-cafed00d002"))
    before = sql.db_path.read_bytes()
    assert main(["sessions", "show", "chat-deadbeef001", "--sqlite", str(sql.db_path), "--json"]) == 1
    output = capsys.readouterr()
    assert output.out == "" and "Cannot read session store" in output.err
    assert "private-" not in output.err and "not-a-text-id" not in output.err
    assert sql.db_path.read_bytes() == before


def test_sqlite_fallback_handles_transformed_and_unbindable_text(stores, capsys):
    sql, _ = stores
    sql.upsert_session(SessionRecord(session_id="Éclair"))
    opts = ["--sqlite", str(sql.db_path), "--json"]
    assert main(["sessions", "show", "  ÉCLAIR ", *opts]) == 0
    assert json.loads(capsys.readouterr().out)["session_id"] == "Éclair"
    # Python accepts lone surrogates (e.g. filesystem-decoded POSIX argv).
    assert main(["sessions", "show", "\udcff", *opts]) == 1
    result = capsys.readouterr()
    assert result.out == "" and "Session not found" in result.err
