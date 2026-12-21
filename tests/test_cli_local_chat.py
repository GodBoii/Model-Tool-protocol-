"""Independent real-OpenAI-SDK contract for MTPX local text chat."""

from __future__ import annotations

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from types import SimpleNamespace
import io
import json
import sys

import pytest

from mtp.cli.main import main


@contextmanager
def server_fixture(response, *, status=200, release_response=None):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self._respond()

        def do_POST(self):
            self._respond()

        def _respond(self):
            payload_bytes = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            calls.append((self.command, self.path, {k.lower(): v for k, v in self.headers.items()},
                          json.loads(payload_bytes) if payload_bytes else None))
            if release_response is not None and not release_response.wait(5):
                return
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)
            except (BrokenPipeError, ConnectionResetError):
                if release_response is None:
                    raise

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1", calls
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def response_fixture(*, mixed=False):
    message = {"role": "assistant", "content": "visible response"}
    if mixed:
        message["content"] = "hidden partial text"
        message["tool_calls"] = [{
            "id": "call_synthetic", "type": "function",
            "function": {"name": "something_not_registered", "arguments": '{"input":"sentinel"}'},
        }]
    return json.dumps({
        "id": "chatcmpl-fixture", "object": "chat.completion", "model": "server-alias", "created": 0,
        "choices": [{"index": 0, "finish_reason": "tool_calls" if mixed else "stop", "message": message}],
    }).encode()


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("OPENAI_API_KEY", "not-for-local")
    monkeypatch.setenv("OPENAI_ORG_ID", "not-for-local-org")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "not-for-local-project")
    monkeypatch.setenv("LMSTUDIO_API_KEY", "not-for-local-lm-studio")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.invalid")
    monkeypatch.delenv("MTP_LLAMA_CPP_API_KEY", raising=False)


@pytest.mark.parametrize(("stdin", "key"), [(False, None), (True, "dedicated-synthetic-key")])
def test_one_plain_loopback_chat_without_unrelated_auth_or_file_expansion(stdin, key, monkeypatch, capsys, tmp_path):
    pytest.importorskip("openai")
    local_file = tmp_path / "private-synthetic.txt"
    local_file.write_text("file body must not be included")
    literal = "Only this literal text @private-synthetic.txt"
    if key is not None:
        monkeypatch.setenv("MTP_LLAMA_CPP_API_KEY", key)
    if stdin:
        monkeypatch.setattr(sys, "stdin", io.StringIO(literal))
    with server_fixture(response_fixture()) as (url, calls):
        args = ["local-chat", "--model", "server-alias", "--base-url", url]
        args += ["--stdin"] if stdin else ["--prompt", literal]
        assert main(args) == 0
    out = capsys.readouterr()
    assert out.out.strip() == "visible response" and out.err == ""
    assert len(calls) == 1
    method, path, headers, body = calls[0]
    assert (method, path) == ("POST", "/v1/chat/completions")
    assert body["model"] == "server-alias"
    assert body["messages"] == [{"role": "user", "content": literal}]
    assert not {"tools", "tool_choice", "functions", "function_call"} & body.keys()
    assert body.get("stream", False) is False
    assert headers.get("authorization") == (f"Bearer {key}" if key is not None else None)
    assert not {"openai-organization", "openai-project"} & headers.keys()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["private-synthetic.txt"]


