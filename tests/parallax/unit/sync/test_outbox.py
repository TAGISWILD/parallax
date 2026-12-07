from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from parallax.contracts.store import ConflictError
from parallax.store.sqlite import SqliteLedgerStore
from parallax.sync import credentials
from parallax.sync.outbox import Mutation, Outbox
from parallax.sync.transport import (
    PublicationState,
    Receipt,
    Scalar,
    SyncReadError,
    TandemTransport,
    Ticket,
)


class Tandem:
    origin = "https://tandem.example"
    scope = "session"

    def __init__(self) -> None:
        self.tickets = 0
        self.requests: list[dict[str, object]] = []
        self.lost_response = True
        self.expired: set[str] = set()
        self.remote: PublicationState | None = None
        self.reconciled: list[tuple[str, str, str, str, tuple[str, ...]]] = []

    def ticket(self, repo: str) -> Ticket:
        self.tickets += 1
        return Ticket(str(self.tickets), "2026-12-12T00:00:00Z")

    def apply(self, request: dict[str, object]) -> Receipt:
        self.requests.append(request)
        if request["operation_id"] in self.expired:
            return Receipt("operation_expired")
        if request["action"] == "submit" and self.lost_response:
            self.lost_response = False
            raise SyncReadError("response lost")
        if request["expected_version"] == 0:
            return Receipt("conflict", 2)
        return Receipt("applied", int(request["action"] == "submit"))

    def publication_state(
        self, repo: str, source: str, publication: str, revision: str, operations: tuple[str, ...]
    ) -> PublicationState:
        self.reconciled.append((repo, source, publication, revision, operations))
        if self.remote is None:
            raise SyncReadError("Current publication state is unavailable")
        return self.remote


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


@pytest.mark.parametrize("already_submitted", [False, True])
def test_replacement_session_checks_current_state_before_using_new_tickets(
    tmp_path: Path, already_submitted: bool
) -> None:
    tandem = Tandem()
    with SqliteLedgerStore(tmp_path / "store") as ledger:
        original = Outbox(ledger, tandem)
        operation = original.publish("repo", "card", "revision", {"title": "Reviewed"})
        original.flush()
        assert original.operation(operation)["state"] == "pending"
        tandem.scope = "replacement"
        replacement = Outbox(ledger, tandem)
        with pytest.raises(SyncReadError):
            replacement.publish("repo", "card", "revision", {"title": "Reviewed"})
        assert tandem.tickets == 2 and original.operation(operation)["state"] == "pending"
        tandem.remote = PublicationState(
            0, 1 if already_submitted else None, already_submitted, frozenset({operation})
        )
        recovered = replacement.publish("repo", "card", "revision", {"title": "Reviewed"})
        assert tandem.reconciled[-1][-1] == (operation,)
        assert original.operation(operation)["result"] == "superseded"
        assert tandem.tickets == (2 if already_submitted else 3)
        replacement.flush()
        assert replacement.operation(recovered)["state"] == "applied"
        if already_submitted:
            assert replacement.operation(recovered)["result"] == "reconciled"
            assert len(tandem.requests) == 2
        else:
            assert tandem.requests[-1]["operation_id"] == recovered
            assert tandem.requests[-1]["depends_on"] == []


@pytest.mark.parametrize("source_registered", [False, True])
def test_expired_dependencies_rebuild_only_missing_operations(
    tmp_path: Path, source_registered: bool
) -> None:
    tandem = Tandem()
    tandem.expired = {"1"}
    tandem.lost_response = False
    with SqliteLedgerStore(tmp_path / "store") as ledger:
        outbox = Outbox(ledger, tandem)
        old = outbox.publish("repo", "card", "revision", {"title": "Reviewed"})
        outbox.flush()
        assert outbox.operation(old)["result"] == "dependency_requires_review"
        tandem.remote = PublicationState(0 if source_registered else None, None, False)
        new = outbox.publish("repo", "card", "revision", {"title": "Reviewed"})
        assert new != old and outbox.operation(old)["result"] == "superseded"
        outbox.flush()
        assert outbox.operation(new)["state"] == "applied"
        assert [row["action"] for row in tandem.requests] == (
            ["register_source", "submit"]
            if source_registered
            else ["register_source", "register_source", "submit"]
        )
        assert tandem.requests[-1]["depends_on"] == ([] if source_registered else ["3"])


def test_unverified_foreign_ticket_is_preserved(tmp_path: Path) -> None:
    tandem = Tandem()
    with SqliteLedgerStore(tmp_path / "store") as ledger:
        original = Outbox(ledger, tandem)
        old = original.publish("repo", "card", "revision", {"title": "Reviewed"})
        tandem.scope = "replacement"
        tandem.remote = PublicationState(None, None, False)
        replacement = Outbox(ledger, tandem)
        assert replacement.publish("repo", "card", "revision", {"title": "Reviewed"}) != old
        assert original.operation(old)["state"] == "pending"


