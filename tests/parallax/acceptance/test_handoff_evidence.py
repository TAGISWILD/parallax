"""Task-scoped handoff retrieval: recovery, boundary, permission and budget cases."""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from parallax.capture import identity
from parallax.capture.notes import add_explicit
from parallax.cli import app as cli_app
from parallax.handoff.delivery import Destination, Field
from parallax.store.sqlite import SqliteLedgerStore
from parallax.understanding import evidence
from parallax.understanding.mcp_server import host_from
from parallax.understanding.retrieval import (
    BUDGET_BYTES,
    EVIDENCE_FIELDS,
    HandoffEvidence,
    tokens,
)
from parallax.understanding.service import UnderstandingService, grant_approval
from parallax.understanding.store import SqliteUnderstandingStore
from tests.parallax.acceptance.conftest import Capture
from tests.parallax.unit.understanding.test_mcp_continuity import App

CODEX = Destination("codex", "openai", "mcp", "26.1013")
TEST_FILE = "tests/test_redirect.py"
THREAD = {"CODEX_THREAD_ID": "successor-thread"}  # a host identity that survives restarts


@pytest.fixture(autouse=True)
def _enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PARALLAX", "1")


def _edit(capture: Capture, rel: str, session: str = "cc-session-1") -> None:
    capture.repo.write(rel, f"# {rel}\n")
    capture.hook(
        "PostToolUse",
        session,
        tool_name="Edit",
        tool_input={"file_path": str(capture.repo.path / rel)},
    )


def _test_run(
    capture: Capture,
    *,
    failed: bool = True,
    scope: str = TEST_FILE,
    session: str = "cc-session-1",
) -> None:
    """A recognised test command commits a checkpoint: the agent may stop right after."""
    capture.hook(
        "PostToolUseFailure" if failed else "PostToolUse",
        session,
        tool_name="Bash",
        tool_input={"command": f"python -m pytest {scope}"},
    )


def _approve(destination: Destination = CODEX, fields: frozenset[Field] = EVIDENCE_FIELDS) -> None:
    with SqliteLedgerStore() as ledger:
        grant_approval(ledger.root.resolve(), destination, fields)


def _revoke() -> None:
    with SqliteLedgerStore() as ledger:
        (ledger.root.resolve() / "delivery.toml").unlink()


@dataclass
class Successor:
    app: App
    handoff_id: str
    workspace: str
    accepted: dict[str, Any]

    def brief(self, **extra: Any) -> dict[str, Any]:
        return self.app.call(
            "parallax_handoff_brief",
            workspace=self.workspace,
            handoff_id=self.handoff_id,
            **extra,
        )

    def search(self, query: str, **extra: Any) -> dict[str, Any]:
        return self.app.call(
            "parallax_handoff_search",
            workspace=self.workspace,
            handoff_id=self.handoff_id,
            query=query,
            **extra,
        )


def _accept(capture: Capture, *, approve: bool = True) -> Successor:
    if approve:
        _approve()
    app = App(capture.repo.path, CODEX.adapter, CODEX.adapter_version, environ=THREAD)
    preview = app.call("parallax_continue_preview")
    accepted = app.call("parallax_continue_accept", selection_token=preview["selection_token"])
    assert accepted["took_over"], accepted
    return Successor(app, accepted["handoff_id"], str(capture.repo.path), accepted)


def _stopped_agent(capture: Capture) -> None:
    capture.hook("SessionStart")
    _edit(capture, "src/redirect.py")
    _test_run(capture)  # then the agent stops: no Stop hook, no note, no understanding


def _texts(response: dict[str, Any]) -> list[str]:
    return [item["text"] for item in response["evidence"]]


def _save_understanding(capture: Capture, content: dict[str, Any]) -> str:
    claude = App(
        capture.repo.path,
        "claude-code",
        "2.1.247",
        environ={"CLAUDE_CODE_SESSION_ID": "cc-session-1"},
    )
    status = claude.call("parallax_status")
    latest = status["latest_understanding"]
    task = status["selected_task"]
    saved = claude.save(
        content,
        {
            "expected_parent_id": None if latest is None else latest["understanding_id"],
            "expected_generation": task["holder_generation"],
            "request_seq": task["request_seq"],
        },
    )
    assert saved.get("saved"), saved
    return str(saved["understanding_id"])


