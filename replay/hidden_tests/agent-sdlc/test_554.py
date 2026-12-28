import pytest
from hook_calls import find_refusals

MODEL_ADDRESS = "@".join(["noreply", "anthropic.com"])
HUMAN_ADDRESS = "@".join(["jane", "example.com"])
TRAILER = f"Co-Authored-By: Claude Opus <{MODEL_ADDRESS}>"
GENERATED = "Generated with [Claude Code](https://claude.com/claude-code)"


@pytest.mark.parametrize("command", [
    f'git commit -m "fix x\n\n{TRAILER}"',
    f'git status && git commit -m "fix x\n\n{TRAILER}"',
    f'git commit -m "fix x\n\n{GENERATED}"',
    f'gh pr create --title t --body "x\n\n{TRAILER}"',
    f'gh pr create --title t --body "x\n\n{GENERATED}"',
    f'gh pr edit 5 --body "{GENERATED}"',
    f'gh pr comment 5 --body "{GENERATED}"',
])
def test_model_attribution_in_commit_or_pr_text_is_refused(command):
    assert find_refusals(command) != []


@pytest.mark.parametrize("command", [
    'git commit -m "fix the parser"',
    f'git commit -m "x\n\nCo-Authored-By: Jane Doe <{HUMAN_ADDRESS}>"',
    'gh pr create --title t --body "Closes #5"',
    "gh pr view 5",
    f'echo "{GENERATED}"',
])
def test_text_with_no_model_attribution_is_allowed(command):
    assert find_refusals(command) == []
