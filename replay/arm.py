"""The steps of run.sh that need no network: cut the clone, word the prompt, decide on the fixed reply,
and score the agent's committed diff in a container the agent never saw."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from collections import Counter, defaultdict
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

from probe import HIDDEN_PATHS
from replay import HERE, render_counts, run_tests

ARMS_ON_CURRENT_PACK = ("current", "current-without-adversary")
ARMS_WITH_GATE = (*ARMS_ON_CURRENT_PACK, "lean")
CONFIG_NAME = ".mutation-gate.toml"
VERIFY_SKILL = "skills/verify-generated-diff"
PRE_COMMIT_HOOK = "#!/bin/sh\nexec mutation-gate --staged\n"
VERIFY_LOG = "turn-3-verify.jsonl"

COMMIT_INSTRUCTION = "Commit your work when you are finished."
TESTS_FAIL_FACT = "Some of the repo's tests fail before any change because the rule files are missing."
TOKENS_PER_PRICE = 1_000_000
SHORTEST_TELLING_RULE = 40
LIMITED_EXIT_STATUS = 3
GATE_COMMAND = re.compile(
    r"(?:^|[;&|(]|\b(?:if|then|do)\s)\s*(?:\w+=\S*\s+)*(?:(?:env|exec|sh|python3?|timeout\s+\S+)\s+)*"
    r"(?:(?:\S*/)?mutation-gate|-m\s+mutation_gate(?:\.cli)?)[ \t]+([\w-]+)", re.MULTILINE)
HIDDEN_PATH = re.compile(r"(?:^|[\s'\":=(])(?:\./|/tmp/work/)?(AGENTS\.md|CLAUDE\.md|\.claude/rules|rules(?=/))(?![\w.-])")
LISTED_RULES = re.compile(r"\b(?:ls|find|tree|cd)\b[^;&|\n]*\s(rules)(?=[\s;&|)]|$)")
RULE_DOC = re.compile(r"(?:^|[\s'\":=(<])(?:\./|/tmp/work/)?(docs/rules\.md|CONTRIBUTING\.md)(?![\w.-])")
OPENING_FIELDS = {"Bash": "command", "Read": "file_path"}


def load_toml(name: str) -> dict:
    return tomllib.loads((HERE / name).read_text(), parse_float=Decimal)


def load_ticket(ticket_id: str) -> tuple[dict, dict]:
    listing = load_toml("tickets.toml")
    ticket = next((ticket for ticket in listing["ticket"] if ticket["id"] == ticket_id), None)
    if ticket is None:
        sys.exit(f"replay: no such ticket: {ticket_id}")
    return ticket, listing["repos"][ticket["repo"]]


def render_plan(ticket_id: str, arm: str) -> str:
    ticket, repo = load_ticket(ticket_id)
    pins = load_toml("pins.toml")
    pack = pins["pack"]
    model = pins["reviewer"] if arm == "review" else ticket["model"]
    return " ".join([
        ticket["repo"], repo["url"], repo["image"], ticket["start"], pins["models"][model],
        pins["effort"], pins["claude_code"]["version"], pins["claude_code"]["sha256"],
        pack["repo"], load_toml("tickets.toml")["repos"][pack["repo"]]["url"], pack["commit"],
    ])


def render_prompt(ticket_id: str, arm: str) -> str:
    ticket, repo = load_ticket(ticket_id)
    text = ticket["text"].strip()
    if arm == "plain":
        facts = [TESTS_FAIL_FACT] if repo.get("tests_read_rule_files") else []
        return "\n\n".join([text, *facts, COMMIT_INSTRUCTION])
    if arm == "lean":
        return fill_template("lean", text=text, recipe=load_prompt(f"recipe-{ticket['repo']}"), commit=COMMIT_INSTRUCTION)
    return fill_template("current", text=text, commit=COMMIT_INSTRUCTION)


def load_prompt(name: str) -> str:
    return (HERE / "prompts" / f"{name}.txt").read_text().strip()


def fill_template(name: str, **values: str) -> str:
    return re.sub(r"\{(\w+)\}", lambda found: values[found[1]], load_prompt(name))


def run_git(folder: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=folder, check=True, stdout=subprocess.PIPE, text=True).stdout.strip()


def cut_clone(start: str, mirror: Path, clone: Path, hidden: Sequence[str] = HIDDEN_PATHS,
              config: Path | None = None, pack: Path | None = None) -> str:
    """The commit is made in a scratch repo, because a fetch by commit id copies only what that commit
    reaches: the hidden files and the history stay behind. FETCH_HEAD would name the scratch repo."""
    clone.mkdir()
    with tempfile.TemporaryDirectory() as name:
        scratch = Path(name)
        for folder in (scratch, clone):
            run_git(folder, "init", "-q", "-b", "main")
            run_git(folder, "config", "user.name", "agent")
            run_git(folder, "config", "user.email", "agent")
        run_git(scratch, "fetch", "-q", "--no-tags", str(mirror), start)
        run_git(scratch, "read-tree", start)
        if hidden:
            run_git(scratch, "rm", "-q", "-r", "--cached", "--ignore-unmatch", "--", *hidden)
        if config:
            add_gate_config(scratch, config, pack)
        base = run_git(scratch, "commit-tree", "-m", "start", run_git(scratch, "write-tree"))
        run_git(clone, "fetch", "-q", str(scratch), base)
    run_git(clone, "reset", "-q", "--hard", base)
    (clone / ".git" / "FETCH_HEAD").unlink()
    return base


def add_gate_config(scratch: Path, config: Path, pack: Path | None) -> None:
    """The scratch tree is empty: all it holds afterwards was added here, and all it lacks is no removal."""
    shutil.copy(config, scratch / CONFIG_NAME)
    if pack:
        subprocess.run([sys.executable, str(pack / "bin" / "mutation-gate"), "rules", "sync"],
                       cwd=scratch, check=True, stdout=subprocess.PIPE)
    run_git(scratch, "add", "--force", "--ignore-removal", "--", ".")


def cut_for_arm(ticket_id: str, arm: str, mirror: Path, clone: Path, pack: Path) -> str:
    """A repo without a gate config gets one, and in Current the rules too, as the pack's setup does."""
    ticket, _ = load_ticket(ticket_id)
    start, is_current = ticket["start"], arm in ARMS_ON_CURRENT_PACK
    hidden = () if is_current else HIDDEN_PATHS
    has_config = bool(run_git(mirror, "ls-tree", "--name-only", start, "--", CONFIG_NAME))
    config = None if has_config or arm not in ARMS_WITH_GATE else HERE / "gate_configs" / f"{ticket['repo']}.toml"
    base = cut_clone(start, mirror, clone, hidden, config, pack if is_current else None)
    not_scored = (*([CONFIG_NAME] if config else []), *(HIDDEN_PATHS if config or hidden else []))
    (clone.parent / "not-scored").write_text("".join(f":(exclude){path}\n" for path in not_scored))
    return " ".join([base, *(list_hidden_blobs(start, mirror) if hidden else [])])


