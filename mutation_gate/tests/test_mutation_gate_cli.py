"""Intent: dotfiles#61 — a lock held by a concurrent run must skip the Stop
hook (--worktree), not refuse it; --staged has no fallback and still refuses.
dotfiles#62 — a report a green pre-commit hook would swallow must still land
on disk. dotfiles#68 item 1 — the Stop hook's process cwd is the session's
launch directory, not wherever a Bash `cd` took the shell; --worktree must
read the real one from the hook's JSON payload on stdin, and --staged must
never touch stdin at all. #181 — the saved report is headed by what was
reviewed (the staged tree, or HEAD plus a dirty marker) and a UTC timestamp,
so a report left over from an earlier commit can't pass as fresh, and a
rerun overwrites the header rather than appending to it."""

import contextlib
import json
import os
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import GDSCRIPT_SGCONFIG, require_gdscript_parser
from mutation_gate import cli
from mutation_gate.repo import Config, GateError, LanguageConfig, Repo


class _FrozenClock:
    @staticmethod
    def now(tz):
        assert tz is timezone.utc
        return datetime(2026, 9, 24, 7, 30, 0, tzinfo=tz)


def _repo(tmp_path: Path) -> Repo:
    return Repo(root=tmp_path, origin="", remotes=(), config=Config())


def _no_ast_grep_on_path(monkeypatch) -> None:
    monkeypatch.setattr(cli.mutants.shutil, "which", lambda name: None)


def _not_a_git_repo(*args, **kwargs):
    raise GateError("fatal: not a git repository")


def _locked(repo):
    raise GateError(f"another mutation-gate is running in {repo.root.name}")


def _discover_spy(tmp_path, seen):
    def _discover(cwd=None):
        seen["cwd"] = cwd
        return _repo(tmp_path)
    return _discover


def test_worktree_skips_instead_of_refusing_when_the_repo_is_locked(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "discover", lambda cwd=None: _repo(tmp_path))
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.runner, "repo_lock", _locked)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    assert cli.main(["--worktree"]) == 0


def test_staged_still_refuses_when_the_repo_is_locked(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "discover", lambda cwd=None: _repo(tmp_path))
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.runner, "repo_lock", _locked)
    assert cli.main(["--staged"]) == 2


def test_staged_refuses_cleanly_when_ast_grep_is_missing_from_path(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "discover", lambda cwd=None: _repo(tmp_path))
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.runner, "repo_lock", lambda repo: contextlib.nullcontext())
    monkeypatch.setattr(cli.mutants, "changed_lines", lambda root, staged: {"foo.py": {1}})
    monkeypatch.setattr(cli.model_vv, "git", _not_a_git_repo)
    _no_ast_grep_on_path(monkeypatch)
    assert cli.main(["--staged"]) == 2
    err = capsys.readouterr().err
    assert err.count("\n") == 1
    assert "ast-grep" in err


def test_staged_skips_ast_grep_check_when_no_gated_file_changed(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "discover", lambda cwd=None: _repo(tmp_path))
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.runner, "repo_lock", lambda repo: contextlib.nullcontext())
    monkeypatch.setattr(cli.mutants, "changed_lines", lambda root, staged: {"README.md": {1}})
    monkeypatch.setattr(cli.model_vv, "git", _not_a_git_repo)
    _no_ast_grep_on_path(monkeypatch)
    assert cli.main(["--staged"]) == 0
    assert "ast-grep" not in capsys.readouterr().err


def test_staged_says_the_adversary_did_not_run_on_a_test_only_change(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "discover", lambda cwd=None: _repo(tmp_path))
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.runner, "repo_lock", lambda repo: contextlib.nullcontext())
    monkeypatch.setattr(cli.mutants, "changed_lines", lambda root, staged: {"tests/foo_test.sh": {1}})
    monkeypatch.setattr(cli.model_vv, "git", _not_a_git_repo)

    def _must_not_run(*args, **kwargs):
        raise AssertionError("adversary must not run on a test-only change")

    monkeypatch.setattr(cli.adversary, "run", _must_not_run)
    _no_ast_grep_on_path(monkeypatch)
    assert cli.main(["--staged"]) == 0
    err = capsys.readouterr().err
    assert ("mutation-gate: no gated source files in this change — "
            "no mutants, so no adversary review") in err.splitlines()


def test_staged_says_the_adversary_did_not_run_when_every_gated_file_is_waived_as_uncovered(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(cli, "discover", lambda cwd=None: _repo(tmp_path))
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.runner, "repo_lock", lambda repo: contextlib.nullcontext())
    monkeypatch.setattr(cli.mutants, "changed_lines", lambda root, staged: {"foo.py": {1}})
    monkeypatch.setattr(cli.mutants, "require_ast_grep", lambda: None)
    monkeypatch.setattr(cli.model_vv, "git", _not_a_git_repo)
    monkeypatch.setattr(cli, "_gate_file", lambda *a, **kw: (False, [], []))

    def _must_not_run(*args, **kwargs):
        raise AssertionError("adversary must not run when no gated file has covering tests")

    monkeypatch.setattr(cli.adversary, "run", _must_not_run)
    assert cli.main(["--staged"]) == 0
    err = capsys.readouterr().err
    assert ("mutation-gate: no covering tests for any gated file — "
            "no mutants to review, so no adversary review") in err.splitlines()


def test_staged_omits_the_no_covering_tests_line_when_the_adversary_does_run(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(cli, "discover", lambda cwd=None: _repo(tmp_path))
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.runner, "repo_lock", lambda repo: contextlib.nullcontext())
    monkeypatch.setattr(cli.mutants, "changed_lines", lambda root, staged: {"foo.py": {1}})
    monkeypatch.setattr(cli.mutants, "require_ast_grep", lambda: None)
    monkeypatch.setattr(cli.model_vv, "git", _not_a_git_repo)
    monkeypatch.setattr(cli, "_gate_file", lambda *a, **kw: (False, [], [Path("tests/x.py")]))
    monkeypatch.setattr(cli.adversary, "resolve_intent", lambda repo, prompt, session_prompt=None: None)
    monkeypatch.setattr(cli.adversary, "run", lambda tests, intent, note: "findings\n")
    monkeypatch.setattr(cli, "git", lambda *a, cwd=None: "treehash\n", raising=False)
    monkeypatch.setattr(cli, "CACHE_ROOT", tmp_path / "cache")
    assert cli.main(["--staged"]) == 0
    err = capsys.readouterr().err
    assert "no covering tests for any gated file" not in err


def _write_stale_report(cache: Path, key: str, header: str) -> Path:
    path = cache / key / "reports" / "adversary.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(header + "old findings\n")
    return path


def _git_write_tree(tree: str):
    def _git(*args, **kwargs):
        if args == ("write-tree",):
            return tree + "\n"
        raise AssertionError(f"unexpected git call: {args}")
    return _git


def test_staged_warns_the_saved_report_predates_a_test_only_change(tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path)
    cache = tmp_path / "cache"
    monkeypatch.setattr(cli, "discover", lambda cwd=None: repo)
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.runner, "repo_lock", lambda repo: contextlib.nullcontext())
    monkeypatch.setattr(cli.mutants, "changed_lines", lambda root, staged: {"tests/foo_test.sh": {1}})
    monkeypatch.setattr(cli.model_vv, "git", _not_a_git_repo)
    monkeypatch.setattr(cli, "CACHE_ROOT", cache)
    _write_stale_report(cache, repo.key, "reviewed: staged tree oldhash at 2026-09-24T06:00:00Z\n")
    monkeypatch.setattr(cli, "git", _git_write_tree("newhash"), raising=False)
    monkeypatch.setattr(cli, "datetime", _FrozenClock, raising=False)
    assert cli.main(["--staged"]) == 0
    err = capsys.readouterr().err.splitlines()
    assert ("mutation-gate: saved adversary report is from an earlier change — "
            "reviewed: staged tree oldhash at 2026-09-24T06:00:00Z") in err
    assert ("mutation-gate: no gated source files in this change — "
            "no mutants, so no adversary review") in err


