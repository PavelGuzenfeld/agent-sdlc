"""PreToolUse Edit|Write|NotebookEdit hook: deny edits in a worktree while a gate holds its
lock, because the gate mutates in place and an edit is lost or shifts later offsets (#605)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from . import runner
from .repo import Config, Repo

PATH_KEYS = ("file_path", "notebook_path")


def nearest_existing_directory(path: Path) -> Path | None:
    return next((parent for parent in path.parents if parent.is_dir()), None)


def worktree_of(path: Path) -> Path | None:
    directory = nearest_existing_directory(path)
    if directory is None:
        return None
    result = subprocess.run(
        ["git", "-C", str(directory), "rev-parse", "--show-toplevel"],
        capture_output=True, text=True,
    )
    return Path(result.stdout.strip()) if result.returncode == 0 else None


def denial(payload: dict) -> str | None:
    tool_input = payload.get("tool_input") or {}
    raw = next((tool_input[key] for key in PATH_KEYS if tool_input.get(key)), None)
    worktree = worktree_of(Path(raw).absolute()) if raw else None
    if worktree is None:
        return None
    repo = Repo(root=worktree, origin="", remotes=(), config=Config())
    pid = runner._holder(runner.CACHE_ROOT / repo.key / "lock")
    if not pid:
        return None
    return (f"mutation-gate (pid {pid}) is mutating {worktree}; edits there are lost or "
            "corrupt the run. Wait for it to finish, then retry.")


def main() -> int:
    message = denial(json.load(sys.stdin))
    if message:
        print(message, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
