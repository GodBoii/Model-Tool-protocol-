from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import TYPE_CHECKING, Iterable

# Subcommand implementations are imported inside their handlers so that one
# command does not pay for the others (the TUI pulls in Textual, for example).
from ._template_names import VALID_TEMPLATES

if TYPE_CHECKING:
    from ..codebase import CodebaseMemory


def _print_table(headers: list[str], rows: list[list[str]]) -> None:
    if not rows:
        print("(none)")
        return
    widths = [len(header) for header in headers]
    for row in rows:
        for idx, value in enumerate(row):
            widths[idx] = max(widths[idx], len(value))
    line = "  ".join(h.ljust(widths[idx]) for idx, h in enumerate(headers))
    print(line)
    print("  ".join("-" * w for w in widths))
    for row in rows:
        print("  ".join(value.ljust(widths[idx]) for idx, value in enumerate(row)))


def _cmd_sessions(args: argparse.Namespace) -> int:
    from .sessions import run_sessions

    return run_sessions(args)


def _cmd_session_import(args: argparse.Namespace) -> int:
    from .session_import import run_session_import

    return run_session_import(args)


def _cmd_session_export(args: argparse.Namespace) -> int:
    from .session_export import run_session_export

    return run_session_export(args)


def _cmd_new(args: argparse.Namespace) -> int:
    from .scaffold import scaffold_project
    base_dir = Path(args.dir)
    try:
        result = scaffold_project(
            name=args.name,
            template=args.template,
            base_dir=base_dir,
            force=bool(args.force),
        )
    except Exception as exc:  # noqa: BLE001
        print(f"Failed to scaffold project: {exc}", file=sys.stderr)
        return 1

    print(f"Created project: {result.project_dir}")
    print("Files:")
    for file_path in result.written_files:
        print(f"- {file_path.relative_to(result.project_dir)}")
    print(f"\nSee {result.project_dir / 'README.md'} to set up and run this template.")
    return 0


def _resolve_entrypoint(path: Path, explicit: str | None) -> Path:
    if explicit:
        candidate = path / explicit
        if not candidate.is_file():
            raise FileNotFoundError(f"Entry script not found: {candidate}")
        return candidate.resolve()
    for default_name in ("app.py", "server.py", "main.py"):
        candidate = path / default_name
        if candidate.exists():
            return candidate.resolve()
    raise FileNotFoundError("Could not find an entry script. Expected app.py, server.py, or main.py.")


def _cmd_run(args: argparse.Namespace) -> int:
    import subprocess

    project_path = Path(args.path)
    if not project_path.exists():
        print(f"Path does not exist: {project_path}", file=sys.stderr)
        return 1
    if not project_path.is_dir():
        print(f"Project path is not a directory: {project_path}", file=sys.stderr)
        return 1
    try:
        entry = _resolve_entrypoint(project_path, args.entry)
    except Exception as exc:  # noqa: BLE001
        print(f"Run failed: {exc}", file=sys.stderr)
        return 1

    print(f"Running {entry.name} in {project_path}", flush=True)
    # Normal Python script semantics: sibling imports, argv, and module state
    # belong to the project, not to the mtp console process.
    try:
        result = subprocess.run([sys.executable, str(entry), *args.script_args], cwd=project_path)
    except OSError as exc:
        print(f"Could not launch project: {exc}", file=sys.stderr)
        return 1
    return result.returncode if result.returncode >= 0 else 128 - result.returncode


def _cmd_doctor(args: argparse.Namespace) -> int:
    from .doctor import run_doctor
    from .providers import get_provider
    provider_filter: set[str] | None = None
    if args.provider:
        provider_filter = set()
        for item in args.provider:
            info = get_provider(item)
            if info is None:
                print(f"Unknown provider: {item}", file=sys.stderr)
                return 1
            provider_filter.add(info.name)
            provider_filter.add(info.alias.lower())
    items = run_doctor(provider_filter=provider_filter, session_db=args.session_db)
    rows = [[row.name, row.status, row.detail] for row in items]
    _print_table(["check", "status", "detail"], rows)
    has_warn = any(row.status == "WARN" for row in items)
    return 1 if has_warn else 0


def _cmd_validate(args: argparse.Namespace) -> int:
    from .validate import validate_input
    return validate_input(args.file, jsonl=args.jsonl)


