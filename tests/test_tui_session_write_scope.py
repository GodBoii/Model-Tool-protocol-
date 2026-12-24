"""The terminal must not replace another user's record during startup or saving."""
from __future__ import annotations

import json
import threading

import pytest

from mtp import JsonSessionStore, SessionRecord
from mtp.cli.main import main


def row(sid, owner, text="synthetic"):
    return {
        "session_id": sid, "user_id": owner, "metadata": {"sdk": {"keep": text}},
        "messages": [{"role": "user", "content": text}], "runs": [],
        "created_at": "2026-01-01", "updated_at": "2026-02-01",
    }


pytest.importorskip("textual")


@pytest.mark.parametrize("owners", [["other"], ["tui-user", "other"], ["tui-user", "tui-user"]])
def test_startup_refuses_reserved_or_duplicate_ids_without_writes(tmp_path, owners, monkeypatch, capsys):
    from mtp.cli.tui_app import MTPApp

    store = JsonSessionStore(db_path=tmp_path)
    store.file_path.write_text(json.dumps([row("reserved", owner, f"private-{index}")
                                          for index, owner in enumerate(owners)]))
    before = store.file_path.read_bytes()
    launched = []
    monkeypatch.setattr(MTPApp, "run", lambda app: launched.append(app))
    # Use a provider that would normally initialize settings at startup.
    code = main(["tui", "--backend", "groq", "--cwd", str(tmp_path),
                 "--session-db", str(tmp_path), "--session-id", "reserved"])
    assert code == 1 and not launched
    assert store.file_path.read_bytes() == before
    assert not (tmp_path / "tui_provider_settings.json").exists()
    error = capsys.readouterr().err
    assert "Session ID is unavailable" in error or "Multiple records" in error
    assert "private-" not in error and "other" not in error


@pytest.mark.parametrize("owner", [None, "tui-user"])
def test_atomic_tui_metadata_merge_keeps_sdk_payload_and_existing_owner(tmp_path, owner):
    from mtp.cli.tui_workers import write_session_snapshot, snapshot_tui_session
    from test_tui_app_lifecycle import _make_state

    state = _make_state(tmp_path)
    store = state.session_store
    store.file_path.parent.mkdir(parents=True)
    original = row(state.session_id, owner)
    original["future_field"] = ["unrecognized", 2]
    original["metadata"]["tui"] = {"session_label": "old"}
    original["runs"] = [{"run_id": "sdk-run", "custom": ["leave", "unchanged"]}]
    store.file_path.write_text(json.dumps([original]))
    state.session_label = "new"
    write_session_snapshot(snapshot_tui_session(state))
    saved = json.loads(store.file_path.read_bytes())[0]
    assert saved["metadata"]["tui"]["session_label"] == "new"
    assert saved["metadata"]["sdk"] == original["metadata"]["sdk"]
    for key in ("future_field", "runs", "messages", "created_at", "user_id", "session_id"):
        assert saved[key] == original[key]


@pytest.mark.parametrize("owner", ["different-owner", "tui-user"])
def test_concurrent_claim_is_checked_at_write_time(tmp_path, monkeypatch, owner):
    from mtp.cli.tui_app import MTPApp
    from mtp.cli import tui

    store = JsonSessionStore(db_path=tmp_path)
    loaded = threading.Event()
    claimed = threading.Event()
    original_load = tui._load_session_record
    errors = []

    def pause_after_lookup(state, sid):
        result = original_load(state, sid)
        assert result is None
        loaded.set()
        assert claimed.wait(5)
        return result

    def competitor():
        try:
            assert loaded.wait(5)
            # A different store handle, using the same on-disk lock.
            JsonSessionStore(db_path=tmp_path).upsert_session(
                SessionRecord(session_id="race", user_id=owner, metadata={"keep": ["payload"], "tui": {"session_label": "keep this"}}))
        except Exception as exc:
            errors.append(exc)
        finally:
            claimed.set()

    monkeypatch.setattr(tui, "_load_session_record", pause_after_lookup)
    monkeypatch.setattr(MTPApp, "run", lambda app: pytest.fail("TUI must not launch"))
    worker = threading.Thread(target=competitor)
    worker.start()
    try:
        code = main(["tui", "--backend", "codex", "--cwd", str(tmp_path),
                     "--session-db", str(tmp_path), "--session-id", "race"])
    finally:
        worker.join(6)
    assert not worker.is_alive() and not errors and code == 1
    existing = store.get_session("race", user_id=owner)
    assert existing is not None and existing.metadata == {"keep": ["payload"], "tui": {"session_label": "keep this"}}
    if owner != "tui-user":
        assert store.get_session("race", user_id="tui-user") is None


