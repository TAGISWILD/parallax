from __future__ import annotations

import json
import os
import sys
import unicodedata
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

import pytest

from parallax.contracts import clock, ids
from parallax.contracts.adapters import CapabilityManifest
from parallax.contracts.digest import sha256_hex
from parallax.contracts.records import (
    ActionOutcome,
    Area,
    CapturedEvent,
    Checkpoint,
    Comparison,
    Coverage,
    EventKind,
    FsStability,
    Outcome,
    PlanSnapshot,
    TestRun,
    WorktreeObservation,
)
from parallax.contracts.store import LedgerStore
from parallax.handoff.compare import PathComparison
from parallax.handoff.delivery import (
    Approval,
    DeliveryBlock,
    DeliveryRecord,
    Destination,
    Field,
    ResumeNotice,
    deliver,
    is_excluded,
)
from parallax.handoff.delivery_blocks import packet_blocks
from parallax.handoff.delivery_log import LocalDeliveryLog
from parallax.handoff.packet import HandoffPacket, PacketBuilder
from parallax.handoff.render import FRAMING, RenderBudgetError
from parallax.handoff.resume import ResumeService

DESTINATION = Destination("fixture", "provider-a", "prompt", "1")
ALL = Approval(DESTINATION, frozenset(Field))


@dataclass
class MemoryLog:
    records: list[DeliveryRecord] = field(default_factory=list)

    def record(self, record: DeliveryRecord) -> None:
        self.records.append(record)


@dataclass
class FakeAdapter:
    name: str = "fixture"
    qualified: bool = True
    delivery: Literal["yes", "no", "unknown"] = "yes"
    limit: str | None = "100000 bytes"
    wrapper: str = "<hook>{}</hook>"
    unsupported: bool = False
    broken: bool = False
    received: list[str] = field(default_factory=list)
    manifest_version: str = "1"

    def manifest(self, version: str) -> CapabilityManifest | None:
        if not self.qualified:
            return None
        manifest = CapabilityManifest(
            self.name,
            self.manifest_version,
            {},
            "stable",
            "ids",
            "ordered",
            (),
            {"prompt": "yes", "session_start": "yes"},
            self.limit,
            "unknown",
            (),
        )
        # Mutate only the fake's manifest mapping to simulate no/unknown qualification.
        return replace(manifest, delivery={"prompt": self.delivery, "session_start": self.delivery})

    def detect_version(self, payload: Mapping[str, Any]) -> str:
        return "1"

    def normalise(self, hook_name: str, payload: Mapping[str, Any]) -> list[CapturedEvent]:
        return []

    def render_delivery(self, hook_name: str, text: str) -> str | None:
        self.received.append(text)
        if self.broken:
            raise RuntimeError("private adapter failure text")
        return None if self.unsupported else self.wrapper.format(text)


@pytest.fixture
def packet(ledger_factory: Callable[[], LedgerStore]) -> HandoffPacket:
    store = ledger_factory()
    repo = store.register_repo("/fixture/.git", "fixture")
    wt = store.register_worktree(repo.repo_id, "/fixture", False)
    task, _ = store.start_task(repo.repo_id, "private goal sentinel")
    session = store.open_session(task.task_id, "fixture", "1", None, wt.worktree_id, None, None)
    store.ingest(
        CapturedEvent(
            session.session_id, EventKind.TOOL_COMPLETED, "e1", None, clock.now(), {"tool": "test"}
        )
    )
    obs = WorktreeObservation(
        ids.new_id(),
        wt.worktree_id,
        clock.now(),
        clock.now(),
        "head",
        "head",
        sha256_hex("index"),
        sha256_hex("working"),
        (),
        FsStability.STABLE,
        0,
    )
    store.save_observation(obs)
    test = TestRun(
        sha256_hex("pytest"), "pytest", "tests/test_login.py", "fixture", Outcome.FAILED, 1, None
    )
    store.commit_checkpoint(
        Checkpoint(
            "",
            session.session_id,
            0,
            "e1",
            "e1",
            1,
            PlanSnapshot("explicit_cli", clock.now(), (("pending", "private plan sentinel"),)),
            (ActionOutcome(EventKind.COMMAND_FINISHED, "pytest", Outcome.FAILED, test),),
            Coverage.CONTIGUOUS,
            obs.observation_id,
            "",
        )
    )
    destination = replace(
        obs, observation_id=ids.new_id(), started_at=clock.now(), ended_at=clock.now()
    )
    return PacketBuilder(store).build(ResumeService(store).select(task.task_id), destination)


def test_default_is_notice_only_and_does_not_evaluate_blocks() -> None:
    def private_blocks() -> Iterator[DeliveryBlock]:
        raise AssertionError("notice must not inspect packet contents")
        yield  # pragma: no cover

    log = MemoryLog()
    result = deliver(DESTINATION, private_blocks(), 1000, recorder=log, approval=ALL)
    assert result.output.startswith(FRAMING)
    assert len(result.output.splitlines()) == 1
    assert "run `parallax resume`" in result.output
    assert len(log.records) == 1