def test_replacement_revision_preserves_an_earlier_pending_registration(tmp_path: Path) -> None:
    tandem = Tandem()
    tandem.lost_response = False
    with SqliteLedgerStore(tmp_path / "store") as ledger:
        original = Outbox(ledger, tandem)
        earlier = original.publish("repo", "card", "revision-a", {"title": "First preview"})
        tandem.scope = "replacement"
        tandem.remote = PublicationState(None, None, False, frozenset({"1"}))
        replacement = Outbox(ledger, tandem)
        later = replacement.publish("repo", "card", "revision-b", {"title": "Second preview"})

        assert tandem.reconciled[-1][-1] == ("1",)
        assert not tandem.requests
        assert original.operation("1")["state"] == "pending"
        assert original.operation(earlier)["state"] == "pending"
        assert replacement.operation(later)["state"] == "pending"

        original.flush()
        assert [request["operation_id"] for request in tandem.requests] == ["1", earlier]
        assert tandem.requests[-1]["depends_on"] == ["1"]
        assert original.operation(earlier)["state"] == "applied"
        assert replacement.operation(later)["state"] == "pending"


def test_replacement_can_retire_a_registration_with_its_only_pending_submission(
    tmp_path: Path,
) -> None:
    tandem = Tandem()
    with SqliteLedgerStore(tmp_path / "store") as ledger:
        original = Outbox(ledger, tandem)
        operation = original.publish("repo", "card", "revision", {"title": "Reviewed"})
        tandem.scope = "replacement"
        tandem.remote = PublicationState(None, None, False, frozenset({"1", operation}))
        replacement = Outbox(ledger, tandem)
        replacement.publish("repo", "card", "revision", {"title": "Reviewed"})

        assert original.operation(operation)["result"] == "superseded"
        assert original.operation("1")["result"] == "superseded"
        with ledger.read_connection() as db:
            assert (
                db.execute(
                    "SELECT count(*) FROM outbox WHERE scope=?", (original.scope,)
                ).fetchone()[0]
                == 0
            )


def test_reconciliation_requires_the_current_publication_version(tmp_path: Path) -> None:
    tandem = Tandem()
    with SqliteLedgerStore(tmp_path / "store") as ledger:
        original = Outbox(ledger, tandem)
        previous = original.publish("repo", "card", "revision", {"title": "Reviewed"})
        tandem.scope = "replacement"
        tandem.remote = PublicationState(0, 3, False, frozenset({previous}))
        replacement = Outbox(ledger, tandem)
        with pytest.raises(ValueError, match="--expected-version 3"):
            replacement.publish("repo", "card", "revision", {"title": "Reviewed"}, version=2)
        assert original.operation(previous)["state"] == "pending" and tandem.tickets == 2
        ticket = replacement.publish("repo", "card", "revision", {"title": "Reviewed"}, version=3)
        tandem.lost_response = False
        replacement.flush()
        assert replacement.operation(ticket)["state"] == "applied"
        assert tandem.requests[-1]["expected_version"] == 3


def test_confirmed_denial_does_not_block_independent_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tandem = TandemTransport("https://tandem.example", "token")
    outcomes = iter(
        (
            (401, {"error": "unauthorised"}),
            (401, {"error": "unauthorised", "operation_denied": True}),
            (200, {"result": "applied", "operation_id": "2", "object_version": 2}),
        )
    )
    tickets = iter((Ticket("1", "expiry"), Ticket("2", "expiry")))
    monkeypatch.setattr(tandem, "ticket", lambda repo: next(tickets))
    monkeypatch.setattr(tandem, "_request", lambda path, body: next(outcomes))
    with SqliteLedgerStore(tmp_path / "store") as ledger:
        outbox = Outbox(ledger, tandem)
        denied = outbox.enqueue("repo", Mutation("delete", "one", 1))
        independent = outbox.enqueue("repo", Mutation("delete", "two", 1))
        outbox.flush()
        assert [item["state"] for item in outbox.status()] == ["pending", "pending"]
        outbox.flush()
        assert outbox.operation(denied)["result"] == "operation_denied"
        assert outbox.operation(denied)["state"] == "review"
        assert outbox.operation(independent)["state"] == "applied"


def test_conflict_without_a_publication_is_confirmed_and_does_not_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tandem = TandemTransport("https://tandem.example", "token")
    sent: list[dict[str, object]] = []
    tickets = iter(Ticket(str(number), "expiry") for number in range(1, 6))

    def respond(path: str, body: dict[str, object]) -> tuple[int, dict[str, object]]:
        sent.append(body)
        stale = body["expected_version"] == 1
        return 409 if stale else 200, {
            "result": "conflict" if stale else "applied",
            "operation_id": body["operation_id"],
            "object_version": None if stale else int(body["action"] == "submit"),
        }

    monkeypatch.setattr(tandem, "ticket", lambda repo: next(tickets))
    monkeypatch.setattr(tandem, "_request", respond)
    with SqliteLedgerStore(tmp_path / "store") as ledger:
        outbox = Outbox(ledger, tandem)
        stale = outbox.publish("repo", "card", "revision", {"title": "Reviewed"}, version=1)
        independent = outbox.enqueue("repo", Mutation("delete", "other", 2))
        outbox.flush()
        assert outbox.operation(stale)["state"] == "review"
        assert outbox.operation(stale)["result"] == "conflict"
        assert outbox.operation(stale)["object_version"] is None
        assert outbox.operation(independent)["state"] == "applied"
        again = outbox.publish("repo", "card", "revision", {"title": "Reviewed"})
        assert again != stale
        outbox.flush()
        assert outbox.operation(again)["state"] == "applied"
        assert sent[-1]["expected_version"] is None and sent[-1]["depends_on"] == []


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
