"""Completed Anthropic Messages turns are the only executable tool plans."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace as NS

import pytest

from mtp.agent import Agent
from mtp.protocol import ToolSpec
from mtp.providers.anthropic_provider import AnthropicToolCallingProvider
from mtp.runtime import ToolRegistry

SPEC = ToolSpec(
    "echo",
    "Return a value",
    {
        "type": "object",
        "properties": {"value": {"type": "integer"}},
        "required": ["value"],
    },
)


def text_block(text="answer"):
    return NS(type="text", text=text)


def tool_block():
    return NS(type="tool_use", id="call1", name="echo", input={"value": 7})


def adapter(*responses):
    seen = []
    queued = iter(responses)

    def create(**kwargs):
        seen.append(kwargs)
        return next(queued)

    return AnthropicToolCallingProvider(client=NS(messages=NS(create=create))), seen


@pytest.mark.parametrize(
    "stop", ["max_tokens", "model_context_window_exceeded", "pause_turn", "refusal"]
)
@pytest.mark.parametrize("content", [[text_block()], [tool_block()], []])
def test_incomplete_or_refused_turn_is_not_a_plan_or_successful_reply(stop, content):
    response = NS(stop_reason=stop, content=content)
    provider, seen = adapter(response, response)
    with pytest.raises(ValueError, match=stop):
        provider.next_action([], [SPEC])
    with pytest.raises(ValueError, match=stop):
        provider.finalize([], [])
    assert len(seen) == 2


@pytest.mark.parametrize(
    "stop,content",
    [
        (None, [text_block()]),
        ("future_marker", [text_block()]),
        ("tool_use", [text_block()]),
        ("end_turn", [tool_block()]),
        ("stop_sequence", [tool_block()]),
    ],
)
def test_missing_unknown_or_inconsistent_marker_is_rejected(stop, content):
    provider, _ = adapter(NS(stop_reason=stop, content=content))
    with pytest.raises(ValueError, match="stop reason"):
        provider.next_action([], [SPEC])


def test_completed_tool_plan_and_text_still_work():
    provider, seen = adapter(
        NS(stop_reason="tool_use", content=[text_block(), tool_block()]),
        NS(stop_reason="end_turn", content=[text_block("final")]),
        NS(stop_reason="stop_sequence", content=[text_block("stopped")]),
    )
    action = provider.next_action([], [SPEC])
    [call] = action.plan.batches[0].calls
    assert call.name == "echo" and call.arguments == {"value": 7}
    assert provider.finalize([], []) == "final"
    assert provider.next_action([], []).response_text == "stopped"
    assert len(seen) == 3


@pytest.mark.parametrize("finalize", [False, True])
def test_tool_use_cannot_execute_when_no_tools_are_offered(finalize):
    provider, _ = adapter(NS(stop_reason="tool_use", content=[tool_block()]))
    with pytest.raises(ValueError, match="tools"):
        if finalize:
            provider.finalize([], [])
        else:
            provider.next_action([], [])


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("stage", ["planning", "finalization"])
def test_agent_reports_incomplete_turn_without_executing_truncated_tools(
    asynchronous, stage
):
    complete = NS(stop_reason="tool_use", content=[tool_block()])
    incomplete = NS(stop_reason="max_tokens", content=[tool_block()])
    provider, seen = adapter(
        *([incomplete] if stage == "planning" else [complete, incomplete])
    )
    calls = []
    registry = ToolRegistry()
    registry.register_tool(SPEC, lambda value: calls.append(value) or value)
    agent = Agent(provider=provider, tools=registry)
    events = []

    async def collect():
        async for event in agent.arun_loop_events("echo", max_rounds=1):
            events.append(event)

    with pytest.raises(ValueError, match="max_tokens"):
        if asynchronous:
            asyncio.run(collect())
        else:
            for event in agent.run_loop_events("echo", max_rounds=1):
                events.append(event)
    assert not any(e["type"] == "run_completed" for e in events)
    assert events[-1]["type"] == "run_failed"
    assert calls == ([] if stage == "planning" else [7])
    assert len(seen) == (1 if stage == "planning" else 2)
