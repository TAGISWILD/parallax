"""Understanding store contract (proposed v6, roadmap R1). Both stores must pass."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from parallax.contracts import ids
from parallax.contracts.records import RequestKind, Session, TakeoverRequest, TaskState
from parallax.contracts.store import (
    ConflictError,
    InMemoryLedgerStore,
    InvalidRecordError,
    LedgerStore,
)
from parallax.contracts.understanding import (
    MAX_ITEMS,
    MAX_TEXT_CHARS,
    WITHDRAWN_CONTENT,
    ClaimStatus,
    Gap,
    StaleUnderstandingError,
    UnderstandingContent,
    UnderstandingDraft,
    content_from_dict,
    content_to_dict,
    decode_content,
    encode_content,
)
from parallax.store.sqlite import SqliteLedgerStore
from parallax.understanding.store import (
    InMemoryUnderstandingStore,
    SqliteUnderstandingStore,
    UnderstandingStore,
)

FIXTURES = Path(__file__).parents[1] / "fixtures" / "understanding"


def fixture(name: str) -> UnderstandingContent:
    return content_from_dict(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


DISCOVERY = "discovery_r1.json"
CHANGED = "changed_hypothesis_r2.json"


@dataclass
class World:
    ledger: LedgerStore
    store: UnderstandingStore
    task_id: str
    a: Session  # first app (holder)
    b: Session  # second app


def _make(ledger: LedgerStore, store: UnderstandingStore) -> World:
    repo = ledger.register_repo("/tmp/repo/.git", "repo")
    wt = ledger.register_worktree(repo.repo_id, "/tmp/repo", False)
    task, _ = ledger.start_task(repo.repo_id, "fix the 500s")
    a = ledger.open_session(
        task.task_id, "claude_code", "2.1.330", "a", wt.worktree_id, "main", "1" * 40
    )
    b = ledger.open_session(task.task_id, "codex", "26.1013", "b", wt.worktree_id, "main", "1" * 40)
    return World(ledger, store, task.task_id, a, b)


Factory = Callable[[Path], World]


def _memory(_tmp: Path) -> World:
    ledger = InMemoryLedgerStore()
    return _make(ledger, InMemoryUnderstandingStore(ledger))


def _sqlite(tmp: Path) -> World:
    ledger = SqliteLedgerStore(tmp / "store")
    return _make(ledger, SqliteUnderstandingStore(ledger))


@pytest.fixture(params=["memory", "sqlite"])
def world(request: pytest.FixtureRequest, tmp_path: Path) -> World:
    factory: Factory = _memory if request.param == "memory" else _sqlite
    return factory(tmp_path)


def draft(
    session: Session,
    content: UnderstandingContent,
    *,
    parent: str | None = None,
    generation: int = 0,
    request_seq: int = 1,
    understanding_id: str | None = None,
) -> UnderstandingDraft:
    return UnderstandingDraft(
        session_id=session.session_id,
        expected_parent_id=parent,
        expected_generation=generation,
        request_seq=request_seq,
        content=content,
        observed_branch="main",
        observed_head="1" * 40,
        understanding_id=understanding_id,
    )


def handoff_to_b(w: World) -> int:
    task = w.ledger.task(w.task_id)
    tip = w.ledger.checkpoints(w.a.session_id)[-1].checkpoint_id
    result = w.ledger.take_over(
        TakeoverRequest(
            task_id=w.task_id,
            source_session_id=w.a.session_id,
            selected_checkpoint_id=tip,
            expected_source_tip=tip,
            expected_generation=task.holder_generation,
            successor_session_id=w.b.session_id,
            expected_current_checkpoint_id=task.current_checkpoint_id,
        )
    )
    assert result.ok, result
    return result.current_generation


# ---------------------------------------------------------------- fixtures


def test_normal_discovery_then_changed_hypothesis_across_apps(world: World) -> None:
    first = world.store.save(draft(world.a, fixture(DISCOVERY))).record
    assert (first.revision_no, first.parent_id, first.author) == (1, None, "claude_code")
    assert first.holder_generation_at_commit == 0
    # The carrier checkpoint moves the task pointer, so P2 takeover applies unchanged.
    assert world.ledger.task(world.task_id).current_checkpoint_id == first.checkpoint_id

    generation = handoff_to_b(world)
    second = world.store.save(
        draft(world.b, fixture(CHANGED), parent=first.understanding_id, generation=generation)
    ).record
    assert (second.revision_no, second.parent_id, second.author) == (
        2,
        first.understanding_id,
        "codex",
    )

    history = world.store.history(world.task_id)
    assert [h.understanding_id for h in history] == [
        first.understanding_id,
        second.understanding_id,
    ]
    # Both explanations stay visible and attributed; nothing is merged.
    before = {c.text: c.status for c in history[0].content.claims}
    after = {c.text: c.status for c in history[1].content.claims}
    assert before["Only first-page requests are affected"] is ClaimStatus.HYPOTHESIS
    assert after["Only first-page requests are affected"] is ClaimStatus.REFUTED
    assert world.store.latest(world.task_id) == second
    assert history[1].content.approach.rationale is Gap.UNKNOWN  # type: ignore[union-attr]


# ------------------------------------------------------------ stale writes


def _unchanged(world: World, before: int) -> None:
    assert len(world.store.history(world.task_id)) == before


def test_wrong_parent_is_rejected_and_writes_nothing(world: World) -> None:
    first = world.store.save(draft(world.a, fixture(DISCOVERY))).record
    checkpoints = len(world.ledger.checkpoints(world.a.session_id))
    with pytest.raises(StaleUnderstandingError) as exc:
        world.store.save(draft(world.a, fixture(CHANGED), parent=None))
    assert exc.value.reason == "parent_changed"
    assert exc.value.current_parent_id == first.understanding_id
    _unchanged(world, 1)
    assert len(world.ledger.checkpoints(world.a.session_id)) == checkpoints


def test_non_holder_cannot_write(world: World) -> None:
    with pytest.raises(StaleUnderstandingError) as exc:
        world.store.save(draft(world.b, fixture(DISCOVERY)))
    assert exc.value.reason == "not_holder"
    _unchanged(world, 0)


def test_late_old_holder_update_cannot_overwrite_successor(world: World) -> None:
    first = world.store.save(draft(world.a, fixture(DISCOVERY))).record
    generation = handoff_to_b(world)
    with pytest.raises(StaleUnderstandingError) as exc:
        world.store.save(draft(world.a, fixture(CHANGED), parent=first.understanding_id))
    assert exc.value.reason == "not_holder"
    assert exc.value.current_generation == generation
    assert world.store.latest(world.task_id) == first


def test_stale_generation_is_rejected_even_for_the_holder(world: World) -> None:
    first = world.store.save(draft(world.a, fixture(DISCOVERY))).record
    gen1 = handoff_to_b(world)
    # A takes the task back: A is holder again, at a newer generation.
    b_tip = world.store.save(
        draft(world.b, fixture(CHANGED), parent=first.understanding_id, generation=gen1)
    ).record
    task = world.ledger.task(world.task_id)
    back = world.ledger.take_over(
        TakeoverRequest(
            world.task_id,
            world.b.session_id,
            b_tip.checkpoint_id,
            b_tip.checkpoint_id,
            task.holder_generation,
            world.a.session_id,
            task.current_checkpoint_id,
        )
    )
    assert back.ok
    with pytest.raises(StaleUnderstandingError) as exc:
        world.store.save(draft(world.a, fixture(DISCOVERY), parent=b_tip.understanding_id))
    assert exc.value.reason == "generation_changed"


def test_changed_request_is_rejected(world: World) -> None:
    world.ledger.append_request(world.task_id, RequestKind.AMENDMENT, "also fix exports")
    with pytest.raises(StaleUnderstandingError) as exc:
        world.store.save(draft(world.a, fixture(DISCOVERY), request_seq=1))
    assert (exc.value.reason, exc.value.current_request_seq) == ("request_changed", 2)
    assert (
        world.store.save(draft(world.a, fixture(DISCOVERY), request_seq=2)).record.request_seq == 2
    )


def test_closed_task_rejects_writes(world: World) -> None:
    world.ledger.set_task_state(world.task_id, TaskState.COMPLETED)
    with pytest.raises(StaleUnderstandingError) as exc:
        world.store.save(draft(world.a, fixture(DISCOVERY)))
    assert exc.value.reason == "task_closed"


# ------------------------------------------------------------- idempotency


def test_duplicate_save_is_a_safe_retry(world: World) -> None:
    uid = ids.new_id()
    first = world.store.save(draft(world.a, fixture(DISCOVERY), understanding_id=uid))
    again = world.store.save(draft(world.a, fixture(DISCOVERY), understanding_id=uid))
    assert not first.duplicate and again.duplicate
    assert again.record == first.record
    _unchanged(world, 1)
    with pytest.raises(ConflictError):
        world.store.save(draft(world.a, fixture(CHANGED), parent=uid, understanding_id=uid))


# -------------------------------------------------------------- withdrawal


def test_withdrawal_removes_content_and_keeps_the_chain(world: World) -> None:
    first = world.store.save(draft(world.a, fixture(DISCOVERY))).record
    second = world.store.save(
        draft(world.a, fixture(CHANGED), parent=first.understanding_id)
    ).record
    gone = world.store.withdraw(first.understanding_id)
    assert gone.content == WITHDRAWN_CONTENT and gone.withdrawn_at is not None
    assert world.store.withdraw(first.understanding_id) == gone  # idempotent
    history = world.store.history(world.task_id)
    assert history[0] == gone and history[1] == second
    # The chain continues from the latest revision regardless.
    third = world.store.save(
        draft(world.a, fixture(CHANGED), parent=second.understanding_id)
    ).record
    assert third.revision_no == 3


# -------------------------------------------------------------- validation


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: {**d, "summary": "   "},
        lambda d: {**d, "summary": "x" * (MAX_TEXT_CHARS + 1)},
        lambda d: {**d, "uncertainties": ["u"] * (MAX_ITEMS + 1)},
        lambda d: {**d, "surprise": "extra field"},
        lambda d: {**d, "claims": [{"text": "t", "status": "certain"}]},
        lambda d: {**d, "goal": {"gap": "maybe"}},
        lambda d: {**d, "schema_version": 99},
    ],
)
def test_invalid_content_is_rejected(mutate: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
    raw = json.loads((FIXTURES / DISCOVERY).read_text(encoding="utf-8"))
    with pytest.raises(InvalidRecordError):
        content_from_dict(mutate(raw))


def test_explicit_gaps_need_no_filler() -> None:
    content = content_from_dict({"goal": {"gap": "unknown"}, "summary": {"gap": "not_applicable"}})
    assert content.goal is Gap.UNKNOWN and content.summary is Gap.NOT_APPLICABLE
    assert content.next_action is Gap.UNKNOWN
    assert decode_content(encode_content(content)) == content


def test_codec_round_trips_fixtures() -> None:
    for name in (DISCOVERY, CHANGED):
        content = fixture(name)
        assert content_from_dict(content_to_dict(content)) == content


# ------------------------------------------------------------ SQLite only


def test_sqlite_rows_are_immutable_and_undeletable(tmp_path: Path) -> None:
    w = _sqlite(tmp_path)
    assert isinstance(w.ledger, SqliteLedgerStore)
    first = w.store.save(draft(w.a, fixture(DISCOVERY))).record
    with pytest.raises(ConflictError), w.ledger.write_transaction() as conn:
        conn.execute(
            "UPDATE understanding_revision SET author='x' WHERE understanding_id=?",
            (first.understanding_id,),
        )
    with pytest.raises(sqlite3.Error):
        w.ledger.conn.execute(
            "DELETE FROM understanding_revision WHERE understanding_id=?", (first.understanding_id,)
        )


def test_sqlite_trigger_backstops_non_holder_inserts(tmp_path: Path) -> None:
    w = _sqlite(tmp_path)
    assert isinstance(w.ledger, SqliteLedgerStore)
    first = w.store.save(draft(w.a, fixture(DISCOVERY))).record
    forged = replace(first, understanding_id=ids.new_id(), session_id=w.b.session_id)
    with pytest.raises(sqlite3.Error, match="current holder"):
        w.ledger.conn.execute(
            "INSERT INTO understanding_revision VALUES "
            "(?, ?, 2, ?, ?, 'codex', ?, 1, 0, ?, NULL, NULL, '{}', '[]', ?, ?, NULL)",
            (
                forged.understanding_id,
                w.task_id,
                first.understanding_id,
                w.b.session_id,
                w.ledger.checkpoints(w.a.session_id)[-1].checkpoint_id,
                first.worktree_id,
                "sha256:" + "0" * 64,
                first.created_at,
            ),
        )


def test_sqlite_concurrent_saves_from_two_processes_serialise(tmp_path: Path) -> None:
    """Two connections (as two app processes would have) race the same parent:
    exactly one wins, the other is told the parent changed."""
    w = _sqlite(tmp_path)
    first = w.store.save(draft(w.a, fixture(DISCOVERY))).record
    stores = [SqliteUnderstandingStore(SqliteLedgerStore(tmp_path / "store")) for _ in range(2)]
    outcomes: list[str] = []
    barrier = threading.Barrier(2)

    def run(store: SqliteUnderstandingStore) -> None:
        barrier.wait()
        try:
            store.save(draft(w.a, fixture(CHANGED), parent=first.understanding_id))
            outcomes.append("ok")
        except StaleUnderstandingError as exc:
            outcomes.append(exc.reason)

    threads = [threading.Thread(target=run, args=(s,)) for s in stores]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(outcomes) == ["ok", "parent_changed"]
    assert len(w.store.history(w.task_id)) == 2
    for s in stores:
        s.ledger.close()