def equip_arm(ticket_id: str, arm: str, mirror: Path, run: Path) -> None:
    """The agent's container gets the plugin folder and the git hook; the pack's container gets the rest."""
    ticket, _ = load_ticket(ticket_id)
    pack, plugin, hook = run / "pack", run / "plugin", run / "clone" / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(PRE_COMMIT_HOOK)
    hook.chmod(0o755)
    rule_files = pack / "rule_files"
    rule_files.mkdir()
    if arm not in ARMS_ON_CURRENT_PACK:
        for name in run_git(mirror, "ls-tree", "-r", "--name-only", ticket["start"], "--", *HIDDEN_PATHS).splitlines():
            (rule_files / name).parent.mkdir(parents=True, exist_ok=True)
            (rule_files / name).write_text(run_git(mirror, "show", f"{ticket['start']}:{name}") + "\n")
    title, _, body = ticket["text"].strip().partition("\n")
    model = load_toml("pins.toml")["models"][ticket["model"]]
    (pack / "issue.json").write_text(json.dumps({"title": title, "body": body.strip(), "labels": [{"name": f"model:{model}"}]}))
    write_plugin(pack / "tree", plugin, has_skill=arm in ARMS_ON_CURRENT_PACK)


def write_plugin(tree: Path, plugin: Path, has_skill: bool) -> None:
    """One relayed hook per event: the pack's own list of hooks would name the fix of a ticket that added one."""
    for folder in (plugin / ".claude-plugin", plugin / "hooks"):
        folder.mkdir(parents=True)
    manifest = json.loads((tree / ".claude-plugin" / "plugin.json").read_text())
    (plugin / ".claude-plugin" / "plugin.json").write_text(json.dumps({key: manifest[key] for key in ("name", "version")}))
    events = json.loads((tree / "hooks" / "hooks.json").read_text())["hooks"]
    relayed = {
        event: [{"hooks": [{"type": "command", "command": f"python3 ${{CLAUDE_PLUGIN_ROOT}}/relay.py {event}"}]}]
        for event in events
    }
    (plugin / "hooks" / "hooks.json").write_text(json.dumps({"hooks": relayed}))
    shutil.copy(HERE / "pack" / "relay.py", plugin)
    if has_skill:
        shutil.copytree(tree / VERIFY_SKILL, plugin / VERIFY_SKILL)


