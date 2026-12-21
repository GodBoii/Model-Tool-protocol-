from __future__ import annotations

import json

import pytest

from mtp.cli.main import main
from mtp.session_store import JsonSessionStore, SessionRecord, SessionRun


@pytest.fixture
def store(tmp_path):
    result = JsonSessionStore(db_path=tmp_path / "sessions")
    result.upsert_session(SessionRecord(
        session_id="chat-deadbeef001",
        user_id="private-user",
        metadata={"api_key": "private-token"},
        messages=[{"role": "user", "content": "private-message"}],
        runs=[SessionRun(run_id="private-run", input="private-input", final_text="private-output")],
    ))
    return result


def test_json_allowlist_and_short_id(store, capsys):
    original = store.file_path.read_bytes()
    original_files = list(store.db_path.iterdir())
    for args in (["list"], ["show", "deadbeef"]):
        assert main(["sessions", *args, "--session-db", str(store.db_path), "--json"]) == 0
        capture = capsys.readouterr()
        assert "private-" not in capture.out
        assert capture.err == ""
        data = json.loads(capture.out)
        row = data[0] if args[0] == "list" else data
        assert row.keys() == {
            "session_id", "created_at", "updated_at", "message_count", "run_count",
        }
        assert row["session_id"] == "chat-deadbeef001"
        assert row["message_count"] == row["run_count"] == 1
        assert row["created_at"].endswith("+00:00")
        assert row["updated_at"].endswith("+00:00")
    assert store.file_path.read_bytes() == original
    assert list(store.db_path.iterdir()) == original_files


def test_exact_id_wins_and_ambiguity_is_an_error(store, capsys):
    for sid in ("deadbeef", "chat-deadbeef002"):
        store.upsert_session(SessionRecord(session_id=sid))
    assert main(["sessions", "show", "DEADBEEF", "--session-db", str(store.db_path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["session_id"] == "deadbeef"

    for sid in ("chat-cafed00d001", "chat-cafed00d002"):
        store.upsert_session(SessionRecord(session_id=sid))
    assert main(["sessions", "show", "cafed00d", "--session-db", str(store.db_path), "--json"]) == 2
    capture = capsys.readouterr()
    assert capture.out == ""
    assert "Ambiguous session ID" in capture.err
    assert "chat-cafed00d001" in capture.err and "chat-cafed00d002" in capture.err


def test_missing_store_does_not_create_it(tmp_path, capsys):
    missing = tmp_path / "not-created"
    assert main(["sessions", "list", "--session-db", str(missing)]) == 1
    assert not missing.exists()
    assert "Session store not found" in capsys.readouterr().err


@pytest.mark.parametrize("contents", ["truncated[", "{}", '[{"session_id":"a","runs":"bad"}]'])
def test_corrupt_store_is_not_replaced(store, capsys, contents):
    store.file_path.write_text(contents, encoding="utf-8")
    assert main(["sessions", "list", "--session-db", str(store.db_path), "--json"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "Cannot read session store" in output.err
    assert store.file_path.read_text(encoding="utf-8") == contents
    assert list(store.db_path.iterdir()) == [store.file_path]


def test_utc_sort_and_text_output(store, capsys):
    store.file_path.write_text(json.dumps([
        {"session_id": "earlier", "updated_at": "2026-12-21T21:00:00+05:30"},
        {"session_id": "later", "updated_at": "2026-12-21T16:00:00Z"},
        {"session_id": "unavailable", "updated_at": "not-a-timestamp"},
    ]), encoding="utf-8")
    args = ["sessions", "list", "--session-db", str(store.db_path)]
    assert main([*args, "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [row["session_id"] for row in rows] == ["later", "earlier", "unavailable"]
    assert rows[0]["updated_at"] == "2026-12-21T16:00:00+00:00"
    assert rows[-1]["updated_at"] is None
    assert main(args) == 0
    assert "session_id" in capsys.readouterr().out.splitlines()[0]


def test_empty_store_json(store, capsys):
    store.file_path.write_text("[]", encoding="utf-8")
    assert main(["sessions", "list", "--session-db", str(store.db_path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []
    assert main(["sessions", "show", "unknown", "--session-db", str(store.db_path)]) == 1
    assert "Session not found" in capsys.readouterr().err
