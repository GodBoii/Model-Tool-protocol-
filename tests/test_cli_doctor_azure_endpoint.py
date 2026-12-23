"""Azure doctor must use the runtime URL rules without auth or I/O."""

import json
import socket
import sys

import pytest

from mtp.cli import doctor
from mtp.cli.main import main
from mtp.cli.providers import ProviderInfo
from mtp.providers.azure_provider import AzureOpenAIResponsesToolCallingProvider

_RESOURCE = "https://doctor-test-resource.invalid"
_KEY = "doctor-test-value-is-not-a-real-api-key"


@pytest.fixture
def offline_doctor(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(doctor, "load_dotenv_if_available", lambda: None)
    monkeypatch.setattr(doctor, "_check_dotenv", lambda: doctor.DoctorItem("dotenv", "OK", "test fixture"))
    monkeypatch.setattr(ProviderInfo, "sdk_installed", lambda self: True)
    monkeypatch.delenv("AZURE_OPENAI_ENDPOINT", raising=False)
    monkeypatch.delenv("AZURE_OPENAI_API_KEY", raising=False)
    # The metadata availability check above is not permission to import
    # real SDK packages or create an adapter, even when diagnosing Entra.
    monkeypatch.setitem(sys.modules, "openai", None)
    monkeypatch.setitem(sys.modules, "azure.identity", None)

    def unexpected(*args, **kwargs):
        pytest.fail("doctor must not use network or construct a provider")

    monkeypatch.setattr(AzureOpenAIResponsesToolCallingProvider, "__init__", unexpected)
    monkeypatch.setattr(socket.socket, "connect", unexpected)
    monkeypatch.setattr(socket.socket, "connect_ex", unexpected)
    monkeypatch.setattr(socket, "getaddrinfo", unexpected)


def _settings(tmp_path, **azure):
    path = tmp_path / "tui_provider_settings.json"
    value = json.dumps({"providers": {"azure_openai": {"model": "demo-deployment", **azure}}}).encode()
    path.write_bytes(value)
    return path, value


def _row(out, field):
    return next(line.strip().split(None, 2)[1:] for line in out.splitlines() if line.startswith(field + " "))


@pytest.mark.parametrize("alias", ["azure_openai", "azure-openai", "AzureOpenAI", "AzureOpenAIResponsesToolCallingProvider"])
@pytest.mark.parametrize("entra", [True, False])
@pytest.mark.parametrize("suffix", ["", "/openai/v1/"])
def test_valid_azure_endpoint_with_entra_or_mock_key(
    alias, entra, suffix, offline_doctor, tmp_path, monkeypatch, capsys,
):
    entry = {"use_entra": entra}
    if entra:
        entry["base_url"] = _RESOURCE + suffix
    else:
        monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", _RESOURCE + suffix)
        monkeypatch.setenv("AZURE_OPENAI_API_KEY", _KEY)
    path, original = _settings(tmp_path, **entry)
    assert main(["doctor", "--provider", alias, "--provider", "llama.cpp", "--session-db", str(tmp_path)]) == 0
    out, err = capsys.readouterr()
    assert _row(out, "azure_openai.endpoint") == ["OK", "configured"]
    assert _row(out, "azure_openai.credentials")[0] == "OK"
    assert _row(out, "llamacpp.credentials")[0] == "INFO"
    auth_detail = "account access is unverified" if entra else "Key from AZURE_OPENAI_API_KEY"
    assert auth_detail in out
    assert not err and _RESOURCE not in out and _KEY not in out
    assert path.read_bytes() == original and list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("bad", [
    _RESOURCE + "/openai/deployments/demo/chat/completions",
    _RESOURCE + "?fixture-private-field=ignore",
    "doctor-test-resource.invalid",
    {"private-fixture-key": "not-a-url"},
])
def test_invalid_azure_endpoint_warns_without_echoing_the_setting(
    bad, offline_doctor, tmp_path, monkeypatch, capsys,
):
    # Saved endpoint wins over a valid environment value as at runtime.
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", _RESOURCE)
    path, original = _settings(tmp_path, base_url=bad, api_key=_KEY)
    assert main(["doctor", "--provider", "azure-openai", "--session-db", str(tmp_path)]) == 1
    out, err = capsys.readouterr()
    assert _row(out, "azure_openai.endpoint") == ["WARN", "not a resource root or /openai/v1 URL; use provider setup"]
    assert _row(out, "azure_openai.credentials")[0] == "OK"
    assert not err and all(x not in out for x in (_RESOURCE, _KEY, "fixture-private-field", "private-fixture-key"))
    assert path.read_bytes() == original and list(tmp_path.iterdir()) == [path]


def test_missing_endpoint_and_other_azure_warnings_still_fail(offline_doctor, tmp_path, monkeypatch, capsys):
    _settings(tmp_path, use_entra=True)
    args = ["doctor", "--provider", "azure_openai", "--session-db", str(tmp_path)]
    assert main(args) == 1
    out, unused_err = capsys.readouterr()
    assert _row(out, "azure_openai.endpoint") == ["WARN", "missing; use provider setup"]
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", _RESOURCE)
    monkeypatch.setattr(ProviderInfo, "sdk_installed", lambda self: False)
    assert main(args) == 1
    out, unused_err = capsys.readouterr()
    assert _row(out, "azure_openai.endpoint") == ["OK", "configured"]
    assert _row(out, "azure_openai.sdk") == ["WARN", "openai missing"]


def test_valid_endpoint_does_not_mask_missing_credentials(offline_doctor, tmp_path, capsys):
    _settings(tmp_path, base_url=_RESOURCE)
    args = ["doctor", "--provider", "azure_openai", "--session-db", str(tmp_path)]
    assert main(args) == 1
    out = capsys.readouterr().out
    assert _row(out, "azure_openai.endpoint") == ["OK", "configured"]
    assert _row(out, "azure_openai.credentials")[0] == "WARN"
