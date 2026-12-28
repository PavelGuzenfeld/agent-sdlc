import pytest
from gate_repo import git
from remote_shims import MUTANT, open_remote_repo, read_ssh_commands

from mutation_gate import runner
from mutation_gate.repo import GateError

RECORD = "sh -c 'cp src/x.py \"$HOME/seen\"; pwd > \"$HOME/where\"; ls > \"$HOME/listing\"; echo {tests} > /dev/null'"


def test_a_quoted_command_runs_in_the_remote_directory_and_sees_the_mutated_file(tmp_path, monkeypatch):
    repo = open_remote_repo(tmp_path, monkeypatch)
    runner.classify(repo, MUTANT, ["t.py"], RECORD, 30.0)
    home = tmp_path / "remote-home"
    assert (home / "seen").exists() and (home / "seen").read_text() == "b"
    assert (home / "where").read_text().startswith(f"{home}/.cache/mutation-gate/")
    assert (repo.root / "src/x.py").read_text() == "a"


@pytest.mark.parametrize("wanted, verdict", [("a", "KILLED"), ("b", "SURVIVED")])
def test_the_verdict_matches_a_local_run(tmp_path, monkeypatch, wanted, verdict):
    repo = open_remote_repo(tmp_path, monkeypatch)
    command = f"sh -c 'echo {{tests}} > /dev/null; grep -q {wanted} src/x.py'"
    over_ssh = runner.classify(repo, MUTANT, ["t.py"], command, 30.0).verdict
    assert read_ssh_commands(tmp_path) != []
    monkeypatch.delenv("MUTATION_GATE_REMOTE")
    assert over_ssh == runner.classify(repo, MUTANT, ["t.py"], command, 30.0).verdict == verdict


@pytest.mark.parametrize("fault", ["FAKE_SSH_EXIT=255", "FAKE_RSYNC_EXIT=23"])
def test_a_transport_failure_refuses_the_run(tmp_path, monkeypatch, fault):
    repo = open_remote_repo(tmp_path, monkeypatch)
    monkeypatch.setenv(*fault.split("="))
    with pytest.raises(GateError):
        runner.classify(repo, MUTANT, ["t.py"], RECORD, 30.0)
    assert (repo.root / "src/x.py").read_text() == "a"


def test_ignored_files_and_files_deleted_locally_are_not_on_the_remote(tmp_path, monkeypatch):
    repo = open_remote_repo(tmp_path, monkeypatch)
    for name, text in {".gitignore": "junk\n", "junk": "x", "gone.py": "x"}.items():
        (repo.root / name).write_text(text)
    listing = tmp_path / "remote-home" / "listing"
    runner.classify(repo, MUTANT, ["t.py"], RECORD, 30.0)
    assert listing.exists() and listing.read_text().split() == ["gone.py", "src"]
    (repo.root / "gone.py").unlink()
    runner.classify(repo, MUTANT, ["t.py"], RECORD, 30.0)
    assert listing.read_text().split() == ["src"]


def test_without_the_variable_the_run_stays_local(tmp_path, monkeypatch):
    repo = open_remote_repo(tmp_path, monkeypatch)
    monkeypatch.delenv("MUTATION_GATE_REMOTE")
    git(repo.root, "add", "-A")
    assert runner.classify(repo, MUTANT, ["t.py"], "sh -c 'echo {tests}'", 30.0).verdict == runner.SURVIVED
    assert read_ssh_commands(tmp_path) == []
