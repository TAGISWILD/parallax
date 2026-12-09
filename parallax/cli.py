"""Explicit local CLI; provider output goes through P2 delivery policy."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, redirect_stdout
from functools import wraps
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, ParamSpec, TypeVar

import typer
from rich.console import Console

from parallax import __version__
from parallax.context.cli import app as context_app
from parallax.contracts.store import StoreError
from parallax.distill.cli import app as distill_app
from parallax.flags import FlagError, load_flags
from parallax.understanding.cli import app as understanding_app

if TYPE_CHECKING:
    from parallax.handoff.cli_service import Context
    from parallax.sync.outbox import Outbox
    from parallax.sync.transport import TandemTransport

DISABLED_MESSAGE = (
    "Parallax is disabled. Enable it with PARALLAX=1 or `parallax = true` under "
    "[tool.prism] in pyproject.toml."
)
app = typer.Typer(
    name="parallax",
    invoke_without_command=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)
repo_app = typer.Typer(help="Register repository/worktree identity.")
task_app = typer.Typer(help="Select tasks and record explicit requests.")
handoff_app = typer.Typer(help="Inspect private local handoff history.")
worktree_app = typer.Typer(help="Create isolated worktrees for concurrent agents.")
sync_app = typer.Typer(help="Publish cards and deliberately pull current team projections.")
note_app = typer.Typer(help="Working notes: what an agent was doing and planned next (D19).")
app.add_typer(repo_app, name="repo")
app.add_typer(task_app, name="task")
app.add_typer(handoff_app, name="handoff")
app.add_typer(worktree_app, name="worktree")
app.add_typer(sync_app, name="sync")
app.add_typer(note_app, name="note")
# Registration imports only command definitions; no store/model I/O.

app.add_typer(distill_app, name="distill")
app.add_typer(understanding_app, name="understanding")
app.add_typer(context_app, name="context")
out = Console(markup=False, highlight=False)
err = Console(stderr=True, markup=False, highlight=False)
P = ParamSpec("P")
R = TypeVar("R")


def guarded(fn: Callable[P, R]) -> Callable[P, R]:
    @wraps(fn)
    def run(*args: P.args, **kwargs: P.kwargs) -> R:
        from parallax.capture.identity import IdentityError
        from parallax.contracts.store import StoreError
        from parallax.observe.git import GitError
        from parallax.sync.transport import SyncReadError

        try:
            return fn(*args, **kwargs)
        except (StoreError, IdentityError, GitError, SyncReadError, ValueError, OSError) as exc:
            err.print("parallax: " + json.dumps(str(exc), ensure_ascii=True))
            raise typer.Exit(2) from None

    return run


def _version(value: bool) -> None:
    if value:
        from parallax.contracts import CONTRACT_VERSION

        typer.echo(f"parallax {__version__} (contract v{CONTRACT_VERSION})")
        raise typer.Exit()


@app.callback()
def root(
    ctx: typer.Context,
    cwd: Annotated[Path, typer.Option("--cwd", help="Worktree directory.")] = Path("."),
    version: Annotated[bool, typer.Option("--version", callback=_version, is_eager=True)] = False,
) -> None:
    try:
        flags = load_flags(cwd)
    except FlagError as exc:
        err.print("parallax: " + json.dumps(str(exc), ensure_ascii=True))
        raise typer.Exit(2) from None
    if not flags.enabled and ctx.invoked_subcommand != "setup":
        err.print(DISABLED_MESSAGE)
        raise typer.Exit(1)
    ctx.obj = cwd.resolve()
    if ctx.invoked_subcommand is None:
        out.print("Parallax is enabled. Run `parallax --help` for commands.")


def _emit(data: Any) -> None:
    typer.echo(json.dumps(data, sort_keys=True, ensure_ascii=True))


@contextmanager
def _context(ctx: typer.Context) -> Iterator[Context]:
    from parallax.handoff.cli_service import Context

    context = Context(ctx.find_root().obj)
    try:
        yield context
    finally:
        context.store.close()


@repo_app.command("register")
@guarded
def repo_register(
    ctx: typer.Context,
    path: Annotated[Path | None, typer.Argument()] = None,
    shared: Annotated[bool | None, typer.Option("--shared-worktree/--isolated-worktree")] = None,
) -> None:
    from dataclasses import asdict

    from parallax.capture.identity import register

    with _context(ctx) as c:
        reg = register(path or c.cwd, c.store, shared_mode=shared)
        _emit({"schema_version": 1, "repo": asdict(reg.repo), "worktree": asdict(reg.worktree)})


@task_app.command("start")
@guarded
def task_start(ctx: typer.Context, goal: str) -> None:
    from parallax.capture import identity

    with _context(ctx) as c:
        from parallax.handoff.worktrees import other_holder_in_worktree

        if other_holder_in_worktree(c.store, c.registration()):
            err.print(
                "Another active task has a holder in this worktree; liveness is unverified. Use parallax worktree new for concurrent editing."
            )
        task, attempt = c.store.start_task(c.registration().repo.repo_id, goal)
        try:
            identity.select_task(c.cwd, c.store, task.task_id)
        except (OSError, identity.IdentityError, StoreError):
            err.print(
                f"Task creation committed: {task.task_id}; capture selection failed. Run parallax task select {task.task_id}."
            )
            raise typer.Exit(3) from None
        _emit(
            {
                "schema_version": 1,
                "task_id": task.task_id,
                "attempt_id": attempt.attempt_id,
                "selected": True,
            }
        )


@task_app.command("list")
@guarded
def task_list(
    ctx: typer.Context, all_tasks: Annotated[bool, typer.Option("--all")] = False
) -> None:
    from dataclasses import asdict

    from parallax.contracts.records import TaskState

    with _context(ctx) as c:
        reg = c.registration()
        tasks = (
            c.store.tasks(reg.repo.repo_id, states=list(TaskState))
            if all_tasks
            else c.store.tasks(reg.repo.repo_id)
        )
        _emit({"schema_version": 1, "tasks": [asdict(t) for t in tasks]})


@task_app.command("select")
@guarded
def task_select(ctx: typer.Context, task_id: str) -> None:
    from parallax.capture import identity

    with _context(ctx) as c:
        c.task(task_id)
        identity.select_task(c.cwd, c.store, task_id)
        _emit({"schema_version": 1, "selected_task_id": task_id})


@task_app.command("status")
@guarded
def task_status(
    ctx: typer.Context, task_id: Annotated[str | None, typer.Argument()] = None
) -> None:
    with _context(ctx) as c:
        _emit(c.status(task_id))


@app.command("status")
@guarded
def status(
    ctx: typer.Context, task_id: Annotated[str | None, typer.Option("--task")] = None
) -> None:
    with _context(ctx) as c:
        _emit(c.status(task_id))


def _request(ctx: typer.Context, text: str, kind: str, task_id: str | None) -> None:
    from dataclasses import asdict

    from parallax.contracts.records import RequestKind

    with _context(ctx) as c:
        update = c.store.append_request(c.task(task_id).task_id, RequestKind(kind), text)
        _emit({"schema_version": 1, "request": asdict(update), "attempt_unchanged": True})


def _note_json(note: Any) -> dict[str, Any]:
    from dataclasses import asdict

    data = asdict(note)
    data["source"] = note.source.value
    return data


@note_app.command("add")
@guarded
def note_add(
    ctx: typer.Context,
    text: str,
    task_id: Annotated[str | None, typer.Option("--task")] = None,
    session_id: Annotated[str | None, typer.Option("--session")] = None,
    author: Annotated[str, typer.Option("--author")] = "local user",
) -> None:
    """Record a working note for the next agent. Secrets and private paths are redacted."""
    from parallax.capture.notes import add_explicit

    with _context(ctx) as c:
        reg = c.registration()
        note = add_explicit(
            c.store,
            reg.dirs.toplevel,
            c.task(task_id).task_id,
            text,
            author,
            session_id,
            config_dir=c.cwd,
        )
        if note is None:
            raise ValueError("nothing left to record after redaction")
        _emit({"schema_version": 1, "note": _note_json(note)})


@note_app.command("list")
@guarded
def note_list(
    ctx: typer.Context, task_id: Annotated[str | None, typer.Option("--task")] = None
) -> None:
    """Show a task's working notes, newest first (private, local)."""
    from parallax.capture.notes import NotesStore

    with _context(ctx) as c:
        notes = NotesStore(c.store).for_task(c.task(task_id).task_id)
        _emit({"schema_version": 1, "notes": [_note_json(n) for n in notes]})


