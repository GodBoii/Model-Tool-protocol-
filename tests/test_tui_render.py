"""Rendering behaviour of the chat log: incremental updates and history windowing."""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("textual")

from mtp.cli import tui_app
from mtp.cli.tui_app import MTPApp
from mtp.cli.tui_state import TranscriptTurn, now_label
from mtp.cli.tui_widgets.chat_log import (
    HISTORY_PAGE,
    HISTORY_WINDOW,
    AssistantMessageWidget,
    ChatLog,
    ToolCallWidget,
    UserMessageWidget,
)
from mtp.cli.tui_widgets.stream_markdown import StreamingMarkdown

from test_tui_app_lifecycle import FakeRunner, _make_state, fake_runner  # noqa: F401  (fixture)
from tui_test_helpers import wait_until


def _turn(index: int) -> TranscriptTurn:
    return TranscriptTurn(
        prompt=f"question {index}", response=f"answer {index}", backend="codex", model="gpt-test",
        attachments=[], warnings=[], usage_lines=[], created_at=now_label(),
    )


def test_streaming_updates_reuse_widgets(tmp_path: Path, fake_runner: FakeRunner) -> None:
    async def scenario() -> None:
        app = MTPApp(state=_make_state(tmp_path))
        async with app.run_test(size=(120, 40)) as pilot:
            app._send_prompt("hi")
            run = await fake_runner.wait_started()
            emit = run["emit"]
            chat_log = app.active_chat_log
            try:
                await asyncio.to_thread(emit, "tool_detail", {
                    "type": "tool_started", "tool_name": "fs.read", "call_id": "c1", "started_at_ms": 1,
                })
                await asyncio.to_thread(emit, "text", "First paragraph.\n\n")
                await wait_until(pilot, lambda: chat_log.spinner_clock.active and
                                 chat_log.query_one(StreamingMarkdown).text == "First paragraph.\n\n")

                live = chat_log._live_widget
                assert live is not None
                tool = live.query_one(ToolCallWidget)
                markdown = live.query_one(StreamingMarkdown)

                await asyncio.to_thread(emit, "text", "Second")
                await asyncio.to_thread(emit, "tool_detail", {
                    "type": "tool_finished", "tool_name": "fs.read", "call_id": "c1", "success": True,
                    "finished_at_ms": 5, "result_preview": "ok",
                })
                await wait_until(pilot, lambda: markdown.text == "First paragraph.\n\nSecond"
                                 and not chat_log.spinner_clock.active)
                assert live.query_one(ToolCallWidget) is tool
                assert live.query_one(StreamingMarkdown) is markdown
            finally:
                run["release"].set()

            await wait_until(pilot, lambda: chat_log._live_widget is None)
            # The live widget becomes the finished turn instead of being rebuilt.
            assert live.is_mounted
            assert list(chat_log.query(AssistantMessageWidget)) == [live]

    asyncio.run(scenario())


