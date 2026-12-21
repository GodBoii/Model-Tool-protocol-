"""Public model-usage accumulator behavior for sync and async stream clients."""

import asyncio

from mtp import AgentAction, ExecutionPlan, MTPAgent, ToolBatch, ToolCall, ToolRegistry
from mtp import RunUsageSummary, ToolSpec


class LocalProvider:
    def next_action(self, messages, tools):
        if any(message["role"] == "tool" for message in messages):
            return AgentAction(
                response_text="ready",
                metadata={"usage": {"input_tokens": 0, "output_tokens": 3,
                                    "total_tokens": 3, "cached_input_tokens": 2}},
            )
        return AgentAction(plan=ExecutionPlan(batches=[
            ToolBatch(mode="sequential", calls=[ToolCall(id="echo", name="echo", arguments={})]),
        ]))


def build_agent():
    tools = ToolRegistry()
    tools.register_tool(ToolSpec("echo", "Echo"), lambda: "fixture")
    return MTPAgent(provider=LocalProvider(), tools=tools)


def test_reduces_public_sync_and_async_events():
    sync = RunUsageSummary()
    for event in build_agent().run_events("Run", max_rounds=2):
        sync.add_event(event)

    async def reduce_events():
        summary = RunUsageSummary()
        async for event in build_agent().arun_events("Run", max_rounds=2):
            summary.add_event(event)
        return summary

    assert asyncio.run(reduce_events()) == sync
    assert sync.llm_calls == 2
    assert sync.calls_with_usage == 1
    assert sync.totals == {
        "input_tokens": 0, "output_tokens": 3, "total_tokens": 3, "cached_input_tokens": 2,
    }
    assert sync.calls_by_metric == {metric: 1 for metric in sync.totals}


def test_does_not_invent_totals_or_accept_nonusage_fields():
    summary = RunUsageSummary()
    summary.add_event({"type": "run_started", "usage": {"input_tokens": 999}})
    summary.add_event({"type": "llm_response", "reasoning": "not collected", "usage": {
        "input_tokens": 2, "reasoning_tokens": 1, "rate": 7, "total_tokens": -1,
        "cached_input_tokens": True, "output_tokens": 1.0, "cache_write_tokens": "2",
    }})
    summary.add_event({"type": "llm_response", "usage": {"input_tokens": 0, "output_tokens": 0}})
    summary.add_event({"type": "llm_response", "usage": {"unexpected_metric": 3}})
    summary.add_event({"type": "llm_response", "usage": []})

    assert summary.llm_calls == 4
    assert summary.calls_with_usage == 2
    assert summary.totals == {"input_tokens": 2, "output_tokens": 0, "reasoning_tokens": 1}
    assert summary.calls_by_metric == {"input_tokens": 2, "output_tokens": 1, "reasoning_tokens": 1}
