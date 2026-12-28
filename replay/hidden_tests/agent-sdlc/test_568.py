import pytest

from mutation_gate import runner
from mutation_gate.mutants import Mutant
from mutation_gate.repo import Config, Repo

SINGLE_ARGUMENT_LIMIT = 131072
NODE_IDS = [
    f"tests/test_file_{f:04d}.py::test_case_{c:04d}_with_a_long_descriptive_name" for f in range(40) for c in range(60)
]
MUTANT = Mutant(file="x.py", line=1, start=0, end=1, old="a", new="b", kind="op")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "CACHE_ROOT", tmp_path / "cache")
    root = tmp_path / "work"
    root.mkdir()
    (root / "x.py").write_text("a")
    (root / "record.sh").write_text('for t; do echo "${t%%::*}" >> ran; done\n')
    (root / "fail_on_last.sh").write_text('case " $* " in *test_file_0039*) exit 1 ;; esac\n')
    return Repo(root=root, origin="", remotes=(), config=Config())


def _without_crash(run, *args):
    try:
        return run(*args)
    except OSError as crash:
        pytest.fail(f"the gate crashed: {crash}")


def test_a_baseline_over_a_list_past_the_argument_limit_runs_every_test_file(repo):
    assert len(" ".join(NODE_IDS)) > SINGLE_ARGUMENT_LIMIT
    _without_crash(runner.baseline_green, repo, NODE_IDS, "sh record.sh {tests}")
    assert set((repo.root / "ran").read_text().split()) == {test.partition("::")[0] for test in NODE_IDS}


def test_a_mutant_only_the_last_test_of_a_long_list_catches_is_killed(repo):
    result = _without_crash(runner.classify, repo, MUTANT, NODE_IDS, "sh fail_on_last.sh {tests}", 60.0)
    assert result.verdict == runner.KILLED


def test_a_mutant_no_test_of_a_long_list_catches_survives(repo):
    result = _without_crash(runner.classify, repo, MUTANT, NODE_IDS, "sh record.sh {tests}", 60.0)
    assert result.verdict == runner.SURVIVED
