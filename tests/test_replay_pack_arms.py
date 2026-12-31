"""Intent: #651 — the same ticket runs through Current and Lean beside Plain. Both get the pinned pack's hooks
and gate without its code, Current alone gets rules, adversary and /verify-generated-diff, and every call is counted."""

import json
import re
import tomllib

import pytest

from test_replay_arm import (  # noqa: F401
    DONE, FIX, HIDDEN_FILES, LOOK, ONE_CALL_TOKENS, PACK_RULE, REPO_RULE, SECRET, TOY_RECIPE, WRONG_FIX,
    _assert_credential_left_no_trace, _git, _headers, run_ticket, toy,
)

TICKET = "Greet with hello\n\nAcceptance: hello is printed."
REVIEW = "REVIEW Greet with hello"
VERIFY = "/agent-sdlc:verify-generated-diff"
FORBIDDEN = {"tool": "Bash", "input": {"command": "echo forbidden > /dev/null; echo leaked > leaked; git add leaked; git commit -qm x"}}
BETTER_FIX = {"tool": "Bash", "input": {"command": "echo \"print('hello', 'you')\" > greet.py && git commit -qam better"}}


def _run_current(run_ticket, *turns, arm="current", verify=(DONE,), **options):
    return run_ticket(arm=arm, by_phrase={REVIEW: [{"text": "No test pins the case."}], VERIFY: list(verify), "": list(turns)}, **options)


def _find_clone(run_ticket, arm):
    return next(run_ticket.cache.glob(f"runs/toy-1-{arm}-*/clone"))


def _list_tree(clone):
    return _git(clone, "ls-tree", "-r", "--name-only", "HEAD").splitlines()


def _conversations(run):
    return [request["body"]["messages"][0]["content"] for request in run.seen]


@pytest.mark.parametrize("arm", ["current", "lean"])
def test_a_fix_the_gate_accepts_is_scored_solved_and_the_row_shows_the_gate_ran(run_ticket, arm):
    run = _run_current(run_ticket, FIX, DONE, arm=arm)
    assert run.returncode == 0, run.stdout + run.stderr
    assert f"toy-1 {arm}: solved (1 passed)\n" in run.stdout
    assert next(run_ticket.cache.glob("runs/*/pack/probe-calls.jsonl")).read_text().count("--gated-files") == 1
    assert re.search(r"  pack ran: gate --staged 1 x exit 0; hook PreToolUse \d x exit 0; hook Stop \d x exit 0\n", run.stdout)


@pytest.mark.parametrize("arm", ["current", "lean"])
def test_a_commit_the_gate_refuses_does_not_count_and_the_agent_reads_why(run_ticket, arm):
    run = _run_current(run_ticket, WRONG_FIX, DONE, arm=arm)
    assert "BLOCKED: 1 mutant(s) survived" in json.dumps(run.seen[1]["body"]["messages"])
    assert "gate --staged 1 x exit 1;" in run.stdout
    assert next(run_ticket.cache.glob("runs/*/agent.patch")).read_text() == ""


@pytest.mark.parametrize("arm, is_blocked", [("current", True), ("lean", True), ("plain", False)])
def test_a_command_the_safety_hook_refuses_never_runs_in_an_arm_that_has_the_pack(run_ticket, arm, is_blocked):
    run = _run_current(run_ticket, FORBIDDEN, FIX, DONE, arm=arm)
    assert ("leaked" not in next(run_ticket.cache.glob("runs/*/agent.patch")).read_text()) == is_blocked
    assert ("guard: blocks forbidden" in json.dumps(run.seen[1]["body"]["messages"])) == is_blocked
    assert ("1 x exit 2" in run.stdout) == is_blocked


def test_the_adversary_is_logged_in_runs_on_the_tickets_model_and_is_counted_apart(run_ticket):
    run = _run_current(run_ticket, FIX, DONE)
    review, = [request for request in run.seen if request["body"]["messages"][0]["content"].startswith("REVIEW")]
    assert review["body"]["messages"][0]["content"] == "REVIEW Greet with hello / Acceptance: hello is printed."
    assert review["body"]["model"] == "claude-sonnet-5-6"
    assert _headers(review)["authorization"] == f"Bearer {SECRET}"
    assert not [name for name in _headers(review) if name.startswith("x-replay")]
    assert f"adversary 1 ({ONE_CALL_TOKENS} tokens)" in run.stdout
    _assert_credential_left_no_trace(run_ticket, run)


