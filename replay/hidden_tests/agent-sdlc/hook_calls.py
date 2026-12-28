import json
import os
import re
import subprocess

from gate_repo import CHECKOUT


def find_refusals(command: str) -> list[str]:
    entries = json.loads((CHECKOUT / "hooks" / "hooks.json").read_text())["hooks"]["PreToolUse"]
    hooks = [h["command"] for e in entries if re.fullmatch(e.get("matcher") or ".*", "Bash") for h in e["hooks"]]
    payload = json.dumps({"tool_name": "Bash", "cwd": "/tmp", "tool_input": {"command": command}})
    refusals = []
    for hook in hooks:
        run = subprocess.run(
            ["sh", "-c", hook], input=payload, cwd="/tmp", capture_output=True, text=True,
            env={**os.environ, "CLAUDE_PLUGIN_ROOT": str(CHECKOUT)},
        )
        if run.returncode == 2 or re.search(r'"permissionDecision":\s*"deny"', run.stdout):
            refusals.append(f"{hook}: {run.stderr}{run.stdout}")
    return refusals
