# Ollama Provider

Ollama runs open-source models locally. No cloud API key required. Supports tool calling, streaming, and thinking/reasoning traces.

## Install

```bash
pip install "mtpx[ollama]"
```

Or install the SDK directly:

```bash
pip install ollama
```

## Setup

1. Install Ollama from [ollama.com](https://ollama.com)
2. Pull a model:
   ```bash
   ollama pull qwen3:1.7b
   ```
3. Verify the server is running:
   ```bash
   ollama list
   ```

No API key is required for local usage. For secured remote hosts, set `OLLAMA_API_KEY` in your `.env` file.

## Quick Start

```python
from mtp import Agent
from mtp.providers import Ollama

# No API key needed for local Ollama
provider = Ollama(model="qwen3:1.7b")
tools = Agent.ToolRegistry()
agent = Agent(provider=provider, tools=tools)

reply = agent.run_loop("What is 25 * 4 + 10?")
print(reply)
```

## Parameters

| Parameter | Type | Default | Description |
|---|---|---|---|
| `model` | `str` | `"qwen3"` | Ollama model name (must be pulled first) |
| `host` | `str \| None` | `None` | Ollama server URL (default: `http://localhost:11434`) |
| `api_key` | `str \| None` | `None` | Optional API key for secured hosts (falls back to `OLLAMA_API_KEY` env var) |
| `options` | `dict \| None` | `None` | Ollama-specific options (e.g., `{"temperature": 0, "num_ctx": 4096}`) |
| `format` | `dict \| str \| None` | `None` | Output format constraint (e.g., `"json"` or a JSON schema dict) |
| `keep_alive` | `float \| str \| None` | `None` | How long to keep model in memory (e.g., `"5m"`, `300`) |
| `think` | `bool \| None` | `None` | Enable thinking/reasoning traces (for models that support it) |
| `client` | `Any \| None` | `None` | Pre-configured `ollama.Client` instance |
| `async_client` | `Any \| None` | `None` | Caller-managed `ollama.AsyncClient` instance |
| `native_async` | `bool` | `False` | Build an owned native async client when `async_client` is not supplied |

## Capabilities

| Capability | Value |
|---|---|
| Tool calling | Yes |
| Parallel tool calls | Yes |
| Input modalities | text, image |
| Streaming | Yes (both `stream_next_action` and `finalize_stream`) |
| Usage metrics | Rich |
| Reasoning metadata | Yes (when `think=True`) |
| Native async | Opt-in; otherwise uses the blocking SDK fallback |

## Recommended Models

The SDK default is `qwen3`. Verify availability, tools, and modalities in the provider catalog for your account. Explicit saved selections are preserved.

## Thinking/Reasoning

Enable thinking traces for models that support it:

```python
provider = Ollama(
    model="qwen3:1.7b",
    think=True,
    options={"temperature": 0},
)
```

When `think=True`, the provider:
- Captures thinking tokens from the model
- Surfaces them in `action_meta["reasoning"]`
- Reports `supports_reasoning_metadata=True` in capabilities

## Streaming

Ollama supports both planning and finalization streaming:

```python
for event in agent.run_loop_events(
    "Calculate 25 * 4",
    max_rounds=2,
    stream_final=True,
):
    print(event)
```

## Native async

Use an already-running Ollama server and an installed local model. Native async
uses the official SDK's async transport instead of reading the response in a
worker thread.

```python
from contextlib import aclosing

from mtp import Agent
from mtp.providers import Ollama

async def ask(prompt):
    provider = Ollama(
        model="qwen3:1.7b", host="http://127.0.0.1:11434", native_async=True,
    )
    try:
        agent = Agent(provider=provider, tools=Agent.ToolRegistry())
        async with aclosing(agent.arun_events(prompt)) as events:
            async for event in events:
                if event["type"] == "text_chunk":
                    print(event["chunk"], end="", flush=True)
    finally:
        await provider.aclose()
```

Owned native mode requires an SDK with public `AsyncClient.close()` (verified
with ollama-python 0.6.5). Alternatively pass `async_client=` and close that
client yourself; MTPX only closes streams opened for its requests. Native
mode is async-only unless you also provide a synchronous `client=`. Without
either native option, the existing synchronous and async fallback paths
still work unmodified at the API level.

Cancelling a native read or explicitly closing its event stream releases the
client-side response; the adapter does not retry via its blocking path. This
does not guarantee that server-side generation stops.

## Full Example

```python
from mtp import Agent
from mtp.providers import Ollama

provider = Ollama(
    model="qwen3:1.7b",
    host="http://localhost:11434",
    think=True,
    options={"temperature": 0},
)

tools = Agent.ToolRegistry()
agent = Agent(provider=provider, tools=tools, debug_mode=True)

reply = agent.run_loop(
    "Calculate (25 * 4) + 10",
    max_rounds=3,
)
print(reply)
```

## Troubleshooting

- **Model not found**: Run `ollama pull <model>` first.
- **Connection refused**: Ensure Ollama is running (`ollama serve`).
- **No tool calls**: Use a model that supports tool calling (Qwen 3, Llama 3.2+).
- **Slow first request**: Model loading into memory takes time on first call.

## Source

`src/mtp/providers/ollama_provider.py`

These tables describe adapter behavior. Model-specific modality support and native streaming vary; SDK serialization tests do not establish live account access.
