"""The code-quality scores that `run.sh <ticket> review` adds to a finished run's row: changed lines, mutants
killed and confirmed serious defects. Every arm is measured the same way, whatever its own gate did or waived."""

from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path
from types import ModuleType

from arm import (
    CONFIG_NAME, LIMITED_EXIT_STATUS, fill_template, has_outcome, is_under, load_prompt, load_ticket, load_toml, read_last_answer,
    read_log, render_costs, run_git,
)
from probe import HIDDEN_PATHS
from replay import ASSERTION_PREFIXES, HERE, TestResult, apply_patch, check_out, run_tests

GATE_FILES = (CONFIG_NAME, ".mutation-gate-waivers.toml", *HIDDEN_PATHS)
SERIOUS_KINDS = ("wrong behaviour", "regression", "data loss", "security hole")
TEST_FILE_NAMES = ("test_*.py", "*_test.py")
SHORTEST_MUTANT_SECONDS = 30.0
MUTANT_SECONDS_PER_BASELINE = 6.0
PROOF_SECONDS = 600
KILLED_MEMORY = "KILLED-MEMORY"
SHOWN_DIGEST_LENGTH = 12


@dataclass(frozen=True)
class Engine:
    """The pinned pack's own modules. The code under review may be another version of the same package,
    so that one is only ever run in a child process."""

    cli: ModuleType
    coverage_map: ModuleType
    mutants: ModuleType
    repo: ModuleType
    runner: ModuleType


def load_engine(pack: Path) -> Engine:
    sys.path.insert(0, str(pack))
    from mutation_gate import cli, coverage_map, mutants, repo, runner
    return Engine(cli, coverage_map, mutants, repo, runner)


def is_gate_file(path: str) -> bool:
    return is_under(path, GATE_FILES)


def read_start_config(engine: Engine, ticket: dict, checkout: Path) -> object:
    """Read before the diff is applied, so a run cannot change how it is measured."""
    config = checkout / CONFIG_NAME
    if config.exists():
        return engine.repo.discover(checkout)
    shutil.copy(HERE / "gate_configs" / f"{ticket['repo']}.toml", config)
    repo = engine.repo.discover(checkout)
    config.unlink()
    return repo


def render_line_counts(engine: Engine, repo: object) -> str:
    counts = Counter(code=0, tests=0, docs=0)
    for entry in run_git(repo.root, "diff", "--cached", "--numstat", "--no-renames", "--no-ext-diff", "-z").split("\0")[:-1]:
        added, removed, path = entry.split("\t", 2)
        if added == "-" or is_gate_file(path) or engine.cli._excluded(repo, path):
            continue
        group = "tests" if repo.is_test(path) else "docs" if path.endswith(".md") else "code"
        counts[group] += int(added) + int(removed)
    return f"changed lines: {', '.join(f'{group} {count}' for group, count in counts.items())}"


def classify_mutant(engine: Engine, repo: object, mutant: object, tests: list[str], command: str, timeout: float) -> str:
    """The gate refuses a SIGKILL as a broken environment. Here the tests already passed unmutated, so the mutant did it."""
    try:
        return engine.runner.classify(repo, mutant, tests, command, timeout).verdict
    except engine.repo.GateError as error:
        if "test command was killed by SIGKILL" not in str(error):
            raise
        return KILLED_MEMORY


