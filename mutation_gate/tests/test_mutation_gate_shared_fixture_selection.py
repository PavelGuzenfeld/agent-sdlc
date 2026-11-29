"""Intent (#537): code reached only from setUpClass or a class/module-scoped
fixture is mutated against the tests sharing that fixture, so a mutant only a
later test of the class or module observes is killed, not left to survive."""

import shlex
import sys

import pytest

from mutation_gate import cli, coverage_map, runner, token
from mutation_gate.mutants import Mutant
from mutation_gate.repo import Config, Repo
from mutation_gate.tests.test_mutation_gate_coverage_map import _write_coverage_db

TARGET = "pkg/mod.py"
SHARED_LINE = 2
PYTHON = shlex.quote(sys.executable)

SET_UP_CLASS = (
    "import unittest\n"
    "from pkg.mod import grow\n\n\n"
    "class TestGrow(unittest.TestCase):\n"
    "    @classmethod\n"
    "    def setUpClass(cls):\n"
    "        cls.grown = grow(2)\n\n"
    "    def test_a_ignores_the_shared_value(self):\n"
    "        pass\n\n"
    "    def test_b_checks_the_shared_value(self):\n"
    "        assert self.grown == 3\n"
)
CLASS_FIXTURE = (
    "import pytest\n"
    "from pkg.mod import grow\n\n\n"
    "class TestGrow:\n"
    "    @pytest.fixture(scope='class')\n"
    "    def grown(self):\n"
    "        return grow(2)\n\n"
    "    def test_a_ignores_the_shared_value(self, grown):\n"
    "        pass\n\n"
    "    def test_b_checks_the_shared_value(self, grown):\n"
    "        assert grown == 3\n"
)
MODULE_FIXTURE = (
    "import pytest\n"
    "from pkg.mod import grow\n\n\n"
    "@pytest.fixture(scope='module')\n"
    "def grown():\n"
    "    return grow(2)\n\n\n"
    "def test_a_ignores_the_shared_value(grown):\n"
    "    pass\n\n\n"
    "def test_b_checks_the_shared_value(grown):\n"
    "    assert grown == 3\n"
)


SET_UP_MODULE = (
    "from pkg.mod import grow\n\n\n"
    "def setUpModule():\n"
    "    global grown\n"
    "    grown = grow(2)\n\n\n"
    "def test_a_ignores_the_shared_value():\n"
    "    pass\n\n\n"
    "def test_b_checks_the_shared_value():\n"
    "    assert grown == 3\n"
)
UNRELATED = (
    "from pkg.mod import grow\n\n\n"
    "def test_unrelated_never_calls_grow():\n"
    "    assert grow\n"
)


@pytest.mark.parametrize(
    "shared_setup", [SET_UP_CLASS, SET_UP_MODULE, CLASS_FIXTURE, MODULE_FIXTURE],
    ids=["setUpClass", "setUpModule", "class-fixture", "module-fixture"],
)
def test_mutant_reached_only_from_shared_setup_is_killed_by_a_later_test_of_that_scope(
    shared_setup, tmp_path, monkeypatch
):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("")
    (tmp_path / TARGET).write_text("def grow(x):\n    return x + 1\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_grow.py").write_text(shared_setup)
    (tmp_path / "tests" / "test_unrelated.py").write_text(UNRELATED)
    config = Config(
        test_command=f"{PYTHON} -m pytest -q -p no:cacheprovider {{tests}}",
        coverage_command=(
            f"{PYTHON} -m pytest -q -p no:cacheprovider --cov={{file}} "
            "--cov-context=test --cov-report= {tests}"
        ),
    )
    repo = Repo(root=tmp_path, origin="", remotes=(), config=config)
    for module in (coverage_map, runner, token):
        monkeypatch.setattr(module, "CACHE_ROOT", tmp_path / "cache")
    monkeypatch.setattr(cli, "_emit", lambda *_: None)
    selections = []
    classify = runner.classify

    def recorded_classify(_repo, mutant, selected, *args):
        selections.append(selected)
        return classify(_repo, mutant, selected, *args)

    monkeypatch.setattr(runner, "classify", recorded_classify)

    blocked, survivors, _ = cli._gate_file(repo, TARGET, {SHARED_LINE}, [])

    assert [m.ident for m in survivors] == []
    assert not blocked
    assert selections == [["tests/test_grow.py"], ["tests/test_grow.py"]]


