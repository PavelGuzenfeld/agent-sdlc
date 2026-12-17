#!/usr/bin/env sh
set -eu

dirs=$(git diff --cached --name-only --diff-filter=A | xargs -r -n1 dirname | sort -u | grep / || true)
[ -n "$dirs" ] || exit 0

tests=$(git ls-files -- ':(glob)tests/**' ':(glob)**/test_*' ':(glob)**/*_test*')
hits=$(for d in $dirs; do
    word=$(printf '%s' "$d" | sed 's/[.]/\\./g')
    printf '%s\n' "$tests" | xargs -r grep -lE -e "(^|[^A-Za-z0-9_./-])$word/" 2>/dev/null || true
done | sort -u)

image=agent-sdlc-host-exec-test:pytest

run_pytest() {
    if command -v docker >/dev/null 2>&1 && docker image inspect "$image" >/dev/null 2>&1; then
        echo "tests-naming-dir: pytest $1"
        docker run --rm --user "$(id -u):$(id -g)" -v "$PWD":/w -w /w "$image" pytest "$1"
    else
        echo "tests-naming-dir: not run (no docker): $1"
    fi
}

status=0
for hit in $hits; do
    case "$hit" in
        *.sh) echo "tests-naming-dir: sh $hit"; sh "$hit" || status=1 ;;
        *.py) run_pytest "$hit" || status=1 ;;
        *) echo "tests-naming-dir: not run (not a shell or python test): $hit" ;;
    esac
done
exit "$status"
