"""Durable, ticket-bound Tandem publication intents and ordered replay."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from typing import Protocol
from uuid import NAMESPACE_URL, uuid4, uuid5

from parallax.cards.publish import PublicationPreview, preview
from parallax.cards.store import SqliteCardStore
from parallax.contracts.store import NotFoundError
from parallax.store.lock import FileLock
from parallax.store.sqlite import SqliteLedgerStore
from parallax.sync.transport import PublicationState, Receipt, Scalar, SyncReadError, Ticket


class MutationTransport(Protocol):
    @property
    def origin(self) -> str: ...
    @property
    def scope(self) -> str: ...
    def ticket(self, repo: str) -> Ticket: ...
    def apply(self, operation: dict[str, object]) -> Receipt: ...
    def operation_receipt(self, repo: str, operation_id: str) -> Receipt | None: ...
    def publication_state(
        self, repo: str, source: str, publication: str, revision: str, operations: tuple[str, ...]
    ) -> PublicationState: ...


@dataclass(frozen=True, slots=True)
class _Intent:
    scope: str
    operation_id: str
    action: str
    revision_id: str | None
    state: str
    result: str | None
    object_version: int | None
    attempted: int | None


_RECONCILE_RESULTS = {
    "dependency_pending",
    "dependency_requires_review",
    "operation_denied",
    "operation_expired",
    "source_unavailable",
    "superseded",
}

_LOCAL_REVIEW = {"publication_blocked", "delivery_uncertain", "suppression_required"}


@dataclass(frozen=True, slots=True)
class Mutation:
    action: str
    object_id: str
    version: int | None = None
    payload: dict[str, object] = field(default_factory=dict)
    depends_on: tuple[str, ...] = ()


def team_fields(preview: PublicationPreview) -> dict[str, Scalar]:
    """Translate the reviewed fields to Tandem's scalar field names."""
    fields: dict[str, Scalar] = {}
    evidence_index = 0
    for name, value in preview.visible.items():
        if name.startswith("evidence[") and isinstance(value, dict):
            for key, scalar in value.items():
                fields[f"evidence.{evidence_index}.{key}"] = scalar
            evidence_index += 1
        elif name == "assumptions" and isinstance(value, list):
            for index, text in enumerate(value):
                fields[f"assumptions.{index}"] = text
        elif value is None or isinstance(value, (str, int, float, bool)):
            fields[name] = value
        else:
            raise ValueError("The publication preview contains an unsupported field.")
    return fields


