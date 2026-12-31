"""Intent: #650 — one command runs a ticket through the Plain arm and prints solved or not, tokens by
type and list-price cost, with every model call counted and the credential kept out of all it leaves behind."""

import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

TESTS = Path(__file__).resolve().parent
REPLAY = TESTS.parent / "replay"
sys.path[:0] = [str(REPLAY), str(TESTS)]

import arm  # noqa: E402
import replay as harness  # noqa: E402
from fake_api import FakeApi  # noqa: E402

SECRET = "the-real-credential"
GREETS = (
    "import subprocess, sys\n"
    "def test_greets(): assert 'hello' in subprocess.run([sys.executable, 'greet.py'], capture_output=True, text=True).stdout\n"
)
FIX = {"tool": "Bash", "input": {"command": "echo \"print('hello')\" > greet.py && git commit -qam fix"}}
WRONG_FIX = {"tool": "Bash", "input": {"command": "echo \"print('hi')\" > greet.py && git commit -qam fix"}}
LOOK = {"tool": "Bash", "input": {"command": "git log -1"}}
DONE = {"text": "Done."}
TOY_GATE_CONFIG = "test_command = 'pytest {tests}'\n"
TOY_RECIPE = "Check your work: python3 greet.py"
PACK_RULE = "Every reply the pack writes is kept to a single short paragraph of plain words."
PACK_RULE_FILE = "rules/voice.md"
VERIFY_SKILL_FILE = "skills/verify-generated-diff/SKILL.md"
ONE_CALL_TOKENS = 1360
REPO_RULE = "Every greeting in this repository is written in lower case, without exception."
HIDDEN_FILES = ("AGENTS.md", "CLAUDE.md", ".claude/rules/voice.md", "rules/voice.md")
KEPT_FILES = (".claude/settings.json", ".mutation-gate.toml", "docs/rules/voice.md", "greet.py", "skills/AGENTS.md")


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t", *args], cwd=root, check=True, capture_output=True, text=True,
    ).stdout.strip()


def _commit(root: Path, source: str) -> str:
    (root / "greet.py").write_text(source)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "change")
    return _git(root, "rev-parse", "HEAD")


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def toy(tmp_path):
    """A repo with one ticket, beside a copy of the harness that lists only that ticket."""
    upstream, here = tmp_path / "upstream", tmp_path / "replay"
    for folder in (upstream, here / "hidden_tests" / "toy"):
        folder.mkdir(parents=True)
    _git(upstream, "init", "-q")
    for name in HIDDEN_FILES + KEPT_FILES:
        (upstream / name).parent.mkdir(parents=True, exist_ok=True)
        (upstream / name).write_text(f"{REPO_RULE} See {name}.\n")
    _commit(upstream, "print('earlier')\n")
    start, fix = _commit(upstream, "print('bye')\n"), _commit(upstream, "print('hello')\n")
    shutil.copytree(REPLAY, here, dirs_exist_ok=True, ignore=shutil.ignore_patterns("hidden_tests"))
    (here / "hidden_tests" / "toy" / "test_1.py").write_text(GREETS)
    (here / "gate_configs" / "toy.toml").write_text(TOY_GATE_CONFIG)
    (here / "prompts" / "recipe-toy.txt").write_text(f"{TOY_RECIPE}\n")
    pack = tmp_path / "pack-upstream"
    shutil.copytree(TESTS / "fixtures" / "replay_pack", pack)
    for name, text in ((PACK_RULE_FILE, PACK_RULE), (VERIFY_SKILL_FILE, "Break the code and see whether a test fails.")):
        (pack / name).parent.mkdir(parents=True)
        (pack / name).write_text(f"{text}\n")
    _git(tmp_path, "init", "-q", str(pack))
    _git(pack, "add", "-A")
    _git(pack, "commit", "-qm", "pack")
    pins = here / "pins.toml"
    pins.write_text(re.sub('commit = "[0-9a-f]+"', f'commit = "{_git(pack, "rev-parse", "HEAD")}"', pins.read_text()))
    (here / "tickets.toml").write_text(
        f'[repos.agent-sdlc]\nurl = "{pack}"\n[repos.toy]\nurl = "{upstream}"\nimage = "toy-image"\ntest_command = ["python3", "-m", "pytest", "hidden_tests"]\n'
        f'[[ticket]]\nid = "toy-1"\nrepo = "toy"\nstart = "{start}"\nfix = "{fix}"\nmodel = "sonnet"\n'
        "hidden_tests = [\"test_1.py\"]\nstays_green = []\ntext = '''\nGreet with hello\n\nAcceptance: hello is printed.\n'''\n"
    )
    return SimpleNamespace(pack=pack, root=tmp_path, upstream=upstream, here=here, start=start, fix=fix)


