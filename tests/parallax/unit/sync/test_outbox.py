from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from parallax.cards.publish import preview
from parallax.cards.store import SqliteCardStore
from parallax.contracts.cards import CardRevision
from parallax.contracts.store import ConflictError
from parallax.store.sqlite import SqliteLedgerStore
from parallax.sync import credentials
from parallax.sync.outbox import Mutation, Outbox, team_fields
from parallax.sync.transport import (
    PublicationState,
    Receipt,
    Scalar,
    SyncReadError,
    TandemTransport,
    Ticket,
)
from tests.parallax.unit.cards.conftest import Cards
from tests.parallax.unit.cards.conftest import cards as cards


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
        self.receipts: dict[str, Receipt] = {}
        self.receipt_reads: list[tuple[str, str]] = []
        self.receipts_unavailable = False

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

    def operation_receipt(self, repo: str, operation_id: str) -> Receipt | None:
        self.receipt_reads.append((repo, operation_id))
        if self.receipts_unavailable:
            raise SyncReadError("receipt lookup unavailable")
        return self.receipts.get(operation_id)


def _concluded(cards: Cards, conclusion: str = "Reviewed") -> CardRevision:
    return cards.store.latest(cards.concluded("What did the tests show?", conclusion))


def _publish(
    outbox: Outbox, cards: Cards, revision: CardRevision, version: int | None = None
) -> str:
    reviewed = preview(cards.store, revision, "team")
    assert reviewed.publishable
    return outbox.publish(
        "repo", revision.card_id, revision.revision_id, team_fields(reviewed), version
    )


def test_outbox_retries_exact_ticket_after_restart_and_preserves_dependencies(cards: Cards) -> None:
    tandem = Tandem()
    revision = _concluded(cards)
    outbox = Outbox(cards.ledger, tandem)
    operation = _publish(outbox, cards, revision)
    outbox.flush()
    assert [request["action"] for request in tandem.requests] == ["register_source", "submit"]
    assert tandem.requests[1]["depends_on"] == ["1"]
    assert outbox.operation(operation)["state"] == "pending"
    assert _publish(outbox, cards, revision) == operation
    assert tandem.tickets == 2
    cards.ledger.close()

    with SqliteLedgerStore(cards.ledger.root) as ledger:
        outbox = Outbox(ledger, tandem)
        outbox.flush()
        assert tandem.requests[1] == tandem.requests[2]
        assert outbox.operation(operation)["state"] == "applied"
        with ledger.read_connection() as db:
            assert db.execute("SELECT count(*) FROM outbox").fetchone()[0] == 0


def test_eligible_publication_updates_keep_version_checks(cards: Cards) -> None:
    tandem = Tandem()
    tandem.lost_response = False
    outbox = Outbox(cards.ledger, tandem)
    revision = _concluded(cards)
    operation = _publish(outbox, cards, revision)
    outbox.flush()
    assert outbox.operation(operation)["state"] == "applied"
    updated = cards.store.revise(revision.card_id, revision.revision_no, conclusion="Updated")
    conflict = _publish(outbox, cards, updated, version=0)
    outbox.flush()
    assert outbox.operation(conflict)["result"] == "conflict"
    assert _publish(outbox, cards, updated, version=0) == conflict
    update = _publish(outbox, cards, updated, version=2)
    assert update != conflict
    assert outbox.operation(update)["object_id"] == outbox.operation(operation)["object_id"]
    outbox.flush()
    assert tandem.requests[-1]["depends_on"] == []
    assert tandem.requests[-1]["expected_version"] == 2


