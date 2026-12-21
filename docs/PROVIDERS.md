# Providers

MTP supports both:
- short ergonomic aliases (Agno-style), for example `Groq`
- explicit provider class names, for example `GroqToolCallingProvider`

Both styles are equivalent.

## Install provider extras

Use official extras instead of remembering each SDK package:

```bash
pip install "mtpx[groq]"
pip install "mtpx[openai]"
pip install "mtpx[lmstudio]"
pip install "mtpx[ollama]"
pip install "mtpx[anthropic]"
pip install "mtpx[gemini]"
pip install "mtpx[cohere]"
pip install "mtpx[mistral]"
```

OpenAI-compatible provider families:

```bash
pip install "mtpx[openrouter]"
pip install "mtpx[sambanova]"
pip install "mtpx[cerebras]"
pip install "mtpx[deepseek]"
pip install "mtpx[togetherai]"
pip install "mtpx[fireworksai]"
pip install "mtpx[xiaomi]"
pip install "mtpx[azure-openai]"
pip install "mtpx[xai]"
pip install "mtpx[bedrock]"
pip install "mtpx[vertex]"
pip install "mtpx[huggingface]"
pip install "mtpx[deepinfra]"
pip install "mtpx[dashscope]"
pip install "mtpx[nvidia-nim]"
pip install "mtpx[digitalocean]"
```

See the [provider index](providers/README.md) for current defaults and setup instructions. The [compatible adapter](COMPATIBLE_PROVIDERS.md) accepts an explicit endpoint through the SDK. [OpenAI Responses](providers/OPENAI_RESPONSES.md) is opt-in through `OpenAIResponses` or `mtp tui --backend openai_responses`.

Install most provider SDKs at once:

```bash
pip install "mtpx[providers]"
```

## NVIDIA NIM (hosted)