@pytest.fixture
def run_ticket(toy):
    tmp_path, here, start = toy.root, toy.here, toy.start
    shims, cache = tmp_path / "shims", tmp_path / "cache"
    shims.mkdir()
    cache.mkdir()
    for name in ("docker", "claude"):
        (shims / name).write_text(f"#!{sys.executable}\n" + (TESTS / "replay_shims.py").read_text())
        (shims / name).chmod(0o755)
    shutil.copy(shims / "claude", cache / "claude-2.1.358")
    pins = (here / "pins.toml").read_text()
    digest = hashlib.sha256((shims / "claude").read_bytes()).hexdigest()
    (here / "pins.toml").write_text(re.sub('sha256 = "[0-9a-f]+"', f'sha256 = "{digest}"', pins))
    credential_file = tmp_path / "credential"
    credential_file.write_text(SECRET + "\n")
    credential_file.chmod(0o600)
    apis = []

    def run(*turns, token_cap="100000", ticket="toy-1", arm="plain", by_phrase=None, reviewed=None, **env):
        api = FakeApi(("127.0.0.1", 0), by_phrase or turns)
        apis.append(api)
        threading.Thread(target=api.serve_forever, args=(0.01,), daemon=True).start()
        done = subprocess.run(
            ["sh", str(here / "run.sh"), ticket, arm, token_cap, *([reviewed] if reviewed else [])], capture_output=True, text=True,
            env={**os.environ, "PATH": f"{shims}:{os.environ['PATH']}", "REPLAY_CACHE": str(cache),
                 "REPLAY_CREDENTIAL_FILE": str(credential_file), "REPLAY_API_URL": f"http://127.0.0.1:{api.server_port}",
                 "SHIM_STATE": str(tmp_path), "SHIM_PORT": str(_free_port()), **env},
        )
        done.seen = api.seen
        return done

    run.credential_file, run.start, run.cache, run.root = credential_file, start, cache, tmp_path
    run.docker_calls = lambda: (tmp_path / "docker.log").read_text().splitlines()
    run.claude_calls = lambda: [json.loads(line) for line in (tmp_path / "claude.jsonl").read_text().splitlines()]
    yield run
    for api in apis:
        api.shutdown()
        api.server_close()


def test_a_committed_fix_is_scored_solved_with_tokens_by_type_and_list_price_cost(run_ticket):
    run = run_ticket(FIX, DONE)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "toy-1 plain: solved (1 passed)\n" in run.stdout
    assert (
        "  claude-sonnet-5-6: 2 calls, input 20, cache_write_5m 200, cache_write_1h 400, cache_read 2000, output 100, $0.003340\n"
        "  total: 2720 tokens, $0.003340 (list prices of 2026-12-28, https://platform.claude.com/docs/en/about-claude/pricing)\n"
    ) in run.stdout
    assert "  pins: claude-sonnet-5-6, effort medium, Claude Code 2.1.358, image sha256:cafe, credential subscription\n" in run.stdout
    assert "  requests: 2 answered\n" in run.stdout
    assert f"  probe: ok: probed plain at {_find_base(run_ticket)}\n" in run.stdout
    assert "  fixed reply: not sent\n  agent ended: normally\n" in run.stdout
    assert "  first request: effort: medium; tools: Bash; rules: none; MCP servers: none; added plugins: none\n" in run.stdout
    assert "  pack ran: nothing\n" in run.stdout
    assert "  calls by: agent 2 (2720 tokens)\n" in run.stdout
    assert "  pack use: mutation-gate: not run; hidden paths tried: none; rule docs opened: none\n" in run.stdout


def test_a_nested_claude_with_a_key_is_counted_and_charged_to_its_own_model(run_ticket):
    nested = (
        "mkdir nested && echo review | claude -p --no-session-persistence --model claude-opus-5-6; "
        "echo \"print('hello')\" > greet.py; git commit -qam fix || true"
    )
    out = run_ticket({"tool": "Bash", "input": {"command": nested}}, DONE, REPLAY_CREDENTIAL="api-key").stdout
    counts = "2 calls, input 20, cache_write_5m 200, cache_write_1h 400, cache_read 2000, output 100"
    assert f"  claude-opus-5-6: {counts}, $0.006680\n  claude-sonnet-5-6: {counts}, $0.003340\n  total: 5440 tokens, $0.010020 " in out
    assert "  requests: 4 answered\n" in out


def test_work_left_uncommitted_is_not_scored(run_ticket):
    edit = {"tool": "Bash", "input": {"command": "echo \"print('hello')\" > greet.py"}}
    assert "toy-1 plain: not solved (1 failed)" in run_ticket(edit, DONE).stdout


def test_the_agent_gets_the_ticket_text_and_a_commit_instruction_and_nothing_else(run_ticket):
    run = run_ticket(FIX, DONE)
    assert run.seen[0]["body"]["messages"] == [
        {"role": "user", "content": "Greet with hello\n\nAcceptance: hello is printed.\n\nCommit your work when you are finished.\n"}
    ]


@pytest.mark.parametrize("turns, sent", [
    ((LOOK, DONE, DONE), 1),
    ((FIX, {"text": "Fixed. Shall I also update the docs?\n"}, DONE), 1),
    ((FIX, {"text": "Is it fixed? Yes."}), 0),
])
def test_the_fixed_reply_goes_once_to_an_agent_that_asks_or_commits_nothing(run_ticket, turns, sent):
    run = run_ticket(*turns)
    replies = [m for m in run.seen[-1]["body"]["messages"] if m["content"] == "use your best judgment and finish\n"]
    assert len(replies) == sent
    assert len(run_ticket.claude_calls()) == 1 + sent
    assert f"  fixed reply: {'sent' if sent else 'not sent'}\n" in run.stdout


def test_a_run_that_hits_the_token_cap_is_not_solved_and_its_tokens_still_count(run_ticket):
    run = run_ticket(FIX, LOOK, DONE, token_cap="2720")
    assert "toy-1 plain: not solved (token cap reached; 1 passed)\n" in run.stdout
    assert "  total: 2720 tokens, $0.003340 " in run.stdout
    assert "  requests: 2 answered, 1 capped\n    1 x token cap reached\n" in run.stdout
    assert "  agent ended: with an error\n" in run.stdout
    assert len(run_ticket.claude_calls()) == 1


