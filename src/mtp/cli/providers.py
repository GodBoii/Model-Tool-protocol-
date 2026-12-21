from __future__ import annotations

from dataclasses import dataclass
from importlib.machinery import PathFinder
from typing import Any


@dataclass(frozen=True, slots=True)
class ProviderInfo:
    name: str
    alias: str
    class_name: str
    sdk_module: str | None
    env_var: str | None
    notes: str = ""

    @property
    def install_extra(self) -> str | None:
        return self.name.replace("_", "-") if self.sdk_module else None

    def sdk_installed(self) -> bool | None:
        if self.sdk_module is None:
            return None
        # Checking a dotted name with importlib.util.find_spec would import
        # the parent package. Walk each namespace without importing SDK code.
        parts = self.sdk_module.split(".")
        search_path = None
        for index, _ in enumerate(parts):
            spec = PathFinder.find_spec(".".join(parts[: index + 1]), search_path)
            if spec is None:
                return False
            search_path = spec.submodule_search_locations
            if index < len(parts) - 1 and search_path is None:
                return False
        return True


PROVIDERS: list[ProviderInfo] = [
    ProviderInfo("azure_openai", "AzureOpenAI", "AzureOpenAIResponsesToolCallingProvider", "openai", "AZURE_OPENAI_API_KEY", "Explicit Azure deployment and endpoint; Entra credentials supported"),
    ProviderInfo("xai", "XAI", "XAIResponsesToolCallingProvider", "openai", "XAI_API_KEY", "Explicit Responses model"),
    ProviderInfo("bedrock", "Bedrock", "BedrockConverseToolCallingProvider", "boto3", None, "AWS credential chain; explicit region and model"),
    ProviderInfo("vertex", "Vertex", "VertexGeminiToolCallingProvider", "google.genai", None, "Google ADC; explicit project/location/model"),
    ProviderInfo("huggingface", "HuggingFace", "HuggingFaceToolCallingProvider", "openai", "HF_TOKEN"),
    ProviderInfo("deepinfra", "DeepInfra", "DeepInfraToolCallingProvider", "openai", "DEEPINFRA_API_KEY"),
    ProviderInfo("digitalocean", "DigitalOcean", "DigitalOceanToolCallingProvider", "openai", "DIGITALOCEAN_MODEL_ACCESS_KEY"),
    ProviderInfo("nvidia_nim", "NvidiaNim", "NvidiaNimToolCallingProvider", "openai", "NVIDIA_API_KEY"),
    ProviderInfo("dashscope", "DashScope", "DashScopeToolCallingProvider", "openai", "DASHSCOPE_API_KEY"),
    ProviderInfo("openai_responses", "OpenAIResponses", "OpenAIResponsesToolCallingProvider", "openai", "OPENAI_API_KEY"),
    ProviderInfo("mock", "MockPlannerProvider", "MockPlannerProvider", None, None, "local deterministic planner"),
    ProviderInfo("groq", "Groq", "GroqToolCallingProvider", "groq", "GROQ_API_KEY"),
    ProviderInfo("openai", "OpenAI", "OpenAIToolCallingProvider", "openai", "OPENAI_API_KEY"),
    ProviderInfo("openrouter", "OpenRouter", "OpenRouterToolCallingProvider", "openai", "OPENROUTER_API_KEY"),
    ProviderInfo("anthropic", "Anthropic", "AnthropicToolCallingProvider", "anthropic", "ANTHROPIC_API_KEY"),
    ProviderInfo("gemini", "Gemini", "GeminiToolCallingProvider", "google.genai", "GEMINI_API_KEY"),
    ProviderInfo("sambanova", "SambaNova", "SambaNovaToolCallingProvider", "openai", "SAMBANOVA_API_KEY"),
    ProviderInfo("cerebras", "Cerebras", "CerebrasToolCallingProvider", "cerebras.cloud.sdk", "CEREBRAS_API_KEY"),
    ProviderInfo("deepseek", "DeepSeek", "DeepSeekToolCallingProvider", "openai", "DEEPSEEK_API_KEY"),
    ProviderInfo("mistral", "Mistral", "MistralToolCallingProvider", "mistralai", "MISTRAL_API_KEY"),
    ProviderInfo("cohere", "Cohere", "CohereToolCallingProvider", "cohere", "COHERE_API_KEY"),
    ProviderInfo("togetherai", "TogetherAI", "TogetherAIToolCallingProvider", "openai", "TOGETHER_API_KEY"),
    ProviderInfo("fireworksai", "FireworksAI", "FireworksAIToolCallingProvider", "openai", "FIREWORKS_API_KEY"),
    ProviderInfo("xiaomi", "Xiaomi", "XiaomiToolCallingProvider", "openai", "MIMO_API_KEY", "MiMo OpenAI-compatible Token Plan endpoint"),
    ProviderInfo("ollama", "Ollama", "OllamaToolCallingProvider", "ollama", None, "local inference (localhost:11434)"),
    ProviderInfo("llamacpp", "LlamaCpp", "LlamaCppToolCallingProvider", "openai", "MTP_LLAMA_CPP_API_KEY", "An already-running local server; explicit model ID"),
    ProviderInfo("lmstudio", "LMStudio", "LMStudioToolCallingProvider", "openai", None, "local inference (localhost:1234)"),
]


