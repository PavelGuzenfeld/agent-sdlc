"""Intent: #650 — tokens are counted where every model call passes, whatever way the call ends, and the
agent's container reaches the model API and package downloads and nothing else."""

import http.client
import json
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS.parent / "replay"), str(TESTS)]

import proxy as harness  # noqa: E402
from fake_api import USAGE, FakeApi  # noqa: E402

KEY = "the-real-key"
ONE_CALL = {"input": 10, "cache_write_5m": 100, "cache_write_1h": 200, "cache_read": 1000, "output": 50}
QUESTION = {"model": "claude-sonnet-5-6", "messages": [{"role": "user", "content": "hi"}]}


class PackageHost(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = f"{self.path} at http://127.0.0.1:{self.server.server_port}/files-host/a.whl".encode()
        self.send_response(404 if "absent" in self.path else 200)
        self.send_header("content-type", "text/plain")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _serve(server):
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    return server


@pytest.fixture
def start_proxy(tmp_path):
    servers = []

    def start(*turns, token_cap=1_000_000, api_url=None, key=KEY):
        api, packages = _serve(FakeApi(("127.0.0.1", 0), turns)), _serve(ThreadingHTTPServer(("127.0.0.1", 0), PackageHost))
        base = f"http://127.0.0.1:{packages.server_port}"
        hosts = {"/pypi/simple/": f"{base}/simple/", "/files/": f"{base}/files-host/"}
        url = api_url or f"http://127.0.0.1:{api.server_port}"
        server = _serve(harness.Proxy(("127.0.0.1", 0), url, key, tmp_path, token_cap, hosts))
        servers.extend((server, api, packages))
        server.api, server.package_base = api, base
        return server

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def _send(server, method, path, body=None, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
    connection.request(method, path, None if body is None else json.dumps(body), headers or {})
    answer = connection.getresponse()
    return answer, answer.read().decode()


def _ask(server, body=QUESTION, path="/v1/messages?beta=true", headers=None):
    return _send(server, "POST", path, body, headers)


def _entries(out, count=1):
    log = out / "usage.jsonl"
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        entries = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        if len(entries) >= count:
            return entries
        time.sleep(0.01)
    return entries


def test_a_streamed_answer_reaches_the_agent_whole_and_is_counted_by_type(start_proxy, tmp_path):
    server = start_proxy({"text": "hello"})
    answer, body = _ask(server)
    assert answer.status == 200
    assert answer.headers["content-type"] == "text/event-stream; charset=utf-8"
    assert '"text": "hello"' in body and body.endswith('{"type": "message_stop"}\n\n')
    assert _entries(tmp_path) == [{
        "outcome": "answered", "calls": [{"model": "claude-sonnet-5-6", "tokens": ONE_CALL}],
        "usage": {**USAGE, "output_tokens": 50}, "caller": "agent",
    }]


def test_the_real_key_replaces_the_agents_and_other_headers_pass(start_proxy):
    server = start_proxy({"text": "hello"})
    _ask(server, headers={"X-Api-Key": "placeholder", "Authorization": "Bearer x", "Accept-Encoding": "gzip", "anthropic-beta": "b1"})
    seen = server.api.seen[0]
    headers = {name.lower(): value for name, value in seen["headers"].items()}
    assert (headers["x-api-key"], headers["accept-encoding"], headers["anthropic-beta"]) == (KEY, "identity", "b1")
    assert "authorization" not in headers
    assert seen["path"] == "/v1/messages?beta=true"
    assert seen["body"] == QUESTION


def test_a_named_caller_is_recorded_and_the_api_never_sees_the_name(start_proxy, tmp_path):
    server = start_proxy({"text": "hello"})
    _ask(server, headers={"X-Replay-Caller": "adversary"})
    assert _entries(tmp_path)[0]["caller"] == "adversary"
    assert "x-replay-caller" not in {name.lower() for name in server.api.seen[0]["headers"]}


def test_without_a_key_the_agents_own_login_is_passed_on_unchanged(start_proxy):
    server = start_proxy({"text": "hello"}, key=None)
    _ask(server, headers={"X-Api-Key": "placeholder", "Authorization": "Bearer login", "anthropic-beta": "oauth-1,b1"})
    headers = {name.lower(): value for name, value in server.api.seen[0]["headers"].items()}
    assert (headers["authorization"], headers["anthropic-beta"]) == ("Bearer login", "oauth-1,b1")
    assert "x-api-key" not in headers


@pytest.mark.parametrize("reply, path", [
    ({"status": 429}, "/v1/messages"),
    ({"status": 429}, "/v1/messages/count_tokens"),
    ({"status": 400, "body": "You have reached your specified API Usage Limits."}, "/v1/messages"),
    ({"status": 400, "body": "Your credit balance is too low"}, "/v1/messages"),
])
def test_after_a_limit_reply_nothing_more_is_sent(start_proxy, tmp_path, reply, path):
    server = start_proxy(reply)
    assert _ask(server, path=path)[0].status == reply["status"]
    assert _entries(tmp_path) == [{"outcome": "limited", "calls": [], "reason": f"HTTP {reply['status']}"}]
    answer, body = _ask(server)
    assert answer.status == 400
    assert "the account hit a limit earlier in this run" in body
    assert len(server.api.seen) == 1


@pytest.mark.parametrize("reply", [{"status": 400, "body": "prompt is too long"}, {"status": 529, "body": "usage limit"}])
def test_any_other_failure_lets_the_agent_try_again(start_proxy, tmp_path, reply):
    server = start_proxy(reply)
    for _ in range(2):
        assert _ask(server)[0].status == reply["status"]
    assert [entry["outcome"] for entry in _entries(tmp_path, 2)] == ["failed", "failed"]
    assert len(server.api.seen) == 2


def test_a_failed_call_passes_its_status_on_and_counts_no_tokens(start_proxy, tmp_path):
    server = start_proxy({"status": 529})
    assert _ask(server)[0].status == 529
    assert _entries(tmp_path) == [{"outcome": "failed", "calls": [], "reason": "HTTP 529"}]


def test_an_answer_cut_short_counts_what_the_api_had_reported(start_proxy, tmp_path):
    _ask(start_proxy({"text": "hello", "events": 3}))
    entry = _entries(tmp_path)[0]
    assert (entry["outcome"], entry["calls"][0]["tokens"]) == ("cut short", {**ONE_CALL, "output": 1})


def test_an_answer_cut_short_counts_towards_the_cap(start_proxy, tmp_path):
    server = start_proxy({"text": "hello", "events": 3}, token_cap=1)
    _ask(server)
    _entries(tmp_path)
    assert _ask(server)[0].status == 400


def test_an_answer_cut_before_its_first_event_names_no_model(start_proxy, tmp_path):
    _ask(start_proxy({"text": "hello", "events": 0}))
    assert _entries(tmp_path) == [{"outcome": "cut short", "calls": [], "usage": {}, "caller": "agent"}]


def test_an_api_that_does_not_answer_is_a_failed_call(start_proxy, tmp_path):
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        server = start_proxy(api_url=f"http://127.0.0.1:{unused.getsockname()[1]}")
        assert _ask(server)[0].status == 502
    assert _entries(tmp_path) == [{"outcome": "failed", "calls": [], "reason": "ConnectionRefusedError"}]


def test_an_agent_that_hangs_up_is_still_charged_for_the_whole_answer(tmp_path):
    gate = threading.Event()

    class SlowApi(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            events = [
                {"type": "message_start", "message": {"model": "m", "usage": USAGE}}, *[{"type": "ping"}] * 50,
                {"type": "message_delta", "usage": {"output_tokens": 50}}, {"type": "message_stop"},
            ]
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.end_headers()
            for event in events:
                self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
                gate.wait(5)
                time.sleep(0.002)

    api = _serve(ThreadingHTTPServer(("127.0.0.1", 0), SlowApi))
    server = _serve(harness.Proxy(("127.0.0.1", 0), f"http://127.0.0.1:{api.server_port}", KEY, tmp_path, 10**6))
    body = json.dumps(QUESTION).encode()
    with socket.create_connection(("127.0.0.1", server.server_port)) as agent:
        agent.sendall(b"POST /v1/messages HTTP/1.1\r\ncontent-length: %d\r\n\r\n" % len(body) + body)
        agent.recv(1)
    gate.set()
    entry = _entries(tmp_path)[0]
    server.shutdown()
    api.shutdown()
    assert (entry["outcome"], entry["calls"]) == ("answered", [{"model": "m", "tokens": ONE_CALL}])


@pytest.mark.parametrize("token_cap, allowed", [(2 * sum(ONE_CALL.values()), 2), (2 * sum(ONE_CALL.values()) + 1, 3)])
def test_calls_are_refused_once_the_tokens_of_every_type_reach_the_cap(start_proxy, tmp_path, token_cap, allowed):
    server = start_proxy({"text": "hello"}, token_cap=token_cap)
    for count in range(1, allowed + 1):
        assert _ask(server)[0].status == 200
        _entries(tmp_path, count)
    answer, body = _ask(server)
    assert answer.status == 400
    assert json.loads(body) == {
        "type": "error", "error": {"type": "invalid_request_error", "message": "replay proxy: token cap reached"},
    }
    assert len(server.api.seen) == allowed
    assert _entries(tmp_path, allowed + 1)[allowed] == {"outcome": "capped", "calls": [], "reason": "token cap reached"}


def test_the_first_model_request_is_kept_and_token_counting_is_free(start_proxy, tmp_path):
    server = start_proxy({"text": "hello"})
    assert _ask(server, {**QUESTION, "system": "count"}, "/v1/messages/count_tokens")[0].status == 200
    _ask(server, {**QUESTION, "system": "first"})
    _ask(server, {**QUESTION, "system": "second"})
    assert json.loads((tmp_path / "first-request.json").read_text())["system"] == "first"
    assert [entry["outcome"] for entry in _entries(tmp_path, 2)] == ["answered", "answered"]
    assert len(server.api.seen) == 3


@pytest.mark.parametrize("extra, reason", [
    ({"tools": [{"name": "Bash"}, {"type": "web_search_20260209", "name": "web_search"}]}, "server tool web_search_20260209"),
    ({"tools": [{"type": "web_fetch_20260209", "name": "web_fetch"}]}, "server tool web_fetch_20260209"),
    ({"tools": [{"type": "web_search_20250305", "name": "web_search"}]}, "server tool web_search_20250305"),
    ({"tools": [{"type": "code_execution_20260521", "name": "code"}]}, "server tool code_execution_20260521"),
    ({"mcp_servers": [{"url": "https://example.org"}]}, "request field mcp_servers"),
    ({"container": "c"}, "request field container"),
    ({"fallbacks": ["m"]}, "request field fallbacks"),
    ({"speed": "fast"}, "request field speed"),
    ({"inference_geo": "us"}, "request field inference_geo"),
    ({"messages": [{"content": [{"type": "document", "source": {"type": "url", "url": "https://example.org"}}]}]}, "content fetched from a URL"),
    ({"messages": [{"content": [{"type": "tool_result", "content": [{"source": {"type": "url"}}]}]}]}, "content fetched from a URL"),
])
def test_a_request_that_would_reach_the_web_or_change_the_price_is_refused(start_proxy, tmp_path, extra, reason):
    server = start_proxy({"text": "hello"})
    answer, body = _ask(server, {**QUESTION, **extra})
    assert answer.status == 400
    assert f"replay proxy: {reason}" in body
    assert server.api.seen == []
    assert _entries(tmp_path) == [{"outcome": "refused", "calls": [], "reason": reason}]


@pytest.mark.parametrize("extra", [
    {"tools": [{"name": "Bash"}, {"type": "custom", "name": "Edit"}]},
    {"messages": [{"content": [{"type": "image", "source": {"type": "base64", "data": ""}}]}]},
    {"messages": [{"content": [{"type": "tool_use", "source": {"type": "url"}, "content": [{"source": {"type": "url"}}]}]}]},
    {"messages": [{"content": [{"type": "text", "source": "url"}]}]},
])
def test_the_agents_own_tools_and_content_pass(start_proxy, extra):
    assert _ask(start_proxy({"text": "hello"}), {**QUESTION, **extra})[0].status == 200


def test_every_other_api_path_is_refused(start_proxy, tmp_path):
    server = start_proxy({"text": "hello"})
    assert _ask(server, path="/v1/messages/batches")[0].status == 404
    assert _send(server, "GET", "/v1/files")[0].status == 404
    assert server.api.seen == []
    assert [entry["reason"] for entry in _entries(tmp_path, 2)] == ["path /v1/messages/batches", "path /v1/files"]


def test_packages_come_through_the_proxy_with_their_file_links_pointed_at_it(start_proxy):
    server = start_proxy()
    index, listing = _send(server, "GET", "/pypi/simple/six/")
    assert (index.status, listing) == (200, "/simple/six/ at /files/a.whl")
    assert index.headers["content-type"] == "text/plain"
    wheel, content = _send(server, "GET", "/files/six/a.whl?x=1")
    assert (wheel.status, content) == (200, f"/files-host/six/a.whl?x=1 at {server.package_base}/files-host/a.whl")
    assert _send(server, "GET", "/pypi/simple/absent/")[0].status == 404


@pytest.mark.parametrize("path", [
    "/pypi/simple/agent-sdlc/", "/pypi/simple/Agent_SDLC/", "/pypi/simple/agent%2Dsdlc/", "/pypi/simple/agent-_.sdlc/",
    "/files/packages/ab/agent_sdlc-0.8.4-py3-none-any.whl",
])
def test_the_published_pack_which_holds_the_merged_fixes_is_withheld(start_proxy, path):
    answer, body = _send(start_proxy(), "GET", path)
    assert answer.status == 404
    assert "replay proxy: path" in body


def test_packages_come_from_pypi_and_its_file_host_only():
    assert harness.PACKAGE_HOSTS == {"/pypi/simple/": "https://pypi.org/simple/", "/files/": "https://files.pythonhosted.org/"}


def test_no_tunnel_is_opened(start_proxy):
    assert _send(start_proxy(), "CONNECT", "github.com:443")[0].status == 501


@pytest.mark.parametrize("url, kind", [
    ("https://api.example.org", http.client.HTTPSConnection), ("http://api.example.org:9000", http.client.HTTPConnection),
])
def test_the_api_is_called_over_the_scheme_of_its_url(url, kind):
    connection = harness.open_connection(url)
    assert type(connection) is kind
    assert connection.timeout == 600


@pytest.mark.parametrize("usage, tokens", [
    ({"input_tokens": 1, "cache_creation_input_tokens": 7, "cache_read_input_tokens": None}, (1, 7, 0, 0, 0)),
    ({"cache_creation_input_tokens": 7, "cache_creation": {"ephemeral_1h_input_tokens": 7}, "output_tokens": 2}, (0, 0, 7, 0, 2)),
    ({"cache_creation": None}, (0, 0, 0, 0, 0)),
])
def test_a_cache_write_without_a_split_is_a_five_minute_write(usage, tokens):
    assert tuple(harness.split_tokens(usage).values()) == tokens


def test_compaction_inside_a_call_is_counted_beside_it_and_a_repeated_message_step_is_not():
    usage = {"output_tokens": 5, "iterations": [
        {"type": "message", "output_tokens": 5}, {"type": "compaction", "output_tokens": 7}, {"type": "advice", "model": "other", "output_tokens": 9},
    ]}
    calls = [(call["model"], call["tokens"]["output"]) for call in harness.list_calls("m", usage)]
    assert calls == [("m", 5), ("m", 7), ("other", 9)]


@pytest.mark.parametrize("content_type, body, parsed", [
    ("application/json", b'{"model": "m", "usage": {"input_tokens": 3}}', ("m", {"input_tokens": 3}, True)),
    ("application/json", b'{"type": "error"}', ("", {}, True)),
    ("application/json", b'{"model": "m", "us', ("", {}, False)),
    ("text/event-stream", b'data: {"message": {"model": "m", "usage": {"input_tokens": 3}}}\n\ndata: {"usage": {"input_tokens": null, "output_tokens": 4}}\n\ndata: {"ty',
     ("m", {"input_tokens": 3, "output_tokens": 4}, False)),
    ("text/event-stream", b'data: {"ty\n\ndata: {"type": "message_stop"}\n\n', ("", {}, True)),
    ("text/event-stream", b'event: message_stop\ndata: {"type": "message_stop"}\n\ndata: {"type": "ping"}\n\n', ("", {}, True)),
])
def test_usage_is_read_from_streams_plain_answers_and_broken_ones(content_type, body, parsed):
    assert harness.parse_response(content_type, body) == parsed


def test_a_stop_signal_lets_an_open_call_finish_and_be_counted(tmp_path):
    api = _serve(FakeApi(("127.0.0.1", 0), [{"text": "hello", "delay": 1}]))
    key_file = tmp_path / "key"
    key_file.write_text(f"{KEY}\n")
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
    words = [sys.executable, harness.__file__, "127.0.0.1", str(port), f"http://127.0.0.1:{api.server_port}", str(tmp_path), "1000000", "--key-file", str(key_file)]
    process = subprocess.Popen(words)
    body = json.dumps(QUESTION).encode()
    for _ in range(100):
        try:
            agent = socket.create_connection(("127.0.0.1", port))
            break
        except OSError:
            time.sleep(0.05)
    with agent:
        agent.sendall(b"POST /v1/messages HTTP/1.1\r\ncontent-length: %d\r\n\r\n" % len(body) + body)
        while not api.seen:
            time.sleep(0.01)
        process.send_signal(signal.SIGTERM)
        assert process.wait(10) == 0
    assert api.seen[0]["headers"]["x-api-key"] == KEY
    assert _entries(tmp_path)[0]["calls"] == [{"model": "claude-sonnet-5-6", "tokens": ONE_CALL}]