def _cmd_providers_list(_args: argparse.Namespace) -> int:
    from .providers import providers_as_rows
    rows_data = providers_as_rows()
    rows = [
        [
            str(row["name"]),
            str(row["alias"]),
            str(row["class"]),
            str(row["sdk"]),
            str(row["sdk_status"]),
            str(row["env"]),
        ]
        for row in rows_data
    ]
    _print_table(["name", "alias", "class", "sdk", "sdk_status", "env"], rows)
    return 0


def _cmd_provider_show(args: argparse.Namespace) -> int:
    import json

    from .providers import describe_provider

    result = describe_provider(args.provider)
    if result is None:
        print("Unknown provider. Use 'mtp providers list' to see SDK providers.", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result))
        return 0
    extra = result["install_extra"]
    installed = result["sdk_installed"]
    sdk_status = "not required" if installed is None else "present" if installed else "not found"
    print(f'{result["label"]} ({result["name"]})')
    print(f'SDK class: {result["class"] or "-"}')
    print(f'Aliases: {", ".join(result["aliases"]) or "-"}')
    install = f'pip install "mtpx[{extra}]"' if extra else "No provider extra required"
    print(f"Install: {install}")
    print(f'SDK module: {result["sdk_module"] or "-"} ({sdk_status})')
    print(f'Credential environment variable: {result["env_var"] or "-"}')
    print(f'TUI backend: {result["tui_backend"] or "-"}')
    discovery_text = {
        "provider_api": "Provider metadata API; individual model capabilities vary",
        "configured_server": "Configured inference server",
        "manual": "Enter the model ID manually",
        "external": "Managed externally",
        "none": "Not applicable",
    }
    print(f'Model discovery: {discovery_text[result["model_discovery"]]}')
    if result["notes"]:
        print(result["notes"])
    return 0


def _cmd_provider_models(args: argparse.Namespace) -> int:
    import json
    from dataclasses import asdict
    from .providers import get_provider
    from .tui_local_providers import LOOPBACK_CATALOG_ROOTS
    from .tui_model_catalog import (
        ModelCapability, PUBLIC_CATALOGS, discover_loopback_catalog, discover_provider_models,
    )
    from .tui_settings import (
        ensure_provider_entry, get_provider_models, provider_settings_path, read_provider_settings,
    )

    if args.capabilities and not args.json:
        print("--capabilities requires --json.", file=sys.stderr)
        return 1
    info = get_provider(args.provider)
    if info is None or info.name == "mock":
        print("Choose a model provider from 'mtp providers list' (mock has no catalog).", file=sys.stderr)
        return 1
    # TUI settings use the legacy 'claude' key; the external name remains 'anthropic'.
    name = "claude" if info.name == "anthropic" else info.name
    has_override = args.base_url is not None
    if has_override and (not args.refresh or (name != "llamacpp" and name not in LOOPBACK_CATALOG_ROOTS)):
        print("--base-url is only for llama.cpp, Ollama, or LM Studio model refresh.", file=sys.stderr)
        return 1
    if has_override or name == "llamacpp" or (args.refresh and name in PUBLIC_CATALOGS):
        settings = {}
    else:
        try:
            settings = read_provider_settings(provider_settings_path(args.session_db))
        except (OSError, ValueError):
            print("Could not read provider settings. Check the selected settings file.", file=sys.stderr)
            return 1
    capability_rows: tuple[ModelCapability, ...] = ()
    llama_metadata = {}
    if name == "llamacpp":
        models, source, fetched_at = [], "configured", None
        if args.refresh:
            import os
            from datetime import datetime, timezone
            from ..providers.llamacpp_provider import DEFAULT_LLAMACPP_URL, LLAMACPP_KEY_ENV
            from .llamacpp_catalog import list_llamacpp_models

            llama_metadata, error = list_llamacpp_models(
                args.base_url or DEFAULT_LLAMACPP_URL, api_key=os.environ.get(LLAMACPP_KEY_ENV),
            )
            if error:
                print(error, file=sys.stderr)
                return 1
            models = list(llama_metadata)
            source, fetched_at = "llamacpp model API", datetime.now(timezone.utc).isoformat()
    elif args.refresh:
        result = (
            discover_loopback_catalog(name, args.base_url)
            if has_override else discover_provider_models(name, settings)
        )
        if result.error:
            print(result.error, file=sys.stderr)
            return 1
        models, source, fetched_at = list(result.models), result.source, result.fetched_at
        capability_rows = result.capabilities
    else:
        entry = ensure_provider_entry(settings, name)
        models = get_provider_models(settings, name)
        fetched_at = entry.get("catalog_fetched_at")
        source = "cached" if fetched_at else "configured"

    if args.json:
        output = {"provider": info.name, "source": source, "fetched_at": fetched_at, "models": models}
        if args.capabilities:
            capabilities = {row.id: row for row in capability_rows}
            rows = []
            for model in sorted(set(models) | capabilities.keys()):
                row = asdict(capabilities.get(model, ModelCapability(model)))
                if model in llama_metadata:
                    row.update(asdict(llama_metadata[model]))
                rows.append(row)
            output["capabilities"] = rows
        print(json.dumps(output))
    else:
        for model in models:
            print(model)
    return 0