def _understanding(summary: str, rejected: str, check: str) -> dict[str, Any]:
    return {
        "goal": "Fix the login redirect",
        "summary": summary,
        "rejected": [{"text": rejected, "reason": "it does not keep the next parameter"}],
        "uncertainties": ["whether the session cookie is set before the redirect"],
        "next_verification": check,
    }


# ------------------------------------------------------------------ recovery


def test_brief_recovers_recorded_work_after_an_abrupt_stop(capture: Capture) -> None:
    _stopped_agent(capture)
    successor = _accept(capture)

    brief = successor.brief()

    assert brief["status"] == "ok" and not brief["search_incomplete"], brief
    first = brief["evidence"][0]
    assert first["type"] == "test_run" and first["outcome"] == "failed"
    assert TEST_FILE in first["text"] and "exit code not recorded" in first["text"]
    assert first["by"] == "claude_code"
    assert any("src/redirect.py" in text for text in _texts(brief))
    assert "No saved understanding is available: rationale is unknown." in brief["limitations"]
    assert "No proposed verification is recorded." in brief["limitations"]
    assert brief["context"]["handoff_id"] == successor.handoff_id
    assert brief["observation"] != "unknown"
    assert len(json.dumps(brief).encode()) <= BUDGET_BYTES + len('"_is_error": false, ')


def test_source_references_resolve_to_the_recorded_action(capture: Capture) -> None:
    _stopped_agent(capture)
    successor = _accept(capture)
    brief = successor.brief()

    with SqliteLedgerStore(read_only=True) as ledger:
        host = host_from(
            {"name": CODEX.adapter, "version": CODEX.adapter_version}, THREAD, "unused"
        )
        service = UnderstandingService(capture.repo.path, ledger, host).handoff_evidence()
        for item in brief["evidence"]:
            [found] = service.resolve(successor.handoff_id, item["ref"])["evidence"]
            assert found == item
        gone = service.resolve(successor.handoff_id, "checkpoint:nothing#actions[0]")
        assert gone["status"] == "unavailable" and gone["evidence"] == []


def test_an_unpersisted_action_is_a_gap_not_an_invention(capture: Capture) -> None:
    _stopped_agent(capture)
    _edit(capture, "src/after_last_checkpoint.py")  # persisted event, no checkpoint
    successor = _accept(capture)

    brief = successor.brief()

    assert not any("after_last_checkpoint" in text for text in _texts(brief))
    assert (
        "Some captured events are outside these checkpoints and not included."
        in (brief["limitations"])
    )
    assert successor.search("after_last_checkpoint")["status"] == "empty"


def test_a_later_passing_run_travels_with_the_earlier_failure(capture: Capture) -> None:
    _stopped_agent(capture)
    capture.hook("Stop")
    _test_run(capture, failed=False)
    capture.hook("SessionEnd")
    successor = _accept(capture)

    [failed] = [i for i in successor.brief()["evidence"] if i.get("outcome") == "failed"]

    assert "a later recorded run of this command" in failed["text"]


# ------------------------------------------------------------------ boundary


def test_boundary_stays_pinned_when_newer_work_exists(capture: Capture) -> None:
    _stopped_agent(capture)
    successor = _accept(capture)
    before = successor.brief()["evidence"]

    _test_run(capture, scope="tests/test_late_writer.py")  # the old agent wakes up
    saved = successor.app.save(
        _understanding("successor's own later view", "later idea", "later check"),
        successor.accepted["next_save"],
    )
    assert saved["saved"], saved
    after = successor.brief()

    assert after["evidence"] == before
    assert "newer_work_not_included" in after["labels"]
    assert successor.search("test_late_writer")["status"] == "empty"
    assert successor.search("successor later")["status"] == "empty"


def test_only_the_newest_revision_inside_the_boundary_is_used(capture: Capture) -> None:
    _stopped_agent(capture)
    _save_understanding(
        capture, _understanding("cookie domain is wrong", "rewrite middleware", "check cookies")
    )
    newest = _save_understanding(
        capture,
        _understanding("cookie theory was wrong", "patch the template", "run the redirect test"),
    )
    successor = _accept(capture)

    brief = successor.brief()
    verification = next(i for i in brief["evidence"] if i["type"] == "proposed_verification")
    rejected = next(i for i in brief["evidence"] if i["type"] == "rejected_approach")

    assert verification["text"] == "run the redirect test"
    assert verification["ref"] == f"understanding:{newest}#next_verification"
    assert "patch the template" in rejected["text"] and "why:" in rejected["text"]
    assert successor.search("rewrite middleware")["status"] == "empty"  # older revision


