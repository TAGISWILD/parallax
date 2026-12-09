"""Exercise the production Tandem roles and two separate Parallax stores on loopback."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

import pytest
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import ClientConnection, connect

from parallax.sync.transport import (
    PublicationState,
    RebuildRequired,
    Receipt,
    SyncReadError,
    TandemTransport,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKSPACE_A = "02000000-0000-4000-8000-000000000001"
WORKSPACE_B = "02000000-0000-4000-8000-000000000002"
ALICE_ID = "02000000-0000-4000-8000-000000000012"
REPO_A = "02000000-0000-4000-8000-000000000021"
REPO_B = "02000000-0000-4000-8000-000000000022"
LINEAGE_A = "02000000-0000-4000-8000-000000000031"
LINEAGE_B = "02000000-0000-4000-8000-000000000032"
PUBLIC = "02000000-0000-4000-8000-000000000041"
SEALED = "02000000-0000-4000-8000-000000000042"
OTHER_PUBLIC = "02000000-0000-4000-8000-000000000044"
REVISION = "02000000-0000-4000-8000-000000000051"
MISSING = "02000000-0000-4000-8000-000000000099"
ALICE = "s02-projection-alice"
BOB = "s02-projection-bob"
OTHER = "s02-projection-other"
PUBLISHER = "s02-projection-publisher-only"
PASSWORDS = {
    "tandem": "s09-fixture-owner",
    "tandem_web": "s09-fixture-web",
    "tandem_mcp": "s09-fixture-mcp",
    "tandem_events": "s09-fixture-events",
    "tandem_orch": "s09-fixture-orch",
}
COMPOSE = ("docker", "compose", "-f", str(REPO_ROOT / "docker-compose.parallax.yml"))
ENDPOINTS = ("TANDEM_SOURCE", "TANDEM_S09_WEB_ORIGIN", "TANDEM_S09_MCP_URL", "TANDEM_S09_WAKE_URL")


class Matrix:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.source = Path(os.environ["TANDEM_SOURCE"])
        self.web = os.environ["TANDEM_S09_WEB_ORIGIN"].rstrip("/")
        self.mcp = os.environ["TANDEM_S09_MCP_URL"]
        self.ws = os.environ["TANDEM_S09_WAKE_URL"]
        assert all(urlsplit(url).hostname == "127.0.0.1" for url in (self.web, self.mcp, self.ws))
        self.compose = os.environ.get("TANDEM_S09_COMPOSE") == "1"
        self.opener = build_opener(ProxyHandler({}))

    def wait_for_services(self) -> None:
        mcp, wake = urlsplit(self.mcp), urlsplit(self.ws)
        checks = (
            (self.web + "/api/parallax/v1/snapshot", 401),
            (f"http://{mcp.netloc}/healthz", 200),
            (f"http://{wake.netloc}/healthz", 200),
        )
        deadline = time.monotonic() + 65
        for url, expected in checks:
            while True:
                try:
                    with self.opener.open(url, timeout=3) as response:
                        if response.status == expected:
                            break
                except HTTPError as error:
                    error.close()
                    if error.code == expected:
                        break
                except (URLError, TimeoutError):
                    pass
                assert time.monotonic() < deadline, f"Tandem did not start at {url}"
                time.sleep(0.5)

    def sql(self, statement: str, role: str | None = None, *, denied: bool = False) -> str:
        options = ["-XAtq", "-v", "ON_ERROR_STOP=1"]
        if self.compose:
            login = role or "tandem"
            command = [
                *COMPOSE,
                "exec",
                "-T",
                "-e",
                f"PGPASSWORD={PASSWORDS[login]}",
                "postgres",
                "psql",
                "-h",
                "127.0.0.1",
                "-U",
                login,
                "-d",
                "tandem",
                *options,
            ]
        else:
            database = urlsplit(os.environ["TANDEM_S09_OWNER_DATABASE_URL"])
            if role:
                database = database._replace(netloc=f"{role}@{database.hostname}:{database.port}")
            command = [
                os.environ["TANDEM_S09_PSQL"],
                "-d",
                urlunsplit(database),
                *options,
            ]
        result = subprocess.run(
            command,
            input="\\set VERBOSITY verbose\n" + statement,
            text=True,
            capture_output=True,
            cwd=REPO_ROOT,
            timeout=15,
            check=False,
        )
        if denied:
            assert result.returncode and "42501:" in result.stderr, result.stderr
        else:
            assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    def client(
        self,
        name: str,
        *args: str,
        token: str | None = None,
        code: int = 0,
    ) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        if self.compose:
            command = [*COMPOSE, "exec", "-T", name, "parallax", *args]
        else:
            env.update(
                PARALLAX="1",
                PARALLAX_HOME=str(self.tmp_path / name),
                PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring",
            )
            command = [sys.executable, "-m", "parallax.cli", *args]
        result = subprocess.run(
            command,
            input=None if token is None else token + "\n",
            text=True,
            capture_output=True,
            cwd=REPO_ROOT,
            env=env,
            timeout=30,
            check=False,
        )
        assert result.returncode == code, (name, args, result.returncode, result.stderr)
        return result

    def client_state(self, name: str) -> tuple[str, int]:
        script = (
            "from parallax.store.sqlite import SqliteLedgerStore\n"
            "with SqliteLedgerStore(read_only=True) as ledger, ledger.read_connection() as db:\n"
            "    print(ledger.store_id, db.execute('SELECT count(*) FROM projection_cache').fetchone()[0])"
        )
        if self.compose:
            command = [*COMPOSE, "exec", "-T", name, "python", "-c", script]
        else:
            command = [sys.executable, "-c", script]
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            cwd=REPO_ROOT,
            timeout=15,
            check=True,
            env={**os.environ, "PARALLAX_HOME": str(self.tmp_path / name)},
        )
        store_id, count = result.stdout.strip().split()
        return store_id, int(count)

    def _request(
        self,
        url: str,
        token: str,
        status: int,
        body: dict[str, Any] | None,
    ) -> tuple[Any, str | None]:
        request = Request(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
            data=json.dumps(body).encode() if body is not None else None,
        )
        try:
            response = self.opener.open(request, timeout=10)
        except HTTPError as error:
            response = error
        with response:
            assert response.code == status, (urlsplit(url).path, response.code)
            if response.headers.get_content_type() == "text/event-stream":
                for line in response:
                    if line.startswith(b"data: "):
                        return json.loads(line[6:]), None
                pytest.fail("MCP did not send a JSON-RPC event")
            return json.load(response), response.headers.get("Cache-Control")

    def http(
        self,
        path: str,
        token: str,
        status: int = 200,
        body: dict[str, Any] | None = None,
    ) -> Any:
        value, cache = self._request(self.web + "/api/parallax/v1/" + path, token, status, body)
        assert cache == "no-store"
        return value

    def tool(
        self,
        token: str,
        tool: str,
        args: dict[str, Any],
        *,
        allowed: bool = True,
        status: int = 200,
    ) -> Any:
        value, _ = self._request(
            self.mcp,
            token,
            status,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool, "arguments": args},
            },
        )
        if status != 200:
            assert "error" in value
            return None
        result = value["result"]
        if allowed:
            assert not result.get("isError", False)
            return json.loads(result["content"][0]["text"])
        assert result == {
            "isError": True,
            "content": [{"type": "text", "text": "Publication read unavailable."}],
        }
        return None

    def wake(self, token: str) -> ClientConnection:
        return connect(
            self.ws,
            additional_headers={"Authorization": f"Bearer {token}"},
            proxy=None,
            open_timeout=6,
            close_timeout=2,
        )


def role_boundaries(stack: Matrix) -> None:
    for login in ("tandem_web", "tandem_mcp", "tandem_events", "tandem_orch"):
        assert (
            stack.sql(
                """
            SELECT current_user || ':' || (
              NOT rolsuper AND NOT rolbypassrls AND NOT EXISTS (
                SELECT 1 FROM pg_class AS relation JOIN pg_namespace AS ns ON ns.oid = relation.relnamespace
                WHERE ns.nspname='parallax' AND relation.relowner = pg_roles.oid
              )
            )::text FROM pg_roles WHERE rolname = session_user;
            """,
                login,
            )
            == login + ":true"
        )
        stack.sql(
            "SELECT projection FROM parallax.publication_revision LIMIT 1;", login, denied=True
        )
    assert (
        stack.sql(
            f"SELECT set_config('tandem.workspace_id', '{WORKSPACE_B}', false);"
            f"SELECT workspace_id FROM parallax.authenticate_request(sha256('{ALICE}'));",
            "tandem_web",
        ).splitlines()[-1]
        == WORKSPACE_A
    )
    for login in ("tandem_web", "tandem_mcp", "tandem_events"):
        stack.sql(f"SELECT parallax.maintain_workspace('{WORKSPACE_A}');", login, denied=True)
    stack.sql(
        f"SELECT * FROM parallax.authenticate_request(sha256('{ALICE}'));",
        "tandem_mcp",
        denied=True,
    )
    stack.sql(
        f"SELECT parallax.suspend_workspace('{WORKSPACE_A}', 'restore');",
        "tandem_orch",
        denied=True,
    )
    assert (
        stack.sql(
            f"SELECT parallax.lock_current_source('{WORKSPACE_A}', '{LINEAGE_A}', 0), "
            f"parallax.lock_current_source('{WORKSPACE_B}', '{LINEAGE_B}', 0), "
            f"parallax.lock_current_source('{WORKSPACE_B}', '{LINEAGE_A}', 0), "
            f"parallax.lock_current_source('{WORKSPACE_A}', '{LINEAGE_A}', 1);",
            "tandem_orch",
        )
        == "t|t|f|f"
    )


def read_boundaries(stack: Matrix) -> None:
    alice = stack.http(f"publications/{PUBLIC}", ALICE)
    bob = stack.http(f"publications/{PUBLIC}", BOB)
    assert alice["fields"]["conclusion"] == "Pilot improved throughput."
    assert "Nimbus" not in json.dumps(alice)
    assert "Nimbus" in json.dumps(bob)
    assert stack.http(f"publications/{SEALED}", ALICE, 404) == stack.http(
        f"publications/{MISSING}", ALICE, 404
    )
    assert stack.http(f"publications/{PUBLIC}", OTHER, 404) == stack.http(
        f"publications/{MISSING}", OTHER, 404
    )
    assert stack.http(f"publications/{OTHER_PUBLIC}", OTHER)["fields"] == {
        "title": "Different Workspace Record",
    }
    assert stack.http(f"publications/{OTHER_PUBLIC}", ALICE, 404)
    for token in (PUBLISHER, "s09-agent", "s09-browser"):
        stack.http(f"publications/{PUBLIC}", token, 401)
        stack.tool(
            token,
            "tandem_get_publication",
            {"publication_id": PUBLIC},
            allowed=False,
            status=401 if token == "s09-browser" else 200,
        )
        with pytest.raises(InvalidStatus) as rejected:
            stack.wake(token)
        assert rejected.value.response.status_code == 401
    stack.http("ops/ticket", PUBLISHER, 404, {"scope": REPO_B})
    stack.http("ops/ticket", ALICE, 401, {"scope": REPO_A})

    for token, hidden in (
        (ALICE, ("Nimbus", "Different Workspace Record")),
        (OTHER, ("Orchid", "Nimbus")),
    ):
        listed = stack.http("publications", token)
        exported = stack.http("export", token)
        assert exported == listed
        for word in hidden:
            assert word not in json.dumps(exported)
            query = urlencode({"q": word})
            assert stack.http(f"search?{query}", token)["total"] == 0
            assert stack.tool(token, "tandem_search_publications", {"q": word})["total"] == 0
    assert stack.http("search?q=Nimbus", BOB)["total"] == 1
    assert (
        stack.http("search?title_only=true&q=Orchid", ALICE)["projections"][0]["snippet"]
        == "Orchid Launch Title"
    )
    assert stack.tool(ALICE, "tandem_get_publication", {"publication_id": PUBLIC}) == alice
    stack.tool(OTHER, "tandem_get_publication", {"publication_id": PUBLIC}, allowed=False)


def mutate(
    stack: Matrix,
    token: str,
    action: str,
    object_id: str,
    version: int | None,
    payload: dict[str, str],
) -> None:
    ticket = stack.http("ops/ticket", token, 201, {"scope": REPO_A})
    result = stack.http(
        "ops",
        token,
        200,
        {
            "operation_id": ticket["operation_id"],
            "scope": REPO_A,
            "object_id": object_id,
            "object_type": "source" if action.endswith("source") else "publication",
            "expected_version": version,
            "protocol_version": 1,
            "action": action,
            "depends_on": [],
            "payload": payload,
        },
    )
    assert result["result"] == "applied"


def reconciliation_boundaries(stack: Matrix) -> None:
    publisher = TandemTransport(stack.web, PUBLISHER)
    ticket = publisher.ticket(REPO_A)
    replacement_token = "s09-replacement-publisher"
    stack.sql(
        "INSERT INTO api_token (workspace_id,principal_id,kind,hash,scopes) "
        f"SELECT workspace_id,principal_id,kind,sha256('{replacement_token}'),scopes "
        f"FROM api_token WHERE hash=sha256('{PUBLISHER}');"
    )
    replacement = TandemTransport(stack.web, replacement_token)
    assert replacement.publication_state(
        REPO_A, LINEAGE_A, PUBLIC, REVISION, (ticket.operation_id,)
    ) == (PublicationState(0, 0, True, frozenset({ticket.operation_id})))
    assert replacement.publication_state(
        REPO_A, MISSING, MISSING, REVISION, ()
    ) == PublicationState(None, None, False)
    with pytest.raises(SyncReadError, match="HTTP 404"):
        replacement.publication_state(REPO_B, LINEAGE_B, OTHER_PUBLIC, REVISION, ())
    with pytest.raises(SyncReadError, match="HTTP 401"):
        TandemTransport(stack.web, ALICE).publication_state(REPO_A, LINEAGE_A, PUBLIC, REVISION, ())

    delete: dict[str, object] = {
        "operation_id": ticket.operation_id,
        "scope": REPO_A,
        "object_id": PUBLIC,
        "object_type": "publication",
        "expected_version": 0,
        "protocol_version": 1,
        "action": "delete",
        "depends_on": [],
        "payload": {},
    }
    assert TandemTransport(stack.web, ALICE).apply(delete).result == "operation_denied"
    with pytest.raises(SyncReadError, match="HTTP 401"):
        TandemTransport(stack.web, "s09-invalid-session").apply(delete)

    submission = publisher.ticket(REPO_A).operation_id
    assert replacement.operation_receipt(REPO_A, submission) is None
    receipt = publisher.apply(
        {
            "operation_id": submission,
            "scope": REPO_A,
            "object_id": str(uuid4()),
            "object_type": "publication",
            "expected_version": None,
            "protocol_version": 1,
            "action": "submit",
            "depends_on": [],
            "payload": {
                "source_id": LINEAGE_A,
                "source_generation": 0,
                "revision_id": str(uuid4()),
                "projection": {"title": "Pending receipt fixture"},
                "preview_confirmed": True,
                "dependencies": [],
            },
        }
    )
    assert receipt == Receipt("applied", 1)
    assert replacement.operation_receipt(REPO_A, submission) == receipt
    assert replacement.operation_receipt(REPO_B, submission) is None
    with pytest.raises(SyncReadError, match="HTTP 401"):
        TandemTransport(stack.web, ALICE).operation_receipt(REPO_A, submission)

    for original_token in (BOB, OTHER):
        token = f"{original_token}-publisher"
        stack.sql(
            "INSERT INTO api_token (workspace_id,principal_id,kind,hash,scopes) "
            f"SELECT workspace_id,principal_id,kind,sha256('{token}'),'{{parallax:publish}}' "
            f"FROM api_token WHERE hash=sha256('{original_token}');"
        )
        assert TandemTransport(stack.web, token).operation_receipt(REPO_A, submission) is None


@pytest.mark.skipif(
    not all(os.environ.get(name) for name in ENDPOINTS)
    or (
        os.environ.get("TANDEM_S09_COMPOSE") != "1"
        and not (
            os.environ.get("TANDEM_S09_PSQL") and os.environ.get("TANDEM_S09_OWNER_DATABASE_URL")
        )
    ),
    reason="requires the disposable S09 Tandem stack",
)
def test_production_roles_and_tenant_boundaries(tmp_path: Path) -> None:
    stack = Matrix(tmp_path)
    stack.wait_for_services()
    tandem_fixture = stack.source / "db/tests/parallax_projection_fixtures.sql"
    second_workspace = Path(__file__).with_name("s09") / "second_workspace.sql"
    stack.sql(
        "BEGIN;\n"
        + tandem_fixture.read_text(encoding="utf-8")
        + "\n"
        + second_workspace.read_text(encoding="utf-8")
        + "\nCOMMIT;"
    )
    role_boundaries(stack)
    read_boundaries(stack)
    reconciliation_boundaries(stack)

    def pull(name: str) -> dict[str, Any]:
        return {
            item["publication_id"]: item["fields"]
            for item in json.loads(stack.client(name, "sync", "pull").stdout)["projections"]
        }

    service_origin = "http://127.0.0.1:3000" if stack.compose else stack.web
    for name, token in (("client-a", ALICE), ("client-b", BOB)):
        result = stack.client(
            name, "sync", "login", "--origin", service_origin, "--token-stdin", token=token
        )
        assert token not in result.stdout
    assert pull("client-a")[PUBLIC]["title"] == "Orchid Launch Title"
    assert SEALED not in pull("client-a")
    assert SEALED in pull("client-b")
    a, count_a = stack.client_state("client-a")
    b, count_b = stack.client_state("client-b")
    assert a != b and 0 < count_a < count_b
    old = TandemTransport(stack.web, ALICE).snapshot().watermark

    with stack.wake(ALICE) as alice, stack.wake(BOB) as bob, stack.wake(OTHER) as outsider:
        for connection in (alice, bob, outsider):
            assert connection.recv(timeout=5) == '{"type":"wake"}'
        mutate(
            stack,
            BOB,
            "revoke_grant",
            PUBLIC,
            0,
            {
                "revision_id": REVISION,
                "field_name": "title",
                "principal_id": ALICE_ID,
            },
        )
        for connection in (alice, bob):
            assert connection.recv(timeout=5) == '{"type":"wake"}'
        with pytest.raises(TimeoutError):
            outsider.recv(timeout=1.1)
        with pytest.raises(RebuildRequired):
            TandemTransport(stack.web, ALICE).pull(old)
        assert "title" not in pull("client-a")[PUBLIC]
        assert pull("client-b")[PUBLIC]["title"] == "Orchid Launch Title"
        assert "Orchid" not in json.dumps(stack.http("export", ALICE))
        assert (
            stack.tool(ALICE, "tandem_search_publications", {"q": "Orchid", "title_only": True})[
                "total"
            ]
            == 0
        )

        stack.sql(
            f"DELETE FROM membership WHERE workspace_id='{WORKSPACE_A}' AND principal_id='{ALICE_ID}';"
        )
        mutate(stack, PUBLISHER, "delete_source", LINEAGE_A, 0, {})
        with pytest.raises(ValueError, match="unavailable"):
            TandemTransport(stack.web, PUBLISHER).publication_state(
                REPO_A, LINEAGE_A, PUBLIC, REVISION, ()
            )
        assert bob.recv(timeout=5) == '{"type":"wake"}'
        with pytest.raises(ConnectionClosed) as closed:
            alice.recv(timeout=5)
        assert closed.value.rcvd is not None and closed.value.rcvd.code == 1008
        with pytest.raises(TimeoutError):
            outsider.recv(timeout=1.1)
        assert not stack.client("client-a", "sync", "pull", code=2).stdout
        assert stack.client_state("client-a") == (a, 0)
        assert pull("client-b") == {}
        stack.tool(
            ALICE, "tandem_get_publication", {"publication_id": PUBLIC}, allowed=False, status=401
        )
        assert (
            stack.http(f"publications/{OTHER_PUBLIC}", OTHER)["fields"]["title"]
            == "Different Workspace Record"
        )

    assert (
        stack.sql(
            f"SELECT parallax.lock_current_source('{WORKSPACE_A}', '{LINEAGE_A}', 0), "
            f"parallax.lock_current_source('{WORKSPACE_A}', '{LINEAGE_A}', 1), "
            f"parallax.lock_current_source('{WORKSPACE_B}', '{LINEAGE_B}', 0);",
            "tandem_orch",
        )
        == "f|f|t"
    )
    assert (
        int(stack.sql(f"SELECT parallax.maintain_workspace('{WORKSPACE_A}');", "tandem_orch")) > 0
    )
    assert (
        stack.sql(
            f"SELECT bool_and(projection IS NULL) FROM parallax.publication_revision WHERE workspace_id='{WORKSPACE_A}';"
        )
        == "t"
    )
    assert (
        stack.sql(
            f"SELECT projection->>'title' FROM parallax.publication_revision WHERE workspace_id='{WORKSPACE_B}';"
        )
        == "Different Workspace Record"
    )