def test_staged_warns_the_saved_report_predates_a_change_with_no_covering_tests(
    tmp_path, monkeypatch, capsys
):
    repo = _repo(tmp_path)
    cache = tmp_path / "cache"
    monkeypatch.setattr(cli, "discover", lambda cwd=None: repo)
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.runner, "repo_lock", lambda repo: contextlib.nullcontext())
    monkeypatch.setattr(cli.mutants, "changed_lines", lambda root, staged: {"foo.py": {1}})
    monkeypatch.setattr(cli.mutants, "require_ast_grep", lambda: None)
    monkeypatch.setattr(cli.model_vv, "git", _not_a_git_repo)
    monkeypatch.setattr(cli, "_gate_file", lambda *a, **kw: (False, [], []))
    monkeypatch.setattr(cli, "CACHE_ROOT", cache)
    _write_stale_report(cache, repo.key, "reviewed: staged tree oldhash at 2026-09-24T06:00:00Z\n")
    monkeypatch.setattr(cli, "git", _git_write_tree("newhash"), raising=False)
    monkeypatch.setattr(cli, "datetime", _FrozenClock, raising=False)

    def _must_not_run(*args, **kwargs):
        raise AssertionError("adversary must not run when no gated file has covering tests")

    monkeypatch.setattr(cli.adversary, "run", _must_not_run)
    assert cli.main(["--staged"]) == 0
    err = capsys.readouterr().err.splitlines()
    assert ("mutation-gate: saved adversary report is from an earlier change — "
            "reviewed: staged tree oldhash at 2026-09-24T06:00:00Z") in err


def test_staged_warns_the_saved_report_predates_a_no_adversary_run(tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path)
    cache = tmp_path / "cache"
    monkeypatch.setattr(cli, "discover", lambda cwd=None: repo)
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.runner, "repo_lock", lambda repo: contextlib.nullcontext())
    monkeypatch.setattr(cli.mutants, "changed_lines", lambda root, staged: {"foo.py": {1}})
    monkeypatch.setattr(cli.mutants, "require_ast_grep", lambda: None)
    monkeypatch.setattr(cli.model_vv, "git", _not_a_git_repo)
    monkeypatch.setattr(cli, "_gate_file", lambda *a, **kw: (False, [], [Path("tests/x.py")]))
    monkeypatch.setattr(cli, "CACHE_ROOT", cache)
    _write_stale_report(cache, repo.key, "reviewed: staged tree oldhash at 2026-09-24T06:00:00Z\n")
    monkeypatch.setattr(cli, "git", _git_write_tree("newhash"), raising=False)
    monkeypatch.setattr(cli, "datetime", _FrozenClock, raising=False)

    def _must_not_run(*args, **kwargs):
        raise AssertionError("adversary must not run under --no-adversary")

    monkeypatch.setattr(cli.adversary, "run", _must_not_run)
    assert cli.main(["--staged", "--no-adversary"]) == 0
    err = capsys.readouterr().err.splitlines()
    assert ("mutation-gate: saved adversary report is from an earlier change — "
            "reviewed: staged tree oldhash at 2026-09-24T06:00:00Z") in err


def test_staged_omits_the_stale_warning_when_the_saved_report_names_the_same_tree(
    tmp_path, monkeypatch, capsys
):
    repo = _repo(tmp_path)
    cache = tmp_path / "cache"
    monkeypatch.setattr(cli, "discover", lambda cwd=None: repo)
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.runner, "repo_lock", lambda repo: contextlib.nullcontext())
    monkeypatch.setattr(cli.mutants, "changed_lines", lambda root, staged: {"tests/foo_test.sh": {1}})
    monkeypatch.setattr(cli.model_vv, "git", _not_a_git_repo)
    monkeypatch.setattr(cli, "CACHE_ROOT", cache)
    _write_stale_report(cache, repo.key, "reviewed: staged tree samehash at 2026-09-24T06:00:00Z\n")
    monkeypatch.setattr(cli, "git", _git_write_tree("samehash"), raising=False)
    monkeypatch.setattr(cli, "datetime", _FrozenClock, raising=False)
    assert cli.main(["--staged"]) == 0
    assert capsys.readouterr().err == (
        "mutation-gate: no gated source files in this change — "
        "no mutants, so no adversary review\n"
    )


def test_staged_omits_the_stale_warning_when_no_report_is_saved(tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path)
    monkeypatch.setattr(cli, "discover", lambda cwd=None: repo)
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.runner, "repo_lock", lambda repo: contextlib.nullcontext())
    monkeypatch.setattr(cli.mutants, "changed_lines", lambda root, staged: {"tests/foo_test.sh": {1}})
    monkeypatch.setattr(cli.model_vv, "git", _not_a_git_repo)
    monkeypatch.setattr(cli, "CACHE_ROOT", tmp_path / "cache")

    def _boom(*args, **kwargs):
        raise AssertionError(f"must not call git when no report is saved: {args}")

    monkeypatch.setattr(cli, "git", _boom, raising=False)
    assert cli.main(["--staged"]) == 0
    assert capsys.readouterr().err == (
        "mutation-gate: no gated source files in this change — "
        "no mutants, so no adversary review\n"
    )


def test_staged_warns_on_a_saved_report_with_no_reviewed_header(tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path)
    cache = tmp_path / "cache"
    monkeypatch.setattr(cli, "discover", lambda cwd=None: repo)
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.runner, "repo_lock", lambda repo: contextlib.nullcontext())
    monkeypatch.setattr(cli.mutants, "changed_lines", lambda root, staged: {"tests/foo_test.sh": {1}})
    monkeypatch.setattr(cli.model_vv, "git", _not_a_git_repo)
    monkeypatch.setattr(cli, "CACHE_ROOT", cache)
    report = cache / repo.key / "reports" / "adversary.md"
    report.parent.mkdir(parents=True)
    report.write_text("no gaps found\n")
    monkeypatch.setattr(cli, "git", _git_write_tree("newhash"), raising=False)
    monkeypatch.setattr(cli, "datetime", _FrozenClock, raising=False)
    assert cli.main(["--staged"]) == 0
    err = capsys.readouterr().err.splitlines()
    assert "mutation-gate: saved adversary report is from an earlier change — no gaps found" in err


def test_staged_omits_the_stale_warning_when_the_adversary_runs_despite_a_stale_saved_report(
    tmp_path, monkeypatch, capsys
):
    repo = _repo(tmp_path)
    cache = tmp_path / "cache"
    monkeypatch.setattr(cli, "discover", lambda cwd=None: repo)
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.runner, "repo_lock", lambda repo: contextlib.nullcontext())
    monkeypatch.setattr(cli.mutants, "changed_lines", lambda root, staged: {"foo.py": {1}})
    monkeypatch.setattr(cli.mutants, "require_ast_grep", lambda: None)
    monkeypatch.setattr(cli.model_vv, "git", _not_a_git_repo)
    monkeypatch.setattr(cli, "_gate_file", lambda *a, **kw: (False, [], [Path("tests/x.py")]))
    monkeypatch.setattr(cli, "CACHE_ROOT", cache)
    _write_stale_report(cache, repo.key, "reviewed: staged tree oldhash at 2026-09-24T06:00:00Z\n")
    monkeypatch.setattr(cli, "git", _git_write_tree("newhash"), raising=False)
    monkeypatch.setattr(cli, "datetime", _FrozenClock, raising=False)
    monkeypatch.setattr(cli.adversary, "resolve_intent", lambda repo, prompt, session_prompt=None: None)
    monkeypatch.setattr(cli.adversary, "run", lambda tests, intent, note: "fresh findings\n")
    assert cli.main(["--staged"]) == 0
    assert "saved adversary report is from an earlier change" not in capsys.readouterr().err


