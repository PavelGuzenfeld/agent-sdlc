"""Intent: #652 — one command adds changed lines, mutants killed and confirmed serious defects to a run's row.
A defect counts only when its test fails on the diff and passes on the merged fix, and the reviewer never learns the arm."""

import json
import re
import shutil
import sys
from pathlib import Path
from unittest import mock

import pytest

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS.parent / "replay"), str(TESTS)]

import arm  # noqa: E402
import quality  # noqa: E402
import replay as harness  # noqa: E402
from mutation_gate import runner  # noqa: E402
from mutation_gate.repo import GateError  # noqa: E402
from test_replay_arm import (  # noqa: E402, F401
    DONE, FIX, SECRET, _answered, _assert_credential_left_no_trace, _commit, _git, _headers, run_ticket, toy,
)

IS_LONG = "print('hello')\n\n\ndef is_long(name):\n    return len(name) > 3\n"
OWN_TEST = "from greet import is_long\n\n\ndef test_four_letters_are_long():\n    assert is_long('four')\n"
BOUNDARY_TEST = OWN_TEST + "    assert not is_long('one')\n"
OLD_TEST = "import greet\n\n\ndef test_the_limit_is_three():\n    assert getattr(greet, 'limit', 3) == 3\n"
PRINTS_HELLO = (
    "import subprocess, sys\n"
    "def test_greets(): assert 'hello' in subprocess.run([sys.executable, 'greet.py'], capture_output=True, text=True).stdout\n"
)
ROW = "toy-1 lean: solved (1 passed)\n  total: 5 tokens, $0.000001\n"
NONE_FOUND = "  serious defects: 0 confirmed, 0 unconfirmed\n"


def _finding(name, kind="wrong behaviour", summary="It says something else."):
    return {"file": name, "kind": kind, "summary": summary}


def _write_review(findings, **files):
    lines = ["mkdir -p ~/review"]
    for name, text in {"findings.json": json.dumps(findings), **{f"{name}.py": text for name, text in files.items()}}.items():
        lines.append(f"cat > ~/review/{name} <<'END'\n{text}\nEND")
    return {"tool": "Bash", "input": {"command": "\n".join(lines)}}


@pytest.fixture
def finished_run(toy):
    """The folder of a finished run, in a toy repo that has a gate config and a test of its own."""
    shutil.copytree(TESTS.parent / "mutation_gate", toy.pack / "mutation_gate", ignore=shutil.ignore_patterns("tests", "__pycache__"))
    _commit(toy.pack, "")
    (toy.upstream / ".mutation-gate.toml").write_text("exclude_paths = ['made/']\n")
    (toy.upstream / "tests").mkdir()
    (toy.upstream / "tests" / "test_old.py").write_text(OLD_TEST)
    start, fix = _commit(toy.upstream, "print('bye')\n"), _commit(toy.upstream, "print('hello')\n")
    listing, pins = toy.here / "tickets.toml", toy.here / "pins.toml"
    listing.write_text(listing.read_text().replace(toy.start, start).replace(toy.fix, fix))
    pins.write_text(re.sub('commit = "[0-9a-f]+"', f'commit = "{_git(toy.pack, "rev-parse", "HEAD")}"', pins.read_text()))
    folder = toy.root / "finished" / "toy-1-lean-1"
    folder.mkdir(parents=True)

    def write(files):
        _git(toy.upstream, "checkout", "-qf", start)
        for name, content in files.items():
            (toy.upstream / name).parent.mkdir(parents=True, exist_ok=True)
            (toy.upstream / name).write_bytes(content if isinstance(content, bytes) else content.encode())
        _git(toy.upstream, "add", "-A")
        _git(toy.upstream, "diff", "--cached", "--binary", f"--output={folder / 'agent.patch'}", start)
        _git(toy.upstream, "reset", "-q", "--hard")
        return folder

    write.toy, write.start, write.folder = toy, start, folder
    return write


