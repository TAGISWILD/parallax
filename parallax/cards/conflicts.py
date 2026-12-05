"""Local conflicts (P4 · S09; v5 §3, §6).

Contradictory **concluded** latest revisions on the same scope form a conflict set.
The scope is the card question, normalised (case, spacing and punctuation folded);
an explicit ``scope`` can be declared too.

* An open conflict suppresses automatic reuse of every member revision.
* A human resolves it naming the exact revisions and scope: one chosen revision (or
  none). Afterwards only the chosen revision is eligible; the others remain stored as
  proposals and are never discarded.
* A newly arriving contradictory revision (a new card or a new revision of a member)
  opens a new conflict that ``reopens`` the resolved one.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

from parallax.cards.store import SqliteCardStore
from parallax.contracts import clock, ids
from parallax.contracts.cards import CardRevision, EditorialState
from parallax.contracts.store import InvalidRecordError, NotFoundError


def scope_of(question: str) -> str:
    folded = re.sub(r"[^\w\s]", " ", question.lower())
    return " ".join(folded.split())


def _same(a: str | None, b: str | None) -> bool:
    return scope_of(a or "") == scope_of(b or "")


@dataclass(frozen=True, slots=True)
class Conflict:
    conflict_id: str
    scope: str
    members: tuple[str, ...]  # exact revision IDs
    reopens: str | None
    resolved: bool
    chosen_revision_id: str | None
    purge_state: str | None = None
    source_unavailable: bool = False


def _load_in(store: SqliteCardStore, conn: sqlite3.Connection, repo_id: str) -> list[Conflict]:
    rows = conn.execute(
        "SELECT c.conflict_id,c.scope,c.reopens,r.conflict_id IS NOT NULL,r.chosen_revision_id "
        "FROM card_conflict c LEFT JOIN card_conflict_resolution r USING(conflict_id) "
        "WHERE c.repo_id=? ORDER BY c.opened_at,c.rowid",
        (repo_id,),
    ).fetchall()
    out = []
    for conflict_id, scope, reopens, resolved, chosen in rows:
        raw = conn.execute(
            "SELECT m.revision_id,r.card_id FROM card_conflict_member m "
            "JOIN card_revision r USING(revision_id) WHERE m.conflict_id=? ORDER BY m.revision_id",
            (conflict_id,),
        ).fetchall()
        members = tuple(str(revision) for revision, card in raw if store._visible(conn, card))
        hidden = len(members) != len(raw)
        state = None
        if store.ledger.contract_version >= 5:
            marker = conn.execute(
                "SELECT state FROM card_conflict_purge WHERE conflict_id=?", (conflict_id,)
            ).fetchone()
            state = str(marker[0]) if marker else None
        if hidden:
            # The scope may quote a source's conclusion. Do not wait for lazy purge
            # to suppress it or allow an earlier resolution to authorize reuse.
            scope, chosen, resolved = "[source unavailable]", None, False
            state = "dissolved" if len(members) <= 1 else "needs_review"
        out.append(
            Conflict(conflict_id, scope, members, reopens, bool(resolved), chosen, state, hidden)
        )
    return out


def _load(store: SqliteCardStore, repo_id: str) -> list[Conflict]:
    with store.ledger.read_connection() as conn:
        return _load_in(store, conn, repo_id)


def _member_cards(store: SqliteCardStore, conflict: Conflict) -> set[str]:
    with store.ledger.read_connection() as conn:
        return {
            str(row[0])
            for member in conflict.members
            for row in conn.execute(
                "SELECT card_id FROM card_revision WHERE revision_id=?", (member,)
            )
        }


def _related(store: SqliteCardStore, conflict: Conflict, scope: str, card_ids: set[str]) -> bool:
    if conflict.scope == scope:
        return True
    if conflict.purge_state not in {"needs_review", "reviewed"}:
        return False
    members = _member_cards(store, conflict)
    if not members & card_ids:
        return False
    # A single card moving to a different question does not move the old set.
    # Reconstruct a redacted scope only when every surviving card still agrees
    # on that current concluded scope; never absorb unrelated contradictions.
    try:
        current = [store.latest(card) for card in members]
    except NotFoundError:
        return False
    return all(
        revision.state is EditorialState.CONCLUDED and scope_of(revision.question) == scope
        for revision in current
    )


def conflicts(store: SqliteCardStore, repo_id: str) -> list[Conflict]:
    return _load(store, repo_id)


def _open(
    store: SqliteCardStore, repo_id: str, scope: str, members: list[str], reopens: str | None
) -> str:
    conflict_id = ids.new_id()
    with store.ledger.write_transaction() as conn:
        for member in members:
            store._revision(conn, member)
        conn.execute(
            "INSERT INTO card_conflict VALUES (?, ?, ?, ?, ?)",
            (conflict_id, repo_id, scope, reopens, clock.now()),
        )
        conn.executemany(
            "INSERT INTO card_conflict_member VALUES (?, ?)",
            [(conflict_id, m) for m in sorted(set(members))],
        )
    return conflict_id


def _add_members(store: SqliteCardStore, conflict_id: str, members: list[str]) -> None:
    with store.ledger.write_transaction() as conn:
        for member in members:
            store._revision(conn, member)
        conn.executemany(
            "INSERT OR IGNORE INTO card_conflict_member VALUES (?, ?)",
            [(conflict_id, m) for m in members],
        )


def refresh(store: SqliteCardStore, repo_id: str) -> list[Conflict]:
    """Detect contradictions among concluded latest revisions; open or reopen sets."""
    groups: dict[str, list[CardRevision]] = {}
    for revision in store.latest_revisions(repo_id):
        if revision.state is EditorialState.CONCLUDED:
            groups.setdefault(scope_of(revision.question), []).append(revision)
    existing = _load(store, repo_id)
    for scope, revisions in groups.items():
        distinct = {scope_of(r.conclusion or "") for r in revisions}
        if len(revisions) < 2 or len(distinct) < 2:
            continue
        current = [r.revision_id for r in revisions]
        mine = [c for c in existing if _related(store, c, scope, {r.card_id for r in revisions})]
        open_ = [c for c in mine if not c.resolved]
        if open_:
            _add_members(store, open_[-1].conflict_id, current)
            continue
        if not mine:
            _open(store, repo_id, scope, current, None)
            continue
        last = mine[-1]
        chosen = store.revision(last.chosen_revision_id) if last.chosen_revision_id else None
        arrivals = [r for r in revisions if r.revision_id not in last.members]
        contradicts = [
            r for r in arrivals if chosen is None or not _same(r.conclusion, chosen.conclusion)
        ]
        if contradicts:
            _open(store, repo_id, scope, current, last.conflict_id)
    return _load(store, repo_id)


def resolve(
    store: SqliteCardStore,
    conflict_id: str,
    chosen_revision_id: str | None,
    scope: str,
    resolver: str,
) -> None:
    """A human's scoped resolution naming the exact chosen revision (or none)."""
    with store.ledger.write_transaction() as conn:
        row = conn.execute(
            "SELECT repo_id FROM card_conflict WHERE conflict_id=?", (conflict_id,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"unknown conflict {conflict_id}")
        conflict = next(
            c for c in _load_in(store, conn, str(row[0])) if c.conflict_id == conflict_id
        )
        if conflict.source_unavailable:
            raise InvalidRecordError(
                "conflict source expired; purge expired distillation before resolving"
            )
        if conflict.resolved:
            raise InvalidRecordError("this conflict is already resolved; a new one reopens it")
        if chosen_revision_id is not None and chosen_revision_id not in conflict.members:
            raise InvalidRecordError("the chosen revision is not a member of the conflict")
        if scope != conflict.scope and scope_of(scope) != conflict.scope:
            raise InvalidRecordError("a resolution must name the conflict's scope")
        for member in conflict.members:
            store._revision(conn, member)
        conn.execute(
            "INSERT INTO card_conflict_resolution VALUES (?,?,?,?,?,?)",
            (ids.new_id(), conflict_id, chosen_revision_id, conflict.scope, resolver, clock.now()),
        )


def blocking_reason(store: SqliteCardStore, revision: CardRevision, repo_id: str) -> str | None:
    """Why conflicts suppress automatic reuse of ``revision`` (``None`` if they do not)."""
    scope = scope_of(revision.question)
    mine = [c for c in _load(store, repo_id) if _related(store, c, scope, {revision.card_id})]
    if any(c.purge_state == "needs_review" for c in mine):
        return "conflict requires review after source suppression"
    if not mine:
        return None
    last = mine[-1]
    if not last.resolved:
        return "unresolved conflict for this scope"
    if revision.revision_id == last.chosen_revision_id:
        return None
    if revision.revision_id in last.members:
        return "not the revision chosen when the conflict was resolved"
    chosen = store.revision(last.chosen_revision_id) if last.chosen_revision_id else None
    if chosen is None or not _same(revision.conclusion, chosen.conclusion):
        return "contradicts the resolved conclusion for this scope"
    return None
