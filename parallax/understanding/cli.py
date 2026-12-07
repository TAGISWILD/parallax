"""``parallax understanding …``: diagnostics and private approvals (R2).

Normal use happens inside the apps through the MCP tools; these commands are for
setup, inspection and withdrawal until R4's guided in-app setup replaces them.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Annotated, Literal

import typer

from parallax.contracts.understanding import content_to_dict

app = typer.Typer(help="Inspect, approve and withdraw agent-authored task understanding.")


def _cwd(ctx: typer.Context) -> Path:
    root = ctx.find_root().obj
    return root if isinstance(root, Path) else Path.cwd()


def _emit(data: object) -> None:
    typer.echo(json.dumps(data, sort_keys=True, ensure_ascii=True, indent=1))


@app.command("approve")
def approve(
    adapter: Annotated[
        str, typer.Option(help="Destination adapter, e.g. codex, claude_code or tandem")
    ],
    provider: Annotated[
        str, typer.Option(help="Destination provider, e.g. openai, anthropic or local")
    ],
    version: Annotated[str, typer.Option(help="The app's client version")],
    point: Annotated[Literal["mcp", "http"], typer.Option(help="Exact delivery boundary")] = "mcp",
) -> None:
    """Approve understanding for one exact app, version and delivery boundary."""
    from parallax.handoff.delivery import Destination, Field
    from parallax.store.paths import ensure_store_root
    from parallax.understanding.service import grant_approval

    root = ensure_store_root(None)
    path = grant_approval(
        root.resolve(),
        Destination(adapter, provider, point, version),
        frozenset({Field.UNDERSTANDING}),
    )
    _emit({"approved": True, "file": str(path), "adapter": adapter, "version": version})


@app.command("history")
def history(ctx: typer.Context, task: Annotated[str | None, typer.Option("--task")] = None) -> None:
    """Private local view of every revision for a task (no provider delivery)."""
    from parallax.handoff.cli_service import Context
    from parallax.understanding.store import SqliteUnderstandingStore

    context = Context(_cwd(ctx))
    try:
        t = context.task(task)
        rows = SqliteUnderstandingStore(context.store).history(t.task_id)
        _emit(
            [
                {
                    "understanding_id": r.understanding_id,
                    "revision_no": r.revision_no,
                    "parent_id": r.parent_id,
                    "author": r.author,
                    "session_id": r.session_id,
                    "holder_generation_at_commit": r.holder_generation_at_commit,
                    "request_seq": r.request_seq,
                    "created_at": r.created_at,
                    "withdrawn_at": r.withdrawn_at,
                    "withheld": list(r.withheld),
                    "content": None if r.withdrawn_at else content_to_dict(r.content),
                }
                for r in rows
            ]
        )
    finally:
        context.store.close()


@app.command("withdraw")
def withdraw(ctx: typer.Context, understanding_id: str) -> None:
    """Remove a revision's content permanently; the payload-free row stays."""
    from parallax.handoff.cli_service import Context
    from parallax.understanding.store import SqliteUnderstandingStore

    context = Context(_cwd(ctx))
    try:
        record = SqliteUnderstandingStore(context.store).withdraw(understanding_id)
        _emit({"understanding_id": record.understanding_id, "withdrawn_at": record.withdrawn_at})
    finally:
        context.store.close()


@app.command("mcp-config")
def mcp_config(
    store: Annotated[Path | None, typer.Option(help="PARALLAX_HOME for the server")] = None,
) -> None:
    """Print the stdio server command for adding Parallax to an app's MCP settings."""
    env = {"PARALLAX": "1"}
    home = store or (Path(os.environ["PARALLAX_HOME"]) if "PARALLAX_HOME" in os.environ else None)
    if home is not None:
        env["PARALLAX_HOME"] = str(home.resolve())
    _emit(
        {
            "command": sys.executable,
            "args": [
                "-I",
                "-m",
                "parallax.understanding.mcp_server",
            ],  # -I: never import a checkout in cwd
            "env": env,
        }
    )


@app.command("serve-mcp")
def serve_mcp() -> None:
    """Run the stdio MCP server in the current directory."""
    from parallax.understanding.mcp_server import main

    raise typer.Exit(main())


@app.command("forget")
def forget(
    ctx: typer.Context,
    session: Annotated[str | None, typer.Option("--session")] = None,
    task: Annotated[str | None, typer.Option("--task")] = None,
    all_sessions: Annotated[
        bool, typer.Option("--all", help="All tasks in this repository")
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", help="Confirm local transcript deletion")] = False,
) -> None:
    """Delete captured transcripts and source links; retain payload-free ledger receipts.

    This removes Parallax's copies only, never the originating app's own logs.
    Consent is unchanged. Forgotten sessions cannot capture again; new sessions follow consent.
    """
    from parallax.handoff.cli_service import Context
    from parallax.understanding.capture import forget_in

    if sum((session is not None, task is not None, all_sessions)) != 1:
        raise typer.BadParameter("choose exactly one of --session, --task or --all")
    if not yes:
        raise typer.BadParameter("pass --yes to confirm irreversible transcript deletion")
    context = Context(_cwd(ctx))
    try:
        reg = context.registration()
        if session:
            target = context.store.session(session)
            context.task(target.task_id)  # checks repository ownership
            ids = [session]
        elif task:
            ids = [s.session_id for s in context.store.sessions(context.task(task).task_id)]
        else:
            # Include closed tasks too; --all is restricted to the registered repository.
            with context.store.read_connection() as conn:
                ids = [
                    r[0]
                    for r in conn.execute(
                        "SELECT s.session_id FROM session s JOIN task t ON t.task_id=s.task_id "
                        "WHERE t.repo_id=?",
                        (reg.repo.repo_id,),
                    )
                ]
        with context.store.write_transaction() as conn:
            conn.execute("PRAGMA secure_delete=ON")
            deleted = 0
            for sid in ids:
                deleted += forget_in(conn, sid)
        with context.store.read_connection() as conn:
            # A busy reader may prevent truncation. Report that separately from
            # successful logical deletion; never pretend the delete rolled back.
            try:
                checkpoint_busy = bool(
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
                )
            except Exception:
                checkpoint_busy = True
        _emit(
            {
                "wal_checkpoint_busy": checkpoint_busy,
                "physical_erasure_guaranteed": False,
                "forgotten_sessions": len(ids),
                "deleted_entries": deleted,
                "scope": "repository" if all_sessions else "task" if task else "session",
                "notice": "App logs and consent unchanged. These sessions cannot capture again; new sessions follow consent.",
            }
        )
    finally:
        context.store.close()