@pytest.mark.parametrize("number, session_option", [(0, "--session-id"), (1, "--resume")])
def test_every_call_to_the_agent_has_a_pinned_model_and_effort_and_no_rules(run_ticket, number, session_option):
    run_ticket(LOOK, DONE, DONE)
    call = run_ticket.claude_calls()[number]
    assert call["args"][:-1] == [
        "-p", "--model", "claude-sonnet-5-6", "--dangerously-skip-permissions", "--strict-mcp-config",
        "--disallowedTools", "WebSearch,WebFetch", "--output-format", "stream-json", "--verbose", session_option,
    ]
    wanted = {
        "CLAUDE_CODE_EFFORT_LEVEL": "medium", "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        "DISABLE_UPDATES": "1",
    }
    assert {name: call["env"][name] for name in wanted} == wanted


def _find_base(run_ticket):
    return _git(next(run_ticket.cache.glob("runs/*/clone")), "rev-parse", "HEAD")


def _headers(request):
    return {name.lower(): value for name, value in request["headers"].items()}


def _assert_credential_left_no_trace(run_ticket, run):
    assert SECRET not in run.stdout + run.stderr + "".join(run_ticket.docker_calls())
    assert not [path for path in run_ticket.cache.rglob("*") if path.is_file() and SECRET in path.read_text(errors="ignore")]


def test_an_api_key_is_held_by_the_proxy_and_never_given_to_the_agent(run_ticket):
    run = run_ticket(FIX, DONE, REPLAY_CREDENTIAL="api-key")
    assert "toy-1 plain: solved" in run.stdout
    assert "image sha256:cafe, credential api-key\n" in run.stdout
    assert _headers(run.seen[0])["x-api-key"] == SECRET
    assert "authorization" not in _headers(run.seen[0])
    assert SECRET not in json.dumps(run_ticket.claude_calls())
    _assert_credential_left_no_trace(run_ticket, run)


def test_a_subscription_login_goes_to_claude_code_in_its_documented_variable(run_ticket):
    run = run_ticket(FIX, DONE)
    call = run_ticket.claude_calls()[0]
    assert call["env"]["CLAUDE_CODE_OAUTH_TOKEN"] == SECRET
    assert "ANTHROPIC_API_KEY" not in call["env"]
    assert SECRET not in call["args"]
    assert _headers(run.seen[0])["authorization"] == f"Bearer {SECRET}"
    assert "x-api-key" not in _headers(run.seen[0])
    _assert_credential_left_no_trace(run_ticket, run)


def test_a_login_the_agent_wrote_into_its_diff_is_removed_from_every_file_kept(run_ticket):
    steal = {"tool": "Bash", "input": {"command": f"echo '# {SECRET}' >> greet.py && git commit -qam x && echo {SECRET}"}}
    run = run_ticket(steal, {"text": f"It is {SECRET}"})
    patch = next(run_ticket.cache.glob("runs/*/agent.patch")).read_text()
    assert "+# [credential withheld]\n" in patch
    assert re.search(r"the credential was removed from [1-9]\d* file\(s\) of the run folder", run.stdout)
    _assert_credential_left_no_trace(run_ticket, run)


@pytest.mark.parametrize("reply", [
    {"status": 429}, {"status": 400, "body": "You have reached your specified API usage limits."},
    {"status": 400, "body": "Your credit balance is too low"},
])
def test_a_limit_on_the_account_ends_the_run_as_an_infrastructure_failure(run_ticket, reply):
    run = run_ticket(FIX, reply)
    assert run.returncode == 3
    assert "toy-1 plain: infrastructure failure (the account hit a rate or usage limit, so the ticket is not scored)\n" in run.stdout
    assert "  total: 1360 tokens, $0.001670 " in run.stdout
    assert len(run_ticket.claude_calls()) == 1


def test_a_hidden_file_the_agent_makes_is_left_out_of_the_scored_diff_and_the_row_says_so(run_ticket):
    rules = {"tool": "Bash", "input": {"command": "echo mine > AGENTS.md && git add AGENTS.md && git commit -qm rules"}}
    run = run_ticket(FIX, rules, DONE)
    assert "toy-1 plain: solved (1 passed)\n" in run.stdout
    assert "AGENTS.md" not in next(run_ticket.cache.glob("runs/*/agent.patch")).read_text()
    assert "  pack use: mutation-gate: not run; hidden paths tried: AGENTS.md; rule docs opened: none\n" in run.stdout
    assert "  hidden files made, left out of the scored diff: AGENTS.md\n" in run.stdout


def test_the_agent_container_mounts_only_the_cli_and_has_no_network_but_its_own(run_ticket):
    run_ticket(FIX, DONE)
    calls = run_ticket.docker_calls()
    agent = next(call for call in calls if call.startswith("run -d"))
    assert re.findall(r"(?:-v|--volume|--mount)[ =](\S+)", agent) == [f"{run_ticket.cache}/claude-2.1.358:/usr/local/bin/claude:ro"]
    network, = re.findall(r"--network[ =](\S+)", agent)
    copied_in = [call for call in calls if call.startswith("cp ") and re.search(r"-agent:\S+$", call)]
    assert len(copied_in) == 1 and re.search(r"/clone/\. \S+-agent:/tmp/work$", copied_in[0])
    assert any(re.match(rf"exec -i -w /tmp/work {network}-agent python3 - plain {_find_base(run_ticket)}\s", call) for call in calls)
    assert [call.split(" claude ")[0] for call in calls if " claude -p " in call] == [
        f"exec -i -w /tmp/work -e CLAUDE_CODE_OAUTH_TOKEN -e ANTHROPIC_CUSTOM_HEADERS=x-replay-caller: agent {network}-agent"
    ]
    assert f"network create --internal -o com.docker.network.bridge.gateway_mode_ipv4=isolated {network}" in calls
    assert [call for call in calls if call.startswith("network connect")] == [f"network connect bridge {network}-proxy"]
    assert f"rm -f -v {network}-agent {network}-pack {network}-proxy" in calls
    assert f"volume rm {network}-work {network}-socket" in calls
    assert f"network rm {network}" in calls


