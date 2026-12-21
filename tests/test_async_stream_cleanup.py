"""Lifecycle of SDK adapters when a blocking stream backs an async iterator."""

from __future__ import annotations

import asyncio
from threading import Event
from types import SimpleNamespace

import pytest

from mtp.async_stream import async_from_sync
from mtp.providers.bedrock_provider import BedrockConverseToolCallingProvider
from mtp.providers.compatible_provider import OpenAICompatibleToolCallingProvider
from mtp.providers.groq_provider import GroqToolCallingProvider
from mtp.providers.lmstudio_provider import LMStudioToolCallingProvider
from mtp.providers.ollama_provider import OllamaToolCallingProvider
from mtp.providers.responses_provider import OpenAIResponsesToolCallingProvider


class _BlockingIterator:
    def __init__(self, *, block: bool = False) -> None:
        self.block = block
        self.entered = Event()
        self.release = Event()
        self.closed = Event()
        self.reads = 0
        self.close_calls = 0
        self.close_during_read = False

    def __iter__(self):
        return self

    def __next__(self):
        self.reads += 1
        self.entered.set()
        if self.block and not self.release.wait(5):
            raise RuntimeError("fixture was not released")
        return "hello"

    def close(self):
        self.close_calls += 1
        if self.block and self.entered.is_set() and not self.release.is_set():
            self.close_during_read = True
            raise ValueError("generator already executing")
        self.closed.set()


@pytest.mark.parametrize("phase", ["factory", "read"])
def test_cancelled_worker_closes_its_iterator_when_available(phase):
    async def scenario():
        factory_entered = Event()
        iterator = _BlockingIterator(block=phase == "read")

        def factory():
            factory_entered.set()
            if phase == "factory" and not iterator.release.wait(5):
                raise RuntimeError("fixture was not released")
            return iterator

        stream = async_from_sync(factory)
        task = asyncio.create_task(anext(stream))
        target = factory_entered if phase == "factory" else iterator.entered
        try:
            assert await asyncio.to_thread(target.wait, 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)
            assert not iterator.close_during_read
        finally:
            iterator.release.set()
        assert await asyncio.to_thread(iterator.closed.wait, 1)
        assert iterator.close_calls == 1
        assert iterator.reads == (phase == "read")
        await stream.aclose()
        assert iterator.close_calls == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("fallback", [
    OpenAICompatibleToolCallingProvider.astream_next_action,
    OpenAIResponsesToolCallingProvider.astream_next_action,
    GroqToolCallingProvider.afinalize_stream,
    BedrockConverseToolCallingProvider.astream_next_action,
    BedrockConverseToolCallingProvider.afinalize_stream,
    LMStudioToolCallingProvider.astream_next_action,
    OllamaToolCallingProvider.astream_next_action,
], ids=lambda fallback: fallback.__qualname__)
def test_provider_aclose_closes_inner_blocking_iterator_before_return(fallback):
    async def scenario():
        iterator = _BlockingIterator()
        adapter = SimpleNamespace(
            _async_client=None,
            _native_adapter=None,
            stream_next_action=lambda *_: iterator,
            finalize_stream=lambda *_: iterator,
        )
        stream = fallback(adapter, [], [])
        assert await anext(stream) == "hello"
        await stream.aclose()
        assert iterator.closed.is_set()
        assert iterator.close_calls == 1
        assert iterator.reads == 1

    asyncio.run(scenario())


def test_bridge_passes_ordered_items_and_closes_on_exhaustion():
    class FiniteIterator(_BlockingIterator):
        def __next__(self):
            self.reads += 1
            if self.reads > 2:
                raise StopIteration
            return str(self.reads)

    async def scenario():
        iterator = FiniteIterator()
        assert [value async for value in async_from_sync(lambda: iterator)] == ["1", "2"]
        assert iterator.closed.is_set()
        assert iterator.close_calls == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("consumer", ["close", "cancel"])
def test_openai_sdk_fallback_closes_real_mock_transport_response(consumer):
    import json

    httpx = pytest.importorskip("httpx")
    openai = pytest.importorskip("openai")

    def delta(text):
        data = {
            "id": "chatcmpl-fixture", "created": 1, "model": "fixture",
            "object": "chat.completion.chunk",
            "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}],
        }
        return f"data: {json.dumps(data)}\n\n".encode()

    class ResponseBody(httpx.SyncByteStream):
        def __init__(self):
            self.entered = Event()
            self.release = Event()
            self.closed = Event()
            self.close_calls = 0

        def __iter__(self):
            yield delta("hello")
            self.entered.set()
            if not self.release.wait(5):
                raise RuntimeError("fixture was not released")
            yield delta("unused")
            yield b"data: [DONE]\n\n"

        def close(self):
            self.close_calls += 1
            self.closed.set()

    async def scenario():
        body = ResponseBody()

        def send(request):
            assert request.url.path == "/v1/chat/completions"
            assert json.loads(request.content)["messages"] == [{"role": "user", "content": "hello"}]
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=body)

        with openai.OpenAI(
            api_key="synthetic-fixture",
            base_url="http://127.0.0.1:9931/v1",
            http_client=httpx.Client(transport=httpx.MockTransport(send), trust_env=False),
            max_retries=0,
        ) as client:
            adapter = OpenAICompatibleToolCallingProvider(
                model="fixture", base_url="http://127.0.0.1:9931/v1", client=client,
            )
            stream = adapter.astream_next_action([{"role": "user", "content": "hello"}], [])
            try:
                assert await anext(stream) == {"type": "text_chunk", "chunk": "hello"}
                if consumer == "close":
                    await stream.aclose()
                    assert body.closed.is_set()
                    assert not body.entered.is_set()
                else:
                    task = asyncio.create_task(anext(stream))
                    assert await asyncio.to_thread(body.entered.wait, 2)
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await asyncio.wait_for(task, 2)
                    assert not body.closed.is_set()
            finally:
                body.release.set()
            assert await asyncio.to_thread(body.closed.wait, 1)
            await stream.aclose()
            assert body.close_calls == 1

    asyncio.run(scenario())