def test_quarantine_holds_unsent_publication_for_local_cancellation(cards: Cards) -> None:
    tandem = Tandem()
    tandem.lost_response = False
    outbox = Outbox(cards.ledger, tandem)
    blocked = _concluded(cards, "Unsent review")
    blocked_operation = _publish(outbox, cards, blocked)
    eligible_operation = _publish(outbox, cards, _concluded(cards, "Independent review"))
    cards.store.quarantine(blocked.card_id, "Under review")

    outbox.flush()

    assert outbox.operation(blocked_operation)["state"] == "review"
    assert outbox.operation(blocked_operation)["result"] == "publication_blocked"
    assert outbox.operation(eligible_operation)["state"] == "applied"
    assert [
        request["operation_id"] for request in tandem.requests if request["action"] == "submit"
    ] == [eligible_operation]
    assert not tandem.receipt_reads

    sent = tandem.requests.copy()
    cancellation = outbox.cancel(blocked_operation)
    assert cancellation["result"] == "cancelled"
    assert cancellation["revision_id"] == blocked.revision_id
    outbox.flush()
    assert tandem.requests == sent
    with cards.ledger.read_connection() as db:
        assert (
            db.execute(
                "SELECT 1 FROM outbox WHERE scope=? AND operation_id=?",
                (tandem.scope, blocked_operation),
            ).fetchone()
            is None
        )


def test_quarantine_reconciles_uncertain_delivery_without_resending_after_restart(
    cards: Cards,
) -> None:
    tandem = Tandem()
    outbox = Outbox(cards.ledger, tandem)
    revision = _concluded(cards)
    operation = _publish(outbox, cards, revision)
    outbox.flush()
    assert outbox.operation(operation)["state"] == "pending"
    sent = tandem.requests.copy()
    assert sent[-1]["operation_id"] == operation
    quarantine = cards.store.quarantine(revision.card_id, "Under review", revision.revision_id)
    cards.ledger.close()

    with SqliteLedgerStore(cards.ledger.root) as ledger:
        restarted = Outbox(ledger, tandem)
        restarted.flush()
        assert restarted.operation(operation)["state"] == "review"
        assert restarted.operation(operation)["result"] == "delivery_uncertain"
        with pytest.raises(ValueError):
            restarted.cancel(operation)
        assert tandem.receipt_reads == [("repo", operation)]
        assert tandem.requests == sent

        # An absent receipt does not establish that the submit never reached Tandem.
        SqliteCardStore(ledger).lift_quarantine(quarantine)
        tandem.receipts[operation] = Receipt("applied", 4)
        restarted.flush()
        status = restarted.operation(operation)
        assert status["state"] == "review"
        assert status["result"] == "suppression_required"
        assert status["object_version"] == 4
        assert status["revision_id"] == revision.revision_id
        assert tandem.receipt_reads == [("repo", operation), ("repo", operation)]
        assert tandem.requests == sent
        assert tandem.tickets == 2

        withdraw = restarted.enqueue(
            str(status["repo_id"]),
            Mutation(
                "withdraw", str(status["object_id"]), 4, {"revision_id": revision.revision_id}
            ),
        )
        restarted.flush()
        assert tandem.requests[:-1] == sent
        assert tandem.requests[-1]["action"] == "withdraw"
        assert restarted.operation(withdraw)["state"] == "applied"
        assert restarted.operation(operation)["result"] == "suppressed"


