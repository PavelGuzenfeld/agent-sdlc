#!/usr/bin/env sh
set -eu

here=$(cd "$(dirname "$0")" && pwd)
cache=${REPLAY_CACHE:-$HOME/.cache/agent-sdlc-replay}
api_url=${REPLAY_API_URL:-https://api.anthropic.com}
harness_image=agent-sdlc-replay:1
fixed_reply="use your best judgment and finish"
memory_limit=8g
limits="--memory=$memory_limit --memory-swap=$memory_limit"

wanted=3
[ "${2:-}" != review ] || wanted=4
[ $# -eq "$wanted" ] || { echo "usage: sh run.sh <ticket> <arm> <token cap> | <ticket> review <token cap> <run folder>" >&2; exit 2; }
id=$1 arm=$2 token_cap=$3 reviewed=${4:-}
adversary=off has_pack=yes
case "$arm" in
    current) adversary=on ;;
    current-without-adversary | lean) ;;
    plain) has_pack=no ;;
    review)
        has_pack=no
        [ -f "$reviewed/agent.patch" ] || { echo "run: no agent.patch in $reviewed" >&2; exit 2; }
        ;;
    all)
        for each in current lean plain; do
            sh "$0" "$id" "$each" "$token_cap"
        done
        exit ;;
    *) echo "run: no such arm: $arm" >&2; exit 2 ;;
esac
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
plugin=/opt/agent-sdlc
mkdir -p "$run/proxy" "$run/pack/tree"

docker build -q --provenance=false -t "$harness_image" - < "$here/Dockerfile" > /dev/null

run_script() {
    script_image=$1 script=$2
    shift 2
    docker run --rm $limits --user "$(id -u):$(id -g)" --network none -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 \
        -v "$here":"$here":ro -v "$cache":"$cache":ro -v "$run":"$run" "$script_image" python3 "$here/$script" "$@"
}
run_arm() {
    script_image=$1
    shift
    run_script "$script_image" arm.py "$@"
}

run_arm "$harness_image" plan "$id" "$arm" > "$run/plan"
read -r repo url image start model effort version checksum pack_repo pack_url pack_commit < "$run/plan"
agent_image=$image
if [ "$image" != "$harness_image" ]; then
    agent_image=$harness_image-$repo
    docker build -q --provenance=false -t "$agent_image" --build-arg BASE="$image" - < "$here/Dockerfile.gate_tools" > /dev/null
fi
image_id=$(docker image inspect -f '{{.Id}}' "$agent_image")
[ -d "$cache/$repo.git" ] || git clone -q --mirror "$url" "$cache/$repo.git"
[ -d "$cache/$pack_repo.git" ] || git clone -q --mirror "$pack_url" "$cache/$pack_repo.git"
git -C "$cache/$pack_repo.git" archive -o "$run/pack.tar" "$pack_commit"
tar -xf "$run/pack.tar" -C "$run/pack/tree"
command rm "$run/pack.tar"
pack_code=$(git -C "$cache/$pack_repo.git" ls-tree -r --format='%(objectname):%(objectsize)' "$pack_commit" -- bin hooks mutation_gate skills/sol-budget)

claude=$cache/claude-$version
[ -f "$claude" ] || curl -fsSo "$claude" "https://downloads.claude.ai/claude-code-releases/$version/linux-x64/claude"
echo "$checksum  $claude" | sha256sum -c --quiet -
chmod 755 "$claude"

run_arm "$harness_image" cut "$id" "$arm" "$cache/$repo.git" "$run/clone" "$run/pack/tree" > "$run/cut"
read -r base hidden_blobs < "$run/cut"
if [ "$arm" = review ]; then
    cp "$reviewed/agent.patch" "$run/agent.patch"
    if [ -f "$reviewed/result.txt" ]; then cat "$reviewed/result.txt"; else echo "$id ${reviewed##*/}:"; fi > "$run/result.txt"
    run_script "$agent_image" quality.py measure "$id" "$cache/$repo.git" "$run" >> "$run/result.txt" 2> "$run/measure.err" || { cat "$run/measure.err" >&2; exit 1; }
    run_script "$harness_image" quality.py blind "$run"
    run_script "$harness_image" quality.py prompt "$id" "$run" > "$run/prompt"
