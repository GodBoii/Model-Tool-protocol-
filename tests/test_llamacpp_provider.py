"""Loopback-only llama-server model and completion contracts."""

from __future__ import annotations

import asyncio
import json
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from mtp.cli.main import main
from mtp.protocol import ToolSpec
from mtp.providers import LlamaCpp


def test_llamacpp_passive_default_and_literal_loopback(capsys, tmp_path, monkeypatch):
    import mtp.cli.llamacpp_catalog as catalog

    def unexpected(*args, **kwargs):
        pytest.fail("offline CLI should not query a server")

    monkeypatch.setattr(catalog, "_request_json", unexpected)
    assert main(["providers", "show", "llama-server", "--json"]) == 0
    provider = json.loads(capsys.readouterr().out)
    assert provider["install_extra"] == "llamacpp" and provider["tui_backend"] is None
    args = ["providers", "models", "llamacpp", "--json", "--session-db", str(tmp_path)]
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["models"] == []
    assert LlamaCpp(model="alias", client=object()).base_url == "http://127.0.0.1:9931/v1"
    assert LlamaCpp(model="alias", base_url="http://[::1]:8080/v1", client=object()).base_url == "http://[::1]:8080/v1"
    for url in ("http://localhost:9931/v1", "https://example.com/v1", "http://127.0.0.1:9931/v1?reload=1"):
        with pytest.raises(ValueError):
            LlamaCpp(model="alias", base_url=url, client=object())
    with pytest.raises(ValueError):
        LlamaCpp(model="", client=object())
    assert main(args + ["--base-url", "http://127.0.0.1:8080/v1"]) == 1
    monkeypatch.delenv("MTP_LLAMA_CPP_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated-cloud-key")
    seen = []

    def fixture_request(url, headers, timeout, *, direct=False):
        seen.append((url, headers, direct))
        return {"data": []}

    monkeypatch.setattr(catalog, "_request_json", fixture_request)
    assert main(args + ["--refresh"]) == 0
    assert seen == [("http://127.0.0.1:9931/v1/models", {"Accept": "application/json"}, True)]


@contextmanager
def llama_fixture(callback):
    calls = []

    class Server(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self._handle()

        def do_POST(self):
            self._handle()

        def _handle(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            calls.append((self.command, self.path, dict(self.headers), json.loads(body) if body else None))
            status, headers, response = callback(self.command, self.path, body)
            self.send_response(status)
            self.send_header("Content-Length", str(len(response)))
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(response)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1", calls
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def _json(payload):
    return 200, {"Content-Type": "application/json"}, json.dumps(payload).encode()


@pytest.mark.integration
def test_llamacpp_router_and_legacy_metadata_never_show_raw_fields(capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-cloud-key")
    monkeypatch.setenv("MTP_LLAMA_CPP_API_KEY", "synthetic-local-key")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    payload = {"object": "list", "data": [
        {"id": "router-alias", "status": {
            "value": "unloaded", "args": ["--api-key", "hidden-argv"], "preset": "hidden-preset",
        }, "architecture": {"input_modalities": ["text", "image", "hidden-modality"], "output_modalities": []},
         "path": "/tmp/hidden-path"},
        {"id": "legacy alias", "status": {"value": "hidden-unknown-status"}, "meta": {"hidden": "hidden-meta"}},
        {"id": "malformed architecture", "architecture": {"input_modalities": None, "output_modalities": [3]}},
    ]}
    with llama_fixture(lambda *args: _json(payload)) as (root, calls):
        args = ["providers", "models", "llamacpp", "--refresh", "--base-url", root, "--json", "--capabilities"]
        assert main(args) == 0
    result = capsys.readouterr()
    assert "hidden-" not in result.out and "synthetic-" not in result.out and not result.err
    output = json.loads(result.out)
    assert output["models"] == ["router-alias", "legacy alias", "malformed architecture"]
    by_id = {row["id"]: row for row in output["capabilities"]}
    assert by_id["router-alias"] == {
        "id": "router-alias", "chat_completions": "unknown", "function_calling": "unknown",
        "status": "unloaded", "input_modalities": ["text", "image"], "output_modalities": [],
    }
    assert all(by_id["legacy alias"][field] is None for field in ("status", "input_modalities", "output_modalities"))
    assert by_id["malformed architecture"]["output_modalities"] is None
    assert len(calls) == 1
    method, path, headers, body = calls[0]
    assert (method, path, body) == ("GET", "/v1/models", None)
    assert headers["Authorization"] == "Bearer synthetic-local-key"
    assert not list(tmp_path.iterdir())


@pytest.mark.integration
@pytest.mark.parametrize("redirect", [True, False])
def test_llamacpp_metadata_errors_never_follow_redirect_or_leak_body(capsys, monkeypatch, redirect):
    monkeypatch.setenv("MTP_LLAMA_CPP_API_KEY", "sample-local-key")
    def respond(*args):
        return (302 if redirect else 200), {"Location": "/unrequested"}, b"hidden-raw-body"
    with llama_fixture(respond) as (root, calls):
        assert main(["providers", "models", "llamacpp", "--refresh", "--base-url", root, "--json"]) == 1
    result = capsys.readouterr()
    assert not result.out and "hidden-raw-body" not in result.err and "sample-local-key" not in result.err
    assert [(call[0], call[1]) for call in calls] == [("GET", "/v1/models")]


@pytest.mark.integration
@pytest.mark.parametrize("key", [None, "explicit-synthetic-key"])
def test_llamacpp_sdk_transport_and_auth_boundaries(monkeypatch, key):
    pytest.importorskip("openai")
    monkeypatch.setenv("OPENAI_API_KEY", "not-for-llama")
    monkeypatch.setenv("OPENAI_ORG_ID", "not-for-llama")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "not-for-llama")
    monkeypatch.setenv("MTP_LLAMA_CPP_API_KEY", "cli-only-env")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    content = {"id": "call", "object": "chat.completion", "created": 0, "model": "route-alias",
               "choices": [{"index": 0, "message": {"role": "assistant", "content": "fixture"}, "finish_reason": "stop"}]}
    with llama_fixture(lambda *args: _json(content)) as (root, calls):
        provider = LlamaCpp(model="route-alias", base_url=root, api_key=key, native_async=True)
        try:
            messages = [{"role": "user", "content": "say fixture"}]
            tools = [ToolSpec("echo", "Synthetic test contract")]
            provider.next_action(messages, tools)
            asyncio.run(provider.anext_action(messages, tools))
        finally:
            asyncio.run(provider.aclose())
    assert len(calls) == 2
    for method, path, raw_headers, body in calls:
        headers = {key.lower(): value for key, value in raw_headers.items()}
        assert (method, path, body["model"]) == ("POST", "/v1/chat/completions", "route-alias")
        assert body["tools"][0]["function"]["name"] == "echo"
        assert headers.get("authorization") == (f"Bearer {key}" if key else None)
        assert "openai-organization" not in headers and "openai-project" not in headers
