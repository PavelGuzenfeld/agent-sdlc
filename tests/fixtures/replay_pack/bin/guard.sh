#!/usr/bin/env sh
grep -q forbidden || exit 0
echo "guard: blocks forbidden" >&2
exit 2
