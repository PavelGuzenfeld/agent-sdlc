"""Stand-ins on PATH for `docker` and `claude`: container paths and the proxy's address map to a folder
and a port on this machine, and `claude` runs its Bash tool calls and its plugin's hooks for real.
Both containers see /tmp/work, so the relay is told here where the pack's one lies."""

import contextlib
import json
import os
import re
import shutil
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


CONTAINER_PATHS = ("/tmp/work", "/tmp/home", "/usr/local/bin", "/opt/agent-sdlc", "/run/pack")
PACK_WORK = f"{STATE}/pack-work"


def localize(text, container=""):
    for source, target in re.findall(r"-v (/\S+):(/opt/\w+)", read_start(container)):
        text = text.replace(target, source)
    if container.endswith("-pack"):
        text = text.replace("/tmp/work", PACK_WORK).replace("/shared/work", "/tmp/work")
    for inside in CONTAINER_PATHS:
        text = text.replace(inside, f"{STATE}{inside}")
    return text.replace("http://proxy:8080", f"http://127.0.0.1:{PORT}")


def read_start(container):
    log = STATE / "docker.log"
    return next((line for line in log.read_text().splitlines() if f"run -d --init --name {container} " in line), "")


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
        for target in (value.split(":")[1] for flag, value in flags if flag == "-v" and not value.startswith("/")):
            Path(localize(target, dict(flags)["--name"])).mkdir(parents=True, exist_ok=True)
        (STATE / f"{dict(flags)['--name']}.json").write_text(json.dumps(dict(item.split("=", 1) for item in settings)))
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
        started = STATE / ("proxy.pid" if rest[0].endswith("-proxy") else f"{rest[0]}.pid")
        process = int(started.read_text())
        os.kill(process, signal.SIGTERM)
        wait_until(lambda: not Path(f"/proc/{process}/cmdline").exists() or not Path(f"/proc/{process}/cmdline").read_bytes())
    elif command == "logs":
        print((STATE / "proxy.err").read_text())
    elif command == "cp":
        source, target = (localize(path.partition(":")[2]) if ":" in path else path for path in rest)
        (Path(target) if source.endswith("/.") else Path(target).parent).mkdir(parents=True, exist_ok=True)
        subprocess.run(["cp", "-r", source, target], check=True)
        for relay in [Path(target, "relay.py"), Path(target)] if "agent-sdlc" in target or "mutation-gate" in target else []:
            if relay.is_file():
                relay.write_text(relay.read_text().replace("os.getcwd()", f"os.getcwd().replace('{STATE}/tmp/work', '{PACK_WORK}')"))
    elif command == "rm":
        for pid in STATE.glob("*-pack.pid"):
            with contextlib.suppress(ProcessLookupError):
                os.killpg(int(pid.read_text()), signal.SIGKILL)
        for folder in ("tmp", "opt", "usr", "run", "pack-work"):
            shutil.rmtree(STATE / folder, ignore_errors=True)
    elif command == "exec":
        container = rest[0]
        words = [localize(word, container) for word in rest[1:]]
        if words[0] == "chown":
            return
        env = {name: localize(value) for name, value in json.loads((STATE / f"{container}.json").read_text()).items()}
        where = next((localize(value) for flag, value in flags if flag == "-w"), None)
        for name, _, value in (value.partition("=") for flag, value in flags if flag == "-e"):
            env[name] = value or os.environ[name]
        outer = {name: value for name, value in os.environ.items() if name != "CLAUDE_CODE_OAUTH_TOKEN"}
        outer["PATH"] = f"{STATE}/usr/local/bin:{outer['PATH']}"
        if words[:2] == ["python3", "-"]:
            if words[2] not in ("plain", "review"):
                subprocess.run(["mutation-gate", "--gated-files"], cwd=where, env={**outer, **env}, check=True)
            print(f"ok: probed {words[2]} at {words[3]}")
            started = socket.socket().connect_ex(("127.0.0.1", int(PORT))) == 0
            sys.exit(int(os.environ.get("PROBE_STATUS", "0")) if started else 1)
        started = subprocess.Popen(words, cwd=where, env={**outer, **env}, start_new_session=("-d", "") in flags)
        if ("-d", "") in flags:
            (STATE / f"{container}.pid").write_text(str(started.pid))
        else:
            sys.exit(started.wait())


