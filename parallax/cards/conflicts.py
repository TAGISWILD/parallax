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


def _load(store: SqliteCardStore, repo_id: str) -> list[Conflict]:
    with store.ledger.read_connection() as conn:
        rows = conn.execute(
            "SELECT c.conflict_id, c.scope, c.reopens, r.conflict_id IS NOT NULL, "
            "r.chosen_revision_id FROM card_conflict c "
            "LEFT JOIN card_conflict_resolution r ON r.conflict_id = c.conflict_id "
            "WHERE c.repo_id = ? ORDER BY c.opened_at, c.rowid",
            (repo_id,),
        ).fetchall()
        out = []
        for conflict_id, scope, reopens, resolved, chosen in rows:
            members = tuple(
                str(m[0])
                for m in conn.execute(
                    "SELECT revision_id FROM card_conflict_member WHERE conflict_id = ? "
                    "ORDER BY revision_id",
                    (conflict_id,),
                )
            )
            out.append(Conflict(conflict_id, scope, members, reopens, bool(resolved), chosen))
    return out


def conflicts(store: SqliteCardStore, repo_id: str) -> list[Conflict]:
    return _load(store, repo_id)


def _open(
    store: SqliteCardStore, repo_id: str, scope: str, members: list[str], reopens: str | None
) -> str:
    conflict_id = ids.new_id()
    with store.ledger.write_transaction() as conn:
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
        mine = [c for c in existing if c.scope == scope]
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
    with store.ledger.read_connection() as conn:
        row = conn.execute(
            "SELECT repo_id FROM card_conflict WHERE conflict_id = ?", (conflict_id,)
        ).fetchone()
    if row is None:
        raise NotFoundError(f"unknown conflict {conflict_id}")
    conflict = next(c for c in _load(store, str(row[0])) if c.conflict_id == conflict_id)
    if conflict.resolved:
        raise InvalidRecordError("this conflict is already resolved; a new one reopens it")
    if chosen_revision_id is not None and chosen_revision_id not in conflict.members:
        raise InvalidRecordError("the chosen revision is not a member of the conflict")
    if scope != conflict.scope and scope_of(scope) != conflict.scope:
        raise InvalidRecordError("a resolution must name the conflict's scope")
    with store.ledger.write_transaction() as conn:
        conn.execute(
            "INSERT INTO card_conflict_resolution VALUES (?, ?, ?, ?, ?, ?)",
            (ids.new_id(), conflict_id, chosen_revision_id, conflict.scope, resolver, clock.now()),
        )


def blocking_reason(store: SqliteCardStore, revision: CardRevision, repo_id: str) -> str | None:
    """Why conflicts suppress automatic reuse of ``revision`` (``None`` if they do not)."""
    marked: set[str] = set()
    if store.ledger.contract_version >= 5:
        with store.ledger.read_connection() as conn:
            rows = conn.execute(
                "SELECT p.conflict_id,p.state FROM card_conflict_purge p "
                "JOIN card_conflict_member m USING(conflict_id) "
                "JOIN card_revision r ON r.revision_id=m.revision_id "
                "WHERE p.state!='dissolved' AND r.card_id=?",
                (revision.card_id,),
            ).fetchall()
        if any(state == "needs_review" for _, state in rows):
            return "conflict requires review after source suppression"
        marked = {str(conflict_id) for conflict_id, _ in rows}
    scope = scope_of(revision.question)
    mine = [c for c in _load(store, repo_id) if c.scope == scope or c.conflict_id in marked]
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
