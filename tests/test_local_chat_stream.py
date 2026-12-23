"""The text-only stream can display early, but only a validated stop is success."""

from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event, Thread
from types import SimpleNamespace

import pytest

from mtp.cli.main import main
from mtp.providers import LlamaCpp


def choice(text=None, finish=None, **extra):
    return {"choices": [{"index": 0, "delta": {"content": text, **extra}, "finish_reason": finish}]}


class ChunkStream:
    def __init__(self, chunks):
        self.chunks = chunks
        self.closed = False

    def __iter__(self):
        return iter(self.chunks)

    def close(self):
        self.closed = True


def client_for(stream):
    def create(**request):
        assert request["stream"] is True
        assert request["messages"] == [{"role": "user", "content": "fixture"}]
        assert not {"tools", "functions", "tool_choice"} & request.keys()
        return stream

    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))


@pytest.mark.parametrize("tail", [
    [], [choice(finish="length")], [choice(finish="content_filter")], [choice(finish="tool_calls")],
    [choice("private", tool_calls=[{"id": "sensitive"}])],
    [choice("private", function_call={"name": "sensitive"})],
    [choice("private", audio={"data": "sensitive"})], [choice(refusal="sensitive")],
    [choice("private", role="user")], [choice(["not a text delta"])],
    [choice(finish="stop"), choice("after stop")], [choice(finish="stop"), choice(finish="stop")],
    [{"choices": [choice()["choices"][0], choice()["choices"][0]]}],
    [{"choices": [{"index": 1, "delta": {"content": "private"}, "finish_reason": "stop"}]}],
    [{}], [{"choices": []}], [{"choices": [], "usage": {"total_tokens": 10}}],
    [{"choices": [{"index": 0, "delta": "malformed", "finish_reason": "stop"}]}],
])
def test_malformed_stream_keeps_only_prior_delta_and_closes(tail):
    stream = ChunkStream([choice("already emitted", role="assistant"), *tail])
    accepted = []
    with closing(LlamaCpp(model="fixture", client=client_for(stream))) as provider:
        with pytest.raises(ValueError):
            provider.stream_text("fixture", on_text=accepted.append)
    assert accepted == ["already emitted"]
    assert stream.closed


def test_empty_stream_and_interrupted_consumer_close():
    stream = ChunkStream([choice(role="assistant"), choice(" "), choice(finish="stop")])
    with pytest.raises(ValueError):
        LlamaCpp(model="fixture", client=client_for(stream)).stream_text("fixture", on_text=lambda _: None)
    assert stream.closed

    def interrupt(_):
        raise KeyboardInterrupt

    stream = ChunkStream([choice("first"), choice("unused", finish="stop")])
    with pytest.raises(KeyboardInterrupt):
        LlamaCpp(model="fixture", client=client_for(stream)).stream_text("fixture", on_text=interrupt)
    assert stream.closed


def test_complete_json_is_one_record_and_preserves_literal_characters(monkeypatch, capsys):
    monkeypatch.setattr(LlamaCpp, "_build_sdk_client", lambda *a, **kw: SimpleNamespace(close=lambda: None))
    value = "नमस्कार\n\t\x1b]2;title\x07\u202e"
    monkeypatch.setattr(LlamaCpp, "complete_text", lambda self, prompt: value)
    assert main(["local-chat", "--model", "fixture", "--prompt", "x", "--format", "json"]) == 0
    captured = capsys.readouterr()
    assert captured.err == "" and len(captured.out.splitlines()) == 1
    assert "\x1b" not in captured.out and "\u202e" not in captured.out
    assert json.loads(captured.out) == {"text": value}


