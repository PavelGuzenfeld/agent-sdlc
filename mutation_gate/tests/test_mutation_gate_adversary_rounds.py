import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from mutation_gate import adversary, cli, coverage_map, runner, token
from mutation_gate.repo import discover

PACK = Path(__file__).resolve().parent.parent.parent
TICKET_BRANCH = "42-age-limit"
ROUNDS_USED = "mutation-gate: this branch has used its 2 adversary rounds — review skipped"
REVIEW_BANNER = "── adversary (isolated"
STALE_REPORT = "mutation-gate: saved adversary report is from an earlier change"
CONFIG = f'''test_command = "PYTHONPATH=. {sys.executable} -B {{tests}}"
coverage_command = "true {{file}} {{tests}}"
'''


def _executable(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(0o755)


class Consumer:
    def __init__(self, tmp_path: Path):
        self.root = tmp_path / "consumer"
        self.home = tmp_path / "home"
        self.bin = tmp_path / "bin"
        self.reviews = tmp_path / "reviews"
        for directory in (self.root, self.home, self.bin, self.root / "tests"):
            directory.mkdir()
        self.reviews.write_text("")
        self.answer_review_with("echo 'no gaps found'")
        ticket = json.dumps({"title": "Age limit", "body": "Adults only.", "labels": []})
        _executable(self.bin / "gh", f"#!/bin/sh\necho '{ticket}'\n")
        self.git("init", "-q", "-b", "main")
        (self.root / ".mutation-gate.toml").write_text(CONFIG)
        self.stage_age_limit(1)
        self.commit()

    def answer_review_with(self, command: str) -> None:
        _executable(self.bin / "claude", f"#!/bin/sh\necho review >> '{self.reviews}'\n{command}\n")

    def git(self, *args: str, **env: str) -> None:
        subprocess.run(["git", "-c", "user.email=s", "-c", "user.name=s", *args],
                       cwd=self.root, env={**os.environ, **env}, check=True, capture_output=True)

    def commit(self) -> None:
        self.git("commit", "-q", "-m", "change")

    def create_branch(self, name: str, created_at: int = 1_700_000_000) -> None:
        self.git("checkout", "-q", "-b", name, GIT_COMMITTER_DATE=f"{created_at} +0000")

    def stage_age_limit(self, limit: int) -> None:
        (self.root / "sample.py").write_text(f"def is_adult(age):\n    return age >= {limit}\n")
        (self.root / "tests" / "test_sample.py").write_text(
            f"import sample\n\nassert sample.is_adult({limit})\nassert not sample.is_adult({limit - 1})\n")
        self.git("add", "-A")

    def count_reviews(self) -> int:
        return len(self.reviews.read_text().splitlines())

    @property
    def path(self) -> str:
        return f"{self.bin}{os.pathsep}{os.environ['PATH']}"

    def run_commit_hook(self) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(PACK / "bin" / "mutation-gate"), "--staged"],
                              cwd=self.root, env={**os.environ, "HOME": str(self.home), "PATH": self.path},
                              stdin=subprocess.DEVNULL, capture_output=True, text=True)


@pytest.fixture
def consumer(tmp_path):
    return Consumer(tmp_path)


def test_third_gated_commit_on_a_ticket_branch_runs_the_adversary_again(consumer):
    consumer.create_branch(TICKET_BRANCH)
    passes = []
    for limit in (18, 21, 25, 30):
        consumer.stage_age_limit(limit)
        passes.append(consumer.run_commit_hook())
        consumer.commit()
        print(passes[-1].stderr)

    assert [p.returncode for p in passes] == [0, 0, 0, 0]
    assert all("  [2/2] sample.py:2:" in p.stderr for p in passes)
    assert [REVIEW_BANNER in p.stderr for p in passes] == [True, True, False, False]
    for skipped in passes[2:]:
        lines = skipped.stderr.splitlines()
        assert lines[lines.index("mutation-gate: pass") + 1] == ROUNDS_USED
        assert STALE_REPORT in lines[lines.index(ROUNDS_USED) + 1]
        assert "no covering tests" not in skipped.stderr
    assert consumer.count_reviews() == 2


@pytest.fixture
def gate(consumer, monkeypatch, capsys):
    for module in (cli, coverage_map, runner, token):
        monkeypatch.setattr(module, "CACHE_ROOT", consumer.home / "cache")
    monkeypatch.setenv("PATH", consumer.path)
    monkeypatch.chdir(consumer.root)

    def run(*flags: str) -> str:
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"cwd": str(consumer.root)})))
        assert cli.main(list(flags) or ["--staged"]) == 0
        return capsys.readouterr().err

    return run


@pytest.fixture
def ticket_branch(consumer):
    consumer.create_branch(TICKET_BRANCH)
    consumer.stage_age_limit(18)


def _rounds_directory(consumer) -> Path:
    return consumer.home / "cache" / discover(consumer.root).key / "rounds"


