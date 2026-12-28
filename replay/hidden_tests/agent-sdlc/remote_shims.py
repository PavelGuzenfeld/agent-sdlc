import json
import os
import shutil
from pathlib import Path

from gate_repo import git

from mutation_gate import runner
from mutation_gate.mutants import Mutant
from mutation_gate.repo import Config, Repo

REMOTE = "remote-box"
MUTANT = Mutant(file="src/x.py", line=1, start=0, end=1, old="a", new="b", kind="op")
SSH_SHIM = """#!/usr/bin/env python3
import json, os, subprocess, sys
open(os.environ["FAKE_REMOTE_HOME"] + ".ssh", "a").write(json.dumps(sys.argv[1:]) + "\\n")
if os.environ.get("FAKE_SSH_EXIT"):
    sys.exit(int(os.environ["FAKE_SSH_EXIT"]))
at = sys.argv.index("remote-box")
env = dict(os.environ, HOME=os.environ["FAKE_REMOTE_HOME"])
sys.exit(subprocess.run(["sh", "-c", " ".join(sys.argv[at + 1:])], env=env, cwd=env["HOME"]).returncode)
"""
RSYNC_SHIM = """#!/usr/bin/env python3
import os, sys
if os.environ.get("FAKE_RSYNC_EXIT"):
    sys.exit(int(os.environ["FAKE_RSYNC_EXIT"]))
home = os.environ["FAKE_REMOTE_HOME"] + "/"
args = [a.replace("remote-box:~/", home).replace("remote-box:", home) for a in sys.argv[1:]]
os.execv(os.environ["REAL_RSYNC"], [os.environ["REAL_RSYNC"], *args])
"""


def install_shim(directory: Path, name: str, body: str) -> None:
    (directory / name).write_text(body)
    (directory / name).chmod(0o755)


def open_remote_repo(tmp_path: Path, monkeypatch) -> Repo:
    for name in ("shims", "remote-home", "local-home", "work/src"):
        (tmp_path / name).mkdir(parents=True)
    install_shim(tmp_path / "shims", "ssh", SSH_SHIM)
    install_shim(tmp_path / "shims", "rsync", RSYNC_SHIM)
    (tmp_path / "work/src/x.py").write_text("a")
    git(tmp_path / "work", "init", "-q")
    monkeypatch.setenv("REAL_RSYNC", shutil.which("rsync"))
    monkeypatch.setenv("PATH", f"{tmp_path / 'shims'}:{os.environ['PATH']}")
    monkeypatch.setenv("HOME", str(tmp_path / "local-home"))
    monkeypatch.setenv("FAKE_REMOTE_HOME", str(tmp_path / "remote-home"))
    monkeypatch.setenv("MUTATION_GATE_REMOTE", REMOTE)
    monkeypatch.setattr(runner, "CACHE_ROOT", tmp_path / "cache")
    return Repo(root=tmp_path / "work", origin="", remotes=(), config=Config())


def read_ssh_commands(tmp_path: Path) -> list[str]:
    log = tmp_path / "remote-home.ssh"
    return [" ".join(json.loads(line)) for line in log.read_text().splitlines()] if log.exists() else []
