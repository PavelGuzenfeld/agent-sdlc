"""Runs the pinned pack's hooks and gate for the agent, in a container the agent cannot look into.
The gate works on a copy of the clone, which also gets the rule files a Lean clone goes without."""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import select
import signal
import socket
import socketserver
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

BLOCKED = 2
STREAMS = ("stdin", "stdout", "stderr")
GATE_EVENT = "Stop"


class PackHost(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def __init__(self, address: str, run: Path, shared: Path, copy: Path, issue: int):
        super().__init__(address, Handler)
        self.run_folder, self.pack = run, run / "tree"
        self.shims = Path(__file__).resolve().parent / "shims"
        self.shared, self.copy, self.issue = shared, copy, issue
        self.hooks = json.loads((self.pack / "hooks" / "hooks.json").read_text())["hooks"]
        self.env = {
            **os.environ, "PATH": f"{self.shims}:{os.environ['PATH']}",
            "CLAUDE_PLUGIN_ROOT": str(self.pack), "REPLAY_PACK_RUN": str(run),
        }
        self.lock = threading.Lock()
        self.gates_running = 0

    def sync(self) -> None:
        """The branch carries the ticket's number, because the gate reads its adversary's intent from there."""
        subprocess.run(["rsync", "-a", "--checksum", "--delete", f"{self.shared}/", f"{self.copy}/"], check=True)
        subprocess.run(["rsync", "-a", "--ignore-existing", f"{self.run_folder}/rule_files/", f"{self.copy}/"], check=True)
        branch = f"refs/heads/{self.issue}-replay"
        for command in (["update-ref", branch, "HEAD"], ["symbolic-ref", "HEAD", branch]):
            subprocess.run(["git", *command], cwd=self.copy, check=True)

    @contextmanager
    def synced_copy(self, is_gate: bool) -> Iterator[None]:
        """A running gate holds mutants in the copy, so nothing is copied over it until it ends."""
        with self.lock:
            if not self.gates_running:
                self.sync()
            self.gates_running += is_gate
        try:
            yield
        finally:
            with self.lock:
                self.gates_running -= is_gate

    def list_hook_commands(self, event: str, tool: str) -> list[str]:
        return [
            hook["command"] for group in self.hooks.get(event, [])
            if re.fullmatch(group.get("matcher") or ".*", tool) for hook in group["hooks"]
        ]

    def record(self, **entry: object) -> None:
        with self.lock, (self.run_folder / "calls.jsonl").open("a") as log:
            log.write(json.dumps(entry) + "\n")


def run_until_hangup(connection: socket.socket, command: list[str], **options: object) -> int:
    """The agent's side hangs up when its command is stopped, and a gate left alone would go on mutating."""
    child = subprocess.Popen(command, start_new_session=True, **options)
    ended = os.pidfd_open(child.pid)
    try:
        ready, _, _ = select.select([ended, connection], [], [])
        if ended not in ready:
            os.killpg(child.pid, signal.SIGTERM)
        return child.wait()
    finally:
        os.close(ended)


class Handler(socketserver.BaseRequestHandler):
    server: PackHost

    def handle(self) -> None:
        received, streams, _, _ = socket.recv_fds(self.request, io.DEFAULT_BUFFER_SIZE, len(STREAMS))
        try:
            while not received.endswith(b"\n"):
                received += self.request.recv(io.DEFAULT_BUFFER_SIZE)
            self.answer(json.loads(received), streams)
        finally:
            for stream in streams:
                os.close(stream)

    def answer(self, request: dict, streams: list[int]) -> None:
        kind, args = request["kind"], request["args"]
        started = time.monotonic()
        with self.server.synced_copy(is_gate=kind == "gate" or args == [GATE_EVENT]):
            cwd = Path(request["cwd"])
            options = {"cwd": cwd if cwd.is_dir() else self.server.copy, "env": {**self.server.env, **request["env"]}}
            run = self.run_gate if kind == "gate" else self.run_hooks
            status = run(args, streams, options)
        self.server.record(kind=kind, args=args, status=status, seconds=round(time.monotonic() - started))
        self.request.sendall(str(status).encode())

    def run_gate(self, args: list[str], streams: list[int], options: dict) -> int:
        stdin, stdout, stderr = streams
        return run_until_hangup(self.request, [str(self.server.shims / "mutation-gate"), *args], stdin=stdin, stdout=stdout, stderr=stderr, **options)

    def run_hooks(self, args: list[str], streams: list[int], options: dict) -> int:
        """Claude Code runs an event's hooks side by side and one that exits 2 blocks; here they take turns."""
        stdin, stdout, stderr = streams
        statuses = [0]
        with tempfile.TemporaryFile() as payload, open(stdin, "rb", closefd=False) as sent:
            payload.write(sent.read())
            payload.seek(0)
            tool = json.load(payload).get("tool_name", "")
            for command in self.server.list_hook_commands(args[0], tool):
                payload.seek(0)
                statuses.append(run_until_hangup(self.request, ["sh", "-c", command], stdin=payload, stdout=stdout, stderr=stderr, **options))
        return BLOCKED if BLOCKED in statuses else max(statuses, key=abs)


def main() -> None:
    parser = argparse.ArgumentParser(prog="host")
    parser.add_argument("address")
    parser.add_argument("run", type=Path)
    parser.add_argument("shared", type=Path)
    parser.add_argument("copy", type=Path)
    parser.add_argument("issue", type=int)
    args = parser.parse_args()
    with PackHost(args.address, args.run, args.shared, args.copy, args.issue) as host:
        host.serve_forever()


if __name__ == "__main__":
    main()