else
    run_arm "$harness_image" prompt "$id" "$arm" > "$run/prompt"
fi
[ "$has_pack" = no ] || run_arm "$harness_image" equip "$id" "$arm" "$cache/$repo.git" "$run"

withhold_login() {
    [ "$credential" = subscription ] || return 0
    docker run --rm $limits --user "$(id -u):$(id -g)" --network none -e PYTHONDONTWRITEBYTECODE=1 -v "$here":"$here":ro -v "$run":"$run" \
        -v "$credential_file":"$credential_file":ro "$harness_image" python3 "$here/arm.py" withhold "$run" "$credential_file"
}
clean_up() {
    withhold_login >&2 || echo "run: the login could not be removed from $run" >&2
    docker rm -f -v "$name-agent" "$name-pack" "$name-proxy" > /dev/null 2>&1 || true
    docker volume rm "$name-work" "$name-socket" > /dev/null 2>&1 || true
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
docker create --name "$name-proxy" $limits --network "$name" --network-alias proxy --user "$(id -u):$(id -g)" \
    -v "$here/proxy.py":"$here/proxy.py":ro -v "$run/proxy":"$run/proxy" "$@" \
    "$harness_image" python3 "$here/proxy.py" proxy 8080 "$api_url" "$run/proxy" "$token_cap" ${key_option:+"$key_option"} > /dev/null
docker network connect bridge "$name-proxy"
docker start "$name-proxy" > /dev/null

start_container() {
    container=$1
    shift
    docker run -d --init --name "$container" $limits --network "$name" --user "$(id -u):$(id -g)" \
        --env-file "$here/agent.env" -e CLAUDE_CODE_EFFORT_LEVEL="$effort" \
        -v "$claude":/usr/local/bin/claude:ro "$@" "$agent_image" sleep infinity > /dev/null
}

case "$arm" in
    current*) rules_option= ;;
    *) rules_option="-e CLAUDE_CODE_DISABLE_CLAUDE_MDS=1" ;;
esac
if [ "$has_pack" = yes ]; then
    plugin_option="--plugin-dir $plugin"
    start_container "$name-agent" $rules_option -e REPLAY_PACK_SOCKET=/run/pack/socket \
        -v "$name-work":"$work" -v "$name-socket":/run/pack
    docker exec --user 0 "$name-agent" chown "$(id -u):$(id -g)" "$work" /run/pack
else
    plugin_option=
    start_container "$name-agent" $rules_option
fi
docker cp -q -a "$run/clone/." "$name-agent:$work"
docker exec -w "$work" "$name-agent" git update-index -q --refresh

if [ "$has_pack" = yes ]; then
    docker cp -q "$run/plugin" "$name-agent:$plugin"
    docker cp -q "$here/pack/relay.py" "$name-agent:/usr/local/bin/mutation-gate"
    start_container "$name-pack" -e REPLAY_ADVERSARY="$adversary" -e ANTHROPIC_CUSTOM_HEADERS="x-replay-caller: adversary" \
        -v "$here/pack":/opt/host:ro -v "$run/pack":/opt/pack -v "$name-work":/shared/work:ro -v "$name-socket":/run/pack
    login_option=
    [ "$adversary" = off ] || login_option="-e $agent_key"
    CLAUDE_CODE_OAUTH_TOKEN=$login docker exec -d $login_option "$name-pack" sh -c \
        'mkdir -p "$1" && exec python3 /opt/host/host.py /run/pack/socket /opt/pack /shared/work "$1" "$2" 2> /opt/pack/errors' \
        host "$work" "${id##*-}"
