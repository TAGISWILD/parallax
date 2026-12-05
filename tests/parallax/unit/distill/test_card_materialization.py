from __future__ import annotations

import multiprocessing
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from parallax.cards import budget
from parallax.cards.delivery import deliver
from parallax.cards.publish import preview
from parallax.cards.retrieve import lookup
from parallax.cards.store import SqliteCardStore
from parallax.contracts import clock
from parallax.contracts.cards import CardSource, EditorialState
from parallax.contracts.policy import CapturePolicy
from parallax.contracts.store import ConflictError, NotFoundError, StoreError
from parallax.distill.minimise import CLASSES
from parallax.distill.store import JobStore
from parallax.distill.transport import RecordingTransport
from parallax.distill.worker import Worker
from parallax.store.sqlite import SqliteLedgerStore
from tests.parallax.unit.distill.test_worker import good
from tests.parallax.unit.handoff.test_packet_render import make_world


@pytest.fixture
def staged(tmp_path: Path) -> Iterator[Any]:
    with SqliteLedgerStore(tmp_path / "store") as ledger:
        w = make_world(ledger)
        jobs = JobStore(ledger)
        jobs.grant("fixture", CLASSES)
        cp = w.selection.selected_checkpoint
        assert jobs.admit("fixture", cp.session_id, cp.checkpoint_id, CapturePolicy()) == "queued"
        assert (
            Worker(
                jobs, RecordingTransport("fixture", good(w)), lambda _s: CapturePolicy()
            ).run_once()
            == "draft_staged"
        )
        with ledger.read_connection() as c:
            job = c.execute("SELECT job_id FROM hosted_job").fetchone()[0]
        yield w, jobs, SqliteCardStore(ledger), job


def test_explicit_materialization_is_quarantined_idempotent_and_retains_lineage(
    staged: Any,
) -> None:
    w, jobs, cards, job = staged
    original = jobs.materialize(job, "author", CapturePolicy())
    assert original.source is CardSource.DISTILLED
    assert original.state is EditorialState.DRAFT
    assert original.evidence == original.assumptions == ()
    assert original.source_observation_id is None
    assert cards.is_quarantined(original)
    assert cards.approvals(original.revision_id) == []
    assert lookup(cards, cards.repo_of(original.card_id), "Investigate") == []
    assert not preview(cards, original, "team").publishable
    human = cards.revise(
        original.card_id,
        1,
        source=CardSource.HUMAN,
        conclusion="human review",
        state=EditorialState.CONCLUDED,
    )
    assert jobs.materialize(job, "other author", CapturePolicy()) == original
    assert cards.latest(original.card_id) == human
    jobs.suppress_source(w.selection.selected_checkpoint.session_id)
    with pytest.raises(NotFoundError):
        cards.revision(human.revision_id)
    with pytest.raises(ValueError):
        jobs.materialize(job, "author", CapturePolicy())


@pytest.mark.parametrize("field", ["body", "projection"])
def test_atomic_store_rejects_a_changed_checked_snapshot(staged: Any, field: str) -> None:
    _w, jobs, cards, job = staged
    with jobs.ledger.read_connection() as c:
        body, digest = c.execute(
            "SELECT d.body,p.sha256 FROM distill_draft d JOIN distill_draft_projection p USING(job_id)"
        ).fetchone()
    with pytest.raises(ConflictError):
        cards.materialize_distilled(
            job,
            "author",
            b"{}" if field == "body" else body,
            "b" * 64 if field == "projection" else digest,
        )
    assert jobs.ledger.conn.execute("SELECT COUNT(*) FROM card").fetchone()[0] == 0


def test_legacy_proposal_without_a_worker_digest_is_not_materialized(staged: Any) -> None:
    _w, jobs, _cards, job = staged
    with jobs.ledger.write_transaction() as c:
        c.execute("DELETE FROM distill_draft_projection")
    assert jobs.drafts()
    with pytest.raises(ValueError, match="verifiable"):
        jobs.materialize(job, "author", CapturePolicy())


def test_changed_source_exclusions_refuse_materialization(staged: Any) -> None:
    _w, jobs, _cards, job = staged
    with pytest.raises(ValueError, match="projection"):
        jobs.materialize(job, "author", CapturePolicy(exclude_globs=("tests/**",)))
    assert jobs.ledger.conn.execute("SELECT COUNT(*) FROM card").fetchone()[0] == 0


