import json
import subprocess
import sys
from pathlib import Path

import pytest

from synps import host, launch

# Runs the synps entry point in a fresh interpreter, then reports, even after the CLI's sys.exit, whether the CLI library was imported.
SCRIPT = """import sys
from synps.launch import main
try:
    main()
finally:
    print('typer' in sys.modules, file=sys.stderr)
"""


def run(root: Path, args: list[str], payload: dict) -> subprocess.CompletedProcess:
    payload = {"cwd": str(root), "session_id": "s1"} | payload
    return subprocess.run([sys.executable, "-c", SCRIPT, *args], input=json.dumps(payload).encode(),
                          capture_output=True, cwd=root, check=True)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    decisions = tmp_path / "knowledge" / "decisions"
    decisions.mkdir(parents=True)
    (tmp_path / "README.md").write_text("x", encoding="utf-8")
    (decisions / "2026-11-02-cache.md").write_text(
        "---\nid: 2026-11-02-cache\ntype: decision\ntitle: Cache GET responses\nevidence: [README.md]\n---\nWhy.\n",
        encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    return tmp_path


def test_hook_prompt_skips_the_cli_library(root):
    result = run(root, ["hook", "prompt"], {"prompt": "cache"})

    assert result.stdout.decode("utf-8").startswith("2026-11-02-cache | Cache GET responses")
    assert result.stderr.decode().strip() == "False"


@pytest.mark.parametrize("args", [["hook", "stop"], ["status", "--hook"]])
def test_other_hooks_skip_the_cli_library(root, args):
    assert run(root, args, {}).stderr.decode().strip() == "False"


def test_a_failing_hook_prints_one_warning_line(tmp_path):
    result = run(tmp_path, ["hook", "prompt"], {"prompt": "cache"})

    assert result.stdout.decode().startswith("synps: no knowledge/ folder found")
    assert result.stdout.decode().count("\n") == 1


def test_other_commands_use_the_cli(root):
    result = run(root, ["search", "cache"], {})

    assert result.stdout.decode().startswith("2026-11-02-cache | Cache GET responses")
    assert result.stderr.decode().strip() == "True"


def test_every_installed_hook_takes_the_fast_path():
    assert {tuple(args) for _, args in host.HOOKS.values()} == set(launch.HOOKS)
