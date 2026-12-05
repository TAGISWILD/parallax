"""Capture completeness (P1 S09; v5 §4 "Capture completeness", §7).

* Coverage is ``CONTIGUOUS`` only with source ids or offsets and no detected
  discontinuity, ``KNOWN_LOSS`` only when a gap record proves loss, otherwise
  ``UNKNOWN`` (the store enforces this).
* Sequential offsets: a jump records a payload-free gap. Duplicates are tolerated.
* The store is writable but a payload fails admission: record a payload-free gap.
* The store itself fails: nothing is written to it. A best-effort marker outside the
  database (no payload, no prompt, only a digest of the session reference) lets the
  next successful write record the loss. If even the marker cannot be written, coverage
  is left as it is, which for id-less adapters is already ``UNKNOWN``; it is never
  upgraded to complete.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from parallax.contracts import clock, ids
from parallax.contracts.adapters import CapabilityManifest
from parallax.contracts.records import CapturedEvent, CaptureGap, Coverage
from parallax.contracts.store import LedgerStore
from parallax.store.limits import INACTIVITY_STALL_S

FAILURE_DIR = "capture-failures"

ADMISSION_REASONS = frozenset(
    {"payload_unparseable", "normalisation_failed", "policy_rejected", "field_type_rejected"}
)


def _marker_path(store_root: Path, adapter: str, session_ref: str) -> Path:
    digest = hashlib.sha256(f"{adapter}\0{session_ref}".encode()).hexdigest()[:32]
    return store_root / FAILURE_DIR / f"{digest}.json"


def note_store_failure(store_root: Path, adapter: str, session_ref: str | None) -> bool:
    """Best effort; returns whether a marker was written. Never raises."""
    if session_ref is None:
        return False
    try:
        path = _marker_path(store_root, adapter, session_ref)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        if path.exists():
            return True
        path.write_text(json.dumps({"at": clock.now(), "adapter": adapter}), encoding="utf-8")
        return True
    except OSError:
        return False


def consume_failure_marker(
    store: LedgerStore, store_root: Path, adapter: str, session_ref: str | None, session_id: str
) -> bool:
    """Turn a pending store-failure marker into a durable gap. Returns True if one was."""
    if session_ref is None:
        return False
    path = _marker_path(store_root, adapter, session_ref)
    # Only a marker that exists is evidence of loss. A blocked or missing marker
    # directory proves nothing (POSIX reports NotADirectoryError, Windows not found).
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}  # the marker exists but is unreadable: the loss is still proven
    since = data.get("at") if isinstance(data.get("at"), str) else None
    store.record_gap(
        CaptureGap(
            ids.new_id(),
            session_id,
            since,
            None,
            "store unavailable during capture; events were not persisted",
            clock.now(),
        )
    )
    with contextlib.suppress(OSError):
        os.remove(path)
    return True


def record_admission_failure(store: LedgerStore, session_id: str, reason: str) -> None:
    """A payload-free gap for an event the store could have held but policy or parsing refused."""
    if reason not in ADMISSION_REASONS:
        reason = "normalisation_failed"
    store.record_gap(CaptureGap(ids.new_id(), session_id, None, None, reason, clock.now()))


def check_offset(store: LedgerStore, event: CapturedEvent) -> CaptureGap | None:
    """For adapters with sequential offsets: record a gap when offsets jump forward."""
    if event.source_offset is None:
        return None
    seen = [e.source_offset for e in store.events(event.session_id) if e.source_offset is not None]
    if not seen:
        return None
    last = max(seen)
    if event.source_offset <= last + 1:
        return None  # next in sequence, a duplicate, or a late arrival filling a hole
    gap = CaptureGap(
        ids.new_id(),
        event.session_id,
        str(last + 1),
        str(event.source_offset - 1),
        "offset discontinuity",
        clock.now(),
    )
    store.record_gap(gap)
    return gap


@dataclass(frozen=True, slots=True)
class CaptureStatus:
    """What P2 renders next to a handoff: coverage, freshness and declared limits."""

    coverage: Coverage
    last_event_at: str | None
    last_checkpoint_at: str | None
    stalled: bool | None  # None when there has never been an event to judge by
    known_omissions: tuple[str, ...]
    gap_count: int


def capture_status(
    store: LedgerStore,
    session_id: str,
    manifest: CapabilityManifest | None,
    *,
    now: str | None = None,
    stall_after_s: int = INACTIVITY_STALL_S,
) -> CaptureStatus:
    coverage, last_event_at, last_checkpoint_at = store.coverage(session_id)
    stalled: bool | None = None
    if last_event_at is not None:
        current = clock.parse_time(now or clock.now())
        stalled = current - clock.parse_time(last_event_at) > timedelta(seconds=stall_after_s)
    omissions = manifest.known_omissions if manifest else ("adapter version not qualified",)
    return CaptureStatus(
        coverage,
        last_event_at,
        last_checkpoint_at,
        stalled,
        omissions,
        len(store.gaps(session_id)),
    )
