"""Intent: dotfiles#78 — the per-mutant timeout is scaled from a baseline that
rebuilds nothing, so where a build sits between the edit and the tests it is far
too small. A timed-out mutant is scored KILLED, so the gate reported a perfect
score having measured nothing, and said nothing about it."""

import contextlib
import dataclasses

import pytest

from mutation_gate import cli, repo as repo_mod, runner
from mutation_gate.mutants import Mutant

MUTANT = Mutant(file="src/x.py", line=1, start=0, end=1, old="a", new="b", kind="op")


@pytest.fixture
def verdict(tmp_path, monkeypatch):
    """Classify one mutant against a run that ends in `outcome`."""
    repo = repo_mod.Repo(root=tmp_path, origin="", remotes=(), config=repo_mod.Config())

    def _classify(outcome: str, capped: dict | None = None) -> str:
        monkeypatch.setattr(runner, "mutated", lambda *a: contextlib.nullcontext())

        def fake_run_tests(_repo, _tests, _cmd, timeout=None):
            if capped is not None:
                capped["timeout"] = timeout
            return outcome

        monkeypatch.setattr(runner, "_run_tests", fake_run_tests)
        return runner.classify(repo, MUTANT, ["t.py"], "cmd", 241.0).verdict

    return _classify


def test_a_mutant_that_timed_out_is_not_reported_as_an_ordinary_kill(verdict):
    assert verdict(runner.TIMED_OUT) == runner.KILLED_TIMEOUT


def test_a_mutant_that_timed_out_still_counts_as_killed_and_does_not_block(verdict):
    # A hang is a hang; blocking the gate on it is worse than a wrong verdict.
    assert verdict(runner.TIMED_OUT) != runner.SURVIVED


def test_the_cap_reaches_the_run_it_is_meant_to_cap(verdict):
    capped: dict = {}
    verdict(runner.PASSED, capped)
    assert capped["timeout"] == 241.0


def test_a_failing_run_is_an_ordinary_kill(verdict):
    assert verdict(runner.FAILED) == runner.KILLED


def test_a_passing_run_survives(verdict):
    assert verdict(runner.PASSED) == runner.SURVIVED


def test_a_run_that_exited_clean_without_the_pass_marker_is_not_a_survivor(verdict):
    assert verdict(runner.NO_PASS_MARKER) == runner.KILLED


@pytest.fixture
def gated(tmp_path, monkeypatch):
    """Gate one file whose mutants all end in `outcome`, returning what the run
    printed and whether it blocked."""

    def _run(
        outcomes: list[str],
        config: repo_mod.Config,
        baseline: float,
        cover: dict | Exception | None = None,
        full_baseline: float | None = None,
        mutant_lines: list[int] | None = None,
        rel: str = "src/x.py",
    ):
        repo = repo_mod.Repo(root=tmp_path, origin="", remotes=(), config=config)
        (tmp_path / "t.py").write_text("x\n")
        seen: dict = {"lines": []}

        monkeypatch.setattr(cli.coverage_map, "candidates", lambda *a: [tmp_path / "t.py"])
        monkeypatch.setattr(cli.coverage_map, "blob_hashes", lambda *a: ["h"])

        def fake_covering_tests(*_args):
            if isinstance(cover, Exception):
                raise cover
            return cover if cover is not None else {}

        monkeypatch.setattr(cli.coverage_map, "covering_tests", fake_covering_tests)
        monkeypatch.setattr(cli.token, "is_valid", lambda *a: False)
        monkeypatch.setattr(cli.token, "write", lambda *a: None)
        found = [dataclasses.replace(MUTANT, line=n) for n in mutant_lines or [1] * len(outcomes)]
        monkeypatch.setattr(cli.mutants, "generate", lambda *a: found)

        def fake_baseline(_repo, tests, _cmd):
            seen.setdefault("baseline_tests", tests)
            seen.setdefault("baseline_calls", []).append(tests)
            if full_baseline is not None and tests == ["t.py"]:
                return full_baseline
            return baseline

        monkeypatch.setattr(cli.runner, "baseline_green", fake_baseline)
        monkeypatch.setattr(cli.runner, "rerun_unmutated", lambda *a: None)
        monkeypatch.setattr(cli.waivers, "waived", lambda *a: None)
        remaining = list(outcomes)

        def fake_classify(_repo, mutant, tests, _cmd, timeout):
            seen["timeout"] = timeout
            seen.setdefault("timeouts", []).append(timeout)
            return runner.Result(mutant, remaining.pop(0), tests)

        monkeypatch.setattr(cli.runner, "classify", fake_classify)
        monkeypatch.setattr(cli, "_emit", lambda line="": seen["lines"].append(line))
        blocked, seen["survivors"], _cands = cli._gate_file(repo, rel, {1}, [])
        seen["blocked"] = blocked
        return seen

    return _run


