#!/usr/bin/env sh
set -eu

cmd=$(jq -r '.tool_input.command // empty')
[ -n "$cmd" ] || exit 0

joined=$(printf '%s' "$cmd" | tr '\n' ' ')

if printf '%s' "$joined" | grep -Eq '(^|[;&|({`[:space:]])git[[:space:]]+([^;&|]*[[:space:]])?commit([[:space:]]|$)'; then
    surface="commit message"
elif printf '%s' "$joined" | grep -Eq '(^|[;&|({`[:space:]])gh[[:space:]]+pr[[:space:]]+(create|edit|comment)([[:space:]]|$)'; then
    surface="PR text"
else
    exit 0
fi

pattern='co-authored-by:[^<]*(claude|anthropic|gpt|openai|codex|copilot|gemini)|generated with'
printf '%s' "$joined" | grep -Eiq -- "$pattern" || exit 0

echo "model-attribution-guard: $surface credits an AI model" >&2
echo "  drop the Co-Authored-By model trailer and the Generated with line" >&2
exit 2
