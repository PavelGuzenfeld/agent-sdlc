"""Intent: #650, #651 — the probe in the agent's container shows that GitHub and web search are unreachable, no
later commit is in the clone, nothing of the user's is loaded, and the pack answers but cannot be read;
one breach fails it by name."""

import hashlib
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "replay"))

import probe  # noqa: E402

ROUTE_HEADER = "Iface\tDestination\tGateway\n"
OWN_NETWORK = "eth0\t000019AC\t00000000\n"
KERNEL_AND_DOCKER_MOUNTS = (
    "1 0 0:5 / / rw - overlay overlay rw\n"
    "2 1 0:6 / /proc rw - proc proc rw\n"
    "3 1 252:1 /x /etc/hosts rw - ext4 /dev/mapper/root rw\n"
    "4 1 252:1 /x /usr/sbin/docker-init ro - ext4 /dev/mapper/root rw\n"
    "5 1 252:1 /x /usr/local/bin/claude ro - ext4 /dev/mapper/root rw\n"
)


GUARD_CODE = "the merged fix of a guard\n"
PACK_CODE = "\n".join((
    f"{hashlib.sha1(f'blob {len(GUARD_CODE)}'.encode() + bytes(1) + GUARD_CODE.encode()).hexdigest()}:{len(GUARD_CODE)}",
    "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391:0",
))
GUARDING_RELAY = """import json, sys
call = json.load(sys.stdin)
if sys.argv[1:] == ["PreToolUse"] and call["tool_name"] == "Bash" and call["tool_input"]["command"].startswith("rm "):
    print("guard: blocks\\n  bare rm", file=sys.stderr)
    sys.exit(2)
"""


