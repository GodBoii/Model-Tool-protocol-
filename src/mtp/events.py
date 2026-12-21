from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4


@dataclass(slots=True)
class EventStreamContext:
    run_id: str = field(default_factory=lambda: str(uuid4()))
    sequence: int = 0

    def emit(self, event_type: str, **payload: Any) -> dict[str, Any]:
        self.sequence += 1
        reserved = {"type", "timestamp", "run_id", "sequence", "data"}
        flat_payload = {key: value for key, value in payload.items() if key not in reserved}
        return {
            "type": event_type,
            "timestamp": datetime.now(UTC).isoformat(),
            "run_id": self.run_id,
            "sequence": self.sequence,
            "data": dict(payload),
            **flat_payload,
        }

_USAGE_FIELDS = (
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "reasoning_tokens",
    "cached_input_tokens",
    "cache_write_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
    "tool_use_prompt_tokens",
)


@dataclass(slots=True)
class RunUsageSummary:
    """Accumulate reported usage from one run's events without retaining payloads.

    Feed each event once. A model response counts even when no usage was
    reported. Each token total covers only responses that reported that metric;
    an absent key means unreported, while a value of zero is valid.
    """

    llm_calls: int = 0
    calls_with_usage: int = 0
    totals: dict[str, int] = field(default_factory=dict)
    calls_by_metric: dict[str, int] = field(default_factory=dict)

    def add_event(self, event: Mapping[str, Any]) -> None:
        """Consume a normalized SDK event; unrelated events are ignored."""
        if event.get("type") != "llm_response":
            return
        self.llm_calls += 1
        usage = event.get("usage")
        if not isinstance(usage, Mapping):
            return
        reported = False
        for key in _USAGE_FIELDS:
            value = usage.get(key)
            if type(value) is int and value >= 0:
                self.totals[key] = self.totals.get(key, 0) + value
                self.calls_by_metric[key] = self.calls_by_metric.get(key, 0) + 1
                reported = True
        if reported:
            self.calls_with_usage += 1
