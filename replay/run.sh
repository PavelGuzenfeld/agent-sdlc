#!/usr/bin/env sh
set -eu

here=$(cd "$(dirname "$0")" && pwd)
cache=${REPLAY_CACHE:-$HOME/.cache/agent-sdlc-replay}
api_url=${REPLAY_API_URL:-https://api.anthropic.com}
harness_image=agent-sdlc-replay:1
fixed_reply="use your best judgment and finish"

[ $# -eq 3 ] || { echo "usage: sh run.sh <ticket> <arm> <token cap>" >&2; exit 2; }
id=$1 arm=$2 token_cap=$3
[ "$arm" = plain ] || { echo "run: no such arm: $arm" >&2; exit 2; }
credential=${REPLAY_CREDENTIAL:-subscription}
case "$credential" in
    subscription) credential_name=oauth-token ;;
    api-key) credential_name=api-key ;;
    *) echo "run: REPLAY_CREDENTIAL is subscription or api-key" >&2; exit 2 ;;
esac
credential_file=${REPLAY_CREDENTIAL_FILE:-$HOME/.config/agent-sdlc-replay/$credential_name}
[ -s "$credential_file" ] || { echo "run: the $credential_name file is missing or empty" >&2; exit 2; }
case "$(stat -c %a -- "$credential_file")" in
    400 | 600) ;;
    *) echo "run: the $credential_name file must be readable by its owner only" >&2; exit 2 ;;
esac

login=
if [ "$credential" = subscription ]; then
    login=$(cat -- "$credential_file")
    case "$login" in
        *[![:space:]]*) ;;
        *) echo "run: the $credential_name file is blank" >&2; exit 2 ;;
    esac
fi

run=$cache/runs/$id-$arm-$(date +%Y%m%dT%H%M%S)-$$
name=replay-$$
work=/tmp/work
mkdir -p "$run/proxy"

docker build -q --provenance=false -t "$harness_image" - < "$here/Dockerfile" > /dev/null

run_arm() {
    image=$1
    shift
    docker run --rm --user "$(id -u):$(id -g)" --network none -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 \
        -v "$here":"$here":ro -v "$cache":"$cache":ro -v "$run":"$run" "$image" python3 "$here/arm.py" "$@"
}

run_arm "$harness_image" plan "$id" > "$run/plan"
read -r repo url image start model effort version checksum < "$run/plan"
image_id=$(docker image inspect -f '{{.Id}}' "$image")
[ -d "$cache/$repo.git" ] || git clone -q --mirror "$url" "$cache/$repo.git"

claude=$cache/claude-$version
[ -f "$claude" ] || curl -fsSo "$claude" "https://downloads.claude.ai/claude-code-releases/$version/linux-x64/claude"
echo "$checksum  $claude" | sha256sum -c --quiet -
chmod 755 "$claude"

run_arm "$harness_image" cut "$id" "$cache/$repo.git" "$run/clone" > "$run/cut"
read -r base hidden_blobs < "$run/cut"
run_arm "$harness_image" prompt "$id" > "$run/prompt"

withhold_login() {
    [ "$credential" = subscription ] || return 0
    docker run --rm --user "$(id -u):$(id -g)" --network none -e PYTHONDONTWRITEBYTECODE=1 -v "$here":"$here":ro -v "$run":"$run" \
        -v "$credential_file":"$credential_file":ro "$harness_image" python3 "$here/arm.py" withhold "$run" "$credential_file"
}
clean_up() {
    withhold_login >&2 || echo "run: the login could not be removed from $run" >&2
    docker rm -f -v "$name-agent" "$name-proxy" > /dev/null 2>&1 || true
    docker network rm "$name" > /dev/null 2>&1 || true
}
trap clean_up EXIT
trap 'exit 130' INT TERM

if [ "$credential" = api-key ]; then
    set -- -v "$credential_file":"$credential_file":ro
    key_option="--key-file=$credential_file"
    agent_key=ANTHROPIC_API_KEY=held-by-the-proxy
else
    set --
    key_option=
    agent_key=CLAUDE_CODE_OAUTH_TOKEN
fi

docker network create --internal -o com.docker.network.bridge.gateway_mode_ipv4=isolated "$name" > /dev/null
docker create --name "$name-proxy" --network "$name" --network-alias proxy --user "$(id -u):$(id -g)" \
    -v "$here/proxy.py":"$here/proxy.py":ro -v "$run/proxy":"$run/proxy" "$@" \
    "$harness_image" python3 "$here/proxy.py" proxy 8080 "$api_url" "$run/proxy" "$token_cap" ${key_option:+"$key_option"} > /dev/null
docker network connect bridge "$name-proxy"
docker start "$name-proxy" > /dev/null

docker run -d --init --name "$name-agent" --network "$name" --user "$(id -u):$(id -g)" \
    --env-file "$here/agent.env" -e CLAUDE_CODE_EFFORT_LEVEL="$effort" -e CLAUDE_CODE_DISABLE_CLAUDE_MDS=1 \
    -v "$claude":/usr/local/bin/claude:ro "$image" sleep infinity > /dev/null
docker cp -q -a "$run/clone" "$name-agent:$work"
docker exec -w "$work" "$name-agent" git update-index -q --refresh

docker exec -i -w "$work" "$name-agent" python3 - "$base" $hidden_blobs < "$here/probe.py" > "$run/probe.txt" || {
    docker logs "$name-proxy" >&2
    cat "$run/probe.txt" >&2
    echo "run: the container is not isolated, so no model was called" >&2
    exit 1
}
sed 's/^/  probe: /' "$run/probe.txt"
[ ! -f "$run/proxy/usage.jsonl" ] || mv "$run/proxy/usage.jsonl" "$run/proxy/probe-usage.jsonl"

session=$(cat /proc/sys/kernel/random/uuid)

ask_agent() {
    log=$run/turn-$1.jsonl
    shift
    CLAUDE_CODE_OAUTH_TOKEN=$login docker exec -i -w "$work" -e "$agent_key" "$name-agent" claude -p \
        --model "$model" --dangerously-skip-permissions --strict-mcp-config --disallowedTools WebSearch,WebFetch --output-format stream-json --verbose "$@" \
        > "$log" 2> "$log.err" || true
}

ask_agent 1 --session-id "$session" < "$run/prompt"
head=$(docker exec -w "$work" "$name-agent" git rev-parse HEAD)
reply=$(run_arm "$harness_image" wants-reply "$run" "$base" "$head")
if [ "$reply" = yes ]; then
    echo "$fixed_reply" | ask_agent 2 --resume "$session"
fi

docker exec -w "$work" "$name-agent" git diff --binary --no-ext-diff --no-textconv "$base" HEAD > "$run/agent.patch"
docker cp -q -a "$name-agent:/tmp/home/.claude" "$run/config"
docker stop -t 600 "$name-proxy" > /dev/null
withhold_login

status=0
run_arm "$image" score "$id" "$arm" "$cache/$repo.git" "$run" "$image_id" "$credential" > "$run/result.txt" || status=$?
cat "$run/result.txt"
echo "  logs: $run"
exit "$status"
