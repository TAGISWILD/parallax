from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from parallax.cards.store import SqliteCardStore
from parallax.cli import app
from parallax.contracts.policy import CapturePolicy
from parallax.contracts.records import EventKind
from parallax.distill.minimise import CLASSES, encode
from parallax.distill.policy import source_policy
from parallax.distill.store import JobStore
from parallax.distill.transport import RecordingTransport
from parallax.distill.worker import Worker
from tests.parallax.acceptance.conftest import Capture
from tests.parallax.acceptance.test_b2_source_exclusions import checkpoint


@pytest.mark.parametrize("mutation", ["unchanged", "exclude", "malformed", "disabled", "missing"])
def test_explicit_cli_materialization_rechecks_registered_source(
    capture: Capture, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mutation: str
) -> None:
    monkeypatch.setenv("PARALLAX", "1")
    monkeypatch.setenv("PARALLAX_DISTILL", "1")
    other = tmp_path / "worker"
    capture.repo.git("worktree", "add", "-b", "worker", str(other))
    config = capture.repo.path / "pyproject.toml"
    config.write_text("[tool.prism]\nparallax_exclude=[]\n")
    with capture.store() as ledger:
        cp = checkpoint(capture, ledger, EventKind.FILE_EDITED, "src/private.py", CapturePolicy())
        jobs = JobStore(ledger)
        jobs.grant("fixture", CLASSES)
        assert (
            jobs.admit(
                "fixture", cp.session_id, cp.checkpoint_id, source_policy(ledger, cp.session_id)
            )
            == "queued"
        )
        raw = encode(
            {
                "question": "What next?",
                "proposed_conclusion": "Investigate recorded outcomes.",
                "rejected_options": [],
                "evidence_refs": [cp.checkpoint_id],
            }
        )
        assert (
            Worker(
                jobs,
                RecordingTransport("fixture", raw),
                lambda session: source_policy(ledger, session),
            ).run_once()
            == "draft_staged"
        )
        with ledger.read_connection() as c:
            job = c.execute("SELECT job_id FROM hosted_job").fetchone()[0]
        if mutation == "exclude":
            config.write_text('[tool.prism]\nparallax_exclude=["src/private.py"]\n')
        elif mutation == "malformed":
            config.write_text("[tool.prism\n")
        elif mutation == "disabled":
            monkeypatch.setenv("PARALLAX_DISTILL", "0")
        elif mutation == "missing":
            capture.repo.path.rename(tmp_path / "source-moved")
        command = [
            "--cwd",
            str(other),
            "distill",
            "materialize",
            "--job",
            job,
            "--author",
            "reviewer",
        ]
        result = CliRunner().invoke(app, command)
        if mutation == "unchanged":
            assert result.exit_code == 0, result.output
            first = json.loads(result.stdout)
            assert first["state"] == "quarantined_draft"
            assert "Source deadline:" in result.stderr
            with ledger.read_connection() as c:
                expires = c.execute("SELECT expires_at FROM hosted_job").fetchone()[0]
            assert expires in result.stderr
            assert first["source_expires_at"] == expires
            again = CliRunner().invoke(app, command)
            assert again.exit_code == 0, again.output
            assert json.loads(again.stdout) == first
            card = SqliteCardStore(ledger).latest(first["card_id"])
            assert card.task_id == ledger.session(cp.session_id).task_id
            assert SqliteCardStore(ledger).is_quarantined(card)
            for action in ("revise", "conclude"):
                edited = CliRunner().invoke(
                    app,
                    [
                        "card",
                        "--cwd",
                        str(capture.repo.path),
                        action,
                        card.card_id,
                        "--conclusion",
                        action,
                    ],
                )
                assert edited.exit_code == 0, edited.output
                assert expires in edited.stderr
                assert "does not extend" in edited.stderr
                assert json.loads(edited.stdout)["source_expires_at"] == expires
        else:
            assert result.exit_code == 2, result.output
            assert ledger.conn.execute("SELECT COUNT(*) FROM card").fetchone()[0] == 0


def test_cli_reresolution_survives_its_automatic_refresh(
    capture: Capture, monkeypatch: pytest.MonkeyPatch
) -> None:
    from parallax.cards import conflicts
    from parallax.contracts.cards import CardSource, EditorialState

    monkeypatch.setenv("PARALLAX", "1")
    with capture.store() as ledger:
        cp = checkpoint(capture, ledger, EventKind.FILE_EDITED, "src/private.py", CapturePolicy())
        jobs = JobStore(ledger)
        jobs.grant("fixture", CLASSES)
        jobs.admit("fixture", cp.session_id, cp.checkpoint_id, CapturePolicy())
        raw = encode(
            {
                "question": "which approach",
                "proposed_conclusion": "first",
                "rejected_options": [],
                "evidence_refs": [cp.checkpoint_id],
            }
        )
        Worker(
            jobs, RecordingTransport("fixture", raw), lambda _session: CapturePolicy()
        ).run_once()
        job = ledger.conn.execute("SELECT job_id FROM hosted_job").fetchone()[0]
        cards = SqliteCardStore(ledger)
        draft = jobs.materialize(job, "author", CapturePolicy())
        cards.revise(draft.card_id, 1, source=CardSource.HUMAN, state=EditorialState.CONCLUDED)
        repo = cards.repo_of(draft.card_id)
        survivors = []
        for conclusion in ("second", "third"):
            other = cards.create(repo, draft.question, "human", CardSource.HUMAN, None)
            survivors.append(
                cards.revise(
                    other.card_id, 1, conclusion=conclusion, state=EditorialState.CONCLUDED
                )
            )
        conflicts.refresh(cards, repo)
        jobs.withdraw("fixture")
        conflict = conflicts.conflicts(cards, repo)[0]
        result = CliRunner().invoke(
            app,
            [
                "card",
                "--cwd",
                str(capture.repo.path),
                "resolve",
                conflict.conflict_id,
                "--choose",
                survivors[0].revision_id,
                "--scope",
                conflict.scope,
            ],
        )
        assert result.exit_code == 0, result.output
        rows = json.loads(result.stdout)
        assert len(rows) == 1 and rows[0]["resolved"]
        assert conflicts.blocking_reason(cards, survivors[0], repo) is None
        assert (
            conflicts.blocking_reason(cards, survivors[1], repo)
            == "not the revision chosen when the conflict was resolved"
        )