def _cmd_tui(args: argparse.Namespace) -> int:
    from .tui import run_tui
    try:
        return int(run_tui(args))
    except (OSError, ValueError) as exc:
        print(f"Could not start TUI: {exc}", file=sys.stderr)
        return 1


def _round_limit(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("Choose a round limit from 1 to 1000.") from None
    if not 1 <= number <= 1000:
        raise argparse.ArgumentTypeError("Choose a round limit from 1 to 1000.")
    return number


def _cmd_agent_os(_args: argparse.Namespace) -> int:
    from ..agent_os import launch as launch_agent_os
    return int(launch_agent_os())


def _prompt_codebase_root(start: Path) -> Path:
    from ..codebase import CodebaseMemory
    suggested = CodebaseMemory.discover_root(start)
    print(f"Current folder: {start.resolve()}")
    if suggested != start.resolve():
        print(f"Detected project root: {suggested}")
    raw = input("Press Enter to use this root, or enter another path: ").strip()
    root = Path(raw).expanduser() if raw else suggested
    root = root.resolve()
    if not root.exists() or not root.is_dir():
        raise FileNotFoundError(f"Project root not found: {root}")
    return root


def _cmd_codebase_memory(args: argparse.Namespace) -> int:
    from ..codebase import CodebaseMemory
    try:
        root = Path(args.path).expanduser().resolve() if args.path else _prompt_codebase_root(Path.cwd())
        memory = CodebaseMemory(root)
        if args.off:
            memory.set_enabled(False)
            print(f"Codebase memory OFF for {root}")
            return 0

        enabled = args.on
        if not args.on:
            choice = input("Codebase memory: [on/off]: ").strip().lower()
            if choice not in {"on", "off"}:
                print("Expected 'on' or 'off'.", file=sys.stderr)
                return 1
            enabled = choice == "on"
        if not enabled:
            memory.set_enabled(False)
            print(f"Codebase memory OFF for {root}")
            return 0

        last_percent = {"value": -1}

        def progress(stats) -> None:
            if stats.percent == last_percent["value"]:
                return
            last_percent["value"] = stats.percent
            print(
                f"\rScanning codebase... {stats.percent:3d}% "
                f"files={stats.files_seen} changed={stats.changed_files} skipped={stats.files_skipped}",
                end="",
                flush=True,
            )

        stats = memory.scan(enable=True, progress=progress)
        print()
        print(
            "Codebase memory scan complete: "
            f"100% files={stats.files_indexed} changed={stats.changed_files} "
            f"deleted={stats.files_deleted} chunks={stats.chunks_indexed}"
        )
        print(f"Saved memory database: {memory.db_path}")
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"Codebase memory failed: {exc}", file=sys.stderr)
        return 1


def _cmd_codebase_status(args: argparse.Namespace) -> int:
    from ..codebase import CodebaseMemory
    root = Path(args.path).expanduser().resolve() if args.path else CodebaseMemory.discover_root(Path.cwd())
    status = CodebaseMemory(root).status()
    rows = [
        ["root", str(status.root)],
        ["enabled", str(status.enabled)],
        ["db", str(status.db_path)],
        ["files", str(status.file_count)],
        ["chunks", str(status.chunk_count)],
        ["conversation_summaries", str(status.summary_count)],
        ["last_scan_at", status.last_scan_at or "(never)"],
    ]
    _print_table(["key", "value"], rows)
    return 0


