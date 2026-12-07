"""Per-attempt automatic budget and the delivery log (P4 · S07; v5 §6, D4).

* At most ``MAX_ENTRIES`` short automatic entries and ``MAX_TOKENS`` cumulative
  automatic card tokens per **attempt**. Entries, automatic expansions, retries and
  evidence text all count. Handoff and code budgets are separate.
* Limits are frozen in ``attempt_budget`` the first time an attempt spends. Spending
  is always summed from the immutable ``card_delivery`` log, so it survives restarts
  and normal resume, a new revision cannot reset it, and only an explicit new
  attempt (recorded by the ledger) starts a fresh budget.
* No automatic entry repeats for one revision and destination (a unique index).
* Correction and withdrawal notices use a separate reserved control budget.
* Tokens use the destination tokenizer when one is given, otherwise a conservative
  upper bound (``tokenizer="bound"``).
"""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from parallax.contracts import clock, ids
from parallax.contracts.store import ConflictError, InvalidRecordError
from parallax.store.sqlite import SqliteLedgerStore

MAX_ENTRIES = 3
MAX_TOKENS = 1000
CONTROL_TOKENS = 200

Mode = Literal["automatic", "deliberate", "control"]
Kind = Literal["entry", "expansion", "retry", "evidence", "notice"]
Tokenizer = Callable[[str], int]


class BudgetExceeded(Exception):
    """The delivery would exceed the attempt's budget; nothing was recorded."""


class DeliveryUnavailable(InvalidRecordError):
    """The selected revision lost source authority before receipt acceptance."""


class AlreadyDelivered(Exception):
    """This revision was already delivered automatically to this destination."""


@dataclass(frozen=True, slots=True)
class Spending:
    max_entries: int
    max_tokens: int
    control_tokens: int
    entries: int
    tokens: int
    control_used: int

    @property
    def entries_left(self) -> int:
        return max(self.max_entries - self.entries, 0)

    @property
    def tokens_left(self) -> int:
        return max(self.max_tokens - self.tokens, 0)

    @property
    def control_left(self) -> int:
        return max(self.control_tokens - self.control_used, 0)


def estimate_tokens(text: str, tokenizer: Tokenizer | None = None) -> tuple[int, str]:
    """(tokens, tokenizer name). Without the destination tokenizer, a conservative
    bound: one token per 3 UTF-8 bytes, rounded up, plus framing overhead."""
    if tokenizer is not None:
        return tokenizer(text), "destination"
    return math.ceil(len(text.encode("utf-8")) / 3) + 4, "bound"


def _limits(conn: sqlite3.Connection, attempt_id: str) -> tuple[int, int, int]:
    row = conn.execute(
        "SELECT max_entries, max_tokens, control_tokens FROM attempt_budget WHERE attempt_id = ?",
        (attempt_id,),
    ).fetchone()
    if row is None:
        return MAX_ENTRIES, MAX_TOKENS, CONTROL_TOKENS
    return int(row[0]), int(row[1]), int(row[2])


def _spending(conn: sqlite3.Connection, attempt_id: str) -> Spending:
    max_entries, max_tokens, control = _limits(conn, attempt_id)
    row = conn.execute(
        "SELECT "
        "COALESCE(SUM(CASE WHEN mode = 'automatic' AND kind = 'entry' THEN 1 END), 0), "
        "COALESCE(SUM(CASE WHEN mode = 'automatic' THEN tokens END), 0), "
        "COALESCE(SUM(CASE WHEN mode = 'control' THEN tokens END), 0) "
        "FROM card_delivery WHERE attempt_id = ?",
        (attempt_id,),
    ).fetchone()
    return Spending(max_entries, max_tokens, control, int(row[0]), int(row[1]), int(row[2]))


def spending(ledger: SqliteLedgerStore, attempt_id: str) -> Spending:
    with ledger.read_connection() as conn:
        return _spending(conn, attempt_id)


def delivered(ledger: SqliteLedgerStore, attempt_id: str, destination: str) -> set[str]:
    """Revision IDs already delivered automatically to ``destination`` in this attempt."""
    with ledger.read_connection() as conn:
        rows = conn.execute(
            "SELECT revision_id FROM card_delivery WHERE attempt_id = ? AND destination = ? "
            "AND mode = 'automatic' AND kind = 'entry'",
            (attempt_id, destination),
        ).fetchall()
    return {str(r[0]) for r in rows}


def historical_reference(
    ledger: SqliteLedgerStore, attempt_id: str, revision_id: str, destination: str
) -> tuple[str, int] | None:
    if ledger.contract_version < 5:
        return None
    with ledger.read_connection() as conn:
        row = conn.execute(
            "SELECT ref.card_id,ref.revision_no FROM card_delivery d "
            "JOIN card_delivery_reference ref USING(delivery_id) "
            "WHERE d.attempt_id=? AND d.revision_id=? AND d.destination=? "
            "AND d.mode='automatic' AND d.kind='entry' LIMIT 1",
            (attempt_id, revision_id, destination),
        ).fetchone()
    return None if row is None else (str(row[0]), int(row[1]))


def noticed(ledger: SqliteLedgerStore, attempt_id: str, destination: str) -> set[str]:
    with ledger.read_connection() as conn:
        rows = conn.execute(
            "SELECT revision_id FROM card_delivery WHERE attempt_id = ? AND destination = ? "
            "AND mode = 'control'",
            (attempt_id, destination),
        ).fetchall()
    return {str(r[0]) for r in rows}


def record(
    ledger: SqliteLedgerStore,
    attempt_id: str,
    revision_id: str,
    destination: str,
    mode: Mode,
    kind: Kind,
    tokens: int,
    tokenizer: str,
) -> Spending:
    """Log one delivery after checking the budget inside the same transaction."""
    if tokens < 0:
        raise InvalidRecordError("tokens cannot be negative")
    if mode == "control" and kind != "notice":
        raise InvalidRecordError("the control budget is only for correction or withdrawal notices")
    with ledger.write_transaction() as conn:
        if (
            conn.execute("SELECT 1 FROM attempt WHERE attempt_id = ?", (attempt_id,)).fetchone()
            is None
        ):
            raise InvalidRecordError(f"unknown attempt {attempt_id}")
        conn.execute(
            "INSERT OR IGNORE INTO attempt_budget VALUES (?, ?, ?, ?, ?)",
            (attempt_id, MAX_ENTRIES, MAX_TOKENS, CONTROL_TOKENS, clock.now()),
        )
        before = _spending(conn, attempt_id)
        if mode == "automatic":
            if kind == "entry" and before.entries_left < 1:
                raise BudgetExceeded("no automatic entries left in this attempt")
            if tokens > before.tokens_left:
                raise BudgetExceeded("not enough automatic card tokens left in this attempt")
        elif mode == "control" and tokens > before.control_left:
            raise BudgetExceeded("not enough control budget left for this notice")
        try:
            conn.execute(
                "INSERT INTO card_delivery VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ids.new_id(),
                    attempt_id,
                    revision_id,
                    destination,
                    mode,
                    kind,
                    tokens,
                    tokenizer,
                    clock.now(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            if "delivery authority unavailable" in str(exc):
                raise DeliveryUnavailable("selected card source authority is unavailable") from exc
            if "card_delivery" in str(exc) or "UNIQUE" in str(exc):
                raise AlreadyDelivered(revision_id) from exc
            raise ConflictError(str(exc)) from exc
        return _spending(conn, attempt_id)
