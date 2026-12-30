from gate_repo import PYTEST, commit_files, run_gate

IMPORTS = "import sys\nfrom pathlib import Path\n\n"
TOOLS = 'str(Path(__file__).resolve().parent.parent / "tools")'
CHECKS = "\nfrom geo import grow\n\n\ndef test_grow():\n    assert grow(2) == 3\n"


def _gate(tmp_path, path_change: str):
    root = tmp_path / "work"
    commit_files(root, {
        ".mutation-gate.toml": (
            f'test_command = "{PYTEST} {{tests}}"\n'
            f'coverage_command = "{PYTEST} --cov={{file}} --cov-context=test --cov-report= {{tests}}"\n'
        ),
        "tools/geo.py": "def grow(x):\n    return x + 1\n",
        "tests/test_grow.py": IMPORTS + path_change + CHECKS,
        "tests/test_unrelated.py": "def test_name():\n    assert 'geo'\n",
    })
    return run_gate(root, "--file", "tools/geo.py", "--lines", "2", "--no-adversary")


def test_a_test_that_adds_its_path_by_slice_assignment_kills_the_mutants_it_covers(tmp_path):
    run = _gate(tmp_path, f"sys.path[:0] = [{TOOLS}]")
    assert run.returncode == 0, run.stdout + run.stderr


def test_a_test_that_adds_its_path_by_insert_still_kills_them(tmp_path):
    run = _gate(tmp_path, f"sys.path.insert(0, {TOOLS})")
    assert run.returncode == 0, run.stdout + run.stderr