def test_incompatible_format_does_not_read_stdin_or_open_client(capsys, monkeypatch):
    monkeypatch.setattr(LlamaCpp, "_build_sdk_client", lambda *a, **kw: pytest.fail("opened client"))
    assert main(["local-chat", "--model", "fixture", "--stdin", "--stream", "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert not captured.out and "--stream" in captured.err


def test_incomplete_jsonl_has_no_done_or_timing_record(monkeypatch, capsys):
    monkeypatch.setenv("MTP_LLAMA_CPP_API_KEY", "synthetic-test-key")
    stream = ChunkStream([choice("prefix", role="assistant"), choice("hidden", finish="length")])
    monkeypatch.setattr(LlamaCpp, "_build_sdk_client", lambda *a, **kw: SimpleNamespace(
        chat=client_for(stream).chat, close=lambda: None))
    assert main(["local-chat", "--model", "fixture", "--prompt", "fixture", "--format", "jsonl", "--timings"]) == 1
    out = capsys.readouterr()
    assert json.loads(out.out) == {"type": "text", "text": "prefix"}
    assert "partial" in out.err and "hidden" not in out.err and "client_elapsed_ms" not in out.err
    assert stream.closed


@pytest.mark.parametrize("options", [["--stream"], ["--format", "jsonl"]])
def test_real_sdk_writes_to_pipe_before_server_can_finish(options, tmp_path):
    pytest.importorskip("openai")
    release = Event()
    calls = []
    text = "first\u202e\x1b世界"

    class Server(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, self.headers.get("Authorization"), body))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()

            def chunk(obj):
                data = {"id": "fixture", "object": "chat.completion.chunk", "model": "fixture",
                        "created": 0, **obj}
                self.wfile.write(b"data: " + json.dumps(data).encode() + b"\n\n")
                self.wfile.flush()

            chunk(choice(role="assistant"))
            chunk(choice(reasoning_content="not part of the visible text"))
            chunk(choice(text))
            if not release.wait(15):
                return
            chunk({**choice("\nlast", finish="stop"),
                   "timings": {"predicted_n": 2, "private": "ignored"}})
            chunk({"choices": [], "usage": {"total_tokens": 12}})
            self.wfile.write(b"data: [DONE]\n\n")

    with ThreadingHTTPServer(("127.0.0.1", 0), Server) as srv:
        thread = Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"),
                   HOME=str(tmp_path), USERPROFILE=str(tmp_path), PYTHONIOENCODING="utf-8",
                   OPENAI_API_KEY="wrong-key", OPENAI_ORG_ID="wrong-org", OPENAI_PROJECT_ID="wrong-project")
        env.pop("MTP_LLAMA_CPP_API_KEY", None)
        env.pop("OPENAI_LOG", None)
        cmd = [sys.executable, "-c", "from mtp.cli.main import main; raise SystemExit(main())",
               "local-chat", "--model", "fixture", "--base-url", f"http://127.0.0.1:{srv.server_port}/v1",
               "--prompt", "just a fixture", "--timings", *options]
        read_first = []
        try:
            with subprocess.Popen(cmd, env=env, cwd=tmp_path, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, bufsize=0) as proc:
                try:
                    reader = Thread(target=lambda: read_first.append(proc.stdout.read(1)), daemon=True)
                    reader.start()
                    reader.join(12)
                    # The last delta is still behind the gate. No process exit or newline needed.
                    assert read_first == ([b"f"] if options == ["--stream"] else [b"{"])
                    release.set()
                    rest, err = proc.communicate(timeout=12)
                    assert proc.returncode == 0, err
                finally:
                    release.set()
                    if proc.poll() is None:
                        proc.kill()
        finally:
            release.set()
            srv.shutdown()
            thread.join()
    output = (read_first[0] + rest).decode().replace("\r\n", "\n")
    if options == ["--stream"]:
        assert output == "first\\u202e\\x1b世界\nlast\n"
    else:
        assert [json.loads(s) for s in output.splitlines()] == [
            {"type": "text", "text": text}, {"type": "text", "text": "\nlast"}, {"type": "done"}]
        assert "\x1b" not in output and "\u202e" not in output
    report = json.loads(err)
    assert report["server"] == {"decode_tokens": 2}
    assert 0 <= report["client_first_text_ms"] <= report["client_elapsed_ms"]
    assert len(calls) == 1
    path, auth, body = calls[0]
    assert path == "/v1/chat/completions" and auth is None
    assert body["stream"] is True and body["messages"] == [{"role": "user", "content": "just a fixture"}]
    assert not {"tools", "functions", "tool_choice"} & body.keys()
