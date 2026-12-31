"""The agent container's only route out. It counts every model call and serves PyPI itself instead of
tunnelling. It adds an API key it holds; a subscription login is only passed on, as the gateway docs ask."""

from __future__ import annotations

import argparse
import contextlib
import http.client
import json
import re
import signal
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

MESSAGES_PATH = "/v1/messages"
COUNT_TOKENS_PATH = "/v1/messages/count_tokens"
PACKAGE_HOSTS = {"/pypi/simple/": "https://pypi.org/simple/", "/files/": "https://files.pythonhosted.org/"}
WITHHELD_PACKAGE = "agent-sdlc"
FIELDS_WITH_OTHER_PRICES_OR_NETWORK = ("mcp_servers", "container", "fallbacks", "speed", "inference_geo")
CALLER_HEADER = "x-replay-caller"
MAIN_CALLER = "agent"
HEADERS_NOT_FORWARDED = {
    "host", "connection", "content-length", "transfer-encoding", "accept-encoding", "x-api-key",
    CALLER_HEADER,
}
LIMIT_STATUS = 429
LIMIT_PHRASES = ("usage limit", "credit balance")
UPSTREAM_TIMEOUT_SECONDS = 600


def split_tokens(usage: dict) -> dict[str, int]:
    """The API gives no split for a cache write only when it used the 5-minute default."""
    written = usage.get("cache_creation_input_tokens") or 0
    written_1h = (usage.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0
    return {
        "input": usage.get("input_tokens") or 0,
        "cache_write_5m": written - written_1h,
        "cache_write_1h": written_1h,
        "cache_read": usage.get("cache_read_input_tokens") or 0,
        "output": usage.get("output_tokens") or 0,
    }


def list_calls(model: str, usage: dict) -> list[dict]:
    """The top-level usage leaves out every iteration that is not a plain message, such as compaction."""
    hidden = [step for step in usage.get("iterations") or [] if step.get("type") != "message"]
    calls = [(model, usage), *((step.get("model") or model, step) for step in hidden)]
    return [{"model": name, "tokens": split_tokens(part)} for name, part in calls]


def parse_response(content_type: str, body: bytes) -> tuple[str, dict, bool]:
    """Model, usage, and whether the response ended as the API ends one. A stream repeats its usage
    as running totals, so the last value of each field counts."""
    if not content_type.startswith("text/event-stream"):
        try:
            message = json.loads(body)
        except ValueError:
            return "", {}, False
        return message.get("model", ""), message.get("usage") or {}, True
    model, usage, ended = "", {}, False
    for line in body.splitlines():
        if not line.startswith(b"data:"):
            continue
        try:
            event = json.loads(line[len(b"data:"):])
        except ValueError:
            continue
        message = event.get("message") or {}
        model = message.get("model", model)
        latest = message.get("usage") or event.get("usage") or {}
        usage |= {field: value for field, value in latest.items() if value is not None}
        ended = ended or event.get("type") == "message_stop"
    return model, usage, ended


def find_refusal(request: dict) -> str:
    """A typed tool runs at the API and a URL source is fetched there, both past the network block."""
    for tool in request.get("tools") or []:
        if tool.get("type", "custom") != "custom":
            return f"server tool {tool['type']}"
    for field in FIELDS_WITH_OTHER_PRICES_OR_NETWORK:
        if request.get(field):
            return f"request field {field}"
    if has_url_source([message.get("content") for message in request.get("messages") or []]):
        return "content fetched from a URL"
    return ""


def has_url_source(node: object) -> bool:
    if isinstance(node, list):
        return any(has_url_source(item) for item in node)
    if not isinstance(node, dict) or node.get("type") == "tool_use":
        return False
    source = node.get("source")
    return (isinstance(source, dict) and source.get("type") == "url") or has_url_source(node.get("content"))


def is_limit_reply(status: int, body: bytes) -> bool:
    """An API key that is out of money gets a 400, not a 429, so only the wording tells."""
    text = body.decode(errors="replace").lower()
    return status == LIMIT_STATUS or (status == 400 and any(phrase in text for phrase in LIMIT_PHRASES))


def is_withheld(path: str) -> bool:
    return WITHHELD_PACKAGE in re.sub(r"[-_.]+", "-", unquote(path)).lower()


def open_connection(url: str) -> http.client.HTTPConnection:
    parts = urlsplit(url)
    kind = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    return kind(parts.netloc, timeout=UPSTREAM_TIMEOUT_SECONDS)


class Proxy(ThreadingHTTPServer):
    """The token cap counts every type alike. A request already in flight when it is reached still
    finishes and is counted, so the total can pass the cap by the requests then open. After a rate or
    usage limit nothing more is sent: the run measures the account, not the agent."""

    daemon_threads = False

    def __init__(self, address: tuple[str, int], api_url: str, key: str | None, out: Path, token_cap: int,
                 package_hosts: dict[str, str] = PACKAGE_HOSTS):
        super().__init__(address, Handler)
        self.api_url, self.key, self.out, self.token_cap = api_url, key, out, token_cap
        self.package_hosts = package_hosts
        self.tokens_spent = 0
        self.is_limited = False
        self.lock = threading.Lock()

    def record(self, outcome: str, calls: list[dict] = (), **details: object) -> None:
        with self.lock:
            self.tokens_spent += sum(sum(call["tokens"].values()) for call in calls)
            with (self.out / "usage.jsonl").open("a") as log:
                log.write(json.dumps({"outcome": outcome, "calls": list(calls), **details}) + "\n")

    def save_first_request(self, request: dict) -> None:
        with self.lock:
            path = self.out / "first-request.json"
            if not path.exists():
                path.write_text(json.dumps(request))


class Handler(BaseHTTPRequestHandler):
    server: Proxy

    def log_message(self, *args: object) -> None:
        pass

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["content-length"]))
        path = urlsplit(self.path).path
        if path not in (MESSAGES_PATH, COUNT_TOKENS_PATH):
            return self.refuse(404, f"path {path}")
        request = json.loads(body)
        if refusal := find_refusal(request):
            return self.refuse(400, refusal)
        if self.server.is_limited:
            return self.refuse(400, "the account hit a limit earlier in this run")
        if self.server.tokens_spent >= self.server.token_cap:
            return self.refuse(400, "token cap reached", outcome="capped")
        if path == MESSAGES_PATH:
            self.server.save_first_request(request)
        self.forward(body, billed=path == MESSAGES_PATH)

    def forward(self, body: bytes, billed: bool) -> None:
        headers = {name: value for name, value in self.headers.items() if name.lower() not in HEADERS_NOT_FORWARDED}
        headers["accept-encoding"] = "identity"
        if self.server.key:
            headers = {name: value for name, value in headers.items() if name.lower() != "authorization"}
            headers["x-api-key"] = self.server.key
        connection = open_connection(self.server.api_url)
        try:
            connection.request("POST", self.path, body, headers)
            response = connection.getresponse()
        except (OSError, http.client.HTTPException) as error:
            self.server.record("failed", reason=type(error).__name__)
            return self.send_error_body(502, "the API could not be reached")
        with contextlib.closing(connection):
            received = self.relay(response)
        if is_limit_reply(response.status, received):
            self.server.is_limited = True
            return self.server.record("limited", reason=f"HTTP {response.status}")
        if not billed:
            return
        if response.status != 200:
            return self.server.record("failed", reason=f"HTTP {response.status}")
        model, usage, ended = parse_response(response.headers.get("content-type", ""), received)
        calls = list_calls(model, usage) if model else []
        self.server.record("answered" if ended else "cut short", calls, usage=usage, caller=self.headers.get(CALLER_HEADER, MAIN_CALLER))

    def relay(self, response: http.client.HTTPResponse) -> bytes:
        """Reads to the end even after the client hangs up: the final usage comes last."""
        self.send_response(response.status)
        for name, value in response.headers.items():
            if name.lower() not in HEADERS_NOT_FORWARDED:
                self.send_header(name, value)
        self.end_headers()
        received = bytearray()
        with contextlib.suppress(OSError, http.client.HTTPException):
            while chunk := response.read1():
                received += chunk
                with contextlib.suppress(OSError):
                    self.wfile.write(chunk)
        return bytes(received)

    def do_GET(self) -> None:
        prefix = next((prefix for prefix in self.server.package_hosts if self.path.startswith(prefix)), "")
        if not prefix or is_withheld(self.path):
            return self.refuse(404, f"path {self.path}")
        url = self.server.package_hosts[prefix] + self.path.removeprefix(prefix)
        connection = open_connection(url)
        connection.request("GET", urlsplit(url)._replace(scheme="", netloc="").geturl())
        response = connection.getresponse()
        with contextlib.closing(connection):
            body = response.read()
        if prefix != "/files/":
            body = body.replace(self.server.package_hosts["/files/"].encode(), b"/files/")
        self.send_response(response.status)
        self.send_header("content-type", response.headers.get("content-type", "application/octet-stream"))
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def refuse(self, status: int, reason: str, outcome: str = "refused") -> None:
        self.server.record(outcome, reason=reason)
        self.send_error_body(status, f"replay proxy: {reason}")

    def send_error_body(self, status: int, message: str) -> None:
        body = json.dumps({"type": "error", "error": {"type": "invalid_request_error", "message": message}}).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    parser = argparse.ArgumentParser(prog="proxy")
    parser.add_argument("listen_host")
    parser.add_argument("listen_port", type=int)
    parser.add_argument("api_url")
    parser.add_argument("out", type=Path)
    parser.add_argument("token_cap", type=int)
    parser.add_argument("--key-file", type=Path)
    args = parser.parse_args()
    key = args.key_file.read_text().strip() if args.key_file else None
    if key == "":
        sys.exit("the API key file is blank")
    proxy = Proxy((args.listen_host, args.listen_port), args.api_url, key, args.out, args.token_cap)
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=proxy.shutdown).start())
    with proxy:
        proxy.serve_forever()


if __name__ == "__main__":
    main()
