#!/usr/bin/env sh
set -eu

dir="$(cd "$(dirname "$0")/.." && pwd)"

for rule in "$dir/rules/tickets.md" "$dir/.claude/rules/tickets.md"; do
    while IFS= read -r statement; do
        grep -qF -- "$statement" "$rule" \
            || { echo "FAIL: $rule lacks: $statement" >&2; exit 1; }
    done <<'STATEMENTS'
`tracker = "jira"`
Atlassian MCP
`fields` or `responseFields`
`Jira: [KEY-123](<url>)` in place of `Closes #N`
`model:<name>`, the same as GitHub.
`assignee = currentUser()`
`<KEY-123>-<slug>`
`jira_done_transition`
`jira_followup_type`
no `model:*` label
explicitly unassigned
JQL title search
`- [ ] #N`
links back to the record
names the step it depends on
links to its source ticket
listing its follow-ups
On Jira these links are issue links
through the issue's parent field
the link type named "Blocks"
missing link type is reported, never guessed
STATEMENTS
done
echo "all cases passed"
