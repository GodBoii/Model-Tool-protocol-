"""Offline CLI validation of a single native MTP envelope."""

from io import BytesIO, TextIOWrapper
import json
import socket
import sys

import pytest

from mtp import CURRENT_MTP_VERSION, MessageEnvelope
from mtp.cli.main import main


def test_validate_accepts_the_transport_models_own_json(tmp_path, capsys, monkeypatch):
    def reject_socket(*args, **kwargs):
        pytest.fail("Validation must not open a socket.")

    monkeypatch.setattr(socket, "socket", reject_socket)
    payload = {"prompt": "do-not-echo", "$ref": "https://example.invalid/schema"}
    envelope = MessageEnvelope.create("app.custom", payload, metadata={"path": "/no/such/file"})
    doc = tmp_path / "wire.json"
    doc.write_text(envelope.to_json(), encoding="utf-8")
    assert main(["validate", str(doc)]) == 0
    output = capsys.readouterr()
    assert output.out == f"Valid MTP envelope ({CURRENT_MTP_VERSION}).\n"
    assert not output.err


@pytest.mark.parametrize("file_flag", [[], ["-"]])
def test_validate_reads_one_document_from_stdin(monkeypatch, capsys, file_flag):
    stdin = TextIOWrapper(BytesIO(b'{\n  "kind": "ping"\n}\n'), encoding="utf-8")
    monkeypatch.setattr(sys, "stdin", stdin)
    assert main(["validate", *file_flag]) == 0
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(("document", "hint"), [
    (b'{"kind":"do-not-echo"', "line 1, column"),
    (b'\xff', "UTF-8"),
    (b'[{"kind":"ping"}]', "JSON object"),
    (b'{"jsonrpc":"2.0","method":"ping"}', "'kind'"),
    (b'{"kind":null}', "'kind'"),
    (b'{"kind":"   "}', "'kind'"),
    (b'{"kind":"ping","mtp_version":"do-not-echo"}', "'mtp_version'"),
    (b'{"kind":"ping","mtp_version":null}', "'mtp_version'"),
    (b'{"kind":"ping","payload":[["do-not-echo",1]]}', "'payload'"),
    (b'{"kind":"ping","metadata":false}', "'metadata'"),
    (b'{"kind":"ping","payload":{"do-not-echo":0,"do-not-echo":1}}', "duplicate keys"),
    (b'{"kind":"ping","payload":{"n":NaN}}', "finite"),
    (b'{"kind":"ping","payload":{"n":1e999}}', "finite"),
    (b'{"kind":"ping","payload":{"nested":' + (b'[' * 2500) + (b']' * 2500) + b'}}', "nesting"),
    (b'{"kind":"ping"} {"kind":"another"}', "line 1, column"),
])
def test_invalid_envelope_gives_bounded_diagnostic(monkeypatch, capsys, document, hint):
    monkeypatch.setattr(sys, "stdin", TextIOWrapper(BytesIO(document), encoding="utf-8"))
    assert main(["validate", "-"]) == 1
    output = capsys.readouterr()
    assert not output.out
    assert hint in output.err
    assert "do-not-echo" not in output.err
    assert len(output.err) < 160


def test_rejects_oversized_input_without_reading_rest(monkeypatch, capsys):
    raw = json.dumps({"kind": "ping", "payload": {"text": "x" * 2_000_000}}).encode()
    stream = BytesIO(raw)
    monkeypatch.setattr(sys, "stdin", TextIOWrapper(stream, encoding="utf-8"))
    assert main(["validate"]) == 1
    assert stream.tell() == 1024 * 1024 + 1
    output = capsys.readouterr()
    assert not output.out and "1 MiB" in output.err


def test_reports_unreadable_file_separately(tmp_path, capsys):
    assert main(["validate", str(tmp_path / "missing")]) == 2
    output = capsys.readouterr()
    assert not output.out
    assert output.err == "Could not read the envelope file.\n"
