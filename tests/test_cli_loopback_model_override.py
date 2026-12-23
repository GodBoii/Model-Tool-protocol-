"""Headless, invocation-scoped catalog listing for already-running local servers."""

import json
import socket
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from mtp.cli.main import main

_LOCAL_PROVIDERS = (
    ("ollama", "", "/api/tags", {"models": [{"name": "tiny:latest"}]}),
    ("lmstudio", "/v1", "/v1/models", {"object": "list", "data": [{"id": "tiny:latest"}]}),
)


@contextmanager
def _catalog_server(payload, *, address="127.0.0.1", status=200, location=None):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls.append((self.command, self.path, self.headers.get("Authorization")))
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            if location is not None:
                self.send_header("Location", location)
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_GET

        def log_message(self, *args):
            pass

    class Server(ThreadingHTTPServer):
        address_family = socket.AF_INET6 if ":" in address else socket.AF_INET

    try:
        server = Server((address, 0), Handler)
    except OSError:
        # Some Windows and CI hosts do not expose IPv6 loopback.
        if ":" not in address:
            raise
        pytest.skip("IPv6 loopback unavailable on this host")
    with server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            authority = f"[{address}]" if ":" in address else address
            yield f"http://{authority}:{server.server_port}", calls
        finally:
            server.shutdown()
            worker.join()


def _args(provider, endpoint, directory, *flags):
    return ["providers", "models", provider, "--base-url", endpoint,
            "--session-db", str(directory), "--json", *flags]


def _forbid_settings_and_credentials(monkeypatch):
    from mtp.cli import tui_model_catalog, tui_settings

    def forbidden(*args, **kwargs):
        pytest.fail("an explicit loopback request must not read saved settings or credentials")

    monkeypatch.setattr(tui_settings, "read_provider_settings", forbidden)
    monkeypatch.setattr(tui_settings, "provider_settings_path", forbidden)
    monkeypatch.setattr(tui_model_catalog, "ensure_provider_entry", forbidden)
    monkeypatch.setattr(tui_model_catalog, "provider_api_key", forbidden)
    for name in ("OLLAMA_API_KEY", "LMSTUDIO_API_KEY", "OPENAI_API_KEY", "MTP_LLAMA_CPP_API_KEY"):
        monkeypatch.setenv(name, "unrelated-fixture-credential")


@pytest.mark.integration
@pytest.mark.parametrize(("provider", "suffix", "path", "payload"), _LOCAL_PROVIDERS)
@pytest.mark.parametrize("address", ["127.0.0.1", "::1"])
def test_explicit_refresh_is_one_direct_unauthenticated_get(
    provider, suffix, path, payload, address, tmp_path, monkeypatch, capsys,
):
    _forbid_settings_and_credentials(monkeypatch)
    settings_dir = tmp_path / "uncreated-settings"
    with _catalog_server({}) as (proxy, proxy_calls):
        # Use fixture proxies, so a regression cannot accidentally make an
        # outbound request even on a workstation configured to use a proxy.
        for name in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            monkeypatch.setenv(name, proxy)
        for name in ("no_proxy", "NO_PROXY"):
            monkeypatch.setenv(name, "")
        with _catalog_server(payload, address=address) as (server, calls):
            assert main(_args(provider, server + suffix + "/", settings_dir, "--refresh")) == 0
        assert calls == [("GET", path, None)]
    assert proxy_calls == []
    out, err = capsys.readouterr()
    assert not err and "unrelated-fixture-credential" not in out
    result = json.loads(out)
    assert result["provider"] == provider and result["source"] == f"{provider} model API"
    assert result["models"] == ["tiny:latest"] and result["fetched_at"]
    assert not settings_dir.exists()


