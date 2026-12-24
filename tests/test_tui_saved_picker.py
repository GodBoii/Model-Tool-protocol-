"""Saved chat suggestions carry the selected, owner-scoped identity through to the store."""
from __future__ import annotations

import asyncio
import json

import pytest

from mtp.cli.tui_indexes import file_signature, load_session_summaries

pytest.importorskip("textual")
from textual.widgets import OptionList

from mtp.cli.tui import _load_session_hierarchical
from mtp.cli.tui_app import MTPApp
from mtp.cli.tui_widgets.input_area import InputArea
from test_tui_app_lifecycle import _make_state


def row(sid, label, updated, owner="tui-user"):
    return {
        "session_id": sid, "user_id": owner, "updated_at": updated,
        "metadata": {"tui": {"session_label": label, "transcript": [{"prompt": "private text"}]}},
    }


def write_rows(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows), encoding="utf-8")


def test_search_filters_before_limiting_and_matches_the_store_scope(tmp_path):
    state = _make_state(tmp_path)
    path = state.session_store.file_path
    rows = [row(f"new-{i:02}", "Recent", f"2026-12-{i:02}") for i in range(1, 32)]
    rows.extend([
        row("old", "Straße notes", "2025", None),
        row("first", "old notes", "2026-01"),
        row("hidden", "Other person's title", "2099", "other"),
        row("first", "duplicate", "2100"),  # get_session returns the first visible record.
    ])
    write_rows(path, rows)
    catalog = load_session_summaries(file_signature(path), user_id=state.user_id)
    assert len(catalog.matching("")) == 30
    assert [s.session_id for s in catalog.matching("STRASSE NOTES")] == ["old"]
    assert [s.session_id for s in catalog.matching("old")] == ["old"]  # full ID beats a newer label
    assert not any(catalog.matching(q) for q in ("hidden", "other person", "private text", "duplicate"))
    anonymous = load_session_summaries(file_signature(path), user_id=None)
    assert [s.session_id for s in anonymous.matching("")] == ["old"]
    assert "hidden" not in _load_session_hierarchical(state, "absent")


async def show_matches(app, pilot, cmd, expected_ids):
    area = app.query_one(InputArea)
    area.focus()
    area.text = cmd
    area.move_cursor((0, len(cmd)))
    options = app.query_one("#suggestion-list", OptionList)
    for _ in range(30):
        await pilot.pause(0.025)
        if options.has_class("visible") and [o.id for o in options.options] == expected_ids:
            return options
    pytest.fail(f"{cmd}: got {[str(o.prompt) for o in options.options]}")


@pytest.mark.parametrize("command", ["/load", "/sessions", "/open"])
def test_selected_old_chat_is_not_replaced_by_a_short_id_or_matching_label(tmp_path, command):
    async def scenario():
        state = _make_state(tmp_path)
        app = MTPApp(state=state)
        a, b = "chat-deadbeef0001", "chat-deadbeef0002"
        rows = [row(f"recent-{i}", "Recent", "2026") for i in range(35)]
        rows += [row(a, "Release notes [red]", "2025-02"),
                 row(b, "Release notes | Straße", "2025-01", None),
                 row("secret", "Release notes of a different user", "2027", "other")]
        write_rows(state.session_store.file_path, rows)
        before = state.session_store.file_path.read_bytes()
        async with app.run_test(size=(115, 40)) as pilot:
            options = await show_matches(app, pilot, command + " RELEASE notes", [a, b])
            assert "[red]" in str(options.options[0].prompt)
            await pilot.press("enter")
            assert app.focused is options and app._state.session_id == state.session_id
            await pilot.press("down", "enter")
            await pilot.pause()
            if command == "/open":
                import io
                from rich.console import Console
                assert app._state.session_id == state.session_id and len(app._command_results) == 1
                console = Console(file=io.StringIO(), width=110)
                console.print(app._command_results[0])
                assert f"session={b}" in console.file.getvalue() and a not in console.file.getvalue()
            else:
                assert app._state.session_id == b
                assert app._state.session_label == "Release notes | Straße"
                assert len(app._conversations) == 2
        assert state.session_store.file_path.read_bytes() == before  # no write or ownership change

    asyncio.run(scenario())


@pytest.mark.parametrize("new_owner", ["other", None])
def test_stale_selection_does_not_fall_back_to_another_id(tmp_path, new_owner):
    async def scenario():
        state = _make_state(tmp_path)
        app = MTPApp(state=state)
        path = state.session_store.file_path
        write_rows(path, [row("target", "first label", "2026")])
        async with app.run_test(size=(100, 36)) as pilot:
            await show_matches(app, pilot, "/load first label", ["target"])
            rows = [row("prefix-target", "should never open", "2027")]
            if new_owner is not None:
                rows.append(row("target", "moved", "2028", new_owner))
            write_rows(path, rows)
            await pilot.press("enter")
            await pilot.pause()
            assert app._state.session_id == state.session_id and len(app._conversations) == 1
            assert any("no longer available" in str(item) for item in app._command_results)

    asyncio.run(scenario())