@pytest.mark.parametrize("old_result", [None, "delivery_uncertain", "suppression_required"])
def test_verified_replacement_recovers_and_suppresses_submission(
    cards: Cards, old_result: str | None
) -> None:
    tandem = Tandem()
    original = Outbox(cards.ledger, tandem)
    revision = _concluded(cards)
    operation = _publish(original, cards, revision)
    original.flush()
    quarantine = cards.store.quarantine(revision.card_id, "Review required")
    if old_result == "suppression_required":
        tandem.receipts[operation] = Receipt("applied", 1)
    if old_result is not None:
        original.flush()
    assert original.operation(operation)["result"] == old_result
    receipt = tandem.receipts.pop(operation, None)

    tandem.scope = "other-publisher"
    tandem.remote = PublicationState(0, 1, True)
    other = Outbox(cards.ledger, tandem)
    other.flush()
    assert other.status() == []
    assert original.operation(operation)["result"] == old_result

    tandem.scope = "other-server"
    original_origin = tandem.origin
    tandem.origin = "https://elsewhere.example"
    other_server = Outbox(cards.ledger, tandem)
    receipt_reads = tandem.receipt_reads.copy()
    assert other_server.status() == []
    assert tandem.receipt_reads == receipt_reads
    tandem.origin = original_origin

    tandem.scope = "replacement-login"
    tandem.remote = PublicationState(0, 1, True, frozenset({operation}))
    replacement = Outbox(cards.ledger, tandem)
    if receipt is not None:
        tandem.receipts[operation] = receipt
    replacement.flush()
    if receipt is None:
        assert replacement.operation(operation)["result"] == "delivery_uncertain"
        tandem.receipts[operation] = Receipt("applied", 1)
        replacement.flush()
    assert replacement.status()[0]["result"] == "suppression_required"
    assert tandem.receipt_reads[-1] == ("repo", operation)
    assert [item["action"] for item in tandem.requests] == ["register_source", "submit"]

    publication = str(replacement.operation(operation)["object_id"])
    withdraw = replacement.enqueue(
        "repo", Mutation("withdraw", publication, 1, {"revision_id": revision.revision_id})
    )
    replacement.flush()
    assert replacement.operation(withdraw)["state"] == "applied"
    assert replacement.operation(operation)["result"] == "suppressed"
    cards.store.lift_quarantine(quarantine)
    updated = cards.store.revise(revision.card_id, revision.revision_no, conclusion="Updated")
    tandem.remote = PublicationState(0, 2, False)
    later = _publish(replacement, cards, updated, version=2)
    replacement.flush()
    assert replacement.operation(later)["state"] == "applied"


def test_lifecycle_intents_roll_back_with_the_outbox(cards: Cards) -> None:
    with cards.ledger.write_transaction() as db:
        db.execute(
            "CREATE TRIGGER fail_submit BEFORE INSERT ON outbox WHEN NEW.operation_id='2' "
            "BEGIN SELECT RAISE(ABORT, 'injected failure'); END"
        )
    tandem = Tandem()
    revision = _concluded(cards)
    with pytest.raises(ConflictError):
        _publish(Outbox(cards.ledger, tandem), cards, revision)
    assert not tandem.requests
    with cards.ledger.read_connection() as db:
        assert db.execute("SELECT count(*) FROM sync_intent").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM outbox").fetchone()[0] == 0


@pytest.mark.parametrize("already_submitted", [False, True])
def test_replacement_session_checks_current_state_before_using_new_tickets(
    cards: Cards, already_submitted: bool
) -> None:
    tandem = Tandem()
    revision = _concluded(cards)
    original = Outbox(cards.ledger, tandem)
    operation = _publish(original, cards, revision)
    original.flush()
    assert original.operation(operation)["state"] == "pending"
    tandem.scope = "replacement"
    replacement = Outbox(cards.ledger, tandem)
    with pytest.raises(SyncReadError):
        _publish(replacement, cards, revision)
    assert tandem.tickets == 2 and original.operation(operation)["state"] == "pending"
    tandem.remote = PublicationState(
        0, 1 if already_submitted else None, already_submitted, frozenset({operation})
    )
    with pytest.raises(ValueError):
        _publish(replacement, cards, revision)
    assert original.operation(operation)["state"] == "pending"
    assert tandem.receipt_reads == [("repo", operation)]
    assert tandem.tickets == 2

    tandem.receipts[operation] = (
        Receipt("applied", 1) if already_submitted else Receipt("conflict", 1)
    )
    recovered = _publish(replacement, cards, revision)
    assert tandem.reconciled[-1][-1] == (operation,)
    assert tandem.receipt_reads == [("repo", operation), ("repo", operation)]
    if already_submitted:
        assert original.operation(operation)["state"] == "applied"
        assert original.operation(operation)["result"] == "applied"
    else:
        assert original.operation(operation)["state"] == "review"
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
    cards: Cards, source_registered: bool
) -> None:
    tandem = Tandem()
    tandem.expired = {"1"}
    tandem.lost_response = False
    outbox = Outbox(cards.ledger, tandem)
    revision = _concluded(cards)
    old = _publish(outbox, cards, revision)
    outbox.flush()
    assert outbox.operation(old)["result"] == "dependency_requires_review"
    tandem.remote = PublicationState(0 if source_registered else None, None, False)
    new = _publish(outbox, cards, revision)
    assert new != old and outbox.operation(old)["result"] == "superseded"
    outbox.flush()
    assert outbox.operation(new)["state"] == "applied"
    assert [row["action"] for row in tandem.requests] == (
        ["register_source", "submit"]
        if source_registered
        else ["register_source", "register_source", "submit"]
    )
    assert tandem.requests[-1]["depends_on"] == ([] if source_registered else ["3"])