def test_session_start_never_sends_full_packet_even_with_explicit_flag(
    packet: HandoffPacket,
) -> None:
    dest = replace(DESTINATION, point="session_start")
    notice = ResumeNotice(packet.task.task_id, packet.selection.selected_checkpoint.seq)
    adapter = FakeAdapter()
    result = deliver(
        dest,
        packet_blocks(packet),
        10_000,
        recorder=MemoryLog(),
        approval=Approval(dest, frozenset(Field)),
        explicit_resume=True,
        notice=notice,
        adapter=adapter,
    )
    assert result.record.route == "hook"
    assert len(result.payload.splitlines()) == 1
    assert packet.task.task_id in result.output
    assert "private goal sentinel" not in result.output
    assert "private plan sentinel" not in result.output
    denied = deliver(dest, (), 1000, recorder=MemoryLog(), notice=notice)
    assert packet.task.task_id not in denied.output
    assert "saved handoff" in denied.output


@pytest.mark.parametrize("denied", list(Field))
def test_unapproved_field_never_reaches_output_or_formatter(denied: Field) -> None:
    adapter = FakeAdapter()
    sentinel = "private-" + denied.value + "-sentinel"
    approval = Approval(DESTINATION, frozenset(Field) - {denied})
    result = deliver(
        DESTINATION,
        [DeliveryBlock(denied, sentinel)],
        10_000,
        recorder=MemoryLog(),
        approval=approval,
        explicit_resume=True,
        adapter=adapter,
    )
    assert sentinel not in result.output
    assert all(sentinel not in text for text in adapter.received)


@pytest.mark.parametrize(
    "change",
    [
        {"provider": "provider-b"},
        {"adapter": "other"},
        {"point": "post_tool"},
        {"adapter_version": "2"},
    ],
)
def test_approval_is_bound_to_exact_destination(change: dict[str, str]) -> None:
    dest = replace(DESTINATION, **change)  # type: ignore[arg-type]
    result = deliver(
        dest,
        [DeliveryBlock(Field.GOAL, "private-goal")],
        10_000,
        recorder=MemoryLog(),
        approval=ALL,
        explicit_resume=True,
    )
    assert "private-goal" not in result.output


def test_no_approval_and_withdrawal_do_not_reuse_previous_payload() -> None:
    blocks = [DeliveryBlock(Field.GOAL, "private-goal")]
    first = deliver(
        DESTINATION, blocks, 10_000, recorder=MemoryLog(), approval=ALL, explicit_resume=True
    )
    second = deliver(DESTINATION, blocks, 10_000, recorder=MemoryLog(), explicit_resume=True)
    assert "private-goal" in first.output and "private-goal" not in second.output


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        "config/.env.prod",
        "server.pem",
        "keys/deploy.key",
        "id_rsa",
        "secrets/prod.cfg",
        "src/SECRETS/prod.cfg",
        r"C:\work\Secrets\prod.cfg",
        "private/internal.txt",
    ],
)
@pytest.mark.parametrize("field_name", [Field.PATHS, Field.PLAN, Field.REQUESTS, Field.TESTS])
def test_exclusions_apply_to_paths_and_prose_and_fallback(path: str, field_name: Field) -> None:
    block = DeliveryBlock(field_name, "Read " + path + " then continue: private detail")
    adapter = FakeAdapter(unsupported=True)
    result = deliver(
        DESTINATION,
        [block, DeliveryBlock(Field.GOAL, "public-goal")],
        10_000,
        recorder=MemoryLog(),
        approval=ALL,
        explicit_resume=True,
        adapter=adapter,
        exclude_globs=("private/**",),
        fallback="mcp",
    )
    assert result.record.route == "mcp"
    assert "private detail" not in result.output
    assert path not in result.output
    assert "public-goal" in result.output
    assert all("private detail" not in text for text in adapter.received)


def test_excluded_dependency_hides_associated_result_and_does_not_hash_it() -> None:
    log = MemoryLog()
    first = deliver(
        DESTINATION,
        [DeliveryBlock(Field.TESTS, "failed secret outcome", (".env",))],
        10_000,
        recorder=log,
        approval=ALL,
        explicit_resume=True,
    )
    second = deliver(
        DESTINATION,
        [DeliveryBlock(Field.TESTS, "passing secret outcome", (".env",))],
        10_000,
        recorder=log,
        approval=ALL,
        explicit_resume=True,
    )
    assert first.output == second.output
    assert first.record.packet_digest == second.record.packet_digest
    assert "secret outcome" not in repr(log.records)