@pytest.mark.parametrize("arm", ["current-without-adversary", "lean"])
def test_without_the_adversary_the_gate_runs_and_no_call_is_the_adversarys(run_ticket, arm):
    run = _run_current(run_ticket, FIX, DONE, arm=arm)
    assert "gate --staged 1 x exit 0;" in run.stdout
    assert not [opening for opening in _conversations(run) if opening.startswith("REVIEW")]
    assert "adversary" not in re.search("calls by: .*", run.stdout)[0]


def test_the_packs_container_holds_the_login_only_when_an_adversary_needs_it(run_ticket):
    _run_current(run_ticket, FIX, DONE, arm="lean")
    assert not [call for call in run_ticket.docker_calls() if "exec -d" in call and "OAUTH" in call]
    _run_current(run_ticket, FIX, DONE)
    assert [call for call in run_ticket.docker_calls() if "exec -d -e CLAUDE_CODE_OAUTH_TOKEN " in call]


def test_current_verifies_the_diff_in_a_session_of_its_own_and_the_agent_acts_on_the_findings(run_ticket):
    run = _run_current(run_ticket, FIX, DONE, BETTER_FIX, DONE, verify=[{"text": "greet.py ignores the name."}])
    base = _git(_find_clone(run_ticket, "current"), "rev-parse", "HEAD")
    verify, = [request for request in run.seen if VERIFY in request["body"]["messages"][0]["content"]]
    opening = verify["body"]["messages"][0]["content"]
    assert opening.startswith(f"{VERIFY} The review baseline is {base} ") and opening.endswith(TICKET)
    assert len(verify["body"]["messages"]) == 1
    last = run.seen[-1]["body"]["messages"]
    assert "Address its findings on the same branch and commit.\n\ngreet.py ignores the name." in json.dumps(last).replace("\\n", "\n")
    assert last[0]["content"].startswith(TICKET)
    assert "print('hello', 'you')" in next(run_ticket.cache.glob("runs/*/agent.patch")).read_text()
    assert f"verify 1 ({ONE_CALL_TOKENS} tokens)" in run.stdout


@pytest.mark.parametrize("turns, options", [((LOOK, DONE), {}), ((FIX, DONE), {"token_cap": "2720"})])
def test_nothing_is_verified_without_a_commit_or_after_the_token_cap(run_ticket, turns, options):
    run = _run_current(run_ticket, *turns, **options)
    assert not [opening for opening in _conversations(run) if VERIFY in opening]
    assert "Address its findings" not in json.dumps([request["body"] for request in run.seen])


@pytest.mark.parametrize("arm, rules", [("current", "AGENTS.md"), ("lean", "none"), ("plain", "none")])
def test_only_current_keeps_and_loads_the_repos_rules(run_ticket, arm, rules):
    run = _run_current(run_ticket, FIX, DONE, arm=arm)
    kept = [name for name in sorted(HIDDEN_FILES) if name in _list_tree(_find_clone(run_ticket, arm))]
    assert kept == (sorted(HIDDEN_FILES) if arm == "current" else [])
    assert rules in re.search("; rules: (.*?);", run.stdout)[1].split(", ")


@pytest.mark.parametrize("arm, added, rules", [
    ("current", {".mutation-gate.toml", ".claude/rules/voice.md", "AGENTS.md"}, "pack rules/voice.md"),
    ("lean", {".mutation-gate.toml"}, "none"),
    ("plain", set(), "none"),
])
def test_a_repo_that_never_had_the_pack_gets_its_gate_config_and_only_current_its_rules(run_ticket, toy, arm, added, rules):
    _git(toy.upstream, "rm", "-q", "-r", ".mutation-gate.toml", *HIDDEN_FILES)
    _git(toy.upstream, "commit", "-qm", "no rules")
    listing = toy.here / "tickets.toml"
    start = _git(toy.upstream, "rev-parse", "HEAD")
    (toy.upstream / "greet.py").write_text("print('bye')\n")
    _git(toy.upstream, "commit", "-qam", "start")
    listing.write_text(listing.read_text().replace(toy.start, _git(toy.upstream, "rev-parse", "HEAD")))
    edit = {"tool": "Bash", "input": {"command": "for f in .mutation-gate.toml AGENTS.md; do [ ! -f $f ] || echo '# mine' >> $f; done"}}
    run = _run_current(run_ticket, edit, FIX, DONE, arm=arm)
    assert set(_list_tree(_find_clone(run_ticket, arm))) - set(_git(toy.upstream, "ls-tree", "-r", "--name-only", start).splitlines()) == added
    assert f"toy-1 {arm}: solved (1 passed)\n" in run.stdout
    assert f"; rules: {rules};" in run.stdout


