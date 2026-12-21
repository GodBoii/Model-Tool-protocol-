import subprocess
import sys
import tomllib

from mtp.cli.main import main


def test_offline_plan_is_runnable_without_provider_setup(tmp_path, monkeypatch, capfd):
    name = "seat-plan"
    assert main(["new", name, "--template", "offline-plan", "--dir", str(tmp_path)]) == 0
    project = tmp_path / name
    assert {path.name for path in project.iterdir()} == {"app.py", "README.md", "pyproject.toml"}
    metadata = tomllib.loads((project / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert metadata["dependencies"] == ["mtpx"] and metadata["name"] == name
    monkeypatch.chdir(tmp_path)
    assert main(["run", name]) == 0
    assert capfd.readouterr().out.splitlines()[-1] == "Total seats: 26"
    result = subprocess.run([sys.executable, "app.py", "--groups", "0", "--spare", "2"],
                            cwd=project, capture_output=True, text=True)
    assert (result.returncode, result.stdout.strip()) == (0, "Total seats: 2")
    assert main(["run", name, "--script-args", "--seats", "-1"]) == 2
    assert "must be nonnegative" in capfd.readouterr().err
