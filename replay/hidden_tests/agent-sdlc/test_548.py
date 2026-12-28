import pytest
from gate_repo import commit_files, run_gate

SECONDS_A_SUITE_TAKES = 2
SHORT, LONG = 1.0, 60.0


def _timeout(path: str, seconds: float) -> str:
    return f'[[timeout]]\npath = "{path}"\nbaseline_timeout = {seconds}\nmutant_timeout = {LONG}\n'


def _gate_slow_file(tmp_path, global_cap: float, *entries: str):
    root = tmp_path / "work"
    commit_files(root, {
        ".mutation-gate.toml": (
            f"baseline_timeout = {global_cap}\n"
            f"test_command = \": {{tests}}; sleep {SECONDS_A_SUITE_TAKES}; grep -q 'a + b' pkg/slow/gen.py\"\n"
            'coverage_command = ": {file} {tests}; exit 1"\n' + "".join(entries)
        ),
        "pkg/__init__.py": "", "pkg/slow/__init__.py": "",
        "pkg/slow/gen.py": "def add(a, b):\n    return a + b\n",
        "tests/test_gen.py": "from pkg.slow.gen import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n",
    })
    return run_gate(root, "--file", "pkg/slow/gen.py", "--no-adversary")


def test_a_path_entry_raises_the_baseline_cap_for_a_slow_file(tmp_path):
    run = _gate_slow_file(tmp_path, SHORT, _timeout("pkg/slow/", LONG))
    assert run.returncode == 0, run.stderr


def test_a_path_entry_lowers_the_baseline_cap_under_a_large_global_one(tmp_path):
    run = _gate_slow_file(tmp_path, LONG, _timeout("pkg/slow/", SHORT))
    assert run.returncode != 0
    assert "timed out" in run.stderr


@pytest.mark.parametrize("order", [1, -1])
def test_the_longest_matching_path_wins(tmp_path, order):
    entries = [_timeout("pkg/", SHORT), _timeout("pkg/slow/", LONG)][::order]
    run = _gate_slow_file(tmp_path, SHORT, *entries)
    assert run.returncode == 0, run.stderr


def test_a_file_under_no_entry_keeps_the_global_cap(tmp_path):
    run = _gate_slow_file(tmp_path, SHORT)
    assert run.returncode != 0
    assert "timed out" in run.stderr
