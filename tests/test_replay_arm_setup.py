"""Intent: #651 — what each arm's clone, prompt, plugin and pack container are given before the agent starts,
what the verify step and the agent are told after it, and how the row names who called the model."""

import json
import re
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS.parent / "replay"), str(TESTS)]

import arm  # noqa: E402
import replay as harness  # noqa: E402
from test_replay_arm import (  # noqa: E402, F401
    HIDDEN_FILES, KEPT_FILES, PACK_RULE, REPO_RULE, TOY_GATE_CONFIG, TOY_RECIPE, _git, toy,
)

TICKET = "Greet with hello\n\nAcceptance: hello is printed."
COMMIT = "Commit your work when you are finished."
RULES_SYNCED = [".claude/rules/voice.md", "AGENTS.md"]
HIDDEN_EXCLUDED = ":(exclude)AGENTS.md\n:(exclude)CLAUDE.md\n:(exclude).claude/rules\n:(exclude)rules\n"


@pytest.fixture
def ask(toy, monkeypatch, capsys):
    monkeypatch.setattr(arm, "HERE", toy.here)
    monkeypatch.setattr(harness, "HERE", toy.here)

    def call(*args):
        assert arm.main([str(arg) for arg in args]) == 0
        return capsys.readouterr().out

    call.run = toy.root / "run"
    (call.run / "proxy").mkdir(parents=True)
    (call.run / "pack").mkdir()
    return call


def _drop_from_start(toy, *names):
    _git(toy.upstream, "rm", "-q", "-r", *names)
    _git(toy.upstream, "commit", "-qm", "start without them")
    listing = toy.here / "tickets.toml"
    listing.write_text(listing.read_text().replace(toy.start, _git(toy.upstream, "rev-parse", "HEAD")))


def _cut(ask, toy, name):
    base, *blobs = ask("cut", "toy-1", name, toy.upstream, ask.run / "clone", toy.pack).split()
    assert _git(ask.run / "clone", "rev-parse", "HEAD") == base
    assert _git(ask.run / "clone", "status", "--porcelain") == ""
    return blobs, _git(ask.run / "clone", "ls-files").splitlines()


@pytest.mark.parametrize("name, hidden_count", [("current", 0), ("current-without-adversary", 0), ("lean", 4), ("plain", 4)])
def test_a_repo_with_its_own_gate_config_keeps_it_and_only_current_keeps_the_rules(ask, toy, name, hidden_count):
    blobs, files = _cut(ask, toy, name)
    kept = [*KEPT_FILES, *([] if hidden_count else HIDDEN_FILES)]
    assert (len(blobs), files) == (hidden_count, sorted(kept))
    assert (ask.run / "clone" / ".mutation-gate.toml").read_text().startswith(REPO_RULE)
    assert (ask.run / "not-scored").read_text() == (HIDDEN_EXCLUDED if hidden_count else "")


@pytest.mark.parametrize("name, added", [
    ("current", [".mutation-gate.toml", *RULES_SYNCED]), ("current-without-adversary", [".mutation-gate.toml", *RULES_SYNCED]),
    ("lean", [".mutation-gate.toml"]), ("plain", []),
])
def test_a_repo_without_a_gate_config_gets_one_that_is_kept_out_of_the_scored_diff(ask, toy, name, added):
    _drop_from_start(toy, ".mutation-gate.toml", *HIDDEN_FILES)
    _, files = _cut(ask, toy, name)
    assert files == sorted([*added, *(file for file in KEPT_FILES if file != ".mutation-gate.toml")])
    assert (ask.run / "not-scored").read_text() == (
        ":(exclude).mutation-gate.toml\n" + HIDDEN_EXCLUDED if added else HIDDEN_EXCLUDED)
    if added:
        assert (ask.run / "clone" / ".mutation-gate.toml").read_text() == TOY_GATE_CONFIG
    if len(added) > 1:
        assert (ask.run / "clone" / "AGENTS.md").read_text() == f"{PACK_RULE}\n"


def _equip(ask, toy, name):
    _cut(ask, toy, name)
    (ask.run / "pack" / "tree").symlink_to(toy.pack)
    ask("equip", "toy-1", name, toy.upstream, ask.run)
    return {str(path.relative_to(ask.run / "plugin")) for path in (ask.run / "plugin").rglob("*") if path.is_file()}


@pytest.mark.parametrize("name", ["current", "current-without-adversary", "lean"])
def test_the_agents_side_holds_a_relay_per_event_a_git_hook_and_the_skill_only_in_current(ask, toy, name):
    skill = set() if name == "lean" else {"skills/verify-generated-diff/SKILL.md"}
    assert _equip(ask, toy, name) == {".claude-plugin/plugin.json", "hooks/hooks.json", "relay.py", *skill}
    plugin, hook = ask.run / "plugin", ask.run / "clone" / ".git" / "hooks" / "pre-commit"
    assert json.loads((plugin / ".claude-plugin" / "plugin.json").read_text()) == {"name": "agent-sdlc", "version": "1.0.0"}
    assert json.loads((plugin / "hooks" / "hooks.json").read_text()) == {"hooks": {
        event: [{"hooks": [{"type": "command", "command": f"python3 ${{CLAUDE_PLUGIN_ROOT}}/relay.py {event}"}]}]
        for event in ("PreToolUse", "Stop")
    }}
    assert (hook.read_text(), hook.stat().st_mode & 0o777) == ("#!/bin/sh\nexec mutation-gate --staged\n", 0o755)


