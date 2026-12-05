"""Decision cards (01-contracts §4.1). Shapes frozen in P0; P4 extends via contracts PR."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from parallax.contracts._compat import StrEnum
from parallax.contracts.records import Outcome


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


class CardStore(Protocol):
    def create(
        self, question: str, author: str, source: CardSource, task_id: str | None
    ) -> CardRevision: ...

    def revise(self, card_id: str, expected_revision_no: int, **changes: Any) -> CardRevision: ...

    def revision(self, revision_id: str) -> CardRevision: ...

    def latest(self, card_id: str) -> CardRevision: ...

    def candidates(
        self, repo_id: str, anchor_paths: Sequence[str], terms: Sequence[str], limit: int
    ) -> list[str]: ...