class Outbox:
    def __init__(self, ledger: SqliteLedgerStore, transport: MutationTransport) -> None:
        self.ledger = ledger
        self.transport = transport
        self.scope = transport.scope

    def _lock(self) -> FileLock:
        return FileLock(self.ledger.root / "sync-outbox.lock", 5000)

    @staticmethod
    def source_id(repo: str, card_id: str) -> str:
        return str(uuid5(NAMESPACE_URL, f"urn:parallax:{repo}:source:{card_id}"))

    def publish(
        self,
        repo: str,
        card_id: str,
        revision_id: str,
        fields: dict[str, Scalar],
        version: int | None = None,
    ) -> str:
        source = self.source_id(repo, card_id)
        publication = self._publication_id(repo, card_id)
        with self._lock():
            if not self._eligible(
                {
                    "scope": repo,
                    "object_id": publication,
                    "payload": {
                        "source_id": source,
                        "revision_id": revision_id,
                        "projection": fields,
                    },
                },
                card_id,
            ):
                raise ValueError("The local publication preview is blocked or has changed.")
            self._recover_replacement_session()
            self._require_legacy_binding(repo, card_id, publication, revision_id)
            with self.ledger.read_connection() as db:
                history = [
                    _Intent(*row)
                    for row in db.execute(
                        "SELECT scope,operation_id,action,revision_id,state,result,object_version,"
                        "attempted FROM sync_intent LEFT JOIN outbox USING (scope,operation_id) "
                        "WHERE repo_id=? AND origin=? AND ((object_id=? AND action='submit') "
                        "OR (object_id=? AND action='register_source')) ORDER BY sync_intent.rowid DESC",
                        (repo, self.transport.origin, publication, source),
                    )
                ]
            active = [item for item in history if item.scope == self.scope]
            prior = next(
                (
                    item
                    for item in active
                    if item.revision_id == revision_id and item.result != "cancelled"
                ),
                None,
            )
            if prior is not None and prior.state in ("pending", "applied"):
                return prior.operation_id
            if any(item.action == "submit" and item.state == "pending" for item in active):
                raise ValueError("Replay or reconcile the earlier submission before publishing.")
            if any(
                item.result in {"delivery_uncertain", "suppression_required"} for item in active
            ):
                raise ValueError("Resolve the earlier publication delivery before publishing.")

            if prior is not None and prior.result == "conflict" and version != prior.object_version:
                return prior.operation_id
            if (
                prior is not None
                and prior.result not in _RECONCILE_RESULTS
                and prior.result not in ("conflict", "invalid_operation")
            ):
                return prior.operation_id

            registration = next((item for item in active if item.action == "register_source"), None)
            superseded: list[_Intent] = []
            source_generation = 0
            needs_registration = registration is None
            depends_on = (
                (registration.operation_id,)
                if registration and registration.state == "pending"
                else ()
            )

            if (
                any(item.scope != self.scope for item in history)
                or (prior is not None and prior.result != "conflict")
                or (registration is not None and registration.state == "review")
            ):
                candidates = [
                    item
                    for item in history
                    if item.state != "applied"
                    and item.result not in _LOCAL_REVIEW | {"cancelled"}
                    and (item.action == "register_source" or item.revision_id == revision_id)
                ]
                foreign = [
                    item
                    for item in history
                    if item.scope != self.scope
                    and (
                        item in candidates
                        or item.result in {"delivery_uncertain", "suppression_required"}
                    )
                ][:16]
                remote = self.transport.publication_state(
                    repo,
                    source,
                    publication,
                    revision_id,
                    tuple(item.operation_id for item in foreign),
                )
                if any(
                    item.operation_id in remote.owned_operations
                    and item.result in {"delivery_uncertain", "suppression_required"}
                    for item in foreign
                ):
                    raise ValueError("Resolve the earlier publication delivery before publishing.")
                # A replacement login cannot retire another scope's envelope
                # unless Tandem confirms that this publisher owns its ticket.
                superseded = [
                    item
                    for item in candidates
                    if item.scope == self.scope or item.operation_id in remote.owned_operations
                ]
                for item in superseded.copy():
                    if item.action == "submit" and item.state == "pending" and item.attempted:
                        receipt = self.transport.operation_receipt(repo, item.operation_id)
                        if receipt is None:
                            raise ValueError(
                                "The earlier submission still has an unconfirmed delivery."
                            )
                        blocked = self._record_reconciled_receipt(
                            item.scope, item.operation_id, receipt
                        )
                        superseded.remove(item)
                        if blocked:
                            raise ValueError(
                                "The local publication preview is blocked or has changed."
                            )
                        if receipt.result == "applied" and not remote.submitted:
                            raise ValueError(
                                "The earlier submission was applied. Review its Tandem state before publishing."
                            )
                if remote.submitted:
                    with self.ledger.write_transaction() as db:
                        self._supersede(db, superseded)
                        operation_id = prior.operation_id if prior is not None else str(uuid4())
                        db.execute(
                            "INSERT INTO sync_intent (scope,operation_id,repo_id,object_id,action,"
                            "revision_id,state,result,object_version,origin) "
                            "VALUES (?,?,?,?,?,?,'applied','reconciled',?,?) "
                            "ON CONFLICT(scope,operation_id) DO UPDATE SET state='applied', "
                            "result='reconciled',object_version=excluded.object_version",
                            (
                                self.scope,
                                operation_id,
                                repo,
                                publication,
                                "submit",
                                revision_id,
                                remote.publication_version,
                                self.transport.origin,
                            ),
                        )
                    return operation_id
                if prior is not None and prior.result == "invalid_operation":
                    return prior.operation_id
                if remote.publication_version != version:
                    if remote.publication_version is None:
                        raise ValueError(
                            "Tandem has no publication at that version. Confirm again without --expected-version."
                        )
                    raise ValueError(
                        f"Confirm again with --expected-version {remote.publication_version}."
                    )
                needs_registration = remote.source_generation is None
                source_generation = remote.source_generation or 0
                depends_on = ()
            elif version is None and any(
                item.action == "submit" and item.state == "applied" for item in active
            ):
                raise ValueError("Updating a publication requires its current --expected-version.")

            queue: list[tuple[Ticket, Mutation]] = []
            if needs_registration:
                ticket = self.transport.ticket(repo)
                queue.append((ticket, Mutation("register_source", source)))
                depends_on = (ticket.operation_id,)
            submit = Mutation(
                "submit",
                publication,
                version=version,
                payload={
                    "source_id": source,
                    "source_generation": source_generation,
                    "revision_id": revision_id,
                    "projection": fields,
                    "preview_confirmed": True,
                    "dependencies": [],
                },
                depends_on=depends_on,
            )
            ticket = self.transport.ticket(repo)
            queue.append((ticket, submit))
            self._enqueue(repo, queue, superseded, card_id=card_id)
            return ticket.operation_id

    def _require_legacy_binding(
        self, repo: str, card_id: str, publication: str, revision_id: str
    ) -> None:
        """Do not mint a replacement ticket beside an unresolved legacy delivery.

        An unbound submission of this publication may already have committed. Tandem
        says whether this publisher owns it; if so it must be bound and reconciled
        first. One that Tandem does not attribute to this publisher is left alone.
        """
        with self.ledger.read_connection() as db:
            legacy = [
                str(row[0])
                for row in db.execute(
                    "SELECT operation_id FROM sync_intent JOIN outbox USING (scope,operation_id) "
                    "WHERE repo_id=? AND object_id=? AND origin IS NULL AND action='submit' "
                    "AND attempted=1 AND scope<>? ORDER BY sync_intent.rowid LIMIT 16",
                    (repo, publication, self.scope),
                )
            ]
        if not legacy:
            return
        remote = self.transport.publication_state(
            repo, self.source_id(repo, card_id), publication, revision_id, tuple(legacy)
        )
        owned = [operation for operation in legacy if operation in remote.owned_operations]
        if owned:
            raise ValueError(
                "An earlier submission from a previous login may already be delivered. "
                f"Run `parallax sync bind-legacy {owned[0]}` to reconcile it before publishing."
            )

    def enqueue(self, repo: str, mutation: Mutation) -> str:
        if mutation.action == "submit":
            raise ValueError("Use publish to queue a reviewed local card revision.")
        with self._lock():
            with self.ledger.read_connection() as db:
                pending = db.execute(
                    "SELECT outbox.operation_id FROM outbox JOIN sync_intent USING (scope, operation_id) "
                    "WHERE scope=? AND repo_id=? AND object_id=? AND action=? AND state='pending' "
                    "AND json_extract(request_json,'$.expected_version') IS ? "
                    "AND json_extract(request_json,'$.payload.revision_id') IS ?",
                    (
                        self.scope,
                        repo,
                        mutation.object_id,
                        mutation.action,
                        mutation.version,
                        mutation.payload.get("revision_id"),
                    ),
                ).fetchone()
            if pending is not None:
                return str(pending[0])
            ticket = self.transport.ticket(repo)
            self._enqueue(repo, [(ticket, mutation)])
            return ticket.operation_id

    @staticmethod
    def _supersede(db: sqlite3.Connection, intents: list[_Intent]) -> None:
        # Retire submissions first so only surviving dependencies protect a registration.
        for item in sorted(intents, key=lambda intent: intent.action == "register_source"):
            key = (item.scope, item.operation_id)
            if (
                item.action == "register_source"
                and db.execute(
                    "SELECT 1 FROM outbox JOIN sync_intent USING (scope,operation_id) "
                    "CROSS JOIN json_each(outbox.request_json, '$.depends_on') AS dependency "
                    "WHERE outbox.scope=? AND sync_intent.state='pending' AND dependency.value=? LIMIT 1",
                    key,
                ).fetchone()
            ):
                continue
            db.execute(
                "UPDATE sync_intent SET state='review',result='superseded' "
                "WHERE scope=? AND operation_id=?",
                key,
            )
            db.execute("DELETE FROM outbox WHERE scope=? AND operation_id=?", key)

    def _enqueue(
        self,
        repo: str,
        queue: list[tuple[Ticket, Mutation]],
        superseded: list[_Intent] | None = None,
        *,
        card_id: str | None = None,
    ) -> None:
        with self.ledger.write_transaction() as db:
            if superseded:
                self._supersede(db, superseded)
            for ticket, mutation in queue:
                request = {
                    "operation_id": ticket.operation_id,
                    "scope": repo,
                    "object_type": "source"
                    if mutation.action in ("register_source", "delete_source")
                    else "publication",
                    "object_id": mutation.object_id,
                    "action": mutation.action,
                    "protocol_version": 1,
                    "expected_version": mutation.version,
                    "payload": mutation.payload,
                    "depends_on": list(mutation.depends_on),
                }
                db.execute(
                    "INSERT INTO sync_intent (scope,operation_id,repo_id,object_id,action,revision_id,state,origin) "
                    "VALUES (?,?,?,?,?,?,'pending',?)",
                    (
                        self.scope,
                        ticket.operation_id,
                        repo,
                        mutation.object_id,
                        mutation.action,
                        mutation.payload.get("revision_id"),
                        self.transport.origin,
                    ),
                )
                db.execute(
                    "INSERT INTO outbox (scope,operation_id,expires_at,request_json,card_id) "
                    "VALUES (?,?,?,?,?)",
                    (
                        self.scope,
                        ticket.operation_id,
                        ticket.expires_at,
                        json.dumps(request, allow_nan=False),
                        card_id if mutation.action == "submit" else None,
                    ),
                )

    @staticmethod
    def _publication_id(repo: str, card_id: str) -> str:
        return str(uuid5(NAMESPACE_URL, f"urn:parallax:{repo}:publication:{card_id}"))

    def _eligible(self, request: dict[str, object], card_id: str | None) -> bool:
        repo = request.get("scope")
        payload = request.get("payload")
        if not isinstance(repo, str) or not isinstance(payload, dict):
            return False
        revision_id = payload.get("revision_id")
        if not isinstance(revision_id, str):
            return False
        cards = SqliteCardStore(self.ledger)
        with self.ledger.read_snapshot():
            try:
                revision = cards.revision(revision_id)
                # Older envelopes did not store the local card ID. Bind their
                # immutable revision back to both of its deterministic remote IDs.
                if card_id is None:
                    card_id = revision.card_id
                if (
                    revision.card_id != card_id
                    or payload.get("source_id") != self.source_id(repo, card_id)
                    or request.get("object_id") != self._publication_id(repo, card_id)
                ):
                    return False
                current = preview(cards, revision, "team")
                return current.publishable and payload.get("projection") == team_fields(current)
            except NotFoundError:
                return False

    def cancel(self, operation_id: str) -> dict[str, object]:
        """Retire a blocked, unattempted publication and keep its local audit entry."""
        key = (self.scope, operation_id)
        with self._lock(), self.ledger.write_transaction() as db:
            row = db.execute(
                "SELECT state,result,attempted,request_json,card_id FROM sync_intent "
                "LEFT JOIN outbox USING (scope,operation_id) "
                "WHERE scope=? AND operation_id=? AND action='submit'",
                key,
            ).fetchone()
            if row is None:
                raise ValueError("No queued publication has that operation ID in this session.")
            state, result, attempted, request_json, card_id = row
            if result != "cancelled":
                if (
                    attempted != 0
                    or (state, result) not in {("pending", None), ("review", "publication_blocked")}
                    or (result is None and self._eligible(json.loads(request_json), card_id))
                ):
                    raise ValueError(
                        "Only a blocked publication with no send attempt can be cancelled."
                    )
                db.execute(
                    "UPDATE sync_intent SET state='review',result='cancelled' "
                    "WHERE scope=? AND operation_id=?",
                    key,
                )
                db.execute("DELETE FROM outbox WHERE scope=? AND operation_id=?", key)
        return self.operation(operation_id)

    def _prepare_submit(
        self,
        operation_id: str,
        request: dict[str, object],
        card_id: str | None,
        attempted: bool,
        ready: bool,
    ) -> bool:
        key = (self.scope, operation_id)
        with self.ledger.write_transaction() as db:
            if not self._eligible(request, card_id) or (attempted and not ready):
                db.execute(
                    "UPDATE sync_intent SET state='review',result=? "
                    "WHERE scope=? AND operation_id=?",
                    ("delivery_uncertain" if attempted else "publication_blocked", *key),
                )
                return False
            if ready and not attempted:
                # Persist before the network call. A crash after this commit must
                # be treated as a possible delivery, even without a response.
                db.execute("UPDATE outbox SET attempted=1 WHERE scope=? AND operation_id=?", key)
        return True

    def _reconcile_blocked(
        self, repo: str, operation_id: str, *, blocked: bool | None = True
    ) -> None:
        """Record the server's receipt for an operation whose delivery is unknown.

        ``blocked`` is whether the local revision is known to be ineligible; ``None``
        checks it now. An unavailable or absent receipt changes nothing.
        """
        try:
            receipt = self.transport.operation_receipt(repo, operation_id)
        except SyncReadError:
            return
        if receipt is None:
            return
        self._record_reconciled_receipt(self.scope, operation_id, receipt, blocked=blocked)

    def _record_reconciled_receipt(
        self, scope: str, operation_id: str, receipt: Receipt, *, blocked: bool | None = None
    ) -> bool:
        applied = receipt.result == "applied"
        with self.ledger.write_transaction() as db:
            if blocked is None:
                request_json, card_id = db.execute(
                    "SELECT request_json,card_id FROM outbox WHERE scope=? AND operation_id=?",
                    (scope, operation_id),
                ).fetchone()
                blocked = not self._eligible(json.loads(request_json), card_id)
            state = "applied" if applied and not blocked else "review"
            result = "suppression_required" if applied and blocked else receipt.result
            db.execute(
                "UPDATE sync_intent SET state=?,result=?,object_version=? "
                "WHERE scope=? AND operation_id=?",
                (state, result, receipt.object_version, scope, operation_id),
            )
            db.execute("DELETE FROM outbox WHERE scope=? AND operation_id=?", (scope, operation_id))
        return blocked

    def _recover_replacement_session(self) -> None:
        """Transfer held submissions only after Tandem verifies this publisher."""
        with self.ledger.write_transaction() as db:
            db.execute(
                "UPDATE sync_intent SET origin=? WHERE scope=? AND origin IS NULL",
                (self.transport.origin, self.scope),
            )
        with self.ledger.read_connection() as db:
            rows = db.execute(
                "SELECT scope,operation_id,repo_id,object_id,revision_id,result,request_json,card_id "
                "FROM sync_intent LEFT JOIN outbox USING (scope,operation_id) "
                "WHERE scope<>? AND origin=? AND action='submit' AND "
                "(result IN ('delivery_uncertain','suppression_required') "
                "OR (state='pending' AND attempted=1))",
                (self.scope, self.transport.origin),
            ).fetchall()
        for scope, operation_id, repo, publication, revision, result, raw, card_id in rows:
            request = json.loads(raw) if raw is not None else None
            if result is None and (request is None or self._eligible(request, card_id)):
                continue
            try:
                receipt = self.transport.operation_receipt(repo, operation_id)
                if receipt is None:
                    if request is not None:
                        source = request["payload"]["source_id"]
                    else:
                        local = SqliteCardStore(self.ledger).revision(revision)
                        source = self.source_id(repo, local.card_id)
                    remote = self.transport.publication_state(
                        repo, source, publication, revision, (operation_id,)
                    )
                    if operation_id not in remote.owned_operations:
                        continue
            except (SyncReadError, ValueError, NotFoundError):
                continue
            old_key = (scope, operation_id)
            with self.ledger.write_transaction() as db:
                db.execute(
                    "UPDATE sync_intent SET scope=?,state='review',result=? "
                    "WHERE scope=? AND operation_id=?",
                    (self.scope, result or "delivery_uncertain", *old_key),
                )
                db.execute(
                    "UPDATE outbox SET scope=? WHERE scope=? AND operation_id=?",
                    (self.scope, *old_key),
                )
            if receipt is not None and result != "suppression_required":
                self._record_reconciled_receipt(self.scope, operation_id, receipt, blocked=True)

    def flush(self) -> None:
        with self._lock():
            self._recover_replacement_session()
            with self.ledger.read_connection() as db:
                rows = db.execute(
                    "SELECT outbox.operation_id, request_json, card_id, attempted, result, repo_id "
                    "FROM outbox "
                    "JOIN sync_intent USING (scope,operation_id) "
                    "WHERE scope=? AND (state='pending' OR result='delivery_uncertain' "
                    # Tandem checks ticket expiry before it replays a receipt, so a retry of
                    # a submit that may have committed can report expiry. Keep asking.
                    "OR (result='operation_expired' AND attempted=1 AND action='submit')) "
                    "ORDER BY outbox.rowid",
                    (self.scope,),
                ).fetchall()
                states = dict(
                    db.execute(
                        "SELECT operation_id,state FROM sync_intent WHERE scope=?", (self.scope,)
                    ).fetchall()
                )
            for operation_id, request_json, card_id, attempted, result, repo in rows:
                if result in ("delivery_uncertain", "operation_expired"):
                    self._reconcile_blocked(
                        repo, operation_id, blocked=True if result == "delivery_uncertain" else None
                    )
                    continue
                request = json.loads(request_json)
                ready = all(states.get(parent) == "applied" for parent in request["depends_on"])
                try:
                    if request["action"] == "submit":
                        with SqliteCardStore(self.ledger).publication_lock():
                            allowed = self._prepare_submit(
                                operation_id, request, card_id, bool(attempted), ready
                            )
                            if allowed and ready:
                                receipt = self.transport.apply(request)
                            else:
                                receipt = Receipt("dependency_requires_review")
                        if not allowed:
                            if attempted:
                                self._reconcile_blocked(repo, operation_id)
                            states[operation_id] = "review"
                            continue
                    elif ready:
                        receipt = self.transport.apply(request)
                    else:
                        receipt = Receipt("dependency_requires_review")
                except SyncReadError:
                    # With an eligible revision, the next flush can replay this exact envelope.
                    return
                state = "applied" if receipt.result == "applied" else "review"
                with self.ledger.write_transaction() as db:
                    db.execute(
                        "UPDATE sync_intent SET state=?,result=?,object_version=? "
                        "WHERE scope=? AND operation_id=?",
                        (state, receipt.result, receipt.object_version, self.scope, operation_id),
                    )
                    if state == "applied":
                        db.execute(
                            "DELETE FROM outbox WHERE scope=? AND operation_id=?",
                            (self.scope, operation_id),
                        )
                        self._record_suppression(db, request)
                if receipt.result == "operation_expired" and request["action"] == "submit":
                    # The original attempt may have committed before this retry expired.
                    self._reconcile_blocked(repo, operation_id, blocked=None)
                    with self.ledger.read_connection() as db:
                        state = str(
                            db.execute(
                                "SELECT state FROM sync_intent WHERE scope=? AND operation_id=?",
                                (self.scope, operation_id),
                            ).fetchone()[0]
                        )
                states[operation_id] = state

    def _record_suppression(self, db: sqlite3.Connection, request: dict[str, object]) -> None:
        action = request["action"]
        if action not in ("withdraw", "delete"):
            return
        payload = request["payload"]
        revision_id = payload.get("revision_id") if isinstance(payload, dict) else None
        retired = db.execute(
            "UPDATE sync_intent SET result='suppressed' WHERE scope=? AND repo_id=? AND object_id=? "
            "AND action='submit' AND result IN ('suppression_required','delivery_uncertain') "
            "AND (?='delete' OR revision_id=?) RETURNING operation_id",
            (self.scope, request["scope"], request["object_id"], action, revision_id),
        ).fetchall()
        db.executemany(
            "DELETE FROM outbox WHERE scope=? AND operation_id=?",
            [(self.scope, row[0]) for row in retired],
        )

    def bind_legacy(self, operation_id: str) -> dict[str, object]:
        """Explicitly bind an unbound legacy submission after server verification."""
        with self._lock():
            with self.ledger.read_connection() as db:
                rows = db.execute(
                    "SELECT scope,repo_id,object_id,revision_id,request_json FROM sync_intent "
                    "JOIN outbox USING (scope,operation_id) WHERE operation_id=? "
                    "AND origin IS NULL AND action='submit' AND attempted=1",
                    (operation_id,),
                ).fetchall()
            if len(rows) != 1:
                raise ValueError("Choose one unbound legacy submission from sync status.")
            scope, repo, publication, revision, raw = rows[0]
            request = json.loads(raw)
            remote = self.transport.publication_state(
                repo, request["payload"]["source_id"], publication, revision, (operation_id,)
            )
            if operation_id not in remote.owned_operations:
                raise ValueError("Tandem could not verify ownership of this legacy operation.")
            # Tandem verified ownership. Bind the origin and move the entry to this login
            # in one transaction, so it stays visible if the receipt cannot be read yet.
            with self.ledger.write_transaction() as db:
                bound = db.execute(
                    "UPDATE sync_intent SET scope=?,origin=?,state='review',"
                    "result='delivery_uncertain' WHERE scope=? AND operation_id=? "
                    "AND origin IS NULL",
                    (self.scope, self.transport.origin, scope, operation_id),
                ).rowcount
                if bound != 1:
                    raise ValueError("Choose one unbound legacy submission from sync status.")
                db.execute(
                    "UPDATE outbox SET scope=? WHERE scope=? AND operation_id=?",
                    (self.scope, scope, operation_id),
                )
            self._reconcile_blocked(repo, operation_id, blocked=None)
            return self.operation(operation_id)

    def status(self) -> list[dict[str, object]]:
        with self._lock():
            self._recover_replacement_session()
            operations = self._operations()
            with self.ledger.read_connection() as db:
                rows = db.execute(
                    "SELECT operation_id,repo_id,object_id,revision_id FROM sync_intent "
                    "JOIN outbox USING (scope,operation_id) WHERE origin IS NULL "
                    "AND action='submit' AND attempted=1 AND scope<>?",
                    (self.scope,),
                ).fetchall()
            operations.extend(
                dict(
                    zip(("operation_id", "repo_id", "object_id", "revision_id"), row, strict=True),
                    state="review",
                    result="legacy_origin_required",
                )
                for row in rows
            )
            return operations

    def operation(self, operation_id: str) -> dict[str, object]:
        return self._operations(operation_id)[0]

    def _operations(self, operation_id: str | None = None) -> list[dict[str, object]]:
        with self.ledger.read_connection() as db:
            cursor = db.execute(
                "SELECT operation_id,repo_id,object_id,action,revision_id,state,result,object_version "
                "FROM sync_intent WHERE scope=? AND (? IS NULL OR operation_id=?) ORDER BY rowid",
                (self.scope, operation_id, operation_id),
            )
            columns = [item[0] for item in cursor.description]
            return [dict(zip(columns, row, strict=True)) for row in cursor]
