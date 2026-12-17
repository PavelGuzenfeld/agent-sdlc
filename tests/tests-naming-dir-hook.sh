#!/usr/bin/env sh
set -eu
unset GIT_DIR GIT_INDEX_FILE GIT_WORK_TREE

hook="$(cd "$(dirname "$0")/.." && pwd)/bin/tests-naming-dir.sh"
repo=$(mktemp -d)
trap 'rm -rf "$repo"' EXIT

git -C "$repo" init -q
mkdir -p "$repo/tests" "$repo/.github/workflows" "$repo/bin" "$repo/other" "$repo/pydir/sub"
cat > "$repo/tests/enumerates-dirs.sh" <<'SH'
#!/usr/bin/env sh
echo ran >> ran.log
[ "$(ls .github/workflows/ | wc -l)" -le 1 ]
[ "$(ls bin/ | wc -l)" -le 1 ]
SH
printf 'def test_names_pydir():\n    "pydir/sub/"\n' > "$repo/tests/test_names_pydir.py"
touch "$repo/.github/workflows/a.yml" "$repo/bin/a.sh" "$repo/pydir/sub/a.txt"
git -C "$repo" add .
git -C "$repo" -c user.email=t -c user.name=t commit -q -m init
rm -f "$repo/ran.log"

touch "$repo/other/b.txt"
git -C "$repo" add other/b.txt
(cd "$repo" && sh "$hook") \
    || { echo "FAIL: hook must pass when no test names the directory" >&2; exit 1; }
[ ! -e "$repo/ran.log" ] \
    || { echo "FAIL: unrelated commit ran a test" >&2; exit 1; }
git -C "$repo" reset -q

touch "$repo/bin/c.sh"
git -C "$repo" add bin/c.sh
(cd "$repo" && sh "$hook") \
    || { echo "FAIL: hook must pass for a common top-level directory" >&2; exit 1; }
[ ! -e "$repo/ran.log" ] \
    || { echo "FAIL: a top-level directory ran a test" >&2; exit 1; }
git -C "$repo" reset -q

touch "$repo/.github/workflows/c.yml"
git -C "$repo" add .github/workflows/c.yml
if (cd "$repo" && sh "$hook"); then
    echo "FAIL: hook must fail when the test naming the directory fails" >&2
    exit 1
fi
[ -e "$repo/ran.log" ] \
    || { echo "FAIL: test naming the directory was not run" >&2; exit 1; }
git -C "$repo" reset -q
rm -f "$repo/ran.log"

shims=$(mktemp -d)
trap 'rm -rf "$repo" "$shims"' EXIT
cat > "$shims/docker" <<'SH'
#!/usr/bin/env sh
[ "$1" = image ] && exit 0
echo "$*" >> "$DOCKER_LOG"
exit "$DOCKER_RUN_EXIT"
SH
chmod +x "$shims/docker"
export DOCKER_LOG="$shims/docker.log"

touch "$repo/pydir/sub/c.txt"
git -C "$repo" add pydir/sub/c.txt
(cd "$repo" && PATH="$shims:$PATH" DOCKER_RUN_EXIT=0 sh "$hook") \
    || { echo "FAIL: hook must pass when the python test passes" >&2; exit 1; }
grep -q 'agent-sdlc-host-exec-test:pytest pytest tests/test_names_pydir.py' "$DOCKER_LOG" \
    || { echo "FAIL: python test was not run in the pytest image" >&2; exit 1; }
if (cd "$repo" && PATH="$shims:$PATH" DOCKER_RUN_EXIT=1 sh "$hook"); then
    echo "FAIL: hook must fail when the python test fails" >&2
    exit 1
fi

nodocker=$(mktemp -d)
trap 'rm -rf "$repo" "$shims" "$nodocker"' EXIT
for tool in sh git xargs grep sed sort dirname id; do
    ln -s "$(command -v $tool)" "$nodocker/$tool"
done
out=$(cd "$repo" && PATH="$nodocker" sh "$hook") \
    || { echo "FAIL: hook must pass when docker is absent" >&2; exit 1; }
case "$out" in
    *"not run (no docker): tests/test_names_pydir.py"*) ;;
    *) echo "FAIL: missing no-docker notice: $out" >&2; exit 1 ;;
esac
