"""Consent, source fences, admission/cursor and bounded queue in one ledger DB."""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any

from parallax.contracts import clock, ids
from parallax.contracts.cards import CardRevision
from parallax.contracts.policy import CapturePolicy
from parallax.distill.minimise import CLASSES, minimise
from parallax.ops.doctor import MIN_FREE_BYTES
from parallax.store.errors import StoreFullError
from parallax.store.limits import DB_SOFT_CAP_BYTES
from parallax.store.lock import FileLock
from parallax.store.sqlite import SqliteLedgerStore

QUEUE_BYTES = 1024 * 1024


class JobStore:
    def __init__(self, ledger: SqliteLedgerStore) -> None:
        if ledger.contract_version < 4:
            raise ValueError("distillation requires the reviewed contract v4 migration")
        self.ledger = ledger

    @contextmanager
    def boundary(self) -> Iterator[None]:
        # All consent/deletion mutations and transport initiation take this same
        # inter-process lock. Network response waits never hold it or a DB tx.
        with FileLock(self.ledger.root / "distill-dispatch.lock", 5000):
            yield

    def grant(self, provider: str, classes: frozenset[str]) -> int:
        if not provider or len(provider) > 200 or any(ord(c) < 32 for c in provider):
            raise ValueError("invalid provider identity")
        if not classes or not classes <= CLASSES:
            raise ValueError("unsupported payload classes")
        with self.boundary(), self.ledger.write_transaction() as c:
            c.execute(
                "UPDATE consent_generation SET withdrawn_at=? WHERE provider=? AND withdrawn_at IS NULL",
                (clock.now(), provider),
            )
            self._discard_provider(c, provider)
            gen = c.execute(
                "SELECT COALESCE(MAX(generation),0)+1 FROM consent_generation WHERE provider=?",
                (provider,),
            ).fetchone()[0]
            c.execute(
                "INSERT INTO consent_generation VALUES (?,?,?,NULL,?)",
                (provider, gen, clock.now(), json.dumps(sorted(classes))),
            )
            return int(gen)

    @staticmethod
    def _discard_provider(c: sqlite3.Connection, provider: str) -> None:
        c.execute(
            "DELETE FROM distill_draft WHERE job_id IN (SELECT job_id FROM hosted_job WHERE provider=?)",
            (provider,),
        )
        c.execute(
            "UPDATE hosted_job SET payload=X'', state='discarded' WHERE provider=?", (provider,)
        )

    def withdraw(self, provider: str) -> None:
        with self.boundary(), self.ledger.write_transaction() as c:
            c.execute(
                "UPDATE consent_generation SET withdrawn_at=? WHERE provider=? AND withdrawn_at IS NULL",
                (clock.now(), provider),
            )
            self._discard_provider(c, provider)

    def suppress_source(self, session_id: str) -> int:
        self.ledger.session(session_id)
        with self.boundary(), self.ledger.write_transaction() as c:
            c.execute(
                "INSERT INTO distill_source_generation VALUES (?,1,1) ON CONFLICT(session_id) DO UPDATE SET generation=generation+1,suppressed=1",
                (session_id,),
            )
            c.execute(
                "DELETE FROM distill_draft WHERE job_id IN (SELECT job_id FROM hosted_job WHERE source_session_id=?)",
                (session_id,),
            )
            c.execute(
                "UPDATE hosted_job SET payload=X'',state='discarded' WHERE source_session_id=?",
                (session_id,),
            )
            return int(
                c.execute(
                    "SELECT generation FROM distill_source_generation WHERE session_id=?",
                    (session_id,),
                ).fetchone()[0]
            )

    def consent(self, provider: str) -> dict[str, Any] | None:
        with self.ledger.read_connection() as c:
            row = c.execute(
                "SELECT generation,withdrawn_at,payload_classes FROM consent_generation WHERE provider=? ORDER BY generation DESC LIMIT 1",
                (provider,),
            ).fetchone()
        return (
            None
            if row is None
            else {
                "generation": row[0],
                "active": row[1] is None,
                "payload_classes": json.loads(row[2]),
            }
        )

    def projection_matches(self, job: tuple[Any, ...], policy: CapturePolicy) -> bool:
        # A path already removed from the queued projection cannot be checked
        # against later exclusion changes. Re-derive from the immutable checkpoint
        # and reject changed projections, never reopen transcript material.
        with self.ledger.read_connection() as c:
            row = c.execute(
                "SELECT payload_classes FROM consent_generation WHERE provider=? AND generation=?",
                (job[1], job[2]),
            ).fetchone()
        checkpoint = next(
            (cp for cp in self.ledger.checkpoints(job[3]) if cp.checkpoint_id == job[4]), None
        )
        if not row or checkpoint is None:
            return False
        try:
            return minimise(checkpoint, frozenset(json.loads(row[0])), policy) == bytes(job[6])
        except (ValueError, TypeError, UnicodeError):
            return False

    def require_capacity(self) -> None:
        wal = self.ledger.path.with_name(self.ledger.path.name + "-wal")
        size = self.ledger.path.stat().st_size + (wal.stat().st_size if wal.exists() else 0)
        if shutil.disk_usage(self.ledger.root).free < MIN_FREE_BYTES or size >= DB_SOFT_CAP_BYTES:
            raise StoreFullError(
                "optional distillation paused for storage capacity; no source cursor advanced"
            )

    def admit(
        self, provider: str, session_id: str, checkpoint_id: str, policy: CapturePolicy
    ) -> str:
        self.require_capacity()
        cp = next(
            (cp for cp in self.ledger.checkpoints(session_id) if cp.checkpoint_id == checkpoint_id),
            None,
        )
        if cp is None:
            raise ValueError("checkpoint does not belong to source session")
        captured = clock.parse_time(cp.committed_at)
        events = self.ledger.events(session_id)

        def position(ref: str | None, default: int) -> int:
            if ref and ref.startswith("L") and ref[1:].split(":", 1)[0].isdigit():
                return int(ref[1:].split(":", 1)[0]) - 1
            return next(
                (i for i, e in enumerate(events) if e.source_event_id == ref and ref is not None),
                default,
            )

        first = position(cp.source_first, len(events))
        last = position(cp.source_last, -1)
        known_capture = not cp.actions or 0 <= first <= last < len(events)
        for event in events[first : last + 1] if known_capture else ():
            captured = min(captured, clock.parse_time(event.observed_at))
        captured_at = clock.format_time(captured)
        with self.boundary(), self.ledger.write_transaction() as c:
            now = clock.now()
            self._purge(c, now)
            cursor = c.execute(
                "SELECT checkpoint_seq FROM distill_cursor WHERE provider=? AND session_id=?",
                (provider, session_id),
            ).fetchone()
            if cursor and cursor[0] >= cp.seq:
                return "already_processed"
            if cp.seq != (cursor[0] if cursor else 0) + 1:
                raise ValueError(
                    "enqueue checkpoints in source order; refusing to skip the durable cursor"
                )
            c.execute(
                "INSERT OR IGNORE INTO distill_source_generation VALUES (?,0,0)", (session_id,)
            )
            generation, suppressed = c.execute(
                "SELECT generation,suppressed FROM distill_source_generation WHERE session_id=?",
                (session_id,),
            ).fetchone()
            consent = c.execute(
                "SELECT generation,payload_classes FROM consent_generation WHERE provider=? AND withdrawn_at IS NULL ORDER BY generation DESC LIMIT 1",
                (provider,),
            ).fetchone()
            reason = "no_consent"
            raw = b""
            if suppressed:
                reason = "source_suppressed"
            elif not known_capture:
                reason = "capture_time_unavailable"
            elif consent:
                try:
                    raw = minimise(cp, frozenset(json.loads(consent[1])), policy)
                    expires = clock.format_time(captured + timedelta(hours=24))
                    if expires <= now:
                        reason = "expired_at_admission"
                    elif (
                        c.execute(
                            "SELECT COALESCE(SUM(length(payload)),0) FROM hosted_job"
                        ).fetchone()[0]
                        + len(raw)
                        > QUEUE_BYTES
                    ):
                        reason = "queue_full"
                    else:
                        c.execute(
                            "INSERT INTO hosted_job VALUES (?,?,?,?,?,?,?,?,?,?,0)",
                            (
                                ids.new_id(),
                                provider,
                                consent[0],
                                session_id,
                                cp.checkpoint_id,
                                generation,
                                raw,
                                captured_at,
                                expires,
                                "queued",
                            ),
                        )
                        reason = "queued"
                except (ValueError, TypeError, UnicodeError, RecursionError):
                    reason = "minimisation_failed"
            if reason != "queued":
                c.execute(
                    "INSERT INTO job_loss_marker VALUES (?,?,?,?,?,?)",
                    (ids.new_id(), provider, session_id, cp.seq, reason, now),
                )
            c.execute(
                "INSERT INTO distill_cursor VALUES (?,?,?) ON CONFLICT(provider,session_id) DO UPDATE SET checkpoint_seq=excluded.checkpoint_seq",
                (provider, session_id, cp.seq),
            )
            return reason

    @staticmethod
    def _purge(c: sqlite3.Connection, now: str) -> None:
        c.execute(
            "DELETE FROM distill_draft WHERE job_id IN (SELECT job_id FROM hosted_job WHERE expires_at<=?)",
            (now,),
        )
        c.execute(
            "UPDATE hosted_job SET payload=X'', state='discarded' WHERE expires_at<=? AND state!='discarded'",
            (now,),
        )

    @staticmethod
    def valid(c: sqlite3.Connection, job: sqlite3.Row | tuple[Any, ...]) -> bool:
        # job is SELECT * in schema column order.
        consent = c.execute(
            "SELECT 1 FROM consent_generation WHERE provider=? AND generation=? AND withdrawn_at IS NULL",
            (job[1], job[2]),
        ).fetchone()
        source = c.execute(
            "SELECT generation,suppressed FROM distill_source_generation WHERE session_id=?",
            (job[3],),
        ).fetchone()
        return bool(
            consent and source and source[0] == job[5] and not source[1] and job[8] > clock.now()
        )

    def drafts(self) -> list[dict[str, Any]]:
        with self.boundary(), self.ledger.write_transaction() as c:
            self._purge(c, clock.now())
            rows = c.execute(
                "SELECT j.*,d.body FROM hosted_job j JOIN distill_draft d USING(job_id)"
            ).fetchall()
            return [
                {
                    "job_id": r[0],
                    "state": "quarantined_draft",
                    "source_expires_at": r[8],
                    "proposal": json.loads(r[-1]),
                }
                for r in rows
                if self.valid(c, r)
            ]

    def materialize(self, job_id: str, author: str, policy: CapturePolicy) -> CardRevision:
        """Explicit promotion to a quarantined CardStore draft; never auto-reuse."""
        from parallax.cards.store import SqliteCardStore
        from parallax.distill.minimise import response

        self.require_capacity()
        if self.ledger.contract_version < 5:
            raise ValueError("materialization requires the reviewed contract v5")
        with self.boundary():
            with self.ledger.read_connection() as c:
                row = c.execute(
                    "SELECT j.source_session_id,j.checkpoint_id,g.payload_classes,d.body,p.sha256 "
                    "FROM hosted_job j JOIN consent_generation g ON g.provider=j.provider "
                    "AND g.generation=j.consent_generation JOIN distill_draft d USING(job_id) "
                    "JOIN distill_draft_projection p USING(job_id) WHERE j.job_id=?",
                    (job_id,),
                ).fetchone()
            if row is None:
                raise ValueError("no verifiable staged proposal for this job")
            checkpoint = next(
                (cp for cp in self.ledger.checkpoints(row[0]) if cp.checkpoint_id == row[1]), None
            )
            if checkpoint is None:
                raise ValueError("the source checkpoint is unavailable")
            digest = hashlib.sha256(
                minimise(checkpoint, frozenset(json.loads(row[2])), policy)
            ).hexdigest()
            if digest != row[4]:
                raise ValueError("source exclusion policy changed the admitted projection")
            body = bytes(row[3])
            if response(body, {row[1]}, policy) != body:
                raise ValueError("the checked staged proposal is not canonical")
            return SqliteCardStore(self.ledger).materialize_distilled(job_id, author, body, digest)

    def status(self) -> dict[str, Any]:
        with self.ledger.read_connection() as c:
            return {
                "schema_version": 1,
                "queued_bytes": c.execute(
                    "SELECT COALESCE(SUM(length(payload)),0) FROM hosted_job"
                ).fetchone()[0],
                "states": dict(c.execute("SELECT state,COUNT(*) FROM hosted_job GROUP BY state")),
                "loss_markers": c.execute("SELECT COUNT(*) FROM job_loss_marker").fetchone()[0],
                "attempts": c.execute("SELECT COUNT(*) FROM dispatch_attempt").fetchone()[0],
                "possible_duplicate_attempts": c.execute(
                    "SELECT COUNT(*) FROM dispatch_attempt WHERE duplicate_cost_possible=1"
                ).fetchone()[0],
                "model_cost": "unmeasured; local compute and review effort still count",
            }