def test_a_configured_cap_replaces_the_derived_one_rather_than_bounding_it(gated):
    # Deliberately below both the derived value and the 30s floor: a config that
    # only ever raises the cap is not an override.
    seen = gated([runner.KILLED], repo_mod.Config(mutant_timeout=5.0), baseline=100.0)
    assert seen["timeout"] == 5.0
    assert any("5s (configured)" in line for line in seen["lines"])


def test_a_derived_cap_scales_the_baseline_up_not_down(gated):
    seen = gated([runner.KILLED], repo_mod.Config(), baseline=100.0)
    assert seen["timeout"] == 600.0


def test_a_derived_cap_never_falls_below_thirty_seconds(gated):
    seen = gated([runner.KILLED], repo_mod.Config(), baseline=0.1)
    assert seen["timeout"] == 30.0


def test_a_run_says_how_many_of_its_mutants_timed_out_not_merely_that_some_did(gated):
    seen = gated(
        [runner.KILLED_TIMEOUT, runner.KILLED, runner.KILLED],
        repo_mod.Config(),
        baseline=1.0,
    )
    assert seen["blocked"] is False
    assert any("1/3 mutant(s) timed out" in line for line in seen["lines"])
    assert any("mutant_timeout" in line for line in seen["lines"])


def test_a_run_with_no_timeouts_stays_quiet_about_them(gated):
    seen = gated([runner.KILLED, runner.KILLED], repo_mod.Config(), baseline=1.0)
    assert seen["blocked"] is False
    assert not any("timed out" in line for line in seen["lines"])


def test_empty_coverage_says_so_instead_of_silently_widening(gated):
    empty = cli.coverage_map.EmptyCoverageError("the coverage run failed")
    seen = gated([runner.KILLED], repo_mod.Config(), baseline=1.0, cover=empty)
    assert any("coverage came back empty (the coverage run failed)" in line for line in seen["lines"])


def test_nonempty_coverage_stays_quiet_about_the_empty_notice(gated):
    seen = gated([runner.KILLED], repo_mod.Config(), baseline=1.0, cover={1: ["t.py::test_x"]})
    assert not any("coverage came back empty" in line for line in seen["lines"])


def test_baseline_runs_only_the_covering_tests_the_mutants_run(gated):
    seen = gated([runner.KILLED], repo_mod.Config(), baseline=1.0, cover={1: ["u.py::test_x|run"]})
    assert seen["baseline_tests"] == ["u.py::test_x"]


def test_baseline_falls_back_to_all_candidates_when_coverage_is_empty(gated):
    empty = cli.coverage_map.EmptyCoverageError("the coverage run failed")
    seen = gated([runner.KILLED], repo_mod.Config(), baseline=1.0, cover=empty)
    assert seen["baseline_tests"] == ["t.py"]


def test_baseline_includes_all_candidates_when_a_mutant_line_has_no_coverage(gated):
    seen = gated([runner.KILLED], repo_mod.Config(), baseline=1.0, cover={2: ["u.py::test_x|run"]})
    assert seen["baseline_tests"] == ["t.py"]


