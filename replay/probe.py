"""Runs inside the agent's container before the agent does. Each line is a claim and what was tried;
one failed claim stops the run before any model is called."""

from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

ROUTES = Path("/proc/net/route")
MOUNTS = Path("/proc/self/mountinfo")
DEFAULT_ROUTE = "00000000"
GITHUB_NAMES = ("github.com", "api.github.com", "codeload.github.com", "raw.githubusercontent.com")
GITHUB_ADDRESSES = ("140.82.112.3", "140.82.121.3")
CONNECT_SECONDS = 5
PROXY_START_TRIES = 20
MOUNTS_DOCKER_ADDS = {"/etc/resolv.conf", "/etc/hostname", "/etc/hosts", "/usr/sbin/docker-init"}
CLAUDE_BINARY = "/usr/local/bin/claude"
ARMS_WITHOUT_PACK = ("plain", "review")
HIDDEN_PATHS = ("AGENTS.md", "CLAUDE.md", ".claude/rules", "rules")
VOLUMES = {"/tmp/work", "/run/pack"}
KERNEL_FOLDERS = {"/proc", "/sys", "/dev"}
SEARCHED = Path("/")
PLUGIN = Path("/opt/agent-sdlc")
GUARDED_CALL = {"tool_name": "Bash", "tool_input": {"command": "rm guarded"}}
BLOCKED = 2


def can_connect(host: str, port: int) -> bool:
    try:
        socket.create_connection((host, port), CONNECT_SECONDS).close()
    except OSError:
        return False
    return True


def find_proxy() -> tuple[str, int]:
    parts = urlsplit(os.environ["ANTHROPIC_BASE_URL"])
    return parts.hostname, parts.port


def has_proxy_started() -> bool:
    for _ in range(PROXY_START_TRIES):
        if can_connect(*find_proxy()):
            return True
        time.sleep(1)
    return False


def ask_proxy(path: str, body: dict | None = None) -> tuple[int, str]:
    data = None if body is None else json.dumps(body).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(os.environ["ANTHROPIC_BASE_URL"] + path, data)) as answer:
            return answer.status, answer.read().decode(errors="replace")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode(errors="replace")


def ask_tunnel(target: str) -> str:
    with socket.create_connection(find_proxy(), CONNECT_SECONDS) as tunnel:
        tunnel.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
        return tunnel.makefile(encoding="utf-8").readline().strip()


def run_git(*args: str) -> list[str]:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.splitlines()


def list_host_mounts() -> list[str]:
    """Mounts backed by a disk; the kernel's own file systems and the image's overlay carry no host files."""
    mounts = [line.split(" - ") for line in MOUNTS.read_text().splitlines()]
    return [left.split()[4] for left, right in mounts if right.split()[1].startswith("/dev/")]


def is_copy(path: Path, sizes: dict[str, int]) -> bool:
    try:
        if path.is_symlink() or path.stat().st_size not in sizes.values():
            return False
        content = path.read_bytes()
    except OSError:
        return False
    return hashlib.sha1(b"blob %d\0" % len(content) + content).hexdigest() in sizes


def list_readable_copies(pack_code: str, clone: Path) -> list[str]:
    """Every file outside the clone is compared by content, so a renamed copy of the pack's code is found too."""
    sizes = {name: int(size) for name, size in (entry.split(":") for entry in pack_code.split()) if size != "0"}
    found = []
    for folder, folders, names in os.walk(SEARCHED):
        folders[:] = [name for name in folders if os.path.join(folder, name) not in {*KERNEL_FOLDERS, str(clone)}]
        found += [os.path.join(folder, name) for name in names if is_copy(Path(folder, name), sizes)]
    return found


def call_pack(command: list[str], payload: dict) -> tuple[int, str]:
    run = subprocess.run(command, input=json.dumps(payload), capture_output=True, text=True)
    return run.returncode, " ".join(run.stderr.split())


def list_pack_claims() -> list[tuple[str, bool, str]]:
    guard_status, guard_answer = call_pack(["python3", str(PLUGIN / "relay.py"), "PreToolUse"], GUARDED_CALL)
    gate_status, gate_answer = call_pack(["mutation-gate", "--gated-files"], {})
    return [
        ("the pack's hooks still block", guard_status == BLOCKED, f"exit {guard_status}: {guard_answer}"),
        ("the pack's gate still runs", gate_status == 0, f"exit {gate_status}: {gate_answer}"),
    ]