@pytest.fixture
def review(finished_run, run_ticket):
    def run(*turns, files, **options):
        reviewed = finished_run(files)
        return run_ticket(*turns, arm="review", reviewed=str(reviewed), HOME=str(finished_run.toy.root), **options)

    run.folder, run.ticket = finished_run.folder, run_ticket
    run.find_own_folder = lambda: next(run_ticket.cache.glob("runs/toy-1-review-*"))
    return run


@pytest.fixture
def score(finished_run, monkeypatch, capsys):
    """Runs one step of quality.py in this process, on a run folder written by hand."""
    toy = finished_run.toy
    for module in (arm, harness, quality):
        monkeypatch.setattr(module, "HERE", toy.here)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(runner, "CACHE_ROOT", toy.root / "gate-cache")
    (finished_run.folder / "pack").mkdir()
    (finished_run.folder / "pack" / "tree").symlink_to(toy.pack)
    (finished_run.folder / "proxy").mkdir()

    def call(step, *args, status=0):
        assert quality.main([step, "toy-1", str(toy.upstream), str(finished_run.folder), *args]) == status
        return capsys.readouterr().out

    def measure(files):
        finished_run(files)
        return call("measure")

    def rate(findings=(), usage=(), is_error=False, status=0, files=None, **tests):
        folder = finished_run(files or {"greet.py": "print('hullo')\n"})
        (folder / "diff").write_text("a diff")
        (folder / "review").mkdir()
        (folder / "review" / "findings.json").write_text(findings if isinstance(findings, str) else json.dumps(findings))
        for name, text in tests.items():
            (folder / "review" / f"{name}.py").write_text(text)
        (folder / "proxy" / "usage.jsonl").write_text("".join(json.dumps(entry) + "\n" for entry in usage))
        (folder / "turn-1.jsonl").write_text(json.dumps({"type": "result", "is_error": is_error, "result": "ok"}) + "\n")
        return call("rate", "sha256:cafe", status=status)

    return measure, rate


@pytest.fixture
def measure(score):
    return score[0]


@pytest.fixture
def rate(score):
    return score[1]


def test_a_run_gets_its_three_scores_and_only_a_defect_the_merged_fix_does_not_have_is_confirmed(review):
    (review.folder / "result.txt").write_text(ROW)
    findings = [_finding("test_hello.py"), _finding("test_shouts.py", "regression", "It does not shout.")]
    run = review(
        _write_review(findings, test_hello=PRINTS_HELLO, test_shouts=PRINTS_HELLO.replace("'hello'", "'HELLO'")), DONE,
        files={"greet.py": IS_LONG.replace("hello", "hullo"), "tests/test_greet.py": OWN_TEST, "docs/guide.md": "Run it.\nTwice.\n"},
    )
    assert run.returncode == 0, run.stdout + run.stderr
    scores = run.stdout.partition(ROW)[2]
    assert scores.startswith(
        "  changed lines: code 6, tests 5, docs 2\n"
        "  mutants: 1 of 2 killed (50%), 1 by the test files the run changed\n"
        "    survived: greet.py:5: len(name) > 3 => len(name) >= 3\n"
        "  serious defects: 1 confirmed, 1 unconfirmed\n"
        "    confirmed: wrong behaviour: It says something else. (test_hello.py)\n"
        "    unconfirmed: regression: It does not shout. (test_shouts.py: on the merged fix test_greets failed: "
    ), run.stdout
    assert "  review, not in the price above: total: 2720 tokens, $0.006680 " in scores
    assert re.search(r"  review pins: claude-opus-5-6, effort medium, Claude Code 2\.1\.358, image sha256:cafe, "
                     r"prompt [0-9a-f]{12}, mutants by agent-sdlc [0-9a-f]{12}\n", scores)
    assert {path.name for path in review.folder.iterdir()} == {"agent.patch", "result.txt"}
    assert (review.folder / "result.txt").read_text() == ROW