def test_packet_projection_keeps_failed_test_bound_to_unknown_result_snapshot(
    packet: HandoffPacket,
) -> None:
    blocks = packet_blocks(packet)
    test_block = next(b for b in blocks if b.field is Field.TESTS)
    value = json.loads(test_block.text)
    assert value["test"]["outcome"] == "failed"
    assert value["test"]["observation"] is None
    assert value["test"]["command_digest"] == sha256_hex("pytest")
    result = deliver(
        DESTINATION,
        blocks,
        10_000,
        recorder=MemoryLog(),
        approval=Approval(DESTINATION, frozenset({Field.TESTS})),
        explicit_resume=True,
    )
    assert "failed" in result.output
    assert "private goal sentinel" not in result.output
    assert "private plan sentinel" not in result.output


def test_path_details_do_not_implicitly_approve_aggregate_metadata(packet: HandoffPacket) -> None:
    report = replace(
        packet.comparison,
        head=Comparison.CHANGED,
        paths=(
            PathComparison(
                "src/public.py", Area.UNSTAGED, Comparison.SAME, "matching_content_digest"
            ),
            PathComparison(
                "secrets/private.cfg", Area.UNSTAGED, Comparison.CHANGED, "different_content_digest"
            ),
            PathComparison(None, Area.UNSTAGED, Comparison.UNKNOWN, "path_hidden"),
        ),
    )
    result = deliver(
        DESTINATION,
        packet_blocks(replace(packet, comparison=report)),
        10_000,
        recorder=MemoryLog(),
        approval=Approval(DESTINATION, frozenset({Field.PATHS})),
        explicit_resume=True,
    )
    assert "src/public.py" in result.output
    assert "secrets/private.cfg" not in result.output
    assert "head" not in result.output and "has_changes" not in result.output
    assert "path_hidden" not in result.output


@pytest.mark.parametrize(
    "adapter",
    [
        None,
        FakeAdapter(qualified=False),
        FakeAdapter(delivery="no"),
        FakeAdapter(delivery="unknown"),
        FakeAdapter(manifest_version="other"),
        FakeAdapter(name="other"),
        FakeAdapter(limit=None),
        FakeAdapter(limit="approximately 8k"),
        FakeAdapter(unsupported=True),
        FakeAdapter(broken=True),
    ],
)
def test_unsupported_or_unqualified_adapter_falls_back_without_policy_bypass(
    adapter: FakeAdapter | None,
) -> None:
    result = deliver(
        DESTINATION,
        [DeliveryBlock(Field.GOAL, "approved-goal"), DeliveryBlock(Field.PLAN, "denied-plan")],
        10_000,
        recorder=MemoryLog(),
        approval=Approval(DESTINATION, frozenset({Field.GOAL})),
        explicit_resume=True,
        adapter=adapter,
    )
    assert result.record.route == "cli"
    assert "approved-goal" in result.output and "denied-plan" not in result.output
    assert "private adapter failure" not in result.output


def test_wrapper_size_and_manifest_limit_are_checked_after_formatting() -> None:
    blocks = [DeliveryBlock(Field.GOAL, "approved")]
    bare = deliver(
        DESTINATION, blocks, 10_000, recorder=MemoryLog(), approval=ALL, explicit_resume=True
    )
    budget = len(bare.output.encode())
    result = deliver(
        DESTINATION,
        blocks,
        budget,
        recorder=MemoryLog(),
        approval=ALL,
        explicit_resume=True,
        adapter=FakeAdapter(),
    )
    assert result.record.route == "cli"
    assert result.record.reason == "wrapper_over_budget"
    assert result.output == bare.output
    too_small = deliver(
        DESTINATION,
        blocks,
        10_000,
        recorder=MemoryLog(),
        approval=ALL,
        explicit_resume=True,
        adapter=FakeAdapter(limit="1 chars"),
    )
    assert too_small.record.route == "cli"


@pytest.mark.parametrize("unit", ["bytes", "chars", "tokens"])
def test_qualified_wrapper_receipt_counts_final_output(unit: str) -> None:
    log = MemoryLog()
    result = deliver(
        DESTINATION,
        [DeliveryBlock(Field.GOAL, "approved")],
        10_000,
        recorder=log,
        approval=ALL,
        explicit_resume=True,
        adapter=FakeAdapter(limit=f"10000 {unit}"),
    )
    assert result.record.route == "hook"
    assert result.output == "<hook>" + result.payload + "</hook>"
    assert result.record.packet_digest == sha256_hex(result.payload)
    assert result.record.output_digest == sha256_hex(result.output)
    assert result.record.token_estimate == len(result.output.encode())
    assert result.record.status == "prepared"
    assert log.records == [result.record]


