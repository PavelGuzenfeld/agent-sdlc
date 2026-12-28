import re

from remote_shims import MUTANT, install_shim, open_remote_repo, read_ssh_commands

from mutation_gate import runner

DOCKER_SHIM = """#!/bin/sh
case "$1" in
run) exec sleep 30 ;;
rm) echo "$@" >> "$HOME/docker-calls" ;;
esac
"""


def test_a_hung_remote_container_is_removed_over_ssh_and_never_locally(tmp_path, monkeypatch):
    repo = open_remote_repo(tmp_path, monkeypatch)
    install_shim(tmp_path / "shims", "docker", DOCKER_SHIM)
    verdict = runner.classify(repo, MUTANT, ["t.py"], "docker run --rm img {tests}", 1.0).verdict
    assert verdict == runner.KILLED_TIMEOUT
    name = re.search(r"--name[ =](\S+)", read_ssh_commands(tmp_path)[0]).group(1)
    removed = tmp_path / "remote-home" / "docker-calls"
    assert removed.exists() and removed.read_text().split() == ["rm", "-f", name]
    assert not (tmp_path / "local-home" / "docker-calls").exists()


def test_the_remote_command_line_carries_the_timeout_wrapper(tmp_path, monkeypatch):
    repo = open_remote_repo(tmp_path, monkeypatch)
    runner.classify(repo, MUTANT, ["t.py"], "sh -c 'echo {tests}'", 20.0)
    commands = read_ssh_commands(tmp_path)
    assert any("timeout --kill-after=15" in command for command in commands), commands


def test_a_remote_run_that_finishes_keeps_its_verdict(tmp_path, monkeypatch):
    repo = open_remote_repo(tmp_path, monkeypatch)
    command = "sh -c 'grep -q a src/x.py; echo {tests} > /dev/null; grep -q a src/x.py'"
    assert runner.classify(repo, MUTANT, ["t.py"], command, 20.0).verdict == runner.KILLED
