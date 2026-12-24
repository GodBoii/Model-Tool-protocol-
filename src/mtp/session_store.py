from __future__ import annotations

import base64
import json
import os
import re
import tempfile
import threading
import time
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol
from uuid import uuid4

from .media import (
    Audio,
    File,
    Image,
    Video,
    coerce_audios,
    coerce_files,
    coerce_images,
    coerce_videos,
)


if TYPE_CHECKING:
    import sqlite3


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (Image, Audio, Video, File)):
        payload = value.to_dict()
        # File.to_dict keeps text content plain; the session reader expects base64.
        if isinstance(value, File) and isinstance(value.content, str):
            payload["content"] = base64.b64encode(value.content.encode("utf-8")).decode("ascii")
        return _json_safe(payload)
    if is_dataclass(value):
        return _json_safe(asdict(value))
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict):
        try:
            return _json_safe(to_dict())
        except Exception:
            return str(value)
    return str(value)


def _restore_message_media(message: dict[str, Any]) -> dict[str, Any]:
    restored = dict(message)
    if "images" in restored:
        restored["images"] = coerce_images(restored.get("images"))
    if "audios" in restored:
        restored["audios"] = coerce_audios(restored.get("audios"))
    if "videos" in restored:
        restored["videos"] = coerce_videos(restored.get("videos"))
    if "files" in restored:
        restored["files"] = coerce_files(restored.get("files"))
    return restored


@dataclass(slots=True)
class SessionRun:
    run_id: str
    input: str
    final_text: str
    cancelled: bool = False
    paused: bool = False
    total_tool_calls: int = 0
    created_at: str = field(default_factory=_utc_now_iso)


@dataclass(slots=True)
class _SessionFields:
    values: dict[str, Any]


