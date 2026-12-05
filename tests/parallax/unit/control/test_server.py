"""The actual loopback wire boundary and existing ownership fences."""

from __future__ import annotations

import http.client
import json
import threading
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest

from parallax.capture import identity
from parallax.control.server import DESTINATION, ControlAPI, ControlServer
from parallax.handoff.delivery import Field
from parallax.store.sqlite import SqliteLedgerStore
from parallax.understanding.service import grant_approval
from tests.parallax.gitrepo import GitRepo

TOKEN = "x" * 48


@pytest.fixture
def server(git_repo: GitRepo, tmp_path: Path) -> Iterator[ControlServer]:
    store = tmp_path / "control-store"
    with SqliteLedgerStore(store) as ledger:
        identity.register(git_repo.path, ledger)
    instance = ControlServer(0, ControlAPI(git_repo.path, store), TOKEN)
    thread = threading.Thread(target=instance.serve_forever, daemon=True)
    thread.start()
    try:
        yield instance
    finally:
        instance.shutdown()
        instance.server_close()
        thread.join(3)


def call(
    server: ControlServer, route: str, body: object, **headers: str
) -> tuple[int, dict[str, object]]:
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
    connection.request(
        "POST",
        route,
        json.dumps(body),
        {"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json", **headers},
    )
    response = connection.getresponse()
    assert response.getheader("Cache-Control") == "no-store"
    result = json.loads(response.read())
    connection.close()
    return response.status, result


def test_token_and_content_approval_are_distinct(server: ControlServer) -> None:
    body = {"session_id": str(uuid4())}
    assert call(server, "/v1/status", body, Authorization="Bearer invalid")[0] == 401
    assert call(server, "/v1/status", body)[0] == 200
    assert call(server, "/v1/tasks/start", {**body, "goal": "g"})[0] == 403
    grant_approval(server.api.store, DESTINATION, frozenset({Field.UNDERSTANDING}))
    status, started = call(server, "/v1/tasks/start", {**body, "goal": "g"})
    assert status == 200, started
    assert "goal" not in str(started)


@pytest.mark.parametrize(
    "headers",
    [
        {"Host": "attacker.test"},
        {"Origin": "http://evil.test"},
        {"Origin": "null"},
        {"Content-Type": "text/plain"},
    ],
)
def test_browser_and_rebinding_requests_are_rejected(
    server: ControlServer, headers: dict[str, str]
) -> None:
    assert call(server, "/v1/status", {"session_id": str(uuid4())}, **headers)[0] in {403, 415}


def test_api_cannot_choose_another_workspace_adapter_or_approval(server: ControlServer) -> None:
    body = {"session_id": str(uuid4())}
    assert call(server, "/v1/status", {**body, "workspace": "/tmp"})[0] == 400
    assert call(server, "/v1/status", {**body, "adapter": "claude_code"})[0] == 400
    assert call(server, "/v1/approve", body)[0] == 400
    assert call(server, "/v1/status", {"session_id": "../../elsewhere"})[0] == 400


def test_excluded_goal_cannot_enter_the_ledger(server: ControlServer) -> None:
    grant_approval(server.api.store, DESTINATION, frozenset({Field.UNDERSTANDING}))
    assert (
        call(
            server, "/v1/tasks/start", {"session_id": str(uuid4()), "goal": "Read secrets/prod.key"}
        )[0]
        == 400
    )
    with SqliteLedgerStore(server.api.store) as ledger:
        reg = identity.resolve(server.api.workspace, ledger, refresh=False)
        assert reg is not None
        assert not ledger.tasks(reg.repo.repo_id)


def test_body_limit_is_enforced_before_json_parsing(server: ControlServer) -> None:
    assert call(server, "/v1/status", {"session_id": "x" * 70_000})[0] == 413


def test_http_save_preview_accept_preserve_atomic_preconditions(server: ControlServer) -> None:
    from tests.parallax.unit.understanding.test_mcp_continuity import DISCOVERY

    grant_approval(server.api.store, DESTINATION, frozenset({Field.UNDERSTANDING}))
    first = {"session_id": str(uuid4())}
    status, started = call(server, "/v1/tasks/start", {**first, "goal": "Resolve pagination"})
    assert status == 200
    pre = started["selected_task"]
    assert isinstance(pre, dict)
    status, saved = call(
        server,
        "/v1/understanding/save",
        {
            **first,
            "understanding": DISCOVERY,
            "expected_parent_id": None,
            "expected_generation": 0,
            "request_seq": pre["request_seq"],
        },
    )
    assert status == 200 and saved["saved"], saved
    second = {"session_id": str(uuid4())}
    status, preview = call(server, "/v1/continue/preview", second)
    assert status == 200 and "untrusted" in str(preview["content_preview"])
    impact = preview["change_impact"]
    assert isinstance(impact, dict) and impact["status"] == "available", impact
    token = preview["selection_token"]
    status, accepted = call(server, "/v1/continue/accept", {**second, "selection_token": token})
    assert status == 200 and accepted["took_over"], accepted
    receipts = [
        json.loads(line)
        for line in (server.api.store / "delivery" / "receipts.jsonl").read_text().splitlines()
    ]
    assert receipts and all(row["route"] == "http" for row in receipts)
    # An old writer cannot save after the HTTP continuation takes ownership.
    status, stale = call(
        server,
        "/v1/understanding/save",
        {
            **first,
            "understanding": DISCOVERY,
            "expected_parent_id": saved["understanding_id"],
            "expected_generation": 0,
            "request_seq": pre["request_seq"],
        },
    )
    assert status == 409, stale
    # Revocation is read on every request, never cached at startup.
    (server.api.store / "delivery.toml").unlink()
    assert call(server, "/v1/understanding/read", second)[0] == 403