def ask_model(model, messages):
    body = {"model": model, "messages": messages, "stream": True,
            "output_config": {"effort": os.environ["CLAUDE_CODE_EFFORT_LEVEL"]}, "tools": [{"name": "Bash"}],
            "system": [{"type": "text", "text": "be useful"}]}
    if not os.environ.get("CLAUDE_CODE_DISABLE_CLAUDE_MDS"):
        body["system"] += [{"type": "text", "text": path.read_text()} for path in Path().glob("AGENTS.md")]
    token = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")
    if not token and "ANTHROPIC_API_KEY" not in os.environ:
        sys.exit("Not logged in")
    login = {"Authorization": f"Bearer {token}"} if token else {"X-Api-Key": os.environ["ANTHROPIC_API_KEY"]}
    login |= dict([os.environ["ANTHROPIC_CUSTOM_HEADERS"].split(": ")])
    request = urllib.request.Request(os.environ["ANTHROPIC_BASE_URL"] + "/v1/messages?beta=true",
                                     json.dumps(body).encode(), {"content-type": "application/json", **login})
    with urllib.request.urlopen(request) as answer:
        events = [json.loads(line[5:]) for line in answer.read().splitlines() if line.startswith(b"data:")]
    block, delta = events[1]["content_block"], events[2]["delta"]
    return {**block, "input": json.loads(delta["partial_json"])} if "partial_json" in delta else {**block, "text": delta["text"]}


def run_hooks(args, event, payload):
    """Claude Code takes the login out of what a hook and a Bash command inherit."""
    if "--plugin-dir" not in args:
        return ""
    plugin = Path(args[args.index("--plugin-dir") + 1])
    for group in json.loads((plugin / "hooks" / "hooks.json").read_text())["hooks"].get(event, []):
        for hook in group["hooks"]:
            env = {**strip_login(), "CLAUDE_PLUGIN_ROOT": str(plugin)}
            run = subprocess.run(hook["command"], shell=True, input=json.dumps(payload), capture_output=True, text=True, env=env)
            if run.returncode == 2:
                return run.stderr
    return ""


def list_plugins(args):
    if "--plugin-dir" not in args:
        return []
    manifest = Path(args[args.index("--plugin-dir") + 1], ".claude-plugin", "plugin.json")
    return [{"name": json.loads(manifest.read_text())["name"], "source": "inline"}]


def strip_login():
    return {name: value for name, value in os.environ.items() if name != "CLAUDE_CODE_OAUTH_TOKEN"}


def claude(*args):
    with (STATE / "claude.jsonl").open("a") as log:
        log.write(json.dumps({"args": args, "env": dict(os.environ)}) + "\n")
    session = next((args[args.index(option) + 1] for option in ("--session-id", "--resume") if option in args), "nested")
    history = Path(os.environ["CLAUDE_CONFIG_DIR"], f"history-{session}.json")
    history.parent.mkdir(parents=True, exist_ok=True)
    messages = json.loads(history.read_text()) if "--resume" in args else []
    messages.append({"role": "user", "content": sys.stdin.read() if args[1].startswith("--") else args[1]})
    print(json.dumps({"type": "system", "subtype": "init", "mcp_servers": [], "session_id": str(uuid.uuid4()),
                      "plugins": [{"name": "stock", "source": "stock" "@builtin"}, *list_plugins(args)]}))
    failed = False
    try:
        while (block := ask_model(args[args.index("--model") + 1], messages))["type"] == "tool_use":
            print(json.dumps({"type": "assistant", "message": {"content": [block]}}))
            answer = run_hooks(args, "PreToolUse", {"tool_name": "Bash", "tool_input": block["input"]})
            if not answer:
                run = subprocess.run(block["input"]["command"], shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=strip_login())
                answer = f"exit {run.returncode}: {run.stdout}"
            messages += [{"role": "assistant", "content": [block]}, {"role": "user", "content": answer}]
        messages.append({"role": "assistant", "content": [block]})
        text = block["text"]
        run_hooks(args, "Stop", {"tool_name": ""})
    except urllib.error.HTTPError as error:
        failed, text = True, error.read().decode()
    history.write_text(json.dumps(messages))
    print(json.dumps({"type": "result", "is_error": failed, "result": text}))
    sys.exit(int(failed))


if __name__ == "__main__":
    {"docker": docker, "claude": claude}[Path(sys.argv[0]).name](*sys.argv[1:])