def _cmd_codebase_search(args: argparse.Namespace) -> int:
    from .codebase_search import run_codebase_search

    return run_codebase_search(args)


def _cmd_local_chat(args: argparse.Namespace) -> int:
    from .local_chat import run_local_chat

    try:
        return run_local_chat(args)
    except BrokenPipeError:
        # A pipeline consumer closed early. Do not retry a failed buffer
        # flush during interpreter shutdown or print an exception traceback.
        try:
            sys.stdout.close()
        except BrokenPipeError:
            pass
        return 1
    except KeyboardInterrupt:
        print("Local chat interrupted.", file=sys.stderr)
        return 130


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mtp",
        description="MTP command line tools: scaffold, run, validate, sessions, diagnostics and providers.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    chat = sub.add_parser("local-chat", help="Send one text prompt to a local llama-server without tools or chat history.")
    chat.add_argument("--model", required=True, help="Exact model ID/alias on the local server; never auto-selected.")
    source = chat.add_mutually_exclusive_group(required=True)
    source.add_argument("--prompt", help="Literal prompt, not a file or template.")
    source.add_argument("--stdin", action="store_true", help="Read a single UTF-8 prompt from stdin through EOF (64 KiB max).")
    chat.add_argument("--base-url", metavar="URL", help="Loopback llama-server URL (default: http://127.0.0.1:9931/v1).")
    chat.add_argument("--max-tokens", type=int, default=256, metavar="N", help="Output budget, 1 to 4096 (default: 256).")
    chat.add_argument(
        "--timeout-seconds", type=int, default=60, metavar="SECONDS",
        help="Per-operation network timeout, 1 to 600 seconds (default: 60).",
    )
    chat.add_argument("--timings", action="store_true",
                      help="Print one JSON timing summary to stderr after a successful reply.")
    chat.add_argument("--format", choices=("text", "json", "jsonl"), default="text",
                      help="Reply format: text (default), one complete JSON object, or streamed JSON lines.")
    chat.add_argument("--stream", action="store_true",
                      help="Flush text as it arrives; failures can leave partial output. Implicit with --format jsonl.")
    chat.set_defaults(handler=_cmd_local_chat)

    new_cmd = sub.add_parser("new", help="Create a new MTP project from a template.")
    new_cmd.add_argument("name", help="Project directory name to create.")
    new_cmd.add_argument(
        "--template",
        choices=sorted(VALID_TEMPLATES),
        default="minimal",
        help="Scaffold template.",
    )
    new_cmd.add_argument("--dir", default=".", help="Base directory to create the project in.")
    new_cmd.add_argument("--force", action="store_true", help="Allow writing into an existing target directory.")
    new_cmd.set_defaults(handler=_cmd_new)

    sessions_cmd = sub.add_parser("sessions", help="Inspect local sessions or explicitly import/export a JSON snapshot.")
    sessions_sub = sessions_cmd.add_subparsers(dest="sessions_command", required=True)
    sessions_list = sessions_sub.add_parser("list", help="List saved sessions, newest update first.")
    sessions_show = sessions_sub.add_parser("show", help="Show counts and timestamps for one session.")
    sessions_show.add_argument("session_id", help="Full ID, displayed short ID or unique suffix.")
    for command in (sessions_list, sessions_show):
        source = command.add_mutually_exclusive_group()
        source.add_argument("--session-db", default=str(Path.home() / ".mtp" / "sessions"),
                            help="JSON session store directory used by the TUI.")
        source.add_argument("--sqlite", metavar="FILE", type=Path,
                            help="Inspect a closed, non-WAL MTPX SQLite database.")
        command.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
        command.set_defaults(handler=_cmd_sessions)

    session_import = sessions_sub.add_parser("import-json", help="Preview a JSON snapshot import into a new SQLite file.")
    session_import.add_argument("--source", metavar="JSON", required=True, type=Path, help="Existing MTPX JSON snapshot.")
    session_import.add_argument("--sqlite", metavar="NEW_FILE", required=True, type=Path, help="New database path; never overwrites.")
    session_import.add_argument("--apply", action="store_true", help="Create the new SQLite database. Default: preview only.")
    session_import.add_argument("--json", action="store_true", help="Emit counts only, as JSON.")
    session_import.set_defaults(handler=_cmd_session_import)

    session_export = sessions_sub.add_parser("export-json", help="Preview a private JSON export of a closed SQLite store.")
    session_export.add_argument("--sqlite", metavar="FILE", required=True, type=Path, help="Existing closed, non-WAL MTPX database.")
    session_export.add_argument("--output", metavar="NEW_JSON", required=True, type=Path, help="New private JSON file; never overwrites or prints transcripts.")
    session_export.add_argument("--apply", action="store_true", help="Write full session records, including private data. Default: preview only.")
    session_export.add_argument("--json", action="store_true", help="Emit counts only, as JSON.")
    session_export.set_defaults(handler=_cmd_session_export)

    run_cmd = sub.add_parser("run", help="Run a scaffolded project entry script.")
    run_cmd.add_argument("path", nargs="?", default=argparse.SUPPRESS, help="Project directory.")
    run_cmd.add_argument("--path", default=".", help="Project directory.")
    run_cmd.add_argument("--entry", default=None, help="Explicit entry script path relative to --path.")
    run_cmd.add_argument(
        "--script-args", nargs=argparse.REMAINDER, default=[],
        help="Pass all remaining arguments to the entry script exactly as supplied.",
    )
    run_cmd.set_defaults(handler=_cmd_run)

    validate_cmd = sub.add_parser("validate", help="Validate native MTP envelopes offline.")
    validate_cmd.add_argument("file", nargs="?", default="-", help="UTF-8 JSON file, or '-' for stdin (default).")
    validate_cmd.add_argument("--jsonl", action="store_true", help="Check one native MTP envelope per line.")
    validate_cmd.set_defaults(handler=_cmd_validate)

    doctor_cmd = sub.add_parser("doctor", help="Validate environment and provider setup.")
    doctor_cmd.add_argument(
        "--provider",
        action="append",
        default=[],
        help="Filter checks to one or more providers (repeatable).",
    )
    doctor_cmd.add_argument("--session-db", default=str(Path.home() / ".mtp" / "sessions"), help="TUI settings directory to check for saved keys.")
    doctor_cmd.set_defaults(handler=_cmd_doctor)

    providers_cmd = sub.add_parser("providers", help="Provider metadata commands.")
    providers_cmd.set_defaults(handler=_cmd_providers_list)
    providers_sub = providers_cmd.add_subparsers(dest="providers_command")
    providers_list = providers_sub.add_parser("list", help="List known providers, SDK modules, and key env vars.")
    providers_list.set_defaults(handler=_cmd_providers_list)
    show = providers_sub.add_parser("show", help="Explain provider setup without opening a connection or reading credentials.")
    show.add_argument("provider", help="SDK provider name or alias, or the TUI-only 'codex' bridge.")
    show.add_argument("--json", action="store_true", help="Emit setup metadata as JSON.")
    show.set_defaults(handler=_cmd_provider_show)
    models = providers_sub.add_parser("models", help="Show known model IDs without loading a model.")
    models.add_argument("provider", help="Provider name or alias from 'mtp providers list'.")
    models.add_argument("--refresh", action="store_true", help="Query the provider's metadata API instead of saved settings.")
    models.add_argument("--base-url", help="Literal loopback URL for one llama.cpp, Ollama, or LM Studio refresh.")
    models.add_argument("--json", action="store_true", help="Include catalog source and timestamp as JSON.")
    models.add_argument("--capabilities", action="store_true", help="Include advertised capabilities in JSON, when known.")
    models.add_argument("--session-db", default=str(Path.home() / ".mtp" / "sessions"), help="Location of TUI provider settings.")
    models.set_defaults(handler=_cmd_provider_models)


    tui_cmd = sub.add_parser("tui", help="Launch interactive TUI for MTP + Codex bridge.")
    tui_cmd.add_argument(
        "--backend",
        choices=[
            "huggingface", "deepinfra", "dashscope", "nvidia_nim", "digitalocean", "openai_responses",
            "azure_openai", "xai", "bedrock", "vertex",
            "codex",
            "openai",
            "groq",
            "claude",
            "gemini",
            "openrouter",
            "mistral",
            "cohere",
            "sambanova",
            "cerebras",
            "deepseek",
            "togetherai",
            "fireworksai",
            "xiaomi",
            "ollama",
            "lmstudio",
        ],
        default="codex",
        help="Chat backend to use.",
    )
    tui_cmd.add_argument(
        "--codex-model",
        default=None,
        help="Model for Codex backend. Defaults to Codex's configured model.",
    )
    tui_cmd.add_argument("--openai-model", default=None, help="Override the saved OpenAI model for this launch.")
    tui_cmd.add_argument("--max-rounds", type=_round_limit, default=6, help="Round limit for MTP providers, from 1 to 1000.")
    tui_cmd.add_argument("--cwd", default=".", help="Working directory used by tools and Codex backend.")
    tui_cmd.add_argument(
        "--session-db",
        default=str(Path.home() / ".mtp" / "sessions"),
        help="Directory used to persist TUI chat sessions (centralized storage).",
    )
    tui_cmd.add_argument(
        "--session-id",
        default=None,
        help="Optional existing session id to load on startup.",
    )
    tui_cmd.add_argument(
        "--thinking", "--reasoning-effort",
        dest="reasoning_effort",
        choices=["none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"],
        default="medium",
        help="Reasoning effort preference used by codex backend.",
    )
    tui_cmd.add_argument(
        "--mode",
        choices=["plan", "code", "debug", "review"],
        default="code",
        help="MTP harness mode for SDK providers.",
    )
    tui_cmd.add_argument("--autoresearch", action="store_true", help="Enable autoresearch for MTP SDK provider backends.")
    tui_cmd.add_argument(
        "--research-instructions",
        default=None,
        help="Custom research instructions for MTP SDK provider backends when autoresearch is enabled.",
    )
    tui_cmd.set_defaults(handler=_cmd_tui)

    agent_os_cmd = sub.add_parser("agent-os", help="Launch Streamlit Agent OS UI.")
    agent_os_cmd.set_defaults(handler=_cmd_agent_os)

    codebase_cmd = sub.add_parser("codebase", help="Codebase memory and indexing commands.")
    codebase_sub = codebase_cmd.add_subparsers(dest="codebase_command", required=True)
    memory_cmd = codebase_sub.add_parser("memory", help="Turn codebase memory on/off and scan the project.")
    memory_cmd.add_argument("--path", default=None, help="Project root to index. Defaults to detected root.")
    memory_state = memory_cmd.add_mutually_exclusive_group()
    memory_state.add_argument("--on", action="store_true", help="Enable memory and scan without prompting.")
    memory_state.add_argument("--off", action="store_true", help="Disable memory without scanning.")
    memory_cmd.set_defaults(handler=_cmd_codebase_memory)

    codebase_status = codebase_sub.add_parser("status", help="Show codebase memory status.")
    codebase_status.add_argument("--path", default=None, help="Project root. Defaults to detected root.")
    codebase_status.set_defaults(handler=_cmd_codebase_status)

    codebase_search = codebase_sub.add_parser("search", help="Search an enabled, saved codebase index without rescanning.")
    codebase_search.add_argument("query", help="Search text (up to 512 characters).")
    codebase_search.add_argument("--path", default=None, help="Project root. Defaults to detected root.")
    codebase_search.add_argument("--limit", type=int, default=20, metavar="N", help="Return 1 to 100 hits (default: 20).")
    codebase_search.add_argument("--json", action="store_true", help="Emit search hits as JSON.")
    codebase_search.set_defaults(handler=_cmd_codebase_search)

    return parser


def main(argv: Iterable[str] | None = None) -> int:
    parser = build_parser()
    tokens = list(sys.argv[1:] if argv is None else argv)
    # argparse treats a bare "--" specially even inside REMAINDER; preserve
    # the original tail rather than asking it to interpret script arguments.
    script_args = None
    if tokens[:1] == ["run"] and "--script-args" in tokens:
        index = tokens.index("--script-args")
        if "--" not in tokens[:index]:
            script_args, tokens = tokens[index + 1:], tokens[:index + 1]
    args = parser.parse_args(tokens)
    if script_args is not None:
        args.script_args = script_args
    handler = getattr(args, "handler", None)
    if handler is None:
        parser.print_help()
        return 1
    return int(handler(args))


if __name__ == "__main__":
    raise SystemExit(main())
