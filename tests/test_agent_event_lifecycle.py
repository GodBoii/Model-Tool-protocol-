"""Closing a public event stream releases the active run, even at startup."""

from contextlib import aclosing, closing

import pytest

from mtp import Agent
from mtp.agent import AgentAction


class LocalProvider:
    calls = 0

    def next_action(self, messages, tools):
        self.calls += 1
        return AgentAction(response_text="local reply")


@pytest.mark.parametrize("pre_cancel", [False, True])
def test_sync_early_event_close_releases_run(pre_cancel):
    provider = LocalProvider()
    agent = Agent.MTPAgent(provider=provider, tools=Agent.ToolRegistry())
    with closing(agent.run_events("hello", run_id="early")) as events:
        assert next(events)["type"] == "run_started"
        assert agent.steer_run("early", "queued")
        if pre_cancel:
            assert agent.cancel_run("early")

    assert not agent.cancel_run("early")
    assert not agent.steer_run("early", "late")
    assert agent.take_unapplied_steering("early") == ["queued"]
    assert provider.calls == 0
    assert agent.run("another request") == "local reply"


@pytest.mark.asyncio
@pytest.mark.parametrize("pre_cancel", [False, True])
async def test_async_early_event_close_releases_run(pre_cancel):
    provider = LocalProvider()
    agent = Agent.MTPAgent(provider=provider, tools=Agent.ToolRegistry())
    async with aclosing(agent.arun_events("hello", run_id="early")) as events:
        assert (await anext(events))["type"] == "run_started"
        assert agent.steer_run("early", "queued")
        if pre_cancel:
            assert agent.cancel_run("early")

    assert not agent.cancel_run("early")
    assert not agent.steer_run("early", "late")
    assert agent.take_unapplied_steering("early") == ["queued"]
    assert provider.calls == 0
    assert await agent.arun("another request") == "local reply"
