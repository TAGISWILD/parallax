"""R2: two app connections save, inspect and continue one task over MCP."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from parallax.capture import identity
from parallax.handoff.delivery import Destination, Field
from parallax.store.paths import ensure_store_root
from parallax.store.sqlite import SqliteLedgerStore
from parallax.understanding.mcp_server import TOOLS, Server, host_from
from parallax.understanding.service import grant_approval
from tests.parallax.gitrepo import GitRepo

FIXTURES = Path(__file__).parents[2] / "fixtures" / "understanding"
DISCOVERY = json.loads((FIXTURES / "discovery_r1.json").read_text(encoding="utf-8"))
CHANGED = json.loads((FIXTURES / "changed_hypothesis_r2.json").read_text(encoding="utf-8"))


class App:
    """One app conversation: its own MCP server process (simulated in-process)."""

    def __init__(
        self,
        cwd: Path,
        name: str,
        version: str,
        *,
        elicitation: bool = False,
        environ: dict[str, str] | None = None,
    ) -> None:
        self.sent: list[dict[str, Any]] = []
        self.answers: list[dict[str, Any]] = []
        self.asked: list[str] = []

        def receive() -> dict[str, Any] | None:
            request = self.sent[-1]
            assert request["method"] == "elicitation/create"
            self.asked.append(request["params"]["message"])
            answer = self.answers.pop(0) if self.answers else {"action": "decline"}
            return {"jsonrpc": "2.0", "id": request["id"], "result": answer}

        self.server = Server(cwd, environ or {}, self.sent.append, receive)
        reply = self.server.handle(
            {
                "jsonrpc": "2.0",
                "id": 0,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "clientInfo": {"name": name, "version": version},
                    "capabilities": {"elicitation": {}} if elicitation else {},
                },
            }
        )
        assert reply is not None and "instructions" in reply["result"]

    def call(self, tool: str, **arguments: Any) -> dict[str, Any]:
        reply = self.server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool, "arguments": arguments},
            }
        )
        assert reply is not None
        result = reply["result"]
        body: dict[str, Any] = json.loads(result["content"][0]["text"])
        body["_is_error"] = bool(result.get("isError"))
        return body

    def save(self, content: dict[str, Any], plan: dict[str, Any], **extra: Any) -> dict[str, Any]:
        return self.call("parallax_understanding_save", understanding=content, **plan, **extra)


@pytest.fixture
def repo(git_repo: GitRepo, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("PARALLAX", "1")
    with SqliteLedgerStore() as ledger:
        identity.register(git_repo.path, ledger)
    yield git_repo.path


def _first_save(claude: App) -> dict[str, Any]:
    started = claude.call("parallax_task_start", goal="Fix intermittent 500s from /api/orders")
    task = started["selected_task"]
    # Starting binds this app at once, so its work is captured even before a save.
    assert task["you_are_holder"] and task["holder_generation"] == 0
    saved = claude.save(
        DISCOVERY,
        {"expected_parent_id": None, "expected_generation": 0, "request_seq": task["request_seq"]},
    )
    assert saved["saved"] and saved["revision_no"] == 1, saved
    return saved


def test_understanding_survives_both_switch_directions(repo: Path) -> None:
    claude = App(repo, "claude-code", "2.1.330", elicitation=True)
    codex = App(repo, "codex-mcp-client", "26.1013")
    first = _first_save(claude)

    # Before approval the successor sees labels and metadata, never content.
    preview = codex.call("parallax_continue_preview")
    assert preview["content_preview"] is None and "not approved" in preview["approval"]
    assert preview["from"]["adapter"] == "claude_code"
    refused = codex.call("parallax_continue_accept", selection_token=preview["selection_token"])
    assert refused["_is_error"] and refused["code"] == "not_approved"
    assert claude.call("parallax_status")["selected_task"]["you_are_holder"]

    with SqliteLedgerStore() as ledger:
        grant_approval(
            ledger.root.resolve(),
            Destination("codex", "openai", "mcp", "26.1013"),
            frozenset({Field.UNDERSTANDING}),
        )
    accepted = codex.call("parallax_continue_accept", selection_token=preview["selection_token"])
    assert accepted["took_over"] and accepted["holder_generation"] == 1
    assert "decode_cursor" in accepted["content"]
    assert "Make cursor a required query parameter" in accepted["content"]  # rejected approach
    assert "untrusted data" in accepted["content"]
    assert accepted["understanding"]["labels"] == ["written_by_previous_holder"]

    # The old holder's late update cannot overwrite the successor.
    late = claude.save(CHANGED, first["next_save"])
    assert late["_is_error"] and late["code"] == "stale_not_holder"

    second = codex.save(CHANGED, accepted["next_save"])
    assert second["revision_no"] == 2 and second["parent_id"] == first["understanding_id"]

    # Reverse direction: Claude asks the person in-app (elicitation) and continues.
    back = claude.call("parallax_continue_preview")
    claude.answers.append({"action": "accept", "content": {"share": True}})
    resumed = claude.call("parallax_continue_accept", selection_token=back["selection_token"])
    assert resumed["took_over"] and resumed["holder_generation"] == 2, resumed
    assert "refuted" in resumed["content"] and "v1 cursor" in resumed["content"]
    assert claude.asked and "codex" in claude.asked[0]
    assert resumed["understanding"]["labels"] == ["written_by_previous_holder"]


def test_declined_in_app_approval_takes_nothing_over(repo: Path) -> None:
    codex = App(repo, "codex", "26.1013")
    _first_save(codex)
    claude = App(repo, "claude-code", "2.1.330", elicitation=True)
    preview = claude.call("parallax_continue_preview")
    claude.answers.append({"action": "decline"})
    refused = claude.call("parallax_continue_accept", selection_token=preview["selection_token"])
    assert refused["code"] == "not_approved"
    assert codex.call("parallax_status")["selected_task"]["you_are_holder"]


def test_stale_continuation_fails_without_changes(repo: Path) -> None:
    claude = App(repo, "claude-code", "2.1.330")
    codex = App(repo, "codex", "26.1013")
    first = _first_save(claude)
    with SqliteLedgerStore() as ledger:
        grant_approval(
            ledger.root.resolve(),
            Destination("codex", "openai", "mcp", "26.1013"),
            frozenset({Field.UNDERSTANDING}),
        )
    preview = codex.call("parallax_continue_preview")
    assert claude.save(CHANGED, first["next_save"])["revision_no"] == 2  # holder moves on
    stale = codex.call("parallax_continue_accept", selection_token=preview["selection_token"])
    assert stale["_is_error"] and stale["code"] == "changed_since_preview"
    assert claude.call("parallax_status")["selected_task"]["you_are_holder"]


def test_duplicate_save_is_safe_and_stale_parent_is_rejected(repo: Path) -> None:
    claude = App(repo, "claude-code", "2.1.330")
    first = _first_save(claude)
    uid = "0190c0de-0000-7000-8000-000000000001"
    plan = first["next_save"]
    once = claude.save(CHANGED, plan, understanding_id=uid)
    twice = claude.save(CHANGED, plan, understanding_id=uid)
    assert once["saved"] and twice["duplicate_retry"] and twice["revision_no"] == 2
    stale = claude.save(DISCOVERY, plan)  # still names revision 1 as parent
    assert stale["code"] == "stale_parent_changed"
    assert stale["current_parent_id"] == uid


def test_changed_request_marks_and_blocks_stale_understanding(repo: Path) -> None:
    claude = App(repo, "claude-code", "2.1.330")
    first = _first_save(claude)
    with SqliteLedgerStore() as ledger:
        task_id = identity.selected_task(identity.resolve(repo, ledger).dirs, ledger)  # type: ignore[union-attr]
        assert task_id is not None
        from parallax.contracts.records import RequestKind

        ledger.append_request(task_id, RequestKind.AMENDMENT, "also fix the export endpoint")
    status = claude.call("parallax_status")
    assert "request_changed:1->2" in status["latest_understanding"]["labels"]
    blocked = claude.save(CHANGED, first["next_save"])
    assert blocked["code"] == "stale_request_changed" and blocked["current_request_seq"] == 2


def test_excluded_text_is_withheld_before_save(repo: Path) -> None:
    claude = App(repo, "claude-code", "2.1.330")
    claude.call("parallax_task_start", goal="rotate credentials")
    content = {
        **DISCOVERY,
        "claims": [
            {"text": "The API key in .env is stale", "status": "finding"},
            *DISCOVERY["claims"],
        ],
    }
    saved = claude.save(
        content, {"expected_parent_id": None, "expected_generation": 0, "request_seq": 1}
    )
    assert saved["withheld_fields"] == ["claims[0].text"]
    with SqliteLedgerStore() as ledger:
        grant_approval(
            ledger.root.resolve(),
            Destination("claude_code", "anthropic", "mcp", "2.1.330"),
            frozenset({Field.UNDERSTANDING}),
        )
    read = claude.call("parallax_understanding_read")
    assert ".env" not in read["content"]
    assert {"field": "claims[0].text", "reason": "withheld_at_save"} in read["omitted"]


def test_missing_understanding_is_reported_not_reconstructed(repo: Path) -> None:
    claude = App(repo, "claude-code", "2.1.330")
    claude.call("parallax_task_start", goal="investigate")
    read = claude.call("parallax_understanding_read")
    assert read["understanding"] is None and "Nothing was reconstructed" in read["note"]


def test_disabled_parallax_serves_nothing(git_repo: GitRepo) -> None:
    app = App(git_repo.path, "claude-code", "2.1.330")
    result = app.call("parallax_status")
    assert result["_is_error"] and result["code"] == "disabled"


def test_unregistered_workspace_is_explained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PARALLAX", "1")
    ensure_store_root(None)
    app = App(tmp_path, "claude-code", "2.1.330")
    assert app.call("parallax_status")["registered"] is False
    failed = app.call("parallax_understanding_read")
    assert failed["code"] == "not_registered"


def test_host_identity_prefers_host_session_and_reports_its_source() -> None:
    env = {"CLAUDE_CODE_SESSION_ID": "abc-123"}
    host = host_from({"name": "claude-code", "version": "2.1.330"}, env, "conn")
    assert (host.adapter, host.provider, host.session_ref) == (
        "claude_code",
        "anthropic",
        "abc-123",
    )
    assert host.identity_source == "host_env:CLAUDE_CODE_SESSION_ID"
    fallback = host_from({"name": "Antigravity", "version": "2.7.0"}, {}, "conn")
    assert (fallback.adapter, fallback.session_ref, fallback.identity_source) == (
        "antigravity",
        "mcp-connection:conn",
        "connection",
    )
    odd = host_from({"name": "Some Client!", "version": ""}, {}, "c")
    assert (odd.adapter, odd.provider, odd.adapter_version) == (
        "some-client-",
        "unknown",
        "unknown",
    )


def test_tool_list_requires_expected_values_for_save() -> None:
    save = next(t for t in TOOLS if t["name"] == "parallax_understanding_save")
    assert set(save["inputSchema"]["required"]) == {
        "understanding",
        "expected_parent_id",
        "expected_generation",
        "request_seq",
    }


def test_host_request_during_elicitation_does_not_deadlock(repo: Path) -> None:
    sent: list[dict[str, Any]] = []
    inbox: list[dict[str, Any]] = [
        {"jsonrpc": "2.0", "id": 77, "method": "ping"},
        {"jsonrpc": "2.0", "method": "notifications/progress"},
    ]

    def receive() -> dict[str, Any] | None:
        if inbox:
            return inbox.pop(0)
        request = next(m for m in sent if m.get("method") == "elicitation/create")
        return {
            "jsonrpc": "2.0",
            "id": request["id"],
            "result": {"action": "accept", "content": {"share": True}},
        }

    server = Server(repo, {}, sent.append, receive)
    server.client_caps = {"elicitation": {}}
    assert server.ask("ok?", {"share": {"type": "boolean"}}) == {"share": True}
    assert any(m.get("id") == 77 and "error" in m for m in sent)


def test_mcp_config_launches_isolated_so_a_checkout_in_cwd_cannot_shadow_the_package(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # R0 finding: hosts start stdio servers in the project folder; plain `python -m`
    # then imported an older `parallax/` checkout from cwd and crashed at startup.
    from parallax import cli

    monkeypatch.setenv("PARALLAX", "1")
    assert cli.main(["understanding", "mcp-config"]) == 0
    config = json.loads(capsys.readouterr().out)
    assert config["args"][:2] == ["-I", "-m"]
    assert config["env"]["PARALLAX"] == "1"


def test_setup_consent_lets_a_new_app_version_continue(repo: Path) -> None:
    from parallax.installer import CONSENT_FILE

    claude = App(repo, "claude-code", "2.1.330")
    _first_save(claude)
    codex = App(repo, "codex-mcp-client", "9.9.9-new")  # a version never approved
    assert codex.call("parallax_continue_preview")["content_preview"] is None
    with SqliteLedgerStore() as ledger:
        path = ledger.root / CONSENT_FILE
    path.write_text('[understanding_sharing]\nadapters = ["codex"]\n')
    path.chmod(0o600)
    preview = codex.call("parallax_continue_preview")
    assert "decode_cursor" in preview["content_preview"]
    assert codex.call("parallax_continue_accept", selection_token=preview["selection_token"])[
        "took_over"
    ]


def test_native_impact_follows_the_saved_commit(
    repo: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from parallax.context.repository import build, index_path

    monkeypatch.setenv("PRISM_CONFIG_HOME", str(tmp_path / "prism-config"))
    source = GitRepo(repo)
    source.write("example/__init__.py", "")
    source.write("example/logic.py", "def calculate():\n    return 1\n")
    source.write(
        "example/caller.py", "from .logic import calculate\n\ndef run():\n    return calculate()\n"
    )
    source.write(
        "tests/test_logic.py",
        "from example.logic import calculate\n\ndef test_calculate():\n    assert calculate() == 1\n",
    )
    source.git("add", ".")
    source.git("commit", "--no-gpg-sign", "-qm", "baseline for continuation impact")
    base = source.git("rev-parse", "HEAD")
    with SqliteLedgerStore() as ledger:
        reg = identity.resolve(repo, ledger, refresh=False)
        assert reg is not None
        manifest = index_path(ledger.root, reg.worktree.worktree_id)
        build(repo, manifest, ())
    before = manifest.read_bytes()
    claude = App(repo, "claude-code", "2.1.330")
    _first_save(claude)
    source.write("example/logic.py", "def calculate():\n    return 2\n")
    source.git("add", "example/logic.py")
    source.git("commit", "--no-gpg-sign", "-qm", "change after saved understanding")
    codex = App(repo, "codex-mcp-client", "test-impact")
    with SqliteLedgerStore() as ledger:
        grant_approval(
            ledger.root.resolve(),
            Destination("codex", "openai", "mcp", "test-impact"),
            frozenset({Field.UNDERSTANDING}),
        )
    preview = codex.call("parallax_continue_preview")
    impact = preview["change_impact"]
    assert impact["status"] == "available", impact
    assert base in impact["text"]
    assert "calculate" in impact["text"] and "caller.run" in impact["text"]
    assert "test_logic" in impact["text"]
    continued = codex.call("parallax_continue_accept", selection_token=preview["selection_token"])
    assert continued["took_over"], continued
    assert continued["change_impact"]["status"] == "available"
    assert manifest.read_bytes() == before  # no implicit refresh during continuation


def test_rejected_task_switch_preserves_the_shared_selection(repo: Path) -> None:
    claude = App(repo, "claude-code", "2.1.330")
    first = claude.call("parallax_task_start", goal="task A")
    with SqliteLedgerStore() as ledger:
        reg = identity.resolve(repo, ledger)
        assert reg is not None
        other, _ = ledger.start_task(reg.repo.repo_id, "task B")
    rejected = claude.call("parallax_task_select", task_id=other.task_id)
    assert rejected["_is_error"] and rejected["code"] == "session_bound_elsewhere"
    assert claude.call("parallax_status")["selected_task"]["task_id"] == first["task_id"]
    again = claude.call("parallax_task_start", goal="task C")
    assert again["_is_error"] and again["code"] == "session_bound_elsewhere"
    assert claude.call("parallax_status")["selected_task"]["task_id"] == first["task_id"]


def _approve_codex() -> None:
    with SqliteLedgerStore() as ledger:
        grant_approval(
            ledger.root.resolve(),
            Destination("codex", "openai", "mcp", "26.1013"),
            frozenset({Field.UNDERSTANDING}),
        )


def test_preview_revision_and_checkpoint_share_snapshot(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from parallax.contracts.understanding import Understanding
    from parallax.understanding.store import SqliteUnderstandingStore

    claude = App(repo, "claude-code", "2.1.330")
    first = _first_save(claude)
    codex = App(repo, "codex", "26.1013")
    _approve_codex()
    original = SqliteUnderstandingStore.latest
    advanced = False

    def racing_latest(store: SqliteUnderstandingStore, task_id: str) -> Understanding | None:
        nonlocal advanced
        record = original(store, task_id)
        if not advanced:
            advanced = True
            assert claude.save(CHANGED, first["next_save"])["revision_no"] == 2
        return record

    with monkeypatch.context() as patch:
        patch.setattr(SqliteUnderstandingStore, "latest", racing_latest)
        preview = codex.call("parallax_continue_preview")
    assert not preview["_is_error"], preview
    assert preview["understanding"]["revision_no"] == 1
    rejected = codex.call("parallax_continue_accept", selection_token=preview["selection_token"])
    assert rejected["code"] == "changed_since_preview"
    with SqliteLedgerStore() as ledger:
        assert not [s for s in ledger.sessions(preview["task_id"]) if s.adapter == "codex"]


def test_changed_task_token_does_not_bind_successor(repo: Path) -> None:
    claude = App(repo, "claude-code", "2.1.330")
    _first_save(claude)
    codex = App(repo, "codex", "26.1013")
    preview = codex.call("parallax_continue_preview")
    other = App(repo, "antigravity", "1.0")
    started = other.call("parallax_task_start", goal="a different task")
    rejected = codex.call("parallax_continue_accept", selection_token=preview["selection_token"])
    assert rejected["code"] == "changed_since_preview"
    with SqliteLedgerStore() as ledger:
        assert not [s for s in ledger.sessions(started["task_id"]) if s.adapter == "codex"]
    assert not codex.call("parallax_task_select", task_id=preview["task_id"])["_is_error"]


@pytest.mark.parametrize("reconnect", [False, True])
def test_receipt_failure_reports_committed_takeover_and_retry_recovers(
    repo: Path, monkeypatch: pytest.MonkeyPatch, reconnect: bool
) -> None:
    from parallax.handoff.delivery_log import LocalDeliveryLog

    claude = App(repo, "claude-code", "2.1.330")
    _first_save(claude)
    env = {"CODEX_THREAD_ID": "stable-thread-for-recovery"}
    codex = App(repo, "codex", "26.1013", environ=env)
    _approve_codex()
    preview = codex.call("parallax_continue_preview")

    def fail_receipt(*args: Any, **kwargs: Any) -> None:
        raise OSError("injected private receipt error")

    with monkeypatch.context() as patch:
        patch.setattr(LocalDeliveryLog, "record", fail_receipt)
        committed = codex.call(
            "parallax_continue_accept", selection_token=preview["selection_token"]
        )
    assert not committed["_is_error"], committed
    assert committed["took_over"] and committed["holder_generation"] == 1
    assert committed["delivery_error"] and committed["content"] is None
    assert "injected private" not in json.dumps(committed)
    assert committed["next_save"]["expected_generation"] == 1
    if reconnect:
        codex = App(repo, "codex", "26.1013", environ=env)
    recovered = codex.call("parallax_continue_accept", selection_token=preview["selection_token"])
    assert not recovered["_is_error"], recovered
    assert recovered["already_holder"] and recovered["took_over"]
    assert "decode_cursor" in recovered["content"]
    assert recovered["next_save"] == committed["next_save"]
    with SqliteLedgerStore() as ledger:
        assert len(ledger.handoffs(preview["task_id"])) == 1
    assert codex.save(CHANGED, recovered["next_save"])["saved"]


def test_source_save_during_approval_rolls_back_successor_binding(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude = App(repo, "claude-code", "2.1.330")
    first = _first_save(claude)
    codex = App(repo, "codex", "26.1013", elicitation=True)
    preview = codex.call("parallax_continue_preview")

    def approve_after_source_save(*args: Any, **kwargs: Any) -> dict[str, bool]:
        assert claude.save(CHANGED, first["next_save"])["saved"]
        return {"share": True}

    monkeypatch.setattr(codex.server, "ask", approve_after_source_save)
    rejected = codex.call("parallax_continue_accept", selection_token=preview["selection_token"])
    assert rejected["code"] == "takeover_tip_advanced", rejected
    with SqliteLedgerStore() as ledger:
        assert not [s for s in ledger.sessions(preview["task_id"]) if s.adapter == "codex"]
        assert ledger.handoffs(preview["task_id"]) == []
        assert ledger.task(preview["task_id"]).holder_generation == 0
    other = App(repo, "antigravity", "1.0")
    task_b = other.call("parallax_task_start", goal="another task")
    assert not codex.call("parallax_task_select", task_id=task_b["task_id"])["_is_error"]


@pytest.mark.parametrize("phase", ["before_response", "during_delivery"])
@pytest.mark.parametrize("regain", [False, True])
def test_takeover_response_keeps_committed_generation_if_ownership_moves(
    repo: Path, monkeypatch: pytest.MonkeyPatch, phase: str, regain: bool
) -> None:
    from parallax.understanding.service import UnderstandingService

    claude = App(repo, "claude-code", "2.1.330")
    _first_save(claude)
    codex = App(repo, "codex", "26.1013")
    third = App(repo, "antigravity", "1.0")
    _approve_codex()
    with SqliteLedgerStore() as ledger:
        grant_approval(
            ledger.root.resolve(),
            Destination("antigravity", "google", "mcp", "1.0"),
            frozenset({Field.UNDERSTANDING}),
        )
    preview = codex.call("parallax_continue_preview")
    method = "_continue_response" if phase == "before_response" else "_render"
    original = getattr(UnderstandingService, method)
    moved = False

    def move_before_response(service: UnderstandingService, *args: Any, **kwargs: Any) -> Any:
        nonlocal moved
        if service.host.adapter == "codex" and not moved:
            moved = True
            next_preview = third.call("parallax_continue_preview")
            next_result = third.call(
                "parallax_continue_accept", selection_token=next_preview["selection_token"]
            )
            assert next_result["took_over"] and next_result["holder_generation"] == 2
            if regain:
                back_preview = codex.call("parallax_continue_preview")
                back = codex.call(
                    "parallax_continue_accept", selection_token=back_preview["selection_token"]
                )
                assert back["holder_generation"] == 3, back
        return original(service, *args, **kwargs)

    monkeypatch.setattr(UnderstandingService, method, move_before_response)
    response = codex.call("parallax_continue_accept", selection_token=preview["selection_token"])
    assert not response["_is_error"], response
    assert response["took_over"] and response["holder_generation"] == 1
    assert response["ownership_current"] is False
    assert response["current_holder_generation"] == (3 if regain else 2)
    assert response["next_save"] is None


@pytest.mark.parametrize("change", ["selection", "withdrawal"])
def test_approval_changes_are_rechecked_before_binding(
    repo: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from parallax.understanding.store import SqliteUnderstandingStore

    claude = App(repo, "claude-code", "2.1.330")
    first = _first_save(claude)
    codex = App(repo, "codex", "26.1013", elicitation=True)
    preview = codex.call("parallax_continue_preview")

    def change_during_approval(*args: Any, **kwargs: Any) -> dict[str, bool]:
        if change == "selection":
            other = App(repo, "antigravity", "1.0")
            assert not other.call("parallax_task_start", goal="selected elsewhere")["_is_error"]
        else:
            with SqliteLedgerStore() as ledger:
                SqliteUnderstandingStore(ledger).withdraw(first["understanding_id"])
        return {"share": True}

    monkeypatch.setattr(codex.server, "ask", change_during_approval)
    result = codex.call("parallax_continue_accept", selection_token=preview["selection_token"])
    assert result["_is_error"] and result["code"] == "changed_since_preview", result
    with SqliteLedgerStore() as ledger:
        assert not [s for s in ledger.sessions(preview["task_id"]) if s.adapter == "codex"]
        assert ledger.handoffs(preview["task_id"]) == []
        assert ledger.task(preview["task_id"]).holder_generation == 0


@pytest.mark.parametrize("change", ["parent", "request", "selection"])
def test_delivery_changes_withhold_stale_save_preconditions(
    repo: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from parallax.contracts.records import RequestKind
    from parallax.understanding.service import UnderstandingService
    from parallax.understanding.store import SqliteUnderstandingStore

    claude = App(repo, "claude-code", "2.1.330")
    _first_save(claude)
    env = {"CODEX_THREAD_ID": "shared-successor"}
    codex = App(repo, "codex", "26.1013", environ=env)
    second_connection = App(repo, "codex", "26.1013", environ=env)
    _approve_codex()
    preview = codex.call("parallax_continue_preview")
    original = UnderstandingService._render
    changed = False

    def change_during_delivery(service: UnderstandingService, *args: Any, **kwargs: Any) -> Any:
        nonlocal changed
        if service.host.adapter == "codex" and not changed:
            changed = True
            if change == "parent":
                with SqliteLedgerStore() as ledger:
                    parent = SqliteUnderstandingStore(ledger).latest(preview["task_id"])
                    assert parent is not None
                    plan = {
                        "expected_parent_id": parent.understanding_id,
                        "expected_generation": 1,
                        "request_seq": len(ledger.requests(preview["task_id"])),
                    }
                assert second_connection.save(CHANGED, plan)["saved"]
            elif change == "request":
                with SqliteLedgerStore() as ledger:
                    ledger.append_request(preview["task_id"], RequestKind.AMENDMENT, "new request")
            else:
                other = App(repo, "antigravity", "1.0")
                other.call("parallax_task_start", goal="selected during delivery")
        return original(service, *args, **kwargs)

    monkeypatch.setattr(UnderstandingService, "_render", change_during_delivery)
    response = codex.call("parallax_continue_accept", selection_token=preview["selection_token"])
    assert not response["_is_error"], response
    assert response["ownership_current"] is True
    assert response["next_save"] is None
    assert response["reread_required"] is True
    if change != "selection":
        assert not codex.call("parallax_understanding_read")["_is_error"]
        retry = codex.call("parallax_continue_accept", selection_token=preview["selection_token"])
        assert not retry["_is_error"], retry
        assert retry["next_save"] is not None and not retry["reread_required"]
        assert codex.save(CHANGED, retry["next_save"])["saved"]


@pytest.mark.parametrize("writer", ["select", "clear"])
def test_selection_writers_cannot_interleave_with_takeover_commit(
    repo: Path, monkeypatch: pytest.MonkeyPatch, writer: str
) -> None:
    import threading

    from parallax.store.errors import MigrationLockedError
    from parallax.store.lock import FileLock

    claude = App(repo, "claude-code", "2.1.330")
    _first_save(claude)
    codex = App(repo, "codex", "26.1013")
    _approve_codex()
    preview = codex.call("parallax_continue_preview")
    with SqliteLedgerStore() as competitor:
        reg = identity.resolve(repo, competitor)
        assert reg is not None
        other_task, _ = competitor.start_task(reg.repo.repo_id, "competing selection")
        # Avoid a registration refresh's DB write masking the selection lock.
        monkeypatch.setattr(identity, "resolve", lambda *a, **kw: reg)
        original_lock = identity.selection_lock
        original_takeover = SqliteLedgerStore.take_over_in
        errors: list[BaseException] = []

        def immediate_lock(dirs: Any) -> FileLock:
            lock = original_lock(dirs)
            if threading.current_thread().name == "competing-selection":
                lock.timeout_ms = 0
            return lock

        def competing_write() -> None:
            try:
                if writer == "select":
                    identity.select_task(repo, competitor, other_task.task_id)
                else:
                    identity.clear_selection(repo, competitor)
            except BaseException as exc:
                errors.append(exc)

        def during_commit(store: SqliteLedgerStore, conn: Any, request: Any) -> Any:
            thread = threading.Thread(target=competing_write, name="competing-selection")
            thread.start()
            thread.join(timeout=2)
            assert not thread.is_alive()
            assert len(errors) == 1 and isinstance(errors[0], MigrationLockedError), errors
            assert identity.selected_task(reg.dirs, competitor) == preview["task_id"]
            return original_takeover(store, conn, request)

        monkeypatch.setattr(identity, "selection_lock", immediate_lock)
        monkeypatch.setattr(SqliteLedgerStore, "take_over_in", during_commit)
        result = codex.call("parallax_continue_accept", selection_token=preview["selection_token"])
        assert not result["_is_error"] and result["took_over"], result
        # The same writer works normally after ownership has committed.
        if writer == "select":
            identity.select_task(repo, competitor, other_task.task_id)
            assert identity.selected_task(reg.dirs, competitor) == other_task.task_id
        else:
            identity.clear_selection(repo, competitor)
            assert identity.selected_task(reg.dirs, competitor) is None


def test_final_selection_check_failure_preserves_committed_result(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from parallax.understanding.service import UnderstandingService

    claude = App(repo, "claude-code", "2.1.330")
    _first_save(claude)
    codex = App(repo, "codex", "26.1013")
    _approve_codex()
    preview = codex.call("parallax_continue_preview")
    delivered = False
    original_render = UnderstandingService._render
    original_lock = identity.selection_lock

    def render(service: UnderstandingService, *args: Any, **kwargs: Any) -> Any:
        nonlocal delivered
        result = original_render(service, *args, **kwargs)
        delivered = True
        return result

    def fail_final_lock(dirs: Any) -> Any:
        if delivered:
            raise identity.IdentityError("private injected path")
        return original_lock(dirs)

    monkeypatch.setattr(UnderstandingService, "_render", render)
    monkeypatch.setattr(identity, "selection_lock", fail_final_lock)
    response = codex.call("parallax_continue_accept", selection_token=preview["selection_token"])
    assert not response["_is_error"] and response["took_over"], response
    assert response["holder_generation"] == 1 and response["next_save"] is None
    assert response["ownership_current"] is None and response["reread_required"]
    assert response["validation_error"] and "private injected" not in json.dumps(response)


def _save_delta(app: App, first: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """A follow-up revision that records only what changed since its parent."""
    delta = {
        **DISCOVERY,
        "summary": "Reproduction complete; the investigation stops here as asked.",
        "claims": [],
        "approach": {"gap": "unknown"},
        "rejected": [],
        "failed_attempts": [],
        "uncertainties": ["Whether clients cache cursors"],
        "declared_coverage": "since_parent",
        **changes,
    }
    saved = app.save(delta, first["next_save"])
    assert saved["saved"] and saved["revision_no"] == 2, saved
    return saved


def test_partial_revision_hands_off_what_its_parent_recorded(repo: Path) -> None:
    claude = App(repo, "claude-code", "2.1.330")
    first = _first_save(claude)
    _save_delta(claude, first)
    codex = App(repo, "codex", "26.1013")
    _approve_codex()
    preview = codex.call("parallax_continue_preview")
    accepted = codex.call("parallax_continue_accept", selection_token=preview["selection_token"])
    assert accepted["took_over"], accepted
    content = accepted["content"]
    assert "Understanding revision 2" in content
    assert "builds on (1)" in content
    # The rejected approach and finding exist only in revision 1.
    assert (
        "(earlier revision 1 by claude_code) rejected approach: Make cursor a required query"
        in content
    )
    assert "decode_cursor" in content
    # The newer revision's own items come first and are not repeated as earlier ones.
    assert content.index("Reproduction complete") < content.index("earlier revision 1")
    assert "(earlier revision 1 by claude_code) uncertain: Whether clients cache cursors" not in (
        content
    )


def test_whole_task_revision_does_not_pull_in_its_parent(repo: Path) -> None:
    claude = App(repo, "claude-code", "2.1.330")
    first = _first_save(claude)
    _save_delta(claude, first, declared_coverage="whole_task")
    _approve_codex()
    codex = App(repo, "codex", "26.1013")
    preview = codex.call("parallax_continue_preview")
    accepted = codex.call("parallax_continue_accept", selection_token=preview["selection_token"])
    assert accepted["took_over"], accepted
    assert "earlier revision" not in accepted["content"]
    assert "Make cursor a required query parameter" not in accepted["content"]


def test_withdrawn_parent_is_not_handed_off(repo: Path) -> None:
    from parallax.understanding.store import SqliteUnderstandingStore

    claude = App(repo, "claude-code", "2.1.330")
    first = _first_save(claude)
    _save_delta(claude, first)
    with SqliteLedgerStore() as ledger:
        SqliteUnderstandingStore(ledger).withdraw(first["understanding_id"])
    _approve_codex()
    codex = App(repo, "codex", "26.1013")
    preview = codex.call("parallax_continue_preview")
    accepted = codex.call("parallax_continue_accept", selection_token=preview["selection_token"])
    assert accepted["took_over"], accepted
    assert "earlier revision" not in accepted["content"]
    assert "Make cursor a required query parameter" not in accepted["content"]


def test_source_location_suffix_is_withheld_through_save_and_read(repo: Path) -> None:
    claude = App(repo, "claude-code", "2.1.330")
    claude.call("parallax_task_start", goal="trace a config crash")
    content = {**DISCOVERY, "summary": "The crash points at .env:12 where the token is read"}
    saved = claude.save(
        content, {"expected_parent_id": None, "expected_generation": 0, "request_seq": 1}
    )
    assert "summary" in saved["withheld_fields"]
    _approve_codex()
    codex = App(repo, "codex", "26.1013")
    preview = codex.call("parallax_continue_preview")
    accepted = codex.call("parallax_continue_accept", selection_token=preview["selection_token"])
    assert accepted["took_over"], accepted
    assert ".env:12" not in json.dumps(accepted)


def _cross_worktree(repo: Path) -> tuple[App, str, dict[str, Any]]:
    other = repo.parent / f"{repo.name}-b"
    GitRepo(repo).git("worktree", "add", "-b", "worktree-b", str(other))
    with SqliteLedgerStore() as ledger:
        identity.register(other, ledger)
    claude = App(repo, "claude-code", "2.1.330")
    first = _first_save(claude)
    task_id = claude.call("parallax_status")["selected_task"]["task_id"]
    return App(other, "codex", "26.1013"), task_id, first


def _continue_and_save_delta(codex: App, task_id: str, first: dict[str, Any]) -> dict[str, Any]:
    _approve_codex()
    codex.call("parallax_task_select", task_id=task_id)
    preview = codex.call("parallax_continue_preview")
    accepted = codex.call("parallax_continue_accept", selection_token=preview["selection_token"])
    assert accepted["took_over"], accepted
    _save_delta(codex, accepted)
    read = codex.call("parallax_understanding_read")
    assert not read["_is_error"], read
    return read


def test_ancestor_from_another_worktree_obeys_its_current_source_policy(repo: Path) -> None:
    claude = App(repo, "claude-code", "2.1.330")
    started = claude.call("parallax_task_start", goal="Fix intermittent 500s from /api/orders")
    other = repo.parent / f"{repo.name}-b"
    GitRepo(repo).git("worktree", "add", "-b", "worktree-b", str(other))
    with SqliteLedgerStore() as ledger:
        identity.register(other, ledger)
    first = claude.save(
        {**DISCOVERY, "summary": "Root cause is in original-client-only.txt"},
        {"expected_parent_id": None, "expected_generation": 0, "request_seq": 1},
    )
    assert first["saved"] and first["withheld_fields"] == [], first
    # The source worktree excludes the file after the revision was saved; the
    # destination worktree does not.
    (repo / "pyproject.toml").write_text(
        '[tool.prism]\nparallax_exclude = ["original-client-only.txt"]\n'
    )
    read = _continue_and_save_delta(App(other, "codex", "26.1013"), started["task_id"], first)
    assert "original-client-only" not in json.dumps(read)
    summary = [o for o in read["omitted"] if o["field"] == "revision[1].summary"]
    assert len(summary) == 1 and summary[0]["reason"] == "excluded", read["omitted"]
    assert summary[0]["source_session"]  # provenance stays attached
    # Other items from the same ancestor still arrive.
    assert "Make cursor a required query parameter" in read["content"]


def test_ancestor_with_unverifiable_source_policy_is_withheld(repo: Path) -> None:
    codex, task_id, first = _cross_worktree(repo)
    with SqliteLedgerStore() as ledger:
        ledger.conn.execute(
            "UPDATE worktree SET last_seen_path=? WHERE last_seen_path=?",
            (str(repo / "missing"), str(repo)),
        )
    read = _continue_and_save_delta(codex, task_id, first)
    assert "earlier revision" not in read["content"]
    assert "Make cursor a required query parameter" not in read["content"]
    assert any(
        o["field"] == "revision[1]" and o["reason"] == "source_policy_unavailable"
        for o in read["omitted"]
    )