def render_mutants(engine: Engine, repo: object, command: str) -> list[str]:
    """The gate's own choice of tests goes by imports, which would count a test that drives the command as
    no test at all. So the test files a run changed always count, and then the ones the gate would choose."""
    changed = engine.mutants.changed_lines(repo.root, staged=True)
    own_tests = [path for path in changed if repo.is_test(path) and any(fnmatch(Path(path).name, name) for name in TEST_FILE_NAMES)]
    gated, _ = engine.cli._gated_changes(repo, changed)
    kills, survivors = Counter(), []
    for path, lines in sorted(gated.items()):
        chosen = [str(test.relative_to(repo.root)) for test in engine.coverage_map.candidates(repo, path) if test.suffix == ".py"]
        groups = {"own": own_tests, "other": [test for test in chosen if test not in own_tests]}
        generated = engine.mutants.generate(repo.root, {path: lines}, repo.config.language)
        timeouts = {
            group: max(SHORTEST_MUTANT_SECONDS, MUTANT_SECONDS_PER_BASELINE * engine.runner.baseline_green(repo, tests, command))
            for group, tests in groups.items() if tests and generated
        }
        for mutant in generated:
            for group, timeout in timeouts.items():
                verdict = classify_mutant(engine, repo, mutant, groups[group], command, timeout)
                if verdict != engine.runner.SURVIVED:
                    kills[group] += 1
                    kills["timeout"] += verdict == engine.runner.KILLED_TIMEOUT
                    kills["memory"] += verdict == KILLED_MEMORY
                    break
            else:
                survivors.append(mutant)
    killed = kills["own"] + kills["other"]
    total = killed + len(survivors)
    if not total:
        return ["mutants: no mutants"]
    timed_out = f", {kills['timeout']} by a timeout" if kills["timeout"] else ""
    out_of_memory = f", {kills['memory']} by the memory limit" if kills["memory"] else ""
    return [
        f"mutants: {killed} of {total} killed ({killed / total:.0%}), {kills['own']} by the test files the run changed{timed_out}{out_of_memory}",
        *(f"  survived: {mutant.file}:{mutant.line}: {' '.join(mutant.old.split())} => {' '.join(mutant.new.split())}" for mutant in survivors),
    ]


def measure(ticket_id: str, mirror: Path, run: Path) -> list[str]:
    ticket, listed_repo = load_ticket(ticket_id)
    engine = load_engine(run / "pack" / "tree")
    pytest = listed_repo["test_command"][:-1]
    with tempfile.TemporaryDirectory() as scratch:
        checkout = Path(scratch, "checkout")
        check_out(mirror, ticket["start"], checkout)
        repo = read_start_config(engine, ticket, checkout)
        try:
            apply_patch(checkout, run / "agent.patch", ticket["start"])
        except RuntimeError as error:
            return [f"changed lines and mutants: not measured ({error})"]
        run_git(checkout, "add", "--all", "--force")
        lines = [render_line_counts(engine, repo)]
        try:
            return lines + render_mutants(engine, repo, f"{shlex.join(pytest)} -x {{tests}}")
        except engine.repo.GateError as error:
            return [*lines, f"mutants: not measured ({error})"]


def blind(run: Path) -> None:
    """The gate's own files go, because only some arms have them. Comments and wording stay as the run wrote them."""
    clone, diff = run / "clone", run / "diff"
    left_out = [option for path in GATE_FILES for option in (f"--exclude={path}", f"--exclude={path}/*")]
    with tempfile.TemporaryDirectory() as folder:
        scratch = Path(folder, "clone")
        run_git(clone, "clone", "-q", ".", str(scratch))
        if (run / "agent.patch").stat().st_size:
            run_git(scratch, "apply", "--index", *left_out, str(run / "agent.patch"))
        run_git(scratch, "diff", "--cached", "--binary", f"--output={diff}")
    if diff.stat().st_size:
        run_git(clone, "apply", str(diff))


def find_doubt(on_diff: dict[str, TestResult], on_fix: dict[str, TestResult]) -> str:
    for name, result in on_diff.items():
        if result.status != "failed":
            return f"on the diff {name} {result.status}: {result.message}"
        if not result.message.startswith(ASSERTION_PREFIXES):
            return f"on the diff {name} did not fail on an assertion: {result.message}"
    for name, result in on_fix.items():
        if result.status != "passed":
            return f"on the merged fix {name} {result.status}: {result.message}"
    return "" if on_diff and on_fix else "the file holds no test"


