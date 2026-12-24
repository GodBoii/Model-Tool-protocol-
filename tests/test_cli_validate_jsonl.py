"""Validate a captured native stdio stream without running a handler."""

from io import BytesIO, TextIOWrapper
import sys

import pytest

from mtp import CURRENT_MTP_VERSION, MessageEnvelope
from mtp.cli.main import main


def _stdin(monkeypatch, raw):
    stream = BytesIO(raw)
    monkeypatch.setattr(sys, "stdin", TextIOWrapper(stream, encoding="utf-8"))
    return stream


def test_stdin_validates_model_output_with_crlf_and_unterminated_last_line(monkeypatch, capsys):
    sample = MessageEnvelope.create("custom", {"text": "rain\n雪"}).to_json().encode()
    _stdin(monkeypatch, b"\r\n" + sample + b"\r\n \t\n" + sample)
    assert main(["validate", "--jsonl", "-"]) == 0
    result = capsys.readouterr()
    assert result.out == f"Valid MTP envelopes: 2 ({CURRENT_MTP_VERSION}).\n"
    assert result.err == ""


def test_more_than_one_mib_total_is_valid_and_file_is_unchanged(tmp_path, capsys):
    raw = (b'{"kind":"event","payload":{"blob":"' + b"x" * 600_000 + b'"}}\n') * 2
    path = tmp_path / "capture.jsonl"
    path.write_bytes(raw)
    assert main(["validate", str(path), "--jsonl"]) == 0
    assert capsys.readouterr().out.startswith("Valid MTP envelopes: 2 ")
    assert path.read_bytes() == raw


@pytest.mark.parametrize("record", [
    b'{"kind":"x","payload":{"secret":1,"secret":2}}', b'{"kind":"x","metadata":NaN}',
    b'{"kind":"x","metadata":null}', b'[{"kind":"secret"}]', b"\xff", b"\x0b",
    b'{"kind":"x","payload":{"v":' + b"[" * 130 + b"]" * 130 + b"}}",
])
def test_rejects_first_invalid_physical_line_without_echo_or_partial_success(monkeypatch, capsys, record):
    prefix = b'\n{"kind":"secret"}\n' + record + b"\n"
    stream = _stdin(monkeypatch, prefix + b'{"kind":"tail"}\n')
    assert main(["validate", "--jsonl"]) == 1
    result = capsys.readouterr()
    assert result.out == "" and "line 3:" in result.err and "secret" not in result.err
    assert stream.tell() == len(prefix)


@pytest.mark.parametrize("suffix", [b"\n", b"\r\n", b""])
def test_one_mib_per_record_excludes_single_line_terminator(monkeypatch, capsys, suffix):
    head = b'{"kind":"x"}'
    _stdin(monkeypatch, head + b" " * (1024 * 1024 - len(head)) + suffix)
    assert main(["validate", "--jsonl"]) == 0
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("tail", [b"\r\n", b"\n", b""])
def test_excess_record_is_rejected_even_if_blank(monkeypatch, capsys, tail):
    start = b'{"kind":"x"}\n'
    stream = _stdin(monkeypatch, start + b" " * (1024 * 1024 + 1) + tail)
    assert main(["validate", "--jsonl"]) == 1
    result = capsys.readouterr()
    assert result.out == ""
    assert "line 2:" in result.err and "1 MiB" in result.err
    assert stream.tell() <= len(start) + 1024 * 1024 + 2


@pytest.mark.parametrize("data", [b"", b" \t\n\r\n"])
def test_empty_capture_has_no_success_summary(monkeypatch, capsys, data):
    _stdin(monkeypatch, data)
    assert main(["validate", "--jsonl"]) == 1
    result = capsys.readouterr()
    assert result.out == "" and "no envelopes" in result.err


def test_read_failure_after_one_record_is_io_error(monkeypatch, capsys):
    class BrokenPipeSource(BytesIO):
        def readline(self, size):
            if self.tell():
                raise OSError("secret reader detail")
            return super().readline(size)

    source = BrokenPipeSource(b'{"kind":"first"}\n')
    monkeypatch.setattr(sys, "stdin", TextIOWrapper(source, encoding="utf-8"))
    assert main(["validate", "--jsonl"]) == 2
    result = capsys.readouterr()
    assert result.out == "" and result.err == "Could not read stdin.\n"
    assert not source.closed


def test_default_remains_one_document(monkeypatch, capsys):
    _stdin(monkeypatch, b'{"kind":"x"}\n{"kind":"y"}\n')
    assert main(["validate"]) == 1
    assert "Invalid JSON" in capsys.readouterr().err
