"""Shared strict validation of portable MTPX session records."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import math
from typing import Any

_COLUMNS = {"session_id", "user_id", "metadata", "messages", "runs", "created_at", "updated_at"}
_REQUIRED = _COLUMNS - {"user_id"}
_RUN_STRINGS = {"run_id", "input", "final_text", "created_at"}
_RUN_COLUMNS = _RUN_STRINGS | {"cancelled", "paused", "total_tool_calls"}


class _InvalidSnapshot(ValueError):
    """A diagnostic safe to show without disclosing the source rows."""


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise _InvalidSnapshot("Source contains a repeated JSON field.")
    return obj


def _finite_number(raw: str, *, operation: str = "imported") -> float:
    value = float(raw)
    if not math.isfinite(value):
        raise _InvalidSnapshot("Source contains an unsupported non-finite number.")
    # Re-encoding a JSON document must not round imported metadata to a
    # different decimal value. Ordinary json.dumps(float) values round-trip.
    try:
        exact = Decimal(raw) == Decimal(str(value))
    except InvalidOperation:
        exact = False
    if not exact:
        raise _InvalidSnapshot(f"A JSON number cannot be {operation} without rounding.")
    return value


def _validate_record(row: Any, index: int, seen: set[str]) -> None:
    if not isinstance(row, dict) or not _REQUIRED <= row.keys() <= _COLUMNS:
        raise _InvalidSnapshot(f"Record {index} has missing or unsupported fields.")
    sid = row["session_id"]
    if not isinstance(sid, str) or not sid.strip() or sid in seen:
        raise _InvalidSnapshot(f"Record {index} has an empty, invalid or repeated session ID.")
    seen.add(sid)
    if any(not isinstance(row[key], str) or not row[key].strip() for key in ("created_at", "updated_at")):
        raise _InvalidSnapshot(f"Record {index} needs original timestamps.")
    if row.get("user_id") is not None and not isinstance(row["user_id"], str):
        raise _InvalidSnapshot(f"Record {index} has an invalid user ID.")
    for key in ("session_id", "user_id", "created_at", "updated_at"):
        try:
            if row.get(key) is not None:
                row[key].encode("utf-8")
        except UnicodeEncodeError:
            raise _InvalidSnapshot(f"Record {index} has a non-UTF-8 text column.") from None
    if not isinstance(row["metadata"], dict) or any(
        not isinstance(row[key], list) or any(not isinstance(item, dict) for item in row[key])
        for key in ("messages", "runs")
    ):
        raise _InvalidSnapshot(f"Record {index} has invalid metadata, messages or runs.")
    for run in row["runs"]:
        if (not _RUN_STRINGS <= run.keys() <= _RUN_COLUMNS
                or any(not isinstance(run[key], str) for key in _RUN_STRINGS)
                or not run["created_at"].strip()
                or any(type(run.get(key, False)) is not bool for key in ("cancelled", "paused"))
                or type(run.get("total_tool_calls", 0)) is not int):
            raise _InvalidSnapshot(f"Record {index} has unsupported run data.")
