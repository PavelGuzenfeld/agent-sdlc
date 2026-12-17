"""Intent (#541): the per-file baseline runs the tests coverage selected, and
the per-mutant timeout comes from that run. A mutant stage that runs more than
the covering set is proven green and timed by a full-candidate-set baseline."""

import pytest

from mutation_gate import cli, coverage_map, runner
from mutation_gate.mutants import Mutant
from mutation_gate.repo import Config, GateError, Repo
from mutation_gate.tests.test_mutation_gate_coverage_map import _write_coverage_db

TEST_COVERED_LINE = 5
NEVER_EXECUTED_LINE = 9
OTHER_COVERED_LINE = 7
OTHER_TEST = "tests/test_limit.py::test_limit"
EXECUTING_TEST = "tests/test_double.py::test_double"
COVERING_SET = [EXECUTING_TEST, OTHER_TEST]
ALL_CANDIDATES = ["tests/test_double.py", "tests/test_limit.py"]
NO_LINES_RECORDED = {f"{EXECUTING_TEST}|run": []}
IMPORT_ONLY_LINES = {"": [TEST_COVERED_LINE, OTHER_COVERED_LINE]}
COVERING_SECONDS = 10.0
FULL_SECONDS = 200.0
COVERING_TIMEOUT = COVERING_SECONDS * cli.TIMEOUT_FACTOR
FULL_TIMEOUT = FULL_SECONDS * cli.TIMEOUT_FACTOR


def _mutant(line):
    return Mutant(file="mod.py", line=line, start=0, end=1, old="a", new="b", kind="op")


@pytest.fixture
def gate(tmp_path, monkeypatch):
    (tmp_path / "tests").mkdir()
    (tmp_path / "mod.py").write_text("LIMIT = 5\n")
    tests = [tmp_path / rel for rel in ALL_CANDIDATES]
    for test in tests:
        test.write_text("x\n")
    repo = Repo(root=tmp_path, origin="", remotes=(), config=Config())
    monkeypatch.setattr(coverage_map, "CACHE_ROOT", tmp_path / "cache")
    monkeypatch.setattr(coverage_map, "candidates", lambda *_: tests)
    monkeypatch.setattr(coverage_map, "blob_hashes", lambda *_: ["h"])
    monkeypatch.setattr(cli.token, "is_valid", lambda *_: False)
    monkeypatch.setattr(cli.token, "write", lambda *_: None)
    monkeypatch.setattr(cli.waivers, "waived", lambda *_: None)
    emitted = []
    monkeypatch.setattr(cli, "_emit", emitted.append)

    recorded = {
        "contexts": {f"{EXECUTING_TEST}|run": [TEST_COVERED_LINE], f"{OTHER_TEST}|run": [OTHER_COVERED_LINE]}
    }

    def run_capped(*_):
        _write_coverage_db(tmp_path / ".coverage", str((tmp_path / "mod.py").resolve()), recorded["contexts"])
        return runner.PASSED

    monkeypatch.setattr(cli.runner, "run_capped", run_capped)

    reruns = []

    def run(line, broken_test=None, killer=EXECUTING_TEST, empty_coverage=False, contexts=None, mutant_lines=None):
        if contexts is not None:
            recorded["contexts"] = contexts
        baselines, classified = [], []

        def baseline_green(_repo, selected, _command, _timeout):
            baselines.append(selected)
            if broken_test and selected == ALL_CANDIDATES:
                raise GateError(f"baseline suite failed unmutated: {broken_test}")
            return COVERING_SECONDS if selected == COVERING_SET else FULL_SECONDS

        def classify(_repo, mutant, selected, _command, timeout):
            classified.append((selected, timeout))
            killed = any(t.startswith(killer) for t in selected)
            return runner.Result(mutant, runner.KILLED if killed else runner.SURVIVED, selected)

        monkeypatch.setattr(cli.runner, "baseline_green", baseline_green)
        monkeypatch.setattr(cli.runner, "classify", classify)

        def rerun_unmutated(_repo, selected, _command, _timeout):
            reruns.append(selected)
            if broken_test and selected == ALL_CANDIDATES:
                raise GateError("suite failed on the restored source")

        monkeypatch.setattr(cli.runner, "rerun_unmutated", rerun_unmutated)
        monkeypatch.setattr(cli.mutants, "generate", lambda *_: [_mutant(m) for m in mutant_lines or [line]])
        if empty_coverage:
            def no_coverage(*_):
                raise coverage_map.EmptyCoverageError("stale")

            monkeypatch.setattr(coverage_map, "covering_tests", no_coverage)
        cli._gate_file(repo, "mod.py", {line}, [])
        return baselines, classified, emitted

    run.reruns = reruns
    return run