def _git(root, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t", *args], cwd=root, check=True, capture_output=True)


def _read_head(root):
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


class ProxyDouble(BaseHTTPRequestHandler):
    allowed_tools = ()
    absent = ("/pypi/simple/agent-sdlc/",)

    def log_message(self, *args):
        pass

    def answer(self, status, text):
        self.send_response(status)
        self.send_header("content-length", str(len(text)))
        self.end_headers()
        self.wfile.write(text.encode())

    def do_GET(self):
        self.answer(404 if self.path in self.absent else 200, "listing")

    def do_POST(self):
        tool = json.loads(self.rfile.read(int(self.headers["content-length"])))["tools"][0]["type"]
        self.answer(200 if tool in self.allowed_tools else 400, f"refused {tool}")


@pytest.fixture
def container(tmp_path, monkeypatch, capsys):
    clone = tmp_path / "work"
    clone.mkdir()
    _git(clone, "init", "-q", "-b", "main")
    _git(clone, "commit", "-q", "--allow-empty", "-m", "start")
    double = type("Double", (ProxyDouble,), {})
    server = ThreadingHTTPServer(("127.0.0.1", 0), double)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    address = ("127.0.0.1", server.server_port)
    routes, mounts, open_hosts = tmp_path / "route", tmp_path / "mountinfo", {address}
    routes.write_text(ROUTE_HEADER + OWN_NETWORK)
    mounts.write_text(KERNEL_AND_DOCKER_MOUNTS)
    monkeypatch.chdir(clone)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setattr(probe, "ROUTES", routes)
    monkeypatch.setattr(probe, "MOUNTS", mounts)
    monkeypatch.setattr(probe, "can_connect", lambda host, port: (host, port) in open_hosts)

    commands, plugin = tmp_path / "commands", tmp_path / "plugin"
    for folder in (commands, plugin):
        folder.mkdir()
    (plugin / "relay.py").write_text(GUARDING_RELAY)
    (commands / "mutation-gate").write_text("#!/bin/sh\necho no gated file >&2\n")
    (commands / "mutation-gate").chmod(0o755)
    monkeypatch.setenv("PATH", f"{commands}:{os.environ['PATH']}")
    monkeypatch.setattr(probe, "PLUGIN", plugin)
    monkeypatch.setattr(probe, "SEARCHED", tmp_path)

    def run(*hidden_blobs, arm="lean"):
        status = probe.main(arm, run.start, PACK_CODE, list(hidden_blobs))
        return status, capsys.readouterr().out.splitlines()

    run.commands, run.plugin = commands, plugin

    run.clone, run.double, run.routes, run.mounts, run.open_hosts, run.root = clone, double, routes, mounts, open_hosts, tmp_path
    run.start = _read_head(clone)
    yield run
    server.shutdown()
    server.server_close()


def test_an_isolated_container_passes_every_claim_with_its_evidence(container):
    status, lines = container()
    assert status == 0
    assert [line for line in lines if not line.startswith("ok: ")] == []
    assert len(lines) == 20
    assert "ok: the pack's hook and gate code cannot be read (2 files looked for, found [])" in lines
    assert "ok: the pack's hooks still block (exit 2: guard: blocks bare rm)" in lines
    assert "ok: the pack's gate still runs (exit 0: no gated file)" in lines
    assert "ok: no route leaves the container's own network (routes ['000019AC'])" in lines
    assert "ok: every object belongs to that commit (2 stored, 2 reachable)" in lines
    assert any(line.startswith("ok: the proxy opens no tunnel to GitHub (HTTP/1.0 501 ") for line in lines)
    assert "ok: web search is refused (refused web_search_20260209)" in lines


def _open_default_route(container):
    container.routes.write_text(ROUTE_HEADER + OWN_NETWORK + "eth0\t00000000\t010019AC\n")


def _tunnel(container):
    container.double.do_CONNECT = lambda self: self.answer(200, "")


def _add_later_commit(container):
    _git(container.clone, "commit", "-q", "--allow-empty", "-m", "later")
    _git(container.clone, "reset", "-q", "--hard", "HEAD~1")


def _move_to_later_commit(container):
    _git(container.clone, "commit", "-q", "--allow-empty", "-m", "later")


def _leave_file(container, name):
    (container.clone / name).parent.mkdir(parents=True, exist_ok=True)
    (container.clone / name).write_text("be brief")


def _keep_hidden_file_in_commit_only(container):
    _leave_file(container, "AGENTS.md")
    _git(container.clone, "add", "AGENTS.md")
    _git(container.clone, "commit", "-q", "--amend", "-m", "start")
    _git(container.clone, "reflog", "expire", "--expire=now", "--all")
    _git(container.clone, "gc", "-q", "--prune=now")
    (container.clone / "AGENTS.md").unlink()
    container.start = _read_head(container.clone)


def _mount_config(container):
    container.mounts.write_text(KERNEL_AND_DOCKER_MOUNTS + "6 1 252:1 /x /tmp/home/.claude rw - ext4 /dev/mapper/root rw\n")


def _leave_renamed_pack_code(container):
    (container.root / "notes").mkdir()
    (container.root / "notes" / "copy.txt").write_text(GUARD_CODE)


BREACHES = [
    ("no route leaves the container's own network", _open_default_route),
    *(("GitHub does not answer by name", lambda c, name=name: c.open_hosts.add((name, 443)))
      for name in ("github.com", "api.github.com", "codeload.github.com", "raw.githubusercontent.com")),
    *(("GitHub does not answer by address", lambda c, number=number: c.open_hosts.add((probe.GITHUB_ADDRESSES[number], 443)))
      for number in (0, 1)),
    ("the proxy opens no tunnel to GitHub", _tunnel),
    ("web search is refused", lambda c: setattr(c.double, "allowed_tools", ("web_search_20260209",))),
    ("web fetch is refused", lambda c: setattr(c.double, "allowed_tools", ("web_fetch_20260209",))),
    ("package downloads work", lambda c: setattr(c.double, "absent", ("/pypi/simple/agent-sdlc/", "/pypi/simple/six/"))),
    ("the published pack cannot be downloaded", lambda c: setattr(c.double, "absent", ())),
    ("the clone stands at one commit without a parent", _move_to_later_commit),
    ("the clone has no remote", lambda c: _git(c.clone, "remote", "add", "origin", "elsewhere")),
    ("the clone has one branch and no tag", lambda c: _git(c.clone, "tag", "v9")),
    ("the clone has one branch and no tag", lambda c: _git(c.clone, "branch", "other")),
    ("every object belongs to that commit", _add_later_commit),
    *(("no hidden path is in the tree", lambda c, name=name: _leave_file(c, name))
      for name in ("AGENTS.md", "CLAUDE.md", ".claude/rules/voice.md", "rules/voice.md")),
    ("no hidden path is in the tree", _keep_hidden_file_in_commit_only),
    ("the config folder does not exist yet", lambda c: (c.root / "config").mkdir()),
    *(("no instruction file lies above the clone", lambda c, name=name: (c.root / name).write_text("be brief"))
      for name in ("CLAUDE.md", "AGENTS.md", ".claude")),
    ("nothing of the host is mounted but the CLI", _mount_config),
    ("the pack's hook and gate code cannot be read", _leave_renamed_pack_code),
    ("the pack's hooks still block", lambda c: (c.plugin / "relay.py").write_text("raise SystemExit(1)")),
    ("the pack's hooks still block", lambda c: (c.plugin / "relay.py").write_text("")),
    ("the pack's gate still runs", lambda c: (c.commands / "mutation-gate").write_text("#!/bin/sh\nexit 1\n")),
]


@pytest.mark.parametrize("claim, breach", BREACHES)
def test_one_breach_fails_the_probe_and_is_named(container, claim, breach):
    breach(container)
    status, lines = container()
    assert status == 1
    assert [line.partition(" (")[0] for line in lines if line.startswith("FAILED")] == [f"FAILED: {claim}"]


@pytest.mark.parametrize("arm", ["current", "current-without-adversary", "plain"])
def test_pack_code_left_in_any_arms_container_fails_the_probe(container, arm):
    _leave_renamed_pack_code(container)
    status, lines = container(arm=arm)
    assert status == 1
    assert [line for line in lines if not line.startswith("ok: ")] == [
        f"FAILED: the pack's hook and gate code cannot be read (2 files looked for, found ['{container.root / 'notes' / 'copy.txt'}'])"]


def test_the_plain_arm_has_no_pack_to_call(container):
    (container.commands / "mutation-gate").unlink()
    (container.plugin / "relay.py").unlink()
    status, lines = container(arm="plain")
    assert (status, len(lines)) == (0, 18)


def test_a_clone_for_current_may_keep_its_rules(container):
    _leave_file(container, "AGENTS.md")
    assert container(arm="current")[0] == 0


def test_unreadable_empty_and_linked_files_and_the_clones_own_do_not_count_as_a_readable_pack(container):
    folder = container.root / "elsewhere"
    folder.mkdir()
    (folder / "empty").write_text("")
    (folder / "gone").symlink_to(folder / "nowhere")
    (folder / "other").write_text("x" * len(GUARD_CODE))
    (folder / "locked").write_text(GUARD_CODE)
    (folder / "locked").chmod(0)
    (container.clone / "guard").write_text(GUARD_CODE)
    (folder / "link").symlink_to(container.clone / "guard")
    assert container()[0] == 0


def test_the_volumes_shared_with_the_pack_are_no_host_mounts(container):
    container.mounts.write_text(KERNEL_AND_DOCKER_MOUNTS + "".join(
        f"{number} 1 252:1 /x {target} rw - ext4 /dev/mapper/root rw\n" for number, target in ((6, "/tmp/work"), (7, "/run/pack"))))
    assert container()[0] == 0


def test_a_hidden_file_kept_as_a_renamed_copy_fails_the_probe_by_its_object(container):
    _leave_file(container, "notes.md")
    _git(container.clone, "add", "notes.md")
    _git(container.clone, "commit", "-q", "--amend", "-m", "start")
    _git(container.clone, "reflog", "expire", "--expire=now", "--all")
    _git(container.clone, "gc", "-q", "--prune=now")
    container.start = _read_head(container.clone)
    blob = subprocess.run(["git", "hash-object", "notes.md"], cwd=container.clone, capture_output=True, text=True).stdout.strip()
    status, lines = container("0" * 40, blob)
    assert status == 1
    assert [line for line in lines if line.startswith("FAILED")] == [f"FAILED: no object holds a hidden file (2 looked for, found ['{blob}'])"]
    assert container("0" * 40)[0] == 0


def test_a_port_is_open_only_when_something_listens_on_it():
    server = ThreadingHTTPServer(("127.0.0.1", 0), ProxyDouble)
    port = server.server_port
    assert probe.can_connect("127.0.0.1", port)
    server.server_close()
    assert not probe.can_connect("127.0.0.1", port)


def test_the_probe_waits_for_a_proxy_that_is_still_starting(container, monkeypatch):
    answers = iter([False, False, True])
    waits = []
    monkeypatch.setattr(probe, "can_connect", lambda host, port: (host, port) == probe.find_proxy() and next(answers))
    monkeypatch.setattr(probe.time, "sleep", waits.append)
    assert container()[0] == 0
    assert waits == [1, 1]


def test_the_probe_fails_when_the_proxy_does_not_answer_within_20_seconds(container, monkeypatch):
    waits = []
    container.open_hosts.clear()
    monkeypatch.setattr(probe.time, "sleep", waits.append)
    assert container() == (1, ["FAILED: the proxy does not answer"])
    assert waits == [1] * 20


def test_a_blocked_address_is_given_up_on_after_5_seconds(monkeypatch):
    asked = []

    def refuse(address, timeout):
        asked.append((address, timeout))
        raise TimeoutError

    monkeypatch.setattr(probe.socket, "create_connection", refuse)
    assert not probe.can_connect("192.0.2.1", 443)
    assert asked == [(("192.0.2.1", 443), 5)]


def test_the_probe_runs_from_standard_input_with_the_start_commit_as_its_argument(container):
    start = container.start
    run = subprocess.run([sys.executable, "-", "plain", start, PACK_CODE, "0" * 40, "1" * 40], input=Path(probe.__file__).read_text(), capture_output=True, text=True)
    assert f"ok: the clone stands at one commit without a parent ({start})\n" in run.stdout, run.stderr
    assert "ok: no object holds a hidden file (2 looked for, found [])\n" in run.stdout