def test_worktree_warns_the_saved_report_predates_a_skipped_run(tmp_path, monkeypatch, capsys):
    repo = _repo(tmp_path)
    cache = tmp_path / "cache"
    monkeypatch.setattr(cli, "discover", lambda cwd=None: repo)
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.runner, "repo_lock", lambda repo: contextlib.nullcontext())
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli.mutants, "changed_lines", lambda root, staged: {"tests/foo_test.sh": {1}})
    monkeypatch.setattr(cli.model_vv, "git", _not_a_git_repo)
    monkeypatch.setattr(cli, "CACHE_ROOT", cache)
    _write_stale_report(cache, repo.key, "reviewed: oldhead at 2026-09-24T06:00:00Z\n")

    def _git(*args, **kwargs):
        if args == ("rev-parse", "HEAD"):
            return "newhead\n"
        if args == ("status", "--porcelain"):
            return ""
        raise AssertionError(f"unexpected git call: {args}")

    monkeypatch.setattr(cli, "git", _git, raising=False)
    monkeypatch.setattr(cli, "datetime", _FrozenClock, raising=False)
    assert cli.main(["--worktree"]) == 0
    err = capsys.readouterr().err.splitlines()
    assert ("mutation-gate: saved adversary report is from an earlier change — "
            "reviewed: oldhead at 2026-09-24T06:00:00Z") in err


def test_worktree_omits_the_stale_warning_when_head_and_dirty_state_match(
    tmp_path, monkeypatch, capsys
):
    repo = _repo(tmp_path)
    cache = tmp_path / "cache"
    monkeypatch.setattr(cli, "discover", lambda cwd=None: repo)
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.runner, "repo_lock", lambda repo: contextlib.nullcontext())
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli.mutants, "changed_lines", lambda root, staged: {"tests/foo_test.sh": {1}})
    monkeypatch.setattr(cli.model_vv, "git", _not_a_git_repo)
    monkeypatch.setattr(cli, "CACHE_ROOT", cache)
    _write_stale_report(cache, repo.key, "reviewed: abc123 +dirty at 2026-09-24T06:00:00Z\n")

    def _git(*args, **kwargs):
        if args == ("rev-parse", "HEAD"):
            return "abc123\n"
        if args == ("status", "--porcelain"):
            return " M foo.py\n"
        raise AssertionError(f"unexpected git call: {args}")

    monkeypatch.setattr(cli, "git", _git, raising=False)
    monkeypatch.setattr(cli, "datetime", _FrozenClock, raising=False)
    assert cli.main(["--worktree"]) == 0
    err = capsys.readouterr().err
    assert "saved adversary report is from an earlier change" not in err


def test_staged_still_requires_ast_grep_when_a_gated_file_is_mixed_with_a_docs_file(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(cli, "discover", lambda cwd=None: _repo(tmp_path))
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.runner, "repo_lock", lambda repo: contextlib.nullcontext())
    monkeypatch.setattr(
        cli.mutants, "changed_lines", lambda root, staged: {"README.md": {1}, "foo.py": {1}}
    )
    monkeypatch.setattr(cli.model_vv, "git", _not_a_git_repo)
    _no_ast_grep_on_path(monkeypatch)
    assert cli.main(["--staged"]) == 2
    assert "ast-grep" in capsys.readouterr().err


def test_staged_requires_ast_grep_for_no_comments_when_only_a_test_file_changed(
    tmp_path, monkeypatch, capsys
):
    repo = Repo(root=tmp_path, origin="", remotes=(), config=Config(no_comments=True))
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("x = 1  # one\n")
    monkeypatch.setattr(cli, "discover", lambda cwd=None: repo)
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.runner, "repo_lock", lambda repo: contextlib.nullcontext())
    monkeypatch.setattr(
        cli.mutants, "changed_lines", lambda root, staged: {"tests/test_a.py": {1}}
    )
    monkeypatch.setattr(cli.model_vv, "git", _not_a_git_repo)
    _no_ast_grep_on_path(monkeypatch)
    assert cli.main(["--staged"]) == 2
    err = capsys.readouterr().err
    assert err == (
        "mutation-gate refused: ast-grep not found on PATH "
        "(./install.sh --deps, or pip install ast-grep-cli)\n"
    )


def test_staged_skips_ast_grep_check_for_no_comments_when_no_gated_file_changed(
    tmp_path, monkeypatch, capsys
):
    repo = Repo(root=tmp_path, origin="", remotes=(), config=Config(no_comments=True))
    (tmp_path / "README.md").write_text("hello\n")
    monkeypatch.setattr(cli, "discover", lambda cwd=None: repo)
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.runner, "repo_lock", lambda repo: contextlib.nullcontext())
    monkeypatch.setattr(cli.mutants, "changed_lines", lambda root, staged: {"README.md": {1}})
    monkeypatch.setattr(cli.model_vv, "git", _not_a_git_repo)
    _no_ast_grep_on_path(monkeypatch)
    assert cli.main(["--staged"]) == 0
    assert "ast-grep" not in capsys.readouterr().err


