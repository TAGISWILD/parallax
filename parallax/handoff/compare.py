"""Compare captured observations, including two observations of one worktree.

Inventories are sparse (changed/untracked paths). An absent entry is unobserved,
not proof of a missing file. SAME describes recorded content/absence only; it
does not establish repository identity, file modes, environment or edit authorship.
No filesystem reads, mutations or ownership inferences occur here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from parallax.contracts import clock
from parallax.contracts.records import (
    Area,
    Comparison,
    EntryStatus,
    FsStability,
    ObservedEntry,
    WorktreeObservation,
)


@dataclass(frozen=True, slots=True)
class PathComparison:
    path: str | None  # hidden/excluded paths remain hidden; no opaque tokens exported
    area: Area
    result: Comparison
    reason: str
    attribution: Literal["unknown"] = "unknown"


@dataclass(frozen=True, slots=True)
class ComparisonReport:
    source_observation_id: str | None
    destination_observation_id: str | None
    same_worktree: bool | None
    head: Comparison
    index_fingerprint: Comparison
    working_fingerprint: Comparison
    paths: tuple[PathComparison, ...]
    limitations: tuple[str, ...]

    @property
    def has_unknowns(self) -> bool:
        scopes = (self.head, self.index_fingerprint, self.working_fingerprint)
        return (
            bool(self.limitations)
            or Comparison.UNKNOWN in scopes
            or any(row.result is Comparison.UNKNOWN for row in self.paths)
        )

    @property
    def has_changes(self) -> bool:
        # Known changes and uncertainty can coexist.
        scopes = (self.head, self.index_fingerprint, self.working_fingerprint)
        return Comparison.CHANGED in scopes or any(
            row.result
            in {
                Comparison.CHANGED,
                Comparison.MISSING_IN_DESTINATION,
                Comparison.NEW_IN_DESTINATION,
            }
            for row in self.paths
        )


def _reliable(obs: WorktreeObservation | None) -> bool:
    return (
        obs is not None
        and obs.stability is FsStability.STABLE
        and obs.omitted_count == 0
        and obs.head_start == obs.head_end
    )


def _digest(value: str | None) -> bool:
    return value is not None and re.fullmatch(r"sha256:[0-9a-f]{64}", value) is not None


def _values(source: str | None, destination: str | None) -> Comparison:
    if not source or not destination:
        return Comparison.UNKNOWN
    return Comparison.SAME if source == destination else Comparison.CHANGED


def _working_covered(obs: WorktreeObservation) -> bool:
    """A sparse working manifest needs readable entries and unambiguous keys."""
    keys = {(e.path, e.area) for e in obs.entries}
    return len(keys) == len(obs.entries) and all(
        e.path is not None
        and (e.size is None or e.size >= 0)
        and (
            e.status is EntryStatus.MISSING
            or (e.status is EntryStatus.INCLUDED and _digest(e.digest))
        )
        for e in obs.entries
    )


def _entry(
    source: ObservedEntry | None, destination: ObservedEntry | None
) -> tuple[Comparison, str]:
    if source is None or destination is None:
        return Comparison.UNKNOWN, "entry_not_observed"
    if source.status is EntryStatus.EXCLUDED or destination.status is EntryStatus.EXCLUDED:
        return Comparison.UNKNOWN, "entry_excluded"
    available = {EntryStatus.INCLUDED, EntryStatus.MISSING}
    if source.status not in available or destination.status not in available:
        return Comparison.UNKNOWN, "entry_unreliable"
    # Validate every present operand before any one-sided absence decision:
    # an INCLUDED entry without a usable digest is not evidence for NEW/MISSING.
    if any(
        e.status is EntryStatus.INCLUDED and not _digest(e.digest) for e in (source, destination)
    ):
        return Comparison.UNKNOWN, "digest_unavailable"
    if source.status is EntryStatus.MISSING:
        return (
            (Comparison.SAME, "both_explicitly_missing")
            if destination.status is EntryStatus.MISSING
            else (Comparison.NEW_IN_DESTINATION, "source_explicitly_missing")
        )
    if destination.status is EntryStatus.MISSING:
        return Comparison.MISSING_IN_DESTINATION, "destination_explicitly_missing"
    if not _digest(source.digest) or not _digest(destination.digest):
        return Comparison.UNKNOWN, "digest_unavailable"
    if (
        source.digest == destination.digest
        and source.size is not None
        and destination.size is not None
        and source.size != destination.size
    ):
        return Comparison.UNKNOWN, "inconsistent_size"
    result = _values(source.digest, destination.digest)
    return (
        result,
        "matching_content_digest" if result is Comparison.SAME else "different_content_digest",
    )


def compare(
    source: WorktreeObservation | None, destination: WorktreeObservation | None
) -> ComparisonReport:
    """Compare only supplied evidence. Missing/partial evidence never implies SAME.

    The v2 contract has no per-area completeness map, so a partial observation
    conservatively makes every path/aggregate comparison unknown. Callers must
    separately validate repository registration and apply delivery policy.
    """
    limitations: list[str] = []
    if source is not None and destination is not None:
        if source.observation_id == destination.observation_id:
            limitations.append("same_observation")
        try:
            source_end = clock.parse_time(source.ended_at)
            destination_end = clock.parse_time(destination.ended_at)
            if destination_end < source_end:
                limitations.append("destination_predates_source")
            if (
                clock.parse_time(destination.started_at) < source_end
                and clock.parse_time(source.started_at) < destination_end
            ):
                limitations.append("observations_overlap")
        except ValueError:
            limitations.append("observation_time_unavailable")
    groups: list[dict[tuple[str, Area], list[ObservedEntry]]] = [{}, {}]
    rows: list[PathComparison] = []
    hidden: list[PathComparison] = []
    excluded_paths: set[str] = set()
    # Plaintext paths each side disclosed, and whether it withheld any path behind
    # an opaque token. A token cannot be matched to a name, so a name seen only
    # on the other side might be the withheld one and must not be revealed.
    disclosed: list[set[str]] = [set(), set()]
    withheld = [False, False]
    for index, (side, obs) in enumerate((("source", source), ("destination", destination))):
        if obs is None:
            limitations.append(f"{side}_observation_missing")
            continue
        if obs.stability is not FsStability.STABLE:
            limitations.append(f"{side}_{obs.stability.value}")
        if obs.omitted_count != 0:
            limitations.append(f"{side}_omitted_entries")
        if obs.head_start != obs.head_end:
            limitations.append(f"{side}_head_changed_during_capture")
        for entry in obs.entries:
            if entry.path is not None and entry.status is EntryStatus.EXCLUDED:
                # Conservative privacy matching only; content identity below
                # retains native path case, including on case-sensitive systems.
                excluded_paths.add(entry.path.casefold())
            if entry.path is None:
                withheld[index] = True
                hidden.append(PathComparison(None, entry.area, Comparison.UNKNOWN, "path_hidden"))
            else:
                disclosed[index].add(entry.path)
                groups[index].setdefault((entry.path, entry.area), []).append(entry)
    if any(withheld):
        limitations.append("hidden_paths_unresolved")
    reliable = (
        _reliable(source) and _reliable(destination) and "same_observation" not in limitations
    )
    left, right = groups
    for path, area in sorted(left.keys() | right.keys(), key=lambda key: (key[0], key[1].value)):
        a, b = left.get((path, area), []), right.get((path, area), [])
        unresolved = any(withheld[i] and path not in disclosed[i] for i in (0, 1))
        excluded = path.casefold() in excluded_paths or unresolved
        if not reliable:
            result, reason = Comparison.UNKNOWN, "observation_unreliable"
        elif unresolved:
            result, reason = Comparison.UNKNOWN, "exclusion_unresolved"
        elif excluded:
            result, reason = Comparison.UNKNOWN, "entry_excluded"
        elif len(a) > 1 or len(b) > 1:
            result, reason = Comparison.UNKNOWN, "ambiguous_entry"
        else:
            result, reason = _entry(a[0] if a else None, b[0] if b else None)
        if excluded:
            hidden.append(PathComparison(None, area, result, reason))
        else:
            rows.append(PathComparison(path, area, result, reason))

    head = index_result = working = Comparison.UNKNOWN
    if reliable and source is not None and destination is not None:
        head = _values(source.head_end, destination.head_end)
        if _digest(source.index_fingerprint) and _digest(destination.index_fingerprint):
            index_result = _values(source.index_fingerprint, destination.index_fingerprint)
        if (
            index_result is Comparison.SAME
            and _working_covered(source)
            and _working_covered(destination)
            and not any(r.reason == "inconsistent_size" for r in rows)
            and _digest(source.working_fingerprint)
            and _digest(destination.working_fingerprint)
        ):
            working = _values(source.working_fingerprint, destination.working_fingerprint)
            if working is Comparison.SAME and any(r.result is not Comparison.SAME for r in rows):
                # Equal aggregates cannot override contradictory or unpaired path
                # evidence, even if all supplied entries were individually readable.
                working = Comparison.UNKNOWN
    # Path-based sort position is itself private. Hidden rows are ordered solely
    # by their public attributes, after all visible rows.
    rows.extend(sorted(hidden, key=lambda r: (r.area.value, r.reason, r.result.value)))
    return ComparisonReport(
        source.observation_id if source else None,
        destination.observation_id if destination else None,
        source.worktree_id == destination.worktree_id if source and destination else None,
        head,
        index_result,
        working,
        tuple(rows),
        tuple(limitations),
    )
