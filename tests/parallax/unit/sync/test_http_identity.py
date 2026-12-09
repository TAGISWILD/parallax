from __future__ import annotations

import json
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen

import pytest

from parallax import __version__
from parallax.sync.auth import sign_in
from parallax.sync.transport import TandemTransport


@pytest.fixture
def ingress() -> Iterator[tuple[str, list[tuple[str, str, str]]]]:
    seen: list[tuple[str, str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def respond(self) -> None:
            agent = self.headers.get("User-Agent", "")
            seen.append((self.path, agent, self.headers.get("Authorization", "")))
            if agent != f"parallax-ctx/{__version__}":
                self.send_response(403)
                self.end_headers()
                self.wfile.write(b"Generic Python clients blocked by ingress")
                return
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            if self.path.endswith("/ops/ticket"):
                status, body = (
                    201,
                    {"operation_id": "ticket", "expires_at": "future", "protocol_version": 1},
                )
            elif self.path.endswith("/cli/token"):
                status, body = (
                    200,
                    {
                        "token_type": "bearer",
                        "access_token": "session",
                        "scopes": ["parallax:publish"],
                    },
                )
            else:
                status, body = (
                    200,
                    {"watermark": "cursor", "access_generation": "generation", "projections": []},
                )
            payload = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = respond
        do_POST = respond

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", seen
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_sync_get_and_post_pass_ingress_without_changing_bearer(
    ingress: tuple[str, list[tuple[str, str, str]]],
) -> None:
    origin, seen = ingress
    transport = TandemTransport(origin, "fixture-session")
    assert transport.ticket("repo").operation_id == "ticket"
    assert transport.snapshot().watermark == "cursor"
    assert [row[2] for row in seen] == ["Bearer fixture-session", "Bearer fixture-session"]


def test_pkce_token_exchange_passes_same_ingress(
    ingress: tuple[str, list[tuple[str, str, str]]],
) -> None:
    origin, seen = ingress
    callbacks: list[Thread] = []

    def launch(url: str) -> None:
        query = parse_qs(urlsplit(url).query)
        callback = (
            "http://127.0.0.1:"
            + query["port"][0]
            + "/callback?"
            + urlencode({"state": query["state"][0], "code": "fixture-code"})
        )

        def complete() -> None:
            with urlopen(callback, timeout=5) as response:
                response.read()

        thread = Thread(target=complete, daemon=True)
        callbacks.append(thread)
        thread.start()

    try:
        assert sign_in(origin, None, launch, wait=5) == "session"
        assert len(seen) == 1 and seen[0][0] == "/api/auth/cli/token"
        assert seen[0][2] == ""
    finally:
        for thread in callbacks:
            thread.join(timeout=5)