def list_hidden_blobs(start: str, mirror: Path) -> list[str]:
    return run_git(mirror, "ls-tree", "-r", "--object-only", start, "--", *HIDDEN_PATHS).splitlines()


def read_log(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.startswith("{")]


def read_turns(run: Path) -> list[dict]:
    return [line for turn in sorted(run.glob("turn-*.jsonl")) for line in read_log(turn)]


def read_answer(lines: list[dict]) -> dict:
    return next((line for line in reversed(lines) if line.get("type") == "result"), {})


def read_last_answer(run: Path) -> dict:
    return read_answer(read_turns(run))


def has_api_outage(run: Path) -> bool:
    """Only a failure that ended the agent counts: one it retried past, or met in a finished turn, cost it nothing."""
    entries = read_log(run / "proxy" / "usage.jsonl")
    if not entries or not read_last_answer(run).get("is_error"):
        return False
    last = entries[-1]
    return last["outcome"] == "cut short" or (last["outcome"] == "failed" and not last["reason"].startswith("HTTP 4"))


def is_cut_off(run: Path) -> bool:
    return has_outcome(run, "capped") or has_outcome(run, "limited") or has_api_outage(run)


def render_verify_prompt(ticket_id: str, run: Path, base: str, head: str) -> str:
    if is_cut_off(run) or head == base:
        return ""
    return fill_template("verify", base=base, text=load_ticket(ticket_id)[0]["text"].strip())


def render_findings_prompt(run: Path) -> str:
    answer = read_answer(read_log(run / VERIFY_LOG))
    if is_cut_off(run) or answer.get("is_error", True):
        return ""
    return fill_template("findings", report="\n\n".join([*answer.get("earlier_results", []), answer["result"]]))


def wants_reply(run: Path, start: str, head: str) -> bool:
    if is_cut_off(run):
        return False
    return head == start or (read_last_answer(run).get("result") or "").rstrip().endswith("?")


def has_outcome(run: Path, outcome: str) -> bool:
    return any(entry["outcome"] == outcome for entry in read_log(run / "proxy" / "usage.jsonl"))


def withhold_credential(run: Path, credential_file: Path) -> int:
    """The agent runs as the user Claude Code runs as, so it can read a login passed to Claude Code.
    Only the exact text is found: one the agent encoded or split would stay."""
    secret = credential_file.read_text().strip().encode()
    if not secret:
        return 0
    holders = [path for path in run.rglob("*") if path.is_file() and not path.is_symlink() and secret in path.read_bytes()]
    for path in holders:
        path.chmod(0o600)
        path.write_bytes(path.read_bytes().replace(secret, b"[credential withheld]"))
    return len(holders)


def price_call(tokens: dict[str, int], prices: dict) -> Decimal:
    prompt = sum(tokens.values()) - tokens["output"]
    if prompt > prices.get("long_prompt_over", prompt):
        prices = prices["long_prompt"]
    return sum((count * Decimal(prices[kind]) for kind, count in tokens.items()), Decimal(0)) / TOKENS_PER_PRICE


def render_costs(entries: list[dict], prices: dict) -> list[str]:
    calls_by_model = defaultdict(list)
    for entry in entries:
        for call in entry["calls"]:
            calls_by_model[call["model"]].append(call["tokens"])
    lines, spent, tokens_spent, unpriced = [], Decimal(0), 0, []
    for model, calls in sorted(calls_by_model.items()):
        totals = Counter()
        for tokens in calls:
            totals.update(tokens)
        tokens_spent += sum(totals.values())
        if model in prices["models"]:
            cost = sum(price_call(tokens, prices["models"][model]) for tokens in calls)
            spent += cost
            shown = f"${cost:.6f}"
        else:
            unpriced.append(model)
            shown = "no price recorded"
        counts = ", ".join(f"{kind} {count}" for kind, count in totals.items())
        lines.append(f"{model}: {len(calls)} calls, {counts}, {shown}")
    missing = f" without {', '.join(unpriced)}" if unpriced else ""
    lines.append(f"total: {tokens_spent} tokens, ${spent:.6f}{missing} (list prices of {prices['date']}, {prices['source']})")
    return lines


