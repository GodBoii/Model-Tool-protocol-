"""New TUI sessions store UTC instants, not wall-clock display labels."""

from datetime import UTC, datetime
import json

import pytest

from mtp import JsonSessionStore, SessionRecord
from mtp import session_store
from mtp.cli import tui_codex_backend, tui_workers
from mtp.cli.main import main
from mtp.cli.tui_app import MTPApp

_INSTANT = datetime(2026, 4, 6, 10, 30, tzinfo=UTC)
_LOCAL_LABEL = "2026-04-06 16:00:00"  # Same instant in UTC+05:30.


@pytest.fixture
def tui_store(tmp_path, monkeypatch):
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz is UTC
            return _INSTANT

    monkeypatch.setattr(session_store, "datetime", FixedDatetime)
    monkeypatch.setattr(tui_workers, "now_label", lambda: _LOCAL_LABEL)
    monkeypatch.setattr(tui_codex_backend, "detect_codex_bin", lambda: None)
    monkeypatch.setattr(tui_codex_backend, "codex_config_path", lambda: tmp_path / "unused-config.toml")
    monkeypatch.setattr(MTPApp, "run", lambda self: None)
    return JsonSessionStore(db_path=tmp_path / "sessions")


def _launch(store, session_id):
    return main(["tui", "--backend", "codex", "--cwd", str(store.db_path.parent),
                 "--session-db", str(store.db_path), "--session-id", session_id])


def test_new_tui_session_and_cli_report_creation_in_utc(tui_store, capsys):
    sid = "mtp-utc-startup"
    assert _launch(tui_store, sid) == 0
    row = json.loads(tui_store.file_path.read_bytes())[0]
    assert row["created_at"] == row["updated_at"] == _INSTANT.isoformat()
    assert row["metadata"]["tui"]["updated_at"] == _LOCAL_LABEL
    capsys.readouterr()
    assert main(["sessions", "show", sid, "--session-db", str(tui_store.db_path), "--json"]) == 0
    out, err = capsys.readouterr()
    summary = json.loads(out)
    assert not err and summary["created_at"] == summary["updated_at"] == _INSTANT.isoformat()


@pytest.mark.parametrize("original_time", [
    "2025-03-19 21:02:01",
    "2025-03-19T21:02:01+05:30",
])
def test_reopening_tui_session_preserves_saved_creation_timestamp(tui_store, original_time):
    sid = "mtp-utc-existing"
    record = SessionRecord(session_id=sid, user_id="tui-user", created_at=original_time)
    tui_store.upsert_session(record)
    assert _launch(tui_store, sid) == 0
    row = json.loads(tui_store.file_path.read_bytes())[0]
    assert row["created_at"] == original_time
    assert row["updated_at"] == _INSTANT.isoformat()
    assert row["metadata"]["tui"]["updated_at"] == _LOCAL_LABEL