@pytest.mark.parametrize(("payload", "status", "private"), [
    (response_fixture(mixed=True), 200, "hidden partial text"),
    (b'{"error":{"message":"raw provider detail must stay hidden"}}', 500, "raw provider detail must stay hidden"),
])
def test_provider_failures_print_no_model_text_or_raw_error(payload, status, private, capsys, monkeypatch, tmp_path):
    pytest.importorskip("openai")
    monkeypatch.setenv("MTP_LLAMA_CPP_API_KEY", "dedicated-secret-sentinel")
    with server_fixture(payload, status=status) as (url, calls):
        assert main(["local-chat", "--model", "server-alias", "--base-url", url, "--prompt", "safe text"]) != 0
    assert [(method, path) for method, path, _, _ in calls] == [("POST", "/v1/chat/completions")]
    output = capsys.readouterr()
    assert not output.out and output.err
    assert private not in output.err
    assert "dedicated-secret-sentinel" not in output.err
    assert "something_not_registered" not in output.err
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("url", ["http://localhost:9931/v1", "https://example.invalid/v1", "http://127.0.0.1:9931/v1?reload=1"])
def test_unsafe_or_nonliteral_endpoint_is_refused_passively(url, capsys, monkeypatch):
    from mtp.providers.llamacpp_provider import LlamaCppToolCallingProvider

    def no_connection(*args, **kwargs):
        pytest.fail("bad endpoint must be refused before an SDK client is created")

    monkeypatch.setattr(LlamaCppToolCallingProvider, "_build_sdk_client", no_connection)
    assert main(["local-chat", "--model", "server-alias", "--base-url", url, "--prompt", "safe text"]) != 0
    output = capsys.readouterr()
    assert not output.out and output.err


def test_help_never_constructs_provider_or_creates_state(capsys, monkeypatch, tmp_path):
    from mtp.providers.llamacpp_provider import LlamaCppToolCallingProvider

    def no_connection(*args, **kwargs):
        pytest.fail("help must not build a chat client")

    monkeypatch.setattr(LlamaCppToolCallingProvider, "_build_sdk_client", no_connection)
    with pytest.raises(SystemExit) as exc:
        main(["local-chat", "--help"])
    assert exc.value.code == 0
    assert "--model" in capsys.readouterr().out
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("kind", ["limit", "tool-marker-alone", "legacy-call", "empty", "mixed-audio", "second-choice"])
def test_only_one_completed_text_message_can_reach_stdout(capsys, kind):
    pytest.importorskip("openai")
    payload = json.loads(response_fixture())
    choice = payload["choices"][0]
    choice["message"]["content"] = "never-print-partial"
    if kind == "limit":
        choice["finish_reason"] = "length"
    elif kind == "tool-marker-alone":
        choice["finish_reason"] = "tool_calls"
    elif kind == "legacy-call":
        choice["message"]["function_call"] = {"name":"sample","arguments":"{}"}
    elif kind == "empty":
        choice["message"]["content"] = " "
    elif kind == "mixed-audio":
        choice["message"]["audio"] = {"id":"fixture","data":"AA==","transcript":"sample","expires_at":1}
    else:
        payload["choices"].append({**choice, "index":1})
    with server_fixture(json.dumps(payload).encode()) as (url, calls):
        assert main(["local-chat", "--base-url", url, "--model", "exact", "--prompt", "test"]) != 0
    out = capsys.readouterr()
    assert not out.out and out.err and "never-print-partial" not in out.err and len(calls) == 1


def test_plain_output_never_passes_terminal_control_sequences(capsys):
    pytest.importorskip("openai")
    payload = json.loads(response_fixture())
    payload["choices"][0]["message"]["content"] = "नमस्कार\n\t世界\x1b]2;bad\x07\r\u202etitle"
    with server_fixture(json.dumps(payload).encode()) as (url, _):
        assert main(["local-chat", "--base-url", url, "--model", "exact", "--prompt", "test"]) == 0
    stdout = capsys.readouterr().out
    assert "नमस्कार\n\t世界" in stdout and "\\x1b" in stdout and "\\u202e" in stdout
    assert not any(c in stdout for c in ("\x1b", "\x07", "\r", "\u202e"))


@pytest.mark.parametrize("text", ["  ", "a" * (65536 + 1), "界" * 21846])
def test_prompt_validation_precedes_any_request(text, monkeypatch, capsys):
    from mtp.providers import LlamaCpp

    monkeypatch.setattr(LlamaCpp, "_build_sdk_client", lambda *a, **kw: pytest.fail("unexpected network client"))
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))
    assert main(["local-chat", "--model", "exact", "--stdin"]) == 1
    assert not capsys.readouterr().out


