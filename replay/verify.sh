#!/usr/bin/env sh
set -eu

here=$(cd "$(dirname "$0")" && pwd)
cache=${REPLAY_CACHE:-$HOME/.cache/agent-sdlc-replay}
jobs=${REPLAY_JOBS:-4}
harness_image=agent-sdlc-replay:1
mkdir -p "$cache"
logs=$(mktemp -d)
trap 'command rm -rf "$logs"' EXIT

docker build -q --provenance=false -t "$harness_image" - < "$here/Dockerfile" > /dev/null

run_replay() {
    image=$1
    shift
    docker run --rm --user "$(id -u):$(id -g)" --network none -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 \
        -v "$here":"$here":ro -v "$cache":"$cache":ro "$image" python3 "$here/replay.py" "$@"
}

run_replay "$harness_image" list "$@" > "$logs/tickets"

cut -d' ' -f2-4 "$logs/tickets" | sort -u > "$logs/repos"
while read -r repo url image; do
    docker image inspect "$image" > /dev/null 2>&1 || {
        echo "verify: image $image is missing; build it from the Dockerfile in $url" >&2
        exit 2
    }
    if [ -d "$cache/$repo.git" ]; then
        git -C "$cache/$repo.git" fetch -q origin
    else
        git clone -q --mirror "$url" "$cache/$repo.git"
    fi
done < "$logs/repos"

check_one() {
    if run_replay "$4" check "$1" "$cache/$2.git" > "$logs/$1.log" 2>&1; then
        touch "$logs/$1.ok"
    fi
    cat "$logs/$1.log"
}

running=0
while read -r id repo url image; do
    check_one "$id" "$repo" "$url" "$image" < /dev/null &
    running=$((running + 1))
    if [ "$running" -ge "$jobs" ]; then
        wait
        running=0
    fi
done < "$logs/tickets"
wait

total=$(wc -l < "$logs/tickets")
verified=$(find "$logs" -name '*.ok' | wc -l)
echo "$verified of $total tickets verified"
[ "$verified" -eq "$total" ]
