import pytest
from gate_repo import commit_files, run_gate, stage_files


def _gate_untested_file(tmp_path, waived: str):
    root = tmp_path / "work"
    commit_files(root, {
        ".mutation-gate-waivers.toml": f'[[waiver]]\nfile = "{waived}"\nuncovered = true\nreason = "scripts"\n',
    })
    stage_files(root, {"bin/guard.py": "x = 1\n"})
    return run_gate(root, "--staged", "--no-adversary")


def test_an_uncovered_waiver_with_a_glob_exempts_a_matching_file(tmp_path):
    run = _gate_untested_file(tmp_path, "bin/*.py")
    assert run.returncode == 0, run.stderr


@pytest.mark.parametrize("waived", ["tools/*.py", "bin/*.sh"])
def test_an_uncovered_waiver_with_a_glob_leaves_other_files_blocked(tmp_path, waived):
    run = _gate_untested_file(tmp_path, waived)
    assert run.returncode == 1, run.stderr


def test_an_uncovered_waiver_with_an_exact_path_still_works(tmp_path):
    run = _gate_untested_file(tmp_path, "bin/guard.py")
    assert run.returncode == 0, run.stderr
