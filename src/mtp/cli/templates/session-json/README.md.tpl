# {{PROJECT_NAME}}

MTP scaffold with JSON session persistence.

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
python -m pip install -e ".[groq]"
```

Set the `GROQ_API_KEY` environment variable, or copy `.env.example` to `.env` and
set the key there. The generated app uses Groq and needs the key before it can run.

## Run

```bash
mtp run
```

This scaffold writes session data to `tmp/mtp_json_db`.