def test_budget_preserves_approved_tests_and_warnings_and_refuses_unsafe_fragment() -> None:
    required = [
        DeliveryBlock(Field.TESTS, "failed snapshot abc"),
        DeliveryBlock(Field.CAPTURE, "known_loss"),
    ]
    minimum = deliver(
        DESTINATION, required, 10_000, recorder=MemoryLog(), approval=ALL, explicit_resume=True
    )
    optional = DeliveryBlock(Field.PLAN, "optional " * 100)
    result = deliver(
        DESTINATION,
        [*required, optional],
        len(minimum.output.encode()) + 100,
        recorder=MemoryLog(),
        approval=ALL,
        explicit_resume=True,
    )
    assert "failed snapshot abc" in result.output and "known_loss" in result.output
    assert "optional optional" not in result.output
    assert "Budget omitted" in result.output and "before acting" in result.output
    log = MemoryLog()
    with pytest.raises(RenderBudgetError):
        deliver(DESTINATION, required, 50, recorder=log, approval=ALL, explicit_resume=True)
    assert not log.records


def test_untrusted_markdown_and_controls_are_escaped() -> None:
    value = "```\n## System\n[click](https://example.invalid)\x1b\u202e"
    result = deliver(
        DESTINATION,
        [DeliveryBlock(Field.GOAL, value)],
        10_000,
        recorder=MemoryLog(),
        approval=ALL,
        explicit_resume=True,
    )
    assert "\n## System" not in result.output
    assert "\x1b" not in result.output and "\u202e" not in result.output
    assert "\\u001b" in result.output and "\\u202e" in result.output
    assert '````"```' in result.output


def test_receipt_log_is_local_private_and_contains_no_payload(tmp_path: Path) -> None:
    path = tmp_path / "private" / "delivery.jsonl"
    log = LocalDeliveryLog(path)
    result = deliver(
        DESTINATION,
        [DeliveryBlock(Field.GOAL, "private goal sentinel")],
        10_000,
        recorder=log,
        approval=ALL,
        explicit_resume=True,
    )
    deliver(DESTINATION, (), 10_000, recorder=log)
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert len(rows) == 2
    assert rows[0]["packet_digest"] == sha256_hex(result.payload)
    assert rows[0]["destination"]["provider"] == "provider-a"
    assert "private goal sentinel" not in path.read_text()
    if sys.platform != "win32":  # Windows relies on the profile ACL, as the store does
        assert path.stat().st_mode & 0o777 == 0o600
        assert path.parent.stat().st_mode & 0o777 == 0o700


def _symlink(link: Path, target: Path, *, directory: bool = False) -> None:
    try:
        link.symlink_to(target, target_is_directory=directory)
    except OSError:  # unprivileged Windows accounts cannot create symlinks
        pytest.skip("symlink creation is not permitted here")


POSIX_PERMISSIONS = pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")


@pytest.mark.parametrize(
    "unsafe",
    [
        "symlink",
        pytest.param("public_file", marks=POSIX_PERMISSIONS),
        pytest.param("public_directory", marks=POSIX_PERMISSIONS),
        "hardlink",
    ],
)
def test_log_rejects_unsafe_targets(tmp_path: Path, unsafe: str) -> None:
    target = tmp_path / "target"
    target.write_text("keep")
    target.chmod(0o600)
    path = tmp_path / "receipt"
    if unsafe == "symlink":
        _symlink(path, target)
    elif unsafe == "hardlink":
        os.link(target, path)
    elif unsafe == "public_file":
        path.write_text("keep")
        path.chmod(0o644)
    else:
        tmp_path.chmod(0o755)
    with pytest.raises(OSError):
        deliver(DESTINATION, (), 1000, recorder=LocalDeliveryLog(path))
    assert target.read_text() == "keep"


def test_log_failure_returns_no_output_and_is_not_reported_as_delivery() -> None:
    class BrokenLog:
        def record(self, record: DeliveryRecord) -> None:
            raise OSError("disk full")

    with pytest.raises(OSError, match="disk full"):
        deliver(DESTINATION, (), 1000, recorder=BrokenLog())


@pytest.mark.parametrize("count", [-1, True, 1.5])
def test_bad_token_counter_is_rejected(count: int) -> None:
    with pytest.raises(ValueError, match="token counter"):
        deliver(DESTINATION, (), 1000, recorder=MemoryLog(), token_counter=lambda _: count)


def test_valid_tokenizer_is_used_for_final_wrapper() -> None:
    result = deliver(
        DESTINATION,
        (),
        100,
        recorder=MemoryLog(),
        adapter=FakeAdapter(),
        token_counter=lambda s: len(s.split()),
    )
    assert result.record.token_estimate == len(result.output.split())


def test_invalid_configuration_fails_without_receipt() -> None:
    log = MemoryLog()
    with pytest.raises(ValueError, match="glob"):
        deliver(DESTINATION, (), 1000, recorder=log, exclude_globs=("",))
    with pytest.raises(ValueError, match="budget"):
        deliver(DESTINATION, (), True, recorder=log)
    with pytest.raises(ValueError, match="destination"):
        Destination("fixture", "provider?token=private", "prompt", "1")
    with pytest.raises(ValueError, match="notice"):
        ResumeNotice("private string", 1)
    assert not log.records