def test_staged_refuses_cleanly_when_git_is_missing_from_path(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert cli.main(["--staged", "--dry-run"]) == 2
    err = capsys.readouterr().err
    assert err.count("\n") == 1
    assert "git" in err


def test_worktree_reads_cwd_from_the_hook_stdin_json(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(cli, "discover", _discover_spy(tmp_path, seen))
    monkeypatch.setattr(cli, "skip_reason", lambda repo: "stop here")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(sys.stdin, "read", lambda: json.dumps({"cwd": str(tmp_path / "sub")}))
    assert cli.main(["--worktree"]) == 0
    assert seen["cwd"] == Path(tmp_path / "sub")


def test_worktree_falls_back_to_process_cwd_when_stdin_is_a_tty(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(cli, "discover", _discover_spy(tmp_path, seen))
    monkeypatch.setattr(cli, "skip_reason", lambda repo: "stop here")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    assert cli.main(["--worktree"]) == 0
    assert seen["cwd"] is None


def test_staged_never_reads_stdin_for_a_cwd(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(cli, "discover", _discover_spy(tmp_path, seen))
    monkeypatch.setattr(cli, "skip_reason", lambda repo: "stop here")

    def _boom():
        raise AssertionError("staged mode must not read stdin")

    monkeypatch.setattr(sys.stdin, "isatty", _boom)
    assert cli.main(["--staged"]) == 0
    assert seen["cwd"] is None


def test_write_report_saves_to_cache_root_keyed_by_repo(tmp_path, monkeypatch):
    cache = tmp_path / "cache"

    def _git(*args, **kwargs):
        if args == ("write-tree",):
            return "deadbeef\n"
        raise AssertionError(f"unexpected git call: {args}")

    monkeypatch.setattr(cli, "CACHE_ROOT", cache)
    monkeypatch.setattr(cli, "git", _git, raising=False)
    monkeypatch.setattr(cli, "datetime", _FrozenClock, raising=False)
    repo = _repo(tmp_path / "repo")
    path = cli._write_report(repo, "adversary", "findings text\n", staged=True)
    assert path == cache / repo.key / "reports" / "adversary.md"
    assert path.read_text() == (
        "reviewed: staged tree deadbeef at 2026-09-24T07:30:00Z\n"
        "findings text\n"
    )


def test_write_report_survives_a_surrogate_escaped_path_in_the_findings_text(
    tmp_path, monkeypatch
):
    """#249: a finding naming a non-UTF-8 path carries a lone surrogate;
    `write_text`'s strict default raised UnicodeEncodeError on it."""
    cache = tmp_path / "cache"

    def _git(*args, **kwargs):
        if args == ("write-tree",):
            return "deadbeef\n"
        raise AssertionError(f"unexpected git call: {args}")

    monkeypatch.setattr(cli, "CACHE_ROOT", cache)
    monkeypatch.setattr(cli, "git", _git, raising=False)
    monkeypatch.setattr(cli, "datetime", _FrozenClock, raising=False)
    repo = _repo(tmp_path / "repo")
    findings = "caf\udce9.py:1: added comment\n"
    path = cli._write_report(repo, "adversary", findings, staged=True)
    assert path.read_text() == (
        "reviewed: staged tree deadbeef at 2026-09-24T07:30:00Z\n"
        "caf\\udce9.py:1: added comment\n"
    )


def test_report_header_names_head_and_dirty_state_for_worktree_mode(tmp_path, monkeypatch):
    repo = _repo(tmp_path)

    def _git(*args, **kwargs):
        if args == ("rev-parse", "HEAD"):
            return "abc123\n"
        if args == ("status", "--porcelain"):
            return " M foo.py\n"
        raise AssertionError(f"unexpected git call: {args}")

    monkeypatch.setattr(cli, "git", _git, raising=False)
    monkeypatch.setattr(cli, "datetime", _FrozenClock, raising=False)
    header = cli._report_header(repo, staged=False)
    assert header == "reviewed: abc123 +dirty at 2026-09-24T07:30:00Z\n"


def test_report_header_names_head_with_no_dirty_marker_when_worktree_is_clean(
    tmp_path, monkeypatch
):
    repo = _repo(tmp_path)

    def _git(*args, **kwargs):
        if args == ("rev-parse", "HEAD"):
            return "abc123\n"
        if args == ("status", "--porcelain"):
            return ""
        raise AssertionError(f"unexpected git call: {args}")

    monkeypatch.setattr(cli, "git", _git, raising=False)
    monkeypatch.setattr(cli, "datetime", _FrozenClock, raising=False)
    header = cli._report_header(repo, staged=False)
    assert header == "reviewed: abc123 at 2026-09-24T07:30:00Z\n"


def test_staged_adversary_report_is_headed_by_the_reviewed_tree_and_rewritten_on_rerun(
    tmp_path, monkeypatch
):
    repo = _repo(tmp_path / "repo")
    (tmp_path / "repo").mkdir()
    cache = tmp_path / "cache"
    trees = ["treehasha", "treehashb"]

    def _git(*args, **kwargs):
        if args == ("write-tree",):
            return trees.pop(0) + "\n"
        raise AssertionError(f"unexpected git call: {args}")

    stamps = [
        datetime(2026, 9, 24, 7, 30, 0, tzinfo=timezone.utc),
        datetime(2026, 9, 24, 7, 31, 0, tzinfo=timezone.utc),
    ]

    class _AdvancingClock:
        @staticmethod
        def now(tz):
            assert tz is timezone.utc
            return stamps.pop(0)

    monkeypatch.setattr(cli, "discover", lambda cwd=None: repo)
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli, "CACHE_ROOT", cache)
    monkeypatch.setattr(cli.runner, "repo_lock", lambda repo: contextlib.nullcontext())
    monkeypatch.setattr(cli.mutants, "changed_lines", lambda root, staged: {"foo.py": {1}})
    monkeypatch.setattr(cli.mutants, "require_ast_grep", lambda: None)
    monkeypatch.setattr(cli.model_vv, "git", _not_a_git_repo)
    monkeypatch.setattr(cli, "_gate_file", lambda *a, **kw: (False, [], [Path("tests/x.py")]))
    monkeypatch.setattr(cli.adversary, "resolve_intent", lambda repo, prompt, session_prompt=None: None)
    monkeypatch.setattr(cli.adversary, "run", lambda tests, intent, note: "findings\n")
    monkeypatch.setattr(cli, "git", _git, raising=False)
    monkeypatch.setattr(cli, "datetime", _AdvancingClock, raising=False)

    report = cache / repo.key / "reports" / "adversary.md"

    assert cli.main(["--staged"]) == 0
    first = report.read_text()
    assert first == "reviewed: staged tree treehasha at 2026-09-24T07:30:00Z\nfindings\n"

    assert cli.main(["--staged"]) == 0
    second = report.read_text()
    assert second == "reviewed: staged tree treehashb at 2026-09-24T07:31:00Z\nfindings\n"
    assert second != first


def test_worktree_adversary_report_is_headed_by_head_and_dirty_state(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo")
    (tmp_path / "repo").mkdir()
    cache = tmp_path / "cache"

    def _git(*args, **kwargs):
        if args == ("rev-parse", "HEAD"):
            return "abc123\n"
        if args == ("status", "--porcelain"):
            return " M foo.py\n"
        raise AssertionError(f"unexpected git call: {args}")

    monkeypatch.setattr(cli, "discover", lambda cwd=None: repo)
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli, "CACHE_ROOT", cache)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli.runner, "repo_lock", lambda repo: contextlib.nullcontext())
    monkeypatch.setattr(cli.mutants, "changed_lines", lambda root, staged: {"foo.py": {1}})
    monkeypatch.setattr(cli.mutants, "require_ast_grep", lambda: None)
    monkeypatch.setattr(cli.model_vv, "git", _not_a_git_repo)
    monkeypatch.setattr(cli, "_gate_file", lambda *a, **kw: (False, [], [Path("tests/x.py")]))
    monkeypatch.setattr(cli.adversary, "resolve_intent", lambda repo, prompt, session_prompt=None: None)
    monkeypatch.setattr(cli.adversary, "run", lambda tests, intent, note: "findings\n")
    monkeypatch.setattr(cli, "git", _git, raising=False)
    monkeypatch.setattr(cli, "datetime", _FrozenClock, raising=False)

    assert cli.main(["--worktree"]) == 0
    report = cache / repo.key / "reports" / "adversary.md"
    assert report.read_text() == "reviewed: abc123 +dirty at 2026-09-24T07:30:00Z\nfindings\n"


def _write_transcript(tmp_path: Path, prompt: str) -> Path:
    path = tmp_path / "transcript.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in [
        {"type": "user", "message": {"role": "user", "content": prompt}},
        {"type": "assistant", "message": {"role": "assistant",
                                           "content": [{"type": "text", "text": "on it"}]}},
        {"type": "user", "message": {"role": "user",
                                      "content": [{"type": "tool_result",
                                                   "tool_use_id": "t1", "content": "ok"}]}},
        {"type": "user", "message": {"role": "user",
                                      "content": [{"type": "text",
                                                   "text": "[Request interrupted by user]"}]}},
        {"type": "user", "message": {"role": "user", "content":
            "<task-notification>\n<task-id>abc</task-id>\n</task-notification>"}},
        {"type": "assistant", "message": {"role": "assistant",
                                           "content": [{"type": "text", "text": "done"}]}},
    ]) + "\n")
    return path


