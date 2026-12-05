from __future__ import annotations

import http.client
import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from parallax.contracts import clock
from parallax.contracts.policy import CapturePolicy
from parallax.distill.minimise import CLASSES, encode, minimise
from parallax.distill.store import JobStore
from parallax.distill.transport import (
    HttpPending,
    LoopbackTransport,
    RecordingTransport,
    TransportError,
)
from parallax.distill.worker import Worker
from parallax.store.errors import StoreFullError
from parallax.store.sqlite import SqliteLedgerStore
from tests.parallax.unit.handoff.test_packet_render import make_world


@pytest.mark.parametrize("status", [404, 500])
def test_http_rejection_survives_interrupted_body(
    status: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection = http.client.HTTPConnection("127.0.0.1")
    partial = b"partial response"
    closed: list[bool] = []

    def interrupted(_limit: int) -> bytes:
        raise http.client.IncompleteRead(partial, 99)

    monkeypatch.setattr(
        connection, "getresponse", lambda: SimpleNamespace(status=status, read=interrupted)
    )
    monkeypatch.setattr(connection, "close", lambda: closed.append(True))
    with pytest.raises(TransportError) as caught:
        HttpPending(connection).finish()
    assert caught.value.initiated
    assert caught.value.ambiguous is (status != 404)
    assert caught.value.response_bytes == len(partial)
    assert closed == [True]


@pytest.fixture
def world(tmp_path: Path) -> Iterator[Any]:
    with SqliteLedgerStore(tmp_path / "store") as ledger:
        w = make_world(ledger)
        store = JobStore(ledger)
        store.grant("fixture", CLASSES)
        yield w, store


def good(w: Any) -> bytes:
    return encode(
        {
            "question": "What should be checked?",
            "proposed_conclusion": "Investigate the recorded failure; unverified proposal.",
            "rejected_options": [],
            "evidence_refs": [w.selection.selected_checkpoint.checkpoint_id],
        }
    )


def admit(w: Any, s: JobStore) -> str:
    cp = w.selection.selected_checkpoint
    return s.admit("fixture", cp.session_id, cp.checkpoint_id, CapturePolicy())


def test_minimiser_never_copies_prompts_plans_paths_commands_or_secrets(world: Any) -> None:
    w, _s = world
    cp = w.selection.selected_checkpoint
    action = cp.actions[0]
    assert action.test is not None
    bad = replace(
        action,
        target="secrets/prod.env",
        test=replace(
            action.test, environment_summary="password=hunter2", scope="/transcript/secret.jsonl"
        ),
    )
    raw = minimise(replace(cp, actions=(bad,)), CLASSES, CapturePolicy())
    for secret in (b"secrets", b"hunter2", b"transcript", b"pytest", b"plan"):
        assert secret not in raw
    assert json.loads(raw)["results"] == {}
    assert json.loads(raw)["action_categories"] == {}
    assert json.loads(raw)["outcome_summaries"] == []


def test_queue_cursor_and_loss_are_atomic_and_do_not_reopen_source(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    w, s = world

    def fail(*args: Any, **kwargs: Any) -> bytes:
        raise ValueError("secret source content never goes in a marker")

    monkeypatch.setattr("parallax.distill.store.minimise", fail)
    assert admit(w, s) == "minimisation_failed"
    assert admit(w, s) == "already_processed"
    with s.ledger.read_connection() as c:
        assert c.execute("SELECT COUNT(*) FROM hosted_job").fetchone()[0] == 0
        marker = c.execute("SELECT * FROM job_loss_marker").fetchone()
        assert "secret source content" not in str(marker)
        assert c.execute("SELECT checkpoint_seq FROM distill_cursor").fetchone()[0] == 1


def test_storage_failure_does_not_pretend_cursor_or_marker_committed(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    w, s = world

    def full(*args: Any, **kwargs: Any) -> bytes:
        raise StoreFullError("fixture full")

    monkeypatch.setattr("parallax.distill.store.minimise", full)
    with pytest.raises(StoreFullError):
        admit(w, s)
    with s.ledger.read_connection() as c:
        assert c.execute("SELECT COUNT(*) FROM distill_cursor").fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM job_loss_marker").fetchone()[0] == 0


def test_success_stays_quarantined_and_never_creates_approved_cards(world: Any) -> None:
    w, s = world
    assert admit(w, s) == "queued"
    t = RecordingTransport("fixture", good(w))
    assert Worker(s, t, lambda _session: CapturePolicy()).run_once() == "draft_staged"
    assert len(t.started) == 1 and len(s.drafts()) == 1
    assert s.status()["queued_bytes"] == 0
    with s.ledger.read_connection() as c:
        assert c.execute("SELECT COUNT(*) FROM card").fetchone()[0] == 0
    s.withdraw("fixture")
    assert s.drafts() == []
    assert s.grant("fixture", CLASSES) == 2
    assert Worker(s, t, lambda _session: CapturePolicy()).run_once() == "idle"
    assert admit(w, s) == "already_processed"


@pytest.mark.parametrize("change", ["withdraw", "delete"])
@pytest.mark.parametrize("when", ["before", "during"])
def test_generation_fence_at_initiation_and_output(world: Any, change: str, when: str) -> None:
    w, s = world
    assert admit(w, s) == "queued"

    def mutate() -> None:
        if change == "withdraw":
            s.withdraw("fixture")
        else:
            s.suppress_source(w.selection.source_session.session_id)

    t = RecordingTransport(
        "fixture",
        good(w),
        before=mutate if when == "before" else None,
        during=mutate if when == "during" else None,
    )
    result = Worker(s, t, lambda _session: CapturePolicy()).run_once()
    assert result == ("suppressed_before_start" if when == "before" else "suppressed_after_start")
    assert len(t.started) == (0 if when == "before" else 1)
    assert not s.drafts()
    assert s.status()["queued_bytes"] == 0


def test_queue_bounds_and_ttl_from_capture_not_admission(
    world: Any, fake_clock: clock.FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    w, s = world
    monkeypatch.setattr("parallax.distill.store.QUEUE_BYTES", 1)
    assert admit(w, s) == "queue_full"
    cp = s.ledger.commit_checkpoint(replace(w.selection.selected_checkpoint, checkpoint_id=""))
    fake_clock.advance(timedelta(hours=25))
    assert (
        s.admit("fixture", cp.session_id, cp.checkpoint_id, CapturePolicy())
        == "expired_at_admission"
    )
    assert s.status()["loss_markers"] == 2


def test_expiry_after_downtime_is_purged_before_dispatch(
    world: Any, fake_clock: clock.FakeClock
) -> None:
    w, s = world
    assert admit(w, s) == "queued"
    fake_clock.advance(timedelta(hours=25))
    t = RecordingTransport("fixture", good(w))
    assert Worker(s, t, lambda _session: CapturePolicy()).run_once() == "idle"
    assert not t.started and s.status()["queued_bytes"] == 0


def test_timeout_after_possible_external_commit_has_bounded_costed_retries(world: Any) -> None:
    w, s = world
    admit(w, s)
    t = RecordingTransport("fixture", b"", fail=True)
    worker = Worker(s, t, lambda _session: CapturePolicy())
    assert worker.run_once() == "ambiguous"
    assert worker.run_once() == "ambiguous"
    assert worker.run_once() == "idle"
    assert len(t.started) == 2
    assert s.status()["possible_duplicate_attempts"] == 1
    assert s.status()["queued_bytes"] == 0


def test_restart_recovers_ambiguous_attempt_without_reviving_withdrawn_generation(
    world: Any,
) -> None:
    w, s = world
    admit(w, s)
    with s.ledger.write_transaction() as c:
        c.execute("UPDATE hosted_job SET state='dispatching',attempts=1")
        job_id = c.execute("SELECT job_id FROM hosted_job").fetchone()[0]
        c.execute(
            "INSERT INTO dispatch_attempt VALUES ('fixture',?,?,NULL,'initiated',10,0,0)",
            (job_id, clock.now()),
        )
    t = RecordingTransport("fixture", good(w))
    assert Worker(s, t, lambda _session: CapturePolicy()).run_once() == "draft_staged"
    assert s.status()["possible_duplicate_attempts"] == 1
    s.withdraw("fixture")
    assert not s.drafts()


@pytest.mark.parametrize("kind", ["oversized", "bad_json", "foreign_evidence", "secret"])
def test_invalid_model_output_never_becomes_a_draft(world: Any, kind: str) -> None:
    w, s = world
    admit(w, s)
    raw = good(w)
    if kind == "oversized":
        raw = b"x" * 8193
    if kind == "bad_json":
        raw = b"not JSON"
    if kind == "foreign_evidence":
        data = json.loads(raw)
        data["evidence_refs"] = ["not admitted"]
        raw = encode(data)
    if kind == "secret":
        data = json.loads(raw)
        data["proposed_conclusion"] = "password=private"
        raw = encode(data)
    t = RecordingTransport("fixture", raw)
    assert Worker(s, t, lambda _session: CapturePolicy()).run_once() == "invalid_response"
    assert not s.drafts()
    with s.ledger.read_connection() as c:
        assert c.execute("SELECT response_bytes FROM dispatch_attempt").fetchone()[0] == len(raw)


@pytest.mark.parametrize("change", ["withdraw", "suppress"])
@pytest.mark.parametrize("failure", ["malformed", "timeout"])
def test_response_failure_preserves_discarded_job_and_finalizes_receipt(
    world: Any, change: str, failure: str
) -> None:
    w, store = world
    assert admit(w, store) == "queued"

    def discard() -> None:
        if change == "withdraw":
            store.withdraw("fixture")
        else:
            store.suppress_source(w.selection.selected_checkpoint.session_id)
        assert store.status()["states"] == {"discarded": 1}

    raw = b"invalid response" if failure == "malformed" else b""
    transport = RecordingTransport("fixture", raw, during=discard, fail=failure == "timeout")
    result = Worker(store, transport, lambda _session: CapturePolicy()).run_once()
    assert result == ("invalid_response" if failure == "malformed" else "ambiguous")
    with store.ledger.read_connection() as c:
        assert c.execute("SELECT state,length(payload),attempts FROM hosted_job").fetchone() == (
            "discarded",
            0,
            1,
        )
        outcome, finished, received = c.execute(
            "SELECT outcome,finished_at,response_bytes FROM dispatch_attempt"
        ).fetchone()
    assert outcome == ("failed" if failure == "malformed" else "ambiguous")
    assert finished is not None
    assert received == len(raw)
    assert not store.drafts()
    assert Worker(store, transport, lambda _session: CapturePolicy()).run_once() == "idle"
    assert len(transport.started) == 1


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/api/generate",
        "http://localhost/api/generate",
        "http://127.0.0.1.example.com/api/generate",
        "http://user:pass@127.0.0.1/api/generate",
        "http://127.0.0.1/api/generate?x=y",
        "http://192.168.1.2/api/generate",
    ],
)
def test_local_transport_rejects_remote_dns_credentials_and_redirect_inputs(url: str) -> None:
    with pytest.raises(ValueError):
        LoopbackTransport(url, "local-model")


@pytest.mark.parametrize(
    ("url", "port"),
    [
        ("http://127.0.0.1/api/generate", 11434),
        ("http://127.0.0.1:8080/api/generate", 8080),
        ("http://[::1]:11434/api/generate", 11434),
    ],
)
def test_local_transport_connects_to_the_consented_port(url: str, port: int) -> None:
    transport = LoopbackTransport(url, "local-model", local_only_server=True)
    assert transport.port == port
    assert url in transport.provider


@pytest.mark.parametrize("url", ["http://127.0.0.1:0/api/generate", "http://[::1]:0/api/generate"])
def test_local_transport_rejects_explicit_port_zero(url: str) -> None:
    # Port 0 used to be kept in the consent identity but connected to 11434.
    with pytest.raises(ValueError, match="port"):
        LoopbackTransport(url, "local-model", local_only_server=True)


def test_current_policy_is_reapplied_to_response_and_dispatch(world: Any) -> None:
    w, s = world
    admit(w, s)
    policy = CapturePolicy(exclude_globs=("Investigate",))
    t = RecordingTransport("fixture", good(w))
    assert Worker(s, t, lambda _session: policy).run_once() == "invalid_response"
    assert not s.drafts()


def test_cursor_cannot_skip_unadmitted_checkpoints(world: Any) -> None:
    w, s = world
    cp = s.ledger.commit_checkpoint(replace(w.selection.selected_checkpoint, checkpoint_id=""))
    with pytest.raises(ValueError, match="source order"):
        s.admit("fixture", cp.session_id, cp.checkpoint_id, CapturePolicy())
    assert admit(w, s) == "queued"
    assert s.admit("fixture", cp.session_id, cp.checkpoint_id, CapturePolicy()) == "queued"


def test_local_daemon_must_be_explicitly_confirmed_and_cloud_model_is_rejected() -> None:
    with pytest.raises(ValueError):
        LoopbackTransport("http://127.0.0.1:11434/api/generate", "llama3")
    with pytest.raises(ValueError):
        LoopbackTransport(
            "http://127.0.0.1:11434/api/generate", "model:cloud", local_only_server=True
        )


@pytest.mark.parametrize("status", [200, 404, 500])
def test_real_loopback_http_no_proxy_and_no_transaction_across_body_wait(
    world: Any, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    import http.server
    import threading

    w, s = world
    requests = []
    reply = (
        encode({"done": True, "response": good(w).decode()})
        if status == 200
        else encode({"error": "model not found" if status == 404 else "server failed"})
    )

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            # The generation-check transaction must have committed before bytes
            # reach the server. Withdrawal is allowed before its response ends.
            with SqliteLedgerStore(s.ledger.root) as other, other.write_transaction() as c:
                assert c.execute("SELECT state FROM hosted_job").fetchone()[0] == "dispatching"
            body = self.rfile.read(int(self.headers["Content-Length"]))
            requests.append(json.loads(body))
            self.send_response(status)
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, *args: Any) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        transport = LoopbackTransport(
            f"http://127.0.0.1:{server.server_port}/api/generate",
            "fixture-model",
            local_only_server=True,
        )
        s.grant(transport.provider, CLASSES)
        cp = w.selection.selected_checkpoint
        assert (
            s.admit(transport.provider, cp.session_id, cp.checkpoint_id, CapturePolicy())
            == "queued"
        )
        monkeypatch.setenv("HTTP_PROXY", "http://remote.invalid:9999")
        worker = Worker(s, transport, lambda _session: CapturePolicy())
        assert (
            worker.run_once()
            == {200: "draft_staged", 404: "failed_after_start", 500: "ambiguous"}[status]
        )
        assert requests[0]["stream"] is False
        assert len(s.drafts()) == (1 if status == 200 else 0)
        with s.ledger.read_connection() as c:
            assert c.execute("SELECT response_bytes FROM dispatch_attempt").fetchone()[0] == len(
                reply
            )
            assert (
                c.execute("SELECT outcome FROM dispatch_attempt").fetchone()[0]
                == {200: "accepted", 404: "failed", 500: "ambiguous"}[status]
            )
        assert s.status()["attempts"] == 1
        assert s.status()["possible_duplicate_attempts"] == 0
        assert worker.run_once() == ("ambiguous" if status == 500 else "idle")
        assert len(requests) == (2 if status == 500 else 1)
        assert s.status()["possible_duplicate_attempts"] == (1 if status == 500 else 0)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_oversized_input_records_loss_without_partial_job(world: Any) -> None:
    w, s = world
    cp = s.ledger.commit_checkpoint(
        replace(
            w.selection.selected_checkpoint,
            checkpoint_id="",
            actions=w.selection.selected_checkpoint.actions * 1000,
        )
    )
    admit(w, s)
    assert (
        s.admit("fixture", cp.session_id, cp.checkpoint_id, CapturePolicy())
        == "minimisation_failed"
    )
    with s.ledger.read_connection() as c:
        assert c.execute("SELECT COUNT(*) FROM hosted_job").fetchone()[0] == 1
        assert c.execute("SELECT checkpoint_seq FROM distill_cursor").fetchone()[0] == 2


def test_worker_lease_prevents_a_second_worker_stealing_an_initiated_job(world: Any) -> None:
    from parallax.store.errors import MigrationLockedError
    from parallax.store.lock import FileLock

    w, s = world
    admit(w, s)
    transport = RecordingTransport("fixture", good(w))
    with FileLock(s.ledger.root / "distill-worker.lock", 100), pytest.raises(MigrationLockedError):
        Worker(s, transport, lambda _session: CapturePolicy()).run_once()
    assert not transport.started


def test_low_disk_stops_optional_admission_without_false_cursor_commit(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    w, s = world
    monkeypatch.setattr(
        "parallax.distill.store.shutil.disk_usage", lambda _: SimpleNamespace(free=0)
    )
    with pytest.raises(StoreFullError):
        admit(w, s)
    with s.ledger.read_connection() as c:
        assert c.execute("SELECT COUNT(*) FROM distill_cursor").fetchone()[0] == 0


def test_late_checkpoint_does_not_reset_source_action_ttl(
    world: Any, fake_clock: clock.FakeClock
) -> None:
    from parallax.contracts.records import CapturedEvent, EventKind

    w, s = world
    # A delayed checkpoint captures an action that was observed more than 24h ago.
    cp = w.selection.selected_checkpoint
    s.ledger.ingest(
        CapturedEvent(
            cp.session_id,
            EventKind.COMMAND_FINISHED,
            "delayed-action",
            None,
            clock.now(),
            {"program": "pytest"},
        )
    )
    fake_clock.advance(timedelta(hours=25))
    delayed = s.ledger.commit_checkpoint(
        replace(cp, checkpoint_id="", source_first="delayed-action", source_last="delayed-action")
    )
    assert admit(w, s) == "expired_at_admission"
    assert (
        s.admit("fixture", delayed.session_id, delayed.checkpoint_id, CapturePolicy())
        == "expired_at_admission"
    )


def test_excluded_action_does_not_leak_associated_result_or_count(world: Any) -> None:
    w, _store = world
    cp = w.selection.selected_checkpoint
    hidden = replace(cp.actions[0], target="Secrets/prod.env")
    result = json.loads(
        minimise(
            replace(cp, actions=(hidden,)), CLASSES, CapturePolicy(exclude_globs=("secrets/**",))
        )
    )
    assert result["results"] == {} and result["outcome_summaries"] == []


@pytest.mark.parametrize("when", ["before", "during"])
def test_exclusions_changed_after_admission_suppress_associated_source_metadata(
    world: Any, when: str
) -> None:
    w, s = world
    admit(w, s)
    current = [CapturePolicy()]

    def change() -> None:
        current[0] = CapturePolicy(exclude_globs=("pytest",))

    transport = RecordingTransport(
        "fixture",
        good(w),
        before=change if when == "before" else None,
        during=change if when == "during" else None,
    )
    result = Worker(s, transport, lambda _session: current[0]).run_once()
    assert result in {"failed_before_start", "suppressed_after_start"}
    assert len(transport.started) == (0 if when == "before" else 1)
    assert not s.drafts()


def test_untraceable_imported_actions_do_not_get_a_fresh_ttl(world: Any) -> None:
    w, s = world
    admit(w, s)
    cp = s.ledger.commit_checkpoint(
        replace(
            w.selection.selected_checkpoint, checkpoint_id="", source_first=None, source_last=None
        )
    )
    assert (
        s.admit("fixture", cp.session_id, cp.checkpoint_id, CapturePolicy())
        == "capture_time_unavailable"
    )


def test_busy_authorization_does_not_send_or_count_an_ambiguous_retry(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from parallax.store.errors import StoreBusyError

    w, s = world
    admit(w, s)
    original = s.projection_matches
    calls = []

    def check(*args: Any, **kwargs: Any) -> bool:
        calls.append(1)
        if len(calls) == 2:
            raise StoreBusyError("fixture busy at authorization")
        return bool(original(*args, **kwargs))

    monkeypatch.setattr(s, "projection_matches", check)
    transport = RecordingTransport("fixture", good(w))
    assert (
        Worker(s, transport, lambda _session: CapturePolicy()).run_once() == "failed_before_start"
    )
    assert not transport.started and s.status()["possible_duplicate_attempts"] == 0


def test_local_connection_is_closed_when_authorization_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = []

    class Connection:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def connect(self) -> None:
            pass

        def close(self) -> None:
            closed.append(True)

    monkeypatch.setattr("parallax.distill.transport.http.client.HTTPConnection", Connection)

    def fail() -> bool:
        raise RuntimeError("fixture authorization failed")

    transport = LoopbackTransport(
        "http://127.0.0.1:11434/api/generate", "fixture", local_only_server=True
    )
    with pytest.raises(RuntimeError):
        transport.begin(b"{}", fail)
    assert closed == [True]
