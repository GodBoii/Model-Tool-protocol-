"""Offline and loopback coverage for the non-interactive model catalog."""

import json
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from mtp.cli.main import main
from mtp.cli.tui_local_providers import discover_models
from mtp.cli.tui_model_catalog import cache_model_catalog, discover_provider_models


@contextmanager
def catalog_server(payload):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls.append((self.path, self.headers.get("Authorization")))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", calls
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize(("provider", "suffix", "path", "payload"), [
    ("ollama", "", "/api/tags", {"models": [{"name": "local:tiny", "size": 2048,
        "modified_at": "2026-10-04T09:20:00Z", "details": {"family": "local"}}]}),
    ("lmstudio", "/v1", "/v1/models", {"data": [{"id": "local:tiny"}]}),
])
@pytest.mark.integration
def test_metadata_without_sdk_or_requests(monkeypatch, provider, suffix, path, payload):
    monkeypatch.setitem(sys.modules, "requests", None)
    monkeypatch.setitem(sys.modules, "openai", None)
    with catalog_server(payload) as (host, calls):
        result = discover_models(provider, host + suffix + "/")
    assert result.success, result.error_message
    assert [m.name for m in result.models] == ["local:tiny"]
    if provider == "ollama":
        assert (result.models[0].family, result.models[0].size, result.models[0].modified) == (
            "local", "2.0KB", "2026-10-04 09:20",
        )
    assert calls == [(path, None)]


@pytest.mark.integration
@pytest.mark.parametrize("payload", [{}, {"models": {}}, {"models": [{"size": 1}]}])
def test_malformed_local_listing_cannot_replace_cache(payload):
    with catalog_server(payload) as (host, _):
        settings = {"providers": {"ollama": {"base_url": host, "discovered_models": ["keep"]}}}
        result = discover_provider_models("ollama", settings)
        assert result.error
        cache_model_catalog(settings, "ollama", result)
        assert settings["providers"]["ollama"]["discovered_models"] == ["keep"]


def test_offline_cli_honors_authoritative_empty_cache_and_alias(tmp_path, capsys, monkeypatch):
    from mtp.cli import tui_model_catalog as catalog

    monkeypatch.setattr(catalog, "discover_provider_models", lambda *a, **kw: pytest.fail("network"))
    path = tmp_path / "tui_provider_settings.json"
    settings = {"providers": {"claude": {"models": [], "discovered_models": [],
        "catalog_fetched_at": "stamp", "api_key": "fixture-secret"}}}
    path.write_text(json.dumps(settings))
    assert main(["providers", "models", "Anthropic", "--json", "--session-db", str(tmp_path)]) == 0
    output = capsys.readouterr()
    assert json.loads(output.out) == {"provider": "anthropic", "source": "cached",
        "fetched_at": "stamp", "models": []}
    assert "fixture-secret" not in output.out + output.err and not output.err
    assert json.loads(path.read_text()) == settings


@pytest.mark.integration
def test_cli_refresh_is_metadata_only_and_does_not_overwrite_settings(tmp_path, capsys):
    path = tmp_path / "tui_provider_settings.json"
    with catalog_server({"models": [{"name": "server:v2"}]}) as (host, calls):
        settings = {"providers": {"ollama": {"base_url": host, "models": ["manual"],
            "discovered_models": ["stale"], "catalog_fetched_at": "yesterday"}}}
        path.write_text(json.dumps(settings))
        assert main(["providers", "models", "ollama", "--refresh", "--json", "--session-db", str(tmp_path)]) == 0
        assert calls == [("/api/tags", None)]
    result = json.loads(capsys.readouterr().out)
    assert result["models"] == ["server:v2"] and result["fetched_at"]
    assert result["source"] == "ollama model API"
    assert json.loads(path.read_text()) == settings


