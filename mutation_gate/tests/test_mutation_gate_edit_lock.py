"""Intent: #605 — a PreToolUse Edit|Write|NotebookEdit payload for a file in a worktree
whose mutation-gate lock holds a live pid exits 2 with a message naming the pid and
worktree; a dead pid, no lock, a path outside any git repo, or a lock on another
worktree exits 0."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from mutation_gate import edit_lock, repo as repo_mod, runner

ROOT = Path(__file__).parents[2]
DEAD_PID = 2**22 + 12345

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path.resolve()


def _write_lock(cache: Path, worktree: Path, pid: int) -> None:
    repo = repo_mod.Repo(root=worktree, origin="", remotes=(), config=repo_mod.Config())
    lock = cache / "mutation-gate" / repo.key / "lock"
    lock.parent.mkdir(parents=True)
    lock.write_text(str(pid))


def _run_hook(home: Path, payload: dict) -> subprocess.CompletedProcess:
    env = {**os.environ, "HOME": str(home), "PYTHONPATH": str(ROOT)}
    return subprocess.run(
        [sys.executable, "-P", "-m", "mutation_gate.edit_lock"],
        input=json.dumps(payload), capture_output=True, text=True, env=env,
    )


@pytest.fixture
def home(tmp_path) -> Path:
    return tmp_path / "home"


@needs_git
def test_edit_inside_a_worktree_the_gate_is_mutating_is_denied_with_the_pid_and_worktree(tmp_path, home):
    worktree = _init_repo(tmp_path / "wt")
    _write_lock(home / ".cache", worktree, os.getpid())
    result = _run_hook(home, {"tool_input": {"file_path": str(worktree / "src.py")}})
    assert result.returncode == 2
    assert result.stderr == (
        f"mutation-gate (pid {os.getpid()}) is mutating {worktree}; edits there are lost "
        "or corrupt the run. Wait for it to finish, then retry.\n"
    )


@pytest.fixture
def cache(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr(runner, "CACHE_ROOT", tmp_path / "cache" / "mutation-gate")
    return tmp_path / "cache"


def _decide(path: Path) -> str | None:
    return edit_lock.denial({"tool_input": {"file_path": str(path)}})


@needs_git
def test_a_lock_held_by_a_live_pid_denies_a_test_file_as_well_as_a_source_file(tmp_path, cache):
    worktree = _init_repo(tmp_path / "wt")
    _write_lock(cache, worktree, os.getpid())
    assert _decide(worktree / "src.py")
    assert _decide(worktree / "tests" / "test_src.py")


@needs_git
def test_a_lock_held_by_a_dead_pid_allows_the_edit(tmp_path, cache):
    worktree = _init_repo(tmp_path / "wt")
    _write_lock(cache, worktree, DEAD_PID)
    assert _decide(worktree / "src.py") is None


@needs_git
def test_a_worktree_with_no_lock_allows_the_edit(tmp_path, cache):
    worktree = _init_repo(tmp_path / "wt")
    assert _decide(worktree / "src.py") is None


def test_a_file_outside_any_git_repo_allows_the_edit(tmp_path, cache):
    assert _decide(tmp_path / "notes.txt") is None


@needs_git
def test_a_lock_on_another_worktree_does_not_deny_this_one(tmp_path, cache):
    locked = _init_repo(tmp_path / "locked")
    free = _init_repo(tmp_path / "free")
    _write_lock(cache, locked, os.getpid())
    assert _decide(free / "src.py") is None


@needs_git
def test_a_new_file_in_a_directory_that_does_not_exist_yet_is_still_denied(tmp_path, cache):
    worktree = _init_repo(tmp_path / "wt")
    _write_lock(cache, worktree, os.getpid())
    assert _decide(worktree / "new" / "deep" / "mod.py")


@needs_git
def test_a_notebook_edit_payload_is_checked_by_its_notebook_path(tmp_path, cache):
    worktree = _init_repo(tmp_path / "wt")
    _write_lock(cache, worktree, os.getpid())
    payload = {"tool_input": {"notebook_path": str(worktree / "n.ipynb")}}
    assert edit_lock.denial(payload)


def test_a_payload_with_no_path_allows_the_edit(cache):
    assert edit_lock.denial({"tool_input": {}}) is None


@needs_git
def test_edit_in_a_worktree_with_no_lock_exits_zero_with_no_output(tmp_path, home):
    worktree = _init_repo(tmp_path / "wt")
    result = _run_hook(home, {"tool_input": {"file_path": str(worktree / "src.py")}})
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


@needs_git
def test_a_nested_file_is_denied_naming_the_worktree_root_not_its_directory(tmp_path, cache):
    worktree = _init_repo(tmp_path / "wt")
    (worktree / "pkg").mkdir()
    _write_lock(cache, worktree, os.getpid())
    assert f"is mutating {worktree};" in _decide(worktree / "pkg" / "mod.py")


@needs_git
def test_a_linked_worktree_of_a_locked_repo_is_not_denied(tmp_path, cache):
    main = _init_repo(tmp_path / "main")
    linked = tmp_path / "linked"
    subprocess.run(["git", "-C", str(main), "worktree", "add", "-q", "--orphan", "-b", "linked", str(linked)], check=True)
    _write_lock(cache, main, os.getpid())
    assert _decide(linked.resolve() / "src.py") is None
    assert _decide(main / "src.py")


@needs_git
def test_a_notebook_edit_payload_exits_two(tmp_path, home):
    worktree = _init_repo(tmp_path / "wt")
    _write_lock(home / ".cache", worktree, os.getpid())
    result = _run_hook(home, {"tool_input": {"notebook_path": str(worktree / "n.ipynb")}})
    assert result.returncode == 2