def _stub_gate_to_pass(monkeypatch, tmp_path, cands):
    monkeypatch.setattr(cli.runner, "guard_clean_start", lambda repo: None)
    monkeypatch.setattr(cli.waivers, "load", lambda repo: [])
    monkeypatch.setattr(cli.mutants, "changed_lines", lambda root, staged: {"src/x.py": {1}})
    monkeypatch.setattr(cli.model_vv, "check", lambda *a: [])
    monkeypatch.setattr(cli.model_vv, "model_changed", lambda *a: False)
    monkeypatch.setattr(cli.mutants, "language_of", lambda f: "python")
    monkeypatch.setattr(cli.mutants, "require_ast_grep", lambda: None)
    monkeypatch.setattr(cli.coverage_map, "candidates", lambda *a: cands)
    monkeypatch.setattr(cli.coverage_map, "blob_hashes", lambda *a: ["h"])
    monkeypatch.setattr(cli.token, "is_valid", lambda *a: True)
    monkeypatch.setattr(cli, "CACHE_ROOT", tmp_path / "cache")

    def _git(*args, **kwargs):
        if args in (("rev-parse", "HEAD"), ("status", "--porcelain")):
            return ""
        raise AssertionError(f"unexpected git call: {args}")

    monkeypatch.setattr(cli, "git", _git, raising=False)


def _run_worktree_with_hook_stdin(monkeypatch, tmp_path, branch, transcript):
    seen = {}
    repo = _repo(tmp_path)
    monkeypatch.setattr(cli, "discover", lambda cwd=None: repo)
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.runner, "repo_lock", lambda repo: contextlib.nullcontext())
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(sys.stdin, "read", lambda: json.dumps(
        {"cwd": str(tmp_path), "transcript_path": str(transcript)}))
    monkeypatch.setattr(cli.adversary, "git", lambda *a, cwd=None: branch + "\n")

    def _capture_run(cands, intent, summary):
        seen["intent"] = intent
        return "no gaps found"

    monkeypatch.setattr(cli.adversary, "run", _capture_run)
    _stub_gate_to_pass(monkeypatch, tmp_path, [tmp_path / "t.py"])
    assert cli.main(["--worktree"]) == 0
    return seen["intent"]


def test_worktree_uses_the_transcripts_last_user_prompt_as_intent_on_a_non_ticket_branch(
    tmp_path, monkeypatch
):
    transcript = _write_transcript(tmp_path, "why is the decode failing at the boundary")
    intent = _run_worktree_with_hook_stdin(monkeypatch, tmp_path, "fix/utf-8-decode", transcript)
    assert intent is not None
    assert intent.source == "session prompt"
    assert intent.text == "why is the decode failing at the boundary"


def test_worktree_still_prefers_the_branchs_ticket_over_the_transcripts_prompt(
    tmp_path, monkeypatch
):
    transcript = _write_transcript(tmp_path, "unrelated chat text about some other topic")
    monkeypatch.setattr(cli.adversary, "_issue_body", lambda _r, n: (f"body of {n}", ""))
    intent = _run_worktree_with_hook_stdin(monkeypatch, tmp_path, "153-the-deferred-fix", transcript)
    assert intent is not None
    assert intent.source == "issue #153"
    assert intent.text == "body of 153"


def test_worktree_user_prompt_flag_wins_over_ticket_and_session_prompt(tmp_path, monkeypatch):
    seen = {}
    repo = _repo(tmp_path)
    transcript = _write_transcript(tmp_path, "unrelated chat text about some other topic")
    monkeypatch.setattr(cli, "discover", lambda cwd=None: repo)
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.runner, "repo_lock", lambda repo: contextlib.nullcontext())
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(sys.stdin, "read", lambda: json.dumps(
        {"cwd": str(tmp_path), "transcript_path": str(transcript)}))
    monkeypatch.setattr(cli.adversary, "git", lambda *a, cwd=None: "153-the-deferred-fix\n")
    monkeypatch.setattr(cli.adversary, "_issue_body", lambda *a: pytest.fail(
        "looked up a ticket instead of using the explicit --user-prompt flag"))

    def _capture_run(cands, intent, summary):
        seen["intent"] = intent
        return "no gaps found"

    monkeypatch.setattr(cli.adversary, "run", _capture_run)
    _stub_gate_to_pass(monkeypatch, tmp_path, [tmp_path / "t.py"])
    assert cli.main(["--worktree", "--user-prompt", "explicit override"]) == 0
    assert seen["intent"].source == "user prompt"
    assert seen["intent"].text == "explicit override"


def test_worktree_skips_the_adversary_cleanly_with_no_transcript_and_no_ticket(
    tmp_path, monkeypatch, capsys
):
    repo = _repo(tmp_path)
    monkeypatch.setattr(cli, "discover", lambda cwd=None: repo)
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.runner, "repo_lock", lambda repo: contextlib.nullcontext())
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(sys.stdin, "read", lambda: json.dumps({"cwd": str(tmp_path)}))
    monkeypatch.setattr(cli.adversary, "git", lambda *a, cwd=None: "fix/utf-8-decode\n")
    _stub_gate_to_pass(monkeypatch, tmp_path, [tmp_path / "t.py"])
    assert cli.main(["--worktree"]) == 0
    assert "adversary skipped" in capsys.readouterr().err


def test_worktree_uses_the_earlier_substantive_turn_when_the_latest_one_is_terse(
    tmp_path, monkeypatch
):
    path = tmp_path / "transcript.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in [
        {"type": "user", "message": {"role": "user",
                                      "content": "why is the decode failing at the boundary"}},
        {"type": "assistant", "message": {"role": "assistant",
                                           "content": [{"type": "text", "text": "fixed it"}]}},
        {"type": "user", "message": {"role": "user", "content": "LGTM"}},
    ]) + "\n")
    intent = _run_worktree_with_hook_stdin(monkeypatch, tmp_path, "fix/utf-8-decode", path)
    assert intent is not None
    assert intent.source == "session prompt"
    assert intent.text == "why is the decode failing at the boundary"


def test_worktree_finds_no_intent_when_every_turn_is_terse(tmp_path, monkeypatch):
    path = tmp_path / "transcript.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in [
        {"type": "user", "message": {"role": "user", "content": "sure"}},
        {"type": "user", "message": {"role": "user", "content": "LGTM"}},
    ]) + "\n")
    intent = _run_worktree_with_hook_stdin(monkeypatch, tmp_path, "fix/utf-8-decode", path)
    assert intent is None


def test_session_prompt_skips_tool_results_and_returns_the_real_user_text(tmp_path):
    transcript = _write_transcript(tmp_path, "the actual prompt about the failing boundary")
    assert cli._session_prompt(str(transcript)) == "the actual prompt about the failing boundary"


def test_session_prompt_is_none_without_a_transcript_path():
    assert cli._session_prompt(None) is None


def test_session_prompt_is_none_when_the_file_is_missing(tmp_path):
    assert cli._session_prompt(str(tmp_path / "missing.jsonl")) is None


def test_session_prompt_skips_a_bad_json_line_and_keeps_reading(tmp_path):
    path = tmp_path / "transcript.jsonl"
    path.write_text(
        json.dumps({"type": "user", "message": {"role": "user",
                                                  "content": "earlier prompt about the missing fix"}})
        + "\n{not json\n"
    )
    assert cli._session_prompt(str(path)) == "earlier prompt about the missing fix"


