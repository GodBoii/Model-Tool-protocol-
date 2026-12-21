from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

from mtp.cli.main import main


def test_project_imports_sibling_and_isolates_caller(tmp_path, capfd):
    projects = (tmp_path / "first", tmp_path / "second")
    cwd = Path.cwd()
    args = sys.argv[:]
    for project in projects:
        source = project / "nested scripts"
        source.mkdir(parents=True)
        (source / "mtp_fixture_helper.py").write_text(f"IDENTITY = {project.name!r}\n")
        (source / "start.py").write_text(
            "from mtp_fixture_helper import IDENTITY\n"
            "import json, os, sys\n"
            "print(json.dumps([IDENTITY, os.getcwd(), sys.argv]))\n"
        )
        assert main(["run", str(project), "--entry", "nested scripts/start.py"]) == 0
        assert json.loads(capfd.readouterr().out.splitlines()[-1]) == [
            project.name, str(project), [str(source / "start.py")]
        ]
    assert Path.cwd() == cwd
    assert sys.argv == args
    assert "mtp_fixture_helper" not in sys.modules


@pytest.mark.parametrize("label", ["--help", "name with spaces", "literal * and ;", "", "--entry", "--"])
def test_project_receives_literal_arguments(tmp_path, capfd, label):
    (tmp_path / "main.py").write_text("import json, sys\nprint(json.dumps(sys.argv[1:]))\n")
    assert main(["run", "--path", str(tmp_path), "--script-args", "--label", label]) == 0
    assert json.loads(capfd.readouterr().out.splitlines()[-1]) == ["--label", label]


def test_project_exit_code_and_stderr_are_preserved(tmp_path, capfd):
    (tmp_path / "server.py").write_text('import sys\nprint("project warning", file=sys.stderr)\nsys.exit(23)\n')
    assert main(["run", str(tmp_path)]) == 23
    assert "project warning" in capfd.readouterr().err