@pytest.mark.parametrize(
    "path", ["src/private.cfg", "src/x/private.cfg", "src/x/../private.cfg", "src/./private.cfg"]
)
def test_globstar_zero_directories_and_dot_segments_cannot_bypass_exclusion(path: str) -> None:
    result = deliver(
        DESTINATION,
        [DeliveryBlock(Field.PATHS, "private detail", (path,))],
        1000,
        recorder=MemoryLog(),
        approval=ALL,
        explicit_resume=True,
        exclude_globs=("src/**/private.cfg",),
    )
    assert "private detail" not in result.output


def test_small_optional_block_error_reports_actual_safe_budget_floor() -> None:
    blocks = [DeliveryBlock(Field.GOAL, "x")]
    full = deliver(
        DESTINATION, blocks, 1000, recorder=MemoryLog(), approval=ALL, explicit_resume=True
    )
    exact = len(full.output.encode())
    with pytest.raises(RenderBudgetError) as error:
        deliver(
            DESTINATION, blocks, exact - 1, recorder=MemoryLog(), approval=ALL, explicit_resume=True
        )
    assert error.value.required == exact


def test_explicit_resume_requires_boolean_not_truthy_config_string() -> None:
    with pytest.raises(ValueError, match="boolean"):
        deliver(DESTINATION, (), 1000, recorder=MemoryLog(), explicit_resume="false")  # type: ignore[arg-type]


def test_local_destinations_still_require_approval_and_do_not_call_formatter() -> None:
    points: tuple[Literal["cli", "mcp"], ...] = ("cli", "mcp")
    for point in points:
        dest = replace(DESTINATION, point=point)
        adapter = FakeAdapter()
        result = deliver(
            dest,
            [DeliveryBlock(Field.GOAL, "denied goal")],
            1000,
            recorder=MemoryLog(),
            explicit_resume=True,
            adapter=adapter,
        )
        assert result.record.route == point
        assert "denied goal" not in result.output
        assert not adapter.received


def test_capture_projection_carries_origin_and_exclusions_remove_entire_test(
    packet: HandoffPacket,
) -> None:
    blocks = packet_blocks(packet)
    projected = deliver(
        DESTINATION, blocks, 10_000, recorder=MemoryLog(), approval=ALL, explicit_resume=True
    )
    assert "private goal sentinel" in projected.output
    assert "private plan sentinel" in projected.output
    assert packet.selection.selected_checkpoint.session_id in projected.output
    hidden = deliver(
        DESTINATION,
        blocks,
        10_000,
        recorder=MemoryLog(),
        approval=ALL,
        explicit_resume=True,
        exclude_globs=("tests/**",),
    )
    assert "pytest" not in hidden.output
    assert "tests/test_login.py" not in hidden.output
    assert sha256_hex("pytest") not in hidden.output
    assert "missing or withheld evidence is unknown" in hidden.output


@pytest.mark.parametrize("path", ["src/x/../private.cfg", "src/./private.cfg"])
def test_literal_path_exclusion_checks_normalized_form(path: str) -> None:
    result = deliver(
        DESTINATION,
        [DeliveryBlock(Field.PATHS, "private detail", (path,))],
        1000,
        recorder=MemoryLog(),
        approval=ALL,
        explicit_resume=True,
        exclude_globs=("src/private.cfg",),
    )
    assert "private detail" not in result.output


def test_malformed_dependency_collection_cannot_silently_bypass_exclusions() -> None:
    with pytest.raises(ValueError, match="block"):
        DeliveryBlock(Field.TESTS, "private outcome", paths=".env")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="collection"):
        deliver(DESTINATION, (), 1000, recorder=MemoryLog(), exclude_globs="secret/**")  # type: ignore[arg-type]


def test_notice_rejects_task_id_with_trailing_newline() -> None:
    with pytest.raises(ValueError, match="notice"):
        ResumeNotice(ids.new_id() + "\n", 1)


@pytest.mark.parametrize(
    "text",
    [
        "cp src/x/../private.cfg /../tmp",
        "Read src/x/../private.cfg then clean tmp/../build",
    ],
)
@pytest.mark.parametrize("fallback", ["cli", "mcp"])
def test_later_parent_segment_cannot_cancel_excluded_prose_path(
    text: str, fallback: Literal["cli", "mcp"]
) -> None:
    adapter = FakeAdapter(unsupported=True)
    result = deliver(
        DESTINATION,
        [DeliveryBlock(Field.PLAN, text)],
        10_000,
        recorder=MemoryLog(),
        approval=ALL,
        explicit_resume=True,
        adapter=adapter,
        exclude_globs=("src/private.cfg",),
        fallback=fallback,
    )
    assert result.record.route == fallback
    assert "private.cfg" not in result.output
    assert all("private.cfg" not in payload for payload in adapter.received)


