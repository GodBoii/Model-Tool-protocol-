"""Read-only model metadata for an already-running loopback llama-server."""

from __future__ import annotations

from dataclasses import dataclass
from http.client import HTTPException
from urllib.error import HTTPError

from ..providers.llamacpp_provider import DEFAULT_LLAMACPP_URL, validate_llamacpp_endpoint
from .catalog_http import _request_json


@dataclass(frozen=True, slots=True)
class LlamaCppModelMetadata:
    status: str | None = None
    input_modalities: tuple[str, ...] | None = None
    output_modalities: tuple[str, ...] | None = None


_KNOWN_MODALITIES = {"text", "image", "audio", "video", "decisions"}


def _modalities(value: object) -> tuple[str, ...] | None:
    if not isinstance(value, list):
        return None
    if not value:
        return ()
    known = tuple(dict.fromkeys(
        item for item in value if isinstance(item, str) and item in _KNOWN_MODALITIES
    ))
    return known or None


def list_llamacpp_models(
    base_url: str = DEFAULT_LLAMACPP_URL, *, api_key: str | None = None, timeout: float = 8,
) -> tuple[dict[str, LlamaCppModelMetadata], str | None]:
    """Fetch /v1/models only. Pass no query (the reload query can unload models)."""
    try:
        endpoint = validate_llamacpp_endpoint(base_url)
        headers = {"Accept": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        payload = _request_json(endpoint + "/models", headers, timeout, direct=True)
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise ValueError("Expected a model list.")
        models: dict[str, LlamaCppModelMetadata] = {}
        for row in payload["data"]:
            if not isinstance(row, dict):
                continue
            model = row.get("id")
            if not isinstance(model, str) or not model.strip() or len(model) > 2048 or not model.isprintable():
                continue
            status = row.get("status")
            status = status.get("value") if isinstance(status, dict) else None
            if status not in ("loaded", "unloaded", "sleeping", "loading", "downloading", "incomplete"):
                status = None
            architecture = row.get("architecture")
            if not isinstance(architecture, dict):
                architecture = {}
            # The model id is the route. Do not expose paths, argv, resource
            # locations, process identifiers or other router-specific fields.
            models.setdefault(model, LlamaCppModelMetadata(
                status,
                _modalities(architecture.get("input_modalities")),
                _modalities(architecture.get("output_modalities")),
            ))
        return models, None
    except HTTPError as exc:
        exc.close()
        return {}, f"The llama-server model list returned HTTP {exc.code}."
    except (OSError, HTTPException):
        return {}, "Could not reach llama-server on loopback."
    except (TypeError, ValueError):
        return {}, "Invalid loopback llama-server URL, credential, or model catalog."
