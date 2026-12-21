# {{PROJECT_NAME}}

MTP scaffold with an MCP HTTP transport server.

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

No model provider or API key is needed for the default local setup. Copy
`.env.example` to `.env` only if you need to change the host or port.

## Run

```bash
mtp run
```

The server exposes:
- JSON-RPC: `POST /rpc`
- polling: `GET /events`
- SSE: `GET /events/sse`