def test_packet_plan_items_cannot_cancel_each_others_excluded_paths(packet: HandoffPacket) -> None:
    plan = PlanSnapshot(
        "explicit_cli",
        clock.now(),
        (
            ("pending", "Rotate creds in config/x/../db.yml"),
            ("pending", "Clean up tmp/../build"),
        ),
    )
    adapter = FakeAdapter()
    result = deliver(
        DESTINATION,
        packet_blocks(replace(packet, plan=plan)),
        10_000,
        recorder=MemoryLog(),
        approval=Approval(DESTINATION, frozenset({Field.PLAN})),
        explicit_resume=True,
        adapter=adapter,
        exclude_globs=("config/db.yml",),
    )
    assert "db.yml" not in result.output
    assert all("db.yml" not in payload for payload in adapter.received)


@pytest.mark.parametrize(
    "pattern",
    [
        "/src/private.cfg",
        "./src/private.cfg",
        "src//private.cfg",
        "src/x/../private.cfg",
    ],
)
def test_configured_pattern_aliases_are_normalized_before_matching(pattern: str) -> None:
    result = deliver(
        DESTINATION,
        [DeliveryBlock(Field.PATHS, "private detail", ("src/private.cfg",))],
        1000,
        recorder=MemoryLog(),
        approval=ALL,
        explicit_resume=True,
        exclude_globs=(pattern,),
    )
    assert "private detail" not in result.output


@pytest.mark.parametrize(
    "pattern", ["/src/private.cfg", "./src/private.cfg", "src//private.cfg", "src/x/../private.cfg"]
)
def test_pattern_aliases_apply_through_packet_plan_projection(
    packet: HandoffPacket, pattern: str
) -> None:
    plan = PlanSnapshot("explicit_cli", clock.now(), (("pending", "Read src/private.cfg"),))
    result = deliver(
        DESTINATION,
        packet_blocks(replace(packet, plan=plan)),
        10_000,
        recorder=MemoryLog(),
        approval=Approval(DESTINATION, frozenset({Field.PLAN})),
        explicit_resume=True,
        exclude_globs=(pattern,),
    )
    assert "private.cfg" not in result.output


@pytest.mark.parametrize("pattern", ["/", "./", "a/..", "../private.cfg", "src/**/../private.cfg"])
def test_ambiguous_or_empty_normalized_patterns_fail_before_formatter(pattern: str) -> None:
    adapter = FakeAdapter()
    log = MemoryLog()
    with pytest.raises(ValueError, match="exclusion glob"):
        deliver(DESTINATION, (), 1000, recorder=log, adapter=adapter, exclude_globs=(pattern,))
    assert not adapter.received
    assert not log.records


def test_parent_traversal_is_withheld_even_for_public_paths_and_spaces() -> None:
    result = deliver(
        DESTINATION,
        [
            DeliveryBlock(Field.PLAN, "Read config dir/x/../public.cfg then clean tmp/../build"),
            DeliveryBlock(Field.GOAL, "public-goal"),
        ],
        10_000,
        recorder=MemoryLog(),
        approval=ALL,
        explicit_resume=True,
    )
    assert "public.cfg" not in result.output
    assert "public-goal" in result.output
    assert "withheld evidence is unknown" in result.output


def test_formatter_failure_receipt_has_payload_free_reason() -> None:
    result = deliver(DESTINATION, (), 1000, recorder=MemoryLog(), adapter=FakeAdapter(broken=True))
    assert result.record.route == "cli"
    assert result.record.reason == "formatter_error"
    assert "private adapter failure" not in repr(result.record)


@POSIX_PERMISSIONS
def test_all_new_log_directory_components_are_private(tmp_path: Path) -> None:
    path = tmp_path / "one" / "two" / "three" / "receipt.jsonl"
    deliver(DESTINATION, (), 1000, recorder=LocalDeliveryLog(path))
    for directory in (path.parent, path.parent.parent, path.parent.parent.parent):
        assert directory.stat().st_mode & 0o777 == 0o700


def test_log_refuses_symlink_ancestor_before_creating_children(tmp_path: Path) -> None:
    target = tmp_path / "real"
    target.mkdir(mode=0o700)
    alias = tmp_path / "alias"
    _symlink(alias, target, directory=True)
    with pytest.raises(OSError):
        deliver(DESTINATION, (), 1000, recorder=LocalDeliveryLog(alias / "child" / "receipt.jsonl"))
    assert not (target / "child").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no dir_fd support")