@task_app.command("amend")
@guarded
def task_amend(
    ctx: typer.Context,
    text: str,
    task_id: Annotated[str | None, typer.Option("--task")] = None,
    ambiguous: Annotated[bool, typer.Option("--ambiguous")] = False,
) -> None:
    _request(ctx, text, "ambiguous" if ambiguous else "amendment", task_id)


@task_app.command("replace")
@guarded
def task_replace(
    ctx: typer.Context, text: str, task_id: Annotated[str | None, typer.Option("--task")] = None
) -> None:
    """Record a replacement request. Use retry to explicitly start a new attempt."""
    _request(ctx, text, "replacement", task_id)


@task_app.command("retry")
@guarded
def task_retry(
    ctx: typer.Context, task_id: Annotated[str | None, typer.Option("--task")] = None
) -> None:
    from dataclasses import asdict

    from parallax.contracts.records import AttemptReason

    with _context(ctx) as c:
        attempt = c.store.new_attempt(c.task(task_id).task_id, AttemptReason.EXPLICIT_NEW)
        _emit({"schema_version": 1, "attempt": asdict(attempt)})


@task_app.command("session")
@guarded
def task_session(
    ctx: typer.Context,
    adapter: Annotated[str, typer.Option("--adapter")],
    adapter_version: Annotated[str, typer.Option("--adapter-version")],
    session_ref: Annotated[str, typer.Option("--ref")],
    task_id: Annotated[str | None, typer.Option("--task")] = None,
) -> None:
    """Bind an explicitly identified host session; this does not take over a holder."""
    from dataclasses import asdict

    with _context(ctx) as c:
        reg = c.registration()
        session = c.store.open_session(
            c.task(task_id).task_id,
            adapter,
            adapter_version,
            session_ref,
            reg.worktree.worktree_id,
            reg.branch,
            reg.head,
        )
        _emit({"schema_version": 1, "session": asdict(session)})