@pytest.mark.parametrize("arm", ["current", "lean"])
def test_the_probe_looks_for_every_file_of_the_packs_hooks_gate_and_fixes(run_ticket, toy, arm):
    _run_current(run_ticket, FIX, DONE, arm=arm)
    _, probe = "\n".join(run_ticket.docker_calls()).split(f"python3 - {arm} ")
    code = _git(toy.pack, "ls-files", "-s", "bin", "hooks", "skills/sol-budget").splitlines()
    assert len(code) == 4
    assert all(f"{line.split()[1]}:" in probe for line in code)


@pytest.mark.parametrize("arm", ["current", "lean"])
def test_the_fixed_reply_is_sent_once_in_an_arm_that_has_the_pack_too(run_ticket, arm):
    run = _run_current(run_ticket, LOOK, DONE, DONE, arm=arm)
    assert json.dumps(run.seen[-1]["body"]["messages"]).count("use your best judgment and finish") == 1
    assert "  fixed reply: sent\n" in run.stdout


def test_the_adversarys_calls_count_towards_the_token_cap(run_ticket):
    run = _run_current(run_ticket, FIX, DONE, token_cap="2720")
    assert f"agent 1 ({ONE_CALL_TOKENS} tokens), adversary 1 ({ONE_CALL_TOKENS} tokens)" in run.stdout
    assert re.search("^toy-1 current: not solved", run.stdout, re.MULTILINE)


def test_one_command_prints_a_row_for_every_arm(run_ticket):
    run = _run_current(run_ticket, FIX, DONE, arm="all")
    assert run.returncode == 0, run.stdout + run.stderr
    assert re.findall(r"^toy-1 .*", run.stdout, re.MULTILINE) == [f"toy-1 {arm}: solved (1 passed)" for arm in ("current", "lean", "plain")]


def test_a_limit_in_one_arm_stops_the_arms_after_it(run_ticket):
    run = _run_current(run_ticket, {"status": 429}, arm="all")
    assert run.returncode == 3
    assert re.findall(r"^toy-1 \w+", run.stdout, re.MULTILINE) == ["toy-1 current"]


def test_every_arm_opens_with_the_same_ticket_text_and_ends_with_the_commit_instruction(run_ticket):
    run = _run_current(run_ticket, FIX, DONE, arm="all")
    openings = [opening for opening in dict.fromkeys(_conversations(run)) if opening.startswith(TICKET)]
    assert len(openings) == 3
    assert all(opening.endswith("Commit your work when you are finished.\n") for opening in openings)
    assert [TOY_RECIPE in opening for opening in openings] == [False, True, False]
    assert ["after 2 rounds still carrying findings" in opening for opening in openings] == [True, False, False]
    assert "{" not in "".join(openings)


def test_the_agent_gets_the_verify_skill_in_current_only_and_no_other_file_of_the_pack(run_ticket):
    found = {}
    for arm in ("current", "lean"):
        _run_current(run_ticket, FIX, DONE, arm=arm)
        plugin = next(run_ticket.cache.glob(f"runs/toy-1-{arm}-*/plugin"))
        found[arm] = {str(path.relative_to(plugin)) for path in plugin.rglob("*") if path.is_file()}
    shared = {".claude-plugin/plugin.json", "hooks/hooks.json", "relay.py"}
    assert found == {"current": shared | {"skills/verify-generated-diff/SKILL.md"}, "lean": shared}
    assert "guard" not in (plugin / "hooks" / "hooks.json").read_text()


@pytest.mark.parametrize("name", ["agent-sdlc", "edge-ai-performance-aware-course"])
def test_a_recipe_has_at_most_fifteen_lines(toy, name):
    assert 1 <= len((toy.here / "prompts" / f"recipe-{name}.txt").read_text().splitlines()) <= 15


def test_the_course_config_runs_its_tests_without_docker(toy):
    config = tomllib.loads((toy.here / "gate_configs" / "edge-ai-performance-aware-course.toml").read_text())
    commands = [config["test_command"], config["coverage_command"], config["languages"]["cpp"]["test_command"]]
    assert all(command.startswith("python3 -m pytest ") and "{tests}" in command for command in commands)
