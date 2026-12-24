# CLI

MTP provides a first-party CLI:

```bash
mtp --help
```

Enterprise backends `azure_openai`, `xai`, `bedrock`, and `vertex` accept explicit
model/deployment selections. Their setup forms store Azure endpoints/Entra choice,
AWS region/profile, or Google project/location. AWS and Google credentials remain
in their SDK credential chains. `mtp doctor --provider bedrock` checks required
configuration without contacting the cloud or claiming the account is authorized.

## Commands

## `mtp new <name>`

Create a new project scaffold.

```bash
mtp new my_agent
mtp new local_demo --template offline-plan
mtp new my_server --template mcp-http
mtp new my_modern_server --template mcp-streamable-http
mtp new my_memory_agent --template session-json
```

Options:
- `--template {minimal,offline-plan,mcp-http,mcp-streamable-http,session-json}`
- `--dir <base_dir>`
- `--force`

Generated projects include:
- starter code (`app.py` or `server.py`)
- `.env.example` when the template needs environment settings
- `pyproject.toml` with optional provider extras suggestions
- `README.md`

The `offline-plan` starter runs two dependent calculator calls using only MTPX.
Start with `mtp new seats --template offline-plan`, then `mtp run seats`; it
prints `Total seats: 26` without a provider account or model download.

## `mtp run`

Run a scaffolded project entry script from the current folder (or `--path`).

```bash
mtp run
mtp run --path ./my_agent
mtp run --path ./my_server --entry server.py
mtp run ./my_agent --script-args --label "example run"
```

MTP starts the script with the current Python interpreter, using the project
directory as its working directory. As with `python path/to/script.py`, the
script can import modules from its own directory and its exit status is passed
back to the caller. Put any MTP options before `--script-args`; everything
after it is passed literally to the script, not interpreted by MTP.

Default entry resolution order:
1. `app.py`
2. `server.py`
3. `main.py`

## `mtp validate`