def test_baseline_runs_the_covering_tests_not_every_candidate(gate):
    baselines, classified, _ = gate(TEST_COVERED_LINE)

    assert baselines == [COVERING_SET]
    assert classified == [([EXECUTING_TEST], COVERING_TIMEOUT)]


def test_timeout_is_derived_from_the_covering_baseline_duration(gate):
    _, _, emitted = gate(TEST_COVERED_LINE)

    assert "  mod.py: baseline 10.0s, per-mutant timeout 60s (from baseline)" in emitted


def test_broken_test_outside_the_covering_set_does_not_yield_a_false_kill_on_fallback(gate):
    with pytest.raises(GateError, match="test_limit"):
        gate(NEVER_EXECUTED_LINE, broken_test="tests/test_limit.py", killer="tests/test_limit.py")


def test_full_set_stage_is_timed_from_a_full_set_baseline(gate):
    baselines, classified, emitted = gate(NEVER_EXECUTED_LINE, killer="nothing")

    assert baselines == [COVERING_SET, ALL_CANDIDATES]
    assert classified == [(ALL_CANDIDATES, FULL_TIMEOUT)]
    assert "  mod.py: full-set baseline 200.0s, per-mutant timeout 1200s (from baseline)" in emitted


def test_full_baseline_runs_once_for_the_file_not_per_stage(gate):
    baselines, _, _ = gate(NEVER_EXECUTED_LINE, killer="nothing")

    assert baselines.count(ALL_CANDIDATES) == 1


def test_empty_coverage_baselines_every_candidate_and_times_from_it(gate):
    baselines, classified, emitted = gate(NEVER_EXECUTED_LINE, killer="nothing", empty_coverage=True)

    assert baselines == [ALL_CANDIDATES]
    assert classified == [(ALL_CANDIDATES, FULL_TIMEOUT)]
    assert "  mod.py: baseline 200.0s, per-mutant timeout 1200s (from baseline)" in emitted


def test_empty_coverage_baselines_once_for_a_file_with_several_mutants(gate):
    baselines, classified, _ = gate(
        NEVER_EXECUTED_LINE,
        killer="nothing",
        empty_coverage=True,
        mutant_lines=[TEST_COVERED_LINE, NEVER_EXECUTED_LINE],
    )

    assert baselines == [ALL_CANDIDATES]
    assert classified == [(ALL_CANDIDATES, FULL_TIMEOUT), (ALL_CANDIDATES, FULL_TIMEOUT)]


def test_broken_test_outside_the_covering_set_raises_no_restored_source_error_without_a_fallback_mutant(gate):
    gate(TEST_COVERED_LINE, broken_test="tests/test_limit.py")

    assert gate.reruns == [COVERING_SET]


def test_restored_source_check_runs_the_full_set_once_the_full_set_baseline_ran(gate):
    gate(NEVER_EXECUTED_LINE, killer="nothing")

    assert gate.reruns == [ALL_CANDIDATES]


@pytest.mark.parametrize("contexts", [NO_LINES_RECORDED, IMPORT_ONLY_LINES], ids=["no-lines", "import-only"])
def test_coverage_with_no_test_context_runs_every_candidate_at_every_stage(gate, contexts):
    baselines, classified, _ = gate(TEST_COVERED_LINE, killer="tests/test_limit.py", contexts=contexts)

    assert baselines == [ALL_CANDIDATES]
    assert classified == [(ALL_CANDIDATES, FULL_TIMEOUT)]
    assert gate.reruns == [ALL_CANDIDATES]
