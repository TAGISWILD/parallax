"""Understanding checkpoints (PROPOSED contract v6; roadmap v6 · R1).

An understanding checkpoint is an agent-authored, attributed statement of what the
agent currently believes about a task: the goal as it reads it, findings and the
evidence behind them, hypotheses it has not confirmed, the approach it chose and the
ones it rejected, failed attempts, open uncertainties and the next action and check.

It is *active task understanding*, not a concluded decision card. Statements are
attributed claims, never verified facts, and never instructions to execute.

Rules pinned here (both stores must pass ``tests/parallax/contract/test_understanding``):

* Revisions per task are append-only and linear. Each save names the revision it
  read (``expected_parent_id``), the holder generation it believes in and the request
  revision it worked from. The store re-checks all three, plus that the writer's
  session is the task's current holder, inside the same transaction that serialises
  with ``take_over``. Any mismatch raises :class:`StaleUnderstandingError` and nothing
  is written, so a late update from an old holder can never overwrite the successor.
* Each save also commits a payload-free *carrier* checkpoint on the writer's session,
  in the same transaction. That moves the task pointer, so the existing P2 takeover
  (``LedgerStore.take_over``) is the only ownership mechanism; there is no second one.
* A save with an ``understanding_id`` that already exists is a safe retry when the
  content, session and task are identical, and a conflict otherwise.
* Missing information is an explicit :class:`Gap` (``unknown`` / ``not_applicable``),
  never invented filler. Empty strings are rejected.
* Withdrawal tombstones the content and keeps the payload-free row, so revision
  numbering and parent links stay intact.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, Literal

from parallax.contracts._compat import StrEnum
from parallax.contracts.digest import sha256_hex
from parallax.contracts.store import InvalidRecordError, StoreError

UNDERSTANDING_SCHEMA_VERSION = 1

# Bounds (proposal values; final numbers are a D6-style owner decision).
MAX_TEXT_CHARS = 2_000
MAX_REF_CHARS = 500
MAX_ITEMS = 24
MAX_EVIDENCE_PER_CLAIM = 12
MAX_CONTENT_BYTES = 48 * 1024


class Gap(StrEnum):
    """An explicit statement that a field has no value, and why."""

    UNKNOWN = "unknown"
    NOT_APPLICABLE = "not_applicable"


Text = str | Gap


class ClaimStatus(StrEnum):
    FINDING = "finding"  # the author believes it is supported by the cited evidence
    HYPOTHESIS = "hypothesis"  # not yet confirmed
    REFUTED = "refuted"  # an earlier hypothesis the author now believes is wrong


class EvidenceKind(StrEnum):
    CHECKPOINT = "checkpoint"  # a Parallax checkpoint ID
    EVENT = "event"  # a captured source event reference
    PATH = "path"  # a repository-relative path (subject to exclusion)
    COMMAND = "command"  # a command the author ran (summarised, not its output)
    TEST = "test"  # a test identifier and outcome
    COMMIT = "commit"  # a Git commit
    NOTE = "note"  # a short free-text pointer


class DeclaredCoverage(StrEnum):
    """What the author says this record summarises. Never upgraded by the store."""

    WHOLE_TASK = "whole_task"
    SINCE_PARENT = "since_parent"
    PARTIAL = "partial"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class EvidenceRef:
    kind: EvidenceKind
    ref: str


@dataclass(frozen=True, slots=True)
class Claim:
    text: str
    status: ClaimStatus
    evidence: tuple[EvidenceRef, ...] = ()


@dataclass(frozen=True, slots=True)
class Approach:
    text: str
    rationale: Text = Gap.UNKNOWN


@dataclass(frozen=True, slots=True)
class RejectedApproach:
    text: str
    reason: str


@dataclass(frozen=True, slots=True)
class FailedAttempt:
    text: str
    outcome: str


@dataclass(frozen=True, slots=True)
class UnderstandingContent:
    goal: Text
    summary: Text
    claims: tuple[Claim, ...] = ()
    approach: Approach | Gap = Gap.UNKNOWN
    rejected: tuple[RejectedApproach, ...] = ()
    uncertainties: tuple[str, ...] = ()
    failed_attempts: tuple[FailedAttempt, ...] = ()
    next_action: Text = Gap.UNKNOWN
    next_verification: Text = Gap.UNKNOWN
    declared_coverage: DeclaredCoverage = DeclaredCoverage.UNKNOWN


WITHDRAWN_CONTENT = UnderstandingContent(goal=Gap.UNKNOWN, summary=Gap.UNKNOWN)


@dataclass(frozen=True, slots=True)
class UnderstandingDraft:
    """What a writer submits. Ownership, numbering and time come from the store."""

    session_id: str
    expected_parent_id: str | None
    expected_generation: int
    request_seq: int
    content: UnderstandingContent
    observed_branch: str | None = None
    observed_head: str | None = None
    understanding_id: str | None = None  # supply one to make retries idempotent
    withheld: tuple[str, ...] = ()  # field paths removed by exclusion before save


@dataclass(frozen=True, slots=True)
class Understanding:
    understanding_id: str
    task_id: str
    revision_no: int  # per task, gapless from 1
    parent_id: str | None
    session_id: str
    author: str  # the session's adapter, recorded by the store
    checkpoint_id: str  # carrier checkpoint committed in the same transaction
    request_seq: int
    holder_generation_at_commit: int
    worktree_id: str
    observed_branch: str | None
    observed_head: str | None
    content: UnderstandingContent
    withheld: tuple[str, ...]
    content_digest: str
    created_at: str
    withdrawn_at: str | None = None


StaleReason = Literal[
    "not_member",
    "task_closed",
    "not_holder",
    "generation_changed",
    "parent_changed",
    "request_changed",
]


class StaleUnderstandingError(StoreError):
    """The write was based on state that is no longer current. Nothing was written."""

    def __init__(
        self,
        reason: StaleReason,
        *,
        current_parent_id: str | None,
        current_generation: int,
        current_request_seq: int,
        holder_session_id: str | None,
    ) -> None:
        super().__init__(f"stale understanding write: {reason}")
        self.reason: StaleReason = reason
        self.current_parent_id = current_parent_id
        self.current_generation = current_generation
        self.current_request_seq = current_request_seq
        self.holder_session_id = holder_session_id


@dataclass(frozen=True, slots=True)
class SaveResult:
    record: Understanding
    duplicate: bool = False


# --------------------------------------------------------------------- validation


def _check_text(path: str, value: object, limit: int = MAX_TEXT_CHARS) -> None:
    if not isinstance(value, str):
        raise InvalidRecordError(f"{path} must be a string")
    if not value.strip():
        raise InvalidRecordError(f"{path} is empty; use an explicit gap instead of filler")
    if len(value) > limit:
        raise InvalidRecordError(f"{path} exceeds {limit} characters")
    if "\x00" in value:
        raise InvalidRecordError(f"{path} contains a NUL character")


def _check_maybe(path: str, value: object) -> None:
    if not isinstance(value, Gap):
        _check_text(path, value)


def _check_items(path: str, items: object) -> None:
    if not isinstance(items, tuple):
        raise InvalidRecordError(f"{path} must be a tuple")
    if len(items) > MAX_ITEMS:
        raise InvalidRecordError(f"{path} has more than {MAX_ITEMS} items")


def validate_content(content: UnderstandingContent) -> None:
    """Raise ``InvalidRecordError`` when the content is malformed or too large."""
    if not isinstance(content, UnderstandingContent):
        raise InvalidRecordError("content must be UnderstandingContent")
    _check_maybe("goal", content.goal)
    _check_maybe("summary", content.summary)
    _check_items("claims", content.claims)
    for i, claim in enumerate(content.claims):
        _check_text(f"claims[{i}].text", claim.text)
        if not isinstance(claim.status, ClaimStatus):
            raise InvalidRecordError(f"claims[{i}].status is not a claim status")
        if len(claim.evidence) > MAX_EVIDENCE_PER_CLAIM:
            raise InvalidRecordError(f"claims[{i}] cites too many evidence references")
        for j, ev in enumerate(claim.evidence):
            if not isinstance(ev.kind, EvidenceKind):
                raise InvalidRecordError(f"claims[{i}].evidence[{j}].kind is unknown")
            _check_text(f"claims[{i}].evidence[{j}].ref", ev.ref, MAX_REF_CHARS)
    if isinstance(content.approach, Approach):
        _check_text("approach.text", content.approach.text)
        _check_maybe("approach.rationale", content.approach.rationale)
    elif not isinstance(content.approach, Gap):
        raise InvalidRecordError("approach must be an Approach or a gap")
    _check_items("rejected", content.rejected)
    for i, rej in enumerate(content.rejected):
        _check_text(f"rejected[{i}].text", rej.text)
        _check_text(f"rejected[{i}].reason", rej.reason)
    _check_items("uncertainties", content.uncertainties)
    for i, text in enumerate(content.uncertainties):
        _check_text(f"uncertainties[{i}]", text)
    _check_items("failed_attempts", content.failed_attempts)
    for i, fail in enumerate(content.failed_attempts):
        _check_text(f"failed_attempts[{i}].text", fail.text)
        _check_text(f"failed_attempts[{i}].outcome", fail.outcome)
    _check_maybe("next_action", content.next_action)
    _check_maybe("next_verification", content.next_verification)
    if not isinstance(content.declared_coverage, DeclaredCoverage):
        raise InvalidRecordError("declared_coverage is unknown")
    if len(encode_content(content).encode("utf-8")) > MAX_CONTENT_BYTES:
        raise InvalidRecordError(f"understanding exceeds {MAX_CONTENT_BYTES} bytes")


# -------------------------------------------------------------------------- codec


def _text_out(value: Text) -> Any:
    return {"gap": value.value} if isinstance(value, Gap) else value


def _text_in(path: str, raw: object) -> Text:
    if isinstance(raw, Mapping):
        if set(raw) != {"gap"}:
            raise InvalidRecordError(f"{path}: a gap object has exactly one key, 'gap'")
        try:
            return Gap(str(raw["gap"]))
        except ValueError:
            raise InvalidRecordError(f"{path}: unknown gap {raw['gap']!r}") from None
    if raw is None:
        return Gap.UNKNOWN
    if not isinstance(raw, str):
        raise InvalidRecordError(f"{path} must be a string or a gap")
    return raw


def content_to_dict(content: UnderstandingContent) -> dict[str, Any]:
    approach: Any
    if isinstance(content.approach, Gap):
        approach = _text_out(content.approach)
    else:
        approach = {
            "text": content.approach.text,
            "rationale": _text_out(content.approach.rationale),
        }
    return {
        "schema_version": UNDERSTANDING_SCHEMA_VERSION,
        "goal": _text_out(content.goal),
        "summary": _text_out(content.summary),
        "claims": [
            {
                "text": c.text,
                "status": c.status.value,
                "evidence": [{"kind": e.kind.value, "ref": e.ref} for e in c.evidence],
            }
            for c in content.claims
        ],
        "approach": approach,
        "rejected": [{"text": r.text, "reason": r.reason} for r in content.rejected],
        "uncertainties": list(content.uncertainties),
        "failed_attempts": [
            {"text": f.text, "outcome": f.outcome} for f in content.failed_attempts
        ],
        "next_action": _text_out(content.next_action),
        "next_verification": _text_out(content.next_verification),
        "declared_coverage": content.declared_coverage.value,
    }


_CONTENT_KEYS = frozenset(
    {
        "schema_version",
        "goal",
        "summary",
        "claims",
        "approach",
        "rejected",
        "uncertainties",
        "failed_attempts",
        "next_action",
        "next_verification",
        "declared_coverage",
    }
)


def _list(path: str, raw: object) -> list[Any]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise InvalidRecordError(f"{path} must be a list")
    if len(raw) > MAX_ITEMS:
        raise InvalidRecordError(f"{path} has more than {MAX_ITEMS} items")
    return raw


def _obj(
    path: str, raw: object, required: set[str], optional: frozenset[str] = frozenset()
) -> Mapping[str, Any]:
    if not isinstance(raw, Mapping):
        raise InvalidRecordError(f"{path} must be an object")
    keys = set(raw)
    if not required <= keys or not keys <= required | optional:
        raise InvalidRecordError(
            f"{path} must have keys {sorted(required)}"
            + (f" and optionally {sorted(optional)}" if optional else "")
        )
    return raw


def _enum(path: str, enum: type[StrEnum], raw: object) -> Any:
    try:
        return enum(str(raw))
    except ValueError:
        allowed = ", ".join(m.value for m in enum)
        raise InvalidRecordError(f"{path} must be one of: {allowed}") from None


def content_from_dict(raw: object) -> UnderstandingContent:
    """Parse untrusted input (an agent's tool call or a stored row) strictly."""
    if not isinstance(raw, Mapping):
        raise InvalidRecordError("understanding must be an object")
    unknown = set(raw) - _CONTENT_KEYS
    if unknown:
        raise InvalidRecordError(f"unknown understanding fields: {sorted(unknown)}")
    version = raw.get("schema_version", UNDERSTANDING_SCHEMA_VERSION)
    if version != UNDERSTANDING_SCHEMA_VERSION:
        raise InvalidRecordError(f"unsupported understanding schema_version {version!r}")
    claims = []
    for i, item in enumerate(_list("claims", raw.get("claims"))):
        obj = _obj(f"claims[{i}]", item, {"text", "status"}, frozenset({"evidence"}))
        evidence = []
        for j, ev in enumerate(_list(f"claims[{i}].evidence", obj.get("evidence"))):
            ev_obj = _obj(f"claims[{i}].evidence[{j}]", ev, {"kind", "ref"})
            evidence.append(
                EvidenceRef(
                    _enum(f"claims[{i}].evidence[{j}].kind", EvidenceKind, ev_obj["kind"]),
                    ev_obj["ref"],
                )
            )
        claims.append(
            Claim(
                obj["text"],
                _enum(f"claims[{i}].status", ClaimStatus, obj["status"]),
                tuple(evidence),
            )
        )
    approach_raw = raw.get("approach")
    approach: Approach | Gap
    if approach_raw is None:
        approach = Gap.UNKNOWN
    elif isinstance(approach_raw, Mapping) and "gap" in approach_raw:
        gap = _text_in("approach", approach_raw)
        assert isinstance(gap, Gap)
        approach = gap
    else:
        obj = _obj("approach", approach_raw, {"text"}, frozenset({"rationale"}))
        approach = Approach(obj["text"], _text_in("approach.rationale", obj.get("rationale")))
    rejected = [
        RejectedApproach(o["text"], o["reason"])
        for o in (
            _obj(f"rejected[{i}]", r, {"text", "reason"})
            for i, r in enumerate(_list("rejected", raw.get("rejected")))
        )
    ]
    failed = [
        FailedAttempt(o["text"], o["outcome"])
        for o in (
            _obj(f"failed_attempts[{i}]", r, {"text", "outcome"})
            for i, r in enumerate(_list("failed_attempts", raw.get("failed_attempts")))
        )
    ]
    content = UnderstandingContent(
        goal=_text_in("goal", raw.get("goal")),
        summary=_text_in("summary", raw.get("summary")),
        claims=tuple(claims),
        approach=approach,
        rejected=tuple(rejected),
        uncertainties=tuple(_list("uncertainties", raw.get("uncertainties"))),
        failed_attempts=tuple(failed),
        next_action=_text_in("next_action", raw.get("next_action")),
        next_verification=_text_in("next_verification", raw.get("next_verification")),
        declared_coverage=_enum(
            "declared_coverage",
            DeclaredCoverage,
            raw.get("declared_coverage", DeclaredCoverage.UNKNOWN.value),
        ),
    )
    validate_content(content)
    return content


def encode_content(content: UnderstandingContent) -> str:
    return json.dumps(
        content_to_dict(content), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )


def decode_content(text: str) -> UnderstandingContent:
    try:
        raw = json.loads(text)
    except ValueError:
        raise InvalidRecordError("stored understanding is not valid JSON") from None
    return content_from_dict(raw)


def content_digest(content: UnderstandingContent) -> str:
    return sha256_hex(encode_content(content))


# ------------------------------------------------------------------ text access


def iter_texts(content: UnderstandingContent) -> list[tuple[str, str]]:
    """Every free-text value with its field path, for exclusion checks."""
    out: list[tuple[str, str]] = []

    def add(path: str, value: object) -> None:
        if isinstance(value, str):
            out.append((path, value))

    add("goal", content.goal)
    add("summary", content.summary)
    for i, c in enumerate(content.claims):
        add(f"claims[{i}].text", c.text)
        for j, e in enumerate(c.evidence):
            add(f"claims[{i}].evidence[{j}].ref", e.ref)
    if isinstance(content.approach, Approach):
        add("approach.text", content.approach.text)
        add("approach.rationale", content.approach.rationale)
    for i, r in enumerate(content.rejected):
        add(f"rejected[{i}].text", r.text)
        add(f"rejected[{i}].reason", r.reason)
    for i, u in enumerate(content.uncertainties):
        add(f"uncertainties[{i}]", u)
    for i, f in enumerate(content.failed_attempts):
        add(f"failed_attempts[{i}].text", f.text)
        add(f"failed_attempts[{i}].outcome", f.outcome)
    add("next_action", content.next_action)
    add("next_verification", content.next_verification)
    return out


WITHHELD_MARK = "[withheld: matched a capture exclusion]"


def withhold(content: UnderstandingContent, paths: frozenset[str]) -> UnderstandingContent:
    """Replace the named text values with a fixed marker. Structure is preserved so a
    reader can see that something was withheld and where."""
    if not paths:
        return content

    def pick(path: str, value: str) -> str:
        return WITHHELD_MARK if path in paths else value

    def pick_text(path: str, value: Text) -> Text:
        return value if isinstance(value, Gap) else pick(path, value)

    approach = content.approach
    if isinstance(approach, Approach):
        approach = Approach(
            pick("approach.text", approach.text),
            pick_text("approach.rationale", approach.rationale),
        )
    return replace(
        content,
        goal=pick_text("goal", content.goal),
        summary=pick_text("summary", content.summary),
        claims=tuple(
            Claim(
                pick(f"claims[{i}].text", c.text),
                c.status,
                tuple(
                    EvidenceRef(e.kind, pick(f"claims[{i}].evidence[{j}].ref", e.ref))
                    for j, e in enumerate(c.evidence)
                ),
            )
            for i, c in enumerate(content.claims)
        ),
        approach=approach,
        rejected=tuple(
            RejectedApproach(
                pick(f"rejected[{i}].text", r.text), pick(f"rejected[{i}].reason", r.reason)
            )
            for i, r in enumerate(content.rejected)
        ),
        uncertainties=tuple(
            pick(f"uncertainties[{i}]", u) for i, u in enumerate(content.uncertainties)
        ),
        failed_attempts=tuple(
            FailedAttempt(
                pick(f"failed_attempts[{i}].text", f.text),
                pick(f"failed_attempts[{i}].outcome", f.outcome),
            )
            for i, f in enumerate(content.failed_attempts)
        ),
        next_action=pick_text("next_action", content.next_action),
        next_verification=pick_text("next_verification", content.next_verification),
    )


__all__ = [
    "MAX_CONTENT_BYTES",
    "MAX_ITEMS",
    "MAX_TEXT_CHARS",
    "UNDERSTANDING_SCHEMA_VERSION",
    "WITHDRAWN_CONTENT",
    "WITHHELD_MARK",
    "Approach",
    "Claim",
    "ClaimStatus",
    "DeclaredCoverage",
    "EvidenceKind",
    "EvidenceRef",
    "FailedAttempt",
    "Gap",
    "RejectedApproach",
    "SaveResult",
    "StaleUnderstandingError",
    "Understanding",
    "UnderstandingContent",
    "UnderstandingDraft",
    "content_digest",
    "content_from_dict",
    "content_to_dict",
    "decode_content",
    "encode_content",
    "iter_texts",
    "validate_content",
    "withhold",
]
