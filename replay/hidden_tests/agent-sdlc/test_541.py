from gate_repo import PYTEST, commit_files, run_gate

COVERAGE = f"{PYTEST} --cov={{file}} --cov-context=test --cov-report= {{tests}}"


def _test_runs(tmp_path, coverage_command: str) -> list[str]:
    root = tmp_path / "work"
    ran = tmp_path / "ran.log"
    commit_files(root, {
        ".mutation-gate.toml": (
            f'test_command = "echo {{tests}} >> {ran}; {PYTEST} {{tests}}"\n'
            f'coverage_command = "{coverage_command}"\n'
        ),
        "pkg/__init__.py": "",
        "pkg/mod.py": "def double(x):\n    return x * 2\n",
        "tests/test_double.py": "from pkg.mod import double\n\n\ndef test_double():\n    assert double(3) == 6\n",
        "tests/test_unrelated.py": "import pkg.mod\n\n\ndef test_name():\n    assert pkg.mod.__name__ == 'pkg.mod'\n",
    })
    run = run_gate(root, "--file", "pkg/mod.py", "--lines", "2", "--no-adversary")
    assert run.returncode == 0, run.stdout + run.stderr
    return ran.read_text().splitlines()


def test_the_baseline_runs_the_covering_tests_not_every_candidate(tmp_path):
    baseline = _test_runs(tmp_path, COVERAGE)[0]
    assert "tests/test_double.py" in baseline
    assert "tests/test_unrelated.py" not in baseline


def test_the_baseline_runs_every_candidate_when_coverage_came_back_empty(tmp_path):
    baseline = _test_runs(tmp_path, ": {file} {tests}; exit 1")[0]
    assert "tests/test_double.py" in baseline
    assert "tests/test_unrelated.py" in baseline
