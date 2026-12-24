from __future__ import annotations

from contextlib import closing
from dataclasses import asdict
import gc
import json
from pathlib import Path
import random
import re
import sqlite3
import subprocess
import sys

import pytest

from mtp.cli.main import main
from mtp.codebase import CodebaseMemory, SearchHit
from mtp.codebase.memory import _embed, _fuzzy_match, _score_hit, _snippet, _tokens


def _checkpoint(memory: CodebaseMemory) -> None:
    # Existing writer APIs use sqlite connection context managers (which commit
    # but do not close). Quiesce those fixture connections before comparing DB
    # bytes or replacing the fixture with corrupt data.
    gc.collect()
    with closing(sqlite3.connect(memory.db_path)) as conn:
        assert conn.execute("pragma wal_checkpoint(truncate)").fetchone()[0] == 0


@pytest.fixture
def indexed_project(tmp_path: Path) -> CodebaseMemory:
    root = tmp_path / "project # with spaces"
    root.mkdir()
    (root / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8")
    (root / "cache.py").write_text(
        "def cached_result():\n    return 'cache token'\n", encoding="utf-8",
    )
    (root / ".env").write_text("SECRET=never-index-this", encoding="utf-8")
    memory = CodebaseMemory(root)
    memory.scan()
    _checkpoint(memory)
    return memory


def test_json_search_reads_saved_index_without_refreshing(
    indexed_project: CodebaseMemory, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    memory = indexed_project
    expected = [asdict(hit) for hit in memory.search("cache", limit=2)]
    assert expected and expected[0]["file"] == "cache.py"
    memory.record_conversation_summary(
        session_id="private-session-id", prompt="private prompt", response="cache private transcript",
    )
    (memory.root / "cache.py").unlink()
    _checkpoint(memory)
    before = memory.db_path.read_bytes()

    def unexpected(*args, **kwargs):
        raise AssertionError("snapshot search should not scan or open a writable database")

    monkeypatch.setattr(CodebaseMemory, "_connect", unexpected)
    monkeypatch.setattr(CodebaseMemory, "scan", unexpected)
    monkeypatch.setattr(CodebaseMemory, "refresh_changed", unexpected)
    monkeypatch.setattr(Path, "read_text", unexpected)
    assert main(["codebase", "search", "cache", "--limit", "2", "--path", str(memory.root), "--json"]) == 0
    out, err = capsys.readouterr()
    assert json.loads(out) == expected
    assert not err
    assert "private" not in out and "SECRET" not in out
    assert memory.db_path.read_bytes() == before


def test_discover_project_root(indexed_project, monkeypatch, capsys):
    subfolder = indexed_project.root / "nested"
    subfolder.mkdir()
    monkeypatch.chdir(subfolder)
    assert main(["codebase", "search", "cache", "--limit", "1"]) == 0
    out, err = capsys.readouterr()
    assert "'cache.py':" in out
    assert "score=" in out and not err


def test_missing_disabled_and_unscanned_index(tmp_path, capsys):
    memory = CodebaseMemory(tmp_path)
    args = ["codebase", "search", "cache", "--json", "--path", str(tmp_path)]
    assert main(args) == 1
    assert not memory.memory_dir.exists()
    out, err = capsys.readouterr()
    assert not out and "No codebase index" in err
    memory.initialize(enabled=True)
    assert main(args) == 1
    out, err = capsys.readouterr()
    assert not out and "not been scanned" in err
    memory.scan()
    memory.set_enabled(False)
    _checkpoint(memory)
    before = memory.db_path.read_bytes()
    assert main(args) == 1
    out, err = capsys.readouterr()
    assert not out and "memory is off" in err
    assert memory.db_path.read_bytes() == before


@pytest.mark.parametrize("query,limit", [("   ", "1"), ("x" * 513, "1"), ("cache", "0"), ("cache", "101")])
def test_invalid_query_or_limit(tmp_path, capsys, query, limit):
    assert main(["codebase", "search", "--path", str(tmp_path), "--limit", limit, query]) == 2
    out, err = capsys.readouterr()
    assert not out and err
    assert not (tmp_path / ".mtp").exists()


def test_empty_index_returns_empty_json(tmp_path, capsys):
    CodebaseMemory(tmp_path).scan()
    assert main(["codebase", "search", "--path", str(tmp_path), "--json", "cache"]) == 0
    out, err = capsys.readouterr()
    assert json.loads(out) == [] and not err


@pytest.mark.parametrize("kind", ["not-db", "empty-db", "wrong-schema", "malformed-row", "view", "virtual"])
def test_invalid_index_does_not_repair_or_leak(indexed_project, capsys, kind):
    memory = indexed_project
    if kind == "not-db":
        memory.db_path.write_text("private bytes", encoding="utf-8")
    elif kind == "empty-db":
        memory.db_path.write_bytes(b"")
    else:
        if kind == "view":
            memory.record_conversation_summary(session_id="private", prompt="cache private", response="private")
        with closing(sqlite3.connect(memory.db_path)) as conn, conn:
            if kind == "wrong-schema":
                conn.execute("update metadata set value = '999' where key = 'schema_version'")
            elif kind == "view":
                conn.execute("drop table chunks")
                conn.execute("""
                    create view chunks as
                    select title as path, 1 as start_line, 1 as end_line, 'chunk' as kind,
                    prompt as text, vector_json from conversation_summaries
                """)
            elif kind == "virtual":
                conn.execute("drop table chunks")
                try:
                    conn.execute("create virtual table chunks using fts5(path, start_line, end_line, kind, text, vector_json)")
                except sqlite3.OperationalError as exc:
                    if "no such module" in str(exc):
                        pytest.skip("SQLite FTS5 extension unavailable")
                    raise
                conn.execute("insert into chunks values ('private.py', 1, 1, 'chunk', 'cache private', '[]')")
            else:
                conn.execute("update chunks set text = ? where path = 'cache.py'", (b"private cache",))
    if kind not in {"not-db", "empty-db"}:
        _checkpoint(memory)
    before = memory.db_path.read_bytes()
    assert main(["codebase", "search", "cache", "--path", str(memory.root), "--json"]) == 1
    out, err = capsys.readouterr()
    assert not out and err
    assert "private" not in err and "Traceback" not in err
    if kind in {"view", "virtual"}:
        assert "Invalid codebase index schema" in err
    assert memory.db_path.read_bytes() == before


def test_text_escapes_terminal_controls(indexed_project, capsys):
    memory = indexed_project
    with closing(sqlite3.connect(memory.db_path)) as conn, conn:
        conn.execute("update chunks set text = ?, kind = ? where path = 'cache.py'",
                     ("cache \x1b[31m\u202e", "function\x1b"))
    assert main(["codebase", "search", "cache", "--path", str(memory.root), "--limit", "1"]) == 0
    out, err = capsys.readouterr()
    assert "\\x1b" in out and "\\u202e" in out
    assert "\x1b" not in out and "\u202e" not in out and not err


def test_read_only_snapshot_does_not_see_uncommitted_writes(indexed_project):
    memory = indexed_project
    expected = memory.search_snapshot("cache")
    with closing(sqlite3.connect(memory.db_path)) as writer:
        writer.execute("begin immediate")
        writer.execute("update chunks set text = 'not committed'")
        writer.execute("update metadata set value = '0' where key = 'enabled'")
        assert memory.search_snapshot("cache") == expected
        writer.rollback()


@pytest.mark.parametrize("limit", [-1, 0, 1, 2, 3, 4, 5, 100, 999])
def test_top_hits_match_legacy_stable_sort(indexed_project, limit):
    memory = indexed_project
    with closing(sqlite3.connect(memory.db_path)) as conn:
        # Equal rounded scores and path/start key; different text/end/kinds.
        # Bad JSON vectors used to be ignored; they must remain searchable.
        for kind, end, text in [
            ("function", 2, "cache alpha"),
            ("chunk", 3, "cache beta"),
            ("other", 4, "cache gamma"),
        ]:
            conn.execute(
                "insert into chunks(path,start_line,end_line,kind,text,vector_json) values(?,?,?,?,?,?)",
                ("z.py", 10, end, kind, text, "broken vector"),
            )
        conn.commit()
        rows = conn.execute("select path,start_line,end_line,kind,text,vector_json from chunks").fetchall()
    for query in ("cache", "cached result", "cachr", "unrelated", ".", "the", "CACHE", "cache cache"):
        terms = _tokens(query)
        vector = _embed(query)
        expected = []
        for file, start, end, kind, content, vector_json in rows:
            score, reasons = _score_hit(query, terms, vector, file, content, vector_json)
            if score > 0:
                expected.append(SearchHit(file, round(score, 3), start, end, kind, reasons, _snippet(content, terms)))
        expected.sort(key=lambda hit: (-hit.score, hit.file, hit.start_line))
        assert memory.search(query, limit=limit) == expected[:max(1, limit)]
        assert memory.search_snapshot(query, limit=limit) == expected[:max(1, limit)]


def test_search_formats_only_requested_snippets(indexed_project, monkeypatch):
    import mtp.codebase.memory as module

    original = module._snippet
    seen = []

    def snippet(text, terms, **kwargs):
        seen.append(text)
        return original(text, terms, **kwargs)

    monkeypatch.setattr(module, "_snippet", snippet)
    assert len(indexed_project.search("cache", limit=1)) == 1
    assert len(seen) == 1


def test_fuzzy_matches_legacy_regex_for_lf_bounded_literals():
    rng = random.Random(20919)
    for _ in range(1400):
        term = "".join(rng.choices("ab._-/", k=rng.randint(4, 8)))
        text = "".join(rng.choices("ab._-/\n\r\u2028Á", k=rng.randint(0, 180)))
        expected = bool(re.search(".*?".join(re.escape(ch) for ch in term), text))
        assert _fuzzy_match(term, text) == expected
    for text, expected in [("a1b2c3d", True), ("a1b\nc3d", False), ("a1b\rc3d", True),
                           ("abc", False), ("a1b\u2028c3d", True)]:
        assert _fuzzy_match("abcd", text) is expected


def test_pathological_fuzzy_miss_finishes(tmp_path):
    (tmp_path / "large.txt").write_text("a" * 8192, encoding="utf-8")
    CodebaseMemory(tmp_path).scan()
    result = subprocess.run(
        [sys.executable, "-m", "mtp.cli.main", "codebase", "search", "--path", str(tmp_path),
         "--json", "aaaaaaazzz"],
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert isinstance(json.loads(result.stdout), list)
