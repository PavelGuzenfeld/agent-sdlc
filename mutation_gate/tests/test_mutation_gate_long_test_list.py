"""Intent: agent-sdlc#568 — a covering set whose expanded command passes the
kernel's single-argument limit must still run and give the verdict a short list
would, instead of dying with `OSError: Argument list too long`."""

import pytest

from mutation_gate import repo as repo_mod, runner

SINGLE_ARGUMENT_LIMIT = 131072
RECORD_AND_PASS = ": {tests}; echo run >> calls.txt"
RECORD_AND_FAIL_ON_SECOND_RUN = (
    ": {tests}; echo run >> calls.txt; test $(wc -l < calls.txt) -lt 2"
)


def _repo(tmp_path):
    return repo_mod.Repo(root=tmp_path, origin="", remotes=(), config=repo_mod.Config())


def _node_ids(files: int, per_file: int) -> list[str]:
    return [
        f"tests/test_file_{f:04d}.py::test_case_{c:04d}_with_a_long_descriptive_name"
        for f in range(files)
        for c in range(per_file)
    ]


def _run_count(tmp_path) -> int:
    return len((tmp_path / "calls.txt").read_text().splitlines())


def test_node_ids_past_the_single_argument_limit_still_run_and_pass(tmp_path):
    ids = _node_ids(files=40, per_file=60)
    assert len(" ".join(ids)) > SINGLE_ARGUMENT_LIMIT
    verdict = runner._run_tests(_repo(tmp_path), ids, RECORD_AND_PASS)
    assert verdict == runner.PASSED


def test_node_ids_past_the_limit_are_collapsed_to_one_run_per_file_list(tmp_path):
    runner._run_tests(_repo(tmp_path), _node_ids(files=40, per_file=60), RECORD_AND_PASS)
    assert _run_count(tmp_path) == 1


def test_file_paths_still_past_the_limit_are_chunked_and_all_chunks_run(tmp_path):
    paths = [f"tests/{'d' * 200}/test_file_{n:05d}.py" for n in range(1500)]
    assert len(" ".join(paths)) > 2 * SINGLE_ARGUMENT_LIMIT
    assert runner._run_tests(_repo(tmp_path), paths, RECORD_AND_PASS) == runner.PASSED
    assert _run_count(tmp_path) >= 3


def test_a_failing_chunk_fails_the_whole_run(tmp_path):
    paths = [f"tests/{'d' * 200}/test_file_{n:05d}.py" for n in range(1500)]
    verdict = runner._run_tests(_repo(tmp_path), paths, RECORD_AND_FAIL_ON_SECOND_RUN)
    assert verdict == runner.FAILED


def test_baseline_with_a_long_list_runs_instead_of_crashing(tmp_path):
    runner.baseline_green(_repo(tmp_path), _node_ids(files=40, per_file=60), RECORD_AND_PASS)
    assert _run_count(tmp_path) == 1


def test_a_short_list_keeps_its_node_ids_in_one_command(tmp_path):
    ids = ["tests/test_a.py::test_one", "tests/test_a.py::test_two"]
    commands = runner._test_commands("pytest {tests}", ids)
    assert commands == ["pytest tests/test_a.py::test_one tests/test_a.py::test_two"]


@pytest.fixture
def budget_19(monkeypatch):
    monkeypatch.setattr(runner, "_COMMAND_LENGTH_BUDGET", 19)


def test_a_command_exactly_at_the_budget_keeps_its_node_ids(budget_19):
    ids = ["a.py::1", "b.py::2"]
    assert len("pre " + " ".join(ids)) == 19
    assert runner._test_commands("pre {tests}", ids) == ["pre a.py::1 b.py::2"]


def test_chunks_fill_up_to_the_budget_and_no_further(budget_19):
    files = [f"{name}.py" for name in "abcdefg"]
    commands = runner._test_commands("pre {tests}", files)
    assert commands == [
        "pre a.py b.py c.py",
        "pre d.py e.py f.py",
        "pre g.py",
    ]


def test_collapsing_keeps_each_file_once_in_first_seen_order(budget_19):
    ids = ["b.py::t1", "a.py::t1", "b.py::t2", "a.py::t2", "c.py::t1"]
    assert runner._test_commands("pre {tests}", ids) == ["pre b.py a.py c.py"]


@pytest.fixture
def baseline_verdicts(monkeypatch, budget_19):
    seen: list[str] = []

    def install(*verdicts: str):
        queue = iter(verdicts)

        def fake(_repo, command, _timeout):
            seen.append(command)
            return next(queue)

        monkeypatch.setattr(runner, "_baseline_outcome", fake)
        return seen

    return install


FILES = [f"{name}.py" for name in "abcdefg"]


def test_baseline_stops_at_the_first_chunk_that_is_not_green(tmp_path, baseline_verdicts):
    seen = baseline_verdicts(runner.PASSED, runner.FAILED, runner.PASSED)
    with pytest.raises(runner.GateError):
        runner.baseline_green(_repo(tmp_path), FILES, "pre {tests}")
    assert len(seen) == 2


def test_baseline_with_every_chunk_green_runs_them_all(tmp_path, baseline_verdicts):
    seen = baseline_verdicts(runner.PASSED, runner.PASSED, runner.PASSED)
    runner.baseline_green(_repo(tmp_path), FILES, "pre {tests}")
    assert len(seen) == 3


def test_baseline_fails_when_only_a_late_chunk_is_not_green(tmp_path, baseline_verdicts):
    baseline_verdicts(runner.PASSED, runner.PASSED, runner.FAILED)
    with pytest.raises(runner.GateError):
        runner.baseline_green(_repo(tmp_path), FILES, "pre {tests}")


def test_every_path_runs_exactly_once_across_the_chunks(tmp_path):
    paths = [f"tests/{'d' * 200}/test_file_{n:05d}.py" for n in range(1500)]
    runner._run_tests(_repo(tmp_path), paths, "echo {tests} >> args.txt")
    ran = (tmp_path / "args.txt").read_text().split()
    assert sorted(ran) == sorted(paths)


def test_the_default_budget_leaves_room_under_the_single_argument_limit():
    assert runner._COMMAND_LENGTH_BUDGET < SINGLE_ARGUMENT_LIMIT