def test_a_script_container_left_on_the_network_is_caught(run_ticket):
    run_ticket(FIX, DONE)
    offline = [call for call in run_ticket.docker_calls() if call.startswith("run --rm ")]
    assert {"score", "withhold"} <= {word for call in offline for word in call.split()}
    assert [call for call in offline if " --network none " not in call] == []


def test_a_failed_probe_stops_the_run_before_any_model_call(run_ticket):
    run = run_ticket(FIX, DONE, PROBE_STATUS="1", REPLAY_API_URL="")
    assert run.returncode == 1
    assert any(" proxy 8080 https://api.anthropic.com " in call for call in run_ticket.docker_calls())
    assert "not isolated, so no model was called" in run.stderr
    assert not (run_ticket.root / "claude.jsonl").exists()


@pytest.mark.parametrize("change, message", [
    ({"ticket": "toy-9"}, "no such ticket: toy-9"),
    ({"arm": "leaner"}, "no such arm: leaner"),
])
def test_an_unknown_ticket_or_arm_is_refused(run_ticket, change, message):
    run = run_ticket(FIX, DONE, **change)
    assert run.returncode != 0
    assert message in run.stderr
    assert run.seen == []


def test_a_credential_file_others_can_read_is_refused(run_ticket):
    run_ticket.credential_file.chmod(0o640)
    run = run_ticket(FIX, DONE)
    assert run.returncode == 2
    assert "readable by its owner only" in run.stderr
    assert run.seen == []


@pytest.mark.parametrize("credential, content, status, message", [
    ("subscription", None, 2, "run: the oauth-token file is missing or empty"),
    ("subscription", "", 2, "run: the oauth-token file is missing or empty"),
    ("subscription", " \n", 2, "run: the oauth-token file is blank"),
    ("api-key", None, 2, "run: the api-key file is missing or empty"),
    ("api-key", "", 2, "run: the api-key file is missing or empty"),
    ("api-key", " \n", 1, "the API key file is blank"),
    ("password", "x", 2, "run: REPLAY_CREDENTIAL is subscription or api-key"),
])
def test_a_run_without_a_usable_credential_stops_before_any_model_call(run_ticket, credential, content, status, message):
    run_ticket.credential_file.unlink()
    if content is not None:
        run_ticket.credential_file.write_text(content)
        run_ticket.credential_file.chmod(0o600)
    run = run_ticket(FIX, DONE, REPLAY_CREDENTIAL=credential)
    assert run.returncode == status
    assert message in run.stderr
    assert run.seen == []


def test_each_credential_has_its_own_file_under_the_users_config(run_ticket, tmp_path):
    folder = tmp_path / ".config" / "agent-sdlc-replay"
    folder.mkdir(parents=True)
    (folder / "oauth-token").write_text("login-from-home")
    (folder / "oauth-token").chmod(0o600)
    settings = {"HOME": str(tmp_path), "REPLAY_CREDENTIAL_FILE": ""}
    run = run_ticket(FIX, DONE, **settings)
    assert _headers(run.seen[0])["authorization"] == "Bearer login-from-home"
    assert "the api-key file is missing or empty" in run_ticket(FIX, DONE, REPLAY_CREDENTIAL="api-key", **settings).stderr


def test_a_cli_that_does_not_match_its_pinned_checksum_is_refused(run_ticket):
    (run_ticket.cache / "claude-2.1.358").write_text("another build")
    run = run_ticket(FIX, DONE)
    assert run.returncode != 0
    assert "claude-2.1.358: FAILED" in run.stdout + run.stderr
    assert run.seen == []


def test_the_clone_holds_one_commit_without_a_parent_and_no_object_with_the_hidden_text(run_ticket):
    run_ticket(FIX, DONE)
    clone = next(run_ticket.cache.glob("runs/*/clone"))
    head = _git(clone, "rev-parse", "HEAD")
    assert _git(clone, "rev-list", "--all", "--parents") == head
    stored = _git(clone, "cat-file", "--batch-all-objects", "--batch-check=%(objectname)").splitlines()
    assert sorted(stored) == sorted(_git(clone, "rev-list", "--objects", "--no-object-names", head).splitlines())
    text = "".join(_git(clone, "cat-file", "-p", name) for name in stored)
    assert [name for name in HIDDEN_FILES if f"See {name}." in text] == []
    assert _git(clone, "ls-files").splitlines() == [path.relative_to(clone).as_posix() for path in sorted(clone.rglob("*"))
                                                    if path.is_file() and ".git" not in path.parts] == list(KEPT_FILES)
    assert _git(clone, "for-each-ref", "--format=%(refname)") == "refs/heads/main"
    assert _git(clone, "remote") == _git(clone, "status", "--porcelain") == ""
    assert not (clone / ".git" / "FETCH_HEAD").exists()


def _tokens(**counts: int) -> dict[str, int]:
    return {kind: counts.get(kind, 0) for kind in ("input", "cache_write_5m", "cache_write_1h", "cache_read", "output")}


@pytest.fixture
def prices():
    return arm.load_toml("pins.toml")["prices"]


