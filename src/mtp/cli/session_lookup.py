"""Resolve the TUI's full IDs, displayed short IDs and suffixes."""

from collections.abc import Iterable


class AmbiguousSessionID(ValueError):
    def __init__(self, query: str, matches: list[str]) -> None:
        candidates = ", ".join(repr(session_id) for session_id in matches[:5])
        if len(matches) > 5:
            candidates += f" (and {len(matches) - 5} more)"
        super().__init__(f"Ambiguous session ID: {query!r}. Use a full ID: {candidates}")


def resolve_session_id(ids: Iterable[str], query: str) -> str | None:
    query = query.strip()
    needle = query.lower()
    if not needle:
        return None
    exact, partial = [], []
    for session_id in ids:
        if session_id == query:
            return session_id
        normalized = session_id.lower()
        if normalized == needle:
            exact.append(session_id)
        elif normalized.split("-")[-1][:8] == needle or normalized.endswith(needle):
            partial.append(session_id)
    matches = exact or partial
    if len(matches) > 1:
        raise AmbiguousSessionID(query, matches)
    return matches[0] if matches else None
