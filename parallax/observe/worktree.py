"""Worktree observation (P1 S10; v5 §4 "Worktree isolation and observation").

Git plumbing only: ``rev-parse HEAD``, ``ls-files -s -z`` (index fingerprint) and
``status --porcelain=v2 -z --untracked-files=all``, plus content digests of changed and
untracked files (working fingerprint).

* Staged, unstaged and untracked are separate areas; index and working fingerprints
  are independent.
* HEAD and the index fingerprint are read before and after the scan. If either moved,
  or a file changed while it was read, the scan retries within the budget, then
  reports ``UNSTABLE``. If the budget runs out mid-scan the result is ``PARTIAL`` with
  an omission count. A sequence of reads is never presented as an atomic snapshot.
* Excluded entries are never read; their paths become tokens when policy hides them.
  Unreadable, missing, oversized, unstable and unsupported entries (submodules,
  special files, symlinks leaving the root, nested repositories) stay distinct.
* ``GIT_OPTIONAL_LOCKS=0``: observing never rewrites the index.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from parallax.capture.policy import PathPolicy, probe_case_sensitive
from parallax.contracts import clock, ids
from parallax.contracts.policy import CapturePolicy
from parallax.contracts.records import (
    Area,
    EntryStatus,
    FsStability,
    ObservedEntry,
    Worktree,
    WorktreeObservation,
)
from parallax.observe.git import GitError, run_git

ScanHook = Callable[[int], None]
_ZERO_OID = frozenset({"0" * 40, "0" * 64})


class _OutOfBudget(Exception):
    pass


@dataclass
class _Clock:
    deadline: float

    def remaining(self) -> float:
        return self.deadline - time.monotonic()

    def check(self) -> None:
        if self.remaining() <= 0:
            raise _OutOfBudget

    def git(self, root: Path, *args: str) -> bytes:
        self.check()
        try:
            return run_git(root, *args, timeout=max(self.remaining(), 0.001))
        except GitError as exc:
            if self.remaining() <= 0:
                raise _OutOfBudget from exc
            raise


@dataclass
class _Scan:
    entries: list[ObservedEntry] = field(default_factory=list)
    omitted: int = 0
    partial: bool = False
    unstable: bool = False


def _sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _head(clock_: _Clock, root: Path) -> str | None:
    try:
        return clock_.git(root, "rev-parse", "--verify", "-q", "HEAD").decode().strip() or None
    except GitError:
        return None  # unborn branch


def _index_fingerprint(clock_: _Clock, root: Path) -> str:
    return _sha256(clock_.git(root, "ls-files", "-s", "-z"))


@dataclass(frozen=True, slots=True)
class _Change:
    kind: str  # "1", "2", "u", "?"
    xy: str
    submodule: bool
    index_oid: str | None
    path: str


def _parse_status(raw: bytes) -> list[_Change]:
    records = raw.decode("utf-8", "surrogateescape").split("\0")
    changes: list[_Change] = []
    i = 0
    while i < len(records):
        record = records[i]
        i += 1
        if not record:
            continue
        kind = record[0]
        if kind == "?":
            changes.append(_Change("?", "??", False, None, record[2:]))
        elif kind == "1":
            parts = record.split(" ", 8)
            changes.append(_Change("1", parts[1], parts[2][0] == "S", parts[7], parts[8]))
        elif kind == "2":
            parts = record.split(" ", 9)
            changes.append(_Change("2", parts[1], parts[2][0] == "S", parts[7], parts[9]))
            i += 1  # the original path record of a rename/copy
        elif kind == "u":
            parts = record.split(" ", 10)
            changes.append(_Change("u", parts[1], parts[2][0] == "S", None, parts[10]))
    return changes


class _Observer:
    def __init__(self, root: Path, paths: PathPolicy, policy: CapturePolicy) -> None:
        self.root = root
        self.real_root = os.path.realpath(root)
        self.paths = paths
        self.policy = policy

    def _entry(
        self, rel: str, area: Area, status: EntryStatus, digest: str | None, size: int | None
    ) -> ObservedEntry:
        return ObservedEntry(rel, None, area, status, digest, size)

    def excluded(self, rel: str, area: Area) -> ObservedEntry | None:
        if not self.paths.is_excluded(rel):
            return None
        if self.policy.hide_excluded_paths:
            return ObservedEntry(
                None, self.paths.token(rel), area, EntryStatus.EXCLUDED, None, None
            )
        return ObservedEntry(rel, None, area, EntryStatus.EXCLUDED, None, None)

    def staged(self, change: _Change) -> ObservedEntry:
        rel = change.path
        if (hidden := self.excluded(rel, Area.STAGED)) is not None:
            return hidden
        if change.submodule or change.kind == "u":
            return self._entry(rel, Area.STAGED, EntryStatus.UNSUPPORTED, None, None)
        if change.xy[0] == "D" or change.index_oid in _ZERO_OID or change.index_oid is None:
            return self._entry(rel, Area.STAGED, EntryStatus.MISSING, None, None)
        return self._entry(rel, Area.STAGED, EntryStatus.INCLUDED, f"git:{change.index_oid}", None)

    def working(self, rel: str, area: Area, *, submodule: bool = False) -> ObservedEntry:
        if (hidden := self.excluded(rel.rstrip("/"), area)) is not None:
            return hidden
        if submodule or rel.endswith("/"):
            return self._entry(rel.rstrip("/"), area, EntryStatus.UNSUPPORTED, None, None)
        full = self.root / rel
        try:
            before = os.lstat(full)
        except FileNotFoundError:
            return self._entry(rel, area, EntryStatus.MISSING, None, None)
        except OSError:
            return self._entry(rel, area, EntryStatus.UNREADABLE, None, None)
        if stat.S_ISLNK(before.st_mode):
            return self._symlink(rel, area, full)
        if not stat.S_ISREG(before.st_mode):
            return self._entry(rel, area, EntryStatus.UNSUPPORTED, None, None)
        if before.st_size > self.policy.max_entry_bytes:
            return self._entry(rel, area, EntryStatus.OVERSIZED, None, before.st_size)
        try:
            with open(full, "rb") as fh:
                data = fh.read(self.policy.max_entry_bytes + 1)
            after = os.lstat(full)
        except FileNotFoundError:
            return self._entry(rel, area, EntryStatus.UNSTABLE, None, None)
        except OSError:
            return self._entry(rel, area, EntryStatus.UNREADABLE, None, None)
        if (
            after.st_size != before.st_size
            or after.st_mtime_ns != before.st_mtime_ns
            or len(data) != before.st_size
        ):
            return self._entry(rel, area, EntryStatus.UNSTABLE, None, None)
        return self._entry(rel, area, EntryStatus.INCLUDED, _sha256(data), len(data))

    def _symlink(self, rel: str, area: Area, full: Path) -> ObservedEntry:
        try:
            target = os.readlink(full)
        except OSError:
            return self._entry(rel, area, EntryStatus.UNREADABLE, None, None)
        resolved = os.path.realpath(full)
        inside = resolved == self.real_root or resolved.startswith(self.real_root + os.sep)
        if not inside:
            return self._entry(rel, area, EntryStatus.UNSUPPORTED, None, None)
        data = target.encode("utf-8", "surrogateescape")
        return self._entry(rel, area, EntryStatus.INCLUDED, _sha256(data), len(data))


def _working_fingerprint(entries: list[ObservedEntry]) -> str:
    rows = sorted(
        (e.area.value, e.path or e.path_token or "", e.status.value, e.digest or "")
        for e in entries
        if e.area is not Area.STAGED
    )
    return _sha256(json.dumps(rows, separators=(",", ":")).encode("utf-8"))


def _scan(observer: _Observer, changes: list[_Change], clock_: _Clock) -> _Scan:
    scan = _Scan()
    for n, change in enumerate(changes):
        if clock_.remaining() <= 0:
            scan.partial = True
            scan.omitted = len(changes) - n
            break
        if change.kind == "?":
            scan.entries.append(observer.working(change.path, Area.UNTRACKED))
            continue
        if change.xy[0] != ".":
            scan.entries.append(observer.staged(change))
        if change.xy[1] != ".":
            scan.entries.append(
                observer.working(change.path, Area.UNSTAGED, submodule=change.submodule)
            )
    scan.unstable = any(e.status is EntryStatus.UNSTABLE for e in scan.entries)
    return scan


def _unavailable(worktree_id: str, started_at: str) -> WorktreeObservation:
    return WorktreeObservation(
        ids.new_id(),
        worktree_id,
        started_at,
        clock.now(),
        None,
        None,
        None,
        None,
        (),
        FsStability.UNAVAILABLE,
        0,
    )


def observe_worktree(
    worktree: Worktree,
    policy: CapturePolicy,
    budget_ms: int | None = None,
    *,
    token_key: bytes,
    root: Path | None = None,
    on_scan: ScanHook | None = None,
) -> WorktreeObservation:
    """Observe ``worktree`` (at ``root`` or its last seen path) within ``budget_ms``.

    ``on_scan(attempt)`` runs between the first HEAD/index read and the status scan;
    tests use it to change the worktree mid-observation.
    """
    budget = policy.scan_budget_ms if budget_ms is None else budget_ms
    clock_ = _Clock(time.monotonic() + budget / 1000)
    started_at = clock.now()
    path = root or Path(worktree.last_seen_path)
    if not path.is_dir():
        return _unavailable(worktree.worktree_id, started_at)
    paths = PathPolicy(path, policy, probe_case_sensitive(path), token_key)
    observer = _Observer(path, paths, policy)

    head_start: str | None = None
    index_start: str | None = None
    head_end: str | None = None
    index_end: str | None = None
    scan = _Scan()
    # The last attempt that scanned every entry (and its HEAD reads). When a retry
    # runs out of budget we report that scan, labelled UNSTABLE, rather than a
    # fragment of the interrupted retry.
    complete: tuple[_Scan, str | None, str | None, str | None, str | None] | None = None
    stability = FsStability.UNSTABLE
    attempt = 0
    try:
        while True:
            attempt += 1
            head_start = _head(clock_, path)
            index_start = _index_fingerprint(clock_, path)
            if on_scan is not None:
                on_scan(attempt)
            status = clock_.git(
                path,
                "status",
                "--porcelain=v2",
                "-z",
                "--untracked-files=all",
                "--ignore-submodules=none",
            )
            scan = _scan(observer, _parse_status(status), clock_)
            if scan.partial:
                # A retry means an earlier attempt already saw the worktree move.
                stability = FsStability.PARTIAL if attempt == 1 else FsStability.UNSTABLE
                break
            head_end = _head(clock_, path)
            index_end = _index_fingerprint(clock_, path)
            complete = (scan, head_start, head_end, index_start, index_end)
            if head_end == head_start and index_end == index_start and not scan.unstable:
                stability = FsStability.STABLE
                break
            if clock_.remaining() <= 0:
                stability = FsStability.UNSTABLE
                break
    except _OutOfBudget:
        if attempt == 1 and not scan.entries and index_start is None:
            return _unavailable(worktree.worktree_id, started_at)
        # A previous attempt saw movement, or this one ran out mid-way.
        stability = FsStability.PARTIAL if attempt == 1 else FsStability.UNSTABLE
    except GitError:
        return _unavailable(worktree.worktree_id, started_at)
    if stability is FsStability.UNSTABLE and complete is not None and complete[0] is not scan:
        scan, head_start, head_end, index_start, index_end = complete

    index_fp = index_end if stability is FsStability.STABLE else None
    return WorktreeObservation(
        observation_id=ids.new_id(),
        worktree_id=worktree.worktree_id,
        started_at=started_at,
        ended_at=clock.now(),
        head_start=head_start,
        head_end=head_end,
        index_fingerprint=index_fp or index_start,
        working_fingerprint=_working_fingerprint(scan.entries)
        if stability is FsStability.STABLE
        else None,
        entries=tuple(scan.entries),
        stability=stability,
        omitted_count=scan.omitted,
    )