def test_unverified_foreign_ticket_is_preserved(cards: Cards) -> None:
    tandem = Tandem()
    original = Outbox(cards.ledger, tandem)
    revision = _concluded(cards)
    old = _publish(original, cards, revision)
    tandem.scope = "replacement"
    tandem.remote = PublicationState(None, None, False)
    replacement = Outbox(cards.ledger, tandem)
    assert _publish(replacement, cards, revision) != old
    assert original.operation(old)["state"] == "pending"


def test_replacement_revision_preserves_an_earlier_pending_registration(cards: Cards) -> None:
    tandem = Tandem()
    tandem.lost_response = False
    original = Outbox(cards.ledger, tandem)
    first = _concluded(cards, "First preview")
    earlier = _publish(original, cards, first)
    tandem.scope = "replacement"
    tandem.remote = PublicationState(None, None, False, frozenset({"1"}))
    replacement = Outbox(cards.ledger, tandem)
    second = cards.store.revise(first.card_id, first.revision_no, conclusion="Second preview")
    later = _publish(replacement, cards, second)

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
    cards: Cards,
) -> None:
    tandem = Tandem()
    original = Outbox(cards.ledger, tandem)
    revision = _concluded(cards)
    operation = _publish(original, cards, revision)
    tandem.scope = "replacement"
    tandem.remote = PublicationState(None, None, False, frozenset({"1", operation}))
    replacement = Outbox(cards.ledger, tandem)
    _publish(replacement, cards, revision)

    assert original.operation(operation)["result"] == "superseded"
    assert original.operation("1")["result"] == "superseded"
    with cards.ledger.read_connection() as db:
        assert (
            db.execute("SELECT count(*) FROM outbox WHERE scope=?", (original.scope,)).fetchone()[0]
            == 0
        )


def test_reconciliation_requires_the_current_publication_version(cards: Cards) -> None:
    tandem = Tandem()
    original = Outbox(cards.ledger, tandem)
    revision = _concluded(cards)
    previous = _publish(original, cards, revision)
    tandem.scope = "replacement"
    tandem.remote = PublicationState(0, 3, False, frozenset({previous}))
    replacement = Outbox(cards.ledger, tandem)
    with pytest.raises(ValueError, match="--expected-version 3"):
        _publish(replacement, cards, revision, version=2)
    assert original.operation(previous)["state"] == "pending" and tandem.tickets == 2
    ticket = _publish(replacement, cards, revision, version=3)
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
    cards: Cards, monkeypatch: pytest.MonkeyPatch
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
    revision = _concluded(cards)
    outbox = Outbox(cards.ledger, tandem)
    stale = _publish(outbox, cards, revision, version=1)
    independent = outbox.enqueue("repo", Mutation("delete", "other", 2))
    outbox.flush()
    assert outbox.operation(stale)["state"] == "review"
    assert outbox.operation(stale)["result"] == "conflict"
    assert outbox.operation(stale)["object_version"] is None
    assert outbox.operation(independent)["state"] == "applied"
    again = _publish(outbox, cards, revision)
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


