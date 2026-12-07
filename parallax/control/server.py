"""Loopback JSON API: a fixed workspace, actor and policy, no command execution.

This is a local backend API, never a browser-facing or public deployment server.
The bearer credential authorizes control of one registered worktree. Field sharing
still requires a separate exact-destination approval in private delivery.toml.
"""

from __future__ import annotations

import hmac
import json
import os
import re
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from uuid import UUID

from parallax.capture import identity
from parallax.capture.policy import load_policy
from parallax.contracts.store import StoreError
from parallax.handoff.approval_config import load_approval
from parallax.handoff.delivery import Destination, Field, is_excluded
from parallax.store.sqlite import SqliteLedgerStore
from parallax.understanding.service import Host, UnderstandingError, UnderstandingService

DESTINATION = Destination("tandem", "local", "http", "v1")
MAX_BODY = 65_536


def _text(data: dict[str, Any], key: str, maximum: int = 4096) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise ValueError("invalid string")
    return value


def _metadata(value: dict[str, Any]) -> dict[str, Any]:
    # The ordinary status API includes user-authored goals. Metadata routes do
    # not bypass content approvals or exclusions by calling that API directly.
    value.pop("workspace", None)
    for row in value.get("open_tasks", []):
        row.pop("goal", None)
    if isinstance(value.get("selected_task"), dict):
        value["selected_task"].pop("goal", None)
    if value.get("capture_errors"):
        value["capture_errors"] = ["capture_unavailable"]
    return value


class ControlAPI:
    def __init__(self, workspace: Path, store: Path) -> None:
        self.workspace = workspace.resolve(strict=True)
        self.store = store.resolve()
        with SqliteLedgerStore(self.store) as ledger:
            if identity.resolve(self.workspace, ledger, refresh=False) is None:
                raise ValueError("register this workspace before starting the control API")

    def call(self, route: str, body: dict[str, Any]) -> dict[str, Any]:
        session = _text(body, "session_id", 36)
        if str(UUID(session)) != session:
            raise ValueError("session_id must be a canonical UUID")
        schemas = {
            "/v1/status": set(),
            "/v1/tasks/start": {"goal"},
            "/v1/tasks/select": {"task_id"},
            "/v1/continue/preview": set(),
            "/v1/continue/accept": {"selection_token"},
            "/v1/understanding/read": set(),
            "/v1/understanding/save": {
                "understanding",
                "expected_parent_id",
                "expected_generation",
                "request_seq",
                "understanding_id",
            },
        }
        if route not in schemas or set(body) - schemas[route] - {"session_id"}:
            raise ValueError("unknown route or fields")
        with SqliteLedgerStore(self.store) as ledger:
            host = Host(
                "tandem",
                "v1",
                "local",
                "tandem:" + session,
                "authenticated_local_api",
                point="http",
            )
            service = UnderstandingService(self.workspace, ledger, host)
            if route == "/v1/status":
                return _metadata(service.status())
            if Field.UNDERSTANDING not in load_approval(ledger.root.resolve(), DESTINATION).fields:
                raise PermissionError("approve tandem/local/http/v1 using private configuration")
            if route == "/v1/tasks/start":
                goal = _text(body, "goal")
                if is_excluded(goal, load_policy(self.workspace).exclude_globs):
                    raise ValueError("goal matches an exclusion")
                return _metadata(service.start_task(goal))
            if route == "/v1/tasks/select":
                return _metadata(service.select_task(_text(body, "task_id", 64)))
            if route == "/v1/continue/preview":
                return _metadata(service.preview_continue())
            if route == "/v1/continue/accept":
                return _metadata(service.accept_continue(_text(body, "selection_token", 8192)))
            if route == "/v1/understanding/read":
                return _metadata(service.read())
            for key in ("expected_generation", "request_seq"):
                if type(body.get(key)) is not int or body[key] < 0:
                    raise ValueError("invalid save precondition")
            parent = body.get("expected_parent_id")
            if "expected_parent_id" not in body or (
                parent is not None and not isinstance(parent, str)
            ):
                raise ValueError("expected_parent_id must be explicit")
            return service.save(
                body.get("understanding"),
                expected_parent_id=parent,
                expected_generation=body["expected_generation"],
                request_seq=body["request_seq"],
                understanding_id=body.get("understanding_id"),
            )


class ControlServer(HTTPServer):
    allow_reuse_address = False

    def __init__(self, port: int, api: ControlAPI, token: str) -> None:
        if re.fullmatch(r"[A-Za-z0-9_-]{32,256}", token) is None:
            raise ValueError("control token must be 32-256 URL-safe characters")
        self.api = api
        self.token = token
        super().__init__(("127.0.0.1", port), Handler)
        self.expected_host = f"127.0.0.1:{self.server_port}"


class Handler(BaseHTTPRequestHandler):
    server: ControlServer
    protocol_version = "HTTP/1.0"

    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(5)

    def log_message(self, format: str, *args: Any) -> None:
        pass  # no prompts, tokens, bodies or content in server access logs

    def reply(self, status: int, value: object) -> None:
        raw = json.dumps(value, ensure_ascii=True).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self) -> None:
        # No browser origins, CORS, forwarding headers, arbitrary paths, user
        # supplied credentials, approvals, exec endpoints or remote bind flag.
        if (
            self.headers.get_all("Host") != [self.server.expected_host]
            or self.headers.get("Origin") is not None
        ):
            self.reply(403, {"error": "invalid_origin_or_host"})
            return
        auth = self.headers.get_all("Authorization") or []
        expected = "Bearer " + self.server.token
        if len(auth) != 1 or not hmac.compare_digest(auth[0].encode(), expected.encode()):
            self.reply(401, {"error": "unauthorized"})
            return
        lengths = self.headers.get_all("Content-Length") or []
        if (
            self.headers.get("Transfer-Encoding") is not None
            or len(lengths) != 1
            or not lengths[0].isdigit()
            or not 0 < int(lengths[0]) <= MAX_BODY
        ):
            self.reply(413, {"error": "invalid_body_length"})
            return
        if self.headers.get("Content-Type") != "application/json":
            self.reply(415, {"error": "json_required"})
            return
        try:
            raw = self.rfile.read(int(lengths[0]))
            if len(raw) != int(lengths[0]):
                raise ValueError("incomplete body")
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise ValueError("object required")
            result = self.server.api.call(self.path, body)
        except PermissionError:
            self.reply(403, {"error": "destination_not_approved"})
        except UnderstandingError as exc:
            self.reply(409, {"error": exc.code})
        except (ValueError, TypeError, KeyError):
            self.reply(400, {"error": "invalid_request"})
        except StoreError:
            self.reply(409, {"error": "store_precondition_or_availability"})
        except Exception:
            self.reply(500, {"error": "control_unavailable"})
        else:
            self.reply(200, result)


def serve(workspace: Path, store: Path, port: int) -> None:
    token = os.environ.get("PARALLAX_CONTROL_TOKEN", "")
    with ControlServer(port, ControlAPI(workspace, store), token) as server:
        server.serve_forever(poll_interval=0.25)