Validate one [MTP transport envelope](TRANSPORT.md#envelope-model) from a
UTF-8 JSON file or stdin, without starting an agent or transport.

```bash
mtp validate envelope.json
printf '%s\n' '{"mtp_version":"0.1.0","kind":"ping","payload":{}}' | mtp validate -
```

Input is limited to 1 MiB and 128 nested JSON containers (the root counts
as one). The document must be a single object with a nonblank string `kind`. `payload` and `metadata`, if present, must be objects
and default to empty objects. `mtp_version` defaults to the current MTP wire
version when omitted, and a version supplied explicitly must match it.
Duplicate JSON keys and non-finite numbers are rejected.

Kinds can be application-defined. The command checks the envelope but not
application-specific contents, execution plans, tool argument schemas, or
MCP/JSON-RPC. It reads no files named by the document, follows no references
or URLs, and does not print submitted values. It exits with 0 for a valid
envelope, 1 for invalid content, and 2 for unreadable input or incorrect
command usage. Diagnostics go to stderr.

To check a captured [native stdio stream](TRANSPORT.md#stdio-transport), use
`mtp validate --jsonl capture.jsonl` or pipe the frames to
`mtp validate --jsonl -`. The command validates one envelope per line and
prints the count only after reaching EOF. At the first invalid envelope it
exits with status 1 and reports the physical input line on stderr, with
no success output. An empty capture fails.

The same size and nesting limits apply **per record**, not to the entire
capture. LF and CRLF terminators do not count toward the size limit; the last
record does not need a trailing newline. Empty lines and lines containing only
spaces, tabs or carriage returns are skipped within that limit. Input must be
MTP envelopes, not Codex, Claude Code, OpenCode or MTP local-chat event logs.

## `mtp doctor`

Environment validation tool.

```bash
mtp doctor
mtp doctor --provider groq
mtp doctor --provider groq --session-db ./custom-sessions
mtp doctor --provider openai --provider anthropic
```

Checks include:
- Python version support
- `python-dotenv` availability
- provider SDK import availability
- saved TUI keys and provider API-key environment variables, without printing credentials
- Azure endpoint format: a resource root or its `/openai/v1` URL, not a legacy deployment URL

Returns non-zero if warnings are detected. The Azure endpoint check runs locally
without printing the URL or verifying the deployment, credentials, or account access.

## `mtp providers list`

List known providers and their operational metadata.

```bash
mtp providers list
```

Output columns:
- provider name
- alias/class
- SDK module and install status
- API key env var

Version 0.1.39 adds `huggingface`, `deepinfra`, `dashscope`, and `openai_responses` to provider listing, doctor checks, and TUI backend selection:

```bash
mtp tui --backend huggingface
mtp tui --backend deepinfra
mtp tui --backend dashscope
mtp tui --backend openai_responses
```

Their setup forms save the model, API endpoint, and positive output-token budget with the provider key. For DashScope, use the region or workspace endpoint matching your key. Responses stores the budget as `max_output_tokens`; the compatible providers use `max_tokens`. Keys stay outside chat history. See the [provider guides](providers/README.md) for endpoints and installation extras.

## `mtp providers show`

Get setup instructions without loading a provider SDK, opening your settings,
or contacting a server:

```bash
mtp providers show nvidia-nim
mtp providers show DigitalOcean --json
mtp providers show codex
```

The command identifies the optional extra, SDK module presence, credential
variable **name** (not its value), and available model discovery method.
An installed SDK module does not establish that credentials or optional login
dependencies are configured. A discoverable model is not necessarily a chat
or tool-calling model. Codex is an external TUI backend, not an MTP SDK provider.

## `mtp providers models`

List one provider's known model IDs, one per line, without opening the TUI:

```bash
mtp providers models groq
mtp providers models anthropic --json
mtp providers models ollama --session-db ./custom-sessions --refresh
mtp providers models ollama --refresh --base-url http://127.0.0.1:11434
mtp providers models lmstudio --refresh --base-url http://127.0.0.1:1234/v1
mtp providers models nvidia_nim --refresh --json --capabilities
mtp providers models llamacpp --refresh --json --capabilities
```

By default the command stays offline: it shows the same model choices as the
TUI (cached snapshot plus manually entered IDs, or configured defaults when no
snapshot exists). An empty catalog is a valid result, not a reason to bring
back retired defaults. These choices aren't proof of account access.

Add `--capabilities` to `--json` for a list of model IDs and the catalog's
advertised `chat_completions` and `function_calling` status. Rows are sorted
by ID. Values are `supported`, `unsupported`, or `unknown`; they are not
inference tests or guarantees of account access. NVIDIA's
[public hosted metadata](https://integrate.api.nvidia.com/v1/models) can
include explicit flags, so the optional output can describe non-chat models
excluded from the regular `models` list. Function calling and endpoint
support are separate fields. Missing, empty, or contradictory metadata is
unknown. DigitalOcean's model list does not document either flag, and offline
results are unknown because this command does not save capability metadata.

For llama.cpp, refresh sends one plain `GET /v1/models` to an already-running
loopback server. It never passes the router's reload query or loads a model.
With `--json --capabilities`, router status and architecture modalities are
included when present; `null` means unknown, and an explicitly empty modality
array remains empty. Reported text output can be a compatibility placeholder;
it does not prove text generation. Tool support stays unknown. Use `--base-url` with
`llamacpp --refresh` to select a different local port. Without refresh, MTPX
does not choose a model or contact the server.

Use `--refresh` to request the provider's model metadata for this invocation.
It does not run inference, download models, or save the result as a new cache.
For headless Ollama or LM Studio, add `--base-url` with an HTTP(S) literal
loopback address (`127.0.0.1` or `[::1]`, not `localhost`). Use the server
root for Ollama (`GET /api/tags`) and a URL ending in `/v1` for LM Studio
(`GET /v1/models`). These overrides send no credentials and do not read or
write TUI settings, follow redirects, or use environment proxies. They
require an already-running server whose model catalog is available without
authentication. With no override, the configured endpoints and cached
choices continue to work as before. Listing models from an unauthenticated
local server does not require its Python SDK. Hosted refresh uses the
provider's saved credential or documented environment variable where applicable.
Providers without a discovery API still support the offline list. A failed
refresh writes an error to stderr and exits nonzero instead of passing stale
data off as current. The JSON form includes `provider`, `source`, `fetched_at`
(null for local defaults), and `models`.

## `mtp local-chat` (one local text reply)

With an already-running llama-server and the `llamacpp` extra installed:

```bash
mtp local-chat --model my-exact-alias --prompt "Suggest a title for a story about rain."
printf '%s' 'Explain this phrase in one sentence.' | mtp local-chat --model my-exact-alias --stdin
```

This command sends **one user message** to `http://127.0.0.1:9931/v1` unless you
explicitly set `--base-url` to a literal loopback URL ending in `/v1` (IPv4
`127.0.0.1` or IPv6 `[::1]`). It does not start a server, list/select/download
models, follow redirects, attach files, inspect your workspace, register tools
or save chat history. An already-running router can load the explicitly selected
model when it receives the generation request. The server may log prompts under
its own configuration. For a protected local server, set only
`MTP_LLAMA_CPP_API_KEY`; unrelated cloud credentials are not used.

Use an exact model ID plus either `--prompt TEXT` or `--stdin` (one UTF-8 prompt
through EOF, 64 KiB max). Text such as `@notes.txt` stays literal. For private
prompts prefer stdin; text in a shell command can appear in shell history or
process listings. The default output budget is 256 tokens (`--max-tokens 1..4096`).
For a slower server, set `--timeout-seconds 120`, for example. The default
is 60 seconds; the allowed range is 1–600 seconds. This configures the SDK's
per-operation network timeout, not a total wall-clock deadline or a server
generation limit. A timeout exits with status 1 and does not retry. Ctrl+C
exits with status 130. The local server may continue
processing after the client stops waiting.
By default only a completed assistant text reply is printed. A structured tool request,
non-text reply, error or token cutoff fails without printing partial output
or running a tool. Terminal control characters are escaped. This is not the
agent TUI and not a multi-turn conversation.

Use `--timings` to print a single JSON object to stderr after a successful
reply; stdout stays in the selected format. `client_elapsed_ms` measures the client-side
request and reply parsing, not time to first token. The `server` object
contains numeric measurements reported by
[llama-server](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md):
`prefill_tokens`, `cached_prompt_tokens`, `prefill_ms`,
`prefill_tokens_per_second`, `decode_tokens`, `decode_ms`, and
`decode_tokens_per_second`, when available. Missing or invalid fields are
omitted; `server` is `null` when no supported measurements are available.
The flag does not make an extra request or save the output. No timing object
is printed on a failed or incomplete reply.

### Streaming and scripts

| Options | stdout | On an incomplete response |
| --- | --- | --- |
| (default) | Complete, terminal-safe text | No reply |
| `--format json` | One JSON object with a `text` string | No reply |
| `--stream` | Terminal-safe text, flushed as it arrives | Previously printed text cannot be retracted |
| `--format jsonl` | One JSON object per line, flushed as it arrives | May have text records, but no `done` |

```bash
mtp local-chat --model my-exact-alias --prompt 'Suggest three titles' --stream --timings
printf '%s' 'Suggest a title' | mtp local-chat --model my-exact-alias --stdin --format json
```

JSON outputs preserve the original text, including line breaks, **inside JSON
strings**. JSONL records look like `{"type":"text","text":"Hello"}` followed
on success by `{"type":"done"}`. Concatenate only the `text` values. A chunk
is not necessarily one token; role, reasoning, tool and usage data are not
printed. Check the process exit status **and** the final `done` record before
using a streamed result as complete. In a shell pipeline, make sure you check
the producer's exit status, not just the consumer's.

Streaming requests use the same single loopback call, timeout and output
token budget. The CLI does not retain previous deltas. `--timings` adds
`client_first_text_ms` in the streaming modes: time from the request start
to the first nonempty text delta, excluding CLI and SDK startup. This measures
when text becomes available, not model token throughput. `--stream --format
json` is rejected: one complete document and a partial stream are different
contracts.

This headless workflow draws on [Codex non-interactive
mode](https://developers.openai.com/codex/noninteractive/), [OpenCode
run](https://opencode.ai/docs/cli/) and [Claude Code print-mode output
formats](https://code.claude.com/docs/en/cli-reference). These are workflow
references, not interchangeable event formats. MTPX local chat stays
text-only and does not start an agent or background daemon.

## `mtp codebase memory`

Enable or disable project codebase memory and indexing.

```bash
mtp codebase memory
mtp codebase memory --on
mtp codebase memory --off
mtp codebase memory --path ./my_project --on
mtp codebase status
```

When enabled, MTP scans the project root, skips heavy/generated folders such as
`.git`, `.venv`, `venv`, `node_modules`, `dist`, `build`, caches, and secret-like
files, then stores the index in:

```text
<project>/.mtp/memory/codebase.sqlite
```

The index includes file metadata, code/text chunks, deterministic vector-style
embeddings for semantic matching, and conversation summaries recorded after TUI
turns. TUI users can manage the same feature with:

```text
/codebase memory
/codebase memory on
/codebase memory off
/codebase status
```

When memory is on, TUI harness tools such as `project.inspect`, `fs.search`,
`fs.grep`, and `codebase.search` use the stored index and refresh changed files
before retrieval.

### Search an existing index from scripts

```bash
mtp codebase search "retry policy"
mtp codebase search "cache key" --path ./my_project --limit 5 --json
```

This command searches the selected project's **enabled, saved** SQLite codebase
index. It returns ranked file paths, line ranges, scores, match reasons (JSON)
and short indexed snippets. Search uses the same lexical, fuzzy and hashed-vector
matching as the existing codebase tools; scores are relevance weights, not
confidence percentages. No model, API credentials or TUI are needed.

Search does not scan or open the indexed source files, start tools, contact
providers, change settings or read conversation summaries. It queries a committed
SQLite snapshot in read-only mode; SQLite may still manage WAL/shared-memory
sidecars. Results can be stale after files change or are deleted. To explicitly
refresh the index, run `mtp codebase memory --on --path ./my_project` first.
There is no implicit refresh.

Query text must contain 1 to 512 characters after trimming, and `--limit`
accepts 1–100 hits (default 20). A missing, disabled, unscanned or unreadable
index exits with status 1; invalid arguments exit with status 2. No matches
is a successful search (`[]` with `--json`). Text output escapes terminal
controls; JSON output is an array of search hits. Indexed snippets may contain
project data, so review results before including them in external logs.

## Inspect local sessions

```bash
mtp sessions list
mtp sessions list --session-db ./custom-sessions --json
mtp sessions show deadbeef --session-db ./custom-sessions
```

These commands read `mtp_sessions.json` in the selected directory (default
`~/.mtp/sessions/`). They work offline without provider credentials. They
do not create, lock, or change the store. Missing or malformed stores return
a nonzero exit status.

Both commands show only session IDs, UTC creation and update timestamps, and
message and run counts. New TUI sessions save creation time with a UTC offset.
Older timestamps without an offset are still interpreted as UTC for
compatibility; the original local timezone cannot be recovered from the
stored timestamp. Missing or invalid timestamps are shown as `-`
(`null` in JSON). The output excludes transcripts, run contents, arbitrary
metadata, provider settings, and user IDs. `list --json` returns an array
and `show --json` returns one object. Use a full ID when a short ID matches
more than one session.

### Inspect SQLite sessions

```bash
mtp sessions list --sqlite ./var/agent-sessions.sqlite3 --json
mtp sessions show deadbeef --sqlite ./var/agent-sessions.sqlite3
```

`--sqlite FILE` is an alternative to `--session-db`; the default remains the
TUI's JSON store. Use a **closed MTPX SQLite database** in the default rollback
journal mode. Stop other processes using it before inspecting it. The command
refuses WAL files or journal sidecars instead of recovering, converting, or
creating anything. Change checks are best effort, not a safe way to inspect a
live database. `show` computes counts only for the selected session; `list`
checks counts for every record. With an exact, case-sensitive ID, `show`
validates every session ID without keeping the full ID list in memory.

SQLite inspection requires Python's `sqlite3` module with SQLite's
[JSON functions](https://sqlite.org/json1.html). Most SQLite builds 3.38 or
newer include them by default; older builds must have the JSON extension
enabled. JSON directory inspection does not depend on SQLite.

### Copy an existing JSON snapshot to a **new** SQLite store

```bash
mtp sessions import-json --source ./mtp_sessions.json --sqlite ./agent.sqlite3
mtp sessions import-json --source ./mtp_sessions.json --sqlite ./agent.sqlite3 --apply
mtp sessions list --sqlite ./agent.sqlite3 --json
```

The first command validates the file and prints only session, message and run counts. It does not
create a directory, database or lock. Only `--apply` writes: it builds a private staging database,
commits all records, then publishes the complete file without overwriting another file.
The destination directory must already exist. An existing target (even an empty file or link),
SQLite sidecars or a repeated session ID are errors. There is no merge, replace or retry-overwrite mode.
The original snapshot is never edited. Take a stable local copy or stop writers first and keep its
backup. Timestamp strings, user IDs, metadata, messages (including serialized media) and runs
are copied without invoking the model or decoding attachments. Unknown record or run fields,
missing record fields other than nullable `user_id`, repeated JSON fields, numbers that cannot round-trip and
invalid container shapes are rejected rather than silently discarded. The JSON document must fit
in memory. `--json` prints counts and mode, not conversations or IDs. The TUI continues to use its
original store; code can explicitly open the copy with `SQLiteSessionStore(db_path=...)`.

### Export a closed SQLite session store to a **new** JSON snapshot

```bash
mtp sessions export-json --sqlite ./agent.sqlite3 --output ./backup/mtp_sessions.json
mtp sessions export-json --sqlite ./agent.sqlite3 --output ./backup/mtp_sessions.json --apply
```

The first command validates every record and reports session, message and run
counts without creating files. Only `--apply` writes the full native JSON snapshot
to the explicitly named local file. It includes private transcripts, user IDs,
metadata, serialized attachments and run data. Keep this file private. Console
output, including `--json`, contains counts and mode only, never session contents.

Stop all writers and use a closed MTPX SQLite database in the default rollback
journal mode, just as for SQLite inspection. The export refuses WAL, journal
sidecars, unsupported schemas and non-round-trippable records. Best-effort
change checks are not a way to copy a live database. The source is never edited;
the command does not load a model, decode attachments or recreate missing data.

The destination directory must already exist. A complete JSON file is published
from private staging without replacing any existing file or link; the source
database and its sidecar paths cannot be destinations. On POSIX the new file
uses mode 0600 (subject to a stricter umask); on Windows filesystem ACLs apply.
Windows output names must be ordinary file names, not reserved devices, alternate
streams or names with ambiguous leading/trailing spaces or trailing periods.
An interrupted or failed export does not publish partial JSON. Each record is
read and encoded separately, with session IDs retained for duplicate detection.

This is the same record format consumed by `mtp sessions import-json` and
`JsonSessionStore`. To use it as a JSON store, explicitly open its directory
with `JsonSessionStore(db_path=...)` when named `mtp_sessions.json`; no existing
store is switched or overwritten automatically. JSON whitespace and record order
are not a byte-for-byte copy of the SQLite file.

## `mtp tui`

Launch the interactive terminal UI:

```powershell
mtp tui
mtp tui --backend groq
mtp tui --backend ollama --cwd C:/projects/my-project
```

Read the [TUI operating guide](TUI_OPERATING_GUIDE.md) for provider setup, masked key entry, current/custom model selection, keyboard controls, command output, sessions, and local inference.

The first useful steps are `/backend` to choose a provider, `/apikey` to configure credentials, and `/model` to choose a model. Selecting an unconfigured provider opens setup with Save, Providers, and Cancel actions. Provider selection does not send a chat request.

Commands dismiss the home banner so output stays above the composer. Ctrl+O focuses output for PageUp/PageDown scrolling; Escape returns to the input. Ctrl+N creates a chat; F1–F9 and Alt+Left/Right switch chats. `/thinking` is the single visible thinking command; `/reasoning` remains a hidden compatibility alias.

Use `mtp tui --help` for launch flags. Settings and sessions default to `~/.mtp/sessions/`. `--session-db` selects another directory. The [audit](TUI_UX_AUDIT.md) records reproduced issues and subsequent verification.