def test_session_prompt_is_none_when_every_user_entry_is_meta_or_a_tool_result(tmp_path):
    path = tmp_path / "transcript.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in [
        {"type": "user", "isMeta": True, "message": {"role": "user",
         "content": "Caveat: background summary of the previous session"}},
        {"type": "user", "message": {"role": "user",
                                      "content": [{"type": "tool_result", "content": "ok"}]}},
    ]) + "\n")
    assert cli._session_prompt(str(path)) is None


def test_session_prompt_uses_the_later_of_two_real_prompts(tmp_path):
    path = tmp_path / "transcript.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in [
        {"type": "user", "message": {"role": "user",
                                      "content": "first prompt about the initial failing task"}},
        {"type": "user", "message": {"role": "user",
                                      "content": "second prompt about the later failing task"}},
    ]) + "\n")
    assert cli._session_prompt(str(path)) == "second prompt about the later failing task"


def test_session_prompt_word_count_applies_to_the_joined_turn_not_each_block(tmp_path):
    path = tmp_path / "transcript.jsonl"
    path.write_text(json.dumps({"type": "user", "message": {"role": "user", "content": [
        {"type": "text", "text": "line one about the fix"},
        {"type": "text", "text": "line two about the test"},
    ]}}) + "\n")
    assert (cli._session_prompt(str(path))
            == "line one about the fix\nline two about the test")


def test_session_prompt_skips_a_transcript_line_that_is_not_a_json_object(tmp_path):
    path = tmp_path / "transcript.jsonl"
    path.write_text("\n".join([
        json.dumps(["not", "a", "dict"]),
        json.dumps({"type": "user", "message": {"role": "user",
                                                  "content": "earlier prompt about the missing fix"}}),
    ]) + "\n")
    assert cli._session_prompt(str(path)) == "earlier prompt about the missing fix"


def test_session_prompt_skips_a_terse_latest_turn_and_uses_the_substantive_earlier_one(tmp_path):
    path = tmp_path / "transcript.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in [
        {"type": "user", "message": {"role": "user",
                                      "content": "why is the decode failing at the boundary"}},
        {"type": "user", "message": {"role": "user", "content": "LGTM"}},
    ]) + "\n")
    assert cli._session_prompt(str(path)) == "why is the decode failing at the boundary"


def test_session_prompt_is_none_when_every_real_turn_is_terse(tmp_path):
    path = tmp_path / "transcript.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in [
        {"type": "user", "message": {"role": "user", "content": "sure"}},
        {"type": "user", "message": {"role": "user", "content": "what's left?"}},
        {"type": "user", "message": {"role": "user", "content": "LGTM"}},
    ]) + "\n")
    assert cli._session_prompt(str(path)) is None


def test_session_prompt_five_words_is_too_terse(tmp_path):
    path = tmp_path / "transcript.jsonl"
    path.write_text(json.dumps(
        {"type": "user", "message": {"role": "user", "content": "one two three four five"}}
    ) + "\n")
    assert cli._session_prompt(str(path)) is None


def test_session_prompt_six_words_is_substantive_enough(tmp_path):
    path = tmp_path / "transcript.jsonl"
    path.write_text(json.dumps(
        {"type": "user", "message": {"role": "user", "content": "one two three four five six"}}
    ) + "\n")
    assert cli._session_prompt(str(path)) == "one two three four five six"


def test_session_prompt_stops_at_a_compaction_boundary_rather_than_reading_through_it(tmp_path):
    path = tmp_path / "transcript.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in [
        {"type": "user", "message": {"role": "user",
                                      "content": "why is the decode failing at the boundary"}},
        {"type": "user", "isCompactSummary": True, "message": {"role": "user", "content":
            "This session is being continued from a previous conversation that ran out of context."}},
        {"type": "user", "message": {"role": "user", "content": "LGTM"}},
    ]) + "\n")
    assert cli._session_prompt(str(path)) is None


def test_session_prompt_reaches_a_substantive_turn_newer_than_the_compaction_boundary(tmp_path):
    path = tmp_path / "transcript.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in [
        {"type": "user", "message": {"role": "user",
                                      "content": "why is the decode failing at the boundary"}},
        {"type": "user", "isCompactSummary": True, "message": {"role": "user", "content":
            "This session is being continued from a previous conversation that ran out of context."}},
        {"type": "user", "message": {"role": "user",
                                      "content": "now the retry also fails at the same spot"}},
    ]) + "\n")
    assert cli._session_prompt(str(path)) == "now the retry also fails at the same spot"


def test_session_prompt_stops_at_the_nearest_of_two_compaction_boundaries(tmp_path):
    path = tmp_path / "transcript.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in [
        {"type": "user", "message": {"role": "user",
                                      "content": "why is the decode failing at the boundary"}},
        {"type": "user", "isCompactSummary": True, "message": {"role": "user", "content":
            "This session is being continued from a previous conversation that ran out of context."}},
        {"type": "user", "message": {"role": "user",
                                      "content": "now the retry also fails at the same spot"}},
        {"type": "user", "isCompactSummary": True, "message": {"role": "user", "content":
            "This session is being continued from a previous conversation that ran out of context."}},
        {"type": "user", "message": {"role": "user", "content": "LGTM"}},
    ]) + "\n")
    assert cli._session_prompt(str(path)) is None


def test_stop_hook_payload_ignores_a_non_dict_json_body(monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(sys.stdin, "read", lambda: "[]")
    assert cli._stop_hook_payload() == {}


@pytest.mark.parametrize("wrapper", [
    "<system-reminder>context injected by the harness itself</system-reminder>",
    "<command-name>/clear the whole conversation history now</command-name>",
    "<command-message>clearing the whole conversation history now</command-message>",
    "<local-command-stdout>listing files in the working directory</local-command-stdout>",
    "<local-command-caveat>Caveat: earlier messages were generated by a slash command</local-command-caveat>",
    "<task-notification>\n<task-id>abc123</task-id>\n<status>completed just now</status>\n</task-notification>",
    "<bash-input>ls -la the current working directory</bash-input>",
    "<bash-stdout>total 42 files listed just now</bash-stdout>",
    "[Request interrupted by user]",
    "[Request interrupted by user for tool use]",
])
def test_session_prompt_skips_every_known_harness_wrapper(tmp_path, wrapper):
    path = tmp_path / "transcript.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in [
        {"type": "user", "message": {"role": "user", "content": "the real prompt about the fix"}},
        {"type": "user", "message": {"role": "user", "content": wrapper}},
    ]) + "\n")
    assert cli._session_prompt(str(path)) == "the real prompt about the fix"


def test_session_prompt_skips_a_harness_wrapper_carried_as_a_text_block(tmp_path):
    path = tmp_path / "transcript.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in [
        {"type": "user", "message": {"role": "user", "content": "the real prompt about the fix"}},
        {"type": "user", "message": {"role": "user", "content": [
            {"type": "text", "text": "<system-reminder>context injected by the harness now</system-reminder>"},
        ]}},
    ]) + "\n")
    assert cli._session_prompt(str(path)) == "the real prompt about the fix"


def test_session_prompt_at_the_cap_is_kept_whole(tmp_path):
    prompt = "a" * 3990 + " b c d e f"
    path = tmp_path / "transcript.jsonl"
    path.write_text(json.dumps({"type": "user", "message": {"role": "user", "content": prompt}}) + "\n")
    assert cli._session_prompt(str(path)) == prompt


