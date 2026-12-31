"""Intent: #651 — the pack answers the agent's hook and gate calls from a container of its own: the gate works on
a copy that has the rule files a Lean clone lacks, and nothing it does or holds shows in the agent's clone."""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

PACK = Path(__file__).resolve().parents[1] / "replay" / "pack"
sys.path.insert(0, str(PACK))

import host as harness  # noqa: E402
import relay  # noqa: E402

GATE = """#!/usr/bin/env python3
import os, pathlib, sys, time
pathlib.Path("seen").write_text(" ".join(sys.argv[1:]))
pathlib.Path("greet.py").write_text("mutant")
print(sorted(path.name for path in pathlib.Path().iterdir() if path.name != ".git"), os.environ.get("GIT_INDEX_FILE"))
print("gate: refused", file=sys.stderr)
while pathlib.Path(__file__).with_name("held").exists():
    time.sleep(0.01)
sys.exit(int("--fail" in sys.argv))
"""


def _git(root, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t", *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def _wait_until(holds):
    deadline = time.monotonic() + 10
    while not holds() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert holds()


@pytest.fixture
def pack(tmp_path, monkeypatch):
    run, clone, copy = tmp_path / "run", tmp_path / "clone", tmp_path / "copy"
    for folder in (run / "tree" / "bin", run / "tree" / "hooks", run / "rule_files" / "rules", clone, copy):
        folder.mkdir(parents=True)
    (run / "tree" / "bin" / "mutation-gate").write_text(GATE)
    (run / "rule_files" / "rules" / "voice.md").write_text("be brief")
    (run / "rule_files" / "greet.py").write_text("not over the agent's own")
    _git(clone, "init", "-q", "-b", "main")
    (clone / "greet.py").write_text("print('hi')")
    _git(clone, "add", "greet.py")
    _git(clone, "commit", "-qm", "start")
    hooks_file = run / "tree" / "hooks" / "hooks.json"
    monkeypatch.setenv("REPLAY_ADVERSARY", "off")
    monkeypatch.setenv("REPLAY_PACK_SOCKET", str(tmp_path / "socket"))
    servers = []

    def start(**hooks):
        hooks_file.write_text(json.dumps({"hooks": hooks}))
        server = harness.PackHost(str(tmp_path / "socket"), run, clone, copy, 7)
        servers.append(server)
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()

    def open_call(name, *args, payload="{}", cwd=copy, **env):
        command = tmp_path / name
        command.write_text((PACK / "relay.py").read_text())
        call = subprocess.Popen([sys.executable, str(command), *args], cwd=cwd, env={**os.environ, **env}, text=True,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        call.stdin.write(payload)
        call.stdin.close()
        call.stdin = None
        return call

    def call(*args, **options):
        started = open_call(*args, **options)
        out, err = started.communicate(timeout=20)
        return started.returncode, out, err

    start.call, start.open_call = call, open_call
    start.run, start.clone, start.copy, start.held = run, clone, copy, run / "tree" / "bin" / "held"
    start.calls = lambda: [json.loads(line) for line in (run / "calls.jsonl").read_text().splitlines()]
    yield start
    start.held.unlink(missing_ok=True)
    for server in servers:
        server.shutdown()
        server.server_close()


def _command(text, matcher=None):
    return {**({"matcher": matcher} if matcher else {}), "hooks": [{"type": "command", "command": text}]}


def test_the_gate_reads_the_rules_in_its_copy_and_leaves_the_agents_clone_as_it_was(pack):
    pack()
    assert pack.call("mutation-gate", "--staged", GIT_INDEX_FILE=".git/other") == (
        0, "['greet.py', 'rules', 'seen'] .git/other\n", "gate: refused\n")
    assert (pack.copy / "greet.py").read_text() == "mutant"
    assert (pack.clone / "greet.py").read_text() == "print('hi')"
    assert _git(pack.clone, "status", "--porcelain") == ""
    assert _git(pack.clone, "symbolic-ref", "HEAD") == "refs/heads/main"
    assert _git(pack.copy, "symbolic-ref", "HEAD") == "refs/heads/7-replay"
    assert _git(pack.copy, "rev-parse", "HEAD") == _git(pack.clone, "rev-parse", "HEAD")


def test_the_next_call_sees_what_the_agent_changed_and_nothing_the_gate_left(pack):
    pack(PreToolUse=[_command("ls; cat greet.py")])
    pack.call("mutation-gate", "--staged")
    (pack.clone / "greet.py").write_text("print('hello')")
    assert pack.call("relay.py", "PreToolUse")[1] == "greet.py\nrules\nprint('hello')"


def test_a_hook_during_a_gate_run_copies_nothing_over_the_gates_mutant(pack):
    pack(PreToolUse=[_command("cat greet.py")])
    pack.held.touch()
    gate = pack.open_call("mutation-gate", "--staged")
    _wait_until(lambda: (pack.copy / "seen").exists())
    _wait_until(lambda: (pack.copy / "greet.py").read_text() == "mutant")
    assert pack.call("relay.py", "PreToolUse")[1] == "mutant"
    pack.held.unlink()
    gate.communicate(timeout=20)
    assert pack.call("relay.py", "PreToolUse")[1] == "print('hi')"


def test_the_gate_that_runs_when_the_agent_stops_keeps_its_mutant_too(pack):
    pack(Stop=[_command("printf mutant > greet.py; touch seen; while [ -e $CLAUDE_PLUGIN_ROOT/bin/held ]; do sleep 0.01; done")],
         PreToolUse=[_command("cat greet.py")])
    pack.held.touch()
    stop = pack.open_call("relay.py", "Stop")
    _wait_until(lambda: (pack.copy / "seen").exists())
    assert pack.call("relay.py", "PreToolUse")[1] == "mutant"
    pack.held.unlink()
    stop.communicate(timeout=20)


def test_a_call_is_recorded_with_the_seconds_it_took(pack):
    pack(PreToolUse=[_command("sleep 1")])
    pack.call("relay.py", "PreToolUse")
    assert 1 <= pack.calls()[0]["seconds"] <= 3


def test_a_pack_that_hangs_up_without_a_status_fails_the_call_but_does_not_block_the_tool(tmp_path, monkeypatch):
    address = str(tmp_path / "socket")
    monkeypatch.setenv("REPLAY_PACK_SOCKET", address)
    with relay.socket.socket(relay.socket.AF_UNIX) as server:
        server.bind(address)
        server.listen()
        call = subprocess.Popen([sys.executable, str(PACK / "relay.py"), "PreToolUse"])
        connection, _ = server.accept()
        connection.recv(65536)
        connection.close()
        assert call.wait(timeout=20) == 1


def test_a_gate_whose_caller_was_killed_stops_too(pack):
    pack()
    pack.held.touch()
    gate = pack.open_call("mutation-gate", "--staged")
    _wait_until(lambda: (pack.copy / "seen").exists())
    gate.kill()
    gate.communicate()
    _wait_until(lambda: (pack.run / "calls.jsonl").exists())
    call, = pack.calls()
    assert (call["kind"], call["args"], call["status"]) == ("gate", ["--staged"], -15)


@pytest.mark.parametrize("tool, status, answer", [("Bash", 2, "first second "), ("Write", 5, "second "), ("Read", 0, "")])
def test_the_packs_own_matchers_pick_the_hooks_and_one_that_blocks_wins(pack, tool, status, answer):
    pack(PreToolUse=[_command("printf 'first '; exit 2", "Bash"), _command("printf 'second '; exit 5", "Bash|Write"), _command("exit 2", "Ba")])
    assert pack.call("relay.py", "PreToolUse", payload=json.dumps({"tool_name": tool}))[:2] == (status, answer)
    assert [(call["kind"], call["args"], call["status"]) for call in pack.calls()] == [("hook", ["PreToolUse"], status)]


def test_each_hook_reads_the_whole_payload_and_finds_the_pack(pack):
    pack(Stop=[_command("cat"), _command("cat; ls $CLAUDE_PLUGIN_ROOT")])
    assert pack.call("relay.py", "Stop", payload='{"cwd": "x"}') == (0, '{"cwd": "x"}{"cwd": "x"}bin\nhooks\n', "")
    assert pack.call("relay.py", "SessionStart") == (0, "", "")


def test_a_call_from_a_folder_the_pack_does_not_have_runs_in_its_copy(pack, tmp_path):
    pack(PreToolUse=[_command("pwd")])
    gone = tmp_path / "gone"
    gone.mkdir()
    call = pack.open_call("relay.py", "PreToolUse", cwd=gone, payload="{}")
    out, _ = call.communicate(timeout=20)
    assert out == f"{gone}\n"
    absent = {"kind": "hook", "args": ["PreToolUse"], "cwd": str(tmp_path / "absent"), "env": {}}
    with (tmp_path / "out").open("w+") as answer, (tmp_path / "in").open("w+") as payload:
        payload.write("{}")
        payload.seek(0)
        with relay.connect(str(tmp_path / "socket")) as host:
            relay.socket.send_fds(host, [json.dumps(absent).encode()], [payload.fileno(), answer.fileno(), answer.fileno()])
            host.sendall(b"\n")
            assert host.makefile().read() == "0"
    assert (tmp_path / "out").read_text() == f"{pack.copy}\n"


def test_a_pack_that_never_answers_ends_the_call_with_an_error(monkeypatch, tmp_path):
    waits = []
    monkeypatch.setattr(relay.time, "sleep", waits.append)
    with pytest.raises(SystemExit, match="the pack does not answer"):
        relay.connect(str(tmp_path / "nothing"))
    assert waits == [0.1] * 100


def _run_shim(name, *args, text="", **env):
    path = f"{PACK / 'shims'}:{os.environ['PATH']}"
    return subprocess.run([str(PACK / "shims" / name), *args], input=text, env={**os.environ, "PATH": path, **env}, capture_output=True, text=True)


@pytest.mark.parametrize("adversary, args, passed_on", [
    ("off", ["--staged"], "--staged --no-adversary"), ("on", ["--staged"], "--staged"), ("off", [], "--no-adversary"),
    ("off", ["vocabulary", "lookup", "x"], "vocabulary lookup x"),
])
def test_the_adversary_is_switched_off_for_gate_runs_only(tmp_path, adversary, args, passed_on):
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "mutation-gate").write_text("import sys; print(' '.join(sys.argv[1:]))")
    assert _run_shim("mutation-gate", *args, REPLAY_ADVERSARY=adversary, CLAUDE_PLUGIN_ROOT=str(tmp_path)).stdout == f"{passed_on}\n"


def test_gh_shows_the_ticket_and_refuses_everything_else(tmp_path):
    (tmp_path / "issue.json").write_text("the ticket")
    assert _run_shim("gh", "issue", "view", "7", REPLAY_PACK_RUN=str(tmp_path)).stdout == "the ticket"
    refused = _run_shim("gh", "pr", "list", REPLAY_PACK_RUN=str(tmp_path))
    assert (refused.returncode, refused.stdout) == (1, "")


def test_a_test_command_written_for_docker_runs_here_with_its_settings_and_without_the_shims():
    script = "import os, shutil; print(os.environ['A'], os.environ['B'], shutil.which('docker'))"
    command = (
        "printf 'FROM x' | docker build -q -t image - && docker run --name n -e A=1=2 --rm -u 1:1 -v x:/repo -w /repo "
        f'-e B="b c" image {sys.executable} -c "{script}"; docker rm -f n'
    )
    path = f"{PACK / 'shims'}:{Path(sys.executable).parent}:/usr/bin:/bin"
    run = subprocess.run(["sh", "-c", command], env={"PATH": path}, capture_output=True, text=True)
    assert (run.stdout, run.stderr) == ("1=2 b c None\n", "")
