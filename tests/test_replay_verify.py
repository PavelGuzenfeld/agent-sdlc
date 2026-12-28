"""Intent: #649 — one command shows, for each listed ticket, its hidden tests failing on the
starting commit for want of the behaviour and passing on the merged fix."""

import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

REPLAY = Path(__file__).resolve().parents[1] / "replay"
sys.path.insert(0, str(REPLAY))

import replay as harness  # noqa: E402

DOCKER_SHIM = """#!/bin/sh
echo "$*" >> "$DOCKER_LOG"
[ "$1" = image ] && exit "${IMAGE_MISSING:-0}"
[ "$1" = run ] || exit 0
while [ "$1" != python3 ]; do shift; done
exec "$@"
"""
GREETS = (
    "import subprocess, sys\n"
    "def run(): return subprocess.run([sys.executable, 'greet.py'], capture_output=True, text=True)\n"
    "def test_greets_by_name(): assert 'hello' in run().stdout\n"
)
EXITS_CLEAN = "def test_exits_clean(): assert run().returncode == 0\n"
EXITS_CLEAN_STAYS_GREEN = '["test_exits_clean"]'


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t", *args],
        cwd=root, check=True, capture_output=True, text=True,
    ).stdout.strip()


def _commit(root: Path, source: str) -> str:
    (root / "greet.py").write_text(source)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "change")
    return _git(root, "rev-parse", "HEAD")


@pytest.fixture
def replay(tmp_path):
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    _git(upstream, "init", "-q")
    start = _commit(upstream, "print('bye')\n")
    fix = _commit(upstream, "print('hello')\n")
    here = tmp_path / "replay"
    (here / "hidden_tests" / "toy").mkdir(parents=True)
    for name in ("verify.sh", "replay.py", "Dockerfile"):
        shutil.copy(REPLAY / name, here / name)
    shims = tmp_path / "shims"
    shims.mkdir()
    (shims / "docker").write_text(DOCKER_SHIM)
    (shims / "docker").chmod(0o755)

    def ticket(test_source: str, stays_green: str = "[]", number: int = 1, commits=(start, fix)) -> str:
        (here / "hidden_tests" / "toy" / f"test_{number}.py").write_text(test_source)
        return (
            f'[[ticket]]\nid = "toy-{number}"\nrepo = "toy"\nstart = "{commits[0]}"\nfix = "{commits[1]}"\n'
            f'hidden_tests = ["test_{number}.py"]\nstays_green = {stays_green}\n'
        )

    def verify(*tickets: str, args=(), test_command='["python3", "-m", "pytest", "hidden_tests"]', **env: str):
        repos = f'[repos.toy]\nurl = "{upstream}"\nimage = "toy-image"\ntest_command = {test_command}\n'
        (here / "tickets.toml").write_text(repos + "".join(tickets))
        return subprocess.run(
            ["sh", str(here / "verify.sh"), *args], capture_output=True, text=True,
            env={**os.environ, "PATH": f"{shims}:{os.environ['PATH']}", "DOCKER_LOG": str(tmp_path / "docker.log"),
                 "REPLAY_CACHE": str(tmp_path / "cache"), **env},
        )

    verify.ticket, verify.commits, verify.upstream = ticket, (start, fix), upstream
    verify.docker_calls = lambda: (tmp_path / "docker.log").read_text().splitlines()
    return verify


def test_a_ticket_whose_hidden_test_fails_before_and_passes_after_the_fix_is_verified(replay):
    run = replay(replay.ticket(GREETS + EXITS_CLEAN, EXITS_CLEAN_STAYS_GREEN))
    assert run.returncode == 0, run.stdout + run.stderr
    assert "toy-1: OK (start: 1 failed, 1 passed; fix: 2 passed)\n" in run.stdout
    assert "  red at start: test_greets_by_name: AssertionError: assert 'hello' in 'bye\\n'" in run.stdout
    assert "red at start: test_exits_clean" not in run.stdout
    assert "1 of 1 tickets verified" in run.stdout


