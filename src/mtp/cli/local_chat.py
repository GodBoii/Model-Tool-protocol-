"""Opt-in local text generation. No agents, settings, tools or session stores."""

from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
import sys
from time import perf_counter
from typing import TYPE_CHECKING
import unicodedata

if TYPE_CHECKING:
    from ..providers.llamacpp_provider import LlamaCppToolCallingProvider

_MAX_PROMPT_BYTES = 64 * 1024


def _prompt(args: argparse.Namespace) -> str:
    if args.stdin:
        source = getattr(sys.stdin, "buffer", sys.stdin)
        value = source.read(_MAX_PROMPT_BYTES + 1)
    else:
        value = args.prompt
    raw = value if isinstance(value, bytes) else value.encode("utf-8")
    if len(raw) > _MAX_PROMPT_BYTES:
        raise ValueError("Prompt exceeds the 64 KiB limit.")
    text = raw.decode("utf-8")
    if not text.strip():
        raise ValueError("Prompt must contain non-whitespace text.")
    return text


def _display(text: str) -> str:
    # Keep normal Unicode, tabs and newlines. Never pass model-generated terminal
    # controls (including ESC/OSC) or bidi overrides through the console.
    if text.isascii() and text.isprintable():
        return text
    return "".join(
        ascii(c)[1:-1] if (c not in "\t\n" and unicodedata.category(c) == "Cc")
        or unicodedata.bidirectional(c) in {"RLO", "LRO", "RLE", "LRE", "PDF", "RLI", "LRI", "FSI", "PDI"} else c
        for c in text
    )


def _is_timeout(error: Exception) -> bool:
    if isinstance(error, TimeoutError):
        return True
    try:
        from openai import APITimeoutError
    except ImportError:
        return False
    return isinstance(error, APITimeoutError)


def _write_stream(provider: LlamaCppToolCallingProvider, prompt: str, *, jsonl: bool, timings: bool) -> dict | None:
    started = perf_counter() if timings else None
    first_ms = None

    def emit(text: str) -> None:
        nonlocal first_ms
        if started is not None and first_ms is None:
            first_ms = round((perf_counter() - started) * 1000, 3)
        if jsonl:
            print(json.dumps({"type": "text", "text": text}, separators=(",", ":")), flush=True)
        else:
            print(_display(text), end="", flush=True)

    server_timings = provider.stream_text(prompt, on_text=emit)
    if started is None:
        return None
    return {
        "client_elapsed_ms": round((perf_counter() - started) * 1000, 3),
        "client_first_text_ms": first_ms,
        "server": server_timings,
    }


def run_local_chat(args: argparse.Namespace) -> int:
    if args.stream and args.format == "json":
        print("--stream needs text or jsonl output; json requires a complete reply.", file=sys.stderr)
        return 1
    streaming = args.stream or args.format == "jsonl"

    from ..providers.llamacpp_provider import DEFAULT_LLAMACPP_URL, LLAMACPP_KEY_ENV, validate_llamacpp_endpoint

    if not args.model.strip() or any(unicodedata.category(c) == "Cc" for c in args.model):
        print("Provide an explicit nonempty model ID without control characters.", file=sys.stderr)
        return 1
    if not 1 <= args.max_tokens <= 4096:
        print("Choose a token budget from 1 to 4096.", file=sys.stderr)
        return 1
    if not 1 <= args.timeout_seconds <= 600:
        print("Choose a timeout from 1 to 600 seconds.", file=sys.stderr)
        return 1
    try:
        endpoint = validate_llamacpp_endpoint(DEFAULT_LLAMACPP_URL if args.base_url is None else args.base_url)
    except ValueError:
        print("Use an http(s) URL for literal 127.0.0.1 or [::1] ending in /v1.", file=sys.stderr)
        return 1
    if os.environ.get("OPENAI_LOG", "").lower() in {"debug", "trace"}:
        print("Disable OpenAI SDK debug logging before sending a local prompt.", file=sys.stderr)
        return 1
    try:
        prompt = _prompt(args)
    except UnicodeError:
        print("The prompt must be valid UTF-8.", file=sys.stderr)
        return 1
    except OSError:
        print("Cannot read the prompt.", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    report = None
    try:
        from ..providers import LlamaCpp

        with closing(LlamaCpp(
            model=args.model,
            base_url=endpoint,
            api_key=os.environ.get(LLAMACPP_KEY_ENV) or None,
            max_tokens=args.max_tokens,
            timeout_seconds=args.timeout_seconds,
        )) as provider:
            if streaming:
                report = _write_stream(provider, prompt, jsonl=args.format == "jsonl", timings=args.timings)
            elif args.timings:
                started = perf_counter()
                reply, server_timings = provider.complete_text_with_timings(prompt)
                report = {
                    "client_elapsed_ms": round((perf_counter() - started) * 1000, 3),
                    "server": server_timings,
                }
            else:
                reply = provider.complete_text(prompt)
    except ImportError:
        print('Install the local provider extra: python -m pip install "mtpx[llamacpp]".', file=sys.stderr)
        return 1
    except Exception as exc:
        if isinstance(exc, BrokenPipeError):
            raise
        # Transport exceptions can contain the full body, prompt or credentials.
        status = getattr(exc, "status_code", None)
        if _is_timeout(exc):
            print("Local llama-server timed out. Try a higher --timeout-seconds or a lower --max-tokens.",
                  file=sys.stderr)
        elif type(status) is int and 100 <= status < 600:
            print(f"Local llama-server returned HTTP {status}; no reply was printed.", file=sys.stderr)
        else:
            print("Local chat failed. Check the server, model and token budget. A complete text-only reply is required.",
                  file=sys.stderr)
        if streaming:
            print("Discard any partial streamed output.", file=sys.stderr)
        return 1
    if streaming:
        print('{"type":"done"}' if args.format == "jsonl" else "", flush=True)
    elif args.format == "json":
        print(json.dumps({"text": reply}, separators=(",", ":")))
    else:
        print(_display(reply))
    if report is not None:
        print(json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False), file=sys.stderr)
    return 0
