"""TUI State — Reactive state management for the Textual TUI.

Extracts TUIState and data classes from the monolithic tui.py into a standalone
module so that both the old and new UI paths can share them.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

from typing import TYPE_CHECKING

from mtp import JsonSessionStore, SessionRecord

if TYPE_CHECKING:
    # Only for annotations; importing Agent loads the whole agent loop.
    from mtp import Agent


# ── Constants ────────────────────────────────────────────────────────────────

BACKENDS = {
    "huggingface", "deepinfra", "dashscope", "nvidia_nim", "digitalocean", "openai_responses",
    "codex", "openai", "groq", "claude", "gemini", "openrouter",
    "mistral", "cohere", "sambanova", "cerebras", "deepseek",
    "togetherai", "fireworksai", "xiaomi", "ollama", "lmstudio",
}
REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
MAX_ATTACHMENTS = 8
MAX_ATTACHMENT_CHARS = 16_000

MODEL_PRESETS: list[tuple[str, str]] = [
    ("gpt-6.1-sol", "Coding and everyday work"),
    ("gpt-6-astra", "Complex reasoning"),
    ("gpt-6-sol", "General coding"),
    ("gpt-6-luna", "Faster tasks"),
]

MODEL_SHORTCUTS = {str(index): name for index, (name, _) in enumerate(MODEL_PRESETS, 1)}

REASONING_SHORTCUTS = {"0": "none", "1": "low", "2": "medium", "3": "high", "4": "xhigh", "5": "max", "6": "ultra"}


# ── Data Classes ─────────────────────────────────────────────────────────────

# How a turn ended. Failed and cancelled turns keep whatever output they
# produced, and the conversation can continue from them.
TURN_COMPLETED = "completed"
TURN_FAILED = "failed"
TURN_CANCELLED = "cancelled"
TURN_STATUSES = (TURN_COMPLETED, TURN_FAILED, TURN_CANCELLED)


def normalize_turn_status(value: Any) -> str:
    return value if value in TURN_STATUSES else TURN_COMPLETED


@dataclass
class ChatResult:
    text: str
    tool_events: list[str]
    attachments: list[str]
    warnings: list[str]
    usage_lines: list[str]
    tool_details: list[dict[str, Any]] = field(default_factory=list)
    assistant_blocks: list[dict[str, Any]] = field(default_factory=list)
    thinking_text: str = ""
    status: str = TURN_COMPLETED
    error: str | None = None
    # Steering the backend accepted but never used; the TUI runs these next.
    unapplied_steering: list[str] = field(default_factory=list)


@dataclass
class TranscriptTurn:
    prompt: str
    response: str
    backend: str
    model: str
    attachments: list[str]
    warnings: list[str]
    usage_lines: list[str]
    created_at: str
    tool_details: list[dict[str, Any]] = field(default_factory=list)
    assistant_blocks: list[dict[str, Any]] = field(default_factory=list)
    thinking_text: str = ""
    status: str = TURN_COMPLETED
    error: str | None = None

    def history_reply(self) -> str:
        """The reply as prior context for a backend, noting how it ended."""
        if self.status == TURN_COMPLETED:
            return self.response
        note = "interrupted by the user" if self.status == TURN_CANCELLED else f"failed: {self.error or 'unknown error'}"
        partial = self.response.strip() or "(no output)"
        return f"{partial}\n\n[This reply was {note}.]"


@dataclass
class TUIState:
    backend: str
    codex_model: str | None
    openai_model: str
    max_rounds: int
    cwd: Path
    autoresearch: bool
    research_instructions: str | None
    reasoning_effort: str
    harness_mode: str
    codex_sandbox_mode: str  # "read-only", "workspace-write", or "danger-full-access"
    last_usage_lines: list[str]
    transcript: list[TranscriptTurn]
    session_store: JsonSessionStore
    session_id: str
    session_label: str | None
    user_id: str | None
    agent: Agent.MTPAgent | None = None
    codex_bin: str | None = None
    codex_session_id: str | None = None
    last_tool_events: list[str] = field(default_factory=list)
    last_tool_details: list[dict[str, Any]] = field(default_factory=list)
    last_warnings: list[str] = field(default_factory=list)


# ── Helpers ──────────────────────────────────────────────────────────────────

def new_session_id() -> str:
    return f"chat-{uuid4().hex[:10]}"


def now_label() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def active_model_name(state: TUIState) -> str:
    if state.backend == "codex":
        return state.codex_model or "(codex-default)"
    from .tui_settings import (
        provider_settings_path, load_provider_settings, preferred_model_for_provider,
    )
    settings_path = provider_settings_path(state.session_store.file_path)
    settings = load_provider_settings(settings_path)
    return preferred_model_for_provider(settings, state.backend)


def generate_session_title_from_prompt(prompt: str, max_words: int = 4, max_chars: int = 50) -> str:
    cleaned = re.sub(r'@[^\s]+', '', prompt)
    cleaned = ' '.join(cleaned.split())
    words = cleaned.split()[:max_words]
    title = ' '.join(words)
    if len(title) > max_chars:
        title = title[:max_chars].rsplit(' ', 1)[0]
        if title:
            title += '...'
    if len(title.strip()) < 3:
        return "Quick chat"
    return title.strip()


def serialize_transcript(turns: list[TranscriptTurn]) -> list[dict[str, Any]]:
    return [
        {
            "prompt": t.prompt, "response": t.response, "backend": t.backend,
            "model": t.model, "attachments": list(t.attachments),
            "warnings": list(t.warnings), "usage_lines": list(t.usage_lines),
            "created_at": t.created_at,
            "tool_details": list(t.tool_details),
            "assistant_blocks": list(t.assistant_blocks),
            "thinking_text": t.thinking_text,
            "status": t.status,
            "error": t.error,
        }
        for t in turns
    ]


def deserialize_transcript(payload: Any) -> list[TranscriptTurn]:
    if not isinstance(payload, list):
        return []
    transcript: list[TranscriptTurn] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        transcript.append(TranscriptTurn(
            prompt=str(item.get("prompt") or ""),
            response=str(item.get("response") or ""),
            backend=str(item.get("backend") or "codex"),
            model=str(item.get("model") or ""),
            attachments=[str(x) for x in item.get("attachments") or []],
            warnings=[str(x) for x in item.get("warnings") or []],
            usage_lines=[str(x) for x in item.get("usage_lines") or []],
            created_at=str(item.get("created_at") or now_label()),
            tool_details=[
                detail for detail in item.get("tool_details") or []
                if isinstance(detail, dict)
            ],
            assistant_blocks=[
                block for block in item.get("assistant_blocks") or []
                if isinstance(block, dict)
            ],
            thinking_text=str(item.get("thinking_text") or ""),
            status=normalize_turn_status(item.get("status")),
            error=str(item["error"]) if item.get("error") else None,
        ))
    return transcript


def resolve_model(arg: str) -> str:
    normalized = arg.strip().lower()
    if normalized.isdigit():
        from .tui_codex_metadata import get_codex_models

        index = int(normalized) - 1
        models = get_codex_models()
        if 0 <= index < len(models):
            return models[index].model
    return arg.strip()


def resolve_reasoning(arg: str) -> str | None:
    normalized = arg.strip().lower()
    if normalized in REASONING_SHORTCUTS:
        return REASONING_SHORTCUTS[normalized]
    if normalized in REASONING_EFFORTS:
        return normalized
    if normalized in {"extra-high", "extra_high"}:
        return "xhigh"
    return None