@pytest.mark.parametrize("source, stays_green, problem", [
    (GREETS + EXITS_CLEAN, "[]", "start: test_exits_clean should have failed but passed"),
    (GREETS, '["test_greets_by_name"]', "start: test_greets_by_name should have passed but failed: AssertionError"),
    (GREETS, '["test_long_gone"]', "stays_green names no test: test_long_gone"),
    (GREETS + EXITS_CLEAN.replace("== 0", "== 9"), "[]", "fix: test_exits_clean should have passed but failed: "),
    ("import absent\n", "[]", "should have failed but error: "),
    (GREETS + "def test_uses_a_new_helper(): import greeter\n", "[]", "test_uses_a_new_helper did not fail on an assertion: ModuleNotFoundError"),
    (GREETS + "import pytest\ndef test_skips(): pytest.skip('no board')\n", "[]", "fix: test_skips should have passed but skipped: no board"),
    ("import subprocess\n" + EXITS_CLEAN.replace("run().returncode", "0"), EXITS_CLEAN_STAYS_GREEN, "no hidden test fails on the start commit"),
    (GREETS + "if 'hello' in run().stdout:\n    def test_only_after(): pass\n", "[]", "the two commits ran different tests: ['test_only_after']"),
])
def test_a_ticket_that_proves_nothing_is_a_problem_with_its_reason(replay, source, stays_green, problem):
    run = replay(replay.ticket(source, stays_green))
    assert run.returncode == 1
    assert "toy-1: PROBLEM (start: " in run.stdout
    assert problem in run.stdout
    assert "0 of 1 tickets verified" in run.stdout


def test_a_raises_check_that_saw_no_exception_counts_as_a_failed_assertion(replay):
    source = (
        "import pytest\nfrom pathlib import Path\n"
        "def test_refuses():\n    with pytest.raises(OSError):\n"
        "        if 'hello' in Path('greet.py').read_text(): raise OSError\n"
    )
    run = replay(replay.ticket(source))
    assert run.returncode == 0, run.stdout
    assert "red at start: test_refuses: Failed: DID NOT RAISE" in run.stdout


def test_every_parameter_of_a_stays_green_test_is_covered_by_its_name(replay):
    source = GREETS + "import pytest\n" "@pytest.mark.parametrize('n', [1, 2])\ndef test_counts(n): assert n\n"
    run = replay(replay.ticket(source, '["test_counts"]'))
    assert run.returncode == 0, run.stdout
    assert "toy-1: OK (start: 1 failed, 2 passed; fix: 3 passed)" in run.stdout


def test_one_bad_ticket_fails_the_run_and_every_other_ticket_is_still_checked(replay):
    tickets = [replay.ticket(GREETS, number=n) for n in (1, 2, 4, 5, 6)]
    run = replay(*tickets, replay.ticket("import absent\n", number=3))
    assert run.returncode == 1
    assert run.stdout.count(": OK (") == 5
    assert "toy-3: PROBLEM" in run.stdout
    assert "5 of 6 tickets verified" in run.stdout


def test_a_run_that_writes_no_report_says_what_the_test_command_printed(replay):
    run = replay(replay.ticket(GREETS), test_command='["python3", "-c", "print(\'no pytest here\')"]')
    assert run.returncode == 1
    assert "pytest wrote no report" in run.stdout
    assert "no pytest here" in run.stdout


def test_only_the_named_tickets_are_checked(replay):
    tickets = [replay.ticket(GREETS, number=n) for n in (1, 2, 3)]
    run = replay(*tickets, args=("toy-1", "toy-3"))
    assert re.findall(r"^(toy-\d): OK", run.stdout, re.M) in (["toy-1", "toy-3"], ["toy-3", "toy-1"])
    assert "2 of 2 tickets verified" in run.stdout


def test_unknown_ticket_names_are_refused(replay):
    run = replay(replay.ticket(GREETS), args=("toy-9", "toy-1", "toy-8"))
    assert run.returncode == 2
    assert "replay: no such ticket: toy-8, toy-9" in run.stderr
    assert "verified" not in run.stdout


