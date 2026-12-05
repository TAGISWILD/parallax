"""Explicit local-worker commands; no hook or opportunistic model invocation."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, ParamSpec, TypeVar

if TYPE_CHECKING:
    from parallax.contracts.policy import CapturePolicy
    from parallax.distill.store import JobStore

import typer

from parallax.flags import load_flags

app = typer.Typer(help="Optional local-model worker. No hosted providers or API keys.")
consent_app = typer.Typer(help="Consent for one exact local endpoint/model identity.")
app.add_typer(consent_app, name="consent")


P = ParamSpec("P")
R = TypeVar("R")


def safe(fn: Callable[P, R]) -> Callable[P, R]:
    @wraps(fn)
    def invoke(*args: P.args, **kwargs: P.kwargs) -> R:
        from parallax.contracts.store import StoreError

        try:
            return fn(*args, **kwargs)
        except (StoreError, OSError, ValueError) as exc:
            typer.echo("distill: " + json.dumps(str(exc), ensure_ascii=True), err=True)
            raise typer.Exit(2) from None

    return invoke


@contextmanager
def jobs() -> Iterator[JobStore]:
    from parallax.distill.store import JobStore
    from parallax.store.sqlite import SqliteLedgerStore

    with SqliteLedgerStore() as ledger:
        yield JobStore(ledger)


def policy(ctx: typer.Context, store: JobStore, session_id: str) -> CapturePolicy:
    from parallax.distill.policy import source_policy

    if not load_flags(cwd(ctx)).distill:
        raise ValueError("distillation was disabled during processing")
    return source_policy(store.ledger, session_id)


def emit(value: object) -> None:
    typer.echo(json.dumps(value, sort_keys=True, ensure_ascii=True))


def cwd(ctx: typer.Context) -> Path:
    return Path(ctx.find_root().obj)


@consent_app.command("grant")
@safe
def grant(
    provider: Annotated[str, typer.Option()],
    fields: Annotated[list[str] | None, typer.Option("--payload-class")] = None,
) -> None:
    from parallax.distill.minimise import CLASSES

    with jobs() as store:
        generation = store.grant(provider, frozenset(CLASSES if fields is None else fields))
        emit({"schema_version": 1, "provider": provider, "generation": generation})


@consent_app.command("withdraw")
@safe
def withdraw(provider: Annotated[str, typer.Option()]) -> None:
    with jobs() as store:
        store.withdraw(provider)
        emit({"schema_version": 1, "withdrawn": True})


@consent_app.command("status")
@safe
def consent_status(provider: Annotated[str, typer.Option()]) -> None:
    with jobs() as store:
        emit({"schema_version": 1, "consent": store.consent(provider)})


@app.command("identity")
@safe
def identity(endpoint: str, model: str) -> None:
    # Identification alone never initiates a request.
    from parallax.distill.transport import LoopbackTransport

    transport = LoopbackTransport(endpoint, model, local_only_server=True)
    emit({"provider": transport.provider, "requires_local_only_daemon": True})


@app.command("enqueue")
@safe
def enqueue(
    ctx: typer.Context,
    session: Annotated[str, typer.Option()],
    checkpoint: Annotated[str, typer.Option()],
    provider: Annotated[str, typer.Option()],
) -> None:
    if not load_flags(cwd(ctx)).distill:
        raise typer.BadParameter("enable PARALLAX_DISTILL=1 for optional queue work")
    with jobs() as store:
        result = store.admit(provider, session, checkpoint, policy(ctx, store, session))
        emit({"schema_version": 1, "result": result})


@app.command("run")
@safe
def run(
    ctx: typer.Context,
    endpoint: Annotated[str, typer.Option()],
    model: Annotated[str, typer.Option()],
    local_only_server: Annotated[bool, typer.Option("--local-only-server")] = False,
) -> None:
    if not load_flags(cwd(ctx)).distill:
        raise typer.BadParameter("enable PARALLAX_DISTILL=1; the worker is off by default")
    from parallax.distill.transport import LoopbackTransport
    from parallax.distill.worker import Worker

    transport = LoopbackTransport(endpoint, model, local_only_server=local_only_server)
    with jobs() as store:
        emit(
            {
                "schema_version": 1,
                "result": Worker(
                    store, transport, lambda session_id: policy(ctx, store, session_id)
                ).run_once(),
            }
        )


@app.command("status")
@safe
def status() -> None:
    with jobs() as store:
        emit(store.status())


@app.command("drafts")
@safe
def drafts() -> None:
    """Explicit private inspection of quarantined proposals; no automatic reuse."""
    with jobs() as store:
        emit({"schema_version": 1, "drafts": store.drafts()})


@app.command("materialize")
@safe
def materialize(
    ctx: typer.Context,
    job: Annotated[str, typer.Option()],
    author: Annotated[str, typer.Option()],
) -> None:
    """Create one quarantined CardStore draft; does not approve or release it."""
    with jobs() as store:
        with store.ledger.read_connection() as c:
            source = c.execute(
                "SELECT source_session_id,expires_at FROM hosted_job WHERE job_id=?", (job,)
            ).fetchone()
        if source is None:
            raise ValueError("unknown distillation job")
        typer.echo(
            f"Source deadline: {source[1]}; materialization and later human edits do not extend it.",
            err=True,
        )
        revision = store.materialize(job, author, policy(ctx, store, source[0]))
        emit(
            {
                "schema_version": 1,
                "card_id": revision.card_id,
                "revision_id": revision.revision_id,
                "state": "quarantined_draft",
                "source_expires_at": source[1],
            }
        )


@app.command("suppress-source")
@safe
def suppress(session: Annotated[str, typer.Option()]) -> None:
    """Purge P5 jobs/proposals for a session; does not delete P1's capture records."""
    with jobs() as store:
        emit(
            {
                "schema_version": 1,
                "generation": store.suppress_source(session),
                "scope": "distillation_only",
            }
        )


@app.command("ablation-report")
@safe
def ablation_report(
    observations: Path,
    training_repository: Annotated[list[str] | None, typer.Option("--training-repository")] = None,
) -> None:
    """Account for supplied held-out measurements; never declares M2 passed."""
    from parallax.distill.ablations import report

    with observations.open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError("ablation input exceeds 1 MiB")
    rows = json.loads(raw)
    emit(report(rows, set(training_repository or ())))
