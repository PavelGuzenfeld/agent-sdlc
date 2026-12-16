#!/usr/bin/env sh
set -eu

dir="$(cd "$(dirname "$0")/.." && pwd)"

for rule in "$dir/rules/testing.md" "$dir/.claude/rules/testing.md"; do
    grep -qF 'Before adding a file to a directory, grep the tests for that directory and run the hits' "$rule" \
        || { echo "FAIL: $rule lacks the run-tests-naming-the-directory rule" >&2; exit 1; }
done