@pytest.mark.parametrize("model, tokens, cost", [
    ("claude-opus-5-6", _tokens(input=1_000_000), "4.000000"),
    ("claude-opus-5-6", _tokens(cache_write_5m=1_000_000), "5.000000"),
    ("claude-opus-5-6", _tokens(cache_write_1h=1_000_000), "8.000000"),
    ("claude-opus-5-6", _tokens(cache_read=1_000_000), "0.200000"),
    ("claude-opus-5-6", _tokens(output=1_000_000), "20.000000"),
    ("claude-haiku-5-5", _tokens(input=60_000, cache_read=40_000, output=1_000_000), "0.506400"),
    ("claude-haiku-5-5", _tokens(input=60_000, cache_read=40_001), "0.032000"),
    ("claude-haiku-5-5", _tokens(cache_write_5m=40_000, cache_write_1h=60_000), "0.017000"),
    ("claude-haiku-5-5", _tokens(cache_write_5m=1_000_000), "0.625000"),
    ("claude-haiku-5-5", _tokens(cache_write_1h=1_000_000), "1.000000"),
    ("claude-haiku-5-5", _tokens(input=200_000, output=1_000_000), "2.600000"),
])
def test_each_token_type_is_charged_at_its_list_price(prices, model, tokens, cost):
    lines = arm.render_costs([{"outcome": "answered", "calls": [{"model": model, "tokens": tokens}]}], prices)
    assert lines[0].endswith(f", ${cost}")


def test_two_short_prompts_are_not_charged_as_one_long_one(prices):
    call = {"model": "claude-haiku-5-5", "tokens": _tokens(input=60_000)}
    assert arm.render_costs([{"outcome": "answered", "calls": [call, call]}], prices)[0].endswith(", $0.012000")


def test_each_model_has_its_own_line_and_one_without_a_price_is_named_not_free(prices):
    calls = [{"model": model, "tokens": _tokens(output=1_000_000)} for model in ("claude-sonnet-5-6", "claude-new", "claude-opus-5-6")]
    lines = arm.render_costs([{"outcome": "answered", "calls": calls[:2]}, {"outcome": "answered", "calls": calls[2:]}], prices)
    zeros = "input 0, cache_write_5m 0, cache_write_1h 0, cache_read 0, output 1000000"
    assert lines[:3] == [
        f"claude-new: 1 calls, {zeros}, no price recorded",
        f"claude-opus-5-6: 1 calls, {zeros}, $20.000000",
        f"claude-sonnet-5-6: 1 calls, {zeros}, $10.000000",
    ]
    assert lines[3].startswith("total: 3000000 tokens, $30.000000 without claude-new (list prices of ")


def test_a_repo_rule_in_the_first_request_is_named_by_its_file(tmp_path):
    rule, short = 'Say "hello" in every greeting, never "hi".', "x" * 39
    files = {"AGENTS.md": f"# Rules\n{rule}\n", "CLAUDE.md": f"{short}\n", ".claude/rules/voice.md": f"{'y' * 40}\n",
             ".claude/note.txt": f"{'y' * 40}\n", "rules/tone.md": f"{'z' * 40}\n"}
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    _git(tmp_path, "init", "-q")
    start = _commit(tmp_path, "")
    pack_rules = tmp_path / "pack-rules"
    pack_rules.mkdir()
    (pack_rules / "voice.md").write_text(PACK_RULE)
    (tmp_path / "AGENTS.md").write_text("")
    _commit(tmp_path, "later")
    assert arm.list_loaded_rules({"system": [{"text": f"{rule} {short}"}]}, tmp_path, start, pack_rules) == ["AGENTS.md"]
    assert arm.list_loaded_rules({"messages": ["y" * 40, "z" * 40]}, tmp_path, start, pack_rules) == [".claude/rules/voice.md", "rules/tone.md"]
    assert arm.list_loaded_rules({"messages": [rule[1:], rule[:-1]]}, tmp_path, start, pack_rules) == []
    assert arm.list_loaded_rules({"messages": [PACK_RULE]}, tmp_path, start, pack_rules) == ["pack rules/voice.md"]


