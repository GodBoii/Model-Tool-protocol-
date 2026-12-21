"""Textual transcripts are correct even when updates beat child mounting."""
from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("textual")

from textual.app import App, ComposeResult
from textual.widgets import Static

from mtp.cli.tui_widgets.chat_log import AssistantMessageWidget, ChatLog, ChatMessage
from mtp.cli.tui_widgets.stream_markdown import MarkdownBlock


class TranscriptApp(App):
    def compose(self) -> ComposeResult:
        yield ChatLog(id="first")
        yield ChatLog(id="second")


def _reply(text: str, model: str, *, live: bool = False) -> ChatMessage:
    return ChatMessage("assistant", text, model=model, is_live=live)


def _assert_reply(widget: AssistantMessageWidget, text: str, model: str) -> None:
    header = widget.query_one(".assistant-header", Static)
    assert str(header.content).strip() == f"< Agent  {model}"
    assert widget.query_one(MarkdownBlock).text == text


def test_stream_frames_finalize_before_mount_and_next_turn():
    async def scenario():
        app = TranscriptApp()
        async with app.run_test() as pilot:
            log = app.query_one("#first", ChatLog)
            log.set_live_assistant_message(_reply("partial one", "one", live=True))
            first = log._live_widget
            assert first is not None and not first.is_mounted
            log.set_live_assistant_message(_reply("partial two", "two", live=True))
            log.finalize_live_assistant_message(_reply("completed first", "final"))
            log.set_live_assistant_message(_reply("started second", "second", live=True))
            log.finalize_live_assistant_message(_reply("completed second", "second"))
            await pilot.pause()

            replies = list(log.query(AssistantMessageWidget))
            assert len(replies) == 2 and replies[0] is first
            assert log._live_widget is None
            _assert_reply(first, "completed first", "final")
            _assert_reply(replies[1], "completed second", "second")

    asyncio.run(scenario())


def test_clearing_a_pending_reply_does_not_leave_ghost_widgets():
    from tui_test_helpers import wait_until

    async def scenario():
        app = TranscriptApp()
        async with app.run_test() as pilot:
            log = app.query_one("#first", ChatLog)
            log.add_assistant_message(_reply("pending saved answer", "old"))
            discarded = log.query_one(AssistantMessageWidget)
            assert not discarded.is_mounted
            log.clear()
            log.add_assistant_message(_reply("replacement answer", "new"))
            await wait_until(pilot, lambda: not discarded.is_attached)

            replies = list(log.query(AssistantMessageWidget))
            assert len(replies) == 1 and replies[0] is not discarded
            assert not discarded.is_attached
            _assert_reply(replies[0], "replacement answer", "new")

    asyncio.run(scenario())


def test_hidden_log_and_visible_log_finalize_independently():
    async def scenario():
        app = TranscriptApp()
        async with app.run_test() as pilot:
            first = app.query_one("#first", ChatLog)
            second = app.query_one("#second", ChatLog)
            second.display = False
            first.set_live_assistant_message(_reply("working first", "one", live=True))
            first.display = False
            second.display = True
            second.set_live_assistant_message(_reply("working second", "two", live=True))
            first.finalize_live_assistant_message(_reply("background final", "one"))
            second.finalize_live_assistant_message(_reply("foreground final", "two"))
            await pilot.pause()

            _assert_reply(first.query_one(AssistantMessageWidget), "background final", "one")
            _assert_reply(second.query_one(AssistantMessageWidget), "foreground final", "two")

    asyncio.run(scenario())


def test_shutting_down_while_history_is_pending_does_not_crash():
    async def scenario():
        app = TranscriptApp()
        async with app.run_test():
            log = app.query_one("#first", ChatLog)
            log.add_assistant_message(_reply("pending saved answer", "old"))
            log.clear()
            log.add_assistant_message(_reply("replacement answer", "new"))
            app.exit()

    asyncio.run(scenario())
