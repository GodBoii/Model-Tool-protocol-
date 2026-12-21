"""Saved session IDs must not resolve to a different chat."""
from __future__ import annotations

import pytest

from mtp import JsonSessionStore, SessionRecord
from mtp.cli.main import main

pytest.importorskip("textual")
from mtp.cli.tui_app import MTPApp


def test_startup_refuses_ambiguous_short_id(tmp_path, monkeypatch, capsys):
    store = JsonSessionStore(db_path=tmp_path)
    for sid in ("mtp-deadbeef00000001", "mtp-deadbeef00000002"):
        store.upsert_session(SessionRecord(session_id=sid, user_id="tui-user"))
    original = store.file_path.read_bytes()
    launched = []
    monkeypatch.setattr(MTPApp, "run", lambda self: launched.append(self))

    code = main(["tui", "--backend", "codex", "--cwd", str(tmp_path),
                 "--session-db", str(tmp_path), "--session-id", "deadbeef"])

    assert code == 2
    assert not launched
    assert store.file_path.read_bytes() == original
    diagnostic = capsys.readouterr().err
    assert "ambiguous" in diagnostic.lower()
    assert "mtp-deadbeef00000001" in diagnostic
    assert "mtp-deadbeef00000002" in diagnostic


def test_viewer_prefers_full_id_to_a_more_recent_short_match(tmp_path):
    import io

    from rich.console import Console

    from test_tui_app_lifecycle import _make_state

    state = _make_state(tmp_path)
    # A previously supplied --session-id can legitimately be only eight characters.
    for sid in ("deadbeef", "mtp-deadbeef00000002"):
        state.session_store.upsert_session(SessionRecord(session_id=sid, user_id=state.user_id))
    app = MTPApp(state=state)
    try:
        console = Console(file=io.StringIO(), width=100)
        console.print(app._build_session_open_text("DEADBEEF"))
        output = console.file.getvalue()
        assert "session=deadbeef" in output
        assert "mtp-deadbeef00000002" not in output
    finally:
        app.session_saver.close()


def test_viewer_refuses_collisions_but_keeps_unique_short_ids(tmp_path):
    from test_tui_app_lifecycle import _make_state

    state = _make_state(tmp_path)
    for sid in ("mtp-deadbeef00000001", "mtp-deadbeef00000002", "mtp-0123456700000003"):
        state.session_store.upsert_session(SessionRecord(session_id=sid, user_id=state.user_id))
    app = MTPApp(state=state)
    try:
        diagnostic = app._build_session_open_text("deadbeef")
        assert isinstance(diagnostic, str)
        assert "Ambiguous session ID" in diagnostic
        assert "mtp-deadbeef00000001" in diagnostic
        assert "mtp-deadbeef00000002" in diagnostic
        from rich.panel import Panel

        assert isinstance(app._build_session_open_text("01234567"), Panel)
    finally:
        app.session_saver.close()
