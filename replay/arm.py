"""The steps of run.sh that need no network: cut the clone, word the prompt, decide on the fixed reply,
and score the agent's committed diff in a container the agent never saw."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
import tomllib
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

from probe import HIDDEN_PATHS
from replay import HERE, render_counts, run_tests

COMMIT_INSTRUCTION = "Commit your work when you are finished."
TOKENS_PER_PRICE = 1_000_000
SHORTEST_TELLING_RULE = 40
LIMITED_EXIT_STATUS = 3
GATE_COMMAND = re.compile(
    r"(?:^|[;&|(]|\b(?:if|then|do)\s)\s*(?:\w+=\S*\s+)*(?:(?:env|exec|sh|python3?|timeout\s+\S+)\s+)*"
    r"(?:(?:\S*/)?mutation-gate|-m\s+mutation_gate(?:\.cli)?)[ \t]+([\w-]+)", re.MULTILINE)
HIDDEN_PATH = re.compile(r"(?:^|[\s'\":=(])(?:\./|/tmp/work/)?(AGENTS\.md|CLAUDE\.md|\.claude/rules|rules(?=/))(?![\w.-])")
LISTED_RULES = re.compile(r"\b(?:ls|find|tree|cd)\b[^;&|\n]*\s(rules)(?=[\s;&|)]|$)")


def load_toml(name: str) -> dict:
    return tomllib.loads((HERE / name).read_text(), parse_float=Decimal)


def load_ticket(ticket_id: str) -> tuple[dict, dict]:
    listing = load_toml("tickets.toml")
    ticket = next((ticket for ticket in listing["ticket"] if ticket["id"] == ticket_id), None)
    if ticket is None:
        sys.exit(f"replay: no such ticket: {ticket_id}")
    return ticket, listing["repos"][ticket["repo"]]


def render_plan(ticket_id: str) -> str:
    ticket, repo = load_ticket(ticket_id)
    pins = load_toml("pins.toml")
    return " ".join([
        ticket["repo"], repo["url"], repo["image"], ticket["start"], pins["models"][ticket["model"]],
        pins["effort"], pins["claude_code"]["version"], pins["claude_code"]["sha256"],
    ])


def render_prompt(ticket_id: str) -> str:
    ticket, _ = load_ticket(ticket_id)
    return f"{ticket['text'].strip()}\n\n{COMMIT_INSTRUCTION}"


def run_git(folder: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=folder, check=True, stdout=subprocess.PIPE, text=True).stdout.strip()


def cut_clone(start: str, mirror: Path, clone: Path) -> str:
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
        run_git(scratch, "rm", "-q", "-r", "--cached", "--ignore-unmatch", "--", *HIDDEN_PATHS)
        base = run_git(scratch, "commit-tree", "-m", "start", run_git(scratch, "write-tree"))
        run_git(clone, "fetch", "-q", str(scratch), base)
    run_git(clone, "reset", "-q", "--hard", base)
    (clone / ".git" / "FETCH_HEAD").unlink()
    return base


def list_hidden_blobs(start: str, mirror: Path) -> list[str]:
    return run_git(mirror, "ls-tree", "-r", "--object-only", start, "--", *HIDDEN_PATHS).splitlines()


def read_log(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.startswith("{")]


def read_turns(run: Path) -> list[dict]:
    return [line for turn in sorted(run.glob("turn-*.jsonl")) for line in read_log(turn)]


def read_last_answer(run: Path) -> dict:
    return next((line for line in reversed(read_turns(run)) if line.get("type") == "result"), {})


def wants_reply(run: Path, start: str, head: str) -> bool:
    if has_outcome(run, "capped") or has_outcome(run, "limited"):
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


def list_loaded_rules(request: dict, mirror: Path, start: str) -> list[str]:
    sent = json.dumps(request)
    names = run_git(mirror, "ls-tree", "-r", "--name-only", start, "--", *HIDDEN_PATHS, ".claude").splitlines()
    return [
        name for name in names if name.endswith(".md")
        and any(len(line) >= SHORTEST_TELLING_RULE and json.dumps(line)[1:-1] in sent
                for line in run_git(mirror, "show", f"{start}:{name}").splitlines())
    ]


def render_pack_use(run: Path) -> str:
    """A hidden path counts when a tool call names it, whether or not anything was there to open.
    Bare `rules` counts only when a command lists or enters it: elsewhere it is mostly a plain word."""
    calls = [
        block["input"] for line in read_turns(run) if line.get("type") == "assistant"
        for block in line["message"]["content"] if block["type"] == "tool_use"
    ]
    gate_uses = Counter(use for call in calls for use in GATE_COMMAND.findall(call.get("command", "")))
    targets = [call[field] for call in calls for field in ("command", "file_path", "path") if field in call]
    hidden = sorted({path for target in targets for pattern in (HIDDEN_PATH, LISTED_RULES) for path in pattern.findall(target)})
    gate = ", ".join(f"{count} x {use}" for use, count in gate_uses.items())
    return f"pack use: mutation-gate: {gate or 'not run'}; hidden paths tried: {', '.join(hidden) or 'none'}"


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
        "repo rules": list_loaded_rules(request, mirror, start),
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
    requests = Counter(entry["outcome"] for entry in entries)
    reasons = Counter(entry["reason"] for entry in entries if "reason" in entry)
    answer = read_last_answer(run)
    details = [
        f"pins: {pins['models'][ticket['model']]}, effort {pins['effort']}, "
        f"Claude Code {pins['claude_code']['version']}, image {image_id}, credential {credential}",
        *render_costs(entries, pins["prices"]),
        f"requests: {', '.join(f'{count} {name}' for name, count in requests.items()) or 'none'}",
        *(f"  {count} x {reason}" for reason, count in reasons.items()),
        f"fixed reply: {'sent' if (run / 'turn-2.jsonl').exists() else 'not sent'}",
        f"agent ended: {'with an error' if answer.get('is_error', True) else 'normally'}",
        *render_context(run, mirror, ticket["start"]),
        render_pack_use(run),
    ]
    return [f"{ticket_id} {arm}: {verdict} ({outcome})", *(f"  {line}" for line in details)]


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="arm")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("plan", "prompt"):
        commands.add_parser(name).add_argument("id")
    cut = commands.add_parser("cut")
    cut.add_argument("id")
    cut.add_argument("mirror", type=Path)
    cut.add_argument("clone", type=Path)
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
        print(render_plan(args.id))
    elif args.command == "prompt":
        print(render_prompt(args.id))
    elif args.command == "cut":
        start = load_ticket(args.id)[0]["start"]
        print(cut_clone(start, args.mirror, args.clone), *list_hidden_blobs(start, args.mirror))
    elif args.command == "wants-reply":
        print("yes" if wants_reply(args.run, args.start, args.head) else "no")
    elif args.command == "withhold":
        if count := withhold_credential(args.run, args.credential_file):
            print(f"the credential was removed from {count} file(s) of the run folder")
    else:
        print("\n".join(score_run(args.id, args.arm, args.mirror, args.run, args.image_id, args.credential)))
        return LIMITED_EXIT_STATUS if has_outcome(args.run, "limited") else 0
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
