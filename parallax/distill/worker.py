"""One worker lease; consent/source fences surround initiation and output storage."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from typing import Any

from parallax.contracts import clock, ids
from parallax.contracts.policy import CapturePolicy
from parallax.contracts.store import StoreError
from parallax.distill.minimise import check_text, response
from parallax.distill.store import QUEUE_BYTES, JobStore
from parallax.distill.transport import Transport, TransportError
from parallax.store.lock import FileLock


class Worker:
    def __init__(
        self, store: JobStore, transport: Transport, policy: Callable[[str], CapturePolicy]
    ) -> None:
        self.store, self.transport, self.policy = store, transport, policy

    def run_once(self) -> str:
        # A crashed worker releases this OS lock. Only its successor may recover
        # ambiguous dispatching jobs; another live worker cannot steal a request.
        with FileLock(self.store.ledger.root / "distill-worker.lock", 100):
            return self._run()

    def _run(self) -> str:
        store = self.store
        with store.boundary(), store.ledger.write_transaction() as c:
            store._purge(c, clock.now())
            c.execute(
                "UPDATE dispatch_attempt SET outcome='ambiguous',finished_at=? WHERE outcome='initiated'",
                (clock.now(),),
            )
            c.execute(
                "UPDATE hosted_job SET state=CASE WHEN attempts<2 THEN 'retry' ELSE 'failed' END WHERE state='dispatching'"
            )
            c.execute("UPDATE hosted_job SET payload=X'' WHERE state='failed'")
            job = c.execute(
                "SELECT * FROM hosted_job WHERE provider=? AND state IN ('queued','retry') ORDER BY created_at,job_id LIMIT 1",
                (self.transport.provider,),
            ).fetchone()
            if job is None:
                return "idle"
        store.require_capacity()
        try:
            current_policy = self.policy(str(job[3]))
            check_text(bytes(job[6]).decode(), current_policy)
            if not store.projection_matches(job, current_policy):
                raise ValueError("source projection changed under current exclusions")
            outgoing = self.transport.prepare(bytes(job[6]))
            if len(outgoing) > 8192:
                raise ValueError("oversized request")
        except (ValueError, TransportError):
            with store.boundary(), store.ledger.write_transaction() as c:
                c.execute(
                    "UPDATE hosted_job SET state='failed',payload=X'' WHERE job_id=? AND state IN ('queued','retry')",
                    (job[0],),
                )
            return "rejected_before_start"
        attempt = ids.new_id()
        with store.boundary():
            with store.ledger.write_transaction() as c:
                job = c.execute("SELECT * FROM hosted_job WHERE job_id=?", (job[0],)).fetchone()
                if job[9] not in {"queued", "retry"} or not store.valid(c, job):
                    c.execute(
                        "UPDATE hosted_job SET state='discarded',payload=X'' WHERE job_id=?",
                        (job[0],),
                    )
                    return "suppressed_before_start"
                c.execute(
                    "UPDATE hosted_job SET state='dispatching',attempts=attempts+1 WHERE job_id=?",
                    (job[0],),
                )
                c.execute(
                    "INSERT INTO dispatch_attempt VALUES (?,?,?,NULL,?,?,0,?)",
                    (
                        attempt,
                        job[0],
                        clock.now(),
                        "initiated",
                        len(outgoing),
                        1 if job[10] > 0 else 0,
                    ),
                )

            def authorize() -> bool:
                # Transport invokes immediately before first request bytes, after
                # connecting. No SQL transaction is left open across the send.
                try:
                    current_policy = self.policy(str(job[3]))
                    check_text(bytes(job[6]).decode(), current_policy)
                    if not store.projection_matches(job, current_policy):
                        return False
                    with store.ledger.read_connection() as conn:
                        current = conn.execute(
                            "SELECT * FROM hosted_job WHERE job_id=?", (job[0],)
                        ).fetchone()
                        return bool(
                            current and current[9] == "dispatching" and store.valid(conn, current)
                        )
                except (ValueError, OSError, StoreError):
                    return False

            try:
                pending = self.transport.begin(outgoing, authorize)
            except TransportError as exc:
                self._failure(job[0], attempt, exc.ambiguous, exc.response_bytes)
                if exc.ambiguous:
                    return "ambiguous"
                return "failed_after_start" if exc.initiated else "failed_before_start"
        # Model response/body wait holds neither a transaction nor the boundary lock.
        raw = b""
        received_bytes = 0
        try:
            raw = pending.finish()
            received_bytes = pending.response_bytes
            clean = response(raw, {job[4]}, self.policy(str(job[3])))
        except TransportError as exc:
            with store.boundary():
                self._failure(job[0], attempt, exc.ambiguous, exc.response_bytes)
            if exc.ambiguous:
                return "ambiguous"
            return "failed_after_start" if exc.initiated else "failed_before_start"
        except (ValueError, TypeError, UnicodeError, RecursionError):
            with store.boundary():
                self._failure(job[0], attempt, False, received_bytes)
            return "invalid_response"
        with store.boundary():
            try:
                final_policy = self.policy(str(job[3]))
                clean = response(raw, {job[4]}, final_policy)
                unchanged = store.projection_matches(job, final_policy)
            except (ValueError, OSError):
                unchanged = False
            return self._store_output(job, attempt, received_bytes, clean, unchanged)

    def _store_output(
        self, job: tuple[Any, ...], attempt: str, received_bytes: int, clean: bytes, unchanged: bool
    ) -> str:
        store = self.store
        with store.ledger.write_transaction() as c:
            current = c.execute("SELECT * FROM hosted_job WHERE job_id=?", (job[0],)).fetchone()
            valid = unchanged and store.valid(c, current) and current[9] == "dispatching"
            total = c.execute("SELECT COALESCE(SUM(length(body)),0) FROM distill_draft").fetchone()[
                0
            ]
            if valid and total + len(clean) <= QUEUE_BYTES:
                c.execute("INSERT INTO distill_draft VALUES (?,?,?)", (job[0], clean, clock.now()))
                if store.ledger.contract_version >= 5:
                    c.execute(
                        "INSERT INTO distill_draft_projection VALUES (?,?)",
                        (job[0], hashlib.sha256(bytes(job[6])).hexdigest()),
                    )
                state, outcome = "done", "accepted"
            else:
                state, outcome = "discarded", "suppressed"
            c.execute("UPDATE hosted_job SET state=?,payload=X'' WHERE job_id=?", (state, job[0]))
            c.execute(
                "UPDATE dispatch_attempt SET outcome=?,finished_at=?,response_bytes=? WHERE attempt_id=?",
                (outcome, clock.now(), received_bytes, attempt),
            )
        return "draft_staged" if state == "done" else "suppressed_after_start"

    def _failure(self, job_id: str, attempt: str, ambiguous: bool, response_bytes: int = 0) -> None:
        with self.store.ledger.write_transaction() as c:
            job = c.execute("SELECT * FROM hosted_job WHERE job_id=?", (job_id,)).fetchone()
            retry = (
                ambiguous and job[10] < 2 and job[9] == "dispatching" and self.store.valid(c, job)
            )
            c.execute(
                "UPDATE hosted_job SET state=?,payload=CASE WHEN ? THEN payload ELSE X'' END WHERE job_id=? AND state='dispatching'",
                ("retry" if retry else "failed", retry, job_id),
            )
            # Withdrawal/suppression may already have discarded the job during
            # the body wait. Preserve that state but finish this attempt's receipt.
            c.execute(
                "UPDATE dispatch_attempt SET outcome=?,finished_at=?,response_bytes=? WHERE attempt_id=?",
                ("ambiguous" if ambiguous else "failed", clock.now(), response_bytes, attempt),
            )
