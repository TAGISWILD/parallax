"""Applicability checker (P4 · S03; v5 §6).

``check(revision, root, observation)`` verifies every assumption of the revision (its
own and those of its evidence) against the worktree *as it is now*:

* ``CHECKED`` only when every **required** assumption was verified by a method that
  actually establishes it: an anchor counts only if its verification method equals the
  assumption's (a file digest does not establish a symbol or config assumption).
* ``CHANGED`` when any required anchor's digest differs or its target is gone.
* ``UNKNOWN`` otherwise: no verification, manual, unreadable, ambiguous, unsupported,
  expired, excluded or unstable observation, or no required assumptions at all (the
  dependency scope is unknown, so it stays deliberate-lookup-only).

Informational gaps never change the result; they are listed as limitations. A merge,
squash or unchanged symbol never *approves* anything: approval is a separate editorial
record. Evidence whose source commit is not an ancestor of HEAD (squash, rebase,
revert) is reported as a limitation.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from parallax.cards.anchors import probe
from parallax.cards.store import ApplicabilityRecord, SqliteCardStore, _all_assumptions
from parallax.contracts import clock
from parallax.contracts.cards import Applicability, Assumption, AssumptionRole, CardRevision
from parallax.contracts.records import EntryStatus, FsStability, WorktreeObservation

_UNTRUSTED_ENTRY = frozenset(
    {
        EntryStatus.EXCLUDED,
        EntryStatus.UNREADABLE,
        EntryStatus.UNSTABLE,
        EntryStatus.UNSUPPORTED,
        EntryStatus.OVERSIZED,
    }
)


@dataclass(frozen=True, slots=True)
class ApplicabilityReport:
    revision_id: str
    result: Applicability
    items: tuple[dict[str, Any], ...]  # one per assumption, no file contents
    limitations: tuple[str, ...]
    observation_id: str | None


def _expired(expires_at: str | None, now: str) -> bool:
    return expires_at is not None and expires_at <= now


def _check_assumption(
    assumption: Assumption,
    root: Path,
    now: str,
    blocked_paths: dict[str, str],
    worktree_unstable: bool,
) -> tuple[Applicability, str]:
    if _expired(assumption.expires_at, now):
        return Applicability.UNKNOWN, "assumption expired"
    method = assumption.verification
    if method is None or method == "manual":
        return Applicability.UNKNOWN, "cannot be verified mechanically"
    anchors = [a for a in assumption.anchors if a.verification == method]
    if not anchors:
        if assumption.anchors:
            return Applicability.UNKNOWN, f"no anchor establishes it by {method}"
        return Applicability.UNKNOWN, "no anchors recorded"
    if worktree_unstable:
        return Applicability.UNKNOWN, "worktree changed during observation"
    outcome = Applicability.CHECKED
    reason = "verified"
    for anchor in anchors:
        if _expired(anchor.expires_at, now):
            return Applicability.UNKNOWN, "anchor expired"
        if anchor.path in blocked_paths:
            return Applicability.UNKNOWN, f"anchor target is {blocked_paths[anchor.path]}"
        result = probe(root, anchor)
        if result.status == "missing":
            outcome, reason = Applicability.CHANGED, "anchor target is gone"
        elif result.status != "ok":
            if result.status == "stale_parser":
                return Applicability.UNKNOWN, f"parser changed since anchoring ({result.detail})"
            return Applicability.UNKNOWN, f"anchor target is {result.status}"
        elif result.digest != anchor.digest:
            outcome, reason = Applicability.CHANGED, f"{method} changed"
    return outcome, reason


def _is_ancestor(root: Path, commit: str) -> bool | None:
    try:
        proc = subprocess.run(
            ["git", "merge-base", "--is-ancestor", commit, "HEAD"],
            cwd=root,
            capture_output=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode in (0, 1):
        return proc.returncode == 0
    return None  # unknown commit or not a repository


def check(
    revision: CardRevision,
    root: Path,
    observation: WorktreeObservation | None = None,
    *,
    now: str | None = None,
) -> ApplicabilityReport:
    current = now or clock.now()
    limitations: list[str] = []
    blocked: dict[str, str] = {}
    unstable = False
    if observation is None:
        limitations.append("no worktree observation accompanies this check")
    else:
        if observation.stability is not FsStability.STABLE:
            unstable = True
            limitations.append(f"worktree observation is {observation.stability.value}")
        for entry in observation.entries:
            if entry.path is not None and entry.status in _UNTRUSTED_ENTRY:
                blocked[entry.path] = entry.status.value

    items: list[dict[str, Any]] = []
    required: list[Applicability] = []
    for number, (evidence_id, assumption) in enumerate(_all_assumptions(revision), start=1):
        outcome, reason = _check_assumption(assumption, root, current, blocked, unstable)
        items.append(
            {
                "assumption": number,
                "evidence_id": evidence_id,
                "role": assumption.role.value,
                "outcome": outcome.value,
                "reason": reason,
            }
        )
        if assumption.role is AssumptionRole.REQUIRED:
            required.append(outcome)
        elif outcome is not Applicability.CHECKED:
            limitations.append(f"informational assumption {number}: {reason}")

    for ev in revision.evidence:
        if ev.source_revision.startswith("sha256:"):
            limitations.append(f"evidence {ev.evidence_id} comes from uncommitted state")
        elif _is_ancestor(root, ev.source_revision) is False:
            limitations.append(
                f"evidence {ev.evidence_id} source commit is not in this history "
                "(squash, rebase or revert); renewed checks are needed"
            )
        if _expired(ev.expires_at, current):
            limitations.append(f"evidence {ev.evidence_id} expired")

    if not required:
        result = Applicability.UNKNOWN
        limitations.append("no required assumptions recorded: dependency scope is unknown")
    elif Applicability.CHANGED in required:
        result = Applicability.CHANGED
    elif Applicability.UNKNOWN in required:
        result = Applicability.UNKNOWN
    else:
        result = Applicability.CHECKED
    return ApplicabilityReport(
        revision.revision_id,
        result,
        tuple(items),
        tuple(limitations),
        observation.observation_id if observation else None,
    )


def check_and_record(
    store: SqliteCardStore,
    revision: CardRevision,
    root: Path,
    observation: WorktreeObservation | None = None,
    *,
    now: str | None = None,
) -> tuple[ApplicabilityReport, ApplicabilityRecord]:
    report = check(revision, root, observation, now=now)
    details = [*report.items, *({"limitation": text} for text in report.limitations)]
    record = store.record_applicability(
        revision.revision_id, report.observation_id, report.result, details
    )
    return report, record