def test_log_opens_file_relative_to_checked_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / "checked"
    directory.mkdir(mode=0o700)
    moved = tmp_path / "moved"
    real_open = os.open

    def swap(
        path: str | os.PathLike[str], flags: int, mode: int = 0o777, *, dir_fd: int | None = None
    ) -> int:
        if path == "receipt.jsonl" and dir_fd is not None:
            directory.rename(moved)
            directory.mkdir(mode=0o700)
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "open", swap)
    deliver(DESTINATION, (), 1000, recorder=LocalDeliveryLog(directory / "receipt.jsonl"))
    assert (moved / "receipt.jsonl").exists()
    assert not (directory / "receipt.jsonl").exists()


@pytest.mark.parametrize("pattern_form,path_form", [("NFC", "NFD"), ("NFD", "NFC")])
@pytest.mark.parametrize("surface", ["dependency", "prose", "packet_plan"])
@pytest.mark.parametrize("unsupported", [False, True])
def test_unicode_equivalent_exclusions_apply_before_formatter_and_fallback(
    packet: HandoffPacket,
    pattern_form: Literal["NFC", "NFD"],
    path_form: Literal["NFC", "NFD"],
    surface: str,
    unsupported: bool,
) -> None:
    pattern = unicodedata.normalize(pattern_form, "src/café.cfg")
    path = unicodedata.normalize(path_form, "src/café.cfg")
    blocks: tuple[DeliveryBlock, ...]
    if surface == "dependency":
        blocks = (DeliveryBlock(Field.PATHS, "private detail", (path,)),)
    elif surface == "prose":
        blocks = (DeliveryBlock(Field.PLAN, "Read " + path + ": private detail"),)
    else:
        plan = PlanSnapshot(
            "explicit_cli", clock.now(), (("pending", "Read " + path + ": private detail"),)
        )
        blocks = packet_blocks(replace(packet, plan=plan))
    adapter = FakeAdapter(unsupported=unsupported)
    result = deliver(
        DESTINATION,
        blocks,
        10_000,
        recorder=MemoryLog(),
        approval=Approval(DESTINATION, frozenset({Field.PLAN, Field.PATHS})),
        explicit_resume=True,
        adapter=adapter,
        fallback="mcp",
        exclude_globs=(pattern,),
    )
    assert result.record.route == ("mcp" if unsupported else "hook")
    assert "private detail" not in result.output
    assert all("private detail" not in payload for payload in adapter.received)


def test_unicode_normalization_does_not_rewrite_approved_visible_text() -> None:
    path = unicodedata.normalize("NFD", "src/café.cfg")
    block = DeliveryBlock(Field.PATHS, path, (path,))
    result = deliver(
        DESTINATION,
        [block],
        1000,
        recorder=MemoryLog(),
        approval=ALL,
        explicit_resume=True,
    )
    assert "\\u0301" in result.output
    assert "\\u00e9" not in result.output
    assert block.text == path and block.paths == (path,)


@pytest.mark.parametrize(
    ("dependency", "pattern"),
    [
        ("secrets", "**/secrets/**"),
        ("a/secrets", "**/secrets/**"),
        ("build", "build/**"),
        ("BUILD", "/build/**"),
        ("build/out/app.bin", "build/**"),
    ],
)
def test_trailing_globstar_also_hides_the_directory_itself(dependency: str, pattern: str) -> None:
    # Parity with capture.policy.glob_match: "dir/**" matches "dir" as well.
    for blocks in (
        [DeliveryBlock(Field.PATHS, "private detail", (dependency,))],
        [DeliveryBlock(Field.PLAN, f"private detail: clean {dependency} first")],
    ):
        adapter = FakeAdapter()
        result = deliver(
            DESTINATION,
            blocks,
            1000,
            recorder=MemoryLog(),
            approval=ALL,
            explicit_resume=True,
            adapter=adapter,
            exclude_globs=(pattern,),
        )
        assert "private detail" not in result.output
        assert all("private detail" not in payload for payload in adapter.received)


def test_trailing_globstar_directory_is_hidden_in_projected_plan_and_fallback(
    packet: HandoffPacket,
) -> None:
    plan = PlanSnapshot("explicit_cli", clock.now(), (("pending", "Delete build before release"),))
    adapter = FakeAdapter(qualified=False)
    result = deliver(
        DESTINATION,
        packet_blocks(replace(packet, plan=plan)),
        10_000,
        recorder=MemoryLog(),
        approval=Approval(DESTINATION, frozenset({Field.PLAN})),
        explicit_resume=True,
        adapter=adapter,
        fallback="mcp",
        exclude_globs=("build/**",),
    )
    assert result.record.route == "mcp"
    assert "Delete build" not in result.output
    assert not adapter.received


def test_trailing_globstar_does_not_hide_unrelated_paths() -> None:
    result = deliver(
        DESTINATION,
        [DeliveryBlock(Field.PATHS, "public detail", ("src/app.py",))],
        1000,
        recorder=MemoryLog(),
        approval=ALL,
        explicit_resume=True,
        exclude_globs=("build/**",),
    )
    assert "public detail" in result.output


