"""Shared endpoint validation without importing an SDK or the agent runtime."""

from __future__ import annotations

import unicodedata
from urllib.parse import urlsplit


def validate_endpoint(url: str) -> str:
    if (
        not isinstance(url, str)
        or not url
        or any(
            char.isspace() or unicodedata.category(char) in {"Cc", "Cf"} for char in url
        )
        or "\\" in url
    ):
        raise ValueError(
            "base_url must be a nonempty URL without whitespace or controls."
        )
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("base_url contains an invalid host or port.") from exc
    if (
        parsed.scheme not in {"https", "http"}
        or not parsed.hostname
        or "@" in parsed.netloc
        or "%" in parsed.netloc
        or "?" in url
        or "#" in url
        or parsed.netloc.endswith(":")
        or port == 0
    ):
        raise ValueError(
            "base_url must be an HTTP(S) endpoint without credentials, query, or fragment."
        )
    if parsed.scheme == "http" and parsed.hostname not in {
        "localhost",
        "127.0.0.1",
        "::1",
    }:
        raise ValueError("Remote provider endpoints must use HTTPS.")
    return url.rstrip("/")


def has_literal_loopback_route(validated_url: str, *, path: str) -> bool:
    """Check the exact authority and route after validate_endpoint."""
    parts = urlsplit(validated_url)
    literal = "[::1]" if parts.hostname == "::1" else "127.0.0.1"
    authority = literal if parts.port is None else f"{literal}:{parts.port}"
    return parts.netloc == authority and parts.path == path


def azure_v1_endpoint(endpoint: str) -> str:
    validated = validate_endpoint(endpoint)
    parsed = urlsplit(validated)
    if parsed.path.rstrip("/") not in {"", "/openai/v1"}:
        raise ValueError(
            "Azure endpoint must be the resource root or its /openai/v1 endpoint."
        )
    return validated if parsed.path.rstrip("/") else validated + "/openai/v1"
