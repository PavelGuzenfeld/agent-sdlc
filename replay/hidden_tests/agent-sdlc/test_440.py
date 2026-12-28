import json
import subprocess

import pytest
from gate_repo import CHECKOUT


def _guard(command: str) -> int:
    return subprocess.run(
        ["sh", str(CHECKOUT / "bin" / "bare-rm-guard.sh")],
        input=json.dumps({"tool_name": "Bash", "tool_input": {"command": command}}), capture_output=True, text=True,
    ).returncode


@pytest.mark.parametrize("command", [
    "FOO=1 rm x", "A=1 B=2 rm x", "echo `rm x`", "true && FOO=1 rm x",
])
def test_rm_behind_an_env_assignment_or_in_backticks_is_blocked(command):
    assert _guard(command) == 2


@pytest.mark.parametrize("command", [
    "command rm x", "FOO=1 command rm x", 'echo "FOO=1 rm x"', "echo 'a `rm x`'", "FOO=1 ls",
])
def test_a_command_that_never_reaches_the_alias_is_allowed(command):
    assert _guard(command) == 0


def test_a_plain_rm_is_still_blocked():
    assert _guard("rm x") == 2
