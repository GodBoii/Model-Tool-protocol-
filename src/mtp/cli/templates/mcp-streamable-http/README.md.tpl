# {{PROJECT_NAME}}

An MCP 2026-07-28 server with stateless JSON replies at `POST /mcp`.

## Setup

From this project directory, create a virtual environment:

```bash
python -m venv .venv
```

Activate it with the command for your shell:

- macOS/Linux (Bash or Zsh): `source .venv/bin/activate`
- Windows (PowerShell): `.\.venv\Scripts\Activate.ps1`

Then install this project:

```bash
python -m pip install -e .
```

No model provider or API key is needed for the default local setup. The generated
`.env.example` lists binding options. Copy it to `.env` if you need to override them.

## Run

```bash
mtp run
```

The server exposes the `calc.add` tool.

Clients supply JSON content type, Accept for both JSON and SSE, the revision
header, `Mcp-Method`, and `Mcp-Name` for tool calls. Every request includes
`params._meta` with `io.modelcontextprotocol/protocolVersion` and
`io.modelcontextprotocol/clientCapabilities`. No initialization is needed.

`MTP_MCP_TOKEN` enables bearer authentication. Remote binding requires a token.
Use a TLS reverse proxy and an explicit Origin allowlist for remote deployment.
The transport supports JSON responses only. SSE, subscriptions, and MRTR are
not implemented.