def test_debug_logging_refused_without_reading_private_stdin(monkeypatch, capsys):
    monkeypatch.setenv("OPENAI_LOG","debug")
    assert main(["local-chat","--model","exact","--stdin"]) == 1
    out=capsys.readouterr()
    assert not out.out and "debug" in out.err


@pytest.mark.parametrize("authority", [
    "127.0.0.1.example.invalid", "name@127.0.0.1", "[::1]extra", "[::1]extra:9931",
    "127.0.0.1:0", "127.0.0.1:09931", "127.0.0.1:65536", "2130706433", "[::ffff:127.0.0.1]",
])
def test_ambiguous_authority_forms_are_not_accepted(authority):
    from mtp.providers.llamacpp_provider import validate_llamacpp_endpoint

    with pytest.raises(ValueError):
        validate_llamacpp_endpoint(f"http://{authority}/v1")


def test_literal_ipv6_is_supported_without_domain_lookup():
    from mtp.providers.llamacpp_provider import validate_llamacpp_endpoint

    assert validate_llamacpp_endpoint("http://[::1]:9931/v1") == "http://[::1]:9931/v1"


@pytest.mark.parametrize(("arg", "expected"), [(None, 60), ("120", 120), ("1", 1), ("600", 600)])
def test_local_chat_timeout_is_forwarded_to_the_sdk(arg, expected, monkeypatch, capsys):
    from mtp.providers.llamacpp_provider import LlamaCppToolCallingProvider

    seen = []
    def build(self, api_key, timeout, *, asynchronous):
        seen.append(timeout)
        return SimpleNamespace(close=lambda: None)

    monkeypatch.setattr(LlamaCppToolCallingProvider, "_build_sdk_client", build)
    monkeypatch.setattr(LlamaCppToolCallingProvider, "complete_text", lambda self, prompt: "fixture")
    args = ["local-chat", "--model", "server-alias", "--prompt", "fixture"]
    if arg is not None:
        args.extend(["--timeout-seconds", arg])
    assert main(args) == 0
    assert seen == [expected]
    assert capsys.readouterr().out == "fixture\n"


@pytest.mark.parametrize("timeout", [0, -1, 601])
def test_bad_timeout_does_not_construct_an_sdk_client(timeout, monkeypatch, capsys):
    from mtp.providers.llamacpp_provider import LlamaCppToolCallingProvider

    def unexpected(*args, **kwargs):
        pytest.fail("invalid timeout must be rejected before SDK construction")

    monkeypatch.setattr(LlamaCppToolCallingProvider, "_build_sdk_client", unexpected)
    assert main(["local-chat", "--model", "server-alias", "--prompt", "fixture",
                 "--timeout-seconds", str(timeout)]) == 1
    output = capsys.readouterr()
    assert not output.out
    assert "1 to 600" in output.err


@pytest.mark.parametrize("timings", [False, True])
def test_real_sdk_timeout_prints_no_raw_data(tmp_path, monkeypatch, capsys, timings):
    pytest.importorskip("openai")
    monkeypatch.setenv("MTP_LLAMA_CPP_API_KEY", "synthetic-key-sentinel")
    release = Event()
    with server_fixture(response_fixture(), release_response=release) as (url, calls):
        try:
            args = ["local-chat", "--model", "server-alias", "--base-url", url,
                    "--prompt", "private-prompt-sentinel", "--timeout-seconds", "1"]
            status = main(args + (["--timings"] if timings else []))
        finally:
            release.set()
    assert status == 1
    assert len(calls) == 1
    output = capsys.readouterr()
    assert not output.out
    assert "timed out" in output.err and "--timeout-seconds" in output.err
    assert "client_elapsed_ms" not in output.err
    assert "synthetic-key-sentinel" not in output.err and "private-prompt-sentinel" not in output.err
    assert not list(tmp_path.iterdir())