def test_the_reviewer_sees_the_ticket_and_the_change_but_no_file_that_only_some_arms_have(review):
    files = {
        "greet.py": "print('hello')\n", "new.py": "x = 'new'\n", ".mutation-gate-waivers.toml": "reason = 'waived'\n",
        ".mutation-gate.toml": "exclude_paths = ['none/']\n", "AGENTS.md": "a new rule\n", ".claude/rules/voice.md": "a new rule\n",
        "docs/rules/voice.md": "kept\n",
    }
    run = review(_write_review([]), DONE, files=files)
    assert NONE_FOUND in run.stdout, run.stdout + run.stderr
    told = run.seen[0]["body"]["messages"][0]["content"]
    assert "Greet with hello\n\nAcceptance: hello is printed." in told
    assert re.findall(r"^\+\+\+ b/(.*)", told, re.MULTILINE) == ["docs/rules/voice.md", "greet.py", "new.py"]
    assert not re.search("lean|waive|a new rule", json.dumps(run.seen))
    clone = review.find_own_folder() / "clone"
    assert (clone / "greet.py").read_text() + (clone / "new.py").read_text() == "print('hello')\nx = 'new'\n"
    assert not (clone / "AGENTS.md").exists() and not (clone / ".mutation-gate-waivers.toml").exists()
    assert (clone / ".mutation-gate.toml").read_text() == "exclude_paths = ['made/']\n"


def test_a_true_defect_reported_against_the_merged_fix_itself_is_not_confirmed(review):
    run = review(_write_review([_finding("test_hello.py")], test_hello=PRINTS_HELLO), DONE, files={"greet.py": "print('hello')\n"})
    assert "  serious defects: 0 confirmed, 1 unconfirmed\n" in run.stdout
    assert "(test_hello.py: on the diff test_greets passed: )\n" in run.stdout


@pytest.mark.parametrize("name", ["current", "current-without-adversary", "lean", "plain"])
def test_neither_the_arm_nor_a_commit_message_reaches_the_reviewers_container(finished_run, run_ticket, name):
    reviewed = finished_run({"greet.py": "print('hello')\n"}).rename(finished_run.toy.root / f"toy-1-{name}-1")
    (reviewed / "result.txt").write_text(f"toy-1 {name}: solved (1 passed)\n")
    patch = reviewed / "agent.patch"
    patch.write_text(f"From: agent\nSubject: [PATCH] Written by the {name} arm\n---\n{patch.read_text()}")
    run = run_ticket(_write_review([]), DONE, arm="review", reviewed=str(reviewed), HOME=str(finished_run.toy.root))
    assert NONE_FOUND in run.stdout, run.stdout + run.stderr
    given = [call for call in run_ticket.docker_calls() if "-agent" in call]
    assert given
    assert f"-{name}-" not in "".join(given)
    assert not [text for text in (json.dumps(run.seen), json.dumps(run_ticket.claude_calls())) if f"{name} arm" in text or f"-{name}-" in text]


def test_the_folder_a_real_run_leaves_can_be_reviewed_and_the_whole_row_is_saved(toy, finished_run, run_ticket):
    row = run_ticket(FIX, DONE, HOME=str(toy.root)).stdout
    finished = next(run_ticket.cache.glob("runs/toy-1-plain-*"))
    (toy.root / "claude.jsonl").unlink()
    run = run_ticket(_write_review([]), DONE, arm="review", reviewed=str(finished), HOME=str(toy.root))
    saved = next(run_ticket.cache.glob("runs/toy-1-review-*/result.txt")).read_text()
    assert saved.startswith((finished / "result.txt").read_text())
    assert "toy-1 plain: solved" in row and saved in run.stdout
    assert "  changed lines: code 2, tests 0, docs 0\n  mutants: no mutants\n" + NONE_FOUND in saved


