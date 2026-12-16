#!/usr/bin/env sh
set -eu

dir="$(cd "$(dirname "$0")/.." && pwd)"
failures=0

hook_cmd=$(jq -r '.hooks.PreToolUse[] | select(.matcher == "Bash") | .hooks[].command | select(contains("model-attribution-guard.sh"))' "$dir/hooks/hooks.json")
[ -n "$hook_cmd" ] || { echo "FAIL: hooks/hooks.json has no Bash PreToolUse entry for model-attribution-guard" >&2; exit 1; }

run_hook() {
    jq -n --arg c "$1" '{tool_name: "Bash", tool_input: {command: $c}}' \
        | CLAUDE_PLUGIN_ROOT="$dir" sh -c "$hook_cmd"
}

expect_block() {
    set +e
    stderr=$(run_hook "$2" 2>&1 >/dev/null)
    code=$?
    set -e
    if [ "$code" -ne 2 ]; then
        echo "FAIL: $1 (expected exit 2, got $code)" >&2
        failures=$((failures + 1))
    elif ! printf '%s' "$stderr" | grep -Fq -- "model-attribution-guard:"; then
        echo "FAIL: $1 (stderr lacks the prefix): $stderr" >&2
        failures=$((failures + 1))
    fi
}

expect_allow() {
    set +e
    stderr=$(run_hook "$2" 2>&1 >/dev/null)
    code=$?
    set -e
    if [ "$code" -ne 0 ]; then
        echo "FAIL: $1 (expected exit 0, got $code): $stderr" >&2
        failures=$((failures + 1))
    fi
}

expect_block "commit with Claude trailer"   'git commit -m "fix x

Co-Authored-By: Claude Sonnet 5.5"'
expect_block "commit trailer lower case"    'git commit -m "fix x

co-authored-by: claude"'
expect_block "commit trailer in heredoc"    'git commit -m "$(cat <<EOF
fix x

Co-Authored-By: Claude Opus
EOF
)"'
expect_block "commit trailer GPT"           'git commit -m "fix x

Co-authored-by: GPT-5"'
expect_block "commit after chain"           'git status && git commit -m "x

Co-Authored-By: Claude"'
expect_block "commit with -C flag before"   'git -C /tmp/w commit -m "x

Co-Authored-By: Claude"'
expect_block "pr create generated with"     'gh pr create --title t --body "x

🤖 Generated with [Claude Code](https://claude.com/claude-code)"'
expect_block "pr edit generated with"       'gh pr edit 5 --body "Generated with Claude Code"'
expect_block "pr comment generated with"    'gh pr comment 5 --body "lgtm, generated with Claude Code"'
expect_block "pr create trailer"            'gh pr create --body "x

Co-Authored-By: Claude"'

expect_allow "plain commit"                 'git commit -m "fix the parser"'
expect_allow "human co-author"              'git commit -m "x

Co-authored-by: Jane Doe"'
expect_allow "plain pr create"              'gh pr create --title t --body "Closes #5"'
expect_allow "pr view"                      'gh pr view 5'
expect_allow "echo of the phrase"           'echo "Generated with Claude Code"'
expect_allow "grep for the trailer"         'grep -rn "Co-Authored-By: Claude" .'
expect_allow "empty command"                ''
expect_allow "commit mentioning claude"     'git commit -m "document the claude hook"'

if [ "$failures" -ne 0 ]; then
    echo "$failures case(s) failed" >&2
    exit 1
fi

echo "all cases passed"
