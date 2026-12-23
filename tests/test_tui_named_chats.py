"""Name and navigate open chats without changing provider sessions."""
from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("textual")
from textual.widgets import Tab

from mtp.cli.tui_app import MTPApp
from mtp.cli.tui_state import TranscriptTurn
from mtp.cli.tui_widgets.input_area import InputArea
from test_tui_app_lifecycle import _make_state, fake_runner  # noqa: F401


async def command(app, pilot, text):
    area = app.query_one(InputArea)
    area.focus()
    area.text = text
    area.cursor_location = (0, len(text))
    await pilot.pause()
    await pilot.press("enter")
    await pilot.pause()


def output(app):
    return "\n".join(str(value) for value in app._command_results)


def test_rename_persists_without_replacing_id_history_or_backend(tmp_path, fake_runner):
    async def scenario():
        state = _make_state(tmp_path)
        state.codex_session_id = "provider-conversation"
        original_turn = TranscriptTurn(
            prompt="first", response="second", attachments=[], warnings=[], usage_lines=[],
            backend="codex", model="example", created_at="2026-12-23 10:00",
        )
        state.transcript.append(original_turn)
        app = MTPApp(state=state)
        async with app.run_test(size=(100, 36)) as pilot:
            await command(app, pilot, "/rename Release [Q4] notes")
            assert state.session_label == "Release [Q4] notes"
            assert app.query_one(f"#{app.active_conversation.tab_id}", Tab).label.plain == "1 Release [Q4] notes"
            assert state.transcript == [original_turn]
            assert fake_runner.calls == []
        record = state.session_store.get_session(state.session_id, user_id=state.user_id)
        assert record.metadata["tui"]["session_label"] == "Release [Q4] notes"
        assert record.metadata["tui"]["codex_session_id"] == "provider-conversation"
        assert record.metadata["tui"]["transcript"][0]["prompt"] == "first"

    asyncio.run(scenario())


def test_name_switch_and_tab_filter_use_full_labels_and_stable_positions(tmp_path):
    async def scenario():
        app = MTPApp(state=_make_state(tmp_path))
        common = "A deliberately long chat label"
        async with app.run_test(size=(100, 36)) as pilot:
            await command(app, pilot, "/rename " + common + " Straße")
            first = app.active_conversation
            await command(app, pilot, "/new " + common + " Straße notes")
            second = app.active_conversation
            await command(app, pilot, "/new 2")
            third = app.active_conversation
            await command(app, pilot, "/switch A deliberately")
            assert app.active_conversation is third
            assert "mbiguous" in output(app)
            assert "1" in output(app) and "2" in output(app)
            await command(app, pilot, "/switch " + common + " STRASSE")
            assert app.active_conversation is first
            await command(app, pilot, "/switch " + common + " Straße n")
            assert app.active_conversation is second
            await command(app, pilot, "/tabs STRASSE notes")
            assert common + " Straße notes" in output(app)
            assert "2  " in output(app) and "1  " not in output(app)
            await command(app, pilot, "/switch no such chat")
            assert app.active_conversation is second and "No" in output(app)
            await command(app, pilot, "/tabs nowhere")
            assert "No" in output(app) and "Straße" not in output(app)
            await command(app, pilot, "/switch 3")
            assert app.active_conversation is third
            await command(app, pilot, "/switch 2")
            assert app.active_conversation is second  # Position wins over numeric label.

    asyncio.run(scenario())


def test_duplicate_names_and_invalid_renames_do_not_mutate_state(tmp_path):
    async def scenario():
        app = MTPApp(state=_make_state(tmp_path))
        async with app.run_test(size=(100, 36)) as pilot:
            await command(app, pilot, "/rename deploy")
            await command(app, pilot, "/new DEPLOY")
            current = app.active_conversation
            await command(app, pilot, "/switch deploy")
            assert app.active_conversation is current
            assert "mbiguous" in output(app)
            for value in ("", "bad\nlabel", "x" * 81, "bad\x1blabel"):
                app._dispatch_command("rename", value)
                assert current.state.session_label == "DEPLOY"
                assert "label" in output(app)
            await command(app, pilot, "/close deploy")
            assert len(app._conversations) == 2  # Closing still requires a position.

    asyncio.run(scenario())


def test_rename_running_chat_keeps_its_reply_queue_and_attachments(tmp_path, fake_runner):
    async def scenario():
        app = MTPApp(state=_make_state(tmp_path))
        async with app.run_test(size=(100, 36)) as pilot:
            original = app.active_conversation
            app._send_prompt("one")
            run = await fake_runner.wait_started()
            original.pending_attachments.append("later.txt")
            app._send_prompt("two")
            await command(app, pilot, "/rename active chat")
            await command(app, pilot, "/new other")
            await command(app, pilot, "/switch active")
            assert app.active_conversation is original
            assert original.running and [p.text for p in original.queue] == ["two"]
            assert original.pending_attachments == ["later.txt"]
            run["release"].set()
            follow = await fake_runner.wait_started()
            follow["release"].set()
            await pilot.pause(0.4)
            assert original.state.session_label == "active chat"
            assert [t.prompt for t in original.state.transcript] == ["one", "two"]

    asyncio.run(scenario())


def test_palette_rename_preserves_an_unsent_draft_and_close_renumbers_tabs(tmp_path):
    from mtp.cli.tui_commands import _make_command

    async def scenario():
        app = MTPApp(state=_make_state(tmp_path))
        async with app.run_test(size=(100, 36)) as pilot:
            area = app.query_one(InputArea)
            rename = _make_command(app, "rename", "")
            area.text = "unfinished message"
            await rename()
            assert area.text == "unfinished message"
            area.text = ""
            await rename()
            assert area.text == "/rename " and area.cursor_location == (0, 8)
            await command(app, pilot, "/rename One")
            await command(app, pilot, "/new Two")
            second = app.active_conversation
            await command(app, pilot, "/new Three")
            await command(app, pilot, "/close 1")
            await command(app, pilot, "/switch tw")
            assert app.active_conversation is second
            assert app.query_one(f"#{second.tab_id}", Tab).label.plain == "1 Two"

    asyncio.run(scenario())
