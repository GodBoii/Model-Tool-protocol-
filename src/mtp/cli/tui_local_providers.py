"""
Local Provider Management for MTP TUI

This module handles discovery, configuration, and management of local LLM providers
(Ollama, LMStudio) that can run on localhost or remote servers.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from http.client import HTTPException
from typing import Any, Literal
from urllib.error import HTTPError
from urllib.parse import urlsplit

from .catalog_http import _request_json


# ── Provider Type Classification ─────────────────────────────────────────────

LOCAL_CAPABLE_PROVIDERS = {"ollama", "lmstudio"}
LOOPBACK_CATALOG_ROOTS = {"ollama": "", "lmstudio": "/v1"}
CLOUD_ONLY_PROVIDERS = {
    "azure_openai", "xai", "bedrock", "vertex",
    "huggingface", "deepinfra", "dashscope", "nvidia_nim", "digitalocean", "openai_responses", "xiaomi",
    "openai", "groq", "claude", "gemini", "openrouter",
    "mistral", "cohere", "sambanova", "cerebras", "deepseek",
    "togetherai", "fireworksai",
}

DeploymentType = Literal["local", "cloud"]


def is_local_capable_provider(provider_name: str) -> bool:
    """Check if provider supports local deployment."""
    return provider_name.lower() in LOCAL_CAPABLE_PROVIDERS


def is_cloud_only_provider(provider_name: str) -> bool:
    """Check if provider only supports cloud deployment."""
    return provider_name.lower() in CLOUD_ONLY_PROVIDERS


# ── Default Endpoints ─────────────────────────────────────────────────────────

DEFAULT_LOCAL_ENDPOINTS: dict[str, str] = {
    "ollama": "http://localhost:11434",
    "lmstudio": "http://127.0.0.1:1234/v1",
}


def get_default_endpoint(provider_name: str, deployment_type: DeploymentType) -> str:
    """Get default endpoint for a provider based on deployment type."""
    if deployment_type == "local":
        return DEFAULT_LOCAL_ENDPOINTS.get(provider_name, "http://localhost:8000")
    # Cloud endpoints would be provider-specific
    return ""


# ── Model Discovery ───────────────────────────────────────────────────────────

@dataclass
class DiscoveredModel:
    """Represents a discovered model from a local provider."""
    name: str
    size: str | None = None
    modified: str | None = None
    family: str | None = None
    parameter_size: str | None = None
    quantization: str | None = None


@dataclass
class DiscoveryResult:
    """Result of model discovery operation."""
    success: bool
    models: list[DiscoveredModel]
    error_message: str | None = None
    endpoint: str | None = None


def _local_catalog(base_url: str, suffix: str, field: str, timeout: int, *, direct: bool) -> list:
    parts = urlsplit(base_url)
    if (parts.scheme not in {"http", "https"} or not parts.hostname or
            parts.username is not None or parts.password is not None or parts.query or parts.fragment):
        raise ValueError("Expected an HTTP(S) server URL without embedded credentials or query.")
    payload = _request_json(
        base_url.rstrip("/") + suffix, {"Accept": "application/json"}, timeout, direct=direct,
    )
    if not isinstance(payload, dict) or not isinstance(payload.get(field), list):
        raise ValueError("Expected a model list.")
    return payload[field]


def _model_name(row: Any, field: str) -> str:
    name = row.get(field) if isinstance(row, dict) else None
    if not isinstance(name, str) or not name.strip() or not name.isprintable():
        raise ValueError("Expected a nonempty model ID.")
    return name


def _ollama_model(row: dict[str, Any]) -> DiscoveredModel:
    name = _model_name(row, "name")
    details = row.get("details")
    details = details if isinstance(details, dict) else {}
    size = row.get("size")
    modified = row.get("modified_at")
    if isinstance(modified, str) and modified:
        try:
            modified = datetime.fromisoformat(modified.replace("Z", "+00:00")).strftime("%Y-%m-%d %H:%M")
        except ValueError:
            pass
    return DiscoveredModel(
        name=name,
        size=_format_bytes(size) if type(size) is int and size > 0 else None,
        modified=modified if isinstance(modified, str) else None,
        family=details.get("family"),
        parameter_size=details.get("parameter_size"),
        quantization=details.get("quantization_level"),
    )


def _local_discovery(provider: str, base_url: str, timeout: int, *, direct: bool = False) -> DiscoveryResult:
    # Listing models is a metadata GET: no inference client, credentials, or model load.
    try:
        if provider == "ollama":
            rows = _local_catalog(base_url, "/api/tags", "models", timeout, direct=direct)
            models = [_ollama_model(row) for row in rows]
        else:
            rows = _local_catalog(base_url, "/models", "data", timeout, direct=direct)
            models = [DiscoveredModel(name=_model_name(row, "id")) for row in rows]
    except HTTPError as exc:
        # Response bodies and endpoint URLs may contain sensitive provider details.
        exc.close()
        error = f"The model list request returned HTTP {exc.code}."
    except (OSError, HTTPException):
        error = "Could not reach the model server. Check the endpoint and try again."
    except (ValueError, TypeError):
        error = "Invalid model catalog or server endpoint."
    else:
        return DiscoveryResult(True, models, endpoint=base_url.rstrip("/"))
    return DiscoveryResult(False, [], error_message=error, endpoint=base_url)


def discover_loopback_models(provider: str, base_url: str, timeout: int) -> DiscoveryResult:
    """List models at a caller-selected literal loopback endpoint, without settings."""
    from ..providers.endpoints import has_literal_loopback_route, validate_endpoint

    path = LOOPBACK_CATALOG_ROOTS.get(provider)
    if path is None:
        return DiscoveryResult(False, [], error_message="Provider does not accept a loopback override.")
    try:
        endpoint = validate_endpoint(base_url)
    except ValueError:
        endpoint = None
    if endpoint is not None and has_literal_loopback_route(endpoint, path=path):
        return _local_discovery(provider, endpoint, timeout, direct=True)
    route = "ending in /v1" if path else "without a path"
    error = f"Use an HTTP(S) literal loopback {provider} URL {route}."
    return DiscoveryResult(False, [], error_message=error)


def discover_ollama_models(base_url: str, timeout: int = 5) -> DiscoveryResult:
    """Read an Ollama server's installed model tags and display metadata."""
    return _local_discovery("ollama", base_url, timeout)


