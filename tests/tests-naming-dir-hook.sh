#!/usr/bin/env sh
set -eu
unset GIT_DIR GIT_INDEX_FILE GIT_WORK_TREE

hook="$(cd "$(dirname "$0")/.." && pwd)/bin/tests-naming-dir.sh"
repo=$(mktemp -d)
trap 'rm -rf "$repo"' EXIT

git -C "$repo" init -q
mkdir -p "$repo/tests" "$repo/.github/workflows" "$repo/bin" "$repo/other"
cat > "$repo/tests/enumerates-dirs.sh" <<'SH'
#!/usr/bin/env sh
echo ran >> ran.log
[ "$(ls .github/workflows/ | wc -l)" -le 1 ]
[ "$(ls bin/ | wc -l)" -le 1 ]
SH
touch "$repo/.github/workflows/a.yml" "$repo/bin/a.sh"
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
