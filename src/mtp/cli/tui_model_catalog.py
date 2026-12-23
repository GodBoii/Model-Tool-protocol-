"""Read provider model catalogs. Never send an inference request or build an agent."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import time
from typing import Any, Literal
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from .catalog_http import _request_json

from .tui_local_providers import DiscoveryResult, discover_loopback_models, discover_models
from .tui_settings import ensure_provider_entry, provider_api_key

# These catalogs never need an API key or a configured server URL.
PUBLIC_CATALOGS = frozenset({"nvidia_nim"})

# Metadata endpoints only. Fireworks lists its public publisher account; private
# account model IDs can always be entered manually.
MODEL_ENDPOINTS = {
    "digitalocean": "https://inference.do-ai.run/v1/models",
    "nvidia_nim": "https://integrate.api.nvidia.com/v1/models",
    "huggingface":"https://router.huggingface.co/v1/models",
    "deepinfra":"https://api.deepinfra.com/v1/openai/models",
    "dashscope":"https://dashscope-intl.aliyuncs.com/compatible-mode/v1/models",
    "openai_responses":"https://api.openai.com/v1/models",
    "groq": "https://api.groq.com/openai/v1/models",
    "openai": "https://api.openai.com/v1/models",
    "openrouter": "https://openrouter.ai/api/v1/models",
    "claude": "https://api.anthropic.com/v1/models?limit=1000",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000",
    "mistral": "https://api.mistral.ai/v1/models",
    "cohere": "https://api.cohere.com/v1/models?endpoint=chat&page_size=1000",
    "deepseek": "https://api.deepseek.com/models",
    "togetherai": "https://api.together.xyz/v1/models",
    "cerebras": "https://api.cerebras.ai/v1/models",
    "sambanova": "https://api.sambanova.ai/v1/models",
    "fireworksai": "https://api.fireworks.ai/v1/accounts/fireworks/models?pageSize=1000",
    "xiaomi": "https://token-plan-ams.xiaomimimo.com/v1/models",
}


CapabilityStatus = Literal["supported", "unsupported", "unknown"]


@dataclass(frozen=True, slots=True)
class ModelCapability:
    id: str
    chat_completions: CapabilityStatus = "unknown"
    function_calling: CapabilityStatus = "unknown"


@dataclass(frozen=True, slots=True)
class ModelCatalog:
    models: tuple[str, ...] = ()
    source: str = ""
    fetched_at: str | None = None
    error: str | None = None
    capabilities: tuple[ModelCapability, ...] = ()


def _model_rows(payload: Any) -> list[dict[str, Any]]:
    """Extract candidate rows without interpreting provider capabilities."""
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        rows = payload.get("data", payload.get("models"))
    else:
        rows = None
    if not isinstance(rows, list):
        raise ValueError("Invalid model catalog")
    return [
        row for row in rows
        if isinstance(row, dict)
        and row.get("active") is not False
        and row.get("is_deprecated") is not True
    ]


def _model_id(row: dict[str, Any]) -> str | None:
    model = row.get("id") or row.get("name")
    if not isinstance(model, str) or not model or len(model) > 300 or any(c.isspace() or ord(c) < 32 for c in model):
        return None
    return model


def _advertised_status(flags: set[bool]) -> CapabilityStatus:
    if flags == {True}:
        return "supported"
    if flags == {False}:
        return "unsupported"
    return "unknown"


def _nvidia_capabilities(payload: Any, visible_ids: set[str]) -> tuple[ModelCapability, ...]:
    """Use only explicit metadata observed in the hosted NVIDIA API."""
    by_id: dict[str, tuple[set[bool], set[bool]]] = {}
    for row in _model_rows(payload):
        model = _model_id(row)
        if model is None:
            continue
        endpoints = row.get("supported_endpoints")
        endpoint_known = (
            isinstance(endpoints, list)
            and bool(endpoints)
            and all(isinstance(item, str) and item for item in endpoints)
        )
        chat = "/v1/chat/completions" in endpoints if endpoint_known else None
        if model not in visible_ids and chat is not False:
            continue
        chats, tools = by_id.setdefault(model, (set(), set()))
        if chat is not None:
            chats.add(chat)
        supports_tools = row.get("supports_tools")
        if type(supports_tools) is bool:
            tools.add(supports_tools)
    return tuple(
        ModelCapability(model, _advertised_status(chats), _advertised_status(tools))
        for model, (chats, tools) in sorted(by_id.items())
    )


def _model_ids(provider: str, payload: Any) -> list[str]:
    ids: list[str] = []
    for row in _model_rows(payload):
        if provider == "nvidia_nim":
            endpoints = row.get("supported_endpoints")
            # Some hosted rows identify dedicated API endpoints; omit those
            # that explicitly advertise only non-chat endpoints.
            if isinstance(endpoints, list) and endpoints and "/v1/chat/completions" not in endpoints:
                continue
        if provider == "cohere" and "chat" not in (row.get("endpoints") or ["chat"]):
            continue
        if provider == "gemini" and "generateContent" not in (row.get("supportedGenerationMethods") or []):
            continue
        capabilities = row.get("capabilities")
        if isinstance(capabilities, dict) and capabilities.get("completion_chat") is False:
            continue
        if row.get("type") in {"embedding", "image", "audio", "rerank"}:
            continue
        model = _model_id(row)
        if model is None:
            continue
        if provider == "gemini":
            model = model.removeprefix("models/")
        # These endpoints also return specialized models the chat TUI cannot use.
        if provider in {"groq", "openai", "openai_responses"} and any(word in model.lower() for word in (
            "whisper", "embedding", "tts", "orpheus", "transcribe", "realtime",
            "moderation", "safeguard", "prompt-guard", "dall-e", "gpt-image",
        )):
            continue
        if model not in ids:
            ids.append(model)
        if provider == "huggingface":
            for route in row.get("providers") or []:
                if not isinstance(route, dict) or route.get("status") != "live" or route.get("supports_tools") is False:
                    continue
                name = route.get("provider")
                if isinstance(name, str) and name and not any(c.isspace() for c in name):
                    routed = f"{model}:{name}"
                    if routed not in ids:
                        ids.append(routed)
    return ids


def _local_catalog_result(source: str, result: DiscoveryResult) -> ModelCatalog:
    names = tuple(dict.fromkeys(model.name for model in result.models))
    return ModelCatalog(names, source, datetime.now(timezone.utc).isoformat())


def discover_loopback_catalog(provider: str, endpoint: str, *, timeout: int = 8) -> ModelCatalog:
    source = f"{provider} model API"
    result = discover_loopback_models(provider, endpoint, timeout)
    if not result.success:
        return ModelCatalog(source=source, error=result.error_message or "Could not load local models.")
    return _local_catalog_result(source, result)


def discover_provider_models(provider: str, settings: dict[str, Any], *, timeout: float = 8) -> ModelCatalog:
    """Return a complete bounded catalog, or an error that contains no credentials."""
    source = f"{provider} model API"
    if provider in {"ollama", "lmstudio"}:
        entry = ensure_provider_entry(settings, provider)
        endpoint = entry.get("base_url")
        if not isinstance(endpoint, str) or not endpoint:
            return ModelCatalog(source=source, error="Configure the local server endpoint with /apikey first.")
        result = discover_models(provider, endpoint, timeout=max(1, int(timeout)))
        if not result.success:
            return ModelCatalog(source=source, error="Could not load local models. Check the server endpoint and retry.")
        return _local_catalog_result(source, result)
    endpoint = MODEL_ENDPOINTS.get(provider)
    if endpoint is None:
        return ModelCatalog(source=source, error="MTPX does not integrate model discovery for this provider. Enter a model ID manually.")
    # NVIDIA's hosted metadata catalog is public; don't read or send a key.
    key = None if provider in PUBLIC_CATALOGS else provider_api_key(settings, provider)
    if not key and provider not in PUBLIC_CATALOGS and provider != "openrouter":
        return ModelCatalog(source=source, error=f"Set a {provider} key to refresh models, or enter a model ID manually.")
    headers = {"Accept": "application/json", "User-Agent": "MTP-model-catalog"}
    if provider in {"huggingface", "deepinfra", "dashscope", "openai_responses"}:
        custom_url = ensure_provider_entry(settings, provider).get("base_url")
        if custom_url:
            from ..providers.endpoints import validate_endpoint
            try:
                endpoint = validate_endpoint(custom_url) + "/models"
            except ValueError:
                return ModelCatalog(source=source, error="Invalid provider endpoint. Fix it in provider setup.")
    if provider == "claude":
        headers.update({"x-api-key": key or "", "anthropic-version": "2023-06-01"})
    elif provider == "gemini":
        headers["x-goog-api-key"] = key or ""
    elif key:
        headers["Authorization"] = f"Bearer {key}"
    deadline = time.monotonic() + timeout
    models: list[str] = []
    url = endpoint
    cursors: set[str] = set()
    try:
        for _ in range(5):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            payload = _request_json(url, headers, remaining)
            models.extend(model for model in _model_ids(provider, payload) if model not in models)
            cursor = None
            parameter = ""
            if isinstance(payload, dict):
                if provider == "claude" and payload.get("has_more"):
                    cursor, parameter = payload.get("last_id"), "after_id"
                    if not cursor:
                        raise ValueError("Missing pagination cursor")
                elif provider == "gemini":
                    cursor, parameter = payload.get("nextPageToken"), "pageToken"
                elif provider == "cohere":
                    cursor, parameter = payload.get("next_page_token"), "page_token"
                elif provider == "fireworksai":
                    cursor, parameter = payload.get("nextPageToken"), "pageToken"
            if not cursor:
                capabilities = _nvidia_capabilities(payload, set(models)) if provider == "nvidia_nim" else ()
                return ModelCatalog(
                    tuple(models), source, datetime.now(timezone.utc).isoformat(),
                    capabilities=capabilities,
                )
            if not isinstance(cursor, str) or cursor in cursors:
                raise ValueError("Invalid pagination")
            cursors.add(cursor)
            url = endpoint + ("&" if "?" in endpoint else "?") + urlencode({parameter: cursor})
        return ModelCatalog(source=source, error="Catalog exceeds the page limit. Enter a model ID manually.")
    except HTTPError as exc:
        if exc.code in {401, 403, 498}:
            message = "The model API rejected access. Check the key or account permissions; cached and custom IDs remain available."
        elif exc.code == 429:
            message = "The model API is rate limited. Retry later or use a cached/custom model ID."
        else:
            message = f"Model discovery returned HTTP {exc.code}. Use a custom ID or retry later."
        return ModelCatalog(source=source, error=message)
    except (URLError, TimeoutError, OSError):
        return ModelCatalog(source=source, error="Could not reach the model API. Retry or enter a model ID manually.")
    except (ValueError, TypeError):
        return ModelCatalog(source=source, error="The model API returned an unreadable catalog. Enter a model ID manually.")


def cache_model_catalog(settings: dict[str, Any], provider: str, result: ModelCatalog) -> None:
    """Keep manually added IDs separate from an authoritative API snapshot."""
    if result.error:
        return
    entry = ensure_provider_entry(settings, provider)
    entry["discovered_models"] = list(result.models)
    entry["catalog_source"] = result.source
    entry["catalog_fetched_at"] = result.fetched_at
