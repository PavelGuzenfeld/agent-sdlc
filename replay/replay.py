"""Runs inside the ticket's container, started by verify.sh. A hidden test proves a ticket only
when the start commit fails its assertion; an import or fixture error proves nothing."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
import tomllib
import xml.etree.ElementTree as ElementTree
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
ASSERTION_PREFIXES = ("AssertionError", "assert ", "Failed: ")
STATUS_BY_TAG = {"failure": "failed", "error": "error", "skipped": "skipped"}
MESSAGE_LIMIT = 200


@dataclass(frozen=True)
class TestResult:
    status: str
    message: str = ""


def read_results(report: Path) -> dict[str, TestResult]:
    results = {}
    for case in ElementTree.parse(report).iter("testcase"):
        result = TestResult("passed")
        for child in case:
            if child.tag in STATUS_BY_TAG:
                message = " ".join(child.get("message", "").split())[:MESSAGE_LIMIT]
                result = TestResult(STATUS_BY_TAG[child.tag], message)
        results[case.get("name", "")] = result
    return results


def check_out(mirror: Path, commit: str, checkout: Path) -> None:
    subprocess.run(["git", "clone", "-q", "--no-checkout", str(mirror), str(checkout)], check=True)
    subprocess.run(["git", "checkout", "-q", commit], cwd=checkout, check=True)


def apply_patch(checkout: Path, patch: Path, commit: str) -> None:
    if not patch.stat().st_size:
        return
    applied = subprocess.run(["git", "apply", str(patch)], cwd=checkout, capture_output=True, text=True)
    if applied.returncode:
        raise RuntimeError(f"the agent's diff does not apply to the full repo at {commit}: {' '.join(applied.stderr.split())}")


def run_tests(ticket: dict, test_command: list[str], commit: str, mirror: Path, patch: Path | None = None,
              test_files: list[Path] | None = None, timeout: int | None = None) -> dict[str, TestResult]:
    with tempfile.TemporaryDirectory() as scratch:
        checkout, report = Path(scratch, "checkout"), Path(scratch, "report.xml")
        check_out(mirror, commit, checkout)
        if patch:
            apply_patch(checkout, patch, commit)
        tests = checkout / "hidden_tests"
        tests.mkdir()
        for path in test_files or [HERE / "hidden_tests" / ticket["repo"] / name for name in ticket["hidden_tests"]]:
            shutil.copy(path, tests)
        run = subprocess.run([*test_command, f"--junitxml={report}"], cwd=checkout, capture_output=True, text=True, timeout=timeout)
        if not report.exists():
            raise RuntimeError(f"pytest wrote no report on {commit}: {run.stdout}{run.stderr}")
        return read_results(report)


def find_errors(stays_green: set[str], start: dict[str, TestResult], fix: dict[str, TestResult]) -> list[str]:
    unknown = stays_green - {parse_base_name(name) for name in start}
    problems = [f"stays_green names no test: {name}" for name in sorted(unknown)]
    if set(start) != set(fix):
        problems.append(f"the two commits ran different tests: {sorted(set(start) ^ set(fix))}")
    if not any(result.status == "failed" for result in start.values()):
        problems.append("no hidden test fails on the start commit")
    for name, result in start.items():
        wanted = "passed" if parse_base_name(name) in stays_green else "failed"
        if result.status != wanted:
            problems.append(f"start: {name} should have {wanted} but {result.status}: {result.message}")
        elif wanted == "failed" and not result.message.startswith(ASSERTION_PREFIXES):
            problems.append(f"start: {name} did not fail on an assertion: {result.message}")
    for name, result in fix.items():
        if result.status != "passed":
            problems.append(f"fix: {name} should have passed but {result.status}: {result.message}")
    return problems


def parse_base_name(test: str) -> str:
    return test.partition("[")[0]


def render_counts(results: dict[str, TestResult]) -> str:
    counts = Counter(result.status for result in results.values())
    return ", ".join(f"{count} {status}" for status, count in sorted(counts.items()))


def emit_list(listing: dict, ids: list[str]) -> int:
    unknown = set(ids) - {ticket["id"] for ticket in listing["ticket"]}
    if unknown:
        print(f"replay: no such ticket: {', '.join(sorted(unknown))}", file=sys.stderr)
        return 2
    for ticket in listing["ticket"]:
        if not ids or ticket["id"] in ids:
            repo = listing["repos"][ticket["repo"]]
            print(ticket["id"], ticket["repo"], repo["url"], repo["image"])
    return 0


def check_entry(listing: dict, ticket_id: str, mirror: Path) -> int:
    ticket = next(ticket for ticket in listing["ticket"] if ticket["id"] == ticket_id)
    test_command = listing["repos"][ticket["repo"]]["test_command"]
    start, fix = (run_tests(ticket, test_command, ticket[commit], mirror) for commit in ("start", "fix"))
    problems = find_errors(set(ticket["stays_green"]), start, fix)
    print(f"{ticket_id}: {'PROBLEM' if problems else 'OK'} (start: {render_counts(start)}; fix: {render_counts(fix)})")
    for name, result in start.items():
        if result.status == "failed":
            print(f"  red at start: {name}: {result.message}")
    for problem in problems:
        print(f"  problem: {problem}")
    return int(bool(problems))


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="replay")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list").add_argument("ids", nargs="*")
    check = commands.add_parser("check")
    check.add_argument("id")
    check.add_argument("mirror", type=Path)
    args = parser.parse_args(argv)
    listing = tomllib.loads((HERE / "tickets.toml").read_text())
    if args.command == "list":
        return emit_list(listing, args.ids)
    return check_entry(listing, args.id, args.mirror)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
