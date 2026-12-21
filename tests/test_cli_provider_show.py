from __future__ import annotations

import json
import socket
import tomllib
from pathlib import Path

import pytest

from mtp.cli.main import main
from mtp.cli.providers import ProviderInfo, describe_provider, list_providers


@pytest.mark.parametrize(("query", "name", "extra", "discovery"), [
    ("nvidia-nim", "nvidia_nim", "nvidia-nim", "provider_api"),
    ("DigitalOcean", "digitalocean", "digitalocean", "provider_api"),
    ("claude", "anthropic", "anthropic", "provider_api"),
    ("AzureOpenAI", "azure_openai", "azure-openai", "manual"),
    ("Ollama", "ollama", "ollama", "configured_server"),
    ("MockPlannerProvider", "mock", None, "none"),
    ("codex", "codex", None, "external"),
])
def test_provider_show_offline(query, name, extra, discovery, capsys, monkeypatch):
    from mtp.cli import tui_model_catalog, tui_settings

    def unexpected(*args, **kwargs):
        pytest.fail("provider show must not access settings, credentials or sockets")

    monkeypatch.setattr(socket, "create_connection", unexpected)
    monkeypatch.setattr(tui_model_catalog, "discover_provider_models", unexpected)
    monkeypatch.setattr(tui_settings, "read_provider_settings", unexpected)
    monkeypatch.setattr(tui_settings, "provider_api_key", unexpected)
    monkeypatch.setenv("DIGITALOCEAN_MODEL_ACCESS_KEY", "test-value-not-on-wire")
    assert main(["providers", "show", query, "--json"]) == 0
    output = capsys.readouterr()
    assert "test-value-not-on-wire" not in output.out + output.err
    data = json.loads(output.out)
    assert (data["name"], data["install_extra"], data["model_discovery"]) == (name, extra, discovery)


def test_provider_show_text_and_missing_provider(capsys):
    assert main(["providers", "show", "nvidia_nim"]) == 0
    assert 'pip install "mtpx[nvidia-nim]"' in capsys.readouterr().out
    assert main(["providers", "show", "unknown-provider", "--json"]) == 1
    assert "Unknown provider" in capsys.readouterr().err


def test_registry_install_extras_exist_in_project_metadata():
    metadata = Path(__file__).resolve().parents[1] / "pyproject.toml"
    extras = tomllib.loads(metadata.read_text(encoding="utf-8"))["project"]["optional-dependencies"]
    for provider in list_providers():
        info = describe_provider(provider.name)
        assert info is not None
        assert provider.sdk_module is None or info["install_extra"] in extras


def test_dotted_sdk_presence_does_not_import_parent(tmp_path, monkeypatch):
    root = tmp_path / "fixture_sdk"
    root.mkdir()
    (root / "__init__.py").write_text("raise RuntimeError('SDK imported')", encoding="utf-8")
    (root / "adapter.py").write_text("", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    assert ProviderInfo("test", "T", "Example", "fixture_sdk.adapter", None).sdk_installed()
    assert not ProviderInfo("test", "T", "Example", "fixture_sdk.absent", None).sdk_installed()
