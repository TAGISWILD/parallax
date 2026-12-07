"""Hook ingestion (P1 S08): ``ingest_hook(hook_name, payload)``.

Order of work for one hook payload, all local and bounded:

1. Pick the adapter (explicit, or from the payload's shape) and its version. An
   unqualified version captures nothing: the declared fallback is MCP/CLI only.
2. Resolve the *registered* worktree from ``cwd`` and its *explicitly selected* task.
   No registration or no selection: nothing is captured (``parallax status`` says so).
3. Open the store in hook mode; find or open the session by the adapter's own session
   reference. Without a reference events cannot be attributed, so nothing is captured.
4. Turn a pending store-failure marker into a gap, normalise, apply the capture policy,
   detect offset gaps, ingest. Prompt text becomes an ``AMBIGUOUS`` request update,
   with the text itself only when policy allows.
5. Commit a checkpoint when a trigger arrives, with an in-budget observation or a
   queued background one.

Every failure is caught: the agent is never affected. Store failures leave a
payload-free marker so the loss surfaces later; other failures are logged without
payload text.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from parallax.adapters import registry
from parallax.adapters.base import BaseAdapter
from parallax.capture import completeness, identity, notes
from parallax.capture.checkpoints import (
    build_draft,
    observe_for_checkpoint,
    queue_observation,
    should_checkpoint,
    spawn_background_observer,
)
from parallax.capture.log import log_failure
from parallax.capture.policy import (
    PathPolicy,
    apply_policy,
    load_policy,
    load_token_key,
    probe_case_sensitive,
)
from parallax.contracts.notes import NoteSource
from parallax.contracts.policy import CapturePolicy
from parallax.contracts.records import OPEN_TASK_STATES, EventKind, RequestKind, Session
from parallax.contracts.store import ConflictError, StoreError
from parallax.flags import FlagError, load_flags
from parallax.store.limits import HOOK_SCAN_BUDGET_MS
from parallax.store.paths import store_root
from parallax.store.sqlite import SqliteLedgerStore

Status = Literal[
    "captured",
    "unknown_adapter",
    "unqualified",
    "unregistered",
    "no_task",
    "task_closed",
    "no_session_ref",
    "store_error",
    "error",
]

StoreFactory = Callable[[], SqliteLedgerStore]


@dataclass(frozen=True, slots=True)
class IngestResult:
    status: Status
    adapter: str | None = None
    session_id: str | None = None
    stored: int = 0
    duplicates: int = 0
    checkpoint_id: str | None = None
    observation_queued: bool = False


def _cwd(payload: Mapping[str, Any]) -> Path:
    cwd = payload.get("cwd")
    return Path(cwd) if isinstance(cwd, str) and cwd else Path.cwd()


def _notes_enabled(payload: Mapping[str, Any]) -> bool:
    try:
        return load_flags(_cwd(payload)).notes
    except FlagError:
        return False


def _open_store() -> SqliteLedgerStore:
    return SqliteLedgerStore(mode="hook")


def ingest_hook(
    hook_name: str,
    payload: Mapping[str, Any],
    *,
    adapter_name: str | None = None,
    store_factory: StoreFactory = _open_store,
    policy: CapturePolicy | None = None,
    background: bool = True,
    scan_budget_ms: int = HOOK_SCAN_BUDGET_MS,
    notes_enabled: bool | None = None,
) -> IngestResult:
    name = adapter_name or registry.detect(payload)
    if name not in registry.ADAPTERS:
        return IngestResult("unknown_adapter")
    root = store_root()
    adapter = registry.get(name, root if root.is_dir() else None)
    version = adapter.detect_version(payload)
    if adapter.manifest(version) is None:
        return IngestResult("unqualified", name)
    ref = adapter.session_ref(payload)
    try:
        store = store_factory()
    except StoreError as exc:
        completeness.note_store_failure(root, name, ref)
        log_failure(root, f"{hook_name}:open", exc)
        return IngestResult("store_error", name)
    try:
        with store:
            return _ingest(
                store,
                adapter,
                version,
                hook_name,
                payload,
                ref,
                policy or load_policy(_cwd(payload)),
                background,
                scan_budget_ms,
                _notes_enabled(payload) if notes_enabled is None else notes_enabled,
            )
    except StoreError as exc:
        completeness.note_store_failure(store.root, name, ref)
        log_failure(store.root, f"{hook_name}:store", exc)
        return IngestResult("store_error", name)
    except Exception as exc:
        log_failure(store.root, f"{hook_name}:capture", exc)
        return IngestResult("error", name)


def _session(
    store: SqliteLedgerStore,
    adapter: BaseAdapter,
    version: str,
    ref: str,
    task_id: str,
    reg: identity.Registration,
) -> Session | None:
    existing = store.find_session(adapter.name, ref)
    if existing is not None:
        return existing  # events stay in their originating session (v5 §3)
    try:
        return store.open_session(
            task_id, adapter.name, version, ref, reg.worktree.worktree_id, reg.branch, reg.head
        )
    except ConflictError:
        return store.find_session(adapter.name, ref)


def _ingest(
    store: SqliteLedgerStore,
    adapter: BaseAdapter,
    version: str,
    hook_name: str,
    payload: Mapping[str, Any],
    ref: str | None,
    policy: CapturePolicy,
    background: bool,
    scan_budget_ms: int,
    notes_enabled: bool = False,
) -> IngestResult:
    name = adapter.name
    reg = identity.resolve(_cwd(payload), store)
    if reg is None:
        return IngestResult("unregistered", name)
    task_id = identity.selected_task(reg.dirs, store)
    if task_id is None:
        return IngestResult("no_task", name)
    if store.task(task_id).state not in OPEN_TASK_STATES:
        return IngestResult("task_closed", name)
    if ref is None:
        return IngestResult("no_session_ref", name)
    session = _session(store, adapter, version, ref, task_id, reg)
    if session is None:
        return IngestResult("error", name)
    sid = session.session_id
    completeness.consume_failure_marker(store, store.root, name, ref, sid)

    try:
        raw_events = adapter.normalise(hook_name, payload)
    except Exception:
        completeness.record_admission_failure(store, sid, "normalisation_failed")
        return IngestResult("captured", name, sid)

    key = load_token_key(store.root)
    paths = PathPolicy(reg.dirs.toplevel, policy, probe_case_sensitive(reg.dirs.toplevel), key)
    stored = duplicates = 0
    trigger = None
    for raw in raw_events:
        try:
            fields = apply_policy(raw.fields, paths)
        except Exception:
            completeness.record_admission_failure(store, sid, "policy_rejected")
            continue
        event = dataclasses.replace(raw, session_id=sid, fields=fields)
        completeness.check_offset(store, event)
        try:
            outcome = store.ingest(event)
        except TypeError:
            completeness.record_admission_failure(store, sid, "field_type_rejected")
            continue
        if outcome == "stored":
            stored += 1
        else:
            duplicates += 1
            continue
        if event.kind is EventKind.PROMPT_SUBMITTED:
            text = adapter.request_text(hook_name, payload) if policy.store_request_text else None
            store.append_request(session.task_id, RequestKind.AMBIGUOUS, text)
        if should_checkpoint(event, store.coverage(sid)[2]):
            trigger = event

    checkpoint_id = None
    queued = False
    if trigger is not None:
        observation_id = observe_for_checkpoint(store, session, policy, key, scan_budget_ms)
        checkpoint = store.commit_checkpoint(build_draft(store, session, observation_id))
        checkpoint_id = checkpoint.checkpoint_id
        if observation_id is None:
            queued = queue_observation(store.root, sid)
            if queued and background:
                spawn_background_observer(store.root)

    # The working note is optional: it is written after the checkpoint, and none of its
    # failures (including a busy or full store) may affect capture.
    note_text = notes.agent_note_text(hook_name, payload) if notes_enabled else None
    if note_text is not None:
        try:
            notes.NotesStore(store).add(
                session.task_id,
                note_text,
                paths,
                source=NoteSource.AGENT_LAST_MESSAGE,
                author=name,
                session_id=sid,
                hook=hook_name,
            )
        except (StoreError, ValueError) as exc:
            log_failure(store.root, f"{hook_name}:note", exc)  # never the note text
    return IngestResult("captured", name, sid, stored, duplicates, checkpoint_id, queued)