_CLI_ALIASES = {"llama.cpp": "llamacpp", "llama-server": "llamacpp", "claude": "anthropic", "together": "togetherai", "fireworks": "fireworksai"}


def provider_aliases(info: ProviderInfo) -> tuple[str, ...]:
    choices = [info.alias, info.class_name, info.install_extra]
    choices.extend(alias for alias, name in _CLI_ALIASES.items() if name == info.name)
    return tuple(dict.fromkeys(alias for alias in choices if alias and alias.lower() != info.name))


def get_provider(name_or_alias: str) -> ProviderInfo | None:
    needle = name_or_alias.strip().lower()
    for info in PROVIDERS:
        if needle == info.name or any(needle == alias.lower() for alias in provider_aliases(info)):
            return info
    return None


def describe_provider(name: str) -> dict[str, Any] | None:
    """Static provider setup metadata; never open settings or load an SDK."""
    from .tui_local_providers import LOCAL_CAPABLE_PROVIDERS
    from .tui_model_catalog import MODEL_ENDPOINTS
    from .tui_provider_factory import SUPPORTED_TUI_PROVIDERS

    if name.strip().lower() == "codex":
        return {
            "name": "codex",
            "label": "Codex",
            "class": None,
            "aliases": [],
            "install_extra": None,
            "sdk_module": None,
            "sdk_installed": None,
            "env_var": None,
            "tui_backend": "codex",
            "model_discovery": "external",
            "notes": "TUI bridge; models and authentication are managed by the external Codex CLI.",
        }
    info = get_provider(name)
    if info is None:
        return None

    backend = "claude" if info.name == "anthropic" else info.name
    if backend in MODEL_ENDPOINTS:
        discovery = "provider_api"
    elif backend in LOCAL_CAPABLE_PROVIDERS or backend == "llamacpp":
        discovery = "configured_server"
    elif backend in SUPPORTED_TUI_PROVIDERS:
        discovery = "manual"
    else:
        discovery = "none"
    return {
        "name": info.name,
        "label": info.alias,
        "class": info.class_name,
        "aliases": list(provider_aliases(info)),
        "install_extra": info.install_extra,
        "sdk_module": info.sdk_module,
        "sdk_installed": info.sdk_installed(),
        "env_var": info.env_var,
        "tui_backend": backend if backend in SUPPORTED_TUI_PROVIDERS else None,
        "model_discovery": discovery,
        "notes": info.notes,
    }


def list_providers() -> list[ProviderInfo]:
    return list(PROVIDERS)


def providers_as_rows() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for info in PROVIDERS:
        sdk_installed = info.sdk_installed()
        sdk_status = "-"
        if sdk_installed is True:
            sdk_status = "installed"
        elif sdk_installed is False:
            sdk_status = "missing"
        rows.append(
            {
                "name": info.name,
                "alias": info.alias,
                "class": info.class_name,
                "sdk": info.sdk_module or "-",
                "sdk_status": sdk_status,
                "env": info.env_var or "-",
                "notes": info.notes,
            }
        )
    return rows
