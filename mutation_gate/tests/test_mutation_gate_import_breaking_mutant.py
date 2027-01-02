"""Intent: #677 - the unmutated tests pass and a mutant makes a module fail at
import, so pytest aborts in collection. That mutant is killed, not a refusal."""

import shlex
import sys
from dataclasses import replace

import pytest

from mutation_gate import cli, coverage_map, runner, token
from mutation_gate.mutants import Mutant
from mutation_gate.repo import Config, GateError, Repo

PYTEST = f"{shlex.quote(sys.executable)} -m pytest -q -p no:cacheprovider"
TARGET = "mod.py"
SOURCE = 'KEYS = {b"a" + b"b": 1}\n\n\ndef lookup():\n    return KEYS[b"ab"]\n'
TEST = "from mod import lookup\n\n\ndef test_lookup():\n    assert lookup() == 1\n"


def _repo(tmp_path, monkeypatch, config: Config) -> Repo:
    for module in (coverage_map, runner, token):
        monkeypatch.setattr(module, "CACHE_ROOT", tmp_path / "cache")
    return Repo(root=tmp_path, origin="", remotes=(), config=config)


def test_gate_counts_a_mutant_that_breaks_the_conftest_import_as_killed(tmp_path, monkeypatch):
    (tmp_path / TARGET).write_text(SOURCE)
    (tmp_path / "conftest.py").write_text("import mod\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_mod.py").write_text(TEST)
    config = Config(
        test_command=f"{PYTEST} {{tests}}",
        coverage_command=f"{PYTEST} --cov={{file}} --cov-context=test --cov-report= {{tests}}",
    )
    repo = _repo(tmp_path, monkeypatch, config)
    emitted = []
    monkeypatch.setattr(cli, "_emit", lambda line="": emitted.append(line))

    blocked, survivors, _ = cli._gate_file(repo, TARGET, {1}, [])

    assert (blocked, [m.ident for m in survivors]) == (False, [])
    assert any('b"a" - b"b"' in line for line in emitted), emitted
    assert not any("timed out" in line for line in emitted), emitted


BROKEN_BY_MUTANT = Mutant(
    file=TARGET, line=1, start=SOURCE.index("+"), end=SOURCE.index("+") + 1,
    old="+", new="-", kind="op",
)


@pytest.fixture
def classify_node_id(tmp_path, monkeypatch):
    def run(files: dict[str, str], node_id: str, options: str = "", mutant=BROKEN_BY_MUTANT):
        for name, text in {TARGET: SOURCE, **files}.items():
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name).write_text(text)
        repo = _repo(tmp_path, monkeypatch, Config())
        command = f"PYTHONPATH=. {PYTEST} {options} {{tests}}"
        return runner.classify(repo, mutant, [node_id], command, 60.0)

    return run


@pytest.mark.parametrize("options", ["", "--color=yes", "--tb=short"])
def test_a_node_id_of_a_module_the_mutant_broke_is_killed(classify_node_id, options):
    result = classify_node_id({"test_mod.py": TEST}, "test_mod.py::test_lookup", options)

    assert result.verdict == runner.KILLED


def test_a_plugin_the_mutant_broke_is_killed(classify_node_id):
    result = classify_node_id({"test_mod.py": TEST}, "test_mod.py::test_lookup", "-p mod")

    assert result.verdict == runner.KILLED


def test_a_module_in_a_package_the_mutant_broke_is_killed(classify_node_id):
    result = classify_node_id(
        {"pkg/__init__.py": "", "pkg/mod.py": SOURCE, "test_mod.py": "from pkg.mod import lookup\n"},
        "test_mod.py::test_lookup",
        mutant=replace(BROKEN_BY_MUTANT, file="pkg/mod.py"),
    )

    assert result.verdict == runner.KILLED


def test_a_failure_raised_below_the_mutated_module_is_killed(classify_node_id):
    source = "from helper import check\ncheck(1 + 1)\n"
    helper = "def check(total):\n    if total != 2:\n        raise TypeError(total)\n"
    plus = source.index("+")

    result = classify_node_id(
        {TARGET: source, "helper.py": helper, "test_mod.py": "import mod\n"},
        "test_mod.py::test_lookup",
        mutant=replace(BROKEN_BY_MUTANT, line=2, start=plus, end=plus + 1),
    )

    assert result.verdict == runner.KILLED


HARMLESS = Mutant(file=TARGET, line=5, start=SOURCE.index('b"ab"'), end=SOURCE.index('b"ab"') + 1,
                  old="b", new="B", kind="op")


@pytest.mark.parametrize(
    "files, node_id",
    [
        ({"test_mod.py": TEST}, "test_mod.py::test_absent"),
        ({"test_mod.py": "import absent_dependency\n"}, "test_mod.py::test_lookup"),
        (
            {"test_mod.py": "import othermod\n", "othermod.py": "raise TypeError('mod.py:1: in x')\n"},
            "test_mod.py::test_lookup",
        ),
        (
            {"test_mod.py": "import sub.mod\n", "sub/mod.py": "raise TypeError\n"},
            "test_mod.py::test_lookup",
        ),
        (
            {"test_mod.py": "import printer\n", "printer.py": "print('mod.py:1: in x')\nraise TypeError\n"},
            "test_mod.py::test_lookup",
        ),
        (
            {"test_mod.py": "import old_mod\n", "old_mod.py": "raise TypeError\n"},
            "test_mod.py::test_lookup",
        ),
    ],
    ids=[
        "absent-test-on-a-healthy-module", "missing-dependency", "message-naming-the-file",
        "same-name-in-a-directory", "file-named-in-captured-output", "name-ending-in-the-file",
    ],
)
def test_an_abort_with_no_frame_in_the_mutated_file_still_refuses(
    classify_node_id, files, node_id
):
    with pytest.raises(GateError, match="no test failed"):
        classify_node_id(files, node_id, mutant=HARMLESS)


def test_a_gpu_out_of_memory_raised_in_the_mutated_file_still_refuses(classify_node_id):
    out_of_memory = Mutant(
        file=TARGET, line=1, start=0, end=0, old="",
        new='raise RuntimeError("CUDA out of memory")\n', kind="op",
    )

    with pytest.raises(GateError, match="reported a GPU out-of-memory error and exited 4"):
        classify_node_id({"test_mod.py": TEST}, "test_mod.py::test_lookup", mutant=out_of_memory)