@pytest.mark.parametrize("name, given", [("current", []), ("current-without-adversary", []), ("lean", sorted(HIDDEN_FILES))])
def test_the_packs_side_gets_the_ticket_and_the_rule_files_the_clone_lacks(ask, toy, name, given):
    _equip(ask, toy, name)
    files = ask.run / "pack" / "rule_files"
    assert sorted(str(path.relative_to(files)) for path in files.rglob("*") if path.is_file()) == given
    assert all((files / file).read_text() == f"{REPO_RULE} See {file}.\n" for file in given)
    assert json.loads((ask.run / "pack" / "issue.json").read_text()) == {
        "title": "Greet with hello", "body": "Acceptance: hello is printed.", "labels": [{"name": "model:claude-sonnet-5-6"}]}


def test_a_clone_whose_git_made_no_hooks_folder_still_gets_the_gates_hook(ask, toy):
    _cut(ask, toy, "lean")
    hooks = ask.run / "clone" / ".git" / "hooks"
    for path in hooks.glob("*"):
        path.unlink()
    if hooks.exists():
        hooks.rmdir()
    (ask.run / "pack" / "tree").symlink_to(toy.pack)
    ask("equip", "toy-1", "lean", toy.upstream, ask.run)
    assert [path.name for path in hooks.iterdir()] == ["pre-commit"]


def test_plain_gets_the_ticket_lean_a_recipe_and_current_the_workers_steps(ask, toy):
    (toy.here / "prompts" / "current.txt").write_text("{text}\n\nThe steps.\n\n{commit}\n")
    lean = ask("prompt", "toy-1", "lean")
    assert ask("prompt", "toy-1", "plain") == f"{TICKET}\n\n{COMMIT}\n"
    assert lean == f"{TICKET}\n\nThe goal is the behaviour this ticket describes, working and shown by a test.\n\n{TOY_RECIPE}\n\n{COMMIT}\n"
    assert ask("prompt", "toy-1", "current") == ask("prompt", "toy-1", "current-without-adversary") == f"{TICKET}\n\nThe steps.\n\n{COMMIT}\n"


def test_braces_in_a_ticket_stay_as_they_are():
    assert arm.fill_template("findings", report="write ${{VAR}} for {report}").endswith("\n\nwrite ${{VAR}} for {report}")


def _log(ask, *outcomes):
    (ask.run / "proxy" / "usage.jsonl").write_text("".join(json.dumps({"outcome": outcome, "calls": []}) + "\n" for outcome in outcomes))


@pytest.mark.parametrize("head, outcome, is_asked", [("b", "answered", True), ("a", "answered", False), ("b", "capped", False), ("b", "limited", False)])
def test_the_diff_is_verified_only_when_there_is_one_and_the_run_was_not_cut_off(ask, head, outcome, is_asked):
    _log(ask, outcome)
    prompt = ask("verify-prompt", "toy-1", ask.run, "a", head)
    assert prompt == (re.sub(r"\{(\w+)\}", lambda found: {"base": "a", "text": TICKET}[found[1]], (arm.HERE / "prompts" / "verify.txt").read_text().strip())
                      if is_asked else "")


@pytest.mark.parametrize("answer, outcome, report", [
    ({"result": "last", "is_error": False}, "answered", "last"),
    ({"result": "last", "is_error": False, "earlier_results": ["first", "second"]}, "answered", "first\n\nsecond\n\nlast"),
    ({"result": "last", "is_error": True}, "answered", None),
    ({"result": "last"}, "answered", None),
    ({"result": "last", "is_error": False}, "capped", None),
    (None, "answered", None),
])
def test_the_agent_gets_every_part_of_a_finished_report_and_nothing_of_a_failed_one(ask, answer, outcome, report):
    _log(ask, outcome)
    if answer:
        lines = [{"type": "result", "result": "stale", "is_error": False}, {"type": "result", **answer}, {"type": "system"}]
        (ask.run / "turn-3-verify.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
    prompt = ask("findings-prompt", ask.run)
    assert prompt == ("" if report is None else
                      f"`/verify-generated-diff` was run on your branch. Address its findings on the same branch and commit.\n\n{report}")


def test_calls_and_tokens_are_added_up_per_caller():
    def answer(caller, *tokens):
        return {"caller": caller, "calls": [{"tokens": {"input": count, "output": 1}} for count in tokens]}

    assert arm.render_callers([answer("agent", 10), answer("adversary", 5, 6), answer("agent", 20), {"caller": "verify", "calls": []}]) == (
        "calls by: agent 2 (32 tokens), adversary 2 (13 tokens)")
    assert arm.render_callers([]) == "calls by: none"


def test_the_packs_calls_are_counted_by_what_ran_and_how_it_ended(ask):
    calls = [("hook", ["Stop"], 0), ("gate", ["--staged", "x"], 1), ("gate", ["--staged"], 0), ("gate", ["--staged"], 1), ("gate", [], 2)]
    (ask.run / "pack" / "calls.jsonl").write_text(
        "".join(json.dumps({"kind": kind, "args": args, "status": status}) + "\n" for kind, args, status in calls))
    assert arm.render_pack_calls(ask.run) == "pack ran: gate 1 x exit 2; gate --staged 1 x exit 0, 2 x exit 1; hook Stop 1 x exit 0"
