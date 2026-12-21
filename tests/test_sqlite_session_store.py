from __future__ import annotations

import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

import pytest

from mtp import (
    Agent,
    AgentAction,
    File,
    Image,
    JsonSessionStore,
    SessionRecord,
    SessionRun,
    SQLiteSessionStore,
    ToolRegistry,
)


@pytest.mark.parametrize("backend", [JsonSessionStore, SQLiteSessionStore])
def test_session_contract_round_trip_reopens(tmp_path, backend):
    db = tmp_path / ("json" if backend is JsonSessionStore else "history.sqlite3")
    one = backend(db_path=db)
    record = SessionRecord(
        session_id="chat-'01",
        user_id="sample-user",
        metadata={"label": "उदाहरण"},
        messages=[{
            "role": "user",
            "content": "Synthetic media",
            "images": [Image(content=b"\x89PNG\x00\xff", mime_type="image/png")],
            "files": [File(content=b"%PDF\x00\xff", filename="example.pdf")],
        }],
        runs=[SessionRun(run_id="run-1", input="hello", final_text="done", paused=True, total_tool_calls=2)],
    )
    written = one.upsert_session(record)
    two = backend(db_path=db)
    restored = two.get_session(record.session_id, user_id=record.user_id)
    assert restored == written
    assert restored.metadata == record.metadata
    assert restored.runs == record.runs
    assert restored.messages[0]["images"][0].get_content_bytes() == b"\x89PNG\x00\xff"
    assert restored.messages[0]["files"][0].get_content_bytes() == b"%PDF\x00\xff"
    assert two.get_session(record.session_id) is None
    assert two.get_session(record.session_id, user_id="different-user") is None
    assert two.get_session("not-found", user_id=record.user_id) is None
    two.upsert_session(SessionRecord(session_id="ownerless"))
    assert one.get_session("ownerless") is not None
    assert one.get_session("ownerless", user_id=record.user_id) is not None


def test_upsert_keeps_creation_time_and_replaces_snapshot(tmp_path):
    store = SQLiteSessionStore(db_path=tmp_path / "history.sqlite3")
    initial = store.upsert_session(SessionRecord(session_id="id", created_at="2020-01-01T00:00:00+00:00"))
    updated = store.upsert_session(SessionRecord(session_id="id", metadata={"revision": 2}, user_id="owner"))
    assert initial.created_at == updated.created_at == "2020-01-01T00:00:00+00:00"
    assert updated.updated_at >= initial.updated_at
    assert store.get_session("id", user_id="owner") == updated
    assert store.get_session("id") is None


def test_local_path_works_with_uri_reserved_characters(tmp_path):
    path = tmp_path / "new folder" / "test # data % unicode ä.sqlite3"
    store = SQLiteSessionStore(db_path=path)
    store.upsert_session(SessionRecord(session_id="id"))
    assert path.is_file()
    assert SQLiteSessionStore(db_path=path).get_session("id") is not None


def test_non_store_files_are_untouched(tmp_path):
    path = tmp_path / "unrelated.sqlite3"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("CREATE TABLE unrelated (data TEXT)")
        conn.execute("INSERT INTO unrelated VALUES (?)", ("sample",))
    original = path.read_bytes()
    with pytest.raises(ValueError, match="not an MTPX"):
        SQLiteSessionStore(db_path=path)
    assert path.read_bytes() == original
    with pytest.raises(IsADirectoryError):
        SQLiteSessionStore(db_path=tmp_path)
    with pytest.raises(ValueError, match="on-disk"):
        SQLiteSessionStore(db_path=":memory:")


def test_refuses_future_schema_without_migrating(tmp_path):
    path = tmp_path / "future.sqlite3"
    SQLiteSessionStore(db_path=path)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA user_version = 999")
    original = path.read_bytes()
    with pytest.raises(ValueError, match="Unsupported"):
        SQLiteSessionStore(db_path=path)
    assert path.read_bytes() == original


def test_existing_empty_file_not_adopted(tmp_path):
    path = tmp_path / "empty.sqlite3"
    path.touch()
    with pytest.raises(ValueError, match="not an MTPX"):
        SQLiteSessionStore(db_path=path)
    assert path.read_bytes() == b""


def test_failed_initialization_leaves_no_destination(tmp_path, monkeypatch):
    path = tmp_path / "history.sqlite3"
    original = sqlite3.connect

    class FailingConnection(sqlite3.Connection):
        def execute(self, sql, parameters=()):
            if sql.startswith("PRAGMA application_id ="):
                raise sqlite3.OperationalError("Synthetic initialization failure")
            return super().execute(sql, parameters)

    with monkeypatch.context() as scoped:
        scoped.setattr(sqlite3, "connect", lambda *a, **kw: original(*a, **kw, factory=FailingConnection))
        with pytest.raises(sqlite3.OperationalError, match="Synthetic initialization failure"):
            SQLiteSessionStore(db_path=path)
    assert list(tmp_path.iterdir()) == []
    assert SQLiteSessionStore(db_path=path).get_session("new") is None