def test_trailing_tool_completion_survives_a_missed_textual_timer(
    tmp_path: Path, fake_runner: FakeRunner, monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_set_timer = MTPApp.set_timer

    def skip_missed_preview(self, delay, callback=None, **kwargs):
        timer = original_set_timer(self, delay, callback, **kwargs)
        if "_render_live_preview" in getattr(callback, "__qualname__", ""):
            # Model a skipped one-shot tick after scheduler preemption.
            timer.stop()
        return timer

    async def scenario() -> None:
        app = MTPApp(state=_make_state(tmp_path))
        async with app.run_test(size=(120, 40)) as pilot:
            app._send_prompt("hi")
            run = await fake_runner.wait_started()
            emit = run["emit"]
            log = app.active_chat_log
            try:
                await asyncio.to_thread(emit, "tool_detail", {
                    "type": "tool_started", "tool_name": "echo", "call_id": "c1",
                })
                await wait_until(pilot, lambda: log.spinner_clock.active)
                live = app._active.live
                assert live is not None
                widget = log.query_one(ToolCallWidget)

                # Make the only following event hit the trailing-render window.
                now = live.last_render_at + tui_app._LIVE_RENDER_INTERVAL / 2
                monkeypatch.setattr(tui_app, "time", SimpleNamespace(monotonic=lambda: now))
                monkeypatch.setattr(MTPApp, "set_timer", skip_missed_preview)
                await asyncio.to_thread(emit, "tool_detail", {
                    "type": "tool_finished", "tool_name": "echo", "call_id": "c1",
                    "success": True, "result_preview": "ok",
                })
                await wait_until(pilot, lambda: not log.spinner_clock.active)
                assert log.query_one(ToolCallWidget) is widget
                assert widget._item["status"] == "completed"
                assert live.flush_timer is None
            finally:
                run["release"].set()
                await wait_until(pilot, lambda: not app._active.running)

    asyncio.run(scenario())


def test_shutdown_cancels_pending_live_preview(
    tmp_path: Path, fake_runner: FakeRunner, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        app = MTPApp(state=_make_state(tmp_path))
        run = None
        try:
            async with app.run_test(size=(120, 40)) as pilot:
                app._send_prompt("hi")
                run = await fake_runner.wait_started()
                conv = app._active
                live = conv.live
                assert live is not None
                emit = run["emit"]
                await asyncio.to_thread(emit, "tool_detail", {
                    "type": "tool_started", "tool_name": "echo", "call_id": "c1",
                })
                await wait_until(pilot, lambda: app.active_chat_log.spinner_clock.active)
                # Keep the handle pending until app teardown without sleeping.
                monkeypatch.setattr(tui_app, "_LIVE_RENDER_INTERVAL", 60)
                await asyncio.to_thread(emit, "tool_detail", {
                    "type": "tool_finished", "tool_name": "echo", "call_id": "c1",
                    "success": True,
                })
                await wait_until(pilot, lambda: live.flush_timer is not None)
                stale = live.flush_timer
                assert stale is not None
                live.cancel_flush()
                app._render_live_preview(conv)
                pending = live.flush_timer
                assert stale.cancelled() and pending is not None
                # An already queued callback must not clear a newer handle.
                app._flush_live_preview(conv, live, stale)
                assert live.flush_timer is pending
            assert pending.cancelled()
            assert live.flush_timer is None
            # Even a callback delivered as the view detached does not render.
            app._flush_live_preview(conv, live, pending)
        finally:
            if run is not None:
                run["release"].set()

    asyncio.run(scenario())


def test_completing_a_turn_does_not_rebuild_history(tmp_path: Path, fake_runner: FakeRunner) -> None:
    async def scenario() -> None:
        state = _make_state(tmp_path)
        state.transcript = [_turn(0)]
        app = MTPApp(state=state)
        async with app.run_test(size=(120, 40)) as pilot:
            chat_log = app.active_chat_log
            first_user = chat_log.query(UserMessageWidget).first()
            app._send_prompt("next")
            run = await fake_runner.wait_started()
            run["release"].set()
            await pilot.pause(0.3)
            users = list(chat_log.query(UserMessageWidget))
            assert users[0] is first_user
            assert len(users) == 2
            # The in-flight banner is removed once the turn is saved.
            texts = [str(w.render()) for w in chat_log.query("SystemMessageWidget")]
            assert not any("mode=" in text for text in texts)

    asyncio.run(scenario())


def test_long_history_mounts_a_window_and_loads_more(tmp_path: Path, fake_runner: FakeRunner) -> None:
    async def scenario() -> None:
        state = _make_state(tmp_path)
        state.transcript = [_turn(i) for i in range(70)]
        app = MTPApp(state=state)
        async with app.run_test(size=(120, 40)) as pilot:
            chat_log = app.active_chat_log
            await pilot.pause()

            def mounted_prompts() -> list[str]:
                return [w._text for w in chat_log.query(UserMessageWidget)]

            assert len(mounted_prompts()) == HISTORY_WINDOW
            assert mounted_prompts()[-1] == "question 69"
            assert chat_log.hidden_turn_count == 70 - HISTORY_WINDOW

            chat_log.show_earlier()
            await pilot.pause()
            assert len(mounted_prompts()) == HISTORY_WINDOW + HISTORY_PAGE
            assert mounted_prompts()[0] == f"question {70 - HISTORY_WINDOW - HISTORY_PAGE}"

            while chat_log.hidden_turn_count:
                chat_log.show_earlier()
            await pilot.pause()
            prompts = mounted_prompts()
            assert prompts == [f"question {i}" for i in range(70)]
            assert chat_log.hidden_turn_count == 0
            assert not list(chat_log.query("EarlierTurnsButton"))

    asyncio.run(scenario())
