"""``parallax understanding …``: diagnostics and private approvals (R2).

Normal use happens inside the apps through the MCP tools; these commands are for
setup, inspection and withdrawal until R4's guided in-app setup replaces them.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Annotated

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
    adapter: Annotated[str, typer.Option(help="claude_code, codex or antigravity")],
    provider: Annotated[str, typer.Option(help="anthropic, openai or google")],
    version: Annotated[str, typer.Option(help="The app's MCP client version")],
) -> None:
    """Approve sharing understanding with one app version over MCP (private config)."""
    from parallax.handoff.delivery import Destination, Field
    from parallax.store.paths import ensure_store_root
    from parallax.understanding.service import grant_approval

    root = ensure_store_root(None)
    path = grant_approval(
        root.resolve(),
        Destination(adapter, provider, "mcp", version),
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
