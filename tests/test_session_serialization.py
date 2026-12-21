from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field

import pytest

import mtp
from mtp import File, Image, JsonSessionStore, SessionRecord, SessionRun


class _Note:
    def __init__(self, text: str):
        self.text = text
        self.lock = threading.Lock()

    def to_dict(self):
        return {"text": self.text}


_STORES = [(JsonSessionStore, "json")]
if hasattr(mtp, "SQLiteSessionStore"):
    _STORES.append((mtp.SQLiteSessionStore, "history.sqlite3"))


@pytest.mark.parametrize(("backend", "filename"), _STORES)
def test_store_accepts_serializer_backed_metadata_and_message_values(tmp_path, backend, filename, monkeypatch):
    seen = []
    serialize = _Note.to_dict

    def observe(note):
        seen.append(note)
        return serialize(note)

    monkeypatch.setattr(_Note, "to_dict", observe)
    note, detail = _Note("session note"), _Note("message detail")
    record = SessionRecord(
        session_id="session",
        user_id="operator",
        metadata={"notes": [note]},
        messages=[{"role": "user", "content": "hello", "detail": detail}],
    )
    store = backend(db_path=tmp_path / filename)

    written = store.upsert_session(record)

    assert store.get_session("session", user_id="operator") == written
    assert written.metadata == {"notes": [{"text": "session note"}]}
    assert written.messages == [{"role": "user", "content": "hello", "detail": {"text": "message detail"}}]
    assert seen == [detail, note]
    assert record.metadata["notes"][0] is note
    assert record.messages[0]["detail"] is detail
    assert note.text == "session note" and detail.text == "message detail"
    assert not note.lock.locked() and not detail.lock.locked()


def test_session_record_serialization_preserves_fields_media_runs_and_independence():
    run = SessionRun(
        run_id="run",
        input="hello",
        final_text="world",
        cancelled=True,
        paused=True,
        total_tool_calls=2,
        created_at="2025-03-11T00:00:00+00:00",
    )
    record = SessionRecord(
        session_id="session",
        user_id="operator",
        metadata={"nested": {"tags": ["keep"]}},
        messages=[{
            "role": "user",
            "content": "hello",
            "images": [Image(content=b"\x89PNG\x00\xff", mime_type="image/png")],
            "files": [File(content="हॅलो", filename="sample.txt")],
        }],
        runs=[run],
        created_at="2025-03-11T00:00:00+00:00",
        updated_at="2025-03-12T00:00:00+00:00",
    )

    payload = record.to_dict()
    assert set(payload) == {"session_id", "user_id", "metadata", "messages", "runs", "created_at", "updated_at"}
    assert payload["runs"] == [{
        "run_id": "run",
        "input": "hello",
        "final_text": "world",
        "cancelled": True,
        "paused": True,
        "total_tool_calls": 2,
        "created_at": "2025-03-11T00:00:00+00:00",
    }]
    restored = SessionRecord.from_dict(json.loads(json.dumps(payload)))
    assert restored.to_dict() == payload
    assert restored.messages[0]["images"][0].get_content_bytes() == b"\x89PNG\x00\xff"
    assert restored.messages[0]["files"][0].get_content_bytes() == "हॅलो".encode()

    payload["metadata"]["nested"]["tags"].append("new")
    payload["messages"][0]["role"] = "assistant"
    payload["runs"][0]["final_text"] = "changed"
    assert record.metadata == {"nested": {"tags": ["keep"]}}
    assert record.messages[0]["role"] == "user"
    assert record.runs[0].final_text == "world"


def test_subclass_fields_and_legacy_run_dict_keep_stdlib_behavior():
    initializations = []

    @dataclass(slots=True)
    class Extra:
        tags: list[str] = field(default_factory=lambda: ["keep"])

    @dataclass(slots=True)
    class ExtendedSession(SessionRecord):
        extra: Extra = field(default_factory=Extra)

        def __post_init__(self):
            initializations.append(self.session_id)

    # Older direct callers can provide a raw run mapping in memory.
    raw_run = {"run_id": "legacy", "input": "hello", "final_text": "world", "details": {"labels": ["keep"]}}
    record = ExtendedSession(session_id="extended", runs=[raw_run])
    payload = record.to_dict()

    assert initializations == ["extended"]
    assert payload["extra"] == {"tags": ["keep"]}
    assert payload["runs"] == [raw_run]
    payload["extra"]["tags"].append("edited")
    payload["runs"][0]["details"]["labels"].append("edited")
    assert record.extra.tags == ["keep"]
    assert raw_run["details"]["labels"] == ["keep"]