def test_a_withdrawn_revision_never_escapes(
    capture: Capture, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stopped_agent(capture)
    uid = _save_understanding(
        capture, _understanding("zanzibar summary", "zanzibar idea", "zanzibar check")
    )
    successor = _accept(capture)
    assert successor.search("zanzibar")["evidence"]

    def withdraw(_self: HandoffEvidence) -> None:
        with SqliteLedgerStore() as ledger:
            SqliteUnderstandingStore(ledger).withdraw(uid)

    monkeypatch.setattr(HandoffEvidence, "_before_delivery", withdraw)
    result = successor.search("zanzibar")

    assert result["status"] == "empty" and "zanzibar" not in json.dumps(result)


# --------------------------------------------------------------- permissions


def test_nothing_is_shared_without_approval_and_the_person_can_give_it(
    capture: Capture,
) -> None:
    _stopped_agent(capture)
    successor = _accept(capture, approve=False)

    refused = successor.brief()
    assert refused["status"] == "unavailable" and refused["evidence"] == []
    assert "--evidence" in refused["approval"] and "observation" not in refused
    assert "redirect" not in json.dumps(refused)

    asking = App(
        capture.repo.path,
        CODEX.adapter,
        CODEX.adapter_version,
        elicitation=True,
        environ=THREAD,
    )
    asking.answers.append({"action": "accept", "content": {"share": True}})
    shared = asking.call(
        "parallax_handoff_brief",
        workspace=str(capture.repo.path),
        handoff_id=successor.handoff_id,
    )
    assert shared["status"] == "ok" and shared["evidence"]
    assert len(asking.asked) == 1


@pytest.mark.parametrize("change", ["approval", "exclusion", "selection"])
def test_a_change_during_delivery_discards_the_prepared_result(
    capture: Capture, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    _stopped_agent(capture)
    successor = _accept(capture)

    def mutate(_self: HandoffEvidence) -> None:
        if change == "approval":
            if (capture.root / "delivery.toml").exists():
                _revoke()
        elif change == "exclusion":
            capture.repo.write(
                "pyproject.toml", '[tool.prism]\nparallax_exclude = ["**/*redirect*"]\n'
            )
        else:
            with SqliteLedgerStore() as ledger:
                reg = identity.resolve(capture.repo.path, ledger)
                assert reg is not None
                task, _ = ledger.start_task(reg.repo.repo_id, "something else")
                identity.select_task(capture.repo.path, ledger, task.task_id)

    monkeypatch.setattr(HandoffEvidence, "_before_delivery", mutate)
    result = successor.brief()

    assert "redirect" not in json.dumps(result["evidence"])
    if change == "selection":
        assert result["status"] == "context_changed" and result["evidence"] == []
    elif change == "approval":
        assert result["status"] == "unavailable"


def test_excluded_records_leave_no_match_or_reference(capture: Capture) -> None:
    _stopped_agent(capture)
    successor = _accept(capture)
    assert successor.search("redirect")["evidence"]
    capture.repo.write("pyproject.toml", '[tool.prism]\nparallax_exclude = ["**/*redirect*"]\n')

    result = successor.search("redirect")

    assert result["status"] == "empty" and result["evidence"] == []


def test_hidden_records_inside_the_boundary_leave_no_trace(capture: Capture) -> None:
    capture.hook("SessionStart")
    _edit(capture, "secrets/redirect.txt")  # default exclusion: stored as an opaque token
    _edit(capture, "src/redirect.py")
    _edit(capture, ".env")
    _test_run(capture)
    successor = _accept(capture)

    for response in (successor.brief(), successor.search("redirect"), successor.search("env")):
        shown = json.dumps(response["evidence"])
        assert "tok:" not in shown and "secrets" not in shown and ".env" not in shown
    assert [i["type"] for i in successor.search("redirect")["evidence"]] == [
        "test_run",
        "file_edit",
    ]
    assert successor.search("secrets env")["status"] == "empty"


def test_only_the_accepting_session_and_worktree_can_read(capture: Capture) -> None:
    _stopped_agent(capture)
    successor = _accept(capture)
    other = App(capture.repo.path, CODEX.adapter, CODEX.adapter_version)  # new binding
    unknown = "01900000-0000-7000-8000-000000000000"
    for app, handoff_id in ((other, successor.handoff_id), (successor.app, unknown)):
        refused = app.call(
            "parallax_handoff_brief", workspace=str(capture.repo.path), handoff_id=handoff_id
        )
        assert refused["status"] == "handoff_required" and refused["evidence"] == []
        assert "redirect" not in json.dumps(refused)

    extra = successor.brief(task_id=capture.task_id)
    assert extra["_is_error"] and extra["code"] == "invalid_arguments"


def test_pinned_and_revoked_after_restart(capture: Capture) -> None:
    """Historical boundary, later work, one approval revoked, restart, search again."""
    _stopped_agent(capture)
    _save_understanding(capture, _understanding("quokka summary", "quokka idea", "quokka check"))
    earlier_note = "The earlier owner checked the cookie flags."
    _note(capture, earlier_note)
    successor = _accept(capture)
    _test_run(capture, scope="tests/test_later.py")
    _note(capture, "The displaced owner wrote another note.")
    _revoke()
    _approve(fields=EVIDENCE_FIELDS - {Field.TESTS})

    restarted = App(capture.repo.path, CODEX.adapter, CODEX.adapter_version, environ=THREAD)
    result = Successor(restarted, successor.handoff_id, successor.workspace, {}).brief()

    assert result["context"] == successor.brief()["context"]
    assert any("quokka" in text for text in _texts(result))
    assert [i["text"] for i in result["evidence"] if i["type"] == "working_note"] == [earlier_note]
    assert not any(item["type"] == "test_run" for item in result["evidence"])
    assert "tests/test_" not in json.dumps(result["evidence"])


# -------------------------------------------------------- limits and delivery


def test_search_reports_empty_only_when_it_finished(
    capture: Capture, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stopped_agent(capture)
    capture.hook("Stop")
    successor = _accept(capture)
    assert successor.search("nonexistentsymbol")["status"] == "empty"

    monkeypatch.setattr(evidence, "MAX_SCAN_BYTES", 1)
    partial = successor.search("nonexistentsymbol")

    assert partial["status"] == "ok" and partial["search_incomplete"]
    assert partial["evidence"] == []


def test_a_revision_beyond_the_scan_limit_does_not_hide_admitted_evidence(
    capture: Capture, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stopped_agent(capture)
    _save_understanding(capture, _understanding("numbat summary", "numbat idea", "numbat check"))
    successor = _accept(capture)
    monkeypatch.setattr(evidence, "MAX_SCAN_RECORDS", 2)  # both checkpoints, no revision

    brief = successor.brief()

    assert brief["status"] == "ok" and brief["search_incomplete"], brief
    assert [i["type"] for i in brief["evidence"]] == ["test_run", "file_edit"]
    # An unfinished read cannot claim that nothing was saved.
    assert not any(line.startswith("No ") for line in brief["limitations"])
    assert successor.search("redirect")["evidence"]


def test_withdrawal_is_noticed_when_the_revision_was_never_loaded(
    capture: Capture, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stopped_agent(capture)
    uid = _save_understanding(
        capture, _understanding("numbat summary", "numbat idea", "numbat check")
    )
    successor = _accept(capture)
    monkeypatch.setattr(evidence, "MAX_SCAN_RECORDS", 2)
    deliveries: list[int] = []

    def withdraw(_self: HandoffEvidence) -> None:
        deliveries.append(1)
        with SqliteLedgerStore() as ledger:
            SqliteUnderstandingStore(ledger).withdraw(uid)

    monkeypatch.setattr(HandoffEvidence, "_before_delivery", withdraw)
    result = successor.brief()

    assert len(deliveries) == 2, "the first prepared result is discarded"
    assert result["status"] == "ok" and result["evidence"]


def test_an_oversized_unit_is_omitted_whole(capture: Capture) -> None:
    _stopped_agent(capture)
    long = "do not retry the redirect " + "é " * 900  # six bytes each once escaped
    _save_understanding(capture, _understanding("short", "short idea", long))
    successor = _accept(capture)

    brief = successor.brief()

    assert brief["budget_truncated"]
    assert not any(i["type"] == "proposed_verification" for i in brief["evidence"])
    assert "retry the redirect" not in json.dumps(brief)
    assert brief["evidence"], "smaller units still fit"


def test_the_handoff_survives_a_retrieval_failure(
    capture: Capture, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stopped_agent(capture)

    def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("secret internal detail")

    successor = _accept(capture)
    monkeypatch.setattr(evidence, "load_boundary", broken)
    result = successor.brief()
    status = successor.app.call("parallax_status")

    assert result["status"] == "unavailable" and "secret" not in json.dumps(result)
    assert successor.handoff_id and successor.accepted["next_save"]
    assert status["selected_task"]["you_are_holder"]
    preview = successor.app.call("parallax_continue_preview")
    assert preview["handoff_id"] == successor.handoff_id


def test_retrieval_writes_nothing_to_the_ledger(capture: Capture) -> None:
    _stopped_agent(capture)
    successor = _accept(capture)

    def dump() -> list[str]:
        with SqliteLedgerStore(read_only=True) as ledger, ledger.read_connection() as conn:
            return list(conn.iterdump())

    before = dump()
    successor.brief()
    successor.search("redirect")

    assert dump() == before


def test_cli_and_mcp_return_the_same_evidence(capture: Capture) -> None:
    _stopped_agent(capture)
    successor = _accept(capture)
    over_mcp = successor.search("redirect")
    allow = [part for f in sorted(EVIDENCE_FIELDS, key=str) for part in ("--allow-field", f.value)]

    result = CliRunner().invoke(
        cli_app,
        [
            "--cwd",
            str(capture.repo.path),
            "understanding",
            "search",
            "--handoff",
            successor.handoff_id,
            "--query",
            "redirect",
            *allow,
        ],
    )

    assert result.exit_code == 0, result.output
    over_cli = json.loads(result.stdout)
    assert over_cli["evidence"] == over_mcp["evidence"]
    assert over_cli["context"] == over_mcp["context"]


@pytest.mark.parametrize(
    ("query", "text"),
    [
        ("db", "edit src/db.py ok"),
        ("test_redirect.py", "test pytest tests/test_redirect.py failed"),
        ("E501", "lint E501 line too long"),
        ("loginRedirect", "the login_redirect handler and loginRedirect symbol"),
        ("redirect", "def handleRedirect()"),
        ("src\\auth\\views.py", "edit src/auth/views.py ok"),
    ],
)
def test_identifiers_survive_tokenisation(query: str, text: str) -> None:
    wanted, found = tokens(query), tokens(text)
    assert wanted[0] & found[0] or wanted[1] & found[1]


def test_a_stronger_match_outranks_a_nearer_weaker_one(capture: Capture) -> None:
    capture.hook("SessionStart")
    _edit(capture, "src/redirect.py")
    _test_run(capture)
    capture.hook("Stop")
    _edit(capture, "tests/helpers.py")  # newer, shares only the "tests" word
    capture.hook("SessionEnd")
    successor = _accept(capture)

    result = successor.search(TEST_FILE, limit=1)

    assert [i["type"] for i in result["evidence"]] == ["test_run"]


def test_the_abrupt_stop_demo_runs(parallax_home: Path) -> None:
    demo = Path(__file__).resolve().parents[3] / "scripts" / "handoff_evidence_demo.py"

    result = subprocess.run(
        [sys.executable, str(demo)], capture_output=True, text=True, encoding="utf-8", timeout=240
    )

    assert result.returncode == 0, result.stderr
    assert "[test_run]" in result.stdout and "[rejected_approach]" in result.stdout
    assert not parallax_home.exists()  # the demo uses only its own disposable store


# --------------------------------------------------------------------- notes


def _note(capture: Capture, text: str, *, session: str | None = "cc-session-1") -> str:
    """An explicit note by the agent's own session; returns its ID."""
    with SqliteLedgerStore() as ledger:
        found = None if session is None else ledger.find_session("claude_code", session)
        note = add_explicit(
            ledger,
            capture.repo.path,
            capture.task_id,
            text,
            "agent:claude",
            None if found is None else found.session_id,
        )
        assert note is not None
        return note.note_id


def test_notes_inside_the_boundary_say_where_they_were_written(capture: Capture) -> None:
    _stopped_agent(capture)
    _note(capture, "Suspect the cookie domain, then try the proxy next.")
    capture.hook("SessionEnd")  # a later checkpoint: the note now predates the selected one
    _note(capture, "The last thing I did was rerun the redirect test.")
    successor = _accept(capture)

    brief = successor.brief()
    notes = {i["text"]: i for i in brief["evidence"] if i["type"] == "working_note"}

    assert notes["Suspect the cookie domain, then try the proxy next."]["timing"] == (
        "before_selected_checkpoint"
    )
    assert notes["The last thing I did was rerun the redirect test."]["timing"] == (
        "after_selected_checkpoint"
    )
    assert all(i["ref"].startswith("note:") and i["by"] == "agent:claude" for i in notes.values())
    assert not any("not included" in line for line in brief["limitations"])
    assert successor.search("proxy")["evidence"][0]["type"] == "working_note"


def test_notes_that_cannot_be_placed_are_left_out(capture: Capture) -> None:
    _stopped_agent(capture)
    _note(capture, "A loose note with no session: quokka.", session=None)
    with SqliteLedgerStore() as ledger, ledger.write_transaction() as db:
        # A row as it exists after upgrading from before v15: no anchor at all.
        db.execute(
            "INSERT INTO working_note (note_id, task_id, session_id, source, hook, author, text, "
            "original_chars, truncated, redactions, recorded_at) "
            "VALUES ('01900000-0000-7000-8000-00000000000a', ?, NULL, 'explicit', NULL, "
            "'agent:claude', 'An older note: wombat.', 20, 0, 0, '2026-12-01T00:00:00Z')",
            (capture.task_id,),
        )
    successor = _accept(capture)

    for word in ("quokka", "wombat"):
        assert successor.search(word)["status"] == "empty"
    assert not [i for i in successor.brief()["evidence"] if i["type"] == "working_note"]


def test_a_displaced_holders_late_note_and_the_successors_own_stay_out(capture: Capture) -> None:
    _stopped_agent(capture)
    successor = _accept(capture)

    _note(capture, "Written late by the old agent: zanzibar.")  # the holder is now the successor
    with SqliteLedgerStore() as ledger:
        mine = ledger.find_session("codex", "successor-thread")
        assert mine is not None
        add_explicit(
            ledger,
            capture.repo.path,
            capture.task_id,
            "My own view: numbat.",
            "agent:codex",
            mine.session_id,
        )

    for word in ("zanzibar", "numbat"):
        assert successor.search(word)["status"] == "empty"
    assert not [i for i in successor.brief()["evidence"] if i["type"] == "working_note"]


def test_notes_need_their_own_approval_and_respect_exclusions(capture: Capture) -> None:
    _stopped_agent(capture)
    _note(capture, "Suspect the cookie domain: pangolin.")
    successor = _accept(capture, approve=False)
    _approve(fields=EVIDENCE_FIELDS - {Field.NOTES})

    held_back = successor.search("pangolin")
    assert held_back["status"] == "empty" and "notes" in held_back["approval"]

    _approve()  # now with notes
    assert successor.search("pangolin")["evidence"]
    capture.repo.write("pyproject.toml", '[tool.prism]\nparallax_exclude = ["**/*cookie*"]\n')
    assert successor.search("pangolin")["status"] == "empty"


def test_an_authors_citation_of_an_eligible_note_resolves(capture: Capture) -> None:
    _stopped_agent(capture)
    note_id = _note(capture, "Checked the cookie flags by hand.")
    _save_understanding(
        capture,
        {
            "goal": "Fix the login redirect",
            "summary": "short",
            "claims": [
                {
                    "text": "the cookie theory holds",
                    "status": "hypothesis",
                    "evidence": [{"kind": "note", "ref": note_id}],
                }
            ],
        },
    )
    successor = _accept(capture)

    found = successor.search("cookie theory holds")["evidence"]
    claim = next(i for i in found if i["type"] == "claim")

    assert claim["citations"] == [
        {"cites": f"note:{note_id}", "state": "resolved", "ref": f"note:{note_id}"}
    ]


def test_the_evaluation_kit_renders_three_nested_inputs(capture: Capture) -> None:
    from tests.benchmarks.parallax.evidence_arms import ARMS, render_arms

    _stopped_agent(capture)
    _save_understanding(
        capture, _understanding("quokka summary", "quokka idea", "run the redirect test")
    )
    successor = _accept(capture)

    arms = render_arms(capture.repo.path, successor.handoff_id)

    assert tuple(arms) == ARMS
    plain, brief, searchable = (arms[name] for name in ARMS)
    assert brief.startswith(plain.rstrip()) and searchable.startswith(brief.rstrip())
    assert "Evidence brief:" not in plain and "Evidence brief:" in brief
    assert "run the redirect test" in brief and "run the redirect test" not in plain
    assert "parallax_handoff_search" in searchable and "parallax_handoff_search" not in brief
    with pytest.raises(ValueError, match="no such handoff"):
        render_arms(capture.repo.path, "01900000-0000-7000-8000-000000000000")
