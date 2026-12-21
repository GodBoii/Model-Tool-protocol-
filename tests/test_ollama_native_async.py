"""Private-loopback wire and ownership contracts for the async Ollama SDK."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import sys
from types import SimpleNamespace

import pytest

from mtp.agent import AgentAction
from mtp.providers import Ollama

_MESSAGES = [{"role": "user", "content": "Echo fixture."}]


def _record(text, *, done, **fields):
    return dict(model="fixture", message={"role": "assistant", "content": text}, done=done, **fields)


class _AsyncFixture:
    def __init__(self):
        self.requests = []
        self.close_count = 0
        self.stream_closes = 0

    async def chat(self, **request):
        self.requests.append(request)
        if not request["stream"]:
            return _record("hello", done=True, prompt_eval_count=5, eval_count=1)
        async def stream():
            try:
                yield _record("hel", done=False)
                yield _record("lo", done=True, prompt_eval_count=5, eval_count=1)
            finally:
                self.stream_closes += 1
        return stream()

    async def close(self):
        self.close_count += 1


def test_borrowed_async_adapter_uses_no_blocking_fallback_or_client_close(monkeypatch):
    async def unexpected(*args, **kwargs):
        pytest.fail("native async operations must not use the blocking pool")

    monkeypatch.setattr(asyncio, "to_thread", unexpected)
    async def scenario():
        client = _AsyncFixture()
        adapter = Ollama(model="fixture", async_client=client, options={"temperature": 0})
        assert adapter.capabilities().supports_native_async
        with pytest.raises(RuntimeError, match="async"):
            adapter.next_action(_MESSAGES, [])
        action = await adapter.anext_action(_MESSAGES, [])
        assert action.response_text == "hello"
        assert action.metadata["usage"] == {"input_tokens": 5,"output_tokens": 1,"total_tokens": 6}
        items = [item async for item in adapter.astream_next_action(_MESSAGES, [])]
        assert items[:2] == [{"type":"text_chunk","chunk":"hel"}, {"type":"text_chunk","chunk":"lo"}]
        assert isinstance(items[-1], AgentAction) and items[-1].response_text == "hello"
        assert items[-1].metadata["usage"] == action.metadata["usage"]
        assert await adapter.afinalize(_MESSAGES, []) == "hello"
        assert [s async for s in adapter.afinalize_stream(_MESSAGES, [])] == ["hel","lo"]
        assert adapter._last_stream_usage == action.metadata["usage"]
        await adapter.aclose()
        assert client.close_count == 0 and client.stream_closes == 2
        assert [r["stream"] for r in client.requests] == [False, True, False, True]
        assert all(r["options"]=={"temperature":0} and "tools" not in r for r in client.requests)

    asyncio.run(scenario())


def test_owned_async_adapter_closes_once_with_public_sdk_method(monkeypatch):
    created = []
    class Owned(_AsyncFixture):
        def __init__(self, **kwargs):
            super().__init__()
            created.append((self,kwargs))

    monkeypatch.setitem(sys.modules, "ollama", SimpleNamespace(AsyncClient=Owned))
    monkeypatch.delenv("OLLAMA_API_KEY", raising=False)
    async def scenario():
        adapter = Ollama(model="fixture", host="http://127.0.0.1:11434", native_async=True)
        assert adapter.capabilities().supports_native_async
        client, options = created[0]
        assert len(created) == 1 and options == {"host":"http://127.0.0.1:11434"}
        assert (await adapter.anext_action(_MESSAGES, [])).response_text == "hello"
        await adapter.aclose()
        await adapter.aclose()
        assert client.close_count == 1

    asyncio.run(scenario())


def test_native_ownership_needs_public_close_but_existing_sync_does_not(monkeypatch):
    class OlderSDK:
        def __init__(self, **kwargs):
            pytest.fail("must reject unsupported native ownership before constructing the SDK")

    monkeypatch.setitem(sys.modules, "ollama", SimpleNamespace(AsyncClient=OlderSDK))
    sync = Ollama(model="fixture", client=SimpleNamespace())
    assert not sync.capabilities().supports_native_async
    with pytest.raises(RuntimeError, match=r"AsyncClient\.close"):
        Ollama(model="fixture", native_async=True)


@asynccontextmanager
async def _held_reply():
    requests = []
    started = asyncio.Event()
    disconnected = asyncio.Event()
    release = asyncio.Event()
    done = asyncio.Event()

    async def handle(reader, writer):
        watched = []
        try:
            raw = (await reader.readuntil(b"\r\n\r\n")).decode("ascii")
            first, *headers = raw.split("\r\n")
            assert first.startswith("POST /api/chat HTTP/")
            parsed = {k.strip().lower(): v.strip() for k,_,v in
                      (row.partition(":") for row in headers) if k}
            assert "authorization" not in parsed
            requests.append(json.loads(await reader.readexactly(int(parsed["content-length"]))))
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/x-ndjson\r\n"
                         b"Connection: close\r\n\r\n")
            writer.write((json.dumps(_record("hello", done=False))+"\n").encode())
            await writer.drain()
            started.set()
            peer = asyncio.create_task(reader.read())
            gate = asyncio.create_task(release.wait())
            watched = [peer,gate]
            completed,_ = await asyncio.wait(watched,return_when=asyncio.FIRST_COMPLETED)
            if peer in completed and peer.result() == b"":
                disconnected.set()
        finally:
            for task in watched:
                task.cancel()
            writer.close()
            await writer.wait_closed()
            done.set()

    async with await asyncio.start_server(handle,"127.0.0.1",0) as server:
        assert server.sockets
        port = server.sockets[0].getsockname()[1]
        try:
            yield f"http://127.0.0.1:{port}",requests,started,disconnected
        finally:
            release.set()
            if started.is_set():
                await asyncio.wait_for(done.wait(), 5)


@pytest.mark.integration
@pytest.mark.parametrize("stop", ["close", "cancel"])
@pytest.mark.parametrize("phase", ["planning", "finalization"])
def test_real_sdk_native_text_stream_disconnects_before_server_release(stop, phase):
    ollama = pytest.importorskip("ollama")
    async def scenario():
        async with _held_reply() as (base,requests,started,disconnected):
            client = ollama.AsyncClient(host=base, timeout=5, trust_env=False)
            try:
                adapter = Ollama(model="fixture", async_client=client)
                if phase == "planning":
                    stream = adapter.astream_next_action(_MESSAGES, [])
                    first = {"type": "text_chunk", "chunk": "hello"}
                else:
                    stream = adapter.afinalize_stream(_MESSAGES, [])
                    first = "hello"
                assert await asyncio.wait_for(anext(stream), 5) == first
                assert started.is_set()
                if stop == "close":
                    await stream.aclose()
                else:
                    waiting = asyncio.Event()
                    async def read():
                        waiting.set()
                        return await anext(stream)
                    task = asyncio.create_task(read())
                    await asyncio.wait_for(waiting.wait(),5)
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await task
                await asyncio.wait_for(disconnected.wait(),2)
                assert len(requests) == 1 and requests[0]["stream"] is True
                assert not requests[0].get("tools")
            finally:
                close = getattr(client,"close",None)
                if close is not None:
                    await close()

    asyncio.run(scenario())
