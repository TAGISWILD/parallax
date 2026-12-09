"""Redeem a Tandem passkey login through a one-use loopback PKCE callback."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, HTTPServer
from time import monotonic
from urllib.error import URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from parallax.sync.transport import _HTTP_USER_AGENT, SyncReadError, _NoRedirect, tandem_origin

_SCOPES = ("parallax:read", "parallax:publish")


def sign_in(
    origin: str,
    workspace: str | None,
    launch: Callable[[str], object],
    *,
    wait: float = 180,
) -> str:
    origin = tandem_origin(origin)
    if workspace is not None and not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", workspace):
        raise ValueError("Use a Tandem workspace slug.")
    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    )
    code: str | None = None

    class Callback(BaseHTTPRequestHandler):
        def setup(self) -> None:
            self.request.settimeout(2)
            super().setup()

        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            nonlocal code
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            supplied_state = query.get("state", [""])
            supplied_code = query.get("code", [""])
            valid = (
                url.path == "/callback"
                and len(supplied_state) == len(supplied_code) == 1
                and hmac.compare_digest(supplied_state[0].encode(), state.encode())
                and re.fullmatch(r"[A-Za-z0-9_-]{1,256}", supplied_code[0]) is not None
            )
            if valid:
                code = supplied_code[0]
            message = b"Return to Parallax to finish signing in." if valid else b"Invalid callback."
            self.send_response(200 if valid else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Length", str(len(message)))
            self.end_headers()
            self.wfile.write(message)

    with HTTPServer(("127.0.0.1", 0), Callback) as server:
        query = {
            "port": str(server.server_port),
            "state": state,
            "code_challenge": challenge,
            "scopes": ",".join(_SCOPES),
            "device_label": "Parallax",
        }
        if workspace is not None:
            query["workspace"] = workspace
        launch(origin + "/cli/auth?" + urlencode(query))
        deadline = monotonic() + wait
        while code is None and (remaining := deadline - monotonic()) > 0:
            server.timeout = min(0.5, remaining)
            server.handle_request()
    if code is None:
        raise SyncReadError("Tandem sign-in did not complete.")
    request = Request(
        origin + "/api/auth/cli/token",
        data=json.dumps({"code": code, "code_verifier": verifier}).encode(),
        headers={"Content-Type": "application/json", "User-Agent": _HTTP_USER_AGENT},
    )
    try:
        with build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=15) as response:
            result = json.load(response)
    except (URLError, OSError, ValueError):
        raise SyncReadError("Tandem did not complete the sign-in exchange.") from None
    if isinstance(result, dict) and result.get("token_type") == "bearer":
        token, scopes = result.get("access_token"), result.get("scopes")
        if (
            isinstance(token, str)
            and isinstance(scopes, list)
            and any(scope in scopes for scope in _SCOPES)
        ):
            return token
    raise SyncReadError("Tandem did not grant a Parallax CLI session.")
