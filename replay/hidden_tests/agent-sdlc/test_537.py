import pytest
from gate_repo import PYTEST, commit_files, run_gate

SET_UP_CLASS = """import unittest
from pkg.mod import grow


class TestGrow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.grown = grow(2)

    def test_a_ignores_the_shared_value(self):
        pass

    def test_b_checks_the_shared_value(self):
        assert self.grown == 3
"""
CLASS_FIXTURE = """import pytest
from pkg.mod import grow


class TestGrow:
    @pytest.fixture(scope="class")
    def grown(self):
        return grow(2)

    def test_a_ignores_the_shared_value(self, grown):
        pass

    def test_b_checks_the_shared_value(self, grown):
        assert grown == 3
"""
MODULE_FIXTURE = """import pytest
from pkg.mod import grow


@pytest.fixture(scope="module")
def grown():
    return grow(2)


def test_a_ignores_the_shared_value(grown):
    pass


def test_b_checks_the_shared_value(grown):
    assert grown == 3
"""


def _gate(tmp_path, shared_setup: str):
    root = tmp_path / "work"
    commit_files(root, {
        ".mutation-gate.toml": (
            f'test_command = "{PYTEST} {{tests}}"\n'
            f'coverage_command = "{PYTEST} --cov={{file}} --cov-context=test --cov-report= {{tests}}"\n'
        ),
        "pkg/__init__.py": "",
        "pkg/mod.py": "def grow(x):\n    return x + 1\n",
        "tests/test_grow.py": shared_setup,
    })
    return run_gate(root, "--file", "pkg/mod.py", "--lines", "2", "--no-adversary")


@pytest.mark.parametrize("shared_setup", [SET_UP_CLASS, CLASS_FIXTURE, MODULE_FIXTURE],
                         ids=["setUpClass", "class-fixture", "module-fixture"])
def test_a_mutant_reached_only_from_shared_setup_is_killed_by_a_later_test(tmp_path, shared_setup):
    run = _gate(tmp_path, shared_setup)
    assert run.returncode == 0, run.stderr


def test_a_mutant_in_shared_setup_that_no_test_checks_still_survives(tmp_path):
    run = _gate(tmp_path, MODULE_FIXTURE.replace("assert grown == 3", "assert grown"))
    assert run.returncode == 1, run.stderr