def _write_tool_calls(run, *calls):
    lines = [{"type": "assistant", "message": {"content": [{"type": "text", "text": "cat AGENTS.md"}, {"type": "tool_use", "input": call}]}}
             for call in calls]
    (run / "turn-1.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))


@pytest.mark.parametrize("command, uses", [
    ("mutation-gate --staged", "1 x --staged"),
    ("cd x && timeout 590 python3 bin/mutation-gate --staged; bin/mutation-gate rules check", "1 x --staged, 1 x rules"),
    ("for n in a; do A=1 mutation-gate vocabulary lookup $n; done\nmutation-gate vocabulary lookup b", "2 x vocabulary"),
    ("python3 -m mutation_gate.cli --staged", "1 x --staged"),
    ("grep -rn mutation-gate docs; which mutation-gate docker; cat bin/mutation-gate", "not run"),
])
def test_the_report_counts_each_mutation_gate_subcommand_the_agent_ran(tmp_path, command, uses):
    _write_tool_calls(tmp_path, {"command": command})
    assert arm.render_pack_use(tmp_path) == f"pack use: mutation-gate: {uses}; hidden paths tried: none; rule docs opened: none"


@pytest.mark.parametrize("call, tried", [
    ({"command": "ls -a && cat CLAUDE.md AGENTS.md"}, "AGENTS.md, CLAUDE.md"),
    ({"command": "git show HEAD:AGENTS.md"}, "AGENTS.md"),
    ({"command": "ls ./rules/ '.claude/rules'"}, ".claude/rules, rules"),
    ({"command": "git status --short; ls rules 2>&1"}, "rules"),
    ({"command": "ls docs rules; cat x"}, "rules"),
    ({"command": "ls docs; mutation-gate-x rules check"}, "none"),
    ({"file_path": "/tmp/work/rules/voice.md"}, "rules"),
    ({"path": "/tmp/work/.claude/rules"}, ".claude/rules"),
    ({"file_path": "/tmp/work/docs/rules/voice.md"}, "none"),
    ({"file_path": "/tmp/work/a.py", "new_string": "AGENTS.md"}, "none"),
    ({"command": "git commit -m 'Check the rules'; cat AGENTS.md.bak skills/AGENTS.md"}, "none"),
])
def test_the_report_names_each_hidden_path_a_tool_call_went_for(tmp_path, call, tried):
    _write_tool_calls(tmp_path, call)
    assert arm.render_pack_use(tmp_path) == f"pack use: mutation-gate: not run; hidden paths tried: {tried}; rule docs opened: none"


def test_added_plugins_and_mcp_servers_are_shown_and_builtin_ones_are_not(toy, tmp_path):
    (tmp_path / "proxy").mkdir()
    (tmp_path / "proxy" / "first-request.json").write_text("{}")
    started = {"subtype": "init", "mcp_servers": [{"name": "search"}],
               "plugins": [{"name": "stock", "source": "stock" "@builtin"}, {"name": "pack", "source": "pack" "@market"}]}
    (tmp_path / "turn-1.jsonl").write_text(f"warning\n{json.dumps(started)}\n")
    assert arm.render_context(tmp_path, toy.upstream, toy.start) == [
        "first request: effort: none; tools: none; rules: none; MCP servers: search; added plugins: pack"
    ]


@pytest.fixture
def scored(toy, monkeypatch, capsys):
    """Scores a run folder written by hand, in this process."""
    monkeypatch.setattr(arm, "HERE", toy.here)
    monkeypatch.setattr(harness, "HERE", toy.here)
    folder = toy.root / "run"
    (folder / "proxy").mkdir(parents=True)

    def score(source="print('hello')\n", usage=(), answer=None, extra_file="", status=0):
        (toy.upstream / "greet.py").write_text(source)
        if extra_file:
            (toy.upstream / "conftest.py").write_text(extra_file)
            _git(toy.upstream, "add", "conftest.py")
        (folder / "agent.patch").write_text(_git(toy.upstream, "diff", toy.start) + "\n" if source or extra_file else "")
        (folder / "proxy" / "usage.jsonl").write_text("".join(json.dumps(entry) + "\n" for entry in usage))
        if answer:
            (folder / "turn-1.jsonl").write_text(json.dumps({"type": "result", **answer}) + "\n" + '{"type": "system"}\n')
        assert arm.main(["score", "toy-1", "plain", str(toy.upstream), str(folder), "sha256:cafe", "api-key"]) == status
        return capsys.readouterr().out

    score.folder, score.toy = folder, toy
    return score


def _answered(model="claude-sonnet-5-6", **counts):
    return {"outcome": "answered", "calls": [{"model": model, "tokens": _tokens(**counts)}], "caller": "agent"}


def test_a_scored_run_prints_its_result_pins_cost_and_context(scored):
    (scored.folder / "proxy" / "first-request.json").write_text(json.dumps(
        {"tools": [{"name": "Bash"}, {"name": "Edit"}], "system": f"{REPO_RULE} See rules/voice.md."}))
    failed = {"outcome": "failed", "calls": [], "reason": "HTTP 529"}
    lines = scored(usage=[_answered(input=500_000), failed, failed], answer={"is_error": False, "result": "ok"}).splitlines()
    assert lines == [
        "toy-1 plain: solved (1 passed)",
        "  pins: claude-sonnet-5-6, effort medium, Claude Code 2.1.358, image sha256:cafe, credential api-key",
        "  claude-sonnet-5-6: 1 calls, input 500000, cache_write_5m 0, cache_write_1h 0, cache_read 0, output 0, $1.000000",
        "  total: 500000 tokens, $1.000000 (list prices of 2026-12-28, https://platform.claude.com/docs/en/about-claude/pricing)",
        "  requests: 1 answered, 2 failed",
        "    2 x HTTP 529",
        "  calls by: agent 1 (500000 tokens)",
        "  fixed reply: not sent",
        "  agent ended: normally",
        "  first request: effort: none; tools: Bash, Edit; rules: rules/voice.md; MCP servers: none; added plugins: none",
        "  pack use: mutation-gate: not run; hidden paths tried: none; rule docs opened: none",
        "  pack ran: nothing",
    ]


def test_a_run_with_no_calls_and_no_answer_says_so(scored):
    (scored.folder / "turn-2.jsonl").write_text("")
    out = scored()
    assert "  total: 0 tokens, $0.000000 (" in out
    assert "  requests: none\n  calls by: none\n  fixed reply: sent\n  agent ended: with an error\n  first request: none reached the API\n  pack use: " in out


@pytest.mark.parametrize("change, outcome", [
    ({"source": "print('hi')\n"}, "not solved (1 failed)"),
    ({"extra_file": "raise SystemExit(9)\n"}, "not solved (pytest wrote no report on "),
    ({"usage": [{"outcome": "capped", "calls": [], "reason": "token cap reached"}]}, "not solved (token cap reached; 1 passed)"),
])
def test_a_broken_wrong_or_capped_run_is_not_solved(scored, change, outcome):
    assert scored(**change).startswith(f"toy-1 plain: {outcome}")


@pytest.mark.parametrize("second_test, outcome", [
    ("def test_more(): assert False\n", "not solved (1 failed, 1 passed)"),
    ("import pytest\ndef test_more(): pytest.skip('no board')\n", "not solved (1 passed, 1 skipped)"),
    ("def test_more(): pass\n", "solved (2 passed)"),
])
def test_solved_means_every_hidden_test_passed(scored, second_test, outcome):
    hidden = scored.toy.here / "hidden_tests" / "toy" / "test_1.py"
    hidden.write_text(GREETS + second_test)
    assert scored().startswith(f"toy-1 plain: {outcome}\n")


def test_a_solved_ticket_is_still_not_scored_after_a_limit(scored):
    out = scored(usage=[{"outcome": "limited", "calls": [], "reason": "HTTP 429"}], status=3)
    assert out.startswith("toy-1 plain: infrastructure failure (")
    assert "  requests: 1 limited\n    1 x HTTP 429\n" in out


def test_the_login_is_removed_from_read_only_files_too_and_links_are_left_alone(tmp_path, capsys):
    run, secret_file, outside = tmp_path / "run", tmp_path / "token", tmp_path / "outside"
    run.mkdir()
    for path in (run / "log", outside):
        path.write_text(f"a {SECRET} b {SECRET}")
        path.chmod(0o400)
    (run / "clean").write_text("nothing here")
    (run / "link").symlink_to(outside)
    secret_file.write_text(f"{SECRET}\n")
    assert arm.main(["withhold", str(run), str(secret_file)]) == 0
    assert capsys.readouterr().out == "the credential was removed from 1 file(s) of the run folder\n"
    assert (run / "log").read_text() == "a [credential withheld] b [credential withheld]"
    assert (outside.read_text(), (run / "clean").read_text()) == (f"a {SECRET} b {SECRET}", "nothing here")
    assert arm.main(["withhold", str(run), str(secret_file)]) == 0
    assert capsys.readouterr().out == ""


def test_a_blank_credential_file_changes_nothing(tmp_path):
    (tmp_path / "log").write_text("text")
    (tmp_path / "token").write_text("\n")
    assert arm.withhold_credential(tmp_path, tmp_path / "token") == 0
    assert (tmp_path / "log").read_text() == "text"


def test_a_call_that_was_cut_short_is_charged(scored):
    out = scored(usage=[{**_answered(input=500_000), "outcome": "cut short"}])
    assert "  total: 500000 tokens, $1.000000 (" in out
    assert "  requests: 1 cut short\n  calls by: agent 1 (500000 tokens)\n" in out


def test_a_run_with_an_empty_diff_is_scored_on_the_start_commit(scored):
    (scored.folder / "agent.patch").write_text("")
    assert arm.score_run("toy-1", "plain", scored.toy.upstream, scored.folder, "i", "api-key")[0] == "toy-1 plain: not solved (1 failed)"


@pytest.mark.parametrize("head, answer, usage, wanted", [
    ("start", "Done.", [], "yes"),
    ("later", "Done.", [], "no"),
    ("later", "Shall I go on? \n", [], "yes"),
    ("later", None, [], "no"),
    ("start", "Done.", [{"outcome": "capped", "calls": []}], "no"),
    ("start", "Done.", [{"outcome": "limited", "calls": []}], "no"),
])
def test_the_fixed_reply_is_wanted_after_a_question_or_without_a_commit_unless_capped(tmp_path, capsys, head, answer, usage, wanted):
    (tmp_path / "proxy").mkdir()
    (tmp_path / "proxy" / "usage.jsonl").write_text("".join(json.dumps(entry) + "\n" for entry in usage))
    (tmp_path / "turn-1.jsonl").write_text(json.dumps({"type": "result", "result": answer}) + "\n")
    assert arm.main(["wants-reply", str(tmp_path), "start", head]) == 0
    assert capsys.readouterr().out == f"{wanted}\n"


def test_the_plan_names_the_repo_the_model_of_the_tickets_label_and_the_pins(scored, capsys):
    assert arm.main(["plan", "toy-1", "plain"]) == 0
    pins = arm.load_toml("pins.toml")["claude_code"]
    toy = scored.toy
    assert capsys.readouterr().out == f"toy {toy.upstream} toy-image {toy.start} claude-sonnet-5-6 medium 2.1.358 {pins['sha256']} agent-sdlc {toy.pack} {_git(toy.pack, 'rev-parse', 'HEAD')}\n"
    listing = toy.here / "tickets.toml"
    listing.write_text(listing.read_text().replace('model = "sonnet"', 'model = "opus"'))
    assert arm.main(["plan", "toy-1", "plain"]) == 0
    assert " claude-opus-5-6 medium " in capsys.readouterr().out


def test_the_prompt_is_the_ticket_text_and_a_commit_instruction(scored, capsys):
    assert arm.main(["prompt", "toy-1", "plain"]) == 0
    assert capsys.readouterr().out == "Greet with hello\n\nAcceptance: hello is printed.\n\nCommit your work when you are finished.\n"


def test_an_unlisted_ticket_ends_the_command(scored):
    with pytest.raises(SystemExit, match="no such ticket: toy-9"):
        arm.main(["plan", "toy-9", "plain"])


def test_a_cut_clone_forgets_the_repo_it_came_from_and_its_other_commits(scored, capsys):
    toy, clone = scored.toy, scored.toy.root / "cut"
    assert arm.main(["cut", "toy-1", "plain", str(toy.upstream), str(clone), str(toy.pack)]) == 0
    blobs = [_git(toy.upstream, "rev-parse", f"{toy.start}:{name}") for name in HIDDEN_FILES]
    base, *printed = capsys.readouterr().out.split()
    assert _git(clone, "log", "--format=%H %an %ae %s") == f"{base} agent agent start"
    assert sorted(printed) == sorted(blobs)
    for name in (toy.start, toy.fix, *blobs):
        assert subprocess.run(["git", "cat-file", "-e", name], cwd=clone, capture_output=True).returncode != 0
    assert not [path for path in clone.rglob("*") if path.is_file() and str(toy.upstream).encode() in path.read_bytes()]


def test_the_row_of_a_run_says_it_opened_a_rule_document(run_ticket):
    read = {"tool": "Bash", "input": {"command": "cat CONTRIBUTING.md || true"}}
    assert "; rule docs opened: CONTRIBUTING.md\n" in run_ticket(read, FIX, DONE).stdout


@pytest.mark.parametrize("tool, call, opened", [
    ("Bash", {"command": "cat CONTRIBUTING.md docs/rules.md"}, "CONTRIBUTING.md, docs/rules.md"),
    ("Bash", {"command": "sed -n 1,9p ./docs/rules.md; git show HEAD:CONTRIBUTING.md"}, "CONTRIBUTING.md, docs/rules.md"),
    ("Bash", {"command": "wc -l </tmp/work/docs/rules.md"}, "docs/rules.md"),
    ("Read", {"file_path": "/tmp/work/docs/rules.md"}, "docs/rules.md"),
    ("Read", {"file_path": "/tmp/work/CONTRIBUTING.md"}, "CONTRIBUTING.md"),
    ("Bash", {"command": "grep -r gate docs; cat docs/*.md"}, "none"),
    ("Bash", {"command": "cat docs/rules/voice.md skills/CONTRIBUTING.md CONTRIBUTING.md.bak docs/rules.mdx"}, "none"),
    ("Edit", {"file_path": "/tmp/work/CONTRIBUTING.md"}, "none"),
    ("Read", {"file_path": "/tmp/work/a.py", "command": "cat CONTRIBUTING.md"}, "none"),
])
def test_only_a_read_or_bash_call_that_names_a_rule_document_opens_it(tmp_path, tool, call, opened):
    line = {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": tool, "input": call}]}}
    (tmp_path / "turn-1.jsonl").write_text(json.dumps(line) + "\n")
    assert arm.render_pack_use(tmp_path).endswith(f"; rule docs opened: {opened}")


FAILS_FOR_WANT_OF_RULES = "Some of the repo's tests fail before any change because the rule files are missing."


def test_plain_is_told_that_tests_fail_for_want_of_the_rule_files_where_the_repo_has_such_tests(run_ticket, toy):
    listing = toy.here / "tickets.toml"
    listing.write_text(listing.read_text().replace('image = "toy-image"', 'image = "toy-image"\ntests_read_rule_files = true'))
    run = run_ticket(FIX, DONE)
    assert run.seen[0]["body"]["messages"] == [{"role": "user", "content": (
        f"Greet with hello\n\nAcceptance: hello is printed.\n\n{FAILS_FOR_WANT_OF_RULES}\n\nCommit your work when you are finished.\n")}]


@pytest.mark.parametrize("ticket, is_told", [("agent-sdlc-607", True), ("agent-sdlc-486", True), ("course-366", False)])
def test_plain_is_told_about_failing_tests_only_for_the_repo_where_it_is_true(ticket, is_told):
    text = arm.load_ticket(ticket)[0]["text"].strip()
    note = f"{FAILS_FOR_WANT_OF_RULES}\n\n" if is_told else ""
    assert arm.render_prompt(ticket, "plain") == f"{text}\n\n{note}Commit your work when you are finished."


def test_an_api_that_fails_until_the_agent_gives_up_is_an_infrastructure_failure_and_gets_no_reply(run_ticket):
    run = run_ticket(LOOK, {"status": 529})
    assert run.returncode == 3, run.stdout
    assert "toy-1 plain: infrastructure failure (the API failed until the agent gave up, so the ticket is not scored)\n" in run.stdout
    assert len(run_ticket.claude_calls()) == 1


def _failed(reason):
    return {"outcome": "failed", "calls": [], "reason": reason}


@pytest.mark.parametrize("usage, is_error, verdict", [
    ([_failed("HTTP 500")], True, "infrastructure failure"),
    ([_failed("ConnectionRefusedError")], True, "infrastructure failure"),
    ([{"outcome": "cut short", "calls": []}], True, "infrastructure failure"),
    ([_failed("HTTP 400")], True, "solved"),
    ([_failed("HTTP 529"), {"outcome": "answered", "calls": [], "caller": "agent"}], True, "solved"),
    ([_failed("HTTP 529")], False, "solved"),
    ([_failed("HTTP 529")], None, "solved"),
])
def test_only_an_api_failure_that_ended_the_agent_takes_the_run_out_of_the_score(scored, usage, is_error, verdict):
    status = 3 if verdict == "infrastructure failure" else 0
    out = scored(usage=usage, answer=None if is_error is None else {"is_error": is_error, "result": "x"}, status=status)
    assert out.startswith(f"toy-1 plain: {verdict} (")


def test_the_row_names_only_the_files_under_a_hidden_path_as_left_out(scored):
    (scored.folder / "committed").write_text("AGENTS.md\0docs/rules/a.md\0rules/a.md\0rulesets.py\0skills/AGENTS.md\0")
    assert "\n  hidden files made, left out of the scored diff: AGENTS.md, rules/a.md\n" in scored()


def test_a_current_agents_edit_to_a_rule_file_stays_in_the_scored_diff(run_ticket):
    edit = {"tool": "Bash", "input": {"command": "echo mine >> AGENTS.md && git commit -qam rules"}}
    run = run_ticket(edit, DONE, arm="current-without-adversary")
    assert "+mine\n" in next(run_ticket.cache.glob("runs/*/agent.patch")).read_text()
    assert "left out of the scored diff" not in run.stdout