def test_stop_hook_and_commit_hook_each_get_their_own_two_rounds(consumer, gate, ticket_branch):
    reports = []
    for _ in range(2):
        consumer.git("reset", "-q")
        reports.append(gate("--worktree"))
        consumer.git("add", "-A")
        reports.append(gate("--staged"))

    assert [ROUNDS_USED in r for r in reports] == [False, False, True, True]
    assert consumer.count_reviews() == 2


def test_skipped_round_overwrites_the_last_saved_report(consumer, gate, ticket_branch):
    gate()
    gate()
    report = _rounds_directory(consumer).parent / "reports" / "adversary.md"
    saved = report.read_text()
    skipped = gate()

    assert "no gaps found" in saved
    assert report.read_text() == saved
    assert STALE_REPORT not in skipped


@pytest.mark.parametrize("break_review", [
    lambda c: _executable(c.bin / "gh", "#!/bin/sh\nexit 1\n"),
    lambda c: (c.bin / "claude").unlink(),
    lambda c: c.answer_review_with("echo 'out of credit' >&2; exit 1"),
], ids=["ticket unreadable", "claude missing", "claude failed"])
def test_review_that_never_ran_uses_up_a_round(consumer, gate, ticket_branch, break_review):
    working = {name: (consumer.bin / name).read_text() for name in ("gh", "claude")}
    break_review(consumer)
    for _ in range(3):
        assert ROUNDS_USED not in gate()
    for name, text in working.items():
        _executable(consumer.bin / name, text)
    consumer.reviews.write_text("")

    assert [ROUNDS_USED in gate() for _ in range(3)] == [False, False, True]
    assert consumer.count_reviews() == 2


def test_review_quoting_a_failure_message_is_not_counted_as_a_round(consumer, gate, ticket_branch):
    repo = discover(consumer.root)
    findings = "intent: issue #42\n\nNo test asserts these:\n\nadversary failed to run: x\nadversary skipped: y"
    limits = []
    for _ in range(3):
        limits.append(adversary.is_round_limit_reached(repo))
        adversary.record_round(repo, findings)

    assert limits == [False, False, True]


@pytest.mark.parametrize("leave_ticket_branch", [
    lambda c: None,
    lambda c: c.create_branch("fix/utf-8-decode"),
    lambda c: c.git("checkout", "-q", "--detach"),
], ids=["main", "branch without a ticket", "detached HEAD"])
def test_adversary_stays_off_outside_ticket_branches(consumer, gate, leave_ticket_branch):
    leave_ticket_branch(consumer)
    consumer.stage_age_limit(18)
    reports = [gate("--staged", "--user-prompt", "Adults only.") for _ in range(3)]

    assert [ROUNDS_USED in r for r in reports] == [False, False, False]
    assert consumer.count_reviews() == 3


def test_reused_branch_name_inherits_the_deleted_branchs_rounds(consumer, gate, ticket_branch):
    gate()
    gate()
    consumer.git("checkout", "-q", "main")
    consumer.git("branch", "-D", TICKET_BRANCH)
    consumer.create_branch(TICKET_BRANCH, created_at=1_700_000_001)

    assert [ROUNDS_USED in gate() for _ in range(3)] == [False, False, True]
    assert consumer.count_reviews() == 4


def test_ticket_branches_draw_on_one_shared_count(consumer, gate, ticket_branch):
    gate()
    gate()
    consumer.create_branch("43-age-ceiling")
    second_branch = [ROUNDS_USED in gate() for _ in range(3)]
    consumer.git("checkout", "-q", TICKET_BRANCH)

    assert second_branch == [False, False, True]
    assert ROUNDS_USED in gate()
    assert consumer.count_reviews() == 4


def test_pass_without_an_adversary_uses_up_a_round(consumer, gate, ticket_branch):
    for _ in range(2):
        gate("--staged", "--no-adversary")

    assert [ROUNDS_USED in gate() for _ in range(3)] == [False, False, True]


@pytest.mark.parametrize("content", [b"", b"two", b"\xff"])
def test_unreadable_round_count_stops_the_review(consumer, gate, ticket_branch, content):
    gate()
    gate()
    (count,) = _rounds_directory(consumer).iterdir()
    count.write_bytes(content)

    assert REVIEW_BANNER in gate()
    assert consumer.count_reviews() == 3


def test_unwritable_round_count_blocks_the_commit(consumer, gate, ticket_branch):
    directory = _rounds_directory(consumer)
    directory.parent.mkdir(parents=True)
    directory.write_text("")

    assert [REVIEW_BANNER in gate() for _ in range(3)] == [True, True, True]


def test_ticket_branch_without_a_reflog_stops_being_reviewed(consumer, gate):
    consumer.git("config", "core.logAllRefUpdates", "false")
    consumer.create_branch(TICKET_BRANCH)
    consumer.stage_age_limit(18)

    assert [REVIEW_BANNER in gate() for _ in range(3)] == [True, True, True]
