from arm_driver import drive_arm


def _reason(tmp_path, arm_body: str, **overrides: str) -> str:
    work = tmp_path / "work"
    work.mkdir()
    run = drive_arm(tmp_path, arm_body, work, **overrides)
    assert run.returncode == 0, run.stderr
    return (work / "arm.log").read_text().partition("NOT_RUN reason=")[2]


def test_an_arm_that_exits_before_its_window_start_is_reported_with_its_status(tmp_path):
    reason = _reason(tmp_path, "exit 37\n")
    assert "exited" in reason
    assert "37" in reason


def test_an_arm_that_never_starts_its_window_keeps_the_timeout_text(tmp_path):
    assert "no window_start from arm fake within 1s" in _reason(tmp_path, "sleep 30\n", WINDOW_WAIT_S="1")
