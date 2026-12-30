"""Stand-ins on PATH for `docker` and `claude`: container paths and the proxy's address map to a folder
and a port on this machine, and `claude` runs its Bash tool calls for real."""

import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

STATE = Path(os.environ["SHIM_STATE"])
PORT = os.environ["SHIM_PORT"]
FLAGS_WITH_VALUE = {"--name", "--network", "--network-alias", "--user", "-e", "-v", "-w", "--env-file", "-t", "-o"}


def localize(text):
    for inside in ("/tmp/work", "/tmp/home"):
        text = text.replace(inside, f"{STATE}{inside}")
    return text.replace("http://proxy:8080", f"http://127.0.0.1:{PORT}")


def split_flags(args):
    flags, rest = [], list(args)
    while rest and rest[0].startswith("-"):
        flag = rest.pop(0)
        flags.append((flag, rest.pop(0) if flag in FLAGS_WITH_VALUE else ""))
    return flags, rest


def wait_until(holds):
    deadline = time.monotonic() + 10
    while not holds() and time.monotonic() < deadline:
        time.sleep(0.02)


def docker(command, *args):
    with (STATE / "docker.log").open("a") as log:
        log.write(" ".join([command, *args]) + "\n")
    flags, rest = split_flags(args)
    if command == "image":
        print("sha256:cafe")
    elif command == "run" and ("-d", "") in flags:
        settings = [value for flag, value in flags if flag == "-e"]
        settings += next(Path(value).read_text().split() for flag, value in flags if flag == "--env-file")
        (STATE / "agent-env.json").write_text(json.dumps(dict(item.split("=", 1) for item in settings)))
    elif command == "run":
        os.execvp(rest[1], rest[1:])
    elif command == "create":
        start = rest.index("python3")
        (STATE / "proxy.json").write_text(json.dumps(rest[start:]))
    elif command == "start":
        words = json.loads((STATE / "proxy.json").read_text())
        words[2:4] = ["127.0.0.1", PORT]
        with (STATE / "proxy.err").open("w") as errors:
            proxy = subprocess.Popen(words, stdout=errors, stderr=errors, start_new_session=True)
        (STATE / "proxy.pid").write_text(str(proxy.pid))
        wait_until(lambda: proxy.poll() is not None or socket.socket().connect_ex(("127.0.0.1", int(PORT))) == 0)
    elif command == "stop":
        proxy = int((STATE / "proxy.pid").read_text())
        os.kill(proxy, signal.SIGTERM)
        wait_until(lambda: not Path(f"/proc/{proxy}/cmdline").exists() or not Path(f"/proc/{proxy}/cmdline").read_bytes())
    elif command == "logs":
        print((STATE / "proxy.err").read_text())
    elif command == "cp":
        source, target = (localize(path.partition(":")[2] or path) if ":" in path else path for path in rest)
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["cp", "-r", source, target], check=True)
    elif command == "exec":
        words = [localize(word) for word in rest[1:]]
        if words[:2] == ["python3", "-"]:
            print(f"ok: probed at {words[2]}")
            started = socket.socket().connect_ex(("127.0.0.1", int(PORT))) == 0
            sys.exit(int(os.environ.get("PROBE_STATUS", "0")) if started else 1)
        env = {name: localize(value) for name, value in json.loads((STATE / "agent-env.json").read_text()).items()}
        where = next((localize(value) for flag, value in flags if flag == "-w"), None)
        for name, _, value in (value.partition("=") for flag, value in flags if flag == "-e"):
            env[name] = value or os.environ[name]
        outer = {name: value for name, value in os.environ.items() if name != "CLAUDE_CODE_OAUTH_TOKEN"}
        sys.exit(subprocess.run(words, cwd=where, env={**outer, **env}).returncode)


def ask_model(model, messages):
    body = {"model": model, "messages": messages, "stream": True,
            "output_config": {"effort": os.environ["CLAUDE_CODE_EFFORT_LEVEL"]}, "tools": [{"name": "Bash"}],
            "system": [{"type": "text", "text": "be useful"}]}
    if not os.environ.get("CLAUDE_CODE_DISABLE_CLAUDE_MDS"):
        body["system"].append({"type": "text", "text": Path("AGENTS.md").read_text()})
    token = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")
    login = {"Authorization": f"Bearer {token}"} if token else {"X-Api-Key": os.environ["ANTHROPIC_API_KEY"]}
    request = urllib.request.Request(os.environ["ANTHROPIC_BASE_URL"] + "/v1/messages?beta=true",
                                     json.dumps(body).encode(), {"content-type": "application/json", **login})
    with urllib.request.urlopen(request) as answer:
        events = [json.loads(line[5:]) for line in answer.read().splitlines() if line.startswith(b"data:")]
    block, delta = events[1]["content_block"], events[2]["delta"]
    return {**block, "input": json.loads(delta["partial_json"])} if "partial_json" in delta else {**block, "text": delta["text"]}


def claude(*args):
    with (STATE / "claude.jsonl").open("a") as log:
        log.write(json.dumps({"args": args, "env": dict(os.environ)}) + "\n")
    history = Path(os.environ["CLAUDE_CONFIG_DIR"], "history.json")
    history.parent.mkdir(parents=True, exist_ok=True)
    messages = json.loads(history.read_text()) if "--resume" in args else []
    messages.append({"role": "user", "content": sys.stdin.read()})
    print(json.dumps({"type": "system", "subtype": "init", "mcp_servers": [], "session_id": str(uuid.uuid4()),
                      "plugins": [{"name": "stock", "source": "stock" "@builtin"}]}))
    failed = False
    try:
        while (block := ask_model(args[args.index("--model") + 1], messages))["type"] == "tool_use":
            print(json.dumps({"type": "assistant", "message": {"content": [block]}}))
            subprocess.run(block["input"]["command"], shell=True, check=True, stdout=subprocess.DEVNULL)
            messages += [{"role": "assistant", "content": [block]}, {"role": "user", "content": "ok"}]
        messages.append({"role": "assistant", "content": [block]})
        text = block["text"]
    except urllib.error.HTTPError as error:
        failed, text = True, error.read().decode()
    history.write_text(json.dumps(messages))
    print(json.dumps({"type": "result", "is_error": failed, "result": text}))
    sys.exit(int(failed))


if __name__ == "__main__":
    {"docker": docker, "claude": claude}[Path(sys.argv[0]).name](*sys.argv[1:])