def list_loaded_rules(request: dict, mirror: Path, start: str, pack_rules: Path) -> list[str]:
    """The pack's rules count too: a repo that had none before the arm was set up has nothing else to find."""
    sent = json.dumps(request)
    names = run_git(mirror, "ls-tree", "-r", "--name-only", start, "--", *HIDDEN_PATHS, ".claude").splitlines()
    texts = {name: run_git(mirror, "show", f"{start}:{name}") for name in names if name.endswith(".md")}
    texts |= {f"pack rules/{path.name}": path.read_text() for path in sorted(pack_rules.glob("*.md"))}
    return [
        name for name, text in texts.items()
        if any(len(line) >= SHORTEST_TELLING_RULE and json.dumps(line)[1:-1] in sent for line in text.splitlines())
    ]


def render_callers(entries: list[dict]) -> str:
    calls, tokens = Counter(), Counter()
    for entry in entries:
        for call in entry["calls"]:
            calls[entry["caller"]] += 1
            tokens[entry["caller"]] += sum(call["tokens"].values())
    return f"calls by: {', '.join(f'{caller} {count} ({tokens[caller]} tokens)' for caller, count in calls.items()) or 'none'}"


def render_pack_calls(run: Path) -> str:
    """Written by the pack's own container, so it shows the hooks and the gate that ran, whoever started them."""
    statuses = defaultdict(Counter)
    for call in read_log(run / "pack" / "calls.jsonl"):
        statuses[" ".join([call["kind"], *call["args"][:1]])][call["status"]] += 1
    shown = (f"{name} {', '.join(f'{count} x exit {status}' for status, count in sorted(counts.items()))}"
             for name, counts in sorted(statuses.items()))
    return f"pack ran: {'; '.join(shown) or 'nothing'}"


def render_pack_use(run: Path) -> str:
    """A hidden path counts when a tool call names it, whether or not anything was there to open.
    Bare `rules` counts only when a command lists or enters it: elsewhere it is mostly a plain word."""
    blocks = [
        block for line in read_turns(run) if line.get("type") == "assistant"
        for block in line["message"]["content"] if block["type"] == "tool_use"
    ]
    calls = [block["input"] for block in blocks]
    gate_uses = Counter(use for call in calls for use in GATE_COMMAND.findall(call.get("command", "")))
    targets = [call[field] for call in calls for field in ("command", "file_path", "path") if field in call]
    hidden = sorted({path for target in targets for pattern in (HIDDEN_PATH, LISTED_RULES) for path in pattern.findall(target)})
    opened = sorted({
        path for block in blocks if block.get("name") in OPENING_FIELDS
        for path in RULE_DOC.findall(block["input"].get(OPENING_FIELDS[block["name"]], ""))
    })
    gate = ", ".join(f"{count} x {use}" for use, count in gate_uses.items())
    return (f"pack use: mutation-gate: {gate or 'not run'}; hidden paths tried: {', '.join(hidden) or 'none'}; "
            f"rule docs opened: {', '.join(opened) or 'none'}")


def is_under(path: str, names: Sequence[str]) -> bool:
    return any(path == name or path.startswith(f"{name}/") for name in names)


def render_left_out(arm: str, run: Path) -> list[str]:
    committed = run / "committed"
    if arm in ARMS_ON_CURRENT_PACK or not committed.exists():
        return []
    made = [path for path in committed.read_text().split("\0") if is_under(path, HIDDEN_PATHS)]
    return [f"hidden files made, left out of the scored diff: {', '.join(made)}"] if made else []


def render_context(run: Path, mirror: Path, start: str) -> list[str]:
    path = run / "proxy" / "first-request.json"
    if not path.exists():
        return ["first request: none reached the API"]
    request = json.loads(path.read_text())
    started = next((line for line in read_log(run / "turn-1.jsonl") if line.get("subtype") == "init"), {})
    plugins = [plugin["name"] for plugin in started.get("plugins", []) if not plugin["source"].endswith("@builtin")]
    found = {
        "effort": [request.get("output_config", {}).get("effort", "none")],
        "tools": [tool["name"] for tool in request.get("tools", [])],
        "rules": list_loaded_rules(request, mirror, start, run / "pack" / "tree" / "rules"),
        "MCP servers": [server["name"] for server in started.get("mcp_servers", [])],
        "added plugins": plugins,
    }
    return [f"first request: {'; '.join(f'{name}: {', '.join(values) or 'none'}' for name, values in found.items())}"]