def test_cli_error_and_offline_default(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    flags = ["--session-db", str(tmp_path)]
    assert main(["providers", "models", "groq", *flags]) == 0
    assert capsys.readouterr().out.strip()
    for name, extra in [("anthropic", ["--refresh"]), ("missing", []), ("mock", [])]:
        assert main(["providers", "models", name, "--json", *extra, *flags]) == 1
        output = capsys.readouterr()
        assert output.err and not output.out
    assert list(tmp_path.iterdir()) == []


def test_invalid_settings_not_repaired_or_exposed_by_cli(tmp_path, capsys):
    path = tmp_path / "tui_provider_settings.json"
    path.write_bytes(b'{"private-token":')
    assert main(["providers", "models", "groq", "--session-db", str(tmp_path)]) == 1
    output = capsys.readouterr()
    assert not output.out and "private-token" not in output.err and output.err
    assert list(tmp_path.iterdir()) == [path]
    assert path.read_bytes() == b'{"private-token":'


def test_unintegrated_model_catalog_does_not_imply_upstream_unavailability(monkeypatch):
    from mtp.cli import tui_model_catalog as catalog

    def unexpected(*args, **kwargs):
        pytest.fail("an unintegrated model catalog must not make a request")

    monkeypatch.setattr(catalog, "_request_json", unexpected)
    result = catalog.discover_provider_models("vertex", {"providers": {}})
    assert result.error and "MTPX does not integrate model discovery" in result.error


def test_nvidia_hosted_catalog_is_public_metadata_and_does_not_send_credentials(monkeypatch, capsys, tmp_path):
    from mtp.cli import tui_model_catalog as catalog

    calls = []

    def get(url, headers, timeout):
        calls.append((url, headers))
        return {"object": "list", "data": [
            {"id": "hosted/chat-default", "object": "model"},
            {"id": "hosted/non-chat", "object": "model", "supported_endpoints": ["/v1/systemone"]},
            {"id": "hosted/chat-explicit", "object": "model", "supported_endpoints": ["/v1/chat/completions"]},
        ]}

    def unexpected(*args, **kwargs):
        pytest.fail("the public NVIDIA model catalog must not consult stored or environment credentials")

    monkeypatch.setattr(catalog, "_request_json", get)
    monkeypatch.setattr(catalog, "provider_api_key", unexpected)
    # A public refresh must not require opening unrelated private settings.
    monkeypatch.setattr("mtp.cli.tui_settings.read_provider_settings", unexpected)
    args = ["providers", "models", "nvidia_nim", "--refresh", "--json", "--session-db", str(tmp_path)]
    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["models"] == ["hosted/chat-default", "hosted/chat-explicit"]
    assert not list(tmp_path.iterdir())
    assert calls == [("https://integrate.api.nvidia.com/v1/models", {
        "Accept": "application/json", "User-Agent": "MTP-model-catalog",
    })]


def test_nvidia_cli_capabilities_are_opt_in_and_use_one_metadata_request(tmp_path, capsys, monkeypatch):
    from mtp.cli import tui_model_catalog as catalog

    rows = [
        {"id": "z-absent"},
        {"id": "b-tools", "supports_tools": True, "supported_endpoints": ["/v1/chat/completions"]},
        {"id": "c-no-tools", "supports_tools": False, "supported_endpoints": []},
        {"id": "d-typed-wrong", "supports_tools": 1, "supported_endpoints": [None]},
        {"id": "a-non-chat", "supported_endpoints": ["/v1/systemone"]},
        {"id": "e-conflict", "supports_tools": True},
        {"id": "e-conflict", "supports_tools": False},
    ]
    calls = []

    def get(url, headers, timeout):
        calls.append((url, headers))
        return {"object": "list", "data": rows}

    monkeypatch.setattr(catalog, "_request_json", get)
    args = ["providers", "models", "nvidia_nim", "--session-db", str(tmp_path), "--refresh", "--json"]
    assert main(args + ["--capabilities"]) == 0
    enriched = json.loads(capsys.readouterr().out)
    assert len(calls) == 1
    assert calls[0][0] == "https://integrate.api.nvidia.com/v1/models"
    assert "Authorization" not in calls[0][1]
    assert enriched["models"] == ["z-absent", "b-tools", "c-no-tools", "e-conflict"]
    assert enriched["capabilities"] == [
        {"id": "a-non-chat", "chat_completions": "unsupported", "function_calling": "unknown"},
        {"id": "b-tools", "chat_completions": "supported", "function_calling": "supported"},
        {"id": "c-no-tools", "chat_completions": "unknown", "function_calling": "unsupported"},
        {"id": "e-conflict", "chat_completions": "unknown", "function_calling": "unknown"},
        {"id": "z-absent", "chat_completions": "unknown", "function_calling": "unknown"},
    ]
    assert main(args) == 0
    plain = json.loads(capsys.readouterr().out)
    assert plain["models"] == enriched["models"] and "capabilities" not in plain
    assert not list(tmp_path.iterdir())


def test_cached_and_digitalocean_capabilities_remain_unknown(tmp_path, capsys, monkeypatch):
    from mtp.cli import tui_model_catalog as catalog

    settings = tmp_path / "tui_provider_settings.json"
    settings.write_text(json.dumps({"providers": {
        "digitalocean": {"api_key": "mock", "models": ["configured-manually"]},
        "nvidia_nim": {"models": [], "discovered_models": [], "catalog_fetched_at": "stamp"},
    }}))
    before = settings.read_bytes()
    args = ["--session-db", str(tmp_path), "--json", "--capabilities"]

    def no_network(*args, **kwargs):
        pytest.fail("offline capabilities must not query a catalog")

    monkeypatch.setattr(catalog, "_request_json", no_network)
    assert main(["providers", "models", "nvidia_nim", *args]) == 0
    assert json.loads(capsys.readouterr().out)["capabilities"] == []

    monkeypatch.setattr(catalog, "_request_json", lambda *args: {"object": "list", "data": [
        {"id": "arbitrary", "object": "model", "supports_tools": True}
    ]})
    assert main(["providers", "models", "digitalocean", "--refresh", *args]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["capabilities"] == [
        {"id": "arbitrary", "chat_completions": "unknown", "function_calling": "unknown"}
    ]
    assert settings.read_bytes() == before
