"""Check a declarative MTP wire envelope without opening a transport."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import nullcontext
import json
from math import isfinite
from pathlib import Path
import sys
from typing import Any, BinaryIO

from ..schema import CURRENT_MTP_VERSION, MessageEnvelope

_MAX_BYTES = 1024 * 1024
_MAX_DEPTH = 128


class _InvalidEnvelope(ValueError):
    """Validation error safe to show without echoing input."""


def _finite_float(value: str) -> float:
    number = float(value)
    if not isfinite(number):
        raise _InvalidEnvelope("JSON numbers must be finite.")
    return number


def _reject_constant(_value: str) -> None:
    raise _InvalidEnvelope("JSON numbers must be finite.")


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _InvalidEnvelope("JSON objects must not contain duplicate keys.")
        result[key] = value
    return result


def _check_depth(data: dict[str, Any]) -> None:
    # Traverse containers without depending on the interpreter's recursion
    # limit or allocating a stack entry for every sibling in a wide object.
    stack: list[Iterator[Any]] = [iter(data.values())]
    while stack:
        try:
            item = next(stack[-1])
        except StopIteration:
            stack.pop()
            continue
        if isinstance(item, (dict, list)):
            if len(stack) >= _MAX_DEPTH:
                raise _InvalidEnvelope(f"JSON nesting exceeds the {_MAX_DEPTH}-container limit.")
            stack.append(iter(item.values() if isinstance(item, dict) else item))


def _parse_envelope(raw: bytes) -> MessageEnvelope:
    if len(raw) > _MAX_BYTES:
        raise _InvalidEnvelope("Input exceeds the 1 MiB limit.")
    try:
        data = json.loads(
            raw.decode("utf-8"),
            parse_float=_finite_float,
            parse_constant=_reject_constant,
            object_pairs_hook=_unique_fields,
        )
    except json.JSONDecodeError as exc:
        raise _InvalidEnvelope(f"Invalid JSON at line {exc.lineno}, column {exc.colno}.") from None
    except UnicodeDecodeError:
        raise _InvalidEnvelope("Input must be UTF-8.") from None
    except RecursionError:
        raise _InvalidEnvelope("JSON nesting is too deep.") from None
    except _InvalidEnvelope:
        raise
    except ValueError:
        raise _InvalidEnvelope("A JSON number exceeds the parser limit.") from None

    if not isinstance(data, dict):
        raise _InvalidEnvelope("The envelope must be a JSON object, not a batch or scalar.")
    _check_depth(data)
    kind = data.get("kind")
    if not isinstance(kind, str) or not kind.strip():
        raise _InvalidEnvelope("'kind' must be a nonblank string.")
    if data.get("mtp_version", CURRENT_MTP_VERSION) != CURRENT_MTP_VERSION:
        raise _InvalidEnvelope(f"'mtp_version' must be the supported string {CURRENT_MTP_VERSION!r} if present.")
    for field in ("payload", "metadata"):
        if field in data and not isinstance(data[field], dict):
            raise _InvalidEnvelope(f"'{field}' must be a JSON object if present.")

    # Use the transport's model/defaults after validating raw field types:
    # from_dict deliberately coerces fields and leaves payload interpretation to callers.
    return MessageEnvelope.from_dict(data)


def _validate_lines(source: BinaryIO) -> int:
    count = 0
    # Reserve space for CRLF. Never read the rest of an oversized frame.
    for number, line in enumerate(iter(lambda: source.readline(_MAX_BYTES + 2), b""), 1):
        if line.endswith(b"\n"):
            line = line[:-2] if line.endswith(b"\r\n") else line[:-1]
        try:
            if len(line) > _MAX_BYTES:
                raise _InvalidEnvelope("Input exceeds the 1 MiB limit.")
            if not line.strip(b" \t\r"):
                continue
            _parse_envelope(line)
        except _InvalidEnvelope as exc:
            raise _InvalidEnvelope(f"Input line {number}: {exc}") from None
        count += 1
    if not count:
        raise _InvalidEnvelope("The input contains no envelopes.")
    return count


def validate_input(path: str, *, jsonl: bool = False) -> int:
    try:
        with (nullcontext(sys.stdin.buffer) if path == "-" else Path(path).open("rb")) as source:
            if jsonl:
                count = _validate_lines(source)
                summary = f"Valid MTP envelopes: {count} ({CURRENT_MTP_VERSION})."
            else:
                envelope = _parse_envelope(source.read(_MAX_BYTES + 1))
                summary = f"Valid MTP envelope ({envelope.mtp_version})."
    except _InvalidEnvelope as exc:
        print(f"Invalid MTP envelope: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError):
        print("Could not read stdin." if path == "-" else "Could not read the envelope file.", file=sys.stderr)
        return 2
    print(summary)
    return 0