def discover_lmstudio_models(base_url: str, timeout: int = 5) -> DiscoveryResult:
    """Read the LM Studio server's OpenAI-compatible model list."""
    return _local_discovery("lmstudio", base_url, timeout)


def discover_models(provider_name: str, base_url: str, timeout: int = 5) -> DiscoveryResult:
    """
    Discover models from a local provider.
    
    Args:
        provider_name: Provider name ("ollama" or "lmstudio")
        base_url: Server URL
        timeout: Request timeout in seconds
    
    Returns:
        DiscoveryResult with discovered models or error
    """
    provider_name = provider_name.lower()
    
    if provider_name == "ollama":
        return discover_ollama_models(base_url, timeout)
    elif provider_name == "lmstudio":
        return discover_lmstudio_models(base_url, timeout)
    else:
        return DiscoveryResult(
            success=False,
            models=[],
            error_message=f"Unknown local provider: {provider_name}",
        )


# ── Connection Health Checks ──────────────────────────────────────────────────

@dataclass
class HealthCheckResult:
    """Result of provider health check."""
    is_healthy: bool
    message: str
    endpoint: str
    model_count: int = 0


def check_ollama_health(base_url: str, timeout: int = 3) -> HealthCheckResult:
    """Check if Ollama server is healthy and reachable."""
    discovery = discover_ollama_models(base_url, timeout)
    
    if discovery.success:
        model_count = len(discovery.models)
        if model_count > 0:
            return HealthCheckResult(
                is_healthy=True,
                message=f"Connected ({model_count} models available)",
                endpoint=base_url,
                model_count=model_count,
            )
        else:
            return HealthCheckResult(
                is_healthy=False,
                message="Server running but no models pulled",
                endpoint=base_url,
                model_count=0,
            )
    else:
        return HealthCheckResult(
            is_healthy=False,
            message=discovery.error_message or "Connection failed",
            endpoint=base_url,
            model_count=0,
        )


def check_lmstudio_health(base_url: str, timeout: int = 3) -> HealthCheckResult:
    """Check if LM Studio server is healthy and reachable."""
    discovery = discover_lmstudio_models(base_url, timeout)
    
    if discovery.success:
        model_count = len(discovery.models)
        if model_count > 0:
            return HealthCheckResult(
                is_healthy=True,
                message=f"Connected ({model_count} models loaded)",
                endpoint=base_url,
                model_count=model_count,
            )
        else:
            return HealthCheckResult(
                is_healthy=False,
                message="Server running but no models loaded",
                endpoint=base_url,
                model_count=0,
            )
    else:
        return HealthCheckResult(
            is_healthy=False,
            message=discovery.error_message or "Connection failed",
            endpoint=base_url,
            model_count=0,
        )


def check_provider_health(provider_name: str, base_url: str, timeout: int = 3) -> HealthCheckResult:
    """Check health of a local provider."""
    provider_name = provider_name.lower()
    
    if provider_name == "ollama":
        return check_ollama_health(base_url, timeout)
    elif provider_name == "lmstudio":
        return check_lmstudio_health(base_url, timeout)
    else:
        return HealthCheckResult(
            is_healthy=False,
            message=f"Unknown provider: {provider_name}",
            endpoint=base_url,
            model_count=0,
        )


# ── Utility Functions ─────────────────────────────────────────────────────────

def _format_bytes(size_bytes: int) -> str:
    """Format bytes to human-readable size."""
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if size_bytes < 1024.0:
            return f"{size_bytes:.1f}{unit}"
        size_bytes /= 1024.0
    return f"{size_bytes:.1f}PB"


# ── Setup Instructions ────────────────────────────────────────────────────────

SETUP_INSTRUCTIONS: dict[str, list[str]] = {
    "ollama": [
        "1. Install Ollama from: https://ollama.com",
        "2. Start Ollama service (usually starts automatically)",
        "3. Pull a model: ollama pull llama3.2:3b",
        "4. Verify: ollama list",
    ],
    "lmstudio": [
        "1. Download LM Studio from: https://lmstudio.ai",
        "2. Install and launch the desktop app",
        "3. Download a model from the model browser",
        "4. Load the model (click the model in 'My Models')",
        "5. Enable local server: Developer → Local Server → Start",
    ],
}


def get_setup_instructions(provider_name: str) -> list[str]:
    """Get setup instructions for a provider."""
    return SETUP_INSTRUCTIONS.get(provider_name.lower(), [])