@pytest.mark.parametrize("provider", ["ollama", "lmstudio"])
@pytest.mark.parametrize("endpoint", [
    "http://localhost:11434{path}",
    "https://example.invalid{path}",
    "http://127.0.0.2:11434{path}",
    "http://[::ffff:127.0.0.1]:11434{path}",
    "http://fixture-secret@127.0.0.1{path}",
    "http://127.0.0.1{path}?fixture-secret",
    "http://127.0.0.1{path}#fragment",
    "http://127.0.0.1:0{path}",
    "http://127.0.0.1:70000{path}",
    "http://127.0.0.1/wrong",
    "",
])
def test_rejects_non_literal_or_malformed_endpoint_without_access(
    provider, endpoint, tmp_path, monkeypatch, capsys,
):
    from mtp.cli import tui_local_providers

    _forbid_settings_and_credentials(monkeypatch)

    def forbidden(*a, **kw):
        pytest.fail("an invalid endpoint must not make a request")

    monkeypatch.setattr(tui_local_providers, "_request_json", forbidden)
    path = "/v1" if provider == "lmstudio" else ""
    assert main(_args(provider, endpoint.format(path=path), tmp_path, "--refresh")) == 1
    out, err = capsys.readouterr()
    assert not out and "literal loopback" in err and "fixture-secret" not in err
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(("provider", "flags"), [
    ("ollama", ()),
    ("lmstudio", ()),
    ("groq", ("--refresh",)),
])
def test_override_is_only_for_local_refresh(provider, flags, tmp_path, monkeypatch, capsys):
    from mtp.cli import tui_local_providers

    _forbid_settings_and_credentials(monkeypatch)
    monkeypatch.setattr(tui_local_providers, "_request_json", lambda *a, **kw: pytest.fail("unexpected request"))
    assert main(_args(provider, "http://127.0.0.1:1234/v1", tmp_path, *flags)) == 1
    out, err = capsys.readouterr()
    assert not out and "only for" in err and "refresh" in err
    assert not list(tmp_path.iterdir())


@pytest.mark.integration
@pytest.mark.parametrize(("provider", "suffix", "path", "payload"), _LOCAL_PROVIDERS)
def test_override_does_not_follow_redirect_or_read_existing_settings(
    provider, suffix, path, payload, tmp_path, monkeypatch, capsys,
):
    _forbid_settings_and_credentials(monkeypatch)
    settings = tmp_path / "tui_provider_settings.json"
    saved = b'{"provider": "unchanged fixture"}'
    settings.write_bytes(saved)
    with _catalog_server(payload) as (other, downstream):
        with _catalog_server({}, status=302, location=other + path) as (server, calls):
            assert main(_args(provider, server + suffix, tmp_path, "--refresh")) == 1
        assert calls == [("GET", path, None)] and not downstream
    out, err = capsys.readouterr()
    assert not out and "HTTP 302" in err and server not in err and other not in err
    assert settings.read_bytes() == saved and list(tmp_path.iterdir()) == [settings]


@pytest.mark.integration
@pytest.mark.parametrize(("provider", "suffix", "path", "_payload"), _LOCAL_PROVIDERS)
def test_malformed_loopback_catalog_reports_only_sanitized_error(
    provider, suffix, path, _payload, tmp_path, monkeypatch, capsys,
):
    _forbid_settings_and_credentials(monkeypatch)
    with _catalog_server({"fixture-private-response": "fixture-value"}) as (server, calls):
        assert main(_args(provider, server + suffix, tmp_path, "--refresh")) == 1
    out, err = capsys.readouterr()
    assert not out and "Invalid model catalog" in err and "fixture" not in err and server not in err
    assert calls == [("GET", path, None)] and not list(tmp_path.iterdir())


@pytest.mark.integration
@pytest.mark.parametrize("provider", ["ollama", "lmstudio"])
def test_unavailable_loopback_server_fails_without_saved_fallback(provider, tmp_path, monkeypatch, capsys):
    _forbid_settings_and_credentials(monkeypatch)
    with socket.socket() as unlistening:
        unlistening.bind(("127.0.0.1", 0))
        url = "http://127.0.0.1:" + str(unlistening.getsockname()[1])
        suffix = "/v1" if provider == "lmstudio" else ""
        assert main(_args(provider, url + suffix, tmp_path, "--refresh")) == 1
    out, err = capsys.readouterr()
    assert not out and "Could not reach the model server" in err and url not in err
    assert not list(tmp_path.iterdir())


@pytest.mark.integration
@pytest.mark.parametrize(("provider", "suffix", "path", "payload"), _LOCAL_PROVIDERS)
def test_saved_and_offline_modes_keep_existing_settings_contract(provider, suffix, path, payload, tmp_path, capsys):
    settings = tmp_path / "tui_provider_settings.json"
    args = ["providers", "models", provider, "--session-db", str(tmp_path), "--json"]
    with _catalog_server(payload) as (server, calls):
        assert main(args + ["--refresh"]) == 1
        out, err = capsys.readouterr()
        assert not out and "/apikey" in err and not calls
        original = json.dumps({"providers": {provider: {
            "base_url": server + suffix, "models": ["manual"], "discovered_models": ["cached"],
            "catalog_fetched_at": "previous",
        }}}).encode()
        settings.write_bytes(original)
        assert main(args) == 0
        out, err = capsys.readouterr()
        assert not err and not calls and json.loads(out)["models"] == ["cached", "manual"]
        assert main(args + ["--refresh"]) == 0
        out, err = capsys.readouterr()
        assert not err and json.loads(out)["models"] == ["tiny:latest"]
        assert calls == [("GET", path, None)]
    assert settings.read_bytes() == original