def test_a_missing_repo_image_stops_the_run_and_is_named(replay):
    run = replay(replay.ticket(GREETS), IMAGE_MISSING="1")
    assert run.returncode == 2
    assert "image toy-image is missing" in run.stderr
    assert "verified" not in run.stdout


def test_a_commit_that_reached_the_repo_after_the_first_run_is_fetched(replay):
    assert replay(replay.ticket(GREETS)).returncode == 0
    later = (_commit(replay.upstream, "print('bye again')\n"), _commit(replay.upstream, "print('hello again')\n"))
    run = replay(replay.ticket(GREETS, commits=later))
    assert run.returncode == 0, run.stdout


def test_the_tests_run_as_the_caller_with_no_network(replay):
    replay(replay.ticket(GREETS))
    checks = [call for call in replay.docker_calls() if " check toy-1 " in call]
    assert len(checks) == 1
    assert f"--user {os.getuid()}:{os.getgid()} --network none " in checks[0]
    assert " toy-image python3 " in checks[0]


def test_the_list_holds_6_pilot_and_20_main_tickets_with_every_recorded_field():
    listing = tomllib.loads((REPLAY / "tickets.toml").read_text())
    tickets = listing["ticket"]
    assert [sum(t["set"] == name for t in tickets) for name in ("pilot", "main")] == [6, 20]
    assert len({t["id"] for t in tickets}) == len({(t["repo"], t["issue"]) for t in tickets}) == 26
    assert {t["model"] for t in tickets} == {"sonnet", "opus"}
    for ticket in tickets:
        assert re.fullmatch("[0-9a-f]{40}", ticket["start"]) and re.fullmatch("[0-9a-f]{40}", ticket["fix"])
        assert ticket["start"] != ticket["fix"]
        assert ticket["pr"] and ticket["languages"] and ticket["tests_origin"] and ticket["text_edits"]
        assert ticket["text"].strip() and ticket["repo"] in listing["repos"]
        assert f"test_{ticket['issue']}.py" in ticket["hidden_tests"]
        assert all((REPLAY / "hidden_tests" / ticket["repo"] / name).is_file() for name in ticket["hidden_tests"])


def test_no_ticket_text_links_to_the_fix():
    for ticket in tomllib.loads((REPLAY / "tickets.toml").read_text())["ticket"]:
        assert not re.search(r"https?://|/pull/|#\d+|\bPR #", ticket["text"]), ticket["id"]
        assert ticket["fix"][:7] not in ticket["text"]


def test_a_report_gives_each_test_its_status_and_a_one_line_message_of_at_most_200_characters(tmp_path):
    report = tmp_path / "report.xml"
    report.write_text(
        '<testsuites><testsuite><testcase name="ok"><system-out>noise</system-out></testcase>'
        f'<testcase name="red"><failure message="assert&#10;  {"x" * 300}"/></testcase>'
        '<testcase name="broken"><error message="no fixture"/></testcase>'
        '<testcase name="skips"><skipped/></testcase></testsuite></testsuites>'
    )
    assert harness.read_results(report) == {
        "ok": harness.TestResult("passed", ""),
        "red": harness.TestResult("failed", "assert " + "x" * 193),
        "broken": harness.TestResult("error", "no fixture"),
        "skips": harness.TestResult("skipped", ""),
    }


def test_each_of_the_71_screened_tickets_is_either_kept_or_dropped_with_a_reason():
    listing = tomllib.loads((REPLAY / "tickets.toml").read_text())
    dropped = [(entry["repo"], issue) for entry in listing["dropped"] for issue in entry["issues"]]
    kept = [(ticket["repo"], ticket["issue"]) for ticket in listing["ticket"]]
    assert len(kept + dropped) == len(set(kept + dropped)) == 71
    assert all(entry["group"] and entry["reason"] for entry in listing["dropped"])
