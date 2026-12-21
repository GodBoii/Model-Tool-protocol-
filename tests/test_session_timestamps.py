from __future__ import annotations

import json
import threading

import pytest

from mtp import JsonSessionStore, MySQLSessionStore, PostgresSessionStore, SessionRecord


ORIGINAL_CREATED = "2010-01-01T00:00:00+00:00"
REPLACEMENT_CREATED = "2020-01-01T00:00:00+00:00"
WRITE_TIME = "2026-12-21T00:00:00+00:00"


def test_json_update_with_fresh_object_keeps_creation_time_after_reopen(tmp_path, monkeypatch):
    monkeypatch.setattr("mtp.session_store._utc_now_iso", lambda: WRITE_TIME)
    JsonSessionStore(db_path=tmp_path).upsert_session(
        SessionRecord(session_id="demo", created_at=ORIGINAL_CREATED, metadata={"old": True}),
    )
    store = JsonSessionStore(db_path=tmp_path)
    assert store.get_session("demo").created_at == ORIGINAL_CREATED
    second = SessionRecord(
        session_id="demo",
        created_at=REPLACEMENT_CREATED,
        updated_at=REPLACEMENT_CREATED,
        metadata={"new": True},
    )

    stored = store.upsert_session(second)

    assert stored.created_at == ORIGINAL_CREATED
    assert stored.updated_at == WRITE_TIME
    assert second.created_at == second.updated_at == REPLACEMENT_CREATED
    assert stored.metadata == {"new": True}
    assert JsonSessionStore(db_path=tmp_path).get_session("demo") == stored


@pytest.mark.parametrize("legacy_row", [{}, {"created_at": ""}, {"created_at": None}])
@pytest.mark.parametrize("creation_hint", [REPLACEMENT_CREATED, ""])
def test_json_legacy_missing_creation_time_is_filled_once(tmp_path, monkeypatch, legacy_row, creation_hint):
    monkeypatch.setattr("mtp.session_store._utc_now_iso", lambda: WRITE_TIME)
    store = JsonSessionStore(db_path=tmp_path)
    store.file_path.write_text(json.dumps([{"session_id": "legacy", **legacy_row}]), encoding="utf-8")
    first = store.upsert_session(SessionRecord(session_id="legacy", created_at=creation_hint))
    second = store.upsert_session(SessionRecord(session_id="legacy", created_at=ORIGINAL_CREATED))
    assert first.created_at == second.created_at == (creation_hint or WRITE_TIME)


class _Cursor:
    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def execute(self, statement, parameters):
        self.connection.events.append(("execute", statement, parameters))

    def fetchone(self):
        self.connection.events.append(("fetchone",))
        return self.connection.timestamp_row

    def fetchall(self):
        self.connection.events.append(("fetchall",))
        return [] if self.connection.timestamp_row is None else [self.connection.timestamp_row]

    def close(self):
        self.connection.events.append(("cursor-close",))


class _Connection:
    def __init__(self, timestamp_row):
        self.timestamp_row = timestamp_row
        self.events = []

    def __enter__(self):
        return self

    def __exit__(self, kind, *_):
        if kind is not None:
            self.rollback()
        self.close()

    def cursor(self):
        return _Cursor(self)

    def commit(self):
        self.events.append(("commit",))

    def rollback(self):
        self.events.append(("rollback",))

    def close(self):
        self.events.append(("connection-close",))


def _store_with_connection(backend, connection):
    store = backend.__new__(backend)
    store._lock = threading.RLock()
    store.session_table = "mtp_test_sessions"

    def open_once():
        connection.events.append(("connect",))
        return connection

    def reject_prior_read(_):
        raise AssertionError("upsert must not read the row on an earlier transaction")

    store._connect = open_once
    store._fetch_row = reject_prior_read
    return store


@pytest.mark.parametrize("backend", [PostgresSessionStore, MySQLSessionStore])
@pytest.mark.parametrize("row", [
    (ORIGINAL_CREATED, WRITE_TIME),
    [ORIGINAL_CREATED, WRITE_TIME],
    {"created_at": ORIGINAL_CREATED, "updated_at": WRITE_TIME},
])
def test_sql_backend_upsert_returns_persisted_timestamps_in_same_connection(backend, row):
    connection = _Connection(row)
    store = _store_with_connection(backend, connection)
    result = store.upsert_session(SessionRecord(session_id="demo", created_at=REPLACEMENT_CREATED))
    assert result.created_at == ORIGINAL_CREATED and result.updated_at == WRITE_TIME

    events = connection.events
    queries = [event for event in events if event[0] == "execute"]
    assert events.count(("connect",)) == 1
    assert queries[0][2][5] == REPLACEMENT_CREATED
    assert "OCTET_LENGTH(" in queries[0][1] and "ELSE " in queries[0][1]
    if backend is PostgresSessionStore:
        assert len(queries) == 1
        assert "RETURNING created_at, updated_at" in queries[0][1]
        assert ("fetchone",) in events
    else:
        assert len(queries) == 2
        assert queries[1][2] == ("demo",)
        assert queries[1][1].startswith("SELECT created_at, updated_at FROM")
        assert ("fetchall",) in events
    assert events[-3:] == [("cursor-close",), ("commit",), ("connection-close",)]


@pytest.mark.parametrize("backend", [PostgresSessionStore, MySQLSessionStore])
def test_sql_timestamp_readback_failure_rolls_back_and_closes(backend):
    connection = _Connection(None)
    store = _store_with_connection(backend, connection)
    with pytest.raises(RuntimeError, match="did not return stored timestamps"):
        store.upsert_session(SessionRecord(session_id="demo", created_at=REPLACEMENT_CREATED))
    assert ("commit",) not in connection.events
    assert connection.events[-3:] == [("cursor-close",), ("rollback",), ("connection-close",)]
