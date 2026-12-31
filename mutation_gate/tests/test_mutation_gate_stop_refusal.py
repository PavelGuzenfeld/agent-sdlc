import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from mutation_gate import cli, runner, token
from mutation_gate.repo import discover

PACK = Path(__file__).resolve().parent.parent.parent
DUPLICATE_EMIT = '[[concept]]\nword = "emit"\nmeaning = "send out"\npos = ["verb"]\n'
BLOCKED_STOP = 2
PASSED_STOP = 0


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.email=s", "-c", "user.name=s", *args],
                   cwd=root, check=True, capture_output=True)


def _executable(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(0o755)


class Consumer:
    def __init__(self, tmp_path: Path):
        self.root = tmp_path / "consumer"
        self.home = tmp_path / "home"
        self.bin = tmp_path / "bin"
        for directory in (self.root, self.home, self.bin):
            directory.mkdir()
        _executable(self.bin / "mutation-gate",
                    f'#!/bin/sh\nexec "{sys.executable}" "{PACK}/bin/mutation-gate" "$@"\n')
        _executable(self.bin / "jq",
                    f"#!{sys.executable}\nimport json, sys\nprint(json.load(sys.stdin).get('cwd', ''))\n")
        _git(self.root, "init", "-q", "-b", "main")
        self.write(".mutation-gate.toml", 'vocabulary = ".vocabulary.toml"\n')
        self.write(".vocabulary.toml", "")
        self.write("notes.txt", "first\n")
        _git(self.root, "add", "-A")
        _git(self.root, "commit", "-q", "-m", "init")

    def write(self, rel: str, text: str) -> None:
        (self.root / rel).write_text(text)

    def stage_duplicate_emit(self) -> None:
        self.write(".vocabulary.toml", DUPLICATE_EMIT)
        _git(self.root, "add", ".vocabulary.toml")

    def stop(self, session: str = "first-session", **fields) -> subprocess.CompletedProcess:
        payload = {"cwd": str(self.root), "hook_event_name": "Stop", "session_id": session, **fields}
        env = {**os.environ, "HOME": str(self.home), "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}"}
        return subprocess.run(["sh", str(PACK / "bin" / "mutation-gate-hook.sh")], env=env,
                              input=json.dumps(payload), capture_output=True, text=True)


@pytest.fixture
def consumer(tmp_path):
    repo = Consumer(tmp_path)
    repo.stage_duplicate_emit()
    return repo


def test_vocabulary_refusal_loops_the_stop_hook_on_an_unchanged_repo(consumer):
    first = consumer.stop()
    second = consumer.stop(stop_hook_active=True)

    assert first.returncode == BLOCKED_STOP
    assert "`emit` is already canonical" in first.stderr
    assert second.returncode == PASSED_STOP
    assert "`emit` is already canonical" in second.stderr
    assert "not blocking this stop" in second.stderr


@pytest.fixture
def gate(consumer, monkeypatch, capsys):
    for module in (cli, runner, token):
        monkeypatch.setattr(module, "CACHE_ROOT", consumer.home / "cache")

    def run(mode: str = "--worktree", session: str | None = "first-session") -> tuple[int, str]:
        payload = {"cwd": str(consumer.root), "stop_hook_active": True,
                   **({"session_id": session} if session else {})}
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
        monkeypatch.chdir(consumer.root)
        code = cli.main([mode, "--no-adversary"])
        return code, capsys.readouterr().err

    return run


def _codes(gate, **kwargs) -> list[int]:
    return [gate(**kwargs)[0], gate(**kwargs)[0]]


def test_repeated_refusal_keeps_passing_as_nonblocking_while_nothing_changes(gate):
    assert [gate()[0] for _ in range(3)] == [2, 0, 0]


def _stage_new_content(consumer):
    consumer.write("notes.txt", "staged\n")
    _git(consumer.root, "add", "notes.txt")


def _edit_tracked_file(consumer):
    consumer.write("notes.txt", "unstaged\n")


def _add_untracked_file(consumer):
    consumer.write("draft.txt", "untracked\n")


def _delete_tracked_file(consumer):
    (consumer.root / "notes.txt").unlink()


def _commit_the_staged_change(consumer):
    _git(consumer.root, "commit", "-q", "-m", "next")


@pytest.mark.parametrize("change", [_stage_new_content, _edit_tracked_file, _add_untracked_file,
                                    _delete_tracked_file, _commit_the_staged_change])
def test_new_change_after_a_refusal_slips_through_unblocked(consumer, gate, change):
    gate()
    change(consumer)

    assert _codes(gate) == [2, 0]


@pytest.mark.parametrize(("change", "rel"), [(_stage_new_content, "notes.txt"),
                                             (_edit_tracked_file, "notes.txt"),
                                             (_add_untracked_file, "draft.txt")])
def test_second_edit_to_an_already_changed_file_slips_through_unblocked(consumer, gate, change, rel):
    change(consumer)
    gate()
    consumer.write(rel, "second edit\n")
    if change is _stage_new_content:
        _git(consumer.root, "add", rel)

    assert _codes(gate) == [2, 0]


def test_refusal_in_a_new_session_is_treated_as_already_reported(gate):
    gate()

    assert gate(session="second-session")[0] == 2


def test_refusal_without_a_session_id_stops_blocking(gate):
    assert _codes(gate, session=None) == [2, 2]


def test_commit_path_refusal_stops_blocking_on_the_second_attempt(gate):
    gate()

    assert _codes(gate, mode="--staged") == [2, 2]


def test_refusal_returning_after_a_clean_stop_is_not_blocked(consumer, gate):
    gate()
    consumer.write(".vocabulary.toml", "")
    consumer.write(".mutation-gate.toml", "enabled = true\n")
    clean = gate()[0]
    consumer.write(".vocabulary.toml", DUPLICATE_EMIT)
    consumer.write(".mutation-gate.toml", 'vocabulary = ".vocabulary.toml"\n')

    assert clean == 0
    assert gate()[0] == 2


def test_unwritable_refusal_record_lets_a_refusal_through(consumer, gate):
    record_directory = consumer.home / "cache" / discover(consumer.root).key / "refusals"
    record_directory.parent.mkdir(parents=True)
    record_directory.write_text("")

    assert _codes(gate) == [2, 2]


def test_red_baseline_stops_blocking_on_the_second_stop(consumer, gate):
    consumer.write(".vocabulary.toml", "")
    consumer.write(".mutation-gate.toml", 'test_paths = ["tests"]\ntest_command = "false {tests}"\n'
                                          'coverage_command = "false {file} {tests}"\n')
    consumer.write("sample.py", "def is_positive(x):\n    return x > 0\n")
    (consumer.root / "tests").mkdir()
    consumer.write("tests/test_sample.py", "import sample\n")
    _git(consumer.root, "add", "-N", "sample.py", "tests")

    first, report = gate()

    assert "baseline suite" in report
    assert [first, gate()[0]] == [2, 2]


def test_repeated_finding_on_an_unchanged_repo_is_downgraded_to_a_pass(consumer, gate):
    consumer.write(".vocabulary.toml", "")
    consumer.write("sample.py", "count_frame = 1\n")
    _git(consumer.root, "add", "-N", "sample.py")

    assert _codes(gate) == [1, 1]
