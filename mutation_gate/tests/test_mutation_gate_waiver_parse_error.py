"""Intent: #601 — a waiver file that does not parse must stop the gate with one
message naming the file, the line and the TOML error, not a bare parser error."""

import os
import re
import subprocess
import sys
from pathlib import Path

from mutation_gate.waivers import WAIVERS_NAME

HEADERLESS_BLOCK = (
    '[[waiver]]\nfile = "a.py"\nreason = "first"\n\nfile = "b.py"\nreason = "second"\n'
)


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t", "-c", "user.name=t", *args],
        cwd=root, check=True, capture_output=True,
    )


def _repo_with_staged_change(root: Path) -> None:
    _git(root, "init", "-q")
    (root / WAIVERS_NAME).write_text(HEADERLESS_BLOCK)
    (root / "a.py").write_text("x = 1\n")
    _git(root, "add", "a.py", WAIVERS_NAME)
    _git(root, "commit", "-qm", "init")
    (root / "a.py").write_text("x = 2\n")
    _git(root, "add", "a.py")


def test_a_waiver_block_with_no_header_is_refused_naming_file_and_line(tmp_path):
    _repo_with_staged_change(tmp_path)

    run = subprocess.run(
        [sys.executable, "-m", "mutation_gate.cli", "--staged", "--no-adversary"],
        cwd=tmp_path, capture_output=True, text=True,
        env={**os.environ, "HOME": str(tmp_path), "PYTHONPATH": str(Path(__file__).parents[2])},
    )

    assert run.returncode == 2
    assert run.stderr.count("\n") == 1
    assert re.fullmatch(
        rf"mutation-gate refused: {re.escape(WAIVERS_NAME)}: .*\(at line 5, column \d+\)\n",
        run.stderr,
    )