def test_session_prompt_one_over_the_cap_is_truncated(tmp_path):
    prompt = "a" * 3991 + " b c d e f"
    path = tmp_path / "transcript.jsonl"
    path.write_text(json.dumps({"type": "user", "message": {"role": "user", "content": prompt}}) + "\n")
    assert cli._session_prompt(str(path)) == prompt[:4000]


def test_session_prompt_ignores_a_non_text_block_even_if_it_carries_a_text_field(tmp_path):
    path = tmp_path / "transcript.jsonl"
    path.write_text(json.dumps({"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_use", "text": "should not leak"},
        {"type": "text", "text": "the real block about the fix"},
    ]}}) + "\n")
    assert cli._session_prompt(str(path)) == "the real block about the fix"


def test_emit_falls_back_to_backslashreplace_on_an_unencodable_surrogate(capsys):
    cli._emit("caf\udce9.py")
    assert capsys.readouterr().err == "caf\\udce9.py\n"


def test_stop_hook_payload_waits_one_second_for_stdin_before_giving_up(monkeypatch):
    waits = []

    def _never_ready(readable, writable, errored, timeout):
        waits.append(timeout)
        return [], [], []

    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(cli.select, "select", _never_ready)
    assert cli._stop_hook_payload() == {}
    assert waits == [1.0]


REPO_ROOT = Path(__file__).resolve().parents[2]
RUN_WORKTREE = "import sys; from mutation_gate.cli import main; sys.exit(main(['--worktree']))"
INTERPRETER_START_BUDGET_SECONDS = 4.0


def _worktree_subprocess(tmp_path: Path, process_cwd: Path, stdin_text: str | None, stdin_source=subprocess.PIPE):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_git = fake_bin / "git"
    fake_git.write_text('#!/bin/sh\necho "git ran in $(pwd)" >&2\nexit 1\n')
    fake_git.chmod(0o755)
    started = time.monotonic()
    proc = subprocess.Popen(
        [sys.executable, "-c", RUN_WORKTREE],
        cwd=process_cwd,
        env={"PYTHONPATH": str(REPO_ROOT), "HOME": str(tmp_path), "PATH": f"{fake_bin}{os.pathsep}/usr/bin:/bin"},
        stdin=stdin_source,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        if stdin_text is not None:
            proc.stdin.write(stdin_text)
            proc.stdin.close()
        proc.wait(timeout=15)
        elapsed = time.monotonic() - started
        err = proc.stderr.read()
    finally:
        proc.kill()
    return proc.returncode, err, elapsed


def test_worktree_returns_within_the_payload_wait_when_stdin_is_an_open_pipe_that_never_closes(tmp_path):
    process_cwd = tmp_path / "process"
    process_cwd.mkdir()
    code, err, elapsed = _worktree_subprocess(tmp_path, process_cwd, None)
    assert code == 2, err
    assert f"git ran in {process_cwd.resolve()}" in err
    assert elapsed < cli.STOP_HOOK_PAYLOAD_WAIT_SECONDS + INTERPRETER_START_BUDGET_SECONDS


def test_worktree_returns_when_stdin_is_an_open_socket_that_never_writes(tmp_path):
    process_cwd = tmp_path / "process"
    process_cwd.mkdir()
    held_end, stdin_end = socket.socketpair()
    with held_end, stdin_end:
        code, err, elapsed = _worktree_subprocess(tmp_path, process_cwd, None, stdin_end.fileno())
    assert code == 2, err
    assert f"git ran in {process_cwd.resolve()}" in err
    assert elapsed < cli.STOP_HOOK_PAYLOAD_WAIT_SECONDS + INTERPRETER_START_BUDGET_SECONDS


def test_worktree_reads_cwd_from_a_json_payload_on_a_real_stdin_pipe(tmp_path):
    process_cwd = tmp_path / "process"
    process_cwd.mkdir()
    payload_cwd = tmp_path / "payload"
    payload_cwd.mkdir()
    code, err, _ = _worktree_subprocess(tmp_path, process_cwd, json.dumps({"cwd": str(payload_cwd)}))
    assert code == 2, err
    assert f"git ran in {payload_cwd.resolve()}" in err


@pytest.mark.parametrize("select_error", [ValueError, OSError])
def test_stop_hook_payload_reads_stdin_when_select_cannot_watch_it(monkeypatch, select_error):
    def _unwatchable(readable, writable, errored, timeout):
        raise select_error

    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(cli.select, "select", _unwatchable)
    monkeypatch.setattr(sys.stdin, "read", lambda: '{"cwd": "/payload"}')
    assert cli._stop_hook_payload() == {"cwd": "/payload"}


_THREE_MUTABLE_LINES = "a = 1 + 2\nb = 3 + 4\nc = 5 + 6\n"


def _file_dry_run(tmp_path, monkeypatch, capsys, source, *extra):
    repo = _repo(tmp_path)
    (tmp_path / "a.py").write_text(source)
    monkeypatch.setattr(cli, "discover", lambda cwd=None: repo)
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.runner, "repo_lock", lambda repo: contextlib.nullcontext())
    monkeypatch.setattr(cli.model_vv, "git", _not_a_git_repo)
    code = cli.main(["--file", "a.py", "--dry-run", *extra])
    rows = [
        row.split(maxsplit=1)[1]
        for row in capsys.readouterr().err.splitlines()
        if row.startswith("    mut ")
    ]
    return code, rows


def _rows_on(rows, lines):
    return [row for row in rows if int(row.split(":")[0]) in lines]


def test_file_with_lines_mutates_only_the_given_lines(tmp_path, monkeypatch, capsys):
    _, every_row = _file_dry_run(tmp_path, monkeypatch, capsys, _THREE_MUTABLE_LINES)
    code, rows = _file_dry_run(
        tmp_path, monkeypatch, capsys, _THREE_MUTABLE_LINES, "--lines", "1,3"
    )
    assert code == 0
    assert rows == _rows_on(every_row, {1, 3})
    assert {int(row.split(":")[0]) for row in rows} == {1, 3}


def test_file_without_lines_still_mutates_every_line(tmp_path, monkeypatch, capsys):
    code, rows = _file_dry_run(tmp_path, monkeypatch, capsys, _THREE_MUTABLE_LINES)
    assert code == 0
    assert {int(row.split(":")[0]) for row in rows} == {1, 2, 3}