@handoff_app.command("show")
@guarded
def handoff_show(
    ctx: typer.Context,
    task_id: Annotated[str | None, typer.Option("--task")] = None,
    checkpoint_id: Annotated[str | None, typer.Option("--checkpoint")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
    budget: Annotated[int, typer.Option(min=1)] = 65_536,
) -> None:
    """Explicit private local inspection; this is not provider delivery approval."""
    from dataclasses import asdict

    from parallax.handoff.render import render

    with _context(ctx) as c:
        _, packet = c.packet(task_id, checkpoint_id)
        if as_json:
            _emit({"schema_version": 1, "packet": asdict(packet)})
        else:
            typer.echo(render(packet, budget).text, nl=False)


@app.command("resume")
@guarded
def resume(
    ctx: typer.Context,
    session_id: Annotated[
        str,
        typer.Option(
            "--session",
            envvar="PARALLAX_SESSION_ID",
            help="Successor session ID belonging to this worktree.",
        ),
    ],
    task_id: Annotated[str | None, typer.Option("--task")] = None,
    checkpoint_id: Annotated[str | None, typer.Option("--checkpoint")] = None,
    yes: Annotated[bool, typer.Option("--yes")] = False,
    provider: Annotated[str, typer.Option("--provider")] = "local",
    fields: Annotated[list[str] | None, typer.Option("--allow-field")] = None,
    budget: Annotated[int, typer.Option(min=1)] = 32_768,
) -> None:
    """Preview approved output, confirm once, and atomically take over once."""
    from parallax.capture import identity
    from parallax.handoff.delivery import Field
    from parallax.handoff.resume import ResumeService

    with _context(ctx) as c:
        selected, packet = c.packet(task_id, checkpoint_id)
        from parallax.handoff.worktrees import shared_notice

        allowed_fields = [Field(f) for f in fields or ()]
        payload = c.prepare(packet, session_id, provider, allowed_fields, budget)
        # Validate session and log preparation before consuming its warning marker.
        notice = shared_notice(c.store, session_id)
        if notice:
            err.print(notice)
        # Stdout is reserved for a committed delivery. A shell wrapper must never
        # mistake a preview or a failed takeover for a successful handoff.
        if not yes:
            typer.echo(payload, err=True, nl=False)
            # Typer's readline helper writes a trailing prompt character to
            # stdout even with err=True; redirect that helper too.
            with redirect_stdout(sys.stderr):
                confirmed = typer.confirm(
                    "Take over the selected checkpoint?", default=False, err=True
                )
            if not confirmed:
                raise typer.Exit(1)
            # A user can withdraw private approvals while the prompt is open.
            # Recheck at the output boundary; any changed preview needs a new run.
            current = c.prepare(packet, session_id, provider, allowed_fields, budget)
            if current != payload:
                err.print(
                    "Delivery approval changed during confirmation; run resume again. Nothing committed."
                )
                raise typer.Exit(4)
        outcome = ResumeService(c.store).take_over(selected, session_id)
        if not outcome.result.ok:
            err.print(
                f"Takeover did not commit ({outcome.result.reason}); select again. No automatic retry was made."
            )
            raise typer.Exit(4)
        typer.echo(payload, nl=False)
        try:
            identity.select_task(c.cwd, c.store, selected.task_id)
        except (OSError, identity.IdentityError, StoreError):
            err.print(
                "Takeover committed, but capture task selection failed. Run parallax task select explicitly."
            )
            raise typer.Exit(3) from None
        err.print("Takeover committed. The approved delivery block is on stdout.")
        if outcome.result.handoff is not None:
            typer.echo(
                "Recorded evidence: parallax understanding brief --handoff "
                + outcome.result.handoff.handoff_id,
                err=True,
            )


@worktree_app.command("new")
@guarded
def worktree_new(
    ctx: typer.Context, name: str, ref: Annotated[str, typer.Option("--from")] = "HEAD"
) -> None:
    from dataclasses import asdict

    from parallax.handoff.worktrees import create

    with _context(ctx) as c:
        reg = create(c.store, c.registration(), name, ref)
        _emit({"schema_version": 1, "worktree": asdict(reg.worktree)})


@app.command("backup")
@guarded
def backup_command(ctx: typer.Context, destination: Path) -> None:
    """Publish a consistent private database backup without overwriting files."""
    from parallax.ops.backup import backup

    with _context(ctx) as c:
        path = backup(c.store, destination)
        _emit({"schema_version": 1, "backup": str(path), "integrity_checked": True})


@task_app.command("export")
@guarded
def task_export(ctx: typer.Context, task_id: str) -> None:
    """Write a filtered descriptive archive to stdout; no working files included."""
    from parallax.capture.policy import load_policy
    from parallax.ops.export import export_task

    with _context(ctx) as c:
        task = c.task(task_id)
        typer.echo(export_task(c.store, task.task_id, load_policy(c.cwd)).decode("utf-8"), nl=False)


@task_app.command("import")
@guarded
def task_import(ctx: typer.Context, archive: Path) -> None:
    """Import into a NEW unverified lineage; never restore files or revoke holders."""
    from parallax.capture.policy import load_policy
    from parallax.ops.export import MAX_ARCHIVE_BYTES, import_task

    with archive.open("rb") as stream:
        raw = stream.read(MAX_ARCHIVE_BYTES + 1)
    with _context(ctx) as c:
        reg = c.registration()
        task_id = import_task(
            c.store, raw, reg.repo.repo_id, reg.worktree.worktree_id, load_policy(c.cwd)
        )
        _emit(
            {
                "schema_version": 1,
                "task_id": task_id,
                "selected": False,
                "provenance": "unverified_import",
                "files_restored": False,
            }
        )


@handoff_app.command("pin")
@guarded
def handoff_pin(
    ctx: typer.Context,
    task_id: Annotated[str | None, typer.Option("--task")] = None,
    checkpoint_id: Annotated[str | None, typer.Option("--checkpoint")] = None,
) -> None:
    from parallax.handoff.resume import ResumeService
    from parallax.ops.retention import pin

    with _context(ctx) as c:
        selected = ResumeService(c.store).select(c.task(task_id).task_id, checkpoint_id)
        pin(c.store, selected.task_id, selected.selected_checkpoint.checkpoint_id)
        _emit({"schema_version": 1, "pinned": selected.selected_checkpoint.checkpoint_id})


@app.command("retention")
@guarded
def retention_command(
    ctx: typer.Context,
    days: Annotated[int, typer.Option(min=1)] = 30,
    apply: Annotated[bool, typer.Option("--apply")] = False,
) -> None:
    """Preview optional old-event pruning; --apply records loss before deleting."""
    from parallax.ops.retention import prune

    with _context(ctx) as c:
        _emit(prune(c.store, days, apply))


@app.command("doctor")
def doctor_command(share: Annotated[bool, typer.Option("--share")] = False) -> None:
    """Read-only, share-safe counts and integrity check; no task text or paths."""
    from parallax.ops.doctor import not_initialised, report, unavailable
    from parallax.store.limits import DB_FILENAME
    from parallax.store.paths import store_root
    from parallax.store.sqlite import SqliteLedgerStore

    try:
        database = store_root() / DB_FILENAME
        if not database.exists() and not database.is_symlink():
            _emit(not_initialised())
            raise typer.Exit(0)
        with SqliteLedgerStore(read_only=True) as store:
            data = report(store)
    except (StoreError, OSError, ValueError):
        _emit(unavailable())
        raise typer.Exit(2) from None
    _emit(data)
    if not data["integrity_ok"]:
        raise typer.Exit(2)


@sync_app.command("login")
@guarded
def sync_login(
    ctx: typer.Context,
    origin: Annotated[str, typer.Option("--origin")],
    workspace: Annotated[str | None, typer.Option("--workspace")] = None,
    token_stdin: Annotated[bool, typer.Option("--token-stdin")] = False,
) -> None:
    """Sign in with a Tandem passkey or import an existing CLI token over stdin."""
    import webbrowser

    from parallax.store.lock import FileLock
    from parallax.sync.auth import sign_in
    from parallax.sync.credentials import Credentials, CredentialStore
    from parallax.sync.transport import TandemTransport

    def launch(url: str) -> None:
        if not webbrowser.open(url):
            err.print("Open this Tandem sign-in link in your browser.")
            err.print(url)

    if token_stdin:
        if workspace is not None:
            raise ValueError("An imported Tandem session already belongs to a workspace.")
        raw = sys.stdin.readline(4097)
        if len(raw) > 4096:
            raise ValueError("A Tandem CLI bearer token is required.")
        token = raw.rstrip("\r\n")
    else:
        token = sign_in(origin, workspace, launch)
    transport = TandemTransport(origin, token)
    with _context(ctx) as c, FileLock(c.store.root / "sync-session.lock", 5000):
        # The session lock serializes login and sync CLI commands. The reconciliation
        # lock also covers direct callers of the lower-level cache service.
        with (
            FileLock(c.store.root / "sync-reconcile.lock", 5000),
            c.store.write_transaction() as db,
        ):
            db.execute("DELETE FROM sync_state WHERE scope<>?", (transport.scope,))
        storage = CredentialStore(c.store.root).save(Credentials(transport.origin, token))
    _emit({"origin": transport.origin, "credential_storage": storage})


@contextmanager
def _sync_context(ctx: typer.Context) -> Iterator[tuple[Context, TandemTransport]]:
    from parallax.store.lock import FileLock
    from parallax.sync.credentials import CredentialStore
    from parallax.sync.transport import TandemTransport

    with _context(ctx) as c, FileLock(c.store.root / "sync-session.lock", 5000):
        credentials = CredentialStore(c.store.root).load()
        yield c, TandemTransport(credentials.origin, credentials.token)


@sync_app.command("status")
@guarded
def sync_status(ctx: typer.Context) -> None:
    """Report current authorization and publication intents without displaying fields."""
    from parallax.sync.client import SyncClient
    from parallax.sync.outbox import Outbox
    from parallax.sync.transport import SyncReadError

    with _sync_context(ctx) as (c, transport):
        try:
            count: int | None = len(SyncClient(c.store, transport).pull())
        except SyncReadError:
            count = None
        operations = Outbox(c.store, transport).status()
        with c.store.read_connection() as db:
            other_pending = db.execute(
                "SELECT count(*) FROM outbox WHERE scope<>?", (transport.scope,)
            ).fetchone()[0]
        _emit(
            {
                "origin": transport.origin,
                "authorized": count is not None,
                "projection_count": count,
                "operations": operations,
                "pending_other_sessions": other_pending,
            }
        )


@sync_app.command("pull")
@guarded
def sync_pull(ctx: typer.Context) -> None:
    """Replay eligible writes and display team projections and publication reviews."""
    from dataclasses import asdict

    from parallax.sync.client import SyncClient
    from parallax.sync.outbox import Outbox

    with _sync_context(ctx) as (c, transport):
        outbox = Outbox(c.store, transport)
        outbox.flush()
        review_results = ("publication_blocked", "delivery_uncertain", "suppression_required")
        reviews = [item for item in outbox.status() if item["result"] in review_results]
        _emit(
            {
                "projections": [asdict(item) for item in SyncClient(c.store, transport).pull()],
                "review_required": reviews,
            }
        )


@sync_app.command("rebuild")
@guarded
def sync_rebuild(ctx: typer.Context) -> None:
    """Replace the team cache from Tandem and preserve the local outbox."""
    from dataclasses import asdict

    from parallax.sync.client import SyncClient

    with _sync_context(ctx) as (c, transport):
        _emit({"projections": [asdict(item) for item in SyncClient(c.store, transport).rebuild()]})


def _tandem_id(value: str) -> str:
    from uuid import UUID

    try:
        return str(UUID(value))
    except ValueError:
        raise ValueError("A Tandem UUID is required.") from None


@sync_app.command("bind-legacy")
@guarded
def sync_bind_legacy(ctx: typer.Context, operation_id: str) -> None:
    """Bind a legacy submission to the current Tandem origin after ownership verification."""
    from parallax.sync.outbox import Outbox

    with _sync_context(ctx) as (c, transport):
        _emit(Outbox(c.store, transport).bind_legacy(_tandem_id(operation_id)))


@sync_app.command("cancel")
@guarded
def sync_cancel(
    ctx: typer.Context,
    operation_id: Annotated[
        str, typer.Argument(help="Operation ID from sync status or sync pull.")
    ],
) -> None:
    """Cancel a blocked, unsent publication in the local queue."""
    from parallax.sync.outbox import Outbox

    with _sync_context(ctx) as (c, transport):
        _emit(Outbox(c.store, transport).cancel(_tandem_id(operation_id)))


def _sync_result(outbox: Outbox, operation_id: str) -> None:
    outbox.flush()
    result = outbox.operation(operation_id)
    _emit(result)
    if result["state"] != "applied":
        raise typer.Exit(3)


@sync_app.command("publish")
@guarded
def sync_publish(
    ctx: typer.Context,
    revision_id: str,
    repo: Annotated[str, typer.Option("--repo", help="Tandem repository UUID.")],
    audience: Annotated[str, typer.Option("--audience")] = "team",
    version: Annotated[int | None, typer.Option("--expected-version", min=0)] = None,
) -> None:
    """Preview a concluded private revision and submit it for independent review."""
    from parallax.cards.publish import preview
    from parallax.cards.store import SqliteCardStore
    from parallax.sync.outbox import Outbox, team_fields

    if audience != "team":
        raise ValueError("Tandem publication supports the team audience.")
    repo = _tandem_id(repo)
    with _sync_context(ctx) as (c, transport):
        cards = SqliteCardStore(c.store)
        revision = cards.revision(revision_id)
        if cards.repo_of(revision.card_id) != c.registration().repo.repo_id:
            raise ValueError("The card revision belongs to a different local repository.")
        proposal = preview(cards, revision, "team")
        fields = team_fields(proposal)
        err.print(
            json.dumps(
                {
                    "origin": transport.origin,
                    "repository": repo,
                    "audience": audience,
                    "fields": fields,
                    "withheld": proposal.withheld,
                    "blockers": proposal.blockers,
                },
                ensure_ascii=True,
                indent=2,
            )
        )
        if not proposal.publishable:
            raise ValueError("Resolve the P4 publication preview blockers before submitting.")
        with redirect_stdout(sys.stderr):
            confirmed = typer.confirm(
                "Submit these fields to Tandem for team review?", default=False, err=True
            )
        if not confirmed:
            raise typer.Exit(1)
        if preview(cards, revision, "team") != proposal:
            raise ValueError("The publication preview changed. Review it again before submitting.")
        outbox = Outbox(c.store, transport)
        _sync_result(
            outbox, outbox.publish(repo, revision.card_id, revision.revision_id, fields, version)
        )


def _sync_remove(
    ctx: typer.Context,
    repo: str,
    action: str,
    object_id: str,
    version: int,
    revision_id: str | None = None,
) -> None:
    from parallax.sync.outbox import Mutation, Outbox

    payload: dict[str, object] = {"revision_id": _tandem_id(revision_id)} if revision_id else {}
    mutation = Mutation(action, _tandem_id(object_id), version, payload)
    with _sync_context(ctx) as (c, transport):
        outbox = Outbox(c.store, transport)
        _sync_result(outbox, outbox.enqueue(_tandem_id(repo), mutation))


@sync_app.command("withdraw")
@guarded
def sync_withdraw(
    ctx: typer.Context,
    publication_id: str,
    revision_id: str,
    repo: Annotated[str, typer.Option("--repo")],
    version: Annotated[int, typer.Option("--expected-version", min=0)],
) -> None:
    """Withdraw one Tandem publication revision."""
    _sync_remove(ctx, repo, "withdraw", publication_id, version, revision_id)


@sync_app.command("delete")
@guarded
def sync_delete(
    ctx: typer.Context,
    publication_id: str,
    repo: Annotated[str, typer.Option("--repo")],
    version: Annotated[int, typer.Option("--expected-version", min=0)],
) -> None:
    """Delete a Tandem publication and all of its managed revisions."""
    _sync_remove(ctx, repo, "delete", publication_id, version)


@sync_app.command("delete-source")
@guarded
def sync_delete_source(
    ctx: typer.Context,
    card_id: str,
    repo: Annotated[str, typer.Option("--repo")],
    generation: Annotated[int, typer.Option("--expected-generation", min=0)],
) -> None:
    """Delete a local card's registered Tandem lineage and its team publications."""
    from parallax.cards.store import SqliteCardStore
    from parallax.sync.outbox import Mutation, Outbox

    repo = _tandem_id(repo)
    with _sync_context(ctx) as (c, transport):
        if SqliteCardStore(c.store).repo_of(card_id) != c.registration().repo.repo_id:
            raise ValueError("The card belongs to a different local repository.")
        outbox = Outbox(c.store, transport)
        mutation = Mutation("delete_source", outbox.source_id(repo, card_id), generation)
        _sync_result(outbox, outbox.enqueue(repo, mutation))


_APP_STEP_KEYS = frozenset({"claude", "codex", "antigravity", "antigravity-ide"})


def restart_notice(applied: Sequence[Any]) -> str | None:
    """Which apps need a new conversation: only those setup actually configured."""
    names = list(dict.fromkeys(s.app for s in applied if s.key in _APP_STEP_KEYS))
    if not names:
        return None
    joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    return f"Next: start a NEW conversation in {joined} so it loads the Parallax tools."


@app.command("setup")
def setup_command(
    ctx: typer.Context,
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Apply the plan. Without it nothing changes.")
    ] = False,
    store: Annotated[Path | None, typer.Option(help="Parallax store (PARALLAX_HOME).")] = None,
    apps: Annotated[
        str | None,
        typer.Option(
            help="Comma list: claude,codex,antigravity,antigravity-ide (default: detected)."
        ),
    ] = None,
    replace_existing: Annotated[
        bool,
        typer.Option("--replace-existing", help="Replace a Parallax entry setup did not write."),
    ] = False,
    approve_codex_tools: Annotated[
        bool,
        typer.Option(
            "--approve-codex-tools",
            help="Codex only: do not ask before each Parallax tool call. Off by default.",
        ),
    ] = False,
    no_share: Annotated[bool, typer.Option("--no-share", help="Do not allow sharing.")] = False,
    no_instructions: Annotated[
        bool, typer.Option("--no-instructions", help="Leave AGENTS.md / CLAUDE.md alone.")
    ] = False,
    no_context: Annotated[
        bool, typer.Option("--no-context", help="Skip native repository indexing.")
    ] = False,
    no_prism: Annotated[
        bool,
        typer.Option("--no-prism", help="Deprecated compatibility flag; PRISM is never invoked."),
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output.")] = False,
) -> None:
    """Connect Parallax to every coding app on this computer, in one step.

    Agents: run without --yes, show the person the plan, and only rerun with --yes
    after they agree.
    """
    from parallax.contracts import clock
    from parallax.installer import Env, Options, apply_plan, build_plan, render_plan
    from parallax.store.paths import store_root

    wanted = (
        frozenset(a.strip() for a in apps.split(",") if a.strip()) if apps is not None else None
    )
    options = Options(
        repo=Path(ctx.find_root().obj),
        store=(store or store_root()).expanduser().resolve(),
        apps=wanted,
        share=not no_share,
        instructions=not no_instructions,
        context=not no_context,
        replace_existing=replace_existing,
        approve_codex_tools=approve_codex_tools,
    )
    env = Env(home=Path.home(), python=sys.executable)
    plan = build_plan(env, options)
    summary: dict[str, Any] = {
        "steps": [
            {"app": s.app, "action": s.action, "detail": s.detail, "target": s.target}
            for s in plan.steps
        ],
        "warnings": plan.warnings,
        "server": plan.spec,
    }
    if not yes:
        if as_json:
            _emit({**summary, "applied": False})
        else:
            out.print(render_plan(plan))
            if plan.changes:
                out.print("Run `parallax setup --yes` to apply it.")
        raise typer.Exit(1 if plan.conflicts else 0)
    if plan.conflicts:
        err.print(render_plan(plan))
        err.print("Resolve the conflicts above first; nothing was changed.")
        raise typer.Exit(2)
    stamp = clock.now().replace(":", "").replace("-", "").replace(".", "")
    result = apply_plan(plan, env, options, stamp)
    summary.update(
        {
            "applied": [{"app": s.app, "target": s.target, "result": r} for s, r in result.applied],
            "failed": [{"app": s.app, "target": s.target, "error": e} for s, e in result.failed],
            "backups": str(result.backup_dir),
            "self_test": result.self_test,
        }
    )
    if as_json:
        _emit(summary)
    else:
        for step, outcome in result.applied:
            out.print(f"  done  [{step.app}] {outcome}")
        for step, error in result.failed:
            out.print(f"  FAIL  [{step.app}] {error}")
        if result.applied:
            out.print(f"Backups: {result.backup_dir}")
        if result.self_test is not None:
            test = result.self_test
            out.print(
                "Self-test: "
                + ("ok" if test.get("ok") else "FAILED")
                + f" ({test.get('tools', 0)} tools, registered={test.get('registered')})"
            )
        notice = restart_notice([s for s, _outcome in result.applied])
        if notice:
            out.print(notice)
    raise typer.Exit(2 if result.failed or not (result.self_test or {}).get("ok", True) else 0)


def build_parser() -> argparse.ArgumentParser:
    """Compatibility entry point for existing P4 argparse commands."""
    from parallax.cards.cli import register

    parser = argparse.ArgumentParser(prog="parallax")
    register(parser.add_subparsers(dest="command"))
    return parser


@app.command(
    "card",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
    add_help_option=False,
)
def card_bridge(ctx: typer.Context) -> None:
    args = build_parser().parse_args(["card", *ctx.args])
    raise typer.Exit(int(args.handler(args)))


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        app(args=args, prog_name="parallax")
    except SystemExit as exc:
        if "--version" in args:
            raise
        return int(exc.code or 0)
    return 0


@app.command("serve-control")
def serve_control(
    ctx: typer.Context, port: Annotated[int, typer.Option(min=1, max=65535)] = 8765
) -> None:
    """Serve a fixed worktree on loopback using PARALLAX_CONTROL_TOKEN (private backend)."""
    from parallax.control.server import serve
    from parallax.store.paths import store_root

    serve(Path(ctx.find_root().obj), store_root(), port)


@app.command("convert-experimental-store")
def convert_experimental_store(
    source: Annotated[Path, typer.Option(help="Preserved experimental v6/v7 store")],
    destination: Annotated[Path, typer.Option(help="New store in a private existing parent")],
    yes: Annotated[bool, typer.Option("--yes", help="Confirm copy-only conversion")] = False,
) -> None:
    """Copy a known experimental store into contract v9; never switch apps or overwrite."""
    from parallax.store.convert import convert

    if not yes:
        raise typer.BadParameter(
            "review the source/destination and pass --yes; stop old clients first"
        )
    typer.echo(json.dumps(convert(source, destination), sort_keys=True))


if __name__ == "__main__":
    raise SystemExit(main())
