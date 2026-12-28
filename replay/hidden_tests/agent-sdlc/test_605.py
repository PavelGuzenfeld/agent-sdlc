import json
import os
import re
from pathlib import Path

import pytest
from gate_repo import CHECKOUT, git, run_gate

from mutation_gate.repo import Config, Repo

DEAD_PID = 2**22 + 12345


@pytest.fixture
def worktree(tmp_path):
    root = tmp_path / "wt"
    root.mkdir()
    git(root, "init", "-q")
    return root.resolve()


def _lock(worktree: Path, pid: int) -> None:
    key = Repo(root=worktree, origin="", remotes=(), config=Config()).key
    lock = worktree.parent / "home" / ".cache" / "mutation-gate" / key / "lock"
    lock.parent.mkdir(parents=True)
    lock.write_text(str(pid))


def _edit(worktree: Path, path: Path, key: str = "file_path"):
    return run_gate(worktree, module="mutation_gate.edit_lock", stdin=json.dumps({"tool_input": {key: str(path)}}))


@pytest.mark.parametrize("name", ["src.py", "tests/test_src.py"])
def test_an_edit_in_a_worktree_the_gate_is_mutating_is_denied_with_the_message(worktree, name):
    _lock(worktree, os.getpid())
    run = _edit(worktree, worktree / name)
    assert run.returncode == 2
    assert run.stderr.strip() == (
        f"mutation-gate (pid {os.getpid()}) is mutating {worktree}; edits there are lost "
        "or corrupt the run. Wait for it to finish, then retry."
    )


def test_a_notebook_edit_in_a_locked_worktree_is_denied(worktree):
    _lock(worktree, os.getpid())
    assert _edit(worktree, worktree / "n.ipynb", "notebook_path").returncode == 2


def test_a_lock_held_by_a_dead_pid_allows_the_edit(worktree):
    _lock(worktree, DEAD_PID)
    assert _edit(worktree, worktree / "src.py").returncode == 0


def test_a_worktree_with_no_lock_allows_the_edit(worktree):
    assert _edit(worktree, worktree / "src.py").returncode == 0


def test_a_file_outside_any_git_repo_allows_the_edit(worktree, tmp_path):
    _lock(worktree, os.getpid())
    assert _edit(worktree, tmp_path / "notes.txt").returncode == 0


def test_a_lock_on_another_worktree_allows_the_edit(worktree, tmp_path):
    _lock(worktree, os.getpid())
    free = tmp_path / "free"
    free.mkdir()
    git(free, "init", "-q")
    assert _edit(worktree, free / "src.py").returncode == 0


@pytest.mark.parametrize("tool", ["Edit", "Write", "NotebookEdit"])
def test_the_hook_is_registered_for_every_editing_tool(tool):
    hooks = json.loads((CHECKOUT / "hooks" / "hooks.json").read_text())["hooks"]["PreToolUse"]
    commands = [h["command"] for e in hooks if re.fullmatch(e["matcher"], tool) for h in e["hooks"]]
    assert any("mutation_gate.edit_lock" in command for command in commands)