fi

docker exec -i -w "$work" "$name-agent" python3 - "$arm" "$base" "$pack_code" $hidden_blobs < "$here/probe.py" > "$run/probe.txt" || {
    docker logs "$name-proxy" >&2
    cat "$run/probe.txt" >&2
    [ ! -f "$run/pack/errors" ] || cat "$run/pack/errors" >&2
    echo "run: the container is not isolated, so no model was called" >&2
    exit 1
}
sed 's/^/  probe: /' "$run/probe.txt"
[ ! -f "$run/proxy/usage.jsonl" ] || mv "$run/proxy/usage.jsonl" "$run/proxy/probe-usage.jsonl"
[ ! -f "$run/pack/calls.jsonl" ] || mv "$run/pack/calls.jsonl" "$run/pack/probe-calls.jsonl"

session=$(cat /proc/sys/kernel/random/uuid)

ask_agent() {
    log=$run/turn-$1.jsonl caller=$2
    shift 2
    CLAUDE_CODE_OAUTH_TOKEN=$login docker exec -i -w "$work" -e "$agent_key" -e ANTHROPIC_CUSTOM_HEADERS="x-replay-caller: $caller" \
        "$name-agent" claude -p $plugin_option \
        --model "$model" --dangerously-skip-permissions --strict-mcp-config --disallowedTools WebSearch,WebFetch --output-format stream-json --verbose "$@" \
        > "$log" 2> "$log.err" || true
}

read_head() {
    docker exec -w "$work" "$name-agent" git rev-parse HEAD
}

if [ "$arm" = review ]; then
    [ ! -s "$run/diff" ] || ask_agent 1 reviewer --session-id "$session" < "$run/prompt"
    docker cp -q "$name-agent:/tmp/home/review" "$run/review" || echo "run: the reviewer left no result" >&2
    docker stop -t 600 "$name-proxy" > /dev/null
    withhold_login
    status=0
    run_script "$agent_image" quality.py rate "$id" "$cache/$repo.git" "$run" "$image_id" >> "$run/result.txt" || status=$?
    cat "$run/result.txt"
    echo "  logs: $run"
    exit "$status"
fi

ask_agent 1 agent --session-id "$session" < "$run/prompt"
head=$(read_head)
reply=$(run_arm "$harness_image" wants-reply "$run" "$base" "$head")
if [ "$reply" = yes ]; then
    echo "$fixed_reply" | ask_agent 2 agent --resume "$session"
fi

case "$arm" in
    current*)
        run_arm "$harness_image" verify-prompt "$id" "$run" "$base" "$(read_head)" > "$run/verify-prompt"
        [ ! -s "$run/verify-prompt" ] || ask_agent 3-verify verify --session-id "$(cat /proc/sys/kernel/random/uuid)" < "$run/verify-prompt"
        run_arm "$harness_image" findings-prompt "$run" > "$run/findings-prompt"
        [ ! -s "$run/findings-prompt" ] || ask_agent 4-findings agent --resume "$session" < "$run/findings-prompt"
        ;;
esac

docker exec -w "$work" "$name-agent" git diff --binary --no-ext-diff --no-textconv "$base" HEAD -- . $(cat "$run/not-scored") > "$run/agent.patch"
docker exec -w "$work" "$name-agent" git diff --name-only --no-renames -z "$base" HEAD > "$run/committed"
docker cp -q -a "$name-agent:/tmp/home/.claude" "$run/config"
[ "$has_pack" = no ] || docker stop -t 30 "$name-pack" > /dev/null
docker stop -t 600 "$name-proxy" > /dev/null
withhold_login

status=0
run_arm "$image" score "$id" "$arm" "$cache/$repo.git" "$run" "$image_id" "$credential" > "$run/result.txt" || status=$?
cat "$run/result.txt"
echo "  logs: $run"
exit "$status"