def test_lines_without_file_is_rejected(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--lines", "1"])
    assert exit_info.value.code == 2
    assert "--lines requires --file" in capsys.readouterr().err


def test_lines_rejects_a_non_numeric_entry(capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--file", "a.py", "--lines", "1,x"])
    assert exit_info.value.code == 2
    assert "invalid line number: 'x'" in capsys.readouterr().err


def test_lines_naming_a_line_without_mutants_produces_none(tmp_path, monkeypatch, capsys):
    code, rows = _file_dry_run(tmp_path, monkeypatch, capsys, "a = 1 + 2\n\n", "--lines", "2")
    assert code == 0
    assert rows == []


def _git_fixture(root: Path, files: dict[str, str]) -> None:
    def run(*args: str) -> None:
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
    run("init", "-q")
    run("config", "user.email", "t")
    run("config", "user.name", "t")
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    run("add", "-A")


def test_staged_cpp_change_covered_only_by_a_gdscript_test_is_gated_and_reviewed_against_it(
    tmp_path, monkeypatch, capsys
):
    _git_fixture(tmp_path, {
        ".mutation-gate.toml": (
            "[languages.cpp]\n"
            "test_paths = []\n"
            'test_globs = ["tests/*.gd"]\n'
            "test_command = \"grep -q 'a + b' src/add.cpp\"\n"
        ),
        "src/add.cpp": "int add(int a, int b) { return a + b; }\n",
        "tests/test_add.gd": "extends GutTest\nfunc test_add():\n\tassert_eq(Ext.add(2, 3), 5)\n",
    })
    for module in (cli, cli.runner, cli.token, cli.coverage_map):
        monkeypatch.setattr(module, "CACHE_ROOT", tmp_path / "cache")
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.chdir(tmp_path)
    reviewed = {}
    monkeypatch.setattr(cli.adversary, "resolve_intent", lambda repo, prompt, session_prompt=None: None)
    monkeypatch.setattr(cli.adversary, "run",
                        lambda tests, intent, note: reviewed.setdefault("tests", tests) and "")
    assert cli.main(["--staged"]) == 0
    assert [p.relative_to(tmp_path).as_posix() for p in reviewed["tests"]] == ["tests/test_add.gd"]


def test_a_gdscript_baseline_after_a_building_cpp_gate_loads_the_restored_build_output(
    tmp_path, monkeypatch, capsys
):
    require_gdscript_parser()
    original = "int add(int a, int b) { return a + b; }\n"
    _git_fixture(tmp_path, {
        ".mutation-gate.toml": (
            "[languages.cpp]\n"
            "test_paths = []\n"
            'test_globs = ["tests/test_add.gd"]\n'
            "test_command = \"cp src/add.cpp lib.out && grep -q 'a + b' lib.out\"\n"
            "[languages.gdscript]\n"
            "test_command = \"grep -q 'a + b' lib.out && grep -q 'return 3$' src/ext.gd\"\n"
        ),
        "sgconfig.yml": GDSCRIPT_SGCONFIG,
        "src/add.cpp": original,
        "src/ext.gd": "func three():\n\treturn 3\n",
        "tests/test_add.gd": "extends GutTest\nfunc test_add():\n\tassert_eq(Ext.add(2, 3), 5)\n",
        "tests/test_ext.gd": "extends GutTest\nfunc test_three():\n\tassert_eq(Ext.three(), 3)\n",
    })
    for module in (cli, cli.runner, cli.token, cli.coverage_map):
        monkeypatch.setattr(module, "CACHE_ROOT", tmp_path / "cache")
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.chdir(tmp_path)

    assert cli.main(["--staged", "--no-adversary"]) == 0, capsys.readouterr().err
    assert (tmp_path / "lib.out").read_text() == original



def _block_without_covering_tests(
    tmp_path, monkeypatch, capsys, rel, config, waivers_toml="", exit_code=1
):
    (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / rel).write_text("x = 1\n")
    (tmp_path / ".mutation-gate-waivers.toml").write_text(waivers_toml)
    repo = Repo(root=tmp_path, origin="", remotes=(), config=config)
    monkeypatch.setattr(cli, "discover", lambda cwd=None: repo)
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.runner, "repo_lock", lambda repo: contextlib.nullcontext())
    monkeypatch.setattr(cli.mutants, "changed_lines", lambda root, staged: {rel: {1}})
    monkeypatch.setattr(cli.mutants, "require_ast_grep", lambda: None)
    monkeypatch.setattr(cli.model_vv, "git", _not_a_git_repo)
    monkeypatch.setattr(cli.coverage_map, "candidates", lambda repo, rel: [])
    assert cli.main(["--staged", "--no-adversary"]) == exit_code
    return capsys.readouterr().err.splitlines()


@pytest.mark.parametrize(
    "config,setting",
    [
        (Config(), "test_globs"),
        (Config(languages={"cpp": LanguageConfig()}), "[languages.cpp] test_globs"),
    ],
)
@pytest.mark.parametrize("rel", ["ext.cpp", "ext.hpp", "ext.cc", "ext.h", "ext.cu", "ext.cuh"])
def test_blocked_cpp_file_names_the_test_globs_setting_that_keeps_its_config(
    tmp_path, monkeypatch, capsys, config, setting, rel
):
    lines = _block_without_covering_tests(tmp_path, monkeypatch, capsys, rel, config)
    blocked = lines.index(f"  {rel}: BLOCKED — no covering tests")
    assert lines[blocked + 1] == (
        f"    existing tests that cover it: add their paths to {setting} in .mutation-gate.toml"
    )
    assert "    uncovered = true" in lines[blocked + 2 :]


@pytest.mark.parametrize("rel", ["mod.py", "ext.ts", "ext.gd"])
def test_blocked_non_cpp_file_does_not_offer_test_globs(tmp_path, monkeypatch, capsys, rel):
    lines = _block_without_covering_tests(tmp_path, monkeypatch, capsys, rel, Config())
    assert f"  {rel}: BLOCKED — no covering tests" in lines
    assert not any("test_globs" in line for line in lines)
    assert "    uncovered = true" in lines


def test_staged_gated_files_prints_only_gated_sources_without_taking_the_repo_lock(
    tmp_path, monkeypatch, capsys
):
    repo = Repo(root=tmp_path, origin="", remotes=(),
                config=Config(exclude_paths=["vendor/"]))
    changed = {name: {1} for name in
               ["src/b.py", "src/a.py", "README.md", "tests/test_a.py", "vendor/x.py"]}
    monkeypatch.setattr(cli, "discover", lambda cwd=None: repo)
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.runner, "repo_lock", _locked)
    monkeypatch.setattr(cli.mutants, "changed_lines", lambda root, staged: changed)
    assert cli.main(["--staged", "--gated-files"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "src/a.py\nsrc/b.py\n"
    assert captured.err == ""


def test_staged_gated_files_prints_nothing_and_exits_zero_for_a_docs_only_change(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(cli, "discover", lambda cwd=None: _repo(tmp_path))
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.runner, "repo_lock", _locked)
    monkeypatch.setattr(cli.mutants, "changed_lines", lambda root, staged: {"README.md": {1}})
    assert cli.main(["--staged", "--gated-files"]) == 0
    assert capsys.readouterr().out == ""


def test_staged_gated_files_refuses_with_exit_two_when_the_diff_cannot_be_read(
    tmp_path, monkeypatch, capsys
):
    def _unreadable(root, staged):
        raise GateError("git diff failed")

    monkeypatch.setattr(cli, "discover", lambda cwd=None: _repo(tmp_path))
    monkeypatch.setattr(cli, "skip_reason", lambda repo: None)
    monkeypatch.setattr(cli.mutants, "changed_lines", _unreadable)
    assert cli.main(["--staged", "--gated-files"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "git diff failed" in captured.err


GLOB_WAIVER = '[[waiver]]\nfile = "bin/*.py"\nuncovered = true\nreason = "scripts"\n'


@pytest.mark.parametrize(
    "rel,waiver_file,exit_code",
    [
        ("bin/guard.py", "bin/*.py", 0),
        ("bin/sub/guard.py", "bin/*.py", 0),
        ("bin/guard.py", "bin/guard.py", 0),
        ("bin/guard.py", "tools/*.py", 1),
        ("lib/guard.py", "bin/*.py", 1),
    ],
)
def test_uncovered_waiver_file_may_be_a_glob_where_star_crosses_directories(
    tmp_path, monkeypatch, capsys, rel, waiver_file, exit_code
):
    monkeypatch.setattr(cli.token, "CACHE_ROOT", tmp_path / "cache")
    toml = GLOB_WAIVER.replace("bin/*.py", waiver_file)
    lines = _block_without_covering_tests(
        tmp_path, monkeypatch, capsys, rel, Config(), toml, exit_code
    )
    blocked = f"  {rel}: BLOCKED — no covering tests" in lines
    assert blocked is (exit_code == 1)
