"""MCP tool bodies (P4 · S05). Registration in ``prism/mcp/server.py`` is a small,
flag-guarded follow-up in the ``prism`` repository (D7); these functions are what the
tools call.

* ``parallax_card_lookup(query, anchors)``: deliberate lookup, measured separately
  from automatic delivery (logged as ``deliberate`` against the attempt when known).
  Results carry origin, eligibility reasons and limitations, framed as untrusted data.
* ``parallax_card_propose(question, conclusion)``: an agent may propose a **draft**;
  it can never conclude one.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from parallax.capture import identity
from parallax.cards.budget import estimate_tokens, record
from parallax.cards.render import FRAME_CLOSE, FRAME_OPEN
from parallax.cards.retrieve import lookup
from parallax.cards.store import SqliteCardStore
from parallax.contracts.cards import CardSource
from parallax.store.sqlite import SqliteLedgerStore


def _context(cwd: Path, ledger: SqliteLedgerStore) -> identity.Registration:
    reg = identity.resolve(cwd, ledger)
    if reg is None:
        raise ValueError("this worktree is not registered with Parallax")
    return reg


def card_lookup(
    query: str,
    anchors: list[str] | None = None,
    *,
    cwd: Path,
    attempt_id: str | None = None,
    destination: str = "mcp:lookup",
) -> dict[str, Any]:
    with SqliteLedgerStore(mode="cli") as ledger:
        reg = _context(cwd, ledger)
        store = SqliteCardStore(ledger)
        matches = lookup(store, reg.repo.repo_id, query, anchors or [])
        entries = [
            {
                "origin": f"card {m.revision.card_id} rev {m.revision.revision_no} by "
                f"{m.revision.author} ({m.revision.source.value})",
                "question": m.revision.question,
                "conclusion": m.revision.conclusion,
                "state": m.revision.state.value,
                "applicability": m.applicability.value if m.applicability else "never checked",
                "automatic_eligible": m.eligible,
                "not_automatic_because": list(m.reasons),
                "limitations": list(m.limitations),
            }
            for m in matches
        ]
        if attempt_id is not None:
            for m, entry in zip(matches, entries, strict=True):
                tokens, name = estimate_tokens(str(entry))
                record(
                    ledger,
                    attempt_id,
                    m.revision.revision_id,
                    destination,
                    "deliberate",
                    "entry",
                    tokens,
                    name,
                )
    return {"notice": f"{FRAME_OPEN} {FRAME_CLOSE}", "entries": entries}


def card_propose(question: str, conclusion: str | None, *, cwd: Path, agent: str) -> dict[str, Any]:
    with SqliteLedgerStore(mode="cli") as ledger:
        reg = _context(cwd, ledger)
        store = SqliteCardStore(ledger)
        revision = store.create(
            reg.repo.repo_id, question, f"agent:{agent}", CardSource.EXPLICIT, None
        )
        if conclusion:
            revision = store.revise(revision.card_id, 1, conclusion=conclusion)
    return {
        "card": revision.card_id,
        "revision": revision.revision_no,
        "state": revision.state.value,
        "note": "draft only; a person concludes cards with `parallax card conclude`",
    }
