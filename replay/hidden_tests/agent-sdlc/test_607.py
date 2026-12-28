from gate_repo import commit_files, run_gate


def _check_config(tmp_path, test_command: str):
    root = tmp_path / "work"
    commit_files(root, {".mutation-gate.toml": f"test_command = '{test_command}'\n"})
    return run_gate(root, "check-config")


def test_the_rendered_test_command_is_printed(tmp_path):
    run = _check_config(tmp_path, "pytest -q {tests} -k ${{VAR}}")
    assert run.returncode == 0, run.stderr
    assert "-k ${VAR}" in run.stdout + run.stderr


def test_a_single_brace_variable_fails_and_is_named(tmp_path):
    run = _check_config(tmp_path, "pytest ${HOME_DIR} {tests}")
    assert run.returncode != 0
    assert "HOME_DIR" in run.stdout + run.stderr
