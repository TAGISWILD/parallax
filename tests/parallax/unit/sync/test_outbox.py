from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from parallax.contracts.store import ConflictError
from parallax.store.sqlite import SqliteLedgerStore
from parallax.sync import credentials
from parallax.sync.outbox import Outbox
from parallax.sync.transport import Receipt, Scalar, SyncReadError, Ticket


class Tandem:
    origin = "https://tandem.example"
    scope = "session"

    def __init__(self) -> None:
        self.tickets = 0
        self.requests: list[dict[str, object]] = []
        self.lost_response = True

    def ticket(self, repo: str) -> Ticket:
        self.tickets += 1
        return Ticket(str(self.tickets), "2026-12-12T00:00:00Z")

    def apply(self, request: dict[str, object]) -> Receipt:
        self.requests.append(request)
        if request["action"] == "submit" and self.lost_response:
            self.lost_response = False
            raise SyncReadError("response lost")
        if request["expected_version"] == 0:
            return Receipt("conflict", 2)
        return Receipt("applied", int(request["action"] == "submit"))


def test_outbox_retries_exact_ticket_and_never_submits_before_registration(tmp_path: Path) -> None:
    tandem = Tandem()
    with SqliteLedgerStore(tmp_path / "store") as ledger:
        outbox = Outbox(ledger, tandem)
        operation = outbox.publish("repo", "card", "revision", {"conclusion": "Previewed"})
        outbox.flush()
        assert [request["action"] for request in tandem.requests] == ["register_source", "submit"]
        assert tandem.requests[1]["depends_on"] == ["1"]
        assert outbox.operation(operation)["state"] == "pending"
        assert outbox.publish("repo", "card", "revision", {"conclusion": "Previewed"}) == operation
        assert tandem.tickets == 2
        Outbox(ledger, tandem).flush()
        assert tandem.requests[1] == tandem.requests[2]
        assert outbox.operation(operation)["state"] == "applied"
        with ledger.read_connection() as db:
            assert db.execute("SELECT count(*) FROM outbox").fetchone()[0] == 0
        fields: dict[str, Scalar] = {"conclusion": "Updated"}
        conflict = outbox.publish("repo", "card", "revision-two", fields, version=0)
        outbox.flush()
        assert outbox.operation(conflict)["result"] == "conflict"
        assert outbox.publish("repo", "card", "revision-two", fields, version=0) == conflict
        update = outbox.publish("repo", "card", "revision-two", fields, version=2)
        assert update != conflict
        assert outbox.operation(update)["object_id"] == outbox.operation(operation)["object_id"]
        outbox.flush()
        assert tandem.requests[-1]["depends_on"] == []
        assert tandem.requests[-1]["expected_version"] == 2


def test_lifecycle_intents_roll_back_with_the_outbox(tmp_path: Path) -> None:
    with SqliteLedgerStore(tmp_path / "store") as ledger:
        with ledger.write_transaction() as db:
            db.execute(
                "CREATE TRIGGER fail_submit BEFORE INSERT ON outbox WHEN NEW.operation_id='2' "
                "BEGIN SELECT RAISE(ABORT, 'injected failure'); END"
            )
        tandem = Tandem()
        with pytest.raises(ConflictError):
            Outbox(ledger, tandem).publish("repo", "card", "revision", {"title": "Previewed"})
        assert not tandem.requests
        with ledger.read_connection() as db:
            assert db.execute("SELECT count(*) FROM sync_intent").fetchone()[0] == 0
            assert db.execute("SELECT count(*) FROM outbox").fetchone()[0] == 0


class Keyring:
    def __init__(self) -> None:
        self.slots: dict[str, str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.slots.get(username)

    def set_password(self, service: str, username: str, password: str) -> None:
        self.slots[username] = password

    def delete_password(self, service: str, username: str) -> None:
        del self.slots[username]


def test_session_uses_keyring_and_replaces_previous_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keyring = Keyring()
    monkeypatch.setattr(credentials, "_keyring", lambda: keyring)
    store = credentials.CredentialStore(tmp_path)
    first = credentials.Credentials("https://tandem.example", "first-secret")
    second = credentials.Credentials("https://tandem.example", "second-secret")
    assert store.save(first) == "keyring"
    assert store.load() == first
    assert store.save(second) == "keyring"
    assert store.load() == second
    assert list(keyring.slots.values()) == ["second-secret"]
    assert "token" not in json.loads(store.profile.read_text())


def test_file_fallback_can_be_read_only_by_current_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(credentials, "_keyring", lambda: None)
    store = credentials.CredentialStore(tmp_path)
    credentials_to_save = credentials.Credentials("https://tandem.example", "sample-secret")
    assert store.save(credentials_to_save) == "private_file"
    assert store.load() == credentials_to_save
    assert "sample-secret" not in repr(credentials_to_save)
    if os.name == "posix":
        assert stat.S_IMODE(store.profile.stat().st_mode) == 0o600
        store.profile.chmod(0o644)
        with pytest.raises(OSError, match="accessible to other users"):
            store.load()