@dataclass(slots=True)
class SessionRecord:
    session_id: str
    user_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    messages: list[dict[str, Any]] = field(default_factory=list)
    runs: list[SessionRun] = field(default_factory=list)
    created_at: str = field(default_factory=_utc_now_iso)
    updated_at: str = field(default_factory=_utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        """Serialize the record; metadata and messages must be acyclic."""
        from dataclasses import fields

        # Keep stdlib asdict behavior for runs and subclass fields, but
        # do not deepcopy custom messages or metadata before encoding them.
        ordinary = {
            item.name: None if item.name in ("metadata", "messages") else getattr(self, item.name)
            for item in fields(self)
        }
        payload = asdict(_SessionFields(ordinary))["values"]
        payload["messages"] = [_json_safe(message) for message in self.messages]
        payload["metadata"] = _json_safe(self.metadata)
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SessionRecord:
        runs_data = data.get("runs") or []
        runs: list[SessionRun] = []
        for item in runs_data:
            if not isinstance(item, dict):
                continue
            runs.append(
                SessionRun(
                    run_id=str(item.get("run_id") or ""),
                    input=str(item.get("input") or ""),
                    final_text=str(item.get("final_text") or ""),
                    cancelled=bool(item.get("cancelled")),
                    paused=bool(item.get("paused")),
                    total_tool_calls=int(item.get("total_tool_calls") or 0),
                    created_at=str(item.get("created_at") or _utc_now_iso()),
                )
            )

        messages_data = data.get("messages") or []
        messages: list[dict[str, Any]] = []
        for item in messages_data:
            if isinstance(item, dict):
                messages.append(_restore_message_media(item))

        return cls(
            session_id=str(data.get("session_id") or ""),
            user_id=data.get("user_id"),
            metadata=data.get("metadata") if isinstance(data.get("metadata"), dict) else {},
            messages=messages,
            runs=runs,
            created_at=str(data.get("created_at") or _utc_now_iso()),
            updated_at=str(data.get("updated_at") or _utc_now_iso()),
        )


class SessionStore(Protocol):
    def get_session(self, session_id: str, *, user_id: str | None = None) -> SessionRecord | None:
        ...

    def upsert_session(self, session: SessionRecord) -> SessionRecord:
        ...


class JsonSessionStore:
    def __init__(
        self,
        *,
        db_path: str | Path = "tmp/mtp_json_db",
        session_table: str = "mtp_sessions",
        lock_timeout_seconds: float = 10.0,
    ) -> None:
        self.db_path = Path(db_path)
        self.session_table = session_table
        self.lock_timeout_seconds = max(0.1, float(lock_timeout_seconds))
        self._lock = threading.RLock()

    @property
    def file_path(self) -> Path:
        return self.db_path / f"{self.session_table}.json"

    @property
    def lock_path(self) -> Path:
        return self.db_path / f".{self.session_table}.lock"

    @contextmanager
    def _file_lock(self):
        self.db_path.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.lock_timeout_seconds
        fd: int | None = None
        while fd is None:
            try:
                fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode("ascii", errors="ignore"))
            except FileExistsError as exc:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timed out waiting for session store lock: {self.lock_path}") from exc
                time.sleep(0.05)
        try:
            yield
        finally:
            if fd is not None:
                os.close(fd)
            try:
                self.lock_path.unlink()
            except FileNotFoundError:
                pass

    def _read_all(self, *, strict: bool = False) -> list[dict[str, Any]]:
        self.db_path.mkdir(parents=True, exist_ok=True)
        if not self.file_path.exists():
            self.file_path.write_text("[]", encoding="utf-8")
            return []
        raw = self.file_path.read_text(encoding="utf-8")
        if not raw.strip():
            return []
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON in session store: {self.file_path}") from exc
        if not isinstance(payload, list):
            raise ValueError(f"Session store payload must be a list: {self.file_path}")
        if strict and any(not isinstance(item, dict) for item in payload):
            raise ValueError("Session store contains a non-object record; cannot safely update it.")
        return [item for item in payload if isinstance(item, dict)]

    def _write_all(self, rows: list[dict[str, Any]]) -> None:
        self.db_path.mkdir(parents=True, exist_ok=True)
        tmp_path = self.file_path.with_name(f".{self.file_path.name}.{uuid4().hex}.tmp")
        tmp_path.write_text(json.dumps(rows, indent=2, ensure_ascii=True), encoding="utf-8")
        tmp_path.replace(self.file_path)

    def get_session(self, session_id: str, *, user_id: str | None = None) -> SessionRecord | None:
        with self._lock:
            with self._file_lock():
                for row in self._read_all():
                    if row.get("session_id") != session_id:
                        continue
                    stored_user_id = row.get("user_id")
                    if not _session_user_matches(stored_user_id, user_id):
                        continue
                    return SessionRecord.from_dict(row)
        return None

    def upsert_session(self, session: SessionRecord) -> SessionRecord:
        with self._lock:
            with self._file_lock():
                rows = self._read_all()
                serialized = session.to_dict()
                serialized["updated_at"] = _utc_now_iso()
                if not serialized.get("created_at"):
                    serialized["created_at"] = serialized["updated_at"]

                for idx, row in enumerate(rows):
                    if row.get("session_id") == session.session_id:
                        prior_created_at = row.get("created_at")
                        if isinstance(prior_created_at, str) and prior_created_at:
                            serialized["created_at"] = prior_created_at
                        rows[idx] = serialized
                        break
                else:
                    rows.append(serialized)

                self._write_all(rows)
                return SessionRecord.from_dict(serialized)

    def merge_session_metadata(
        self, session_id: str, *, user_id: str | None, metadata: dict[str, Any],
        create_only: bool = False, expected_metadata: dict[str, Any] | None = None,
    ) -> None:
        """Merge metadata or create a session without changing an existing owner.

        Unlike unrestricted upsert, this operation checks the same user scope as
        get_session while holding the writer lock. Duplicate IDs are rejected;
        selecting one arbitrarily could overwrite a different user's record.
        Startup callers can also require a new ID, or the previously read
        values of specific metadata keys, to avoid replacing a concurrent edit.
        """
        with self._lock:
            with self._file_lock():
                rows = self._read_all(strict=True) if self.file_path.exists() else []
                matching = [row for row in rows if row.get("session_id") == session_id]
                if len(matching) > 1:
                    raise ValueError("Multiple records have this session ID; cannot safely update it.")
                if matching and not _session_user_matches(matching[0].get("user_id"), user_id):
                    raise PermissionError("Session ID is unavailable to the current user.")
                if create_only and matching:
                    raise ValueError("Session ID was created while opening; retry.")
                row = matching[0] if matching else None
                prior = row.get("metadata") if row is not None else None
                prior = prior if isinstance(prior, dict) else {}
                if expected_metadata is not None and (
                    row is None or any(prior.get(key) != value for key, value in expected_metadata.items())
                ):
                    raise ValueError("Session changed while opening; retry.")
                patch = _json_safe(metadata)
                if row is not None:
                    if not patch:
                        return
                    row["metadata"] = {**prior, **patch}
                    stamp = _utc_now_iso()
                    if not row.get("created_at"):
                        row["created_at"] = stamp
                    row["updated_at"] = stamp
                else:
                    rows.append(SessionRecord(session_id=session_id, user_id=user_id, metadata=patch).to_dict())
                self._write_all(rows)


