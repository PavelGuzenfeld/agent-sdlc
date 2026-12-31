#!/usr/bin/env python3
"""All the agent's container holds of the pack: it hands a hook event or a gate call to the pack's container."""

import json
import os
import socket
import sys
import time
from pathlib import Path

CONNECT_TRIES = 100
SECONDS_BETWEEN_TRIES = 0.1
STANDARD_STREAMS = [0, 1, 2]


def connect(address: str) -> socket.socket:
    for attempt in range(CONNECT_TRIES):
        host = socket.socket(socket.AF_UNIX)
        try:
            host.connect(address)
            return host
        except (FileNotFoundError, ConnectionRefusedError):
            host.close()
            time.sleep(SECONDS_BETWEEN_TRIES)
    sys.exit("relay: the pack does not answer")


def main() -> int:
    request = {
        "kind": "gate" if Path(sys.argv[0]).name == "mutation-gate" else "hook",
        "args": sys.argv[1:],
        "cwd": os.getcwd(),
        "env": {name: value for name, value in os.environ.items() if name.startswith("GIT_")},
    }
    with connect(os.environ["REPLAY_PACK_SOCKET"]) as host:
        socket.send_fds(host, [json.dumps(request).encode() + b"\n"], STANDARD_STREAMS)
        answer = host.makefile().read()
    return int(answer) if answer else 1


if __name__ == "__main__":
    sys.exit(main())