def test_baseline_covers_the_whole_file_a_shared_setup_mutant_runs(gated):
    cover = {1: ["u.py::test_x|setup"]}
    seen = gated([runner.KILLED], repo_mod.Config(), baseline=1.0, cover=cover)
    assert seen["baseline_tests"] == ["u.py"]


def test_progress_counts_mutants_from_one(gated):
    seen = gated([runner.KILLED, runner.KILLED], repo_mod.Config(), baseline=1.0)
    progress = [line.split(" src/x.py")[0] for line in seen["lines"] if line.startswith("  [")]
    assert progress == ["  [1/2]", "  [2/2]"]


def test_a_non_python_target_never_gets_the_empty_coverage_notice(gated):
    seen = gated([runner.KILLED], repo_mod.Config(), baseline=1.0, cover={}, rel="src/x.cpp")
    assert not any("coverage came back empty" in line for line in seen["lines"])


def test_a_survivor_alongside_a_timeout_still_blocks_and_both_are_reported(gated):
    seen = gated([runner.KILLED_TIMEOUT, runner.SURVIVED], repo_mod.Config(), baseline=1.0)
    assert seen["blocked"] is True
    assert any("1/2 mutant(s) timed out" in line for line in seen["lines"])
    assert seen["survivors"] == [MUTANT]


def test_a_surviving_mutant_is_not_counted_as_a_timeout(gated):
    seen = gated([runner.SURVIVED], repo_mod.Config(), baseline=1.0)
    assert seen["blocked"] is True
    assert not any("timed out" in line for line in seen["lines"])


def test_mutant_timeout_is_configurable_because_the_derived_one_assumes_no_build(tmp_path):
    (tmp_path / repo_mod.CONFIG_NAME).write_text("mutant_timeout = 241.0\n")
    assert repo_mod.Config.load(tmp_path).mutant_timeout == 241.0


def test_an_unset_mutant_timeout_leaves_the_gate_deriving_one(tmp_path):
    (tmp_path / repo_mod.CONFIG_NAME).write_text("language = 'python'\n")
    assert repo_mod.Config.load(tmp_path).mutant_timeout is None


SLOW_PATH_CONFIG = (
    "mutant_timeout = 20.0\n"
    "[[timeout]]\npath = \"src/golden/\"\nmutant_timeout = 900.0\n"
)


def test_a_file_under_a_timeout_path_gets_that_paths_cap_not_the_global_one(gated, tmp_path):
    (tmp_path / repo_mod.CONFIG_NAME).write_text(SLOW_PATH_CONFIG)
    config = repo_mod.Config.load(tmp_path)
    seen = gated([runner.KILLED], config, baseline=1.0, rel="src/golden/gen.py")
    assert seen["timeout"] == 900.0
    assert any("900s (configured)" in line for line in seen["lines"])


def test_a_file_outside_every_timeout_path_falls_back_to_the_global_cap(gated, tmp_path):
    (tmp_path / repo_mod.CONFIG_NAME).write_text(SLOW_PATH_CONFIG)
    config = repo_mod.Config.load(tmp_path)
    seen = gated([runner.KILLED], config, baseline=1.0, rel="src/fast.py")
    assert seen["timeout"] == 20.0


def test_a_file_outside_every_timeout_path_with_no_global_cap_derives_one(gated):
    config = repo_mod.Config(timeout=[repo_mod.PathTimeout("src/golden/", 900.0)])
    seen = gated([runner.KILLED], config, baseline=100.0, rel="src/fast.py")
    assert seen["timeout"] == 600.0


@pytest.mark.parametrize("order", [1, -1])
def test_the_longest_matching_timeout_path_wins_whatever_the_listed_order(gated, order):
    entries = [repo_mod.PathTimeout("src/", 60.0), repo_mod.PathTimeout("src/golden/", 900.0)]
    config = repo_mod.Config(timeout=entries[::order])
    seen = gated([runner.KILLED], config, baseline=1.0, rel="src/golden/gen.py")
    assert seen["timeout"] == 900.0