def _validate_sql_identifier(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
        raise ValueError(f"Invalid SQL identifier: {value!r}")
    return value


def _parse_json_blob(value: Any, *, fallback: Any) -> Any:
    if value is None:
        return fallback
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    if isinstance(value, str):
        if not value.strip():
            return fallback
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return fallback
        return parsed
    return fallback


def _read_written_timestamps(row: Any) -> tuple[str, str]:
    from collections.abc import Mapping

    if isinstance(row, Mapping):
        created_at, updated_at = row.get("created_at"), row.get("updated_at")
    elif isinstance(row, (tuple, list)) and len(row) == 2:
        created_at, updated_at = row
    else:
        raise RuntimeError("Session write did not return stored timestamps.")
    if not all(isinstance(stamp, str) and stamp for stamp in (created_at, updated_at)):
        raise RuntimeError("Session write returned invalid timestamps.")
    return created_at, updated_at


def _session_user_matches(stored_user_id: Any, requested_user_id: str | None) -> bool:
    if stored_user_id is None:
        return True
    if requested_user_id is None:
        return False
    return str(stored_user_id) == requested_user_id


def _publish_new_file(source: Path, destination: Path) -> None:
    """Atomically publish a finished local file without replacing an existing name."""
    if os.name == "nt":
        source.rename(destination)
    else:
        os.link(source, destination)


class SQLiteSessionStore:
    """A dedicated, local SQLite file implementing the SessionStore protocol."""

    _APPLICATION_ID = 0x4D545053  # "MTPS"
    _SCHEMA_VERSION = 1

    def __init__(self, *, db_path: str | Path, timeout_seconds: float = 5.0) -> None:
        if str(db_path) == ":memory:":
            raise ValueError("SQLiteSessionStore requires an on-disk database file.")
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not 0 <= timeout_seconds <= (2**31 - 1) / 1000
        ):
            raise ValueError("timeout_seconds must be finite and between 0 and 2147483.647.")
        import sqlite3

        if sqlite3.sqlite_version_info < (3, 24, 0):
            raise RuntimeError("SQLiteSessionStore requires SQLite 3.24 or newer.")
        self.db_path = Path(db_path).expanduser().resolve()
        self.timeout_seconds = timeout_seconds

        if self.db_path.is_dir():
            raise IsADirectoryError(f"SQLite session path must be a file: {self.db_path}")
        if not self.db_path.exists():
            self._create_database()
        with closing(self._connect(read_only=True)) as conn:
            if conn.execute("PRAGMA application_id").fetchone()[0] != self._APPLICATION_ID:
                raise ValueError("Existing database is not an MTPX SQLite session store.")
            if conn.execute("PRAGMA user_version").fetchone()[0] != self._SCHEMA_VERSION:
                raise ValueError("Unsupported MTPX SQLite session schema version.")

    def _create_database(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".mtp-sqlite-", dir=self.db_path.parent) as staging:
            database = Path(staging) / "sessions.sqlite3"
            database.touch(mode=0o600)
            with closing(self._connect(path=database)) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("""
                    CREATE TABLE mtp_sessions (
                        session_id TEXT PRIMARY KEY NOT NULL,
                        user_id TEXT,
                        metadata TEXT NOT NULL,
                        messages TEXT NOT NULL,
                        runs TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                """)
                conn.execute(f"PRAGMA application_id = {self._APPLICATION_ID}")
                conn.execute(f"PRAGMA user_version = {self._SCHEMA_VERSION}")
            # Publish a complete database without replacing another creator's
            # file or a preexisting store. Windows rename never overwrites;
            # POSIX rename can, so use an atomic hard link there.
            try:
                _publish_new_file(database, self.db_path)
            except FileExistsError:
                # Another initializer won. The caller validates the winner.
                pass

    def _connect(self, *, path: Path | None = None, read_only: bool = False) -> sqlite3.Connection:
        import sqlite3

        # Use a URI with encoded filename characters and never recreate a
        # missing database during an ordinary operation.
        database = self.db_path if path is None else path
        return sqlite3.connect(
            f"{database.as_uri()}?mode={'ro' if read_only else 'rw'}",
            uri=True,
            timeout=self.timeout_seconds,
        )

    def get_session(self, session_id: str, *, user_id: str | None = None) -> SessionRecord | None:
        with closing(self._connect(read_only=True)) as conn:
            row = conn.execute(
                "SELECT user_id, metadata, messages, runs, created_at, updated_at "
                "FROM mtp_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        if row is None or not _session_user_matches(row[0], user_id):
            return None
        return SessionRecord.from_dict({
            "session_id": session_id,
            "user_id": row[0],
            "metadata": json.loads(row[1]),
            "messages": json.loads(row[2]),
            "runs": json.loads(row[3]),
            "created_at": row[4],
            "updated_at": row[5],
        })

    def upsert_session(self, session: SessionRecord) -> SessionRecord:
        payload = session.to_dict()
        now = _utc_now_iso()
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO mtp_sessions
                    (session_id, user_id, metadata, messages, runs, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    user_id = excluded.user_id,
                    metadata = excluded.metadata,
                    messages = excluded.messages,
                    runs = excluded.runs,
                    updated_at = excluded.updated_at
                """,
                (
                    payload["session_id"],
                    payload["user_id"],
                    json.dumps(payload["metadata"], ensure_ascii=True),
                    json.dumps(payload["messages"], ensure_ascii=True),
                    json.dumps(payload["runs"], ensure_ascii=True),
                    payload["created_at"] or now,
                    now,
                ),
            )
            payload["created_at"], payload["updated_at"] = conn.execute(
                "SELECT created_at, updated_at FROM mtp_sessions WHERE session_id = ?",
                (payload["session_id"],),
            ).fetchone()
        return SessionRecord.from_dict(payload)


class PostgresSessionStore:
    def __init__(self, *, db_url: str, session_table: str = "mtp_sessions") -> None:
        self.db_url = db_url
        self.session_table = _validate_sql_identifier(session_table)
        self._lock = threading.RLock()
        try:
            import psycopg  # type: ignore
        except Exception as exc:  # noqa: BLE001
            raise ImportError("psycopg is required for PostgresSessionStore. Install with: pip install psycopg") from exc
        self._psycopg = psycopg
        self._ensure_schema()

    def _connect(self) -> Any:
        return self._psycopg.connect(self.db_url)

    def _ensure_schema(self) -> None:
        query = f"""
        CREATE TABLE IF NOT EXISTS {self.session_table} (
            session_id TEXT PRIMARY KEY,
            user_id TEXT NULL,
            metadata JSONB NOT NULL,
            messages JSONB NOT NULL,
            runs JSONB NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(query)
            conn.commit()

    def _fetch_row(self, session_id: str) -> dict[str, Any] | None:
        query = (
            f"SELECT session_id, user_id, metadata, messages, runs, created_at, updated_at "
            f"FROM {self.session_table} WHERE session_id = %s"
        )
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(query, (session_id,))
                row = cur.fetchone()
                if row is None:
                    return None
                keys = [item[0] for item in cur.description or []]
        if isinstance(row, dict):
            return row
        if isinstance(row, tuple):
            return dict(zip(keys, row, strict=False))
        return None

    def get_session(self, session_id: str, *, user_id: str | None = None) -> SessionRecord | None:
        with self._lock:
            row = self._fetch_row(session_id)
            if row is None:
                return None
            stored_user_id = row.get("user_id")
            if not _session_user_matches(stored_user_id, user_id):
                return None
            payload = {
                "session_id": row.get("session_id"),
                "user_id": stored_user_id,
                "metadata": _parse_json_blob(row.get("metadata"), fallback={}),
                "messages": _parse_json_blob(row.get("messages"), fallback=[]),
                "runs": _parse_json_blob(row.get("runs"), fallback=[]),
                "created_at": row.get("created_at"),
                "updated_at": row.get("updated_at"),
            }
            return SessionRecord.from_dict(payload)

    def upsert_session(self, session: SessionRecord) -> SessionRecord:
        with self._lock:
            serialized = session.to_dict()
            serialized["updated_at"] = _utc_now_iso()
            serialized["created_at"] = serialized.get("created_at") or serialized["updated_at"]
            query = (
                f"INSERT INTO {self.session_table} AS stored_session "
                "(session_id, user_id, metadata, messages, runs, created_at, updated_at) "
                "VALUES (%s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s, %s) "
                "ON CONFLICT (session_id) DO UPDATE SET "
                "user_id = EXCLUDED.user_id, "
                "metadata = EXCLUDED.metadata, "
                "messages = EXCLUDED.messages, "
                "runs = EXCLUDED.runs, "
                "created_at = CASE "
                "WHEN stored_session.created_at IS NULL OR OCTET_LENGTH(stored_session.created_at) = 0 "
                "THEN EXCLUDED.created_at ELSE stored_session.created_at END, "
                "updated_at = EXCLUDED.updated_at "
                "RETURNING created_at, updated_at"
            )
            params = (
                serialized["session_id"],
                serialized.get("user_id"),
                json.dumps(serialized.get("metadata") or {}, ensure_ascii=True),
                json.dumps(serialized.get("messages") or [], ensure_ascii=True),
                json.dumps(serialized.get("runs") or [], ensure_ascii=True),
                serialized["created_at"],
                serialized["updated_at"],
            )
            with self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(query, params)
                    serialized["created_at"], serialized["updated_at"] = _read_written_timestamps(cur.fetchone())
                conn.commit()
            return SessionRecord.from_dict(serialized)


class MySQLSessionStore:
    def __init__(self, *, host: str, user: str, password: str, database: str, port: int = 3306, session_table: str = "mtp_sessions") -> None:
        self.host = host
        self.user = user
        self.password = password
        self.database = database
        self.port = port
        self.session_table = _validate_sql_identifier(session_table)
        self._lock = threading.RLock()
        self._driver = self._resolve_driver()
        self._ensure_schema()

    def _resolve_driver(self) -> str:
        try:
            import pymysql  # type: ignore
        except Exception:  # noqa: BLE001
            pymysql = None
        if pymysql is not None:
            self._pymysql = pymysql
            return "pymysql"
        try:
            import mysql.connector  # type: ignore
        except Exception as exc:  # noqa: BLE001
            raise ImportError(
                "MySQLSessionStore requires either pymysql or mysql-connector-python. "
                "Install with: pip install pymysql"
            ) from exc
        self._mysql_connector = mysql.connector
        return "mysql-connector"

    def _connect(self) -> Any:
        if self._driver == "pymysql":
            return self._pymysql.connect(  # type: ignore[attr-defined]
                host=self.host,
                user=self.user,
                password=self.password,
                database=self.database,
                port=self.port,
                charset="utf8mb4",
                autocommit=False,
            )
        return self._mysql_connector.connect(  # type: ignore[attr-defined]
            host=self.host,
            user=self.user,
            password=self.password,
            database=self.database,
            port=self.port,
            autocommit=False,
        )

    def _ensure_schema(self) -> None:
        query = f"""
        CREATE TABLE IF NOT EXISTS {self.session_table} (
            session_id VARCHAR(191) PRIMARY KEY,
            user_id VARCHAR(191) NULL,
            metadata LONGTEXT NOT NULL,
            messages LONGTEXT NOT NULL,
            runs LONGTEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
        conn = self._connect()
        try:
            cur = conn.cursor()
            try:
                cur.execute(query)
            finally:
                cur.close()
            conn.commit()
        finally:
            conn.close()

    def _fetch_row(self, session_id: str) -> dict[str, Any] | None:
        query = (
            f"SELECT session_id, user_id, metadata, messages, runs, created_at, updated_at "
            f"FROM {self.session_table} WHERE session_id = %s"
        )
        conn = self._connect()
        try:
            cur = conn.cursor()
            try:
                cur.execute(query, (session_id,))
                row = cur.fetchone()
                if row is None:
                    return None
                keys = [item[0] for item in cur.description or []]
            finally:
                cur.close()
        finally:
            conn.close()
        if isinstance(row, dict):
            return row
        if isinstance(row, tuple):
            return dict(zip(keys, row, strict=False))
        return None

    def get_session(self, session_id: str, *, user_id: str | None = None) -> SessionRecord | None:
        with self._lock:
            row = self._fetch_row(session_id)
            if row is None:
                return None
            stored_user_id = row.get("user_id")
            if not _session_user_matches(stored_user_id, user_id):
                return None
            payload = {
                "session_id": row.get("session_id"),
                "user_id": stored_user_id,
                "metadata": _parse_json_blob(row.get("metadata"), fallback={}),
                "messages": _parse_json_blob(row.get("messages"), fallback=[]),
                "runs": _parse_json_blob(row.get("runs"), fallback=[]),
                "created_at": row.get("created_at"),
                "updated_at": row.get("updated_at"),
            }
            return SessionRecord.from_dict(payload)

    def upsert_session(self, session: SessionRecord) -> SessionRecord:
        with self._lock:
            serialized = session.to_dict()
            serialized["updated_at"] = _utc_now_iso()
            serialized["created_at"] = serialized.get("created_at") or serialized["updated_at"]
            query = (
                f"INSERT INTO {self.session_table} "
                "(session_id, user_id, metadata, messages, runs, created_at, updated_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) "
                "ON DUPLICATE KEY UPDATE "
                "user_id = VALUES(user_id), "
                "metadata = VALUES(metadata), "
                "messages = VALUES(messages), "
                "runs = VALUES(runs), "
                "created_at = CASE WHEN created_at IS NULL OR OCTET_LENGTH(created_at) = 0 "
                "THEN VALUES(created_at) ELSE created_at END, "
                "updated_at = VALUES(updated_at)"
            )
            params = (
                serialized["session_id"],
                serialized.get("user_id"),
                json.dumps(serialized.get("metadata") or {}, ensure_ascii=True),
                json.dumps(serialized.get("messages") or [], ensure_ascii=True),
                json.dumps(serialized.get("runs") or [], ensure_ascii=True),
                serialized["created_at"],
                serialized["updated_at"],
            )
            conn = self._connect()
            try:
                cur = conn.cursor()
                try:
                    cur.execute(query, params)
                    # InnoDB keeps the written row locked until commit; read
                    # it on this connection and drain unbuffered cursors.
                    cur.execute(
                        f"SELECT created_at, updated_at FROM {self.session_table} WHERE session_id = %s",
                        (serialized["session_id"],),
                    )
                    rows = cur.fetchall()
                    row = rows[0] if rows else None
                    serialized["created_at"], serialized["updated_at"] = _read_written_timestamps(row)
                finally:
                    cur.close()
                conn.commit()
            except BaseException:
                from contextlib import suppress

                with suppress(Exception):
                    conn.rollback()
                raise
            finally:
                conn.close()
            return SessionRecord.from_dict(serialized)
