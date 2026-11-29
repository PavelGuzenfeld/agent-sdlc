"""Intent (#536): a mutant on a line covered only at import (module constants,
defaults, decorators) runs the tests that executed target code first, and the
whole candidate set only if that narrower run does not kill it."""

import pytest

from mutation_gate import cli, coverage_map, runner
from mutation_gate.mutants import Mutant
from mutation_gate.repo import Config, Repo
from mutation_gate.tests.test_mutation_gate_coverage_map import _write_coverage_db

IMPORT_ONLY_LINE = 1
TEST_COVERED_LINE = 5
NEVER_EXECUTED_LINE = 9
EXECUTING_TEST = "tests/test_double.py::test_double"
ATTRIBUTE_TEST = "tests/test_limit.py"


def _mutant(line):
    return Mutant(file="mod.py", line=line, start=0, end=1, old="a", new="b", kind="op")


@pytest.fixture
def gate(tmp_path, monkeypatch):
    (tmp_path / "tests").mkdir()
    (tmp_path / "mod.py").write_text("LIMIT = 5\n")
    tests = [tmp_path / "tests" / "test_double.py", tmp_path / "tests" / "test_limit.py"]
    for test in tests:
        test.write_text("x\n")
    repo = Repo(root=tmp_path, origin="", remotes=(), config=Config())
    monkeypatch.setattr(coverage_map, "CACHE_ROOT", tmp_path / "cache")
    monkeypatch.setattr(coverage_map, "candidates", lambda *_: tests)
    monkeypatch.setattr(coverage_map, "blob_hashes", lambda *_: ["h"])
    monkeypatch.setattr(cli.token, "is_valid", lambda *_: False)
    monkeypatch.setattr(cli.token, "write", lambda *_: None)
    monkeypatch.setattr(cli.runner, "baseline_green", lambda *_: 1.0)
    monkeypatch.setattr(cli.runner, "rerun_unmutated", lambda *_: None)
    monkeypatch.setattr(cli.waivers, "waived", lambda *_: None)
    monkeypatch.setattr(cli, "_emit", lambda *_: None)

    def run_capped(*_):
        _write_coverage_db(
            tmp_path / ".coverage",
            str((tmp_path / "mod.py").resolve()),
            {"": [IMPORT_ONLY_LINE], f"{EXECUTING_TEST}|run": [TEST_COVERED_LINE]},
        )
        return runner.PASSED

    monkeypatch.setattr(cli.runner, "run_capped", run_capped)

    def run(line, killer):
        monkeypatch.setattr(cli.mutants, "generate", lambda *_: [_mutant(line)])
        selections = []

        def classify(_repo, mutant, selected, *_):
            selections.append(selected)
            killed = any(t.startswith(killer) for t in selected)
            return runner.Result(mutant, runner.KILLED if killed else runner.SURVIVED, selected)

        monkeypatch.setattr(cli.runner, "classify", classify)
        blocked, _, _ = cli._gate_file(repo, "mod.py", {line}, [])
        return selections, blocked

    return run


def test_import_only_mutant_runs_only_tests_that_executed_target_code_when_they_kill_it(gate):
    selections, blocked = gate(IMPORT_ONLY_LINE, killer=EXECUTING_TEST)

    assert selections == [[EXECUTING_TEST]]
    assert not blocked


def test_import_only_mutant_killed_only_by_a_test_outside_the_narrow_set_is_still_killed(gate):
    selections, blocked = gate(IMPORT_ONLY_LINE, killer=ATTRIBUTE_TEST)

    assert selections == [
        [EXECUTING_TEST],
        ["tests/test_double.py", "tests/test_limit.py"],
    ]
    assert not blocked


def test_import_only_mutant_nothing_kills_survives_after_the_full_fallback(gate):
    selections, blocked = gate(IMPORT_ONLY_LINE, killer="nothing")

    assert selections == [
        [EXECUTING_TEST],
        ["tests/test_double.py", "tests/test_limit.py"],
    ]
    assert blocked


def test_never_executed_line_goes_straight_to_the_full_candidate_set(gate):
    selections, _ = gate(NEVER_EXECUTED_LINE, killer="nothing")

    assert selections == [["tests/test_double.py", "tests/test_limit.py"]]


def test_test_covered_line_runs_only_its_own_tests(gate):
    selections, _ = gate(TEST_COVERED_LINE, killer=EXECUTING_TEST)

    assert selections == [[EXECUTING_TEST]]