def test_concurrent_initializers_publish_only_complete_store(tmp_path, monkeypatch):
    path = tmp_path / "history.sqlite3"
    publish_owner, method = (Path, "rename") if os.name == "nt" else (os, "link")
    original = getattr(publish_owner, method)
    ready = Barrier(2)

    def synchronized_publish(source, destination, *args, **kwargs):
        if destination == path:
            assert not path.exists()
            with closing(sqlite3.connect(source)) as conn:
                assert conn.execute("PRAGMA application_id").fetchone()[0] == SQLiteSessionStore._APPLICATION_ID
            ready.wait(timeout=5)
        return original(source, destination, *args, **kwargs)

    monkeypatch.setattr(publish_owner, method, synchronized_publish)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(SQLiteSessionStore, db_path=path) for _ in range(2)]
        first, second = [future.result(timeout=10) for future in futures]
    first.upsert_session(SessionRecord(session_id="complete"))
    assert second.get_session("complete") is not None
    assert list(tmp_path.iterdir()) == [path]


def test_initialization_never_replaces_a_foreign_file_that_appears_mid_creation(tmp_path, monkeypatch):
    path = tmp_path / "history.sqlite3"
    publish_owner, method = (Path, "rename") if os.name == "nt" else (os, "link")
    original = getattr(publish_owner, method)

    def publish_after_foreign_file(source, destination, *args, **kwargs):
        if destination == path:
            with closing(sqlite3.connect(path)) as conn, conn:
                conn.execute("CREATE TABLE customer_data(value TEXT)")
                conn.execute("INSERT INTO customer_data VALUES ('existing document')")
        return original(source, destination, *args, **kwargs)

    monkeypatch.setattr(publish_owner, method, publish_after_foreign_file)
    with pytest.raises(ValueError, match="not an MTPX"):
        SQLiteSessionStore(db_path=path)
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT value FROM customer_data").fetchone() == ("existing document",)
    assert list(tmp_path.iterdir()) == [path]


def test_operations_do_not_recreate_removed_database(tmp_path):
    path = tmp_path / "history.sqlite3"
    store = SQLiteSessionStore(db_path=path)
    path.unlink()
    with pytest.raises(sqlite3.OperationalError):
        store.get_session("id")
    with pytest.raises(sqlite3.OperationalError):
        store.upsert_session(SessionRecord(session_id="id"))
    assert not path.exists()


@pytest.mark.parametrize("invalid", [True, -1, float("nan"), float("inf"), "5", 10**1000])
def test_invalid_timeouts_do_not_create_database(tmp_path, invalid):
    path = tmp_path / "history.sqlite3"
    with pytest.raises(ValueError, match="timeout_seconds"):
        SQLiteSessionStore(db_path=path, timeout_seconds=invalid)
    assert not path.exists()


def test_busy_writer_times_out_without_partial_write(tmp_path):
    path = tmp_path / "history.sqlite3"
    store = SQLiteSessionStore(db_path=path, timeout_seconds=0)
    baseline = store.upsert_session(SessionRecord(session_id="id", metadata={"last": "good"}))
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            store.upsert_session(SessionRecord(session_id="id", metadata={"last": "busy"}))
    assert store.get_session("id") == baseline
    assert store.upsert_session(SessionRecord(session_id="id", metadata={"last": "done"})).metadata == {"last": "done"}


def test_independent_writers_keep_each_others_sessions(tmp_path):
    path = tmp_path / "history.sqlite3"
    first = SQLiteSessionStore(db_path=path)
    second = SQLiteSessionStore(db_path=path)

    def write(index):
        store = first if index % 2 else second
        return store.upsert_session(SessionRecord(session_id=str(index), metadata={"index": index}))

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(write, range(20)))
    assert [second.get_session(str(index)) for index in range(20)] == results


def test_every_operation_closes_its_connection(tmp_path, monkeypatch):
    opened = []
    original = sqlite3.connect

    class TrackingConnection(sqlite3.Connection):
        closed = False

        def close(self):
            self.closed = True
            return super().close()

    def tracked_connect(*args, **kwargs):
        conn = original(*args, **kwargs, factory=TrackingConnection)
        opened.append(conn)
        return conn

    monkeypatch.setattr(sqlite3, "connect", tracked_connect)
    store = SQLiteSessionStore(db_path=tmp_path / "history.sqlite3")
    store.upsert_session(SessionRecord(session_id="test"))
    store.get_session("test")
    assert len(opened) == 4
    assert all(conn.closed for conn in opened)


def test_agent_recalls_history_after_store_reopen(tmp_path):
    class HistoryProvider:
        def next_action(self, messages, tools):
            prompts = [item["content"] for item in messages if item["role"] == "user"]
            return AgentAction(response_text=" / ".join(prompts))

    db = tmp_path / "agent.sqlite3"
    a = Agent(provider=HistoryProvider(), tools=ToolRegistry(), session_store=SQLiteSessionStore(db_path=db))
    assert a.run("one", session_id="agent") == "one"
    reopened = SQLiteSessionStore(db_path=db)
    b = Agent(provider=HistoryProvider(), tools=ToolRegistry(), session_store=reopened)
    assert b.run("two", session_id="agent") == "one / two"
    assert [run.input for run in reopened.get_session("agent").runs] == ["one", "two"]
