"""Bounded descriptive task snapshots. Archives never restore or execute files.

Imports create a fresh local lineage with unverified source provenance. Every
imported checkpoint is legacy/uncertain; importing never revokes another holder.
"""

from __future__ import annotations

import json
import tempfile
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from parallax.contracts import clock, ids
from parallax.contracts.digest import sha256_hex, text_digest
from parallax.contracts.policy import DEFAULT_EXCLUDE_GLOBS, CapturePolicy
from parallax.contracts.records import (
    ActionOutcome,
    EventKind,
    Outcome,
    PlanSnapshot,
    RequestKind,
    TestRun,
)
from parallax.handoff.delivery import _excluded, _exclusions
from parallax.handoff.packet import PacketBuilder
from parallax.handoff.resume import ResumeService
from parallax.ops.backup import backup
from parallax.ops.private import write_new
from parallax.store import codec
from parallax.store.limits import DB_FILENAME
from parallax.store.sqlite import SqliteLedgerStore

MAX_ARCHIVE_BYTES = 8 * 1024 * 1024


def _json(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )


def _document(payload: dict[str, Any]) -> bytes:
    raw = json.dumps(
        {
            "format": "parallax-task-snapshot",
            "version": 1,
            "payload": payload,
            "digest": sha256_hex(_json(payload)),
        },
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    if len(raw) + 1 > MAX_ARCHIVE_BYTES:
        raise ValueError("task archive exceeds 8 MiB; no partial export was produced")
    return raw + b"\n"


def _clean(payload: dict[str, Any], policy: CapturePolicy) -> dict[str, Any]:
    patterns = _exclusions(DEFAULT_EXCLUDE_GLOBS + policy.exclude_globs)

    def allowed(value: object) -> bool:
        return not _excluded(_json(value).decode("utf-8"), patterns)

    # Roundtrip gives an independent plain-JSON projection, not an alias into an
    # imported document. Blocks are discarded before computing the archive hash.
    clean: dict[str, Any] = json.loads(_json(payload))
    if not allowed(clean["goal"]):
        clean["goal"] = None
    for request in clean["requests"]:
        if not allowed(request["text"]):
            request["text"] = None
    for record in [clean["selected"], *clean["history"]]:
        if record["plan"] is not None and not allowed(record["plan"]):
            record["plan"] = None
        record["actions"] = [a for a in record["actions"] if allowed(a)]
    return clean


def export_task(store: SqliteLedgerStore, task_id: str, policy: CapturePolicy) -> bytes:
    # Store methods own their read transactions. A private online snapshot avoids
    # nesting those transactions and gives one consistent export under concurrent
    # writers without keeping a long-lived reader on the source WAL.
    with tempfile.TemporaryDirectory(prefix="export-", dir=store.root) as directory:
        root = Path(directory)
        backup(store, root / DB_FILENAME)
        with SqliteLedgerStore(root, read_only=True) as snapshot:
            return _export_snapshot(snapshot, task_id, policy)


def _export_snapshot(store: SqliteLedgerStore, task_id: str, policy: CapturePolicy) -> bytes:
    task = store.task(task_id)
    selection = ResumeService(store).select(task_id) if task.current_checkpoint_id else None
    packet = PacketBuilder(store).build(selection, None) if selection else None
    history = []
    for session in store.sessions(task_id):
        for checkpoint in store.checkpoints(session.session_id):
            history.append(
                {
                    "session_id": session.session_id,
                    "checkpoint_id": checkpoint.checkpoint_id,
                    "seq": checkpoint.seq,
                    "plan": asdict(checkpoint.plan) if checkpoint.plan else None,
                    "actions": json.loads(codec.encode_actions(checkpoint.actions)),
                }
            )
            if len(history) > 10_000:
                raise ValueError("task has more than 10000 checkpoints; export refused")
    payload = {
        "source": {
            "store_id": store.store_id,
            "task_id": task.task_id,
            "checkpoint_id": selection.selected_checkpoint.checkpoint_id if selection else None,
        },
        "goal": task.initial_goal,
        "requests": [
            {
                "seq": r.seq,
                "kind": r.kind.value,
                "text": r.text,
                "recorded_at": r.recorded_at,
            }
            for r in store.requests(task_id)
        ],
        "selected": {
            "request_seq": selection.selected_checkpoint.request_seq
            if selection
            else len(store.requests(task_id)),
            "plan": asdict(packet.plan) if packet and packet.plan else None,
            "actions": json.loads(
                codec.encode_actions(tuple(a.action for a in packet.actions) if packet else ())
            ),
        },
        "history": history,
    }
    return _document(_clean(payload, policy))


def _keys(value: Any, keys: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError("invalid archive object fields")
    return value


def _text(value: Any, nullable: bool = False) -> str | None:
    if value is None and nullable:
        return None
    if not isinstance(value, str):
        raise ValueError("archive text must be a string")
    return value


def _id(value: Any) -> str:
    if not isinstance(value, str) or len(value) != 36 or not ids.is_id(value):
        raise ValueError("invalid archive identifier")
    return value


def _plan(value: Any) -> PlanSnapshot | None:
    if value is None:
        return None
    row = _keys(value, {"source", "captured_at", "items"})
    if not isinstance(row["source"], str) or not isinstance(row["captured_at"], str):
        raise ValueError("invalid archive plan metadata")
    clock.parse_time(row["captured_at"])
    if not isinstance(row["items"], list) or not all(
        isinstance(i, list) and len(i) == 2 and all(isinstance(s, str) for s in i)
        for i in row["items"]
    ):
        raise ValueError("invalid archive plan items")
    return PlanSnapshot(row["source"], row["captured_at"], tuple(tuple(i) for i in row["items"]))


def _actions(value: Any) -> tuple[ActionOutcome, ...]:
    if not isinstance(value, list):
        raise ValueError("invalid archive actions")
    actions = []
    for row in value:
        row = _keys(row, {"kind", "target", "outcome", "test"})
        target = _text(row["target"], True)
        test = None
        if row["test"] is not None:
            t = _keys(
                row["test"],
                {
                    "command_digest",
                    "program",
                    "scope",
                    "environment_summary",
                    "outcome",
                    "exit_code",
                    "observation_id",
                },
            )
            if not all(
                isinstance(t[k], str) for k in ("command_digest", "program", "environment_summary")
            ):
                raise ValueError("invalid archive test metadata")
            if t["exit_code"] is not None and (
                not isinstance(t["exit_code"], int) or isinstance(t["exit_code"], bool)
            ):
                raise ValueError("invalid archive exit code")
            if t["observation_id"] is not None:
                _id(t["observation_id"])
            test = TestRun(
                t["command_digest"],
                t["program"],
                _text(t["scope"], True),
                t["environment_summary"],
                Outcome(t["outcome"]),
                t["exit_code"],
                t["observation_id"],
            )
        actions.append(ActionOutcome(EventKind(row["kind"]), target, Outcome(row["outcome"]), test))
    return tuple(actions)


def _parse(raw: bytes) -> dict[str, Any]:
    if len(raw) > MAX_ARCHIVE_BYTES:
        raise ValueError("task archive exceeds 8 MiB")
    try:
        doc = _keys(json.loads(raw), {"format", "version", "payload", "digest"})
        if (
            doc["format"] != "parallax-task-snapshot"
            or type(doc["version"]) is not int
            or doc["version"] != 1
        ):
            raise ValueError("unsupported task archive version")
        p = _keys(doc["payload"], {"source", "goal", "requests", "selected", "history"})
        if doc["digest"] != sha256_hex(_json(p)):
            raise ValueError("task archive checksum mismatch (checksums are not authentication)")
        source = _keys(p["source"], {"store_id", "task_id", "checkpoint_id"})
        for key, value in source.items():
            if key != "checkpoint_id" or value is not None:
                _id(value)
        _text(p["goal"], True)
        if not isinstance(p["requests"], list) or not p["requests"] or len(p["requests"]) > 10_000:
            raise ValueError("invalid archive request history")
        for seq, request in enumerate(p["requests"], 1):
            r = _keys(request, {"seq", "kind", "text", "recorded_at"})
            if (
                type(r["seq"]) is not int
                or r["seq"] != seq
                or (RequestKind(r["kind"]) is RequestKind.INITIAL) != (seq == 1)
            ):
                raise ValueError("invalid archive request sequence")
            _text(r["text"], True)
            if not isinstance(r["recorded_at"], str):
                raise ValueError("invalid archive timestamp")
            clock.parse_time(r["recorded_at"])
        selected = _keys(p["selected"], {"request_seq", "plan", "actions"})
        if type(selected["request_seq"]) is not int or not 1 <= selected["request_seq"] <= len(
            p["requests"]
        ):
            raise ValueError("invalid archive selected request revision")
        _plan(selected["plan"])
        _actions(selected["actions"])
        if not isinstance(p["history"], list) or len(p["history"]) > 10_000:
            raise ValueError("invalid archive checkpoint history")
        for record in p["history"]:
            r = _keys(record, {"session_id", "checkpoint_id", "seq", "plan", "actions"})
            _id(r["session_id"])
            _id(r["checkpoint_id"])
            if type(r["seq"]) is not int or r["seq"] < 1:
                raise ValueError("invalid archive checkpoint sequence")
            _plan(r["plan"])
            _actions(r["actions"])
        return p
    except (TypeError, KeyError, RecursionError, UnicodeError) as exc:
        raise ValueError("invalid task archive") from exc


def import_task(
    store: SqliteLedgerStore, raw: bytes, repo_id: str, worktree_id: str, policy: CapturePolicy
) -> str:
    payload = _clean(_parse(raw), policy)
    if store.worktree(worktree_id).repo_id != repo_id:
        raise ValueError("import worktree belongs to another repository")
    store.repo(repo_id)
    source = payload["source"]
    task_id, parent_id, attempt_id, parent_attempt, session_id, checkpoint_id = (
        ids.new_id() for _ in range(6)
    )
    now = clock.now()
    plan = _plan(payload["selected"]["plan"])
    actions = _actions(payload["selected"]["actions"])
    # Never bind a foreign snapshot ID to an observation in this local store.
    actions = tuple(
        replace(
            a,
            test=replace(
                a.test,
                observation_id=None,
                environment_summary=f"Unverified import from {source['store_id']}/{source['task_id']}; source snapshot {a.test.observation_id or 'unknown'}; {a.test.environment_summary}",
            )
            if a.test
            else None,
        )
        for a in actions
    )
    archive = store.root.resolve() / "imports" / f"{task_id}.pxl"
    write_new(archive, _document(payload))
    try:
        with store.write_transaction() as conn:
            # A fresh abandoned provenance stub avoids both a foreign-key failure
            # and trusting an archive's claim to be an existing local parent task.
            for tid, aid, goal, state, parent in (
                (
                    parent_id,
                    parent_attempt,
                    "Unverified imported source lineage",
                    "abandoned",
                    None,
                ),
                (
                    task_id,
                    attempt_id,
                    payload["goal"] or "Imported task (goal withheld)",
                    "active",
                    parent_id,
                ),
            ):
                conn.execute(
                    "INSERT INTO task VALUES (?, ?, ?, ?, 0, NULL, NULL, ?, ?)",
                    (tid, repo_id, goal, state, parent, now),
                )
                conn.execute(
                    "INSERT INTO attempt VALUES (?, ?, 1, ?, ?)", (aid, tid, "initial", now)
                )
            conn.execute(
                "INSERT INTO request_update VALUES (?, 1, ?, ?, ?, ?)",
                (
                    parent_id,
                    "initial",
                    "Unverified imported source lineage",
                    text_digest("Unverified imported source lineage"),
                    now,
                ),
            )
            for request in payload["requests"]:
                conn.execute(
                    "INSERT INTO request_update VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        task_id,
                        request["seq"],
                        request["kind"],
                        request["text"],
                        text_digest(request["text"]),
                        request["recorded_at"],
                    ),
                )
            ref = f"import:{source['store_id']}:{source['task_id']}:{task_id}"
            conn.execute(
                "INSERT INTO session VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?)",
                (session_id, task_id, attempt_id, "import", "1", ref, worktree_id, now, now),
            )
            conn.execute(
                "INSERT INTO session_capture_state VALUES (?, ?, NULL, NULL, ?)",
                (session_id, "unknown", now),
            )
            conn.execute(
                "INSERT INTO checkpoint (checkpoint_id,session_id,seq,source_first,source_last,request_seq,plan_json,actions_json,coverage,observation_id,committed_at,holder_generation_at_commit,holder_session_id_at_commit) VALUES (?, ?, 1, NULL, NULL, ?, ?, ?, ?, NULL, ?, NULL, NULL)",
                (
                    checkpoint_id,
                    session_id,
                    payload["selected"]["request_seq"],
                    codec.encode_plan(plan),
                    codec.encode_actions(actions),
                    "unknown",
                    now,
                ),
            )
            conn.execute(
                "UPDATE task SET current_checkpoint_id=? WHERE task_id=?", (checkpoint_id, task_id)
            )
    except BaseException:
        archive.unlink(missing_ok=True)
        raise
    return task_id