@pytest.mark.parametrize("entry", [
    'path = "src/"\n',
    "mutant_timeout = 60.0\n",
    'path = "src/"\nmutant_timeout = 60.0\nreason = "slow"\n',
    'path = "src/"\nmutant_timeout = 0\n',
    'path = "src/"\nmutant_timeout = true\n',
    'path = "src/"\nmutant_timeout = "60"\n',
])
def test_a_timeout_entry_without_exactly_a_path_and_a_positive_cap_is_refused(tmp_path, entry):
    (tmp_path / repo_mod.CONFIG_NAME).write_text(f"[[timeout]]\n{entry}")
    with pytest.raises(repo_mod.GateError, match=r"\[\[timeout\]\]"):
        repo_mod.Config.load(tmp_path)


def test_a_sub_second_timeout_cap_is_accepted_as_positive(tmp_path):
    (tmp_path / repo_mod.CONFIG_NAME).write_text('[[timeout]]\npath = "src/"\nmutant_timeout = 0.5\n')
    assert repo_mod.Config.load(tmp_path).timeout == [repo_mod.PathTimeout("src/", 0.5)]


SETUP_COVER = {1: ["u.py::test_x|setup"]}


def test_a_fallback_run_gets_a_timeout_derived_from_the_full_candidate_baseline(gated):
    seen = gated(
        [runner.SURVIVED, runner.KILLED], repo_mod.Config(), baseline=1.0,
        cover=SETUP_COVER, full_baseline=100.0, mutant_lines=[1],
    )
    assert seen["timeouts"] == [30.0, 600.0]


def test_a_configured_cap_also_governs_the_fallback_and_skips_the_full_baseline(gated):
    seen = gated(
        [runner.SURVIVED, runner.KILLED], repo_mod.Config(mutant_timeout=5.0), baseline=1.0,
        cover=SETUP_COVER, full_baseline=100.0, mutant_lines=[1],
    )
    assert seen["timeouts"] == [5.0, 5.0]
    assert seen["baseline_calls"] == [["u.py"]]


def test_a_file_where_no_mutant_falls_back_never_measures_the_full_baseline(gated):
    seen = gated([runner.KILLED], repo_mod.Config(), baseline=1.0, cover=SETUP_COVER, full_baseline=100.0)
    assert seen["baseline_calls"] == [["u.py"]]


def test_the_full_baseline_is_measured_once_for_every_mutant_that_falls_back(gated):
    seen = gated(
        [runner.SURVIVED, runner.KILLED, runner.SURVIVED, runner.KILLED], repo_mod.Config(),
        baseline=1.0, cover=SETUP_COVER, full_baseline=100.0, mutant_lines=[1, 1],
    )
    assert seen["baseline_calls"] == [["u.py"], ["t.py"]]
    assert seen["timeouts"] == [30.0, 600.0, 30.0, 600.0]


def test_baseline_is_the_sorted_union_of_every_mutants_first_stage(gated):
    cover = {1: ["u.py::test_b|run"], 2: ["u.py::test_a|run", "u.py::test_b|run"]}
    seen = gated(
        [runner.KILLED, runner.KILLED], repo_mod.Config(), baseline=1.0,
        cover=cover, mutant_lines=[1, 2],
    )
    assert seen["baseline_tests"] == ["u.py::test_a", "u.py::test_b"]


def test_mutants_with_different_covering_sets_share_one_baseline_when_none_falls_back(gated):
    cover = {1: ["u.py::test_a|run"], 2: ["u.py::test_b|run"]}
    seen = gated(
        [runner.KILLED, runner.KILLED], repo_mod.Config(), baseline=100.0,
        cover=cover, mutant_lines=[1, 2],
    )
    assert seen["baseline_calls"] == [["u.py::test_a", "u.py::test_b"]]
    assert seen["timeouts"] == [600.0, 600.0]