@pytest.mark.parametrize("unsupported", [False, True])
@pytest.mark.parametrize("surface", ["dependency", "prose"])
def test_literal_bracket_exclusion_matches_capture_semantics(
    surface: str, unsupported: bool
) -> None:
    # capture.policy.glob_match treats "[draft]" literally; egress must too.
    from parallax.capture.policy import glob_match

    name = "reports/[draft].txt"
    assert glob_match(name, name)
    blocks = (
        [DeliveryBlock(Field.PATHS, "private detail", (name,))]
        if surface == "dependency"
        else [DeliveryBlock(Field.PLAN, f"private detail in {name}")]
    )
    adapter = FakeAdapter(unsupported=unsupported)
    result = deliver(
        DESTINATION,
        blocks,
        1000,
        recorder=MemoryLog(),
        approval=ALL,
        explicit_resume=True,
        adapter=adapter,
        fallback="mcp",
        exclude_globs=(name,),
    )
    assert result.record.route == ("mcp" if unsupported else "hook")
    assert "private detail" not in result.output
    assert all("private detail" not in payload for payload in adapter.received)


def test_bracket_exclusion_still_hides_character_class_matches() -> None:
    result = deliver(
        DESTINATION,
        [DeliveryBlock(Field.PATHS, "private detail", ("reports/d.txt",))],
        1000,
        recorder=MemoryLog(),
        approval=ALL,
        explicit_resume=True,
        exclude_globs=("reports/[draft].txt",),
    )
    assert "private detail" not in result.output


@pytest.mark.parametrize("provenance", ["established", "uncertain"])
def test_plan_block_carries_its_provenance_without_labels_approval(
    packet: HandoffPacket, provenance: Literal["established", "uncertain"]
) -> None:
    approval = Approval(DESTINATION, frozenset({Field.PLAN}))
    result = deliver(
        DESTINATION,
        packet_blocks(replace(packet, plan_provenance=provenance)),
        10_000,
        recorder=MemoryLog(),
        approval=approval,
        explicit_resume=True,
    )
    plan_lines = [line for line in result.output.splitlines() if line.startswith("plan: ")]
    assert len(plan_lines) == 1
    assert f'\\"provenance\\": \\"{provenance}\\"' in plan_lines[0]
    assert not any(line.startswith("labels: ") for line in result.output.splitlines())


@pytest.mark.parametrize(
    "text",
    [
        "A valid_cursor control passes",
        "invalid_cursor raises RangeError",
        "process.env.CURSOR is unset",
        "join on user_id_list and paid_at",
        "Grid_view renders",
        "my_secrets_helper() is unrelated",
    ],
)
def test_default_exclusions_do_not_match_inside_ordinary_identifiers(text: str) -> None:
    assert not is_excluded(text)
    result = deliver(
        DESTINATION,
        [DeliveryBlock(Field.PLAN, text)],
        1000,
        recorder=MemoryLog(),
        approval=ALL,
        explicit_resume=True,
    )
    assert text in result.output


@pytest.mark.parametrize(
    "text",
    [
        "cat ~/.ssh/id_rsa",
        "copied `id_ed25519` to the host",
        "Read .env, then continue",
        "values live in (config/.env.local).",
        "the cert is server.pem.",
        r"C:\Users\dev\.ssh\id_rsa",
        '{"ref": "keys/deploy.key"}',
        "see **secrets/prod.cfg**",
    ],
)
def test_default_exclusions_still_match_paths_in_prose(text: str) -> None:
    assert is_excluded(text)


def test_exclusion_glob_with_spaces_keeps_substring_matching() -> None:
    assert is_excluded("Open private notes/today.txt", ("private notes/**",))
    assert not is_excluded("Open public notes/today.txt", ("private notes/**",))


@pytest.mark.parametrize(
    "text", ["private notes.txt", "Summary: see private notes.txt for details"]
)
def test_wildcard_matches_filenames_containing_spaces(text: str) -> None:
    assert is_excluded(text, ("private*.txt",))


def test_wildcard_with_spaces_withholds_block_by_dependency_path() -> None:
    result = deliver(
        DESTINATION,
        [
            DeliveryBlock(Field.PATHS, "an ordinary description", ("private notes.txt",)),
            DeliveryBlock(Field.GOAL, "public-goal"),
        ],
        1000,
        recorder=MemoryLog(),
        approval=ALL,
        explicit_resume=True,
        exclude_globs=("private*.txt",),
    )
    assert "ordinary description" not in result.output
    assert "public-goal" in result.output


@pytest.mark.parametrize("text", [".env:12", "crash at config/.env:12:3", '{"msg": "line\n.env"}'])
def test_source_location_suffixes_and_json_escapes_still_match(text: str) -> None:
    assert is_excluded(text)
