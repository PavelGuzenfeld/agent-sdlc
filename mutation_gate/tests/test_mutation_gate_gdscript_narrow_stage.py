"""Intent (#546): a .gd mutant runs the tests named after the target (else the
direct reachers) first and all candidates only if it survives them."""

import pytest

from mutation_gate import cli, coverage_map, runner
from mutation_gate.mutants import Mutant
from mutation_gate.tests.test_mutation_gate_coverage_map import _godot_repo

TARGET = "game/scripts/main.gd"
NAMED_TEST = "game/test/main_test.gd"
DISTANT_TEST = "game/test/test_far.gd"
DIRECT_TEST = "game/test/test_boot.gd"
ALL_TESTS = [DIRECT_TEST, DISTANT_TEST]
NARROW_SECONDS = 10.0
FULL_SECONDS = 200.0

@pytest.fixture
def gate(tmp_path, monkeypatch):
    def build(named):
        tests = {"test_far.gd": 'const Helper = preload("res://scripts/helper.gd")\n',
                 "test_boot.gd": 'const Main = preload("res://scripts/main.gd")\n'}
        if named:
            tests["main_test.gd"] = "extends GutTest\n"
        repo, _ = _godot_repo(tmp_path, tests, closure_depth=2)
        (tmp_path / "game" / "scripts" / "helper.gd").write_text(
            'const Main = preload("res://scripts/main.gd")\n')
        return repo

    monkeypatch.setattr(coverage_map, "CACHE_ROOT", tmp_path / "cache")
    monkeypatch.setattr(coverage_map, "blob_hashes", lambda *_: ["h"])
    monkeypatch.setattr(cli.token, "is_valid", lambda *_: False)
    monkeypatch.setattr(cli.token, "write", lambda *_: None)
    monkeypatch.setattr(cli.waivers, "waived", lambda *_: None)
    monkeypatch.setattr(cli, "_emit", lambda *_: None)
    mutant = Mutant(file=TARGET, line=1, start=0, end=1, old="a", new="b", kind="op")
    monkeypatch.setattr(cli.mutants, "generate", lambda *_: [mutant])

    def run(named, killer):
        baselines, classified, reruns, verdicts = [], [], [], []

        def baseline_green(_repo, selected, _command):
            baselines.append(selected)
            return FULL_SECONDS if len(selected) > 1 else NARROW_SECONDS

        def classify(_repo, m, selected, _command, timeout):
            classified.append((selected, timeout))
            verdict = runner.KILLED if killer in selected else runner.SURVIVED
            verdicts.append(verdict)
            return runner.Result(m, verdict, selected)

        monkeypatch.setattr(cli.runner, "baseline_green", baseline_green)
        monkeypatch.setattr(cli.runner, "classify", classify)
        monkeypatch.setattr(cli.runner, "rerun_unmutated",
                            lambda _repo, selected, _command: reruns.append(selected))
        blocked, _, _ = cli._gate_file(build(named), TARGET, {1}, [])
        return blocked, baselines, classified, reruns

    return run


def test_mutant_the_named_test_kills_runs_only_that_file(gate):
    blocked, baselines, classified, reruns = gate(named=True, killer=NAMED_TEST)

    assert not blocked
    assert classified == [([NAMED_TEST], cli.TIMEOUT_FACTOR * NARROW_SECONDS)]
    assert baselines == [[NAMED_TEST]]
    assert reruns == [[NAMED_TEST]]


def test_mutant_only_a_distant_test_kills_runs_the_narrow_set_then_all_candidates(gate):
    blocked, baselines, classified, reruns = gate(named=True, killer=DISTANT_TEST)
    everything = [NAMED_TEST, DIRECT_TEST, DISTANT_TEST]

    assert not blocked
    assert [selected for selected, _ in classified] == [[NAMED_TEST], everything]
    assert classified[1][1] == cli.TIMEOUT_FACTOR * FULL_SECONDS
    assert baselines == [[NAMED_TEST], everything]
    assert reruns == [everything]


def test_mutant_surviving_the_narrow_set_is_not_survived_before_all_candidates_ran(gate):
    blocked, _, classified, _ = gate(named=True, killer="nothing")

    assert blocked
    assert len(classified) == 2


def test_without_a_named_test_the_narrow_set_is_the_direct_reachers(gate):
    blocked, _, classified, _ = gate(named=False, killer=DISTANT_TEST)

    assert not blocked
    assert [selected for selected, _ in classified] == [[DIRECT_TEST], ALL_TESTS]
