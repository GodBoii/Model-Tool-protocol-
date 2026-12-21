"""The TUI defers Ollama thinking to the model unless an SDK caller opts in."""

import asyncio
import json
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from mtp.cli.tui_provider_factory import ProviderSelection, build_tui_provider
from mtp.providers import Ollama

_PROMPT = "Is the local demo ready?"
_REPLY = "The local demo is ready."
_THINKING = "Read the demo status."


def test_ollama_tui_omits_think_without_optional_sdk(monkeypatch):
    requests = []

    class Client:
        def __init__(self, **kwargs):
            pass

        def chat(self, **kwargs):
            requests.append(kwargs)
            return {"message": {"content": _REPLY}}

    monkeypatch.setitem(sys.modules, "ollama", SimpleNamespace(Client=Client))
    provider = build_tui_provider(ProviderSelection("ollama", "plain-model", None, "http://127.0.0.1:11434"))
    action = provider.next_action([{"role": "user", "content": _PROMPT}], [])
    assert action.response_text == _REPLY
    assert len(requests) == 1 and "think" not in requests[0]


@pytest.mark.parametrize("think", [True, False])
def test_explicit_sdk_overrides_still_reach_adapter_client(think):
    requests = []

    class Client:
        def chat(self, **kwargs):
            requests.append(kwargs)
            return {"message": {"content": _REPLY}}

    adapter = Ollama(model="explicit-model", client=Client(), think=think)
    result = adapter.next_action([{"role": "user", "content": _PROMPT}], [])
    assert result.response_text == _REPLY
    assert len(requests) == 1 and requests[0]["think"] is think


@contextmanager
def _ollama_fixture(can_think):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, payload, self.headers.get("Authorization")))
            # Native ChatHandler rejects think:true when the model lacks
            # thinking capability (verified in Ollama v0.40.25).
            if not can_think and payload.get("think") is True:
                body = {"error": '"plain-model" does not support thinking'}
                status = 400
            else:
                message = {"role": "assistant", "content": _REPLY}
                if can_think and payload.get("think") is not False:
                    message["thinking"] = _THINKING
                body = {"model": payload["model"], "message": message, "done": True}
                status = 200
            data = (json.dumps(body) + "\n").encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/x-ndjson" if payload["stream"] else "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            worker.join()


@pytest.mark.integration
@pytest.mark.parametrize("can_think", [False, True], ids=["plain-model", "reasoning-model"])
def test_local_ollama_chat_uses_server_defaults_and_displays_reasoning(
    tmp_path, monkeypatch, can_think,
):
    sdk = pytest.importorskip("ollama")
    if can_think and "thinking" not in getattr(getattr(sdk, "Message", None), "model_fields", {}):
        pytest.skip("This Ollama SDK does not expose the model's reasoning field")

    from mtp.cli.tui_app import MTPApp
    from mtp.cli.tui_settings import provider_settings_path, save_provider_settings
    from mtp.cli.tui_widgets.input_area import InputArea
    from test_tui_app_lifecycle import _make_state
    from tui_test_helpers import wait_until

    state = _make_state(tmp_path)
    state.backend = "ollama"
    name = "reasoning-model" if can_think else "plain-model"
    monkeypatch.delenv("OLLAMA_API_KEY", raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")

    async def chat():
        app = MTPApp(state=state)
        async with app.run_test(size=(120, 40)) as pilot:
            await wait_until(pilot, lambda: isinstance(app.focused, InputArea))
            app.query_one("#chat-input", InputArea).load_text(_PROMPT)
            await pilot.press("enter")
            await wait_until(pilot, lambda: len(state.transcript) == 1, timeout=8)

    with _ollama_fixture(can_think) as (endpoint, calls):
        save_provider_settings(provider_settings_path(state.session_store.file_path), {
            "providers": {"ollama": {"deployment_type": "local", "base_url": endpoint, "model": name}},
        })
        asyncio.run(chat())

    turn = state.transcript[0]
    assert turn.status == "completed", turn.error
    assert turn.response == _REPLY
    thinking_blocks = [block["text"] for block in turn.assistant_blocks if block["type"] == "thinking"]
    assert thinking_blocks == ([_THINKING] if can_think else [])
    assert len(calls) == 1
    path, request, auth = calls[0]
    assert path == "/api/chat" and auth is None
    assert request["model"] == name and "think" not in request
