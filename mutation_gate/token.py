"""Mutual exclusion between the two gates (decisions 4, 21).

The token binds to content, never to a clock: the Stop hook gates the working
tree and pre-commit gates the index, so a time-based token would let an edit
made between them ship ungated.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
from pathlib import Path

from .repo import CACHE_ROOT, CONFIG_NAME, GateError, Repo, git, git_bytes


def _gate_hash() -> str:
    """The gate's own sources: a fixed generator or runner must not leave a
    token it issued still valid (#24)."""
    digest = hashlib.sha256()
    for path in sorted(Path(__file__).resolve().parent.glob("*.py")):
        digest.update(path.read_bytes())
    return digest.hexdigest()


def fingerprint(source_blob: str, candidate_blobs: list[str]) -> str:
    """Source blob, the candidate test set — a superset of the tests that ran,
    so a weakened test that only might have mattered still invalidates — and
    the gate that measured them."""
    payload = "\n".join([_gate_hash(), source_blob, *sorted(candidate_blobs)])
    return hashlib.sha256(payload.encode()).hexdigest()[:32]


def _path(repo: Repo, target: str, fp: str) -> Path:
    safe = target.replace("/", "__")
    return CACHE_ROOT / repo.key / "tokens" / f"{safe}.{fp}"


def is_valid(repo: Repo, target: str, fp: str) -> bool:
    return _path(repo, target, fp).exists()


def write(repo: Repo, target: str, fp: str, verdict: str) -> None:
    path = _path(repo, target, fp)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(verdict)


def fingerprint_worktree(repo: Repo) -> str:
    digest = hashlib.sha256(git_bytes("status", "--porcelain=v2", "--branch", "-z",
                                      "--untracked-files=all", cwd=repo.root))
    digest.update(git_bytes("diff", "--binary", "--no-ext-diff", "--no-textconv", cwd=repo.root))
    untracked = git_bytes("ls-files", "--others", "--exclude-standard", "-z", cwd=repo.root)
    for name in untracked.split(b"\0"):
        path = repo.root / os.fsdecode(name)
        if path.is_file():
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    config = repo.root / CONFIG_NAME
    if config.is_file():
        digest.update(config.read_bytes())
    return fingerprint(digest.hexdigest(), [])


def is_repeat_refusal(repo: Repo, session_id: str, refused: bool) -> bool:
    path = CACHE_ROOT / repo.key / "refusals" / hashlib.sha256(session_id.encode()).hexdigest()
    if not refused:
        path.unlink(missing_ok=True)
        return False
    state = fingerprint_worktree(repo)
    if path.exists() and path.read_text() == state:
        return True
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(state)
    return False


def _rounds_path(repo: Repo) -> Path:
    """Named for the branch's oldest reflog entry, which dies with the branch: a
    reused name starts a new count."""
    branch = git("symbolic-ref", "HEAD", cwd=repo.root).strip()
    entries = git("reflog", "show", "--date=unix", "--format=%H %gd", branch, "--", cwd=repo.root)
    if not entries:
        raise GateError(f"{branch} has no reflog")
    created = entries.splitlines()[-1]
    return CACHE_ROOT / repo.key / "rounds" / hashlib.sha256(created.encode()).hexdigest()


def count_rounds(repo: Repo) -> int:
    """An unreadable count is 0: a repeated review costs less than a missing one."""
    try:
        return int(_rounds_path(repo).read_text())
    except (GateError, OSError, ValueError):
        return 0


def add_round(repo: Repo) -> None:
    with contextlib.suppress(GateError, OSError):
        path = _rounds_path(repo)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(count_rounds(repo) + 1))


def clear(repo: Repo) -> int:
    tokens = CACHE_ROOT / repo.key / "tokens"
    if not tokens.exists():
        return 0
    count = 0
    for t in tokens.iterdir():
        t.unlink()
        count += 1
    return count