def check_finding(ticket_id: str, mirror: Path, run: Path, finding: dict) -> str:
    """Why the finding is not confirmed, or nothing."""
    ticket, repo = load_ticket(ticket_id)
    if finding["kind"] not in SERIOUS_KINDS:
        return "not a kind of serious defect"
    test = run / "review" / Path(finding["file"]).name
    if not test.is_file():
        return "no test"
    try:
        on_diff, on_fix = (
            run_tests(ticket, repo["test_command"], ticket[commit], mirror, patch, [test], PROOF_SECONDS)
            for commit, patch in (("start", run / "agent.patch"), ("fix", None))
        )
    except (RuntimeError, subprocess.SubprocessError) as error:
        return " ".join(str(error).split())
    return find_doubt(on_diff, on_fix)


def find_missing_review(run: Path) -> str:
    if has_outcome(run, "limited"):
        return "the account hit a rate or usage limit"
    if has_outcome(run, "capped"):
        return "the reviewer reached its token cap"
    if read_last_answer(run).get("is_error", True):
        return "the reviewer ended with an error"
    return ""


def render_defects(ticket_id: str, mirror: Path, run: Path) -> list[str]:
    confirmed, unconfirmed = [], []
    for finding in json.loads((run / "review" / "findings.json").read_text()):
        shown = f"{finding['kind']}: {finding['summary']}"
        if doubt := check_finding(ticket_id, mirror, run, finding):
            unconfirmed.append(f"  unconfirmed: {shown} ({finding['file'] or 'no file'}: {doubt})")
        else:
            confirmed.append(f"  confirmed: {shown} ({finding['file']})")
    return [f"serious defects: {len(confirmed)} confirmed, {len(unconfirmed)} unconfirmed", *confirmed, *unconfirmed]


def rate(ticket_id: str, mirror: Path, run: Path, image_id: str) -> tuple[int, list[str]]:
    if not (run / "diff").stat().st_size:
        return 0, ["serious defects: 0 confirmed, 0 unconfirmed (the run changed nothing to review)"]
    pins, status, missing = load_toml("pins.toml"), 0, find_missing_review(run)
    if not missing:
        try:
            defects = render_defects(ticket_id, mirror, run)
        except (OSError, ValueError, KeyError, TypeError) as error:
            missing = f"the reviewer left no readable findings: {type(error).__name__}"
    if missing:
        status = LIMITED_EXIT_STATUS if has_outcome(run, "limited") else 1
        defects = [f"serious defects: not reviewed ({missing})"]
    prompt = hashlib.sha256(load_prompt("review").encode()).hexdigest()[:SHOWN_DIGEST_LENGTH]
    costs = render_costs(read_log(run / "proxy" / "usage.jsonl"), pins["prices"])
    return status, [
        *defects,
        *(f"review, not in the price above: {line}" for line in costs),
        f"review pins: {pins['models'][pins['reviewer']]}, effort {pins['effort']}, Claude Code {pins['claude_code']['version']}, "
        f"image {image_id}, prompt {prompt}, mutants by {pins['pack']['repo']} {pins['pack']['commit'][:SHOWN_DIGEST_LENGTH]}",
    ]


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="quality")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("blind").add_argument("run", type=Path)
    prompt = commands.add_parser("prompt")
    prompt.add_argument("id")
    prompt.add_argument("run", type=Path)
    measured, rated = commands.add_parser("measure"), commands.add_parser("rate")
    for command in (measured, rated):
        command.add_argument("id")
        command.add_argument("mirror", type=Path)
        command.add_argument("run", type=Path)
    rated.add_argument("image_id")
    args = parser.parse_args(argv)
    status, lines = 0, []
    if args.command == "blind":
        blind(args.run)
    elif args.command == "prompt":
        print(fill_template("review", text=load_ticket(args.id)[0]["text"].strip(), diff=(args.run / "diff").read_text()))
    elif args.command == "measure":
        lines = measure(args.id, args.mirror, args.run)
    else:
        status, lines = rate(args.id, args.mirror, args.run, args.image_id)
    for line in lines:
        print(f"  {line}")
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
