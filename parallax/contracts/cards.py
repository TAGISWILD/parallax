"""Decision cards (01-contracts §4.1). Shapes frozen in P0; P4 extends via contracts PR."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from parallax.contracts._compat import StrEnum
from parallax.contracts.records import Outcome
from parallax.contracts.store import ConflictError


class EditorialState(StrEnum):
    DRAFT = "draft"
    CONCLUDED = "concluded"
    WITHDRAWN = "withdrawn"


class Applicability(StrEnum):
    CHECKED = "checked"
    CHANGED = "changed"
    UNKNOWN = "unknown"


class AssumptionRole(StrEnum):
    REQUIRED = "required"  # unclassified assumptions default here (v5 §3)
    INFORMATIONAL = "informational"


class CardSource(StrEnum):
    EXPLICIT = "explicit"
    DISTILLED = "distilled"
    HUMAN = "human"


@dataclass(frozen=True, slots=True)
class Anchor:
    repo_id: str
    path: str  # root-relative
    symbol: str | None  # qualified symbol, if any
    parser_version: str
    digest: str
    role: AssumptionRole
    verification: str  # e.g. "symbol_digest", "file_digest", "config_key"
    observation_id: str
    expires_at: str | None


@dataclass(frozen=True, slots=True)
class Assumption:
    text: str
    role: AssumptionRole
    anchors: tuple[Anchor, ...]
    verification: str | None  # None: cannot be checked, so applicability is UNKNOWN
    expires_at: str | None


@dataclass(frozen=True, slots=True)
class Evidence:
    evidence_id: str
    claim: str  # the specific claim this supports
    source_revision: str  # commit or dirty-state digest
    procedure: str  # e.g. "two-replica session test", "review"
    result: Outcome
    issuer: str
    environment: str
    assumptions: tuple[Assumption, ...]
    expires_at: str | None


@dataclass(frozen=True, slots=True)
class CardRevision:
    card_id: str
    revision_id: str
    revision_no: int
    author: str
    source: CardSource
    question: str
    conclusion: str | None  # scoped conclusion
    state: EditorialState
    evidence: tuple[Evidence, ...]
    assumptions: tuple[Assumption, ...]
    source_observation_id: str | None
    supersedes: str | None  # revision_id
    task_id: str | None
    created_at: str


class RevisionConflictError(ConflictError):
    """``revise`` lost a race: the card moved past ``expected_revision_no``.

    Nothing was written. The submitted proposal is preserved on the error so the
    caller can show it next to the current revision and resubmit deliberately.
    """

    def __init__(self, current: CardRevision, proposal: dict[str, Any]) -> None:
        super().__init__(
            f"card {current.card_id} is at revision {current.revision_no}; "
            "the proposal was not applied"
        )
        self.current = current
        self.proposal = proposal


class CardStore(Protocol):
    def create(
        self,
        repo_id: str,
        question: str,
        author: str,
        source: CardSource,
        task_id: str | None,
    ) -> CardRevision:
        """Revision 1 of a new card, in ``DRAFT``. (v3: ``repo_id`` added.)"""
        ...

    def materialize_distilled(
        self,
        job_id: str,
        author: str,
        expected_body: bytes,
        expected_projection_sha256: str,
    ) -> CardRevision:
        """Atomically materialize one checked staged proposal as a quarantined draft.

        Contract v5. The caller rechecks current source policy and supplies the exact
        canonical body and input projection digest it checked. The store compares
        both against worker-staged values inside its own write transaction, checks
        job/consent/source-generation/expiry, and derives repo/task from the source.
        It writes the card, revision, quarantine, index and immutable job origin
        together. Repeats return the original revision, never a second card or a
        later human revision. Missing legacy digests and stale fences refuse.

        No conclusion/approval/publication or quarantine release is authorized.
        Origin follows every later revision, including human revisions; discard
        purges the entire derived card. Materialization never resets the job TTL.
        """
        ...

    def distilled_deadline(self, card_id: str) -> str | None:
        """Original source deadline for a live derived card; None for other cards.

        Editing/concluding never extends this deadline. Expired/suppressed cards
        refuse access. Surface this before human adoption/editing decisions.
        """
        ...

    def revise(self, card_id: str, expected_revision_no: int, **changes: Any) -> CardRevision:
        """A new immutable revision. Raises ``RevisionConflictError`` on a stale base."""
        ...

    def revision(self, revision_id: str) -> CardRevision: ...

    def latest(self, card_id: str) -> CardRevision: ...

    def revisions(self, card_id: str) -> list[CardRevision]: ...

    def candidates(
        self, repo_id: str, anchor_paths: Sequence[str], terms: Sequence[str], limit: int
    ) -> list[str]: ...
