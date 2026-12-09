"""Handoff evidence brief and lexical search over one accepted handoff.

One service for CLI and MCP. It is read-only: it takes no ownership, writes nothing
to the ledger and holds no transaction while asking the person, reading policy files,
ranking or rendering. The only write is the payload-free delivery receipt.

Every request resolves the handoff against the caller's worktree and session, builds
the approved and non-excluded evidence of its boundary (``understanding.evidence``),
ranks it without corpus statistics, renders whole units inside the byte budget, then
re-checks selection, approvals, exclusions and withdrawal before returning. A change
discards the prepared result and retries once.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from parallax.capture import identity
from parallax.capture.policy import load_policy
from parallax.contracts import clock, ids
from parallax.contracts.digest import sha256_hex
from parallax.contracts.records import Session
from parallax.handoff.delivery import Approval, DeliveryRecord, Destination, Field
from parallax.handoff.delivery_log import LocalDeliveryLog
from parallax.handoff.render import FRAMING
from parallax.store.sqlite import SqliteLedgerStore
from parallax.understanding import evidence
from parallax.understanding.evidence import Boundary, Scan, Unit

BUDGET_BYTES = 4096
MAX_QUERY_BYTES = 512
DEFAULT_LIMIT = 5
MAX_LIMIT = 8

CONTENT_FIELDS = frozenset({Field.UNDERSTANDING, Field.ACTIONS, Field.TESTS, Field.NOTES})
EVIDENCE_FIELDS = CONTENT_FIELDS | {Field.CHECKPOINT, Field.CAPTURE}

VERIFY = "Verify against the checkout before acting; anything not listed here is unknown."

Ask = Callable[[str, dict[str, Any]], "dict[str, Any] | None"]


def render(response: Mapping[str, Any]) -> str:
    """The exact bytes both entry points emit, and what the budget measures."""
    return json.dumps(response, ensure_ascii=True)


# ---------------------------------------------------------------------- ranking

_RUN = re.compile(r"[\w./\\:-]+")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_SEPARATOR = re.compile(r"[./:\-]+")
_IGNORED = frozenset(
    re.findall(
        r"\w+",
        "a an and are be but can does for from has have how in into is it of on or should "
        "that the this to was what when why with you "
        "go java js json jsx md py rs toml ts tsx txt",  # extensions alone say nothing
    )
)
# Inside an identifier these say nothing; typed on their own they still match a word.
_GENERIC_PARTS = frozenset({"lib", "src", "test", "tests"})


def tokens(text: str) -> tuple[frozenset[str], frozenset[str]]:
    """(whole identifiers, their parts). Keeps short names, paths and error codes."""
    whole: set[str] = set()
    parts: set[str] = set()
    for run in _RUN.findall(text):
        compound = run.replace("\\", "/").strip("./:-")
        if not compound:
            continue
        folded = compound.casefold()
        whole.add(folded)
        if "/" in folded:
            whole.add(folded.rsplit("/", 1)[1])  # a file is also found by its name
        for piece in _SEPARATOR.split(compound):
            for word in (piece, *piece.split("_"), *_CAMEL.sub(" ", piece).split()):
                if word:
                    parts.add(word.casefold().strip("_"))
    return frozenset(whole - _IGNORED), frozenset(parts - _IGNORED - _GENERIC_PARTS - {""})


def score(query: tuple[frozenset[str], frozenset[str]], text: str) -> int:
    whole, parts = tokens(text)
    return 3 * len(query[0] & whole) + len(query[1] & parts)


def _distinct(found: list[Unit]) -> list[Unit]:
    """Repeats of one statement keep only the first (callers sort nearest first)."""
    seen: set[tuple[str, str, str]] = set()
    out = []
    for unit in found:
        key = (unit.type, unit.by, unit.text)
        if key not in seen:
            seen.add(key)
            out.append(unit)
    return out


def ranked(found: list[Unit], query: str) -> list[Unit]:
    wanted = tokens(query)
    scored = [(score(wanted, u.search_text), u) for u in found]
    matches = sorted(
        ((s, u) for s, u in scored if s > 0), key=lambda p: (-p[0], p[1].order, p[1].ref)
    )
    return _distinct([u for _s, u in matches])


_OUTCOME_RANK = {"failed": 0, "interrupted": 1, "unknown": 2, "not_run": 3}
_UNRESOLVED_RANK = {"test_run": 0, "turn_failure": 1, "command": 2, "file_edit": 3}
_LATER_SECTIONS = {
    "proposed_verification": (1, 0),
    "uncertainty": (1, 1),
    "test_run": (2, 0),
    "file_edit": (2, 1),
    "working_note": (2, 2),
    "rejected_approach": (3, 0),
    "failed_attempt": (3, 1),
    "command": (4, 0),
}


def briefed(found: list[Unit]) -> list[Unit]:
    """Failed or unknown work, then the proposed check and doubts, then the rest.

    Goal, summary, claims and intent are left to the continuation response and search.
    """

    def key(unit: Unit) -> tuple[int, int, int, tuple[int, int], str]:
        if unit.outcome in _OUTCOME_RANK:
            section, rank = 0, _OUTCOME_RANK[unit.outcome]
            kind = _UNRESOLVED_RANK.get(unit.type, 4)
        else:
            (section, rank), kind = _LATER_SECTIONS[unit.type], 0
        return section, rank, kind, unit.order, unit.ref

    chosen = [u for u in found if u.outcome in _OUTCOME_RANK or u.type in _LATER_SECTIONS]
    return _distinct(sorted(chosen, key=key))


# ---------------------------------------------------------------------- service


class _Stop(Exception):
    def __init__(self, status: str) -> None:
        super().__init__(status)
        self.status = status


@dataclass(frozen=True, slots=True)
class _View:
    reg: identity.Registration
    destination: Destination
    approval: Approval
    boundary: Boundary
    units: list[Unit]
    scan: Scan
    sources_dropped: bool
    fence: tuple[object, ...]


class HandoffEvidence:
    """``binding`` is the caller's ``(adapter, session_ref)``; ``None`` means a local
    CLI call, bound by the worktree it runs in."""

    def __init__(
        self,
        cwd: Path,
        ledger: SqliteLedgerStore,
        *,
        destination_for: Callable[[Session], Destination],
        approve: Callable[[Destination], Approval],
        approval_hint: Callable[[Destination, frozenset[Field]], str],
        binding: tuple[str, str] | None = None,
        ask: Ask | None = None,
    ) -> None:
        self.cwd = cwd
        self.ledger = ledger
        self.destination_for = destination_for
        self.approve = approve
        self.approval_hint = approval_hint
        self.binding = binding
        self.ask = ask
        self._extra: frozenset[Field] | None = None  # one answer per request

    # ------------------------------------------------------------- requests

    def brief(self, handoff_id: str) -> dict[str, Any]:
        return self._run(handoff_id, lambda view: briefed(view.units), brief=True)

    def search(self, handoff_id: str, query: str, limit: int = DEFAULT_LIMIT) -> dict[str, Any]:
        if not query.strip() or len(query.encode("utf-8", "replace")) > MAX_QUERY_BYTES:
            raise ValueError(f"query must be 1 to {MAX_QUERY_BYTES} bytes of text")
        count = max(1, min(limit, MAX_LIMIT))
        return self._run(handoff_id, lambda view: ranked(view.units, query)[:count])

    def resolve(self, handoff_id: str, ref: str) -> dict[str, Any]:
        """Follow a source reference, with the same checks as the request that gave it."""
        response = self._run(handoff_id, lambda view: [u for u in view.units if u.ref == ref])
        if response["status"] == "empty":
            response["status"] = "unavailable"
        return response

    # ------------------------------------------------------------- pipeline

    def _run(
        self,
        handoff_id: str,
        choose: Callable[[_View], list[Unit]],
        *,
        brief: bool = False,
    ) -> dict[str, Any]:
        self._extra = None
        stale = "unavailable"
        try:
            for _attempt in range(2):
                view = self._view(handoff_id)
                response = self._compose(view, choose(view), brief=brief)
                self._before_delivery()
                if self._fence(handoff_id, view.boundary, view.reg) == view.fence:
                    self._record(view.destination, render(response))
                    return response
        except _Stop as stop:
            stale = stop.status
        except Exception:
            stale = "unavailable"  # never explain: the reason could name a hidden record
        return self._refusal(stale)

    def _before_delivery(self) -> None:
        """Seam for race tests: runs between rendering and the final checks."""

    @staticmethod
    def _refusal(status: str) -> dict[str, Any]:
        advice = {
            "handoff_required": "Accept a continuation in this session, then use its handoff_id.",
            "context_changed": "This worktree's selected task or permissions changed. "
            "Check parallax_status before retrying.",
            "unavailable": "Evidence is unavailable. The committed handoff is unaffected; "
            "inspect the checkout directly.",
        }
        return {"status": status, "next": advice[status], "evidence": []}

    def _accepted(self, handoff_id: str) -> tuple[identity.Registration, Any, Session]:
        """The handoff, only for the session and worktree that accepted it."""
        reg = identity.resolve(self.cwd, self.ledger, refresh=False)
        if reg is None:
            raise _Stop("unavailable")
        handoff = evidence.find_handoff(self.ledger, handoff_id) if ids.is_id(handoff_id) else None
        if handoff is None or self.ledger.task(handoff.task_id).repo_id != reg.repo.repo_id:
            raise _Stop("handoff_required")
        successor = self.ledger.session(handoff.successor_session_id)
        if successor.worktree_id != reg.worktree.worktree_id:
            raise _Stop("handoff_required")
        if self.binding is not None:
            caller = self.ledger.find_session(*self.binding)
            if caller is None or caller.session_id != successor.session_id:
                raise _Stop("handoff_required")
        if identity.selected_task(reg.dirs, self.ledger) != handoff.task_id:
            raise _Stop("context_changed")
        return reg, handoff, successor

    def _approval(self, destination: Destination) -> Approval:
        stored = self.approve(destination)
        if self._extra is None:
            self._extra = frozenset()
            missing = EVIDENCE_FIELDS - stored.fields
            if self.ask is not None and missing & CONTENT_FIELDS:
                answer = self.ask(
                    f"Parallax: share this handoff's recorded evidence with this "
                    f"{destination.adapter} session? Fields: "
                    f"{', '.join(sorted(f.value for f in missing))}. "
                    "Excluded paths stay withheld.",
                    {
                        "share": {
                            "type": "boolean",
                            "title": "Share this evidence with this app",
                            "default": False,
                        }
                    },
                )
                if answer and answer.get("share") is True:
                    self._extra = missing
        return Approval(destination, stored.fields | self._extra)

    def _globs(self, boundary: Boundary) -> dict[str, tuple[str, ...] | None]:
        """Source plus destination exclusions per session; ``None`` fails closed."""
        here = load_policy(self.cwd).exclude_globs
        out: dict[str, tuple[str, ...] | None] = {}
        for session_id in dict.fromkeys(c.session_id for c in boundary.lineage):
            try:
                worktree = self.ledger.worktree(boundary.sessions[session_id].worktree_id)
                root = Path(worktree.last_seen_path)
                reg = identity.resolve(root, self.ledger, refresh=False)
                if reg is None or reg.worktree.worktree_id != worktree.worktree_id:
                    out[session_id] = None
                    continue
                out[session_id] = (*load_policy(root).exclude_globs, *here)
            except Exception:
                out[session_id] = None
        return out

    def _view(self, handoff_id: str) -> _View:
        reg, handoff, successor = self._accepted(handoff_id)
        destination = self.destination_for(successor)
        approval = self._approval(destination)  # may ask the person: no snapshot is open
        scan = Scan()
        boundary = evidence.load_boundary(self.ledger, handoff, scan)
        globs = self._globs(boundary)
        head = evidence.revision_head(self.ledger, boundary)
        revision = evidence.load_revision(self.ledger, head, scan)
        found = evidence.units(boundary, revision, approval.fields, globs)
        fence = self._fence_values(approval, globs, head)
        dropped = any(value is None for value in globs.values())
        return _View(reg, destination, approval, boundary, found, scan, dropped, fence)

    @staticmethod
    def _fence_values(
        approval: Approval,
        globs: Mapping[str, tuple[str, ...] | None],
        head: evidence.RevisionHead | None,
    ) -> tuple[object, ...]:
        return (
            approval.fields,
            tuple(sorted(globs.items())),
            None if head is None else head.understanding_id,
        )

    def _fence(
        self, handoff_id: str, boundary: Boundary, reg: identity.Registration
    ) -> tuple[object, ...]:
        """What delivery depends on, read again. New work past the boundary is not here."""
        _reg, _handoff, successor = self._accepted(handoff_id)
        return self._fence_values(
            self._approval(self.destination_for(successor)),
            self._globs(boundary),
            evidence.revision_head(self.ledger, boundary),
        )

    def _record(self, destination: Destination, output: str) -> None:
        digest = sha256_hex(output)
        LocalDeliveryLog(self.ledger.root.resolve() / "delivery" / "receipts.jsonl").record(
            DeliveryRecord(
                destination,
                digest,
                digest,
                clock.now(),
                len(output.encode("utf-8")),
                "cli" if destination.point == "cli" else "mcp",
                "local_output",
            )
        )

    # ------------------------------------------------------------ rendering

    def _compose(self, view: _View, chosen: list[Unit], *, brief: bool) -> dict[str, Any]:
        boundary, allowed = view.boundary, view.approval.fields
        handoff = boundary.handoff
        incomplete = view.scan.reached or view.sources_dropped
        stored = evidence.observation(self.ledger, boundary)
        response: dict[str, Any] = {
            "status": "ok" if chosen or incomplete else "empty",
            "notice": FRAMING,
            "context": {
                "handoff_id": handoff.handoff_id,
                "task_id": handoff.task_id,
                "checkpoint_id": handoff.selected_checkpoint_id,
                "request_seq": boundary.selected_request_seq,
                "from": boundary.sessions[handoff.source_session_id].adapter,
            },
            "labels": self._labels(view, stored),
            "evidence": [],
            "limitations": self._limitations(view, brief=brief),
            "search_incomplete": incomplete,
            "budget_truncated": False,
            "next": VERIFY,
        }
        if Field.CHECKPOINT in allowed:
            if stored is None:
                response["observation"] = "unknown"
            else:
                observed = clock.parse_time(stored["observed_at"])
                age = (clock.parse_time(clock.now()) - observed).total_seconds()
                response["observation"] = {**stored, "age_seconds": max(0, int(age))}
        missing = EVIDENCE_FIELDS - allowed
        if missing:
            response["approval"] = self.approval_hint(view.destination, frozenset(missing))
        if not CONTENT_FIELDS & allowed:
            response["status"] = "unavailable"
        for unit in chosen:
            # Whole units only: a qualification is never cut off its statement.
            response["evidence"].append(unit.view())
            if len(render(response).encode("utf-8")) > BUDGET_BYTES:
                response["evidence"].pop()
                response["budget_truncated"] = True
        return response

    def _labels(self, view: _View, stored: Mapping[str, Any] | None) -> list[str]:
        boundary = view.boundary
        task, handoff = boundary.task, boundary.handoff
        labels = []
        if boundary.current_request_seq > boundary.selected_request_seq:
            labels.append(
                f"request_changed:{boundary.selected_request_seq}->{boundary.current_request_seq}"
            )
        if task.holder_generation != handoff.resulting_generation:
            labels.append("holder_changed")
        if task.current_checkpoint_id != handoff.selected_checkpoint_id:
            labels.append("newer_work_not_included")
        if not boundary.ancestry_proven:
            labels.append("ancestry_unproven")
        if (
            boundary.sessions[handoff.source_session_id].worktree_id
            != view.reg.worktree.worktree_id
        ):
            labels.append("other_worktree")
        head = None if stored is None else stored["head"]
        if head is None or view.reg.head is None:
            labels.append("code_unknown")
        elif head != view.reg.head:
            labels.append("code_moved")
        return labels

    def _limitations(self, view: _View, *, brief: bool) -> list[str]:
        allowed = view.approval.fields
        out = [
            "Only records committed inside this handoff's boundary are covered.",
            "Working notes appear only when recorded with a checkpoint anchor; earlier notes cannot be placed.",
        ]
        if Field.CAPTURE in allowed:
            value, outside = evidence.coverage(self.ledger, view.boundary)
            out.append(f"Capture coverage: {value.value}.")
            if outside:
                out.append("Some captured events are outside these checkpoints and not included.")
        if view.sources_dropped:
            out.append("Some sources could not be verified and are not included.")
        complete = not (view.scan.reached or view.sources_dropped)
        if brief and complete and Field.UNDERSTANDING in allowed:
            kinds = {u.type for u in view.units if u.field is Field.UNDERSTANDING}
            if not kinds:
                out.append("No saved understanding is available: rationale is unknown.")
            if "proposed_verification" not in kinds:
                out.append("No proposed verification is recorded.")
        return out


__all__ = [
    "BUDGET_BYTES",
    "DEFAULT_LIMIT",
    "EVIDENCE_FIELDS",
    "MAX_LIMIT",
    "MAX_QUERY_BYTES",
    "HandoffEvidence",
    "briefed",
    "ranked",
    "render",
    "tokens",
]