**Pending requests:** Some hosted models document an [HTTP 202 pending result](https://docs.api.nvidia.com/nim/reference/nvidia-nemotron-3_5-super-vl-120b-a12b-infer).
MTPX does not support polling these jobs. A reply containing only a request ID
fails with a missing-choice or missing-stream-finish error, depending on the
run mode. Inspect the original request with NVIDIA before submitting another.

Install `mtpx[nvidia-nim]` and set `NVIDIA_API_KEY` to a key from the
[NVIDIA API Catalog](https://docs.api.nvidia.com/nim/docs/api-quickstart).
Use `from mtp.providers import NvidiaNim` and select a model, for example
`NvidiaNim(model="nvidia/nemotron-3.5-super-vl-120b-a12b")`. In the TUI, select it with
`mtp tui --backend nvidia_nim` and enter the model ID in provider setup.

This adapter sends Chat Completions to NVIDIA's hosted gateway. Tool calling
and optional request fields depend on the [selected model](https://docs.api.nvidia.com/nim/reference/llm-apis).
MTPX defaults to [Nemotron 3.5 Super VL](https://build.nvidia.com/nvidia/nemotron-3.5-super-vl-120b-a12b).
Stream usage requests are off by default. Use `mtp providers models nvidia_nim --refresh`
or the TUI model picker to read NVIDIA's
[public hosted model catalog](https://integrate.api.nvidia.com/v1/models)
without sending a key. The CLI's public refresh does not open provider settings.
Listed IDs do not guarantee chat support or access;
enter other model IDs manually as needed. For a self-hosted NIM endpoint,
configure the generic `OpenAICompatible` SDK adapter instead.

## DigitalOcean Serverless Inference

Install `mtpx[digitalocean]` and set `DIGITALOCEAN_MODEL_ACCESS_KEY` to a
[model access key](https://docs.digitalocean.com/products/inference/how-to/si-endpoints/).
Use `from mtp.providers import DigitalOcean`, then
`DigitalOcean(model="qwen3.8-max")`. Prefer a scoped model access
key over a full-access DigitalOcean control-plane token.

The adapter uses the [Chat Completions API](https://docs.digitalocean.com/reference/api/reference/serverless-inference/),
including streaming and model-dependent function tools. The
[DigitalOcean model inventory](https://docs.digitalocean.com/products/inference/details/models/)
lists `qwen3.8-max` for Serverless Inference with Chat Completions and tool calling.
Models that only
support the Responses API are not supported by this adapter. Launch
`mtp tui --backend digitalocean` to use the provider and open the model picker
to refresh IDs from the [Serverless Inference model catalog](https://docs.digitalocean.com/products/inference/how-to/retrieve-available-models/).
A listed ID is not a guarantee of Chat Completions or tools support; verify the
model's endpoints before using it.

## llama.cpp llama-server (local)

Install `mtpx[llamacpp]` and run your own llama-server. Pass an explicit model
ID from the server, never a hub name guessed by MTPX. A model ID can be a
filesystem path unless the server is configured with `--alias`:

```python
from mtp.providers import LlamaCpp

provider = LlamaCpp(model="my-local-alias")
```

The default is `http://127.0.0.1:9931/v1` for current llama-server builds.
Only literal loopback `127.0.0.1` or `[::1]` is accepted, under HTTP(S)
and `/v1`; host names such as `localhost` are not resolved. For an older
or custom port pass `base_url="http://127.0.0.1:8080/v1"` (or use the matching
port in the CLI). For an intentionally remote endpoint, configure the generic
`OpenAICompatible` adapter instead. For a local server with authentication
enabled, pass its exact key using `api_key`; no cloud environment key or
placeholder is sent. The standalone CLI model refresh accepts the optional
`MTP_LLAMA_CPP_API_KEY` environment variable. This does not add a chat TUI
backend. MTPX does not start the server or request model loading,
downloading, or other model management. If you deliberately request inference,
the server's own router configuration can still load that model.

See the [llama-server API](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md)
and [function-calling guide](https://github.com/ggml-org/llama.cpp/blob/master/docs/function-calling.md).
Tool calls depend on the running model and chat template; a catalog entry does
not guarantee tool use, and discovery sends no prompts or test tool calls.

## Capability contract (enforceable)

Version 0.1.41 exposes native async opt-ins, Responses image/file inputs, and
native JSON schemas through selected adapters. See [SDK capabilities](SDK_CAPABILITIES.md)
for precise support and [enterprise providers](ENTERPRISE_PROVIDERS.md) for
deployment names and cloud credential chains. Unsupported capabilities remain
explicit rather than inferred from the provider brand.

Each provider adapter exposes:

```python
def capabilities(self) -> ProviderCapabilities
```

`ProviderCapabilities` includes:
- `supports_tool_calling`
- `supports_parallel_tool_calls`
- `input_modalities` (subset of `text`, `image`, `audio`, `video`, `file`)
- `supports_tool_media_output`
- `supports_finalize_streaming`
- `usage_metrics_quality` (`none`, `basic`, `rich`)
- `supports_reasoning_metadata`
- `structured_output_support` (`none`, `client_validated`, `native_json_object`, `native_json_schema`)
- `supports_native_async`
- `allow_finalize_stream_fallback`

Runtime guardrails in `Agent`/`MTPAgent` enforce this contract:
- Unsupported requested input modality => fail fast with clear error.
- Unsupported native finalize streaming => fail fast, unless fallback is explicitly allowed.

This prevents providers from silently over-promising features in production.

## Built-in usage (alias style)

```python
from mtp.providers import Groq

provider = Groq(model="qwen/qwen3.8-27b")
```

## Built-in usage (explicit style)

```python
from mtp.providers import GroqToolCallingProvider

provider = GroqToolCallingProvider(model="qwen/qwen3.8-27b")
```

## Add a new provider

## 1) Create provider file

Example: `src/mtp/providers/anthropic_provider.py`

```python
from mtp.agent import AgentAction, ProviderAdapter

class AnthropicToolCallingProvider(ProviderAdapter):
    def next_action(self, messages, tools) -> AgentAction:
        ...

    def finalize(self, messages, tool_results) -> str:
        ...

    async def anext_action(self, messages, tools) -> AgentAction:
        ...

    async def afinalize(self, messages, tool_results) -> str:
        ...
```

## 2) Export provider class

In `src/mtp/providers/__init__.py`:

```python
from .anthropic_provider import AnthropicToolCallingProvider
```

## 3) Use provider directly

```python
from mtp import Agent
from mtp.providers import AnthropicToolCallingProvider

provider = AnthropicToolCallingProvider(model="claude-...")
registry = Agent.ToolRegistry()
agent = Agent.MTPAgent(provider=provider, tools=registry)
```

## Notes

- Alias names available (when matching optional SDKs are installed):
  - `Groq`, `OpenRouter`, `OpenAI`, `LMStudio`, `Ollama`, `Gemini`, `Anthropic`, `SambaNova`
  - `Cerebras`, `DeepSeek`, `Mistral`, `Cohere`, `TogetherAI`, `FireworksAI`, `Xiaomi`
- Local deterministic planner provider is also available as `MockPlannerProvider` (class alias for `SimplePlannerProvider`).
- Provider exports are dependency-optional: missing SDKs no longer block importing other providers.
- Provider symbols are lazily loaded to avoid import-time circular dependencies.
- Explicit class names remain fully supported and unchanged.
- No provider is defaulted by core `Agent` / `MTPAgent`.
- Different providers can expose different constructor parameters safely.
- Async provider hooks are optional. If omitted, async agent APIs fall back to running sync provider methods in threads.

Related:
- [Storage and Sessions](STORAGE.md)
- [Local Inference](LOCAL_INFERENCE.md)
- [Xiaomi MiMo Integration](XIAOMI_MIMO_INTEGRATION.md)

## Local providers quick reference

## LM Studio

`LMStudio` targets the OpenAI-compatible LM Studio local server.

```python
from mtp.providers import LMStudio

provider = LMStudio(
    model="qwen3-4b-thinking-2507",
    base_url="http://127.0.0.1:1234/v1",
    temperature=0.0,
)
```

Notes:
- No cloud API key is required for local LM Studio usage.
- The LM Studio API server must be started and a model must be loaded.

## Ollama

`Ollama` targets a local Ollama host using the native Ollama client SDK.

```python
from mtp.providers import Ollama

provider = Ollama(
    model="qwen3:1.7b",
    host="http://localhost:11434",
    think=True,
    options={"temperature": 0},
)
```

Notes:
- For local Ollama usage, no cloud API key is required.
- Ensure the model is pulled first (`ollama pull ...`) and the service is running.

Detailed setup and troubleshooting:
- [Local Inference](LOCAL_INFERENCE.md)
