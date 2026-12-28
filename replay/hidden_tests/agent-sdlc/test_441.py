import pytest
from gate_repo import commit_files, run_gate, stage_files


@pytest.mark.parametrize("config", ["", "[languages.cpp]\n"], ids=["no-config", "cpp-section"])
def test_a_cpp_file_blocked_for_no_covering_tests_is_told_about_test_globs(tmp_path, config):
    root = tmp_path / "work"
    commit_files(root, {".mutation-gate.toml": config})
    stage_files(root, {"src/add.cpp": "int add(int a, int b) { return a + b; }\n"})
    run = run_gate(root, "--staged", "--no-adversary")
    assert run.returncode == 1, run.stderr
    assert "no covering tests" in run.stderr
    assert "test_globs" in run.stderr
