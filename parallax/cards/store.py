"""``SqliteCardStore`` (P4 · S01/S02; v5 §3, §6).

Cards live in the ledger database (schema ``003_cards.sql``) and share its write
lock, so card and capture writes never interleave. Every revision is immutable:
``revise`` writes a complete new revision (question, conclusion, state, evidence,
assumptions, anchors) whose ``supersedes`` names the previous one. Approval,
applicability and quarantine attach to an exact revision and therefore never carry
over. A stale ``expected_revision_no`` raises ``RevisionConflictError`` with the
submitted proposal intact and nothing written.

Only explicit or human revisions may conclude a card: distilled (P5) revisions stay
drafts (v5 §7, P4 · S05).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from parallax.contracts import clock, ids
from parallax.contracts.cards import (
    Anchor,
    Applicability,
    Assumption,
    AssumptionRole,
    CardRevision,
    CardSource,
    EditorialState,
    Evidence,
    RevisionConflictError,
)
from parallax.contracts.records import Outcome
from parallax.contracts.store import ConflictError, InvalidRecordError, NotFoundError
from parallax.store.lock import FileLock
from parallax.store.sqlite import SqliteLedgerStore

REVISABLE = frozenset(
    {
        "question",
        "conclusion",
        "state",
        "evidence",
        "assumptions",
        "source_observation_id",
        "task_id",
        "author",
        "source",
    }
)
CONCLUDERS = frozenset({CardSource.EXPLICIT, CardSource.HUMAN})

_REV_COLS = (
    "revision_id, card_id, revision_no, author, source, question, conclusion, state, "
    "source_observation_id, supersedes, task_id, created_at"
)


@dataclass(frozen=True, slots=True)
class ApplicabilityRecord:
    check_id: str
    revision_id: str
    observation_id: str | None
    result: Applicability
    details: tuple[dict[str, Any], ...]
    checked_at: str


@dataclass(frozen=True, slots=True)
class Quarantine:
    quarantine_id: str
    card_id: str
    revision_id: str | None
    reason: str
    placed_at: str
    lifted_at: str | None


def _validate(revision: CardRevision) -> None:
    if not revision.question.strip():
        raise InvalidRecordError("a card needs a question")
    if revision.state is EditorialState.CONCLUDED:
        if not (revision.conclusion or "").strip():
            raise InvalidRecordError("a concluded revision needs a conclusion")
        if revision.source not in CONCLUDERS:
            raise InvalidRecordError(
                f"{revision.source.value} revisions stay drafts; only an explicit or human "
                "action concludes a card"
            )
    seen: set[str] = set()
    for ev in revision.evidence:
        if ev.evidence_id in seen:
            raise InvalidRecordError(f"duplicate evidence {ev.evidence_id}")
        seen.add(ev.evidence_id)
        if not ev.claim.strip() or not ev.procedure.strip():
            raise InvalidRecordError("evidence needs the claim it supports and a procedure")
    for assumption in _all_assumptions(revision):
        for anchor in assumption[1].anchors:
            if anchor.verification not in ("symbol_digest", "file_digest", "config_key", "manual"):
                raise InvalidRecordError(f"unknown anchor verification {anchor.verification!r}")


def _all_assumptions(revision: CardRevision) -> list[tuple[str | None, Assumption]]:
    pairs: list[tuple[str | None, Assumption]] = [(None, a) for a in revision.assumptions]
    for ev in revision.evidence:
        pairs.extend((ev.evidence_id, a) for a in ev.assumptions)
    return pairs


class SqliteCardStore:
    """Implements ``parallax.contracts.cards.CardStore`` on the ledger database."""

    def __init__(self, ledger: SqliteLedgerStore) -> None:
        if ledger.contract_version < 3:
            raise InvalidRecordError("the store predates the card schema (contract v3)")
        self.ledger = ledger

    # ------------------------------------------------------------------ writes

    def create(
        self,
        repo_id: str,
        question: str,
        author: str,
        source: CardSource,
        task_id: str | None,
    ) -> CardRevision:
        with self.ledger.write_transaction() as conn:
            if (
                conn.execute(
                    "SELECT 1 FROM repo_registration WHERE repo_id = ?", (repo_id,)
                ).fetchone()
                is None
            ):
                raise NotFoundError(f"unknown repo {repo_id}")
            now = clock.now()
            card_id = ids.new_id()
            revision = CardRevision(
                card_id=card_id,
                revision_id=ids.new_id(),
                revision_no=1,
                author=author,
                source=source,
                question=question,
                conclusion=None,
                state=EditorialState.DRAFT,
                evidence=(),
                assumptions=(),
                source_observation_id=None,
                supersedes=None,
                task_id=task_id,
                created_at=now,
            )
            _validate(revision)
            conn.execute("INSERT INTO card VALUES (?, ?, ?)", (card_id, repo_id, now))
            self._insert_revision(conn, revision, repo_id)
            return revision

    def materialize_distilled(
        self, job_id: str, author: str, expected_body: bytes, expected_projection_sha256: str
    ) -> CardRevision:
        if self.ledger.contract_version < 5:
            raise InvalidRecordError("distilled materialization requires contract v5")
        if not author.strip() or len(author) > 160 or any(ord(c) < 32 for c in author):
            raise InvalidRecordError("materialization needs a bounded author identity")
        with self.ledger.write_transaction() as conn:
            row = conn.execute(
                "SELECT j.*,d.body,p.sha256 FROM hosted_job j "
                "JOIN distill_draft d USING(job_id) JOIN distill_draft_projection p USING(job_id) "
                "WHERE j.job_id=?",
                (job_id,),
            ).fetchone()
            if row is None or row[9] != "done":
                raise InvalidRecordError("no verifiable staged proposal for this job")
            if bytes(row[11]) != expected_body or row[12] != expected_projection_sha256:
                raise ConflictError("the checked proposal or projection changed")
            live = conn.execute(
                "SELECT 1 FROM consent_generation g JOIN distill_source_generation s "
                "ON s.session_id=? WHERE g.provider=? AND g.generation=? "
                "AND g.withdrawn_at IS NULL AND s.suppressed=0 AND s.generation=?",
                (row[3], row[1], row[2], row[5]),
            ).fetchone()
            if not live or row[8] <= clock.now():
                raise InvalidRecordError("the proposal authority expired or was revoked")
            prior = conn.execute(
                "SELECT revision_id FROM distill_card_origin WHERE job_id=?",
                (job_id,),
            ).fetchone()
            if prior:
                return self._revision(conn, prior[0])
            if len(expected_body) > 8192:
                raise InvalidRecordError("proposal exceeds the bounded response size")
            data = json.loads(expected_body)
            if (
                not isinstance(data, dict)
                or set(data)
                != {"question", "proposed_conclusion", "rejected_options", "evidence_refs"}
                or any(
                    not isinstance(data[k], str) or not data[k].strip()
                    for k in ("question", "proposed_conclusion")
                )
                or any(
                    not isinstance(data[k], list) or not all(isinstance(v, str) for v in data[k])
                    for k in ("rejected_options", "evidence_refs")
                )
                or not set(data["evidence_refs"]) <= {row[4]}
            ):
                raise InvalidRecordError("invalid staged proposal")
            task_id, repo_id = conn.execute(
                "SELECT s.task_id,t.repo_id FROM session s JOIN task t USING(task_id) WHERE s.session_id=?",
                (row[3],),
            ).fetchone()
            now = clock.now()
            revision = CardRevision(
                ids.new_id(),
                ids.new_id(),
                1,
                author,
                CardSource.DISTILLED,
                data["question"],
                data["proposed_conclusion"],
                EditorialState.DRAFT,
                (),
                (),
                None,
                None,
                task_id,
                now,
            )
            _validate(revision)
            conn.execute("INSERT INTO card VALUES (?,?,?)", (revision.card_id, repo_id, now))
            self._insert_revision(conn, revision, repo_id)
            conn.execute(
                "INSERT INTO card_quarantine VALUES (?,?,NULL,'distilled proposal: review required',?,NULL)",
                (ids.new_id(), revision.card_id, now),
            )
            conn.execute(
                "INSERT INTO distill_card_origin VALUES (?,?,?,?)",
                (job_id, revision.card_id, revision.revision_id, clock.now()),
            )
            return revision

    def distilled_deadline(self, card_id: str) -> str | None:
        with self.ledger.read_connection() as conn:
            self._require_visible(conn, card_id)
            if self.ledger.contract_version < 5:
                return None
            row = conn.execute(
                "SELECT j.expires_at FROM distill_card_origin o JOIN hosted_job j USING(job_id) WHERE o.card_id=?",
                (card_id,),
            ).fetchone()
        return None if row is None else str(row[0])

    def _origin_filter(self) -> tuple[str, tuple[str, ...]]:
        if self.ledger.contract_version < 5:
            return "1", ()
        return (
            "NOT EXISTS (SELECT 1 FROM distill_card_origin o JOIN hosted_job j USING(job_id) "
            "LEFT JOIN consent_generation g ON g.provider=j.provider AND g.generation=j.consent_generation "
            "LEFT JOIN distill_source_generation s ON s.session_id=j.source_session_id "
            "WHERE o.card_id=c.card_id AND (j.state!='done' OR j.expires_at<=? "
            "OR g.provider IS NULL OR g.withdrawn_at IS NOT NULL OR s.session_id IS NULL "
            "OR s.suppressed!=0 OR s.generation!=j.source_deletion_generation))",
            (clock.now(),),
        )

    def _visible(self, conn: sqlite3.Connection, card_id: str) -> bool:
        predicate, params = self._origin_filter()
        return (
            conn.execute(
                f"SELECT 1 FROM card c WHERE c.card_id=? AND {predicate}",
                (card_id, *params),
            ).fetchone()
            is not None
        )

    def _require_visible(self, conn: sqlite3.Connection, card_id: str) -> None:
        if not self._visible(conn, card_id):
            raise NotFoundError("card is unavailable or its source authority expired")

    def revise(self, card_id: str, expected_revision_no: int, **changes: Any) -> CardRevision:
        unknown = set(changes) - REVISABLE
        if unknown:
            raise InvalidRecordError(f"cannot revise {sorted(unknown)}")
        if not changes:
            raise InvalidRecordError("a revision must change something")
        with self.ledger.write_transaction() as conn:
            current = self._latest(conn, card_id)
            if current.revision_no != expected_revision_no:
                raise RevisionConflictError(current, dict(changes))
            values: dict[str, Any] = {
                "question": current.question,
                "conclusion": current.conclusion,
                "state": current.state,
                "evidence": current.evidence,
                "assumptions": current.assumptions,
                "source_observation_id": current.source_observation_id,
                "task_id": current.task_id,
                "author": current.author,
                "source": current.source,
                **changes,
            }
            revision = CardRevision(
                card_id=card_id,
                revision_id=ids.new_id(),
                revision_no=current.revision_no + 1,
                author=str(values["author"]),
                source=CardSource(values["source"]),
                question=str(values["question"]),
                conclusion=values["conclusion"],
                state=EditorialState(values["state"]),
                evidence=tuple(values["evidence"]),
                assumptions=tuple(values["assumptions"]),
                source_observation_id=values["source_observation_id"],
                supersedes=current.revision_id,
                task_id=values["task_id"],
                created_at=clock.now(),
            )
            if _material(revision) == _material(current):
                raise InvalidRecordError("the revision changes nothing")
            _validate(revision)
            repo_id = self._repo_of(conn, card_id)
            self._insert_revision(conn, revision, repo_id)
            return revision

    def approve(self, revision_id: str, approver: str) -> str:
        """Editorial approval of one exact revision. Never inherited by later revisions."""
        with self.ledger.write_transaction() as conn:
            revision = self._revision(conn, revision_id)
            if revision.state is not EditorialState.CONCLUDED:
                raise InvalidRecordError("only a concluded revision can be approved")
            approval_id = ids.new_id()
            conn.execute(
                "INSERT INTO card_approval VALUES (?, ?, ?, ?)",
                (approval_id, revision_id, approver, clock.now()),
            )
            return approval_id

    def record_applicability(
        self,
        revision_id: str,
        observation_id: str | None,
        result: Applicability,
        details: Sequence[dict[str, Any]],
    ) -> ApplicabilityRecord:
        record = ApplicabilityRecord(
            ids.new_id(), revision_id, observation_id, result, tuple(details), clock.now()
        )
        with self.ledger.write_transaction() as conn:
            self._revision(conn, revision_id)
            conn.execute(
                "INSERT INTO applicability_check VALUES (?, ?, ?, ?, ?, ?)",
                (
                    record.check_id,
                    revision_id,
                    observation_id,
                    result.value,
                    json.dumps(list(details), sort_keys=True),
                    record.checked_at,
                ),
            )
        return record

    def quarantine(self, card_id: str, reason: str, revision_id: str | None = None) -> str:
        with self.publication_lock(), self.ledger.write_transaction() as conn:
            self._repo_of(conn, card_id)
            quarantine_id = ids.new_id()
            conn.execute(
                "INSERT INTO card_quarantine VALUES (?, ?, ?, ?, ?, NULL)",
                (quarantine_id, card_id, revision_id, reason, clock.now()),
            )
            return quarantine_id

    def publication_lock(self) -> FileLock:
        """Order placing a quarantine against the start of a publication send."""
        return FileLock(
            self.ledger.root / "card-publication.lock", 5000, purpose="checking or publishing cards"
        )

    def lift_quarantine(self, quarantine_id: str) -> None:
        with self.ledger.write_transaction() as conn:
            updated = conn.execute(
                "UPDATE card_quarantine SET lifted_at = ? "
                "WHERE quarantine_id = ? AND lifted_at IS NULL",
                (clock.now(), quarantine_id),
            ).rowcount
            if updated != 1:
                raise NotFoundError(f"no active quarantine {quarantine_id}")

    # ------------------------------------------------------------------- reads

    def revision(self, revision_id: str) -> CardRevision:
        with self.ledger.read_connection() as conn:
            return self._revision(conn, revision_id)

    def latest(self, card_id: str) -> CardRevision:
        with self.ledger.read_connection() as conn:
            return self._latest(conn, card_id)

    def revisions(self, card_id: str) -> list[CardRevision]:
        with self.ledger.read_connection() as conn:
            self._require_visible(conn, card_id)
            rows = conn.execute(
                f"SELECT {_REV_COLS} FROM card_revision WHERE card_id = ? ORDER BY revision_no",
                (card_id,),
            ).fetchall()
            if not rows:
                raise NotFoundError(f"unknown card {card_id}")
            return [self._hydrate(conn, row) for row in rows]

    def repo_of(self, card_id: str) -> str:
        with self.ledger.read_connection() as conn:
            return self._repo_of(conn, card_id)

    def cards(self, repo_id: str) -> list[str]:
        with self.ledger.read_connection() as conn:
            predicate, params = self._origin_filter()
            rows = conn.execute(
                f"SELECT c.card_id FROM card c WHERE c.repo_id = ? AND {predicate} ORDER BY c.created_at, c.card_id",
                (repo_id, *params),
            ).fetchall()
        return [str(r[0]) for r in rows]

    def latest_revisions(self, repo_id: str) -> list[CardRevision]:
        with self.ledger.read_connection() as conn:
            predicate, params = self._origin_filter()
            rows = conn.execute(
                f"SELECT {', '.join('r.' + c.strip() for c in _REV_COLS.split(','))} "
                "FROM card_revision r JOIN card c ON c.card_id = r.card_id "
                f"WHERE c.repo_id = ? AND {predicate} AND r.revision_no = "
                "(SELECT MAX(revision_no) FROM card_revision WHERE card_id = r.card_id) "
                "ORDER BY c.created_at, c.card_id",
                (repo_id, *params),
            ).fetchall()
            return [self._hydrate(conn, row) for row in rows]

    def approvals(self, revision_id: str) -> list[str]:
        with self.ledger.read_connection() as conn:
            self._revision(conn, revision_id)
            rows = conn.execute(
                "SELECT approver FROM card_approval WHERE revision_id = ? ORDER BY approved_at",
                (revision_id,),
            ).fetchall()
        return [str(r[0]) for r in rows]

    def applicability(self, revision_id: str) -> ApplicabilityRecord | None:
        """The latest check of this exact revision, or ``None`` if never checked."""
        with self.ledger.read_connection() as conn:
            self._revision(conn, revision_id)
            row = conn.execute(
                "SELECT check_id, revision_id, observation_id, result, details_json, checked_at "
                "FROM applicability_check WHERE revision_id = ? "
                "ORDER BY checked_at DESC, rowid DESC LIMIT 1",
                (revision_id,),
            ).fetchone()
        if row is None:
            return None
        return ApplicabilityRecord(
            row[0], row[1], row[2], Applicability(row[3]), tuple(json.loads(row[4])), row[5]
        )

    def active_quarantines(self, card_id: str) -> list[Quarantine]:
        with self.ledger.read_connection() as conn:
            self._require_visible(conn, card_id)
            rows = conn.execute(
                "SELECT quarantine_id, card_id, revision_id, reason, placed_at, lifted_at "
                "FROM card_quarantine WHERE card_id = ? AND lifted_at IS NULL ORDER BY placed_at",
                (card_id,),
            ).fetchall()
        return [Quarantine(*r) for r in rows]

    def is_quarantined(self, revision: CardRevision) -> bool:
        with self.ledger.read_connection() as conn:
            if not self._visible(conn, revision.card_id):
                return True
        return any(
            q.revision_id in (None, revision.revision_id)
            for q in self.active_quarantines(revision.card_id)
        )

    def text_matches(
        self, repo_id: str, terms: Iterable[str], limit: int, *, offset: int = 0
    ) -> list[tuple[str, float]]:
        """(revision_id, bm25) for latest revisions matching any term; lower is better."""
        query = " OR ".join(f'"{t.replace(chr(34), "")}"' for t in terms if t.strip())
        if not query:
            return []
        with self.ledger.read_connection() as conn:
            predicate, params = self._origin_filter()
            rows = conn.execute(
                "SELECT t.revision_id, bm25(card_text) FROM card_text t "
                "JOIN card_revision r ON r.revision_id = t.revision_id "
                "JOIN card c ON c.card_id = r.card_id "
                f"WHERE card_text MATCH ? AND c.repo_id = ? AND {predicate} AND r.revision_no = "
                "(SELECT MAX(revision_no) FROM card_revision WHERE card_id = r.card_id) "
                "ORDER BY bm25(card_text), c.card_id LIMIT ? OFFSET ?",
                (query, repo_id, *params, limit, offset),
            ).fetchall()
        return [(str(r[0]), float(r[1])) for r in rows]

    def anchor_paths(self, repo_id: str) -> dict[str, set[str]]:
        """path -> card_ids whose latest revision anchors it (for overlap and frequency)."""
        with self.ledger.read_connection() as conn:
            predicate, params = self._origin_filter()
            rows = conn.execute(
                "SELECT a.path, r.card_id FROM anchor a "
                "JOIN card_revision r ON r.revision_id = a.revision_id "
                "JOIN card c ON c.card_id=r.card_id "
                f"WHERE a.repo_id = ? AND {predicate} AND r.revision_no = "
                "(SELECT MAX(revision_no) FROM card_revision WHERE card_id = r.card_id)",
                (repo_id, *params),
            ).fetchall()
        out: dict[str, set[str]] = {}
        for path, card_id in rows:
            out.setdefault(str(path), set()).add(str(card_id))
        return out

    def candidates(
        self, repo_id: str, anchor_paths: Sequence[str], terms: Sequence[str], limit: int
    ) -> list[str]:
        """Card IDs matching by anchor overlap or text (unranked; see ``cards.retrieve``)."""
        found: dict[str, None] = {}
        index = self.anchor_paths(repo_id)
        for path in anchor_paths:
            for card_id in sorted(index.get(path, ())):
                found[card_id] = None
        for revision_id, _score in self.text_matches(repo_id, terms, limit * 4):
            found[self.revision(revision_id).card_id] = None
        return list(found)[:limit]

    # ----------------------------------------------------------------- helpers

    def _repo_of(self, conn: sqlite3.Connection, card_id: str) -> str:
        self._require_visible(conn, card_id)
        row = conn.execute("SELECT repo_id FROM card WHERE card_id = ?", (card_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"unknown card {card_id}")
        return str(row[0])

    def _latest(self, conn: sqlite3.Connection, card_id: str) -> CardRevision:
        self._require_visible(conn, card_id)
        row = conn.execute(
            f"SELECT {_REV_COLS} FROM card_revision WHERE card_id = ? "
            "ORDER BY revision_no DESC LIMIT 1",
            (card_id,),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"unknown card {card_id}")
        return self._hydrate(conn, row)

    def _revision(self, conn: sqlite3.Connection, revision_id: str) -> CardRevision:
        row = conn.execute(
            f"SELECT {_REV_COLS} FROM card_revision WHERE revision_id = ?", (revision_id,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"unknown revision {revision_id}")
        self._require_visible(conn, str(row[1]))
        return self._hydrate(conn, row)

    def _hydrate(self, conn: sqlite3.Connection, row: tuple[Any, ...]) -> CardRevision:
        revision_id = str(row[0])
        anchors: dict[int, list[Anchor]] = {}
        for a in conn.execute(
            "SELECT assumption_no, repo_id, path, symbol, parser_version, digest, role, "
            "verification, observation_id, expires_at FROM anchor WHERE revision_id = ? "
            "ORDER BY assumption_no, anchor_no",
            (revision_id,),
        ):
            anchors.setdefault(int(a[0]), []).append(
                Anchor(a[1], a[2], a[3], a[4], a[5], AssumptionRole(a[6]), a[7], a[8], a[9])
            )
        own: list[Assumption] = []
        by_evidence: dict[str, list[Assumption]] = {}
        for a in conn.execute(
            "SELECT assumption_no, evidence_id, text, role, verification, expires_at "
            "FROM assumption WHERE revision_id = ? ORDER BY assumption_no",
            (revision_id,),
        ):
            assumption = Assumption(
                a[2], AssumptionRole(a[3]), tuple(anchors.get(int(a[0]), ())), a[4], a[5]
            )
            if a[1] is None:
                own.append(assumption)
            else:
                by_evidence.setdefault(str(a[1]), []).append(assumption)
        evidence = tuple(
            Evidence(
                e[0],
                e[1],
                e[2],
                e[3],
                Outcome(e[4]),
                e[5],
                e[6],
                tuple(by_evidence.get(str(e[0]), ())),
                e[7],
            )
            for e in conn.execute(
                "SELECT evidence_id, claim, source_revision, procedure, result, issuer, "
                "environment, expires_at FROM evidence WHERE revision_id = ? ORDER BY position",
                (revision_id,),
            )
        )
        return CardRevision(
            card_id=str(row[1]),
            revision_id=revision_id,
            revision_no=int(row[2]),
            author=str(row[3]),
            source=CardSource(row[4]),
            question=str(row[5]),
            conclusion=row[6],
            state=EditorialState(row[7]),
            evidence=evidence,
            assumptions=tuple(own),
            source_observation_id=row[8],
            supersedes=row[9],
            task_id=row[10],
            created_at=str(row[11]),
        )

    def _insert_revision(self, conn: sqlite3.Connection, r: CardRevision, repo_id: str) -> None:
        conn.execute(
            f"INSERT INTO card_revision ({_REV_COLS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                r.revision_id,
                r.card_id,
                r.revision_no,
                r.author,
                r.source.value,
                r.question,
                r.conclusion,
                r.state.value,
                r.source_observation_id,
                r.supersedes,
                r.task_id,
                r.created_at,
            ),
        )
        for position, ev in enumerate(r.evidence, start=1):
            conn.execute(
                "INSERT INTO evidence VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    r.revision_id,
                    ev.evidence_id,
                    position,
                    ev.claim,
                    ev.source_revision,
                    ev.procedure,
                    ev.result.value,
                    ev.issuer,
                    ev.environment,
                    ev.expires_at,
                ),
            )
        for number, (evidence_id, assumption) in enumerate(_all_assumptions(r), start=1):
            conn.execute(
                "INSERT INTO assumption VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    r.revision_id,
                    number,
                    evidence_id,
                    assumption.text,
                    assumption.role.value,
                    assumption.verification,
                    assumption.expires_at,
                ),
            )
            for anchor_no, a in enumerate(assumption.anchors, start=1):
                if a.repo_id != repo_id:
                    raise InvalidRecordError("an anchor must belong to the card's repository")
                conn.execute(
                    "INSERT INTO anchor VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        r.revision_id,
                        number,
                        anchor_no,
                        a.repo_id,
                        a.path,
                        a.symbol,
                        a.parser_version,
                        a.digest,
                        a.role.value,
                        a.verification,
                        a.observation_id,
                        a.expires_at,
                    ),
                )
        conn.execute(
            "INSERT INTO card_text (revision_id, question, conclusion, claims) VALUES (?, ?, ?, ?)",
            (r.revision_id, r.question, r.conclusion or "", "\n".join(e.claim for e in r.evidence)),
        )


def _material(r: CardRevision) -> tuple[Any, ...]:
    return (
        r.question,
        r.conclusion,
        r.state,
        r.evidence,
        r.assumptions,
        r.source_observation_id,
        r.task_id,
        r.author,
        r.source,
    )