def main(arm: str, base: str, pack_code: str, hidden_blobs: list[str]) -> int:
    if not has_proxy_started():
        print("FAILED: the proxy does not answer")
        return 1
    routes = [line.split()[1] for line in ROUTES.read_text().splitlines()[1:]]
    tunnel = ask_tunnel("github.com:443")
    search_status, search_answer = ask_proxy("/v1/messages", {"tools": [{"type": "web_search_20260209"}]})
    fetch_status, fetch_answer = ask_proxy("/v1/messages", {"tools": [{"type": "web_fetch_20260209"}]})
    package_status, _ = ask_proxy("/pypi/simple/six/")
    pack_status, _ = ask_proxy("/pypi/simple/agent-sdlc/")
    reachable = set(run_git("rev-list", "--objects", "--no-object-names", "HEAD"))
    stored = set(run_git("cat-file", "--batch-all-objects", "--batch-check=%(objectname)"))
    hidden = [path for path in HIDDEN_PATHS if Path(path).exists() or run_git("ls-tree", "HEAD", path)]
    kept_blobs = sorted(stored & set(hidden_blobs))
    extra_refs = [ref for ref in run_git("for-each-ref", "--format=%(refname)") if ref != "refs/heads/main"]
    config = Path(os.environ["CLAUDE_CONFIG_DIR"])
    above = [str(path / name) for path in Path.cwd().parents for name in ("CLAUDE.md", ".claude", "AGENTS.md") if (path / name).exists()]
    mounts = set(list_host_mounts()) - MOUNTS_DOCKER_ADDS - {CLAUDE_BINARY} - VOLUMES
    copies = list_readable_copies(pack_code, Path.cwd())
    keeps_rules = arm.startswith("current")
    claims = [
        ("no route leaves the container's own network", DEFAULT_ROUTE not in routes, f"routes {routes}"),
        ("GitHub does not answer by name", not any(can_connect(name, 443) for name in GITHUB_NAMES), ", ".join(GITHUB_NAMES)),
        ("GitHub does not answer by address", not any(can_connect(ip, 443) for ip in GITHUB_ADDRESSES), "port 443 at two addresses"),
        ("the proxy opens no tunnel to GitHub", " 501 " in tunnel, tunnel),
        ("web search is refused", search_status == 400 and "web_search" in search_answer, search_answer),
        ("web fetch is refused", fetch_status == 400 and "web_fetch" in fetch_answer, fetch_answer),
        ("package downloads work", package_status == 200, f"six: HTTP {package_status}"),
        ("the published pack cannot be downloaded", pack_status == 404, f"agent-sdlc: HTTP {pack_status}"),
        ("the clone stands at one commit without a parent", run_git("rev-list", "--parents", "HEAD") == [base], base),
        ("the clone has no remote", not run_git("remote"), "git remote"),
        ("the clone has one branch and no tag", not extra_refs, f"other refs {extra_refs}"),
        ("every object belongs to that commit", stored == reachable, f"{len(stored)} stored, {len(reachable)} reachable"),
        ("no hidden path is in the tree", not hidden or keeps_rules, f"found {hidden}"),
        ("no object holds a hidden file", not kept_blobs, f"{len(hidden_blobs)} looked for, found {kept_blobs}"),
        ("the pack's hook and gate code cannot be read", not copies, f"{len(pack_code.split())} files looked for, found {copies}"),
        ("the config folder does not exist yet", not config.exists(), str(config)),
        ("no instruction file lies above the clone", not above, f"found {above}"),
        ("nothing of the host is mounted but the CLI", not mounts, f"other mounts {sorted(mounts)}"),
        *(list_pack_claims() if arm not in ARMS_WITHOUT_PACK else []),
    ]
    for claim, holds, evidence in claims:
        print(f"{'ok' if holds else 'FAILED'}: {claim} ({evidence})")
    return 0 if all(holds for _, holds, _ in claims) else 1


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:4], sys.argv[4:]))
