"""Offline contract tests for the opt-in JSON to SQLite session importer."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from mtp import File, Image, SessionRecord, SessionRun
from mtp.cli.main import main


_PRIVATE = "PRIVATE_TEST_VALUE_"


def _records() -> list[dict]:
    return [
        SessionRecord(
            session_id=_PRIVATE + "SESSION_ID",
            user_id=_PRIVATE + "OWNER",
            created_at="2020-04-05T03:04:05+05:30",
            updated_at="2021-06-07T08:09:10-03:30",
            metadata={"private_note": _PRIVATE + "METADATA"},
            messages=[
                {
                    "role": "user",
                    "content": "हॅलो " + _PRIVATE + "MESSAGE",
                    "images": [Image(content=b"\x89PNG\x00\xff", mime_type="image/png")],
                    "files": [File(content=b"%PDF\x00\xff", filename="synthetic.pdf")],
                },
                {"role": "assistant", "content": _PRIVATE + "RESPONSE"},
            ],
            runs=[
                SessionRun(
                    run_id=_PRIVATE + "RUN_ID",
                    input=_PRIVATE + "RUN_INPUT",
                    final_text=_PRIVATE + "RUN_OUTPUT",
                    cancelled=True,
                    paused=True,
                    total_tool_calls=3,
                    created_at="2021-06-07T08:08:00-03:30",
                ),
            ],
        ).to_dict(),
        SessionRecord(
            session_id="regular-session",
            created_at="2019-01-01T00:00:00Z",
            updated_at="2022-12-31T00:00:00Z",
            messages=[{"role": "user", "content": "second"}],
        ).to_dict(),
    ]


def _write_source(tmp_path: Path, records=None) -> Path:
    source = tmp_path / "sessions.json"
    source.write_text(json.dumps(_records() if records is None else records), encoding="utf-8")
    return source


def _invoke(source: Path, target: Path, *, apply: bool) -> int:
    args = [
        "sessions",
        "import-json",
        "--source",
        str(source),
        "--sqlite",
        str(target),
        "--json",
    ]
    if apply:
        args.append("--apply")
    return main(args)


def _unchanged_file(file: Path) -> tuple[bytes, int, int]:
    stat = file.stat()
    return file.read_bytes(), stat.st_ino, stat.st_mtime_ns


def _assert_failure(code, captured) -> None:
    assert code != 0
    assert captured.out == ""
    assert captured.err
    assert _PRIVATE not in captured.err


def test_preview_reports_counts_without_creating_anything(tmp_path, capsys):
    source = _write_source(tmp_path)
    target = tmp_path / "new # archive.sqlite3"
    before = _unchanged_file(source)

    assert _invoke(source, target, apply=False) == 0

    result = capsys.readouterr()
    assert result.err == ""
    assert json.loads(result.out) == {"sessions": 2, "messages": 3, "runs": 1, "mode": "preview"}
    assert not target.exists()
    assert list(tmp_path.iterdir()) == [source]
    assert _unchanged_file(source) == before


def test_apply_preserves_exact_storage_rows_timestamps_media_and_runs(tmp_path, capsys):
    expected = _records()
    source = _write_source(tmp_path, expected)
    target = tmp_path / "new # archive.sqlite3"
    before = _unchanged_file(source)

    assert _invoke(source, target, apply=True) == 0

    result = capsys.readouterr()
    assert result.err == ""
    assert json.loads(result.out) == {"sessions": 2, "messages": 3, "runs": 1, "mode": "applied"}
    assert _unchanged_file(source) == before
    assert set(tmp_path.iterdir()) == {source, target}
    uri = f"{target.absolute().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        rows = conn.execute(
            "SELECT session_id, user_id, metadata, messages, runs, created_at, updated_at FROM mtp_sessions"
        ).fetchall()
    serialized = {
        sid: {
            "session_id": sid,
            "user_id": owner,
            "metadata": json.loads(metadata),
            "messages": json.loads(messages),
            "runs": json.loads(runs),
            "created_at": created,
            "updated_at": updated,
        }
        for sid, owner, metadata, messages, runs, created, updated in rows
    }
    assert serialized == {record["session_id"]: record for record in expected}

    from mtp import SQLiteSessionStore

    store = SQLiteSessionStore(db_path=target)
    loaded = store.get_session(expected[0]["session_id"], user_id=expected[0]["user_id"])
    assert loaded is not None
    assert loaded.messages[0]["images"][0].get_content_bytes() == b"\x89PNG\x00\xff"
    assert loaded.messages[0]["files"][0].get_content_bytes() == b"%PDF\x00\xff"
    assert store.get_session(expected[0]["session_id"]) is None


@pytest.mark.parametrize("apply", [False, True], ids=["preview", "apply"])
@pytest.mark.parametrize("kind", [
    "existing-file", "directory", "existing-link", "dangling-link",
    "-journal", "-wal", "-shm",
])
def test_rejects_existing_destinations_and_sqlite_sidecars(tmp_path, capsys, apply, kind):
    source = _write_source(tmp_path)
    target = tmp_path / "destination.sqlite3"
    if kind == "existing-file":
        target.write_bytes(b"keep destination bytes")
    elif kind == "directory":
        target.mkdir()
        (target / "keep.txt").write_bytes(b"keep directory contents")
    elif kind in ("existing-link", "dangling-link"):
        referent = tmp_path / "referent.sqlite3"
        if kind == "existing-link":
            referent.write_bytes(b"keep referent")
        try:
            target.symlink_to(referent)
        except OSError:
            pytest.skip("environment does not allow creating symlinks")
        # Windows readlink may include a device-path prefix not in referent.
        link_target_before = target.readlink()
    else:
        target.with_name(target.name + kind).write_bytes(b"keep sidecar")
    before = _unchanged_file(source)
    expected_entries = set(tmp_path.iterdir())

    status = _invoke(source, target, apply=apply)

    _assert_failure(status, capsys.readouterr())
    assert _unchanged_file(source) == before
    assert set(tmp_path.iterdir()) == expected_entries
    if kind == "existing-file":
        assert target.read_bytes() == b"keep destination bytes"
    elif kind == "directory":
        assert (target / "keep.txt").read_bytes() == b"keep directory contents"
    elif kind in ("existing-link", "dangling-link"):
        assert target.is_symlink() and target.readlink() == link_target_before
        if kind == "existing-link":
            assert referent.read_bytes() == b"keep referent"
        else:
            assert not referent.exists()
    else:
        assert not target.exists()
        assert target.with_name(target.name + kind).read_bytes() == b"keep sidecar"


@pytest.mark.parametrize("apply", [False, True], ids=["preview", "apply"])
def test_rejects_missing_destination_parent_without_creating_it(tmp_path, capsys, apply):
    source = _write_source(tmp_path)
    target = tmp_path / "missing" / "nested" / "destination.sqlite3"
    before = _unchanged_file(source)

    _assert_failure(_invoke(source, target, apply=apply), capsys.readouterr())

    assert not (tmp_path / "missing").exists()
    assert list(tmp_path.iterdir()) == [source]
    assert _unchanged_file(source) == before


def _malformed_input(kind: str) -> str:
    first, second = _records()
    if kind == "bad-json":
        return '[{"session_id": "' + _PRIVATE + 'TRUNCATED"'
    if kind == "top-level-shape":
        return json.dumps({"private": _PRIVATE + "NON_ARRAY"})
    if kind == "record-shape":
        return json.dumps([first, _PRIVATE + "NON_OBJECT"])
    if kind == "duplicate-key":
        return "[" + json.dumps(first) + ',{"session_id":"a","session_id":"' + _PRIVATE + 'KEY"}]'
    if kind == "duplicate-nested-key":
        return "[" + json.dumps(first) + ',{"session_id":"a","metadata":{"x":1,"x":"' + _PRIVATE + 'NESTED_KEY"}}]'
    if kind == "duplicate-id":
        second["session_id"] = first["session_id"]
    elif kind == "unsupported-field":
        second[_PRIVATE + "EXTRA_FIELD"] = _PRIVATE + "EXTRA_VALUE"
    elif kind == "unsupported-run-field":
        run = dict(first["runs"][0])
        run[_PRIVATE + "EXTRA_RUN_FIELD"] = _PRIVATE + "EXTRA_RUN_VALUE"
        second["runs"] = [run]
    elif kind == "invalid-messages":
        second["messages"] = [_PRIVATE + "INVALID_MESSAGES"]
    elif kind == "invalid-runs":
        second["runs"] = [_PRIVATE + "INVALID_RUNS"]
    elif kind == "invalid-metadata":
        second["metadata"] = _PRIVATE + "INVALID_METADATA"
    elif kind == "invalid-id":
        second["session_id"] = []
    else:
        raise AssertionError(f"unknown fixture case: {kind}")
    return json.dumps([first, second])


@pytest.mark.parametrize("apply", [False, True], ids=["preview", "apply"])
@pytest.mark.parametrize("kind", [
    "bad-json", "top-level-shape", "record-shape", "duplicate-key",
    "duplicate-nested-key", "duplicate-id", "unsupported-field",
    "unsupported-run-field", "invalid-messages", "invalid-runs",
    "invalid-metadata", "invalid-id",
])
def test_invalid_source_never_publishes_partial_results_or_leaks_input(tmp_path, capsys, apply, kind):
    source = tmp_path / "sessions.json"
    source.write_text(_malformed_input(kind), encoding="utf-8")
    target = tmp_path / "new.sqlite3"
    before = _unchanged_file(source)

    _assert_failure(_invoke(source, target, apply=apply), capsys.readouterr())

    assert not target.exists()
    assert list(tmp_path.iterdir()) == [source]
    assert _unchanged_file(source) == before


def test_mid_batch_exception_removes_staging_and_leaves_original(tmp_path, capsys, monkeypatch):
    from mtp.cli import session_import

    source = _write_source(tmp_path)
    target = tmp_path / "copy.sqlite3"
    before = _unchanged_file(source)
    original = session_import._sql_row
    seen = []

    def fail_after_first(row):
        if seen:
            raise sqlite3.OperationalError(_PRIVATE + "SQLITE_DETAIL")
        seen.append(True)
        return original(row)

    monkeypatch.setattr(session_import, "_sql_row", fail_after_first)
    _assert_failure(_invoke(source, target, apply=True), capsys.readouterr())
    assert seen and _unchanged_file(source) == before
    assert list(tmp_path.iterdir()) == [source]


def test_other_creator_wins_after_validation_without_replacement(tmp_path, capsys, monkeypatch):
    from mtp.cli import session_import

    source = _write_source(tmp_path)
    target = tmp_path / "copy.sqlite3"
    before = _unchanged_file(source)
    publish = session_import._publish_new_file

    def introduce_competitor(staging_file, destination):
        # Publish only after a complete, committed copy has been prepared.
        destination.write_bytes(b"competing file")
        publish(staging_file, destination)

    monkeypatch.setattr(session_import, "_publish_new_file", introduce_competitor)
    _assert_failure(_invoke(source, target, apply=True), capsys.readouterr())
    assert target.read_bytes() == b"competing file"
    assert set(tmp_path.iterdir()) == {source, target} and _unchanged_file(source) == before


@pytest.mark.parametrize("token", ["0.1234567890123456789009", "1e-999", "1e999", "NaN"])
def test_refuses_lossy_numbers_even_in_metadata(tmp_path, capsys, token):
    records = _records()
    records[0]["metadata"]["number"] = "REPLACE_NUMERIC_TOKEN"
    source = tmp_path / "snapshot"
    source.write_text(json.dumps(records).replace('"REPLACE_NUMERIC_TOKEN"', token), encoding="utf-8")
    target = tmp_path / "output"
    _assert_failure(_invoke(source, target, apply=False), capsys.readouterr())
    assert not target.exists()


def test_empty_snapshot_creates_valid_store_only_on_apply(tmp_path, capsys):
    from mtp import SQLiteSessionStore

    source = _write_source(tmp_path, [])
    dest = tmp_path / "empty.sqlite"
    assert _invoke(source, dest, apply=False) == 0 and not dest.exists()
    assert json.loads(capsys.readouterr().out)["sessions"] == 0
    assert _invoke(source, dest, apply=True) == 0
    assert json.loads(capsys.readouterr().out)["sessions"] == 0
    assert SQLiteSessionStore(db_path=dest).get_session("absent") is None