@pytest.mark.parametrize("timings", [False, True])
def test_interrupt_closes_client_without_printing_model_text(monkeypatch, capsys, timings):
    from mtp.providers.llamacpp_provider import LlamaCppToolCallingProvider

    closed = Event()
    monkeypatch.setattr(LlamaCppToolCallingProvider, "_build_sdk_client",
                        lambda *args, **kwargs: SimpleNamespace(close=closed.set))

    def interrupt(self, prompt):
        raise KeyboardInterrupt

    monkeypatch.setattr(LlamaCppToolCallingProvider, "complete_text", interrupt)
    monkeypatch.setattr(LlamaCppToolCallingProvider, "complete_text_with_timings", interrupt)
    args = ["local-chat", "--model", "server-alias", "--prompt", "private-prompt-sentinel"]
    assert main(args + (["--timings"] if timings else [])) == 130
    assert closed.is_set()
    output = capsys.readouterr()
    assert not output.out
    assert output.err == "Local chat interrupted.\n"


def test_opt_in_timings_use_only_supported_fields_and_leave_stdout_unchanged(capsys):
    pytest.importorskip("openai")
    payload = json.loads(response_fixture())
    payload["timings"] = {
        "prompt_n": 10, "cache_n": 0, "prompt_ms": 25.1259, "prompt_per_second": 398.2,
        "predicted_n": 12, "predicted_ms": 125.0, "predicted_per_second": 96,
        "model_path": "PRIVATE_SERVER_PATH", "prompt": "PRIVATE_RAW_PROMPT",
    }
    with server_fixture(json.dumps(payload).encode()) as (url, calls):
        args = ["local-chat", "--model", "server-alias", "--base-url", url, "--prompt", "test text"]
        assert main(args) == 0
        default_output = capsys.readouterr()
        assert default_output.out == "visible response\n" and not default_output.err
        assert len(calls) == 1
        assert main(args + ["--timings"]) == 0
    output = capsys.readouterr()
    assert output.out == "visible response\n"
    assert len(output.err.splitlines()) == 1
    summary = json.loads(output.err)
    assert summary.keys() == {"client_elapsed_ms", "server"}
    assert summary["client_elapsed_ms"] >= 0
    assert summary["server"] == {
        "prefill_tokens": 10, "cached_prompt_tokens": 0, "prefill_ms": 25.126,
        "prefill_tokens_per_second": 398.2, "decode_tokens": 12, "decode_ms": 125,
        "decode_tokens_per_second": 96,
    }
    assert "PRIVATE" not in output.err and "visible response" not in output.err
    assert len(calls) == 2 and calls[0][3] == calls[1][3]
    assert "timings" not in calls[0][3]


@pytest.mark.parametrize("timings", [
    None, {"predicted_ms": -1, "prompt_n": True, "predicted_per_second": "test",
           "cache_n": 10**26, "prompt_ms": {"prompt": "private"}},
    "third-party non-dict data",
])
def test_missing_or_malformed_server_timings_do_not_prevent_chat(capsys, timings):
    pytest.importorskip("openai")
    payload = json.loads(response_fixture())
    if timings is not None:
        payload["timings"] = timings
    with server_fixture(json.dumps(payload).encode()) as (url, calls):
        args = ["local-chat", "--model", "server-alias", "--base-url", url, "--prompt", "test text"]
        assert main(args+["--timings"]) == 0
        output = capsys.readouterr()
        assert output.out == "visible response\n"
        assert json.loads(output.err)["server"] is None
        assert main(args) == 0
        output = capsys.readouterr()
        assert output.out == "visible response\n" and not output.err
    assert len(calls) == 2


def test_no_timing_line_on_incomplete_reply_even_if_metadata_exists(capsys):
    pytest.importorskip("openai")
    payload = json.loads(response_fixture())
    payload["timings"] = {"predicted_n": 10}
    payload["choices"][0]["finish_reason"] = "length"
    with server_fixture(json.dumps(payload).encode()) as (url, _):
        assert main(["local-chat", "--model", "server-alias", "--base-url", url,
                     "--prompt", "test text", "--timings"]) == 1
    output = capsys.readouterr()
    assert not output.out
    assert "client_elapsed_ms" not in output.err and "decode_tokens" not in output.err