def test_stale_background_save_cannot_replace_new_owner(tmp_path):
    from mtp.cli.tui_persistence import SessionSaver
    from mtp.cli.tui_workers import snapshot_tui_session
    from test_tui_app_lifecycle import _make_state

    state = _make_state(tmp_path)
    snapshot = snapshot_tui_session(state)
    store = state.session_store
    store.upsert_session(SessionRecord(session_id=state.session_id, user_id="other",
                                      metadata={"preserved": True}))
    before = store.file_path.read_bytes()
    errors = []
    saver = SessionSaver(on_error=errors.append, delay=60)
    saver.request(snapshot)
    saver.close()
    assert len(errors) == 1 and isinstance(errors[0], PermissionError)
    assert store.file_path.read_bytes() == before


def test_two_atomic_metadata_merges_keep_distinct_keys(tmp_path):
    store = JsonSessionStore(db_path=tmp_path)
    sid = "new"
    barrier = threading.Barrier(2)
    errors = []

    def writer(key):
        try:
            other = JsonSessionStore(db_path=tmp_path)
            barrier.wait(5)
            other.merge_session_metadata(sid, user_id="tui-user", metadata={key: 1})
        except Exception as exc:
            errors.append(exc)

    workers = [threading.Thread(target=writer, args=(key,)) for key in ("first", "second")]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(6)
    assert not any(w.is_alive() for w in workers) and not errors
    record = store.get_session(sid, user_id="tui-user")
    assert record.metadata == {"first": 1, "second": 1}


@pytest.mark.parametrize("change", ["rename", "remove", "remove-file"])
def test_existing_startup_cannot_overwrite_concurrent_tui_change(tmp_path, monkeypatch, change):
    from mtp.cli import tui
    from mtp.cli.tui_app import MTPApp

    store = JsonSessionStore(db_path=tmp_path)
    record = SessionRecord(session_id="existing", user_id="tui-user", metadata={"tui": {"session_label": "old"}})
    store.upsert_session(record)
    original_lookup = tui._load_session_record
    after_change = []

    def concurrent_lookup(state, sid):
        initial = original_lookup(state, sid)
        if change == "rename":
            store.merge_session_metadata("existing", user_id="tui-user",
                                         metadata={"tui": {"session_label": "external edit"}})
        elif change == "remove":
            store.file_path.write_text("[]")
        else:
            store.file_path.unlink()
        after_change.append(store.file_path.read_bytes() if store.file_path.exists() else None)
        return initial

    monkeypatch.setattr(tui, "_load_session_record", concurrent_lookup)
    monkeypatch.setattr(MTPApp, "run", lambda app: pytest.fail("TUI must not launch"))
    assert main(["tui", "--backend", "codex", "--cwd", str(tmp_path),
                 "--session-db", str(tmp_path), "--session-id", "existing"]) == 1
    if after_change[0] is None:
        assert not store.file_path.exists()
    else:
        assert store.file_path.read_bytes() == after_change[0]


def test_unchanged_startup_resume_never_rewrites_json(tmp_path, monkeypatch):
    from mtp.cli.tui_app import MTPApp

    monkeypatch.setattr(MTPApp, "run", lambda app: None)
    args = ["tui", "--backend", "codex", "--cwd", str(tmp_path),
            "--session-db", str(tmp_path), "--session-id", "existing"]
    assert main(args) == 0
    store = JsonSessionStore(db_path=tmp_path)
    before = store.file_path.read_bytes()
    mtime = store.file_path.stat().st_mtime_ns
    assert main(args) == 0
    assert store.file_path.read_bytes() == before
    assert store.file_path.stat().st_mtime_ns == mtime


@pytest.mark.parametrize("malformed", ["sentinel", ["sentinel"]])
def test_malformed_unrelated_row_prevents_startup_and_metadata_rewrite(tmp_path, monkeypatch, malformed):
    from mtp.cli.tui_app import MTPApp

    store = JsonSessionStore(db_path=tmp_path)
    store.file_path.write_text(json.dumps([row("safe", "tui-user"), malformed]))
    original = store.file_path.read_bytes()
    timestamp = store.file_path.stat().st_mtime_ns
    monkeypatch.setattr(MTPApp, "run", lambda app: pytest.fail("TUI must not launch"))
    assert main(["tui", "--backend", "codex", "--cwd", str(tmp_path),
                 "--session-db", str(tmp_path), "--session-id", "safe"]) == 1
    with pytest.raises(ValueError, match="non-object record"):
        store.merge_session_metadata("safe", user_id="tui-user", metadata={"tui": {}})
    assert store.file_path.read_bytes() == original
    assert store.file_path.stat().st_mtime_ns == timestamp
