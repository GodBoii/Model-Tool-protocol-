"""Metadata-only commands should not load the provider/agent stack on startup."""

import os
from pathlib import Path
import subprocess
import sys

import pytest

import mtp


@pytest.mark.parametrize("args,expected", [
    (("providers", "models", "ollama", "--refresh", "--base-url", "http://localhost"), "literal loopback"),
    (("doctor", "--provider", "azure-openai"), "azure_openai.endpoint"),
])
def test_provider_metadata_works_without_loading_the_agent(args, expected, tmp_path):
    # Use a fresh interpreter: the normal suite imports the SDK in conftest.
    # Both invocations are offline and intentionally return a warning/error.
    program = (
        "import sys\n"
        "from mtp.cli.main import main\n"
        "assert main(sys.argv[1:]) == 1\n"
        "assert 'mtp.agent' not in sys.modules\n"
        "assert 'mtp.providers.compatible_provider' not in sys.modules\n"
        "assert 'mtp.providers.azure_provider' not in sys.modules\n"
    )
    env = {
        **os.environ,
        "PYTHONPATH": str(Path(mtp.__file__).resolve().parents[1]),
        "AZURE_OPENAI_ENDPOINT": "https://fixture.invalid/openai/deployments/old",
    }
    proc = subprocess.run(
        [sys.executable, "-c", program, *args, "--session-db", str(tmp_path / "settings")],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=15,
    )
    assert proc.returncode == 0, proc.stderr
    assert expected in proc.stdout + proc.stderr