SETUP_TEST = "tests/test_double.py::TestDouble::test_a"
OTHER_FILE_TEST = "tests/test_limit.py::test_limit"
ALL_TESTS = ["tests/test_double.py", "tests/test_limit.py"]


@pytest.fixture
def select(tmp_path, monkeypatch):
    (tmp_path / "tests").mkdir()
    (tmp_path / "mod.py").write_text("x = 1\n")
    tests = [tmp_path / rel for rel in ALL_TESTS]
    for test in tests:
        test.write_text("x\n")
    repo = Repo(root=tmp_path, origin="", remotes=(), config=Config())
    monkeypatch.setattr(coverage_map, "CACHE_ROOT", tmp_path / "cache")
    monkeypatch.setattr(coverage_map, "candidates", lambda *_: tests)
    monkeypatch.setattr(coverage_map, "blob_hashes", lambda *_: ["h"])
    monkeypatch.setattr(token, "is_valid", lambda *_: False)
    monkeypatch.setattr(token, "write", lambda *_: None)
    monkeypatch.setattr(runner, "baseline_green", lambda *_: 1.0)
    monkeypatch.setattr(runner, "rerun_unmutated", lambda *_: None)
    monkeypatch.setattr(cli, "_emit", lambda *_: None)
    mutant = Mutant(file="mod.py", line=SHARED_LINE, start=0, end=1, old="a", new="b", kind="op")
    monkeypatch.setattr(cli.mutants, "generate", lambda *_: [mutant])

    def run(contexts, killer):
        def run_capped(*_):
            path = str((tmp_path / "mod.py").resolve())
            _write_coverage_db(tmp_path / ".coverage", path, {c: [SHARED_LINE] for c in contexts})
            return runner.PASSED

        selections = []

        def classify(_repo, mutant, selected, *_):
            selections.append(selected)
            killed = any(t.startswith(killer) for t in selected)
            return runner.Result(mutant, runner.KILLED if killed else runner.SURVIVED, selected)

        monkeypatch.setattr(runner, "run_capped", run_capped)
        monkeypatch.setattr(runner, "classify", classify)
        blocked, _, _ = cli._gate_file(repo, "mod.py", {SHARED_LINE}, [])
        return selections, blocked

    return run


def test_shared_setup_line_runs_every_test_in_the_first_consumers_file(select):
    selections, blocked = select([f"{SETUP_TEST}|setup"], killer="tests/test_double.py")

    assert selections == [["tests/test_double.py"]]
    assert not blocked


def test_shared_setup_mutant_killed_only_in_another_file_is_killed_by_the_full_fallback(select):
    selections, blocked = select([f"{SETUP_TEST}|setup"], killer="tests/test_limit.py")

    assert selections == [["tests/test_double.py"], ALL_TESTS]
    assert not blocked


def test_line_run_by_one_test_and_set_up_by_another_keeps_the_runner_and_widens_the_setup(select):
    selections, blocked = select(
        [f"{SETUP_TEST}|setup", f"{OTHER_FILE_TEST}|run"], killer="nothing"
    )

    assert selections == [["tests/test_double.py", OTHER_FILE_TEST], ALL_TESTS]
    assert blocked


def test_shared_setup_survivor_whose_files_are_the_full_set_runs_once(select):
    selections, blocked = select(
        [f"{SETUP_TEST}|setup", f"{OTHER_FILE_TEST}|setup"], killer="nothing"
    )

    assert selections == [ALL_TESTS]
    assert blocked
