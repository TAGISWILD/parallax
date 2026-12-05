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
            again = CliRunner().invoke(app, command)
            assert again.exit_code == 0, again.output
            assert json.loads(again.stdout) == first
            card = SqliteCardStore(ledger).latest(first["card_id"])
            assert card.task_id == ledger.session(cp.session_id).task_id
            assert SqliteCardStore(ledger).is_quarantined(card)
        else:
            assert result.exit_code == 2, result.output
            assert ledger.conn.execute("SELECT COUNT(*) FROM card").fetchone()[0] == 0