def test_the_reviewer_runs_on_its_own_model_without_rules_and_is_counted_as_the_reviewer(review):
    run = review(_write_review([]), DONE, files={"greet.py": "print('hello')\n"})
    assert run.stdout.count("toy-1 toy-1-lean-1:\n") == 1
    assert {request["body"]["model"] for request in run.seen} == {"claude-opus-5-6"}
    call, = review.ticket.claude_calls()
    assert call["env"]["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] == "1"
    assert "--plugin-dir" not in call["args"]
    usage = arm.read_log(review.find_own_folder() / "proxy" / "usage.jsonl")
    assert [entry["caller"] for entry in usage] == ["reviewer", "reviewer"]


def test_a_login_the_reviewer_wrote_into_a_finding_is_removed_from_every_file_kept(review):
    run = review(_write_review([_finding("", summary=SECRET)], test_x=f"# {SECRET}"), DONE, files={"greet.py": "print('hello')\n"})
    assert "unconfirmed: wrong behaviour: [credential withheld] (no file: no test)" in run.stdout
    _assert_credential_left_no_trace(review.ticket, run)


def test_a_run_that_changed_nothing_is_scored_without_a_call_to_the_reviewer(review):
    run = review(DONE, files={})
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.partition("toy-1 toy-1-lean-1:\n")[2].startswith(
        "  changed lines: code 0, tests 0, docs 0\n  mutants: no mutants\n"
        "  serious defects: 0 confirmed, 0 unconfirmed (the run changed nothing to review)\n"
    )
    assert run.seen == []


def test_a_reviewer_that_leaves_no_findings_file_is_not_read_as_finding_nothing(review):
    run = review(DONE, files={"greet.py": "print('hello')\n"})
    assert run.returncode == 1
    assert "  serious defects: not reviewed (the reviewer left no readable findings: FileNotFoundError)\n" in run.stdout
    assert "  review, not in the price above: total: 1360 tokens" in run.stdout


@pytest.mark.parametrize("arguments, message", [
    ({"arm": "review"}, "usage: "), ({"arm": "plain", "reviewed": "x"}, "usage: "),
    ({"arm": "review", "reviewed": "/nowhere"}, "run: no agent.patch in /nowhere"),
])
def test_a_review_without_a_run_to_review_is_refused(run_ticket, arguments, message):
    run = run_ticket(DONE, **arguments)
    assert (run.returncode, run.seen) == (2, [])
    assert message in run.stderr


def test_the_hidden_tests_run_in_the_tickets_own_image(run_ticket):
    run_ticket(FIX, DONE)
    scoring, = [call for call in run_ticket.docker_calls() if " score toy-1 " in call]
    assert " toy-image python3 " in scoring


def test_a_mutant_the_run_waived_still_counts_as_survived(measure):
    waiver = "[[waiver]]\nfile = 'greet.py'\nline = 5\nold = 'len(name) > 3'\nnew = 'len(name) >= 3'\nreason = 'no'\n"
    out = measure({"greet.py": IS_LONG, "tests/test_greet.py": OWN_TEST, ".mutation-gate-waivers.toml": waiver})
    assert "  mutants: 1 of 2 killed (50%), " in out
    assert "  changed lines: code 6, tests 5, docs 0\n" in out


def test_a_run_cannot_take_its_code_out_of_the_measurement_with_its_own_gate_config(measure):
    out = measure({"greet.py": IS_LONG, "tests/test_greet.py": BOUNDARY_TEST, ".mutation-gate.toml": "exclude_paths = ['greet.py']\n"})
    assert out == (
        "  changed lines: code 6, tests 6, docs 0\n  mutants: 2 of 2 killed (100%), 2 by the test files the run changed\n"
    )


def test_an_own_test_that_never_imports_the_changed_file_still_kills_its_mutants(measure):
    greet = "import sys\nif len(sys.argv) == 1:\n    print('hello')\n"
    out = measure({"greet.py": greet, "tests/test_greet.py": PRINTS_HELLO})
    assert "  mutants: 2 of 2 killed (100%), 2 by the test files the run changed\n" in out


def test_a_mutant_only_the_repos_older_tests_kill_is_told_apart(measure):
    out = measure({"greet.py": "limit = 3\nother = 5\n"})
    assert "  mutants: 1 of 2 killed (50%), 0 by the test files the run changed\n    survived: greet.py:2: 5 => 6\n" in out


def test_code_without_any_test_leaves_every_mutant_alive(measure):
    out = measure({"lonely.py": "limit = 3\n"})
    assert "  mutants: 0 of 1 killed (0%), 0 by the test files the run changed\n" in out


def test_a_helper_beside_the_tests_is_not_run_as_a_test(measure):
    out = measure({"greet.py": IS_LONG, "tests/check_test.py": BOUNDARY_TEST, "tests/helper.py": "raise SystemExit(4)\n"})
    assert "  mutants: 2 of 2 killed (100%), " in out


def test_a_change_with_nothing_to_mutate_has_no_mutants_and_no_percentage(measure):
    out = measure({"run.sh": "echo 1\n", "greet.py": "print('hello')\n"})
    assert out == "  changed lines: code 3, tests 0, docs 0\n  mutants: no mutants\n"


def test_excluded_rule_and_binary_files_are_left_out_of_the_line_count(measure):
    out = measure({"made/code.py": "x = 3\n", "rules/voice.md": "a\n", "CLAUDE.md": "a\n", "image.bin": b"\0\n", "rulesets.py": "x = 'a'\n"})
    assert out == "  changed lines: code 1, tests 0, docs 0\n  mutants: no mutants\n"


def test_a_file_name_with_a_tab_is_counted_whole(measure):
    assert "  changed lines: code 0, tests 1, docs 0\n" in measure({"tests/a\tb.py": "x = 3\n"})


def test_the_pinned_packs_engine_is_used_and_not_another_version_found_first(tmp_path):
    for name in ("pinned", "other"):
        (tmp_path / name / "mutation_gate").mkdir(parents=True)
        for module in ("__init__", "cli", "coverage_map", "mutants", "repo", "runner"):
            (tmp_path / name / "mutation_gate" / f"{module}.py").write_text("")
    others = {name: module for name, module in sys.modules.items() if name.partition(".")[0] != "mutation_gate"}
    with mock.patch.dict(sys.modules, others, clear=True), mock.patch.object(sys, "path", [str(tmp_path / "other"), *sys.path]):
        engine = quality.load_engine(tmp_path / "pinned")
    assert engine.runner.__file__ == str(tmp_path / "pinned" / "mutation_gate" / "runner.py")


def test_a_repo_without_a_gate_config_is_measured_with_the_one_the_gated_arms_get(finished_run, measure):
    toy = finished_run.toy
    _git(toy.upstream, "rm", "-q", ".mutation-gate.toml")
    listing = toy.here / "tickets.toml"
    listing.write_text(listing.read_text().replace(finished_run.start, _commit(toy.upstream, "print('bye')\n")))
    (toy.here / "gate_configs" / "toy.toml").write_text("test_paths = ['checks']\n")
    _git(toy.upstream, "branch", "-f", "bare")
    finished_run({})
    patch = "diff --git a/checks/test_a.py b/checks/test_a.py\nnew file mode 100644\n--- /dev/null\n+++ b/checks/test_a.py\n@@ -0,0 +1 @@\n+x = 3\n"
    (finished_run.folder / "agent.patch").write_text(patch)
    assert quality.measure("toy-1", toy.upstream, finished_run.folder) == ["changed lines: code 0, tests 1, docs 0", "mutants: no mutants"]


def test_own_tests_that_fail_without_a_mutant_give_no_score(measure):
    out = measure({"greet.py": IS_LONG, "tests/test_greet.py": OWN_TEST.replace("four", "one")})
    assert "  changed lines: code 6, tests 5, docs 0\n  mutants: not measured (baseline suite failed unmutated; " in out


def test_a_diff_that_does_not_apply_gives_no_score(finished_run, measure):
    finished_run({"greet.py": IS_LONG})
    patch = (finished_run.folder / "agent.patch").read_text().replace("print('bye')", "print('no')")
    (finished_run.folder / "agent.patch").write_text(patch)
    line, = quality.measure("toy-1", finished_run.toy.upstream, finished_run.folder)
    assert line.startswith("changed lines and mutants: not measured (the agent's diff does not apply to the full repo at ")


@pytest.mark.parametrize("baseline, seconds", [(10.0, 60.0), (1.0, 30.0)])
def test_a_mutant_that_hangs_is_killed_after_six_baselines_but_no_sooner_than_half_a_minute(measure, monkeypatch, baseline, seconds):
    given = []
    monkeypatch.setattr(runner, "baseline_green", lambda *args: baseline)
    monkeypatch.setattr(runner, "classify", lambda repo, mutant, tests, command, timeout: (
        given.append((tests, command, timeout)) or runner.Result(mutant, runner.KILLED_TIMEOUT, tests)))
    out = measure({"greet.py": IS_LONG, "tests/test_greet.py": OWN_TEST})
    assert "  mutants: 2 of 2 killed (100%), 2 by the test files the run changed, 2 by a timeout\n" in out
    assert given == [(["tests/test_greet.py"], "python3 -m pytest -x {tests}", seconds)] * 2


ASSERTS_FALSE = "def test_it(): assert False\n"
ONLY_ON_THE_DIFF = "if 'hullo' in open('greet.py').read():\n    def test_it(): assert False\n"


@pytest.mark.parametrize("finding, text, doubt", [
    (_finding("test_x.py"), "def test_it(): pass\n", "test_x.py: on the diff test_it passed: "),
    (_finding("test_x.py"), "import greeting\n", "test_x.py: on the diff "),
    (_finding("test_x.py"), "def test_it(): raise OSError('no')\n", "test_x.py: on the diff test_it did not fail on an assertion: OSError: no"),
    (_finding("test_x.py"), ASSERTS_FALSE, "test_x.py: on the merged fix test_it failed: assert False"),
    (_finding("test_x.py"), "", "test_x.py: the file holds no test"),
    (_finding("test_x.py"), ONLY_ON_THE_DIFF, "test_x.py: the file holds no test"),
    (_finding("test_y.py"), ASSERTS_FALSE, "test_y.py: no test"),
    (_finding(""), ASSERTS_FALSE, "no file: no test"),
    (_finding("test_x.py", kind="style"), PRINTS_HELLO, "test_x.py: not a kind of serious defect"),
    (_finding("../findings.json"), ASSERTS_FALSE, "../findings.json: "),
])
def test_a_finding_without_proof_is_kept_as_unconfirmed_with_the_reason(rate, finding, text, doubt):
    out = rate([finding], test_x=text)
    assert out.startswith(f"  serious defects: 0 confirmed, 1 unconfirmed\n    unconfirmed: {finding['kind']}: It says something else. ({doubt}")


@pytest.mark.parametrize("kind", ["wrong behaviour", "regression", "data loss", "security hole"])
def test_each_kind_of_serious_defect_can_be_confirmed(rate, kind):
    out = rate([_finding("test_x.py", kind)], test_x=PRINTS_HELLO)
    assert out.startswith(f"  serious defects: 1 confirmed, 0 unconfirmed\n    confirmed: {kind}: It says something else. (test_x.py)\n")


def test_a_proof_that_hangs_is_stopped_after_ten_minutes_and_not_confirmed(rate, monkeypatch):
    assert quality.PROOF_SECONDS == 600
    monkeypatch.setattr(quality, "PROOF_SECONDS", 1)
    out = rate([_finding("test_x.py")], test_x="import time\ndef test_it(): time.sleep(60)\n")
    assert "0 confirmed, 1 unconfirmed" in out
    assert "timed out after 1 seconds" in out


@pytest.mark.parametrize("change, status, reason", [
    ({"usage": [{"outcome": "limited", "calls": [], "reason": "HTTP 429"}]}, 3, "the account hit a rate or usage limit"),
    ({"usage": [{"outcome": "capped", "calls": [], "reason": "token cap reached"}]}, 1, "the reviewer reached its token cap"),
    ({"is_error": True}, 1, "the reviewer ended with an error"),
    ({"findings": "not json"}, 1, "the reviewer left no readable findings: JSONDecodeError"),
    ({"findings": [{"summary": "x"}]}, 1, "the reviewer left no readable findings: KeyError"),
])
def test_a_review_that_did_not_finish_is_not_a_clean_one(rate, change, status, reason):
    out = rate(**{"findings": [], **change}, status=status)
    assert out.startswith(f"  serious defects: not reviewed ({reason})\n  review, not in the price above: total: ")


def test_the_reviewers_calls_are_priced_on_lines_of_their_own(rate):
    out = rate([], usage=[_answered("claude-opus-5-6", output=1_000_000)])
    assert "  review, not in the price above: total: 1000000 tokens, $20.000000 (" in out


@pytest.mark.parametrize("name", ["lean", "plain"])
def test_a_rule_file_the_agent_made_does_not_stop_the_run_being_scored_or_reviewed(toy, finished_run, run_ticket, name):
    finished_run({})
    make = {"tool": "Bash", "input": {"command": (
        "mkdir rules && echo mine > AGENTS.md && echo mine > rules/new.md && git add AGENTS.md rules && git commit -qm rules")}}
    row = run_ticket(FIX, make, DONE, arm=name, HOME=str(toy.root)).stdout
    assert f"toy-1 {name}: solved (1 passed)\n" in row
    assert "  hidden files made, left out of the scored diff: AGENTS.md, rules/new.md\n" in row
    finished = next(run_ticket.cache.glob(f"runs/toy-1-{name}-*"))
    (toy.root / "claude.jsonl").unlink()
    run = run_ticket(_write_review([]), DONE, arm="review", reviewed=str(finished), HOME=str(toy.root))
    assert "  changed lines: code 2, tests 0, docs 0\n  mutants: no mutants\n" + NONE_FOUND in run.stdout, run.stdout + run.stderr
    assert re.findall(r"^\+\+\+ b/(.*)", run.seen[0]["body"]["messages"][0]["content"], re.MULTILINE) == ["greet.py"]


def test_every_container_of_a_run_and_its_review_is_held_to_8_gb_without_swap(toy, finished_run, run_ticket):
    finished_run({})
    run_ticket(FIX, DONE, arm="lean", HOME=str(toy.root))
    finished = next(run_ticket.cache.glob("runs/toy-1-lean-*"))
    (toy.root / "claude.jsonl").unlink()
    run_ticket(_write_review([]), DONE, arm="review", reviewed=str(finished), HOME=str(toy.root))
    starts = [call for call in run_ticket.docker_calls() if call.split()[0] in ("run", "create")]
    steps = ("-agent ", "-pack ", "-proxy ", " plan ", " cut ", " equip ", " score ", " measure ", " blind ", " rate ", " withhold ")
    assert [step for step in steps if not any(step in call for call in starts)] == []
    assert [call for call in starts if " --memory=8g --memory-swap=8g " not in call] == []


KILLS_ITSELF_ON_ANOTHER_LIMIT = (
    "import os\nimport greet\n\n\ndef test_limit():\n    if greet.limit != 3:\n        os.kill(os.getpid(), 9)\n"
)


def test_a_mutant_whose_tests_are_killed_for_memory_counts_as_killed_and_is_counted_apart(measure):
    out = measure({"greet.py": "limit = 3\nother = 5\n", "tests/test_greet.py": KILLS_ITSELF_ON_ANOTHER_LIMIT})
    assert (
        "  mutants: 1 of 2 killed (50%), 1 by the test files the run changed, 1 by the memory limit\n"
        "    survived: greet.py:2: 5 => 6\n"
    ) in out


def test_tests_killed_for_memory_before_any_mutant_give_no_score(measure):
    out = measure({"greet.py": "limit = 4\n", "tests/test_greet.py": KILLS_ITSELF_ON_ANOTHER_LIMIT})
    assert "  mutants: not measured (" in out
    assert "killed" not in out.partition("mutants:")[2].partition("(")[0]


def test_a_mutant_run_refused_for_another_reason_than_a_kill_gives_no_score(measure, monkeypatch):
    def refuse(*args):
        raise GateError("mutant run ABORTED: SIGKILL is only named here")

    monkeypatch.setattr(runner, "baseline_green", lambda *args: 1.0)
    monkeypatch.setattr(runner, "classify", refuse)
    out = measure({"greet.py": IS_LONG, "tests/test_greet.py": OWN_TEST})
    assert "  mutants: not measured (mutant run ABORTED" in out
