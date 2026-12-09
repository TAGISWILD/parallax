"""Exercise S08 against Tandem's HTTP API and its S07 recovery command."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit
from urllib.request import urlopen
from uuid import uuid4

import pytest
from typer.testing import CliRunner, Result

from parallax.cards.publish import preview
from parallax.cli import app
from parallax.sync import auth
from parallax.sync.credentials import Credentials, CredentialStore
from parallax.sync.outbox import Outbox, team_fields
from parallax.sync.transport import (
    FeedPage,
    RebuildRequired,
    Receipt,
    Snapshot,
    SyncReadError,
    TandemTransport,
    Ticket,
)
from tests.parallax.unit.cards.conftest import Cards
from tests.parallax.unit.cards.conftest import cards as cards

REPO = "02000000-0000-4000-8000-000000000021"
WORKSPACE = "02000000-0000-4000-8000-000000000001"
AUTHOR = "s02-projection-publisher-only"
REVIEWER = "s02-projection-bob"
ALICE = "s02-projection-alice"
ALICE_ID = "02000000-0000-4000-8000-000000000012"
PUBLICATION = "02000000-0000-4000-8000-000000000041"
FIXTURE_SOURCE = "02000000-0000-4000-8000-000000000031"
SETTINGS = (
    "TANDEM_S08_WEB_ORIGIN",
    "TANDEM_S08_SOURCE",
    "TANDEM_S08_PSQL",
    "TANDEM_S08_TARGET_OWNER",
    "TANDEM_S08_AUTHORITY_OWNER",
    "TANDEM_PARALLAX_AUTHORITY_DATABASE_URL",
    "TANDEM_PARALLAX_RESTORE_DATABASE_URL",
)


def _run(command: list[str], sql: str | None = None) -> str:
    result = subprocess.run(command, input=sql, text=True, capture_output=True, timeout=60)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def test_cli_reviews_and_cancels_a_blocked_publication(
    cards: Cards, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = Credentials("https://tandem.example", "test-session")
    monkeypatch.setenv("PARALLAX", "1")
    monkeypatch.setenv("PARALLAX_HOME", str(cards.ledger.root))
    monkeypatch.setattr(CredentialStore, "load", lambda self: session)
    monkeypatch.setattr(
        TandemTransport, "ticket", lambda self, repo: Ticket(str(uuid4()), "2099-01-01T00:00:00Z")
    )
    monkeypatch.setattr(TandemTransport, "snapshot", lambda self: Snapshot("empty", "initial", ()))
    monkeypatch.setattr(
        TandemTransport, "pull", lambda self, cursor: FeedPage(cursor, "initial", (), False)
    )

    def apply(self: TandemTransport, request: dict[str, object]) -> Receipt:
        assert request["action"] == "register_source"
        return Receipt("applied", 0)

    monkeypatch.setattr(TandemTransport, "apply", apply)
    conclusion = "Private blocked conclusion"
    card_id = cards.concluded("Local review", conclusion)
    revision = cards.store.latest(card_id)
    fields = team_fields(preview(cards.store, revision, "team"))
    outbox = Outbox(cards.ledger, TandemTransport(session.origin, session.token))
    operation_id = outbox.publish(REPO, card_id, revision.revision_id, fields)
    cards.store.quarantine(card_id, "Local review required")

    def cli(*args: str) -> dict[str, object]:
        result = CliRunner().invoke(app, ["--cwd", str(cards.repo.path), "sync", *args])
        assert result.exit_code == 0, (result.output, result.exception)
        assert conclusion not in result.output
        payload = json.loads(result.stdout)
        assert isinstance(payload, dict)
        return payload

    pull = cli("pull")
    blocked = outbox.operation(operation_id)
    assert blocked["result"] == "publication_blocked"
    assert pull == {"projections": [], "review_required": [blocked]}
    operations = cli("status")["operations"]
    assert isinstance(operations, list) and blocked in operations
    cancelled = cli("cancel", operation_id)
    assert (cancelled["operation_id"], cancelled["result"]) == (operation_id, "cancelled")
    assert cli("pull")["review_required"] == []


@pytest.mark.skipif(
    not all(os.environ.get(name) for name in SETTINGS),
    reason="requires the disposable Tandem S08 HTTP, recovery, and PostgreSQL stack",
)
def test_cli_withdrawal_deletion_and_restore(
    cards: Cards,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    origin = os.environ["TANDEM_S08_WEB_ORIGIN"]
    tandem = Path(os.environ["TANDEM_S08_SOURCE"])
    psql = Path(os.environ["TANDEM_S08_PSQL"])
    target = os.environ["TANDEM_S08_TARGET_OWNER"]
    authority = os.environ["TANDEM_S08_AUTHORITY_OWNER"]
    author_home = cards.ledger.root
    reader_home = tmp_path / "reader"
    git_path = cards.repo.path

    def sql(statement: str, database: str = target) -> str:
        return _run([str(psql), "-d", database, "-XAtq", "-v", "ON_ERROR_STOP=1"], statement)

    def cli(*args: str, text: str | None = None, code: int = 0) -> Result:
        result = CliRunner().invoke(app, ["--cwd", str(git_path), "sync", *args], input=text)
        assert result.exit_code == code, (result.output, result.exception)
        return result

    def login(token: str) -> None:
        result = cli("login", "--origin", origin, "--token-stdin", text=token + "\n")
        assert token not in result.output

    def publish(
        revision: str, *, code: int = 0, text: str = "y\n", version: int | None = None
    ) -> dict[str, object]:
        args = ["publish", revision, "--repo", REPO, "--audience", "team"]
        if version is not None:
            args.extend(["--expected-version", str(version)])
        result = cli(*args, text=text, code=code)
        assert "Submit these fields" in result.output
        return json.loads(result.stdout) if code != 1 else {}

    def projections() -> dict[str, dict[str, object]]:
        return {
            item["publication_id"]: item["fields"]
            for item in json.loads(cli("pull").stdout)["projections"]
        }

    def approve(
        publication: object, revision: str, fields: tuple[str, ...], version: int = 1
    ) -> None:
        reviewer = TandemTransport(origin, REVIEWER)
        ticket = reviewer.ticket(REPO)
        result = reviewer.apply(
            {
                "operation_id": ticket.operation_id,
                "scope": REPO,
                "object_type": "publication",
                "object_id": publication,
                "action": "approve",
                "protocol_version": 1,
                "expected_version": version,
                "depends_on": [],
                "payload": {
                    "revision_id": revision,
                    "grants": [{"field_name": key} for key in fields],
                },
            }
        )
        assert result.result == "applied"

    def card(question: str, conclusion: str) -> tuple[str, str]:
        card_id = cards.concluded(question, conclusion)
        return card_id, cards.store.latest(card_id).revision_id

    monkeypatch.setenv("PARALLAX", "1")
    monkeypatch.setenv("PARALLAX_HOME", str(author_home))
    fixture = tandem / "db/tests/parallax_projection_fixtures.sql"
    sql("BEGIN;\n" + fixture.read_text(encoding="utf-8") + "\nCOMMIT;")
    sql(
        "UPDATE api_token SET scopes=scopes || '{parallax:review}'::text[] "
        f"WHERE hash=sha256('{REVIEWER}');"
    )
    sql(
        "UPDATE api_token SET scopes=scopes || '{parallax:read}'::text[] "
        f"WHERE hash=sha256('{AUTHOR}');"
    )
    login(AUTHOR)

    card_id, revision = card("Can we withdraw?", "A team-only conclusion")
    assert publish(revision, code=1, text="n\n") == {}
    assert not json.loads(cli("status").stdout)["operations"]
    original_apply = TandemTransport.apply
    submitted: list[dict[str, object]] = []

    def lose_response(client: TandemTransport, request: dict[str, object]) -> Receipt:
        receipt = original_apply(client, request)
        if request["action"] == "submit":
            assert receipt.result == "applied"
            submitted.append(request)
            raise SyncReadError("simulated lost response after server commit")
        return receipt

    with monkeypatch.context() as context:
        context.setattr(TandemTransport, "apply", lose_response)
        pending = publish(revision, code=3)
    assert pending["state"] == "pending" and submitted[0]["depends_on"]
    operation = pending["operation_id"]
    publication = str(pending["object_id"])
    assert publication not in projections()
    assert (
        sql(f"SELECT count(*) FROM parallax.operation_receipt WHERE operation_id='{operation}';")
        == "1"
    )
    approve(publication, revision, ("question", "conclusion"))

    monkeypatch.setenv("PARALLAX_HOME", str(reader_home))
    key_id = str(uuid4())
    sql(
        "INSERT INTO webauthn_credential (id,principal_id,credential_id,public_key,"
        "backup_eligible,backup_state) "
        f"VALUES ('{key_id}','{ALICE_ID}','s08-test-key','fixture-public-key',false,false);"
    )

    def complete_browser_callback(url: str) -> None:
        query = parse_qs(urlsplit(url).query)
        assert query["scopes"] == ["parallax:read,parallax:publish"]
        assert query["workspace"] == ["parallax-projection-a"]
        code = "s08-code-" + uuid4().hex
        challenge = query["code_challenge"][0]
        # Stub the browser's platform passkey assertion with a real Tandem one-use grant.
        sql(
            f"SELECT tandem_cli_code_issue(sha256('{code}'), '{challenge}', '{ALICE_ID}', "
            f"'{WORKSPACE}', '{key_id}', ARRAY['parallax:read','parallax:publish'], 'Parallax');"
        )
        callback = f"http://127.0.0.1:{int(query['port'][0])}/callback?"
        with pytest.raises(HTTPError) as wrong:
            urlopen(callback + urlencode({"code": code, "state": "wrong"}), timeout=8).close()
        assert wrong.value.code == 400
        wrong.value.close()
        with urlopen(
            callback + urlencode({"code": code, "state": query["state"][0]}), timeout=8
        ) as response:
            assert response.status == 200

    with ThreadPoolExecutor(max_workers=1) as browser, monkeypatch.context() as context:
        callbacks = []
        sign_in = auth.sign_in

        def open_browser(url: str) -> bool:
            callbacks.append(browser.submit(complete_browser_callback, url))
            return True

        context.setattr(webbrowser, "open", open_browser)
        context.setattr(
            auth, "sign_in", lambda url, workspace, launch: sign_in(url, workspace, launch, wait=12)
        )
        result = cli("login", "--origin", origin, "--workspace", "parallax-projection-a")
        callbacks[0].result()
        assert "tdm_cli_" not in result.output
    assert projections()[publication]["conclusion"] == "A team-only conclusion"
    successor = cards.store.revise(card_id, 2, conclusion="A different conclusion").revision_id
    monkeypatch.setenv("PARALLAX_HOME", str(author_home))
    conflict = publish(successor, version=0, code=3)
    assert (conflict["result"], conflict["object_version"]) == ("conflict", 2)
    assert publish(successor, version=2)["object_id"] == publication
    approve(publication, successor, ("question",), version=3)
    monkeypatch.setenv("PARALLAX_HOME", str(reader_home))
    assert projections()[publication] == {"question": "Can we withdraw?"}
    monkeypatch.setenv("PARALLAX_HOME", str(author_home))
    assert (
        json.loads(
            cli(
                "withdraw", publication, successor, "--repo", REPO, "--expected-version", "4"
            ).stdout
        )["object_version"]
        == 5
    )
    monkeypatch.setenv("PARALLAX_HOME", str(reader_home))
    assert publication not in projections()
    monkeypatch.setenv("PARALLAX_HOME", str(author_home))
    assert (
        json.loads(cli("delete", publication, "--repo", REPO, "--expected-version", "5").stdout)[
            "object_version"
        ]
        == 6
    )

    source_card, source_revision = card("Can we delete the source?", "Removed at commit")
    source_pub = str(publish(source_revision)["object_id"])
    approve(source_pub, source_revision, ("conclusion",))
    monkeypatch.setenv("PARALLAX_HOME", str(reader_home))
    assert source_pub in projections()
    monkeypatch.setenv("PARALLAX_HOME", str(author_home))
    deleted = json.loads(
        cli("delete-source", source_card, "--repo", REPO, "--expected-generation", "0").stdout
    )
    assert deleted["object_version"] == 1
    transport = TandemTransport(origin, AUTHOR)
    stale = dict(submitted[0])
    stale.update(
        {
            "operation_id": transport.ticket(REPO).operation_id,
            "object_id": str(uuid4()),
            "depends_on": [],
            "payload": {
                "source_id": deleted["object_id"],
                "source_generation": 0,
                "revision_id": str(uuid4()),
                "projection": {"title": "stale"},
                "preview_confirmed": True,
                "dependencies": [],
            },
        }
    )
    assert transport.apply(stale).result == "source_unavailable"

    monkeypatch.setenv("PARALLAX_HOME", str(reader_home))
    assert source_pub not in projections()
    assert PUBLICATION in projections()
    with monkeypatch.context() as context:

        def unavailable_read(*args: object) -> None:
            raise SyncReadError("simulated offline validation")

        context.setattr(TandemTransport, "pull", unavailable_read)
        assert not cli("pull", code=2).stdout
    assert PUBLICATION in projections()
    pre_restore = TandemTransport(origin, ALICE).snapshot().watermark
    # The test endpoint is isolated. Allow its idle HTTP pool to disconnect
    # so PostgreSQL can clone the target as the future authority.
    target_url, authority_url = urlsplit(target), urlsplit(authority)
    assert target_url.netloc == authority_url.netloc
    target_db, authority_db = target_url.path[1:], authority_url.path[1:]
    assert target_db != authority_db
    assert all(re.fullmatch(r"s08_[a-z0-9_]+", name) for name in (target_db, authority_db))
    admin = urlunsplit(target_url._replace(path="/template1"))
    idle = f"SELECT count(*) FROM pg_stat_activity WHERE datname='{target_db}';"
    for _ in range(20):
        if sql(idle, admin) == "0":
            break
        time.sleep(0.5)
    sql(f"CREATE DATABASE {authority_db} TEMPLATE {target_db};", admin)
    backup_at = datetime.now(timezone.utc).isoformat()
    assert (
        sql(
            rf"""
        SELECT parallax.issue_operation(sha256('{AUTHOR}'), '{REPO}')->>'operation_id' AS op \gset
        SELECT parallax.apply_operation(sha256('{AUTHOR}'), jsonb_build_object(
            'operation_id', :'op', 'scope', '{REPO}', 'object_type', 'source', 'object_id', '{FIXTURE_SOURCE}',
            'action', 'delete_source', 'expected_version', 0, 'protocol_version', 1,
            'payload', '{{}}'::jsonb, 'depends_on', '[]'::jsonb))->>'result';
    """,
            authority,
        )
        == "applied"
    )
    sql(
        f"DELETE FROM membership WHERE workspace_id='{WORKSPACE}' "
        "AND principal_id='02000000-0000-4000-8000-000000000013';",
        authority,
    )

    monkeypatch.setenv("PARALLAX_HOME", str(author_home))
    spare_card, spare_revision = card("Private queued work", "Preserve this private draft")

    def unavailable(*args: object) -> None:
        raise SyncReadError("simulated offline writes")

    with monkeypatch.context() as context:
        context.setattr(TandemTransport, "apply", unavailable)
        queued = publish(spare_revision, code=3)
    assert queued["state"] == "pending"

    _run(["node", str(tandem / "apps/web/scripts/parallax-recover.ts"), WORKSPACE, backup_at])
    result = cli("pull", code=2)
    assert not result.stdout
    assert not json.loads(cli("status").stdout)["authorized"]
    assert cards.store.latest(spare_card).revision_id == spare_revision
    with cards.ledger.read_connection() as db:
        assert db.execute("SELECT count(*) FROM projection_cache").fetchone()[0] == 0
        assert (
            db.execute(
                "SELECT count(*) FROM outbox JOIN sync_intent USING (scope,operation_id) WHERE state='pending'"
            ).fetchone()[0]
            == 2
        )
        assert (
            db.execute(
                "SELECT count(*) FROM outbox WHERE operation_id=?", (conflict["operation_id"],)
            ).fetchone()[0]
            == 1
        )
    monkeypatch.setenv("PARALLAX_HOME", str(reader_home))
    assert not cli("pull", code=2).stdout
    fresh = "s08-fresh-reader"
    sql(
        "INSERT INTO api_token (workspace_id,principal_id,kind,hash,scopes) "
        f"VALUES ('{WORKSPACE}','02000000-0000-4000-8000-000000000012',"
        f"'cli_session',sha256('{fresh}'),'{{parallax:read}}');"
    )
    login(fresh)
    with pytest.raises(RebuildRequired):
        TandemTransport(origin, fresh).pull(pre_restore)
    assert PUBLICATION not in {
        item["publication_id"] for item in json.loads(cli("rebuild").stdout)["projections"]
    }
