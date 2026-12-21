"""OpenAI-compatible client for an already-running loopback llama-server."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from .compatible_provider import OpenAICompatibleToolCallingProvider, read_value, validate_endpoint

DEFAULT_LLAMACPP_URL = "http://127.0.0.1:9931/v1"
LLAMACPP_KEY_ENV = "MTP_LLAMA_CPP_API_KEY"

_TOKEN_COUNTS = {
    "prompt_n": "prefill_tokens",
    "cache_n": "cached_prompt_tokens",
    "predicted_n": "decode_tokens",
}
_TIMING_MEASUREMENTS = {
    "prompt_ms": "prefill_ms",
    "prompt_per_second": "prefill_tokens_per_second",
    "predicted_ms": "decode_ms",
    "predicted_per_second": "decode_tokens_per_second",
}


def _text_timings(raw: Any) -> dict[str, int | float] | None:
    if not isinstance(raw, dict):
        return None
    result: dict[str, int | float] = {}
    # Keep only bounded numeric fields. In particular, do not echo opaque
    # server data and do not turn missing measurements into zeroes.
    limit = 2**31 - 1
    for key, name in _TOKEN_COUNTS.items():
        value = raw.get(key)
        if type(value) is int and 0 <= value <= limit:
            result[name] = value
    for key, name in _TIMING_MEASUREMENTS.items():
        value = raw.get(key)
        if type(value) in (int, float) and 0 <= value <= limit:
            result[name] = round(value, 3)
    return result or None


def validate_llamacpp_endpoint(url: str) -> str:
    url = validate_endpoint(url)
    parts = urlsplit(url)
    literal = "[::1]" if parts.hostname == "::1" else "127.0.0.1"
    authority = literal if parts.port is None else f"{literal}:{parts.port}"
    if parts.netloc != authority or parts.path != "/v1":
        raise ValueError("Use an HTTP(S) literal loopback llama-server URL ending in /v1.")
    return url


class LlamaCppToolCallingProvider(OpenAICompatibleToolCallingProvider):
    """Connect to a local server without launching it or selecting a model."""

    def __init__(
        self,
        *,
        model: str,
        base_url: str = DEFAULT_LLAMACPP_URL,
        api_key: str | None = None,
        **kwargs: Any,
    ) -> None:
        if api_key is not None and (
            not isinstance(api_key, str)
            or not api_key.strip()
            or any(ord(c) < 32 or ord(c) > 126 for c in api_key)
        ):
            raise ValueError("Use a nonempty llama-server API key without control characters.")
        self._keyless = api_key is None
        kwargs.setdefault("stream_include_usage", False)
        super().__init__(
            model=model,
            base_url=validate_llamacpp_endpoint(base_url),
            api_key=api_key,
            provider_name="llamacpp",
            **kwargs,
        )

    def _build_sdk_client(self, api_key, timeout, *, asynchronous):
        from openai import Omit

        if asynchronous:
            from openai import AsyncOpenAI as Client
            from openai import DefaultAsyncHttpxClient as Transport
        else:
            from openai import OpenAI as Client
            from openai import DefaultHttpxClient as Transport

        headers = {"OpenAI-Organization": Omit(), "OpenAI-Project": Omit()}
        if api_key is None:
            # The SDK expects a credential at construction. Explicitly omit
            # Authorization on the wire so neither a placeholder nor an SDK
            # environment credential is sent to a keyless server.
            headers["Authorization"] = Omit()
        transport = Transport(trust_env=False, follow_redirects=False)
        return Client(
            base_url=self.base_url,
            api_key=api_key if api_key is not None else "mtp-loopback",
            timeout=timeout,
            max_retries=0,
            default_headers=headers,
            http_client=transport,
        )

    def close(self) -> None:
        """Close the owned synchronous client. Use aclose() with native_async."""
        if self._owns_client:
            self._client.close()

    def complete_text(self, prompt: str) -> str:
        """Return one completed text reply without accepting or interpreting tool calls."""
        text, _ = self._complete_text_reply(prompt)
        return text

    def complete_text_with_timings(self, prompt: str) -> tuple[str, dict[str, int | float] | None]:
        """Return a completed reply and optional numeric llama-server timings."""
        text, response = self._complete_text_reply(prompt)
        return text, _text_timings(read_value(response, "timings"))

    def _complete_text_reply(self, prompt: str) -> tuple[str, Any]:
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("A nonempty text prompt is required.")
        request = self._request([{"role": "user", "content": prompt}], [])
        response, _ = self._create_with_raw_headers(request)
        choices = read_value(response, "choices") or []
        if len(choices) != 1 or read_value(choices[0], "finish_reason") != "stop":
            raise ValueError("llama-server did not return a complete text reply.")
        message = read_value(choices[0], "message")
        text = read_value(message, "content")
        if (read_value(message, "role") != "assistant" or read_value(message, "tool_calls")
                or read_value(message, "function_call") or read_value(message, "audio")
                or not isinstance(text, str) or not text.strip()):
            raise ValueError("llama-server returned a non-text or tool reply.")
        return text, response

    def _request(self, messages, tools, *, stream=False):
        request = super()._request(messages, tools, stream=stream)
        if self._keyless and (self._owns_client or self._owns_async_client):
            from openai import Omit

            # Some SDK releases validate explicit omissions from the
            # per-request custom headers, not from default_headers.
            request["extra_headers"] = {"Authorization": Omit()}
        return request
