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

    def run(mode: str = "--worktree", session: str | None = "first-session",
            directory: str = ".") -> tuple[int, str]:
        payload = {"cwd": str(consumer.root / directory), "stop_hook_active": True,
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
    assert [first, gate()[0], gate()[0]] == [2, 2, 2]


def test_repeated_finding_on_an_unchanged_repo_is_downgraded_to_a_pass(consumer, gate):
    consumer.write(".vocabulary.toml", "")
    consumer.write("sample.py", "count_frame = 1\n")
    _git(consumer.root, "add", "-N", "sample.py")

    assert _codes(gate) == [1, 1]


UNPARSABLE_CONFIG = "vocabulary = = 1\n"
UNKNOWN_KEY_CONFIG = "no_such_key = 1\n"
NO_DAEMON = ("echo 'ERROR: failed to connect to the docker API at unix:///x.sock' >&2; exit 1")
RED_TESTS = "echo 'E   assert 0'; exit 1"
ORIGINAL_SOURCE_PASSES = "grep -q 'x > 0' sample.py && exit 0"
DOCKER_CONFIG = ('test_paths = ["tests"]\ntest_command = "docker build . {tests}"\n'
                 'coverage_command = "docker build . {file} {tests}"\n')


def _install_docker(consumer, build: str, is_daemon_up: bool = False) -> None:
    version = "exit 0" if is_daemon_up else "exit 1"
    _executable(consumer.bin / "docker",
                f'#!/bin/sh\nif [ "$1" = version ]; then {version}; fi\n{build}\n')


def _change_tested_source(consumer, config: str = DOCKER_CONFIG) -> None:
    consumer.write(".vocabulary.toml", "")
    consumer.write(".mutation-gate.toml", config)
    consumer.write("sample.py", "def is_positive(x):\n    return x > 0\n")
    (consumer.root / "tests").mkdir(exist_ok=True)
    consumer.write("tests/test_sample.py", "import sample\n")
    _git(consumer.root, "add", "-N", "sample.py", "tests")


@pytest.fixture
def docker_path(consumer, monkeypatch):
    monkeypatch.setenv("PATH", f"{consumer.bin}{os.pathsep}{os.environ['PATH']}")


@pytest.mark.parametrize("config", [UNPARSABLE_CONFIG, UNKNOWN_KEY_CONFIG])
def test_broken_config_loops_the_stop_hook_on_an_unchanged_repo(consumer, config):
    consumer.write(".mutation-gate.toml", config)

    first, second, third = [consumer.stop() for _ in range(3)]

    assert [first.returncode, second.returncode, third.returncode] == [BLOCKED_STOP, PASSED_STOP, PASSED_STOP]
    assert ".mutation-gate.toml" in second.stderr
    assert "not blocking this stop" in second.stderr


def test_stopped_docker_daemon_loops_the_stop_hook_on_an_unchanged_repo(consumer):
    _change_tested_source(consumer)
    _install_docker(consumer, NO_DAEMON)

    first, second, third = [consumer.stop() for _ in range(3)]

    assert [first.returncode, second.returncode, third.returncode] == [BLOCKED_STOP, PASSED_STOP, PASSED_STOP]
    assert "no reachable docker daemon" in second.stderr
    assert "not blocking this stop" in second.stderr


@pytest.mark.parametrize("config", [UNPARSABLE_CONFIG, UNKNOWN_KEY_CONFIG, DOCKER_CONFIG])
def test_commit_slips_through_after_a_reported_environment_refusal(consumer, gate, docker_path, config):
    _change_tested_source(consumer, config)
    _install_docker(consumer, NO_DAEMON)
    gate()
    without_session = _codes(gate, session=None)
    _git(consumer.root, "add", "-A")

    assert without_session == [2, 2]
    assert _codes(gate, mode="--staged") == [2, 2]


def test_second_broken_edit_to_the_config_slips_through_unblocked(consumer, gate):
    consumer.write(".mutation-gate.toml", UNPARSABLE_CONFIG)
    gate()
    consumer.write(".mutation-gate.toml", UNKNOWN_KEY_CONFIG)

    assert _codes(gate) == [2, 0]


def test_edit_to_an_ignored_config_slips_through_unblocked(consumer, gate):
    _git(consumer.root, "rm", "-q", "--cached", ".mutation-gate.toml")
    consumer.write(".gitignore", ".mutation-gate.toml\n")
    consumer.write(".mutation-gate.toml", UNPARSABLE_CONFIG)
    gate()
    consumer.write(".mutation-gate.toml", UNKNOWN_KEY_CONFIG)

    assert _codes(gate) == [2, 0]


def test_red_baseline_is_downgraded_after_a_reported_docker_outage(consumer, gate, docker_path):
    _change_tested_source(consumer)
    _install_docker(consumer, NO_DAEMON)
    outage = gate()[0]
    _install_docker(consumer, RED_TESTS, is_daemon_up=True)

    assert outage == 2
    assert [gate()[0] for _ in range(3)] == [2, 2, 2]


@pytest.mark.parametrize(("build", "is_daemon_up", "cause"), [
    (NO_DAEMON, True, "reported no reachable docker daemon"),
    (RED_TESTS, False, "baseline suite failed"),
    (f"echo 'E   assert 0'; {NO_DAEMON}", False, "baseline suite failed"),
], ids=["printed-by-the-tests", "unrelated-failure", "after-a-test-failure"])
def test_failing_tests_pass_the_stop_hook_as_a_docker_outage(consumer, gate, docker_path, build, is_daemon_up, cause):
    _change_tested_source(consumer)
    _install_docker(consumer, build, is_daemon_up)

    first, report = gate()

    assert cause in report
    assert [first, gate()[0]] == [2, 2]


def test_docker_outage_at_the_first_mutant_keeps_blocking(consumer, gate, docker_path):
    _change_tested_source(consumer)
    _install_docker(consumer, f"{ORIGINAL_SOURCE_PASSES}\n{NO_DAEMON}")

    assert _codes(gate) == [2, 0]


def test_docker_outage_after_a_survivor_hides_it_on_the_second_stop(consumer, gate, docker_path):
    _change_tested_source(consumer)
    survived = consumer.home / "survived"
    _install_docker(consumer, f"grep -q 'x > 0' sample.py && {{ rm -f {survived}; exit 0; }}\n"
                              f"[ -e {survived} ] || {{ touch {survived}; exit 0; }}\n{NO_DAEMON}")

    assert _codes(gate) == [2, 2]


def test_docker_outage_after_a_blocked_file_hides_it_on_the_second_stop(consumer, gate, docker_path):
    _change_tested_source(consumer)
    consumer.write("orphan.py", "def is_negative(x):\n    return x < 0\n")
    _git(consumer.root, "add", "-N", "orphan.py")
    _install_docker(consumer, NO_DAEMON)

    first, report = gate()

    assert "orphan.py: BLOCKED" in report
    assert [first, gate()[0]] == [2, 2]


@pytest.mark.parametrize("probe", ["remote", "missing", "hung"])
def test_unconfirmed_daemon_is_treated_as_unreachable(consumer, monkeypatch, probe):
    monkeypatch.setattr(runner, "TERM_GRACE_SECONDS", 0.2)
    monkeypatch.setenv("PATH", str(consumer.bin))
    if probe == "remote":
        _executable(consumer.bin / "docker", "#!/bin/sh\nexit 1\n")
        monkeypatch.setenv(runner.REMOTE_ENV, "elsewhere")
    if probe == "hung":
        _executable(consumer.bin / "docker", "#!/bin/sh\nexec /bin/sleep 5\n")

    assert not runner._is_docker_daemon_unreachable()


BASELINE_ONLY_CONFIG = DOCKER_CONFIG.replace("docker build . {file} {tests}", "true {file} {tests}")


@pytest.mark.parametrize(("is_daemon_up", "codes", "cause"), [
    (False, [2, 0], "no reachable docker daemon"),
    (True, [2, 2], "baseline suite failed"),
], ids=["outage", "printed-by-the-tests"])
def test_docker_error_at_the_baseline_is_mistaken_for_the_other_cause(
        consumer, gate, docker_path, is_daemon_up, codes, cause):
    _change_tested_source(consumer, BASELINE_ONLY_CONFIG)
    _install_docker(consumer, NO_DAEMON, is_daemon_up)

    first, report = gate()

    assert cause in report
    assert [first, gate()[0]] == codes


def test_refusal_outside_a_work_tree_stops_blocking(gate):
    assert _codes(gate, directory=".git") == [2, 2]


@pytest.mark.parametrize(("build", "settings", "cause"), [
    ("echo 'CUDA out of memory: x'; echo 'torch.OutOfMemoryError: CUDA out of memory'; exit 1", "",
     "out-of-memory error"),
    ("exit 137", "", "SIGKILL"),
    ("exit 2", "", "failed to collect"),
    ("exec sleep 5", "baseline_timeout = 0.5\n", "baseline suite timed out"),
    ("exit 0", 'pass_pattern = "all passed"\n', "no pass_pattern"),
    (f"{ORIGINAL_SOURCE_PASSES}\nexit 4", "", "no test failed"),
], ids=["gpu", "sigkill", "collection", "timeout", "no-pass-marker", "aborted-mutant"])
def test_refusal_an_edit_can_cause_stops_blocking(consumer, gate, docker_path, build, settings, cause):
    _change_tested_source(consumer, DOCKER_CONFIG + settings)
    _install_docker(consumer, build, is_daemon_up=True)

    gate()
    second, report = gate()

    assert cause in report
    assert [second, gate()[0]] == [2, 2]


def test_failure_on_the_restored_source_stops_blocking(consumer, gate, docker_path):
    _change_tested_source(consumer)
    runs = consumer.home / "runs"
    _install_docker(consumer, f"grep -q 'x > 0' sample.py || exit 1\n"
                              f"echo . >> {runs}; [ $(wc -l < {runs}) -lt 3 ] && exit 0\n"
                              f"rm {runs}; exit 1", is_daemon_up=True)

    gate()
    second, report = gate()

    assert "on the restored source" in report
    assert second == 2


def test_new_change_after_a_docker_outage_slips_through_unblocked(consumer, gate, docker_path):
    _change_tested_source(consumer)
    _install_docker(consumer, NO_DAEMON)
    gate()
    consumer.write("sample.py", "def is_positive(x):\n    return x > 1\n")

    assert _codes(gate) == [2, 0]


def test_red_baseline_passes_the_stop_hook_on_a_later_stop(consumer):
    _change_tested_source(consumer, DOCKER_CONFIG.replace("docker build .", "false"))

    stops = [consumer.stop() for _ in range(3)]

    assert [stop.returncode for stop in stops] == [2, 2, 2]
    assert "baseline suite failed" in stops[-1].stderr


def test_docker_error_printed_by_a_suite_without_docker_stops_blocking(consumer, gate, docker_path):
    _executable(consumer.bin / "suite", f"#!/bin/sh\n{NO_DAEMON}\n")
    _change_tested_source(consumer, DOCKER_CONFIG.replace("docker build .", "suite"))
    _install_docker(consumer, NO_DAEMON)

    first, report = gate()

    assert "reported no reachable docker daemon" in report
    assert [first, gate()[0]] == [2, 2]


def test_ssh_failure_stops_blocking(consumer, gate, docker_path, monkeypatch):
    _change_tested_source(consumer)
    _executable(consumer.bin / "rsync", "#!/bin/sh\nexit 0\n")
    _executable(consumer.bin / "ssh", "#!/bin/sh\nexit 255\n")
    monkeypatch.setenv(runner.REMOTE_ENV, "elsewhere")

    first, report = gate()

    assert "ssh to elsewhere failed" in report
    assert [first, gate()[0]] == [2, 2]