@pytest.mark.parametrize("operation", ["withdraw", "suppress", "expire"])
def test_invalid_origin_is_unavailable_on_every_card_read(
    staged: Any, operation: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    w, jobs, cards, job = staged
    revision = jobs.materialize(job, "author", CapturePolicy())
    repo = cards.repo_of(revision.card_id)
    if operation == "withdraw":
        jobs.withdraw("fixture")
    elif operation == "suppress":
        jobs.suppress_source(w.selection.selected_checkpoint.session_id)
    else:
        future = clock.format_time(clock.parse_time(clock.now()) + timedelta(hours=25))
        monkeypatch.setattr(clock, "now", lambda: future)
    reads: tuple[Callable[[], object], ...] = (
        lambda: cards.revision(revision.revision_id),
        lambda: cards.latest(revision.card_id),
        lambda: cards.revisions(revision.card_id),
        lambda: cards.repo_of(revision.card_id),
    )
    for read in reads:
        with pytest.raises(NotFoundError):
            read()
    assert cards.is_quarantined(revision)
    assert cards.cards(repo) == []
    assert cards.latest_revisions(repo) == []
    assert cards.text_matches(repo, ["Investigate"], 5) == []
    assert cards.anchor_paths(repo) == {}
    assert cards.candidates(repo, [], ["Investigate"], 5) == []
    with pytest.raises((StoreError, ValueError)):
        jobs.materialize(job, "author", CapturePolicy())
    jobs.drafts()  # Lazy time expiry also physically removes serving rows.
    assert jobs.ledger.conn.execute("SELECT COUNT(*) FROM card_revision").fetchone()[0] == 0


def test_partial_card_write_rolls_back_and_can_be_retried(
    staged: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _w, jobs, cards, job = staged
    original = SqliteCardStore._insert_revision

    def crash(*args: Any, **kw: Any) -> None:
        original(*args, **kw)
        raise RuntimeError("simulate failure after revision and FTS writes")

    with monkeypatch.context() as patch:
        patch.setattr(SqliteCardStore, "_insert_revision", crash)
        with pytest.raises(RuntimeError):
            jobs.materialize(job, "author", CapturePolicy())
    for table in ("card", "card_revision", "card_text", "card_quarantine", "distill_card_origin"):
        assert jobs.ledger.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    revision = jobs.materialize(job, "author", CapturePolicy())
    assert cards.latest(revision.card_id) == revision


def test_purged_delivery_emits_only_content_free_notice_and_preserves_spend(
    staged: Any, tmp_path: Path
) -> None:
    w, jobs, cards, job = staged
    revision = jobs.materialize(job, "author", CapturePolicy())
    attempt = jobs.ledger.session(w.selection.selected_checkpoint.session_id).attempt_id
    before = budget.record(
        jobs.ledger,
        attempt,
        revision.revision_id,
        "fixture:prompt",
        "automatic",
        "entry",
        95,
        "bound",
    )
    repo = cards.repo_of(revision.card_id)
    jobs.withdraw("fixture")
    result = deliver(
        cards,
        repo_id=repo,
        attempt_id=attempt,
        destination="fixture:prompt",
        hook_name="UserPromptSubmit",
        manifest=replace(w.manifest, delivery={"prompt": "yes"}),
        cards_enabled=True,
        query="Investigate",
        paths=[],
        root=tmp_path,
    )
    assert result.notices == (revision.revision_id,)
    assert result.entries == ()
    assert result.text and "no longer available" in result.text
    from parallax.cards.render import reference

    assert reference(revision.card_id, revision.revision_no, revision.revision_id) in result.text
    assert "Investigate" not in result.text
    after = budget.spending(jobs.ledger, attempt)
    assert after.tokens == before.tokens and after.entries == before.entries
    assert after.control_used > 0


def _race(
    root: str, job: str, operation: str, timestamp: str, start: Any, ready: Any, output: Any
) -> None:
    clock.set_clock(lambda: clock.parse_time(timestamp))
    with SqliteLedgerStore(Path(root)) as ledger:
        jobs = JobStore(ledger)
        ready.put(True)
        if not start.wait(15):
            output.put(("error", "barrier timeout"))
            return
        try:
            if operation == "materialize":
                result = jobs.materialize(job, "reviewer", CapturePolicy()).card_id
            elif operation == "withdraw":
                jobs.withdraw("fixture")
                result = "withdrawn"
            else:
                with ledger.read_connection() as c:
                    session = c.execute(
                        "SELECT source_session_id FROM hosted_job WHERE job_id=?", (job,)
                    ).fetchone()[0]
                jobs.suppress_source(session)
                result = "suppressed"
            output.put((operation, result))
        except (StoreError, ValueError):
            output.put((operation, "refused"))


@pytest.mark.parametrize("other", ["materialize", "withdraw", "suppress"])
def test_multiprocess_materialization_races(staged: Any, other: str) -> None:
    _w, jobs, _cards, job = staged
    ctx = multiprocessing.get_context("spawn")
    start, ready, output = ctx.Event(), ctx.Queue(), ctx.Queue()
    processes = [
        ctx.Process(
            target=_race,
            args=(str(jobs.ledger.root), job, action, clock.now(), start, ready, output),
        )
        for action in ("materialize", other)
    ]
    for process in processes:
        process.start()
    try:
        assert ready.get(timeout=15) and ready.get(timeout=15)
        start.set()
        results = [output.get(timeout=15), output.get(timeout=15)]
        for process in processes:
            process.join(15)
            assert process.exitcode == 0
        assert all(kind != "error" for kind, _ in results)
        with jobs.ledger.read_connection() as c:
            count = c.execute("SELECT COUNT(*) FROM card").fetchone()[0]
            assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        if other == "materialize":
            assert count == 1 and results[0][1] == results[1][1] != "refused"
        else:
            assert count == 0
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
            process.join(5)


def test_surviving_conflict_requires_review_and_preserves_exact_choice(staged: Any) -> None:
    from parallax.cards import conflicts

    _w, jobs, cards, job = staged
    first = jobs.materialize(job, "author", CapturePolicy())
    first = cards.revise(
        first.card_id,
        1,
        source=CardSource.HUMAN,
        state=EditorialState.CONCLUDED,
        conclusion="first",
    )
    repo = cards.repo_of(first.card_id)
    survivors = []
    for conclusion in ("second", "third"):
        draft = cards.create(repo, first.question, "human", CardSource.HUMAN, None)
        survivors.append(
            cards.revise(draft.card_id, 1, state=EditorialState.CONCLUDED, conclusion=conclusion)
        )
    conflicts.refresh(cards, repo)
    jobs.withdraw("fixture")
    for revision in survivors:
        assert (
            conflicts.blocking_reason(cards, revision, repo)
            == "conflict requires review after source suppression"
        )
    conflict = conflicts.conflicts(cards, repo)[0]
    conflicts.resolve(
        cards, conflict.conflict_id, survivors[0].revision_id, conflict.scope, "reviewer"
    )
    conflicts.refresh(cards, repo)
    assert len(conflicts.conflicts(cards, repo)) == 1
    assert conflicts.blocking_reason(cards, survivors[0], repo) is None
    assert (
        conflicts.blocking_reason(cards, survivors[1], repo)
        == "not the revision chosen when the conflict was resolved"
    )


def test_expiry_fences_cached_preview_metadata_and_mutations(
    staged: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from parallax.contracts.cards import Applicability

    _w, jobs, cards, job = staged
    draft = jobs.materialize(job, "author", CapturePolicy())
    revision = cards.revise(
        draft.card_id,
        1,
        source=CardSource.HUMAN,
        state=EditorialState.CONCLUDED,
        conclusion="reviewed",
    )
    cards.record_applicability(
        revision.revision_id, None, Applicability.UNKNOWN, [{"limitation": "private canary"}]
    )
    cards.approve(revision.revision_id, "reviewer")
    future = clock.format_time(clock.parse_time(clock.now()) + timedelta(hours=25))
    monkeypatch.setattr(clock, "now", lambda: future)
    operations: tuple[Callable[[], object], ...] = (
        lambda: cards.approvals(revision.revision_id),
        lambda: cards.applicability(revision.revision_id),
        lambda: cards.active_quarantines(revision.card_id),
        lambda: cards.approve(revision.revision_id, "reviewer"),
        lambda: cards.record_applicability(revision.revision_id, None, Applicability.CHECKED, []),
        lambda: cards.revise(revision.card_id, 2, conclusion="changed"),
        lambda: preview(cards, revision, "team"),
    )
    for operation in operations:
        with pytest.raises(NotFoundError):
            operation()
    assert jobs.ledger.conn.execute("SELECT COUNT(*) FROM card_revision").fetchone()[0] == 2


@pytest.mark.parametrize("invalidate", ["expire", "withdraw", "suppress"])
def test_delivery_rechecks_authority_after_tokenization(
    staged: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, invalidate: str
) -> None:
    from types import SimpleNamespace

    w, jobs, cards, job = staged
    initial = jobs.materialize(job, "author", CapturePolicy())
    revision = cards.revise(
        initial.card_id,
        1,
        source=CardSource.HUMAN,
        state=EditorialState.CONCLUDED,
        conclusion="selected content",
    )
    repo = cards.repo_of(revision.card_id)
    attempt = jobs.ledger.session(w.selection.selected_checkpoint.session_id).attempt_id
    before = budget.spending(jobs.ledger, attempt)
    monkeypatch.setattr(
        "parallax.cards.delivery.automatic_candidates",
        lambda *args: [
            (
                SimpleNamespace(revision=revision, checked_at=None),
                SimpleNamespace(result=None, limitations=()),
            )
        ],
    )

    def tokenize(_text: str) -> int:
        if invalidate == "expire":
            future = clock.format_time(clock.parse_time(clock.now()) + timedelta(hours=25))
            monkeypatch.setattr(clock, "now", lambda: future)
        elif invalidate == "withdraw":
            jobs.withdraw("fixture")
        else:
            jobs.suppress_source(w.selection.selected_checkpoint.session_id)
        return 10

    result = deliver(
        cards,
        repo_id=repo,
        attempt_id=attempt,
        destination="fixture:prompt",
        hook_name="UserPromptSubmit",
        manifest=replace(w.manifest, delivery={"prompt": "yes"}),
        cards_enabled=True,
        query="selected",
        paths=[],
        root=tmp_path,
        tokenizer=tokenize,
    )
    assert result.text is None and result.entries == ()
    assert result.skipped == (revision.revision_id,)
    assert budget.spending(jobs.ledger, attempt) == before
    assert budget.delivered(jobs.ledger, attempt, "fixture:prompt") == set()


def _conflict_with_derived_member(staged: Any) -> tuple[Any, Any, Any]:
    from parallax.cards import conflicts

    _w, jobs, cards, job = staged
    first = jobs.materialize(job, "author", CapturePolicy())
    first = cards.revise(
        first.card_id,
        1,
        source=CardSource.HUMAN,
        state=EditorialState.CONCLUDED,
        question="private conflict canary",
        conclusion="first",
    )
    repo = cards.repo_of(first.card_id)
    other = cards.create(repo, first.question, "human", CardSource.HUMAN, None)
    cards.revise(other.card_id, 1, state=EditorialState.CONCLUDED, conclusion="second")
    conflict = conflicts.refresh(cards, repo)[0]
    return first, repo, conflict


def test_conflict_reads_redact_expired_source_before_lazy_purge(
    staged: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from parallax.cards import conflicts

    _w, jobs, cards, _job = staged
    first, repo, conflict = _conflict_with_derived_member(staged)
    future = clock.format_time(clock.parse_time(clock.now()) + timedelta(hours=25))
    monkeypatch.setattr(clock, "now", lambda: future)
    current = conflicts.conflicts(cards, repo)[0]
    assert current.scope == "[source unavailable]"
    assert first.revision_id not in current.members
    assert current.chosen_revision_id is None
    with pytest.raises(StoreError):
        conflicts.resolve(cards, conflict.conflict_id, first.revision_id, current.scope, "reviewer")
    assert jobs.ledger.conn.execute("SELECT COUNT(*) FROM card_revision").fetchone()[0] == 4


def test_conflict_resolution_rechecks_expiry_at_its_final_write(
    staged: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from parallax.cards import conflicts
    from parallax.contracts import ids

    _w, jobs, cards, _job = staged
    first, _repo, conflict = _conflict_with_derived_member(staged)
    real_id = ids.new_id

    def expire_before_insert() -> str:
        value = real_id()
        future = clock.format_time(clock.parse_time(clock.now()) + timedelta(hours=25))
        monkeypatch.setattr(clock, "now", lambda: future)
        return value

    monkeypatch.setattr(ids, "new_id", expire_before_insert)
    with pytest.raises(ConflictError):
        conflicts.resolve(
            cards, conflict.conflict_id, first.revision_id, conflict.scope, "reviewer"
        )
    assert (
        jobs.ledger.conn.execute("SELECT COUNT(*) FROM card_conflict_resolution").fetchone()[0] == 0
    )


def test_correction_matches_a_migrated_v4_receipt(staged: Any, tmp_path: Path) -> None:
    import sqlite3

    from parallax.contracts import ids
    from parallax.store.limits import DB_FILENAME
    from parallax.store.migrate import MIGRATIONS, migrate

    w, _jobs, _cards, _job = staged
    root = tmp_path / "legacy-store"
    root.mkdir(mode=0o700)
    card_id, revision_id = ids.new_id(), ids.new_id()
    with sqlite3.connect(root / DB_FILENAME, isolation_level=None) as c:
        migrate(c, root / "lock", migrations=MIGRATIONS[:4])
        c.execute("PRAGMA foreign_keys=ON")
        c.execute(
            "INSERT INTO repo_registration VALUES ('repo','store','/legacy/.git','repo',NULL,?)",
            (clock.now(),),
        )
        c.execute(
            "INSERT INTO task VALUES ('task','repo','goal','active',0,NULL,NULL,NULL,?)",
            (clock.now(),),
        )
        c.execute("INSERT INTO attempt VALUES ('attempt','task',1,'initial',?)", (clock.now(),))
        c.execute("INSERT INTO card VALUES (?,'repo',?)", (card_id, clock.now()))
        c.execute(
            "INSERT INTO card_revision VALUES (?,?,1,'author','human','private old question',NULL,'draft',NULL,NULL,NULL,?)",
            (revision_id, card_id, clock.now()),
        )
        c.execute(
            "INSERT INTO card_delivery VALUES ('delivery','attempt',?,'fixture:prompt','automatic','entry',99,'bound',?)",
            (revision_id, clock.now()),
        )
    with SqliteLedgerStore(root) as ledger:
        before = budget.spending(ledger, "attempt")
        assert budget.historical_reference(ledger, "attempt", revision_id, "fixture:prompt") == (
            card_id,
            1,
        )
        with ledger.write_transaction() as c:
            c.execute("DELETE FROM card_revision")
            c.execute("DELETE FROM card")
        result = deliver(
            SqliteCardStore(ledger),
            repo_id="repo",
            attempt_id="attempt",
            destination="fixture:prompt",
            hook_name="UserPromptSubmit",
            manifest=replace(w.manifest, delivery={"prompt": "yes"}),
            cards_enabled=True,
            query="private",
            paths=[],
            root=tmp_path,
        )
        assert result.text and f"card {card_id} rev 1 [revision {revision_id}]" in result.text
        assert "private old question" not in result.text
        assert budget.spending(ledger, "attempt").tokens == before.tokens


@pytest.mark.parametrize("offset_ms", [0, 1])
def test_materialization_rechecks_expiry_after_writing_revision(
    staged: Any, monkeypatch: pytest.MonkeyPatch, offset_ms: int
) -> None:
    _w, jobs, _cards, job = staged
    expires = jobs.ledger.conn.execute("SELECT expires_at FROM hosted_job").fetchone()[0]
    late = clock.format_time(clock.parse_time(expires) + timedelta(milliseconds=offset_ms))
    original = SqliteCardStore._insert_revision

    def expire_after_revision(*args: Any, **kwargs: Any) -> None:
        original(*args, **kwargs)
        monkeypatch.setattr(clock, "now", lambda: late)

    monkeypatch.setattr(SqliteCardStore, "_insert_revision", expire_after_revision)
    with pytest.raises(ConflictError):
        jobs.materialize(job, "author", CapturePolicy())
    for table in ("card", "card_revision", "card_text", "card_quarantine", "distill_card_origin"):
        assert jobs.ledger.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    assert jobs.ledger.conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_changed_question_does_not_merge_distinct_scope_into_redacted_set(staged: Any) -> None:
    from parallax.cards import conflicts

    _w, jobs, cards, job = staged
    initial = jobs.materialize(job, "author", CapturePolicy())
    cards.revise(
        initial.card_id,
        1,
        source=CardSource.HUMAN,
        state=EditorialState.CONCLUDED,
        question="original scope",
        conclusion="first",
    )
    repo = cards.repo_of(initial.card_id)
    survivors = []
    for conclusion in ("second", "third"):
        draft = cards.create(repo, "original scope", "human", CardSource.HUMAN, None)
        survivors.append(
            cards.revise(draft.card_id, 1, state=EditorialState.CONCLUDED, conclusion=conclusion)
        )
    original = conflicts.refresh(cards, repo)[0]
    jobs.withdraw("fixture")
    changed = cards.revise(survivors[0].card_id, 2, question="different scope")
    new = cards.create(repo, "different scope", "human", CardSource.HUMAN, None)
    new = cards.revise(
        new.card_id, 1, state=EditorialState.CONCLUDED, conclusion="different conclusion"
    )
    current = conflicts.refresh(cards, repo)
    assert len(current) == 2
    previous = next(c for c in current if c.conflict_id == original.conflict_id)
    assert set(previous.members) == {r.revision_id for r in survivors}
    separate = next(c for c in current if c.conflict_id != original.conflict_id)
    assert separate.scope == "different scope"
    assert set(separate.members) == {changed.revision_id, new.revision_id}
    assert separate.reopens is None
