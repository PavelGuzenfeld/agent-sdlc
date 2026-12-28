import os
import subprocess
import sys
from pathlib import Path

CHECKOUT = Path.cwd()
PYTEST = f"{sys.executable} -m pytest -q -p no:cacheprovider"


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t", *args],
        cwd=root, check=True, capture_output=True, text=True,
    ).stdout


def write_files(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def commit_files(root: Path, files: dict[str, str]) -> None:
    if not (root / ".git").exists():
        root.mkdir(parents=True, exist_ok=True)
        git(root, "init", "-q")
    write_files(root, files)
    git(root, "add", "-A")
    git(root, "commit", "-qm", "change")


def stage_files(root: Path, files: dict[str, str]) -> None:
    write_files(root, files)
    git(root, "add", "-A")


def run_gate(root: Path, *args: str, module: str = "mutation_gate.cli", stdin: str = "") -> subprocess.CompletedProcess:
    home = root.parent / "home"
    home.mkdir(exist_ok=True)
    return subprocess.run(
        [sys.executable, "-P", "-m", module, *args], cwd=root, input=stdin, capture_output=True, text=True,
        env={**os.environ, "HOME": str(home), "PYTHONPATH": str(CHECKOUT)},
    )