def _legacy_v12_queue(cards: Cards) -> tuple[Path, CardRevision, str]:
    """A real v12 store holding one attempted, unbound submission of a lost login."""
    import sqlite3

    from parallax.contracts.schema import load_schema
    from parallax.store.limits import DB_FILENAME
    from parallax.store.migrate import split_statements

    revision = _concluded(cards)
    reviewed = team_fields(preview(cards.store, revision, "team"))
    home = cards.ledger.root
    cards.ledger.close()
    db = sqlite3.connect(home / DB_FILENAME)
    db.execute("ALTER TABLE sync_intent DROP COLUMN origin")
    db.execute("ALTER TABLE outbox DROP COLUMN card_id")
    db.execute("ALTER TABLE outbox DROP COLUMN attempted")
    # A v12 store has the v6 notes table: the v15 anchor columns do not exist yet.
    db.execute("DROP TABLE working_note")
    for statement in split_statements(load_schema("006_working_notes.sql")):
        db.execute(statement)
    db.execute("UPDATE schema_meta SET value='12' WHERE key='contract_version'")
    source = Outbox.source_id("repo", revision.card_id)
    publication = Outbox._publication_id("repo", revision.card_id)
    request = {
        "scope": "repo",
        "object_id": publication,
        "payload": {
            "source_id": source,
            "revision_id": revision.revision_id,
            "projection": reviewed,
        },
    }
    db.execute(
        "INSERT INTO sync_intent VALUES (?,?,?,?,?,?,'pending',NULL,NULL)",
        ("lost-login", "legacy-ticket", "repo", publication, "submit", revision.revision_id),
    )
    db.execute(
        "INSERT INTO outbox VALUES (?,?,?,?)",
        ("lost-login", "legacy-ticket", "expiry", json.dumps(request)),
    )
    db.commit()
    db.close()
    return home, revision, publication


def test_real_v12_queue_can_be_bound_after_original_token_is_lost(cards: Cards) -> None:
    home, revision, publication = _legacy_v12_queue(cards)
    tandem = Tandem()
    tandem.scope = "replacement"
    with SqliteLedgerStore(home) as ledger:
        SqliteCardStore(ledger).quarantine(revision.card_id, "Review")
        box = Outbox(ledger, tandem)
        box.flush()
        assert tandem.receipt_reads == []
        assert box.status()[0]["result"] == "legacy_origin_required"
        tandem.remote = PublicationState(0, 1, True)
        with pytest.raises(ValueError, match="ownership"):
            box.bind_legacy("legacy-ticket")
        tandem.remote = PublicationState(0, 1, True, frozenset({"legacy-ticket"}))
        tandem.receipts["legacy-ticket"] = Receipt("applied", 1)
        assert box.bind_legacy("legacy-ticket")["result"] == "suppression_required"
        assert tandem.requests == []
        box.enqueue(
            "repo", Mutation("withdraw", publication, 1, {"revision_id": revision.revision_id})
        )
        box.flush()
        assert box.operation("legacy-ticket")["result"] == "suppressed"


def test_expired_retry_of_an_attempted_submit_keeps_its_receipt_lookup(cards: Cards) -> None:
    tandem = Tandem()
    outbox = Outbox(cards.ledger, tandem)
    revision = _concluded(cards)
    operation = _publish(outbox, cards, revision)
    outbox.flush()  # the submit commits at Tandem but its response is lost
    assert outbox.operation(operation)["state"] == "pending"

    tandem.expired = {operation}  # the retry arrives after the ticket expired
    outbox.flush()
    assert outbox.operation(operation)["result"] == "operation_expired"
    quarantine = cards.store.quarantine(revision.card_id, "Review", revision.revision_id)
    tandem.receipts[operation] = Receipt("applied", 1)
    sent = tandem.requests.copy()
    reads = len(tandem.receipt_reads)

    outbox.flush()

    status = outbox.operation(operation)
    assert (status["state"], status["result"]) == ("review", "suppression_required")
    assert status["object_version"] == 1
    assert len(tandem.receipt_reads) > reads
    assert tandem.requests == sent, "reconciling never replays the submit"
    cards.store.lift_quarantine(quarantine)