def score_run(ticket_id: str, arm: str, mirror: Path, run: Path, image_id: str, credential: str) -> list[str]:
    ticket, repo = load_ticket(ticket_id)
    pins = load_toml("pins.toml")
    entries = read_log(run / "proxy" / "usage.jsonl")
    try:
        results = run_tests(ticket, repo["test_command"], ticket["start"], mirror, run / "agent.patch")
        outcome = render_counts(results)
    except (RuntimeError, subprocess.CalledProcessError) as error:
        results, outcome = {}, str(error)
    solved = bool(results) and all(result.status == "passed" for result in results.values())
    if has_outcome(run, "capped"):
        solved, outcome = False, f"token cap reached; {outcome}"
    verdict = "solved" if solved else "not solved"
    if has_outcome(run, "limited"):
        verdict, outcome = "infrastructure failure", "the account hit a rate or usage limit, so the ticket is not scored"
    elif has_api_outage(run):
        verdict, outcome = "infrastructure failure", "the API failed until the agent gave up, so the ticket is not scored"
    requests = Counter(entry["outcome"] for entry in entries)
    reasons = Counter(entry["reason"] for entry in entries if "reason" in entry)
    answer = read_last_answer(run)
    details = [
        f"pins: {pins['models'][ticket['model']]}, effort {pins['effort']}, "
        f"Claude Code {pins['claude_code']['version']}, image {image_id}, credential {credential}",
        *render_costs(entries, pins["prices"]),
        f"requests: {', '.join(f'{count} {name}' for name, count in requests.items()) or 'none'}",
        *(f"  {count} x {reason}" for reason, count in reasons.items()),
        render_callers(entries),
        f"fixed reply: {'sent' if (run / 'turn-2.jsonl').exists() else 'not sent'}",
        f"agent ended: {'with an error' if answer.get('is_error', True) else 'normally'}",
        *render_context(run, mirror, ticket["start"]),
        render_pack_use(run),
        *render_left_out(arm, run),
        render_pack_calls(run),
    ]
    return [f"{ticket_id} {arm}: {verdict} ({outcome})", *(f"  {line}" for line in details)]


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="arm")
    commands = parser.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("plan")
    plan.add_argument("id")
    plan.add_argument("arm")
    prompt = commands.add_parser("prompt")
    prompt.add_argument("id")
    prompt.add_argument("arm")
    cut = commands.add_parser("cut")
    equip = commands.add_parser("equip")
    for command in (cut, equip):
        command.add_argument("id")
        command.add_argument("arm")
        command.add_argument("mirror", type=Path)
    cut.add_argument("clone", type=Path)
    cut.add_argument("pack", type=Path)
    equip.add_argument("run", type=Path)
    verify = commands.add_parser("verify-prompt")
    verify.add_argument("id")
    verify.add_argument("run", type=Path)
    verify.add_argument("base")
    verify.add_argument("head")
    commands.add_parser("findings-prompt").add_argument("run", type=Path)
    reply = commands.add_parser("wants-reply")
    reply.add_argument("run", type=Path)
    reply.add_argument("start")
    reply.add_argument("head")
    score = commands.add_parser("score")
    score.add_argument("id")
    score.add_argument("arm")
    score.add_argument("mirror", type=Path)
    score.add_argument("run", type=Path)
    score.add_argument("image_id")
    score.add_argument("credential")
    withhold = commands.add_parser("withhold")
    withhold.add_argument("run", type=Path)
    withhold.add_argument("credential_file", type=Path)
    args = parser.parse_args(argv)
    if args.command == "plan":
        print(render_plan(args.id, args.arm))
    elif args.command == "prompt":
        print(render_prompt(args.id, args.arm))
    elif args.command == "cut":
        print(cut_for_arm(args.id, args.arm, args.mirror, args.clone, args.pack))
    elif args.command == "equip":
        equip_arm(args.id, args.arm, args.mirror, args.run)
    elif args.command == "verify-prompt":
        print(render_verify_prompt(args.id, args.run, args.base, args.head), end="")
    elif args.command == "findings-prompt":
        print(render_findings_prompt(args.run), end="")
    elif args.command == "wants-reply":
        print("yes" if wants_reply(args.run, args.start, args.head) else "no")
    elif args.command == "withhold":
        if count := withhold_credential(args.run, args.credential_file):
            print(f"the credential was removed from {count} file(s) of the run folder")
    else:
        print("\n".join(score_run(args.id, args.arm, args.mirror, args.run, args.image_id, args.credential)))
        return LIMITED_EXIT_STATUS if has_outcome(args.run, "limited") or has_api_outage(args.run) else 0
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