def test_expired_retry_records_the_original_receipt_at_once(cards: Cards) -> None:
    tandem = Tandem()
    outbox = Outbox(cards.ledger, tandem)
    revision = _concluded(cards)
    operation = _publish(outbox, cards, revision)
    outbox.flush()
    tandem.expired = {operation}
    tandem.receipts[operation] = Receipt("applied", 1)

    outbox.flush()

    status = outbox.operation(operation)
    assert (status["state"], status["result"]) == ("applied", "applied")
    with cards.ledger.read_connection() as db:
        assert db.execute("SELECT count(*) FROM outbox").fetchone()[0] == 0


def _current_fields(ledger: SqliteLedgerStore, revision: CardRevision) -> dict[str, Scalar]:
    cards = SqliteCardStore(ledger)
    return team_fields(preview(cards, cards.latest(revision.card_id), "team"))


@pytest.mark.parametrize("owned", [True, False])
def test_a_legacy_submission_must_be_bound_before_a_replacement_ticket(
    cards: Cards, owned: bool
) -> None:
    home, revision, _publication = _legacy_v12_queue(cards)
    tandem = Tandem()
    tandem.scope = "replacement"
    with SqliteLedgerStore(home) as ledger:
        box = Outbox(ledger, tandem)
        fields = _current_fields(ledger, revision)
        tandem.remote = PublicationState(
            0, 1 if owned else None, owned, frozenset({"legacy-ticket"}) if owned else frozenset()
        )
        if not owned:
            # Another publisher's unbound entry is none of this login's business.
            ticket = box.publish("repo", revision.card_id, revision.revision_id, fields)
            assert ticket != "legacy-ticket" and tandem.tickets == 2
            assert tandem.reconciled[0][-1] == ("legacy-ticket",)
            return

        with pytest.raises(ValueError, match="bind-legacy"):
            box.publish("repo", revision.card_id, revision.revision_id, fields)
        assert tandem.tickets == 0 and tandem.requests == []
        assert tandem.reconciled[0][-1] == ("legacy-ticket",)

        tandem.receipts["legacy-ticket"] = Receipt("applied", 1)
        assert box.bind_legacy("legacy-ticket")["state"] == "applied"
        again = box.publish("repo", revision.card_id, revision.revision_id, fields)
        assert again == "legacy-ticket" and tandem.tickets == 0 and tandem.requests == []


def test_legacy_bind_keeps_the_operation_visible_when_the_receipt_is_unavailable(
    cards: Cards,
) -> None:
    home, revision, _publication = _legacy_v12_queue(cards)
    tandem = Tandem()
    tandem.scope = "replacement"
    with SqliteLedgerStore(home) as ledger:
        SqliteCardStore(ledger).quarantine(revision.card_id, "Review")
        box = Outbox(ledger, tandem)
        tandem.remote = PublicationState(0, 1, True, frozenset({"legacy-ticket"}))
        tandem.receipts_unavailable = True

        bound = box.bind_legacy("legacy-ticket")

        assert (bound["state"], bound["result"]) == ("review", "delivery_uncertain")
        assert [item["operation_id"] for item in box.status()] == ["legacy-ticket"]
        assert tandem.requests == []

        tandem.receipts_unavailable = False
        tandem.receipts["legacy-ticket"] = Receipt("applied", 1)
        box.flush()
        assert box.operation("legacy-ticket")["result"] == "suppression_required"
        assert tandem.requests == []


def test_windows_acl_timeout_fails_closed_with_a_clear_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess
    from types import SimpleNamespace

    seen: dict[str, object] = {}

    def slow_powershell(*_args: object, **kwargs: object) -> object:
        seen["timeout"] = kwargs.get("timeout")
        raise subprocess.TimeoutExpired("powershell.exe", 60)

    fake_stat = SimpleNamespace(st_mode=0, st_file_attributes=0)
    monkeypatch.setattr("parallax.sync.credentials.sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr("parallax.sync.credentials.subprocess.run", slow_powershell)
    monkeypatch.setattr(Path, "lstat", lambda _self: fake_stat)
    with pytest.raises(OSError, match="timed out; nothing was stored"):
        credentials._private_directory(tmp_path / "creds")
    assert seen["timeout"] == credentials._ACL_TIMEOUT_S and credentials._ACL_TIMEOUT_S >= 60
