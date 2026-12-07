"""Explicit local repository context refresh and inspection."""

from __future__ import annotations

import json
from pathlib import Path

import typer

app = typer.Typer(help="Build or inspect private advisory repository context.")


def _context(ctx: typer.Context) -> tuple[Path, Path, tuple[str, ...]]:
    from parallax.capture import identity
    from parallax.capture.policy import load_policy
    from parallax.context.repository import index_path
    from parallax.store.sqlite import SqliteLedgerStore

    cwd = ctx.find_root().obj
    root = cwd if isinstance(cwd, Path) else Path.cwd()
    with SqliteLedgerStore() as ledger:
        reg = identity.resolve(root, ledger, refresh=False)
        if reg is None:
            raise typer.BadParameter("register this repository first")
        return (
            reg.dirs.toplevel,
            index_path(ledger.root, reg.worktree.worktree_id),
            load_policy(root).exclude_globs,
        )


@app.command("refresh")
def refresh(ctx: typer.Context) -> None:
    """Scan bounded Python/JS/TS structure without running repository code."""
    from parallax.context.repository import build

    root, path, exclusions = _context(ctx)
    typer.echo(json.dumps(build(root, path, exclusions), sort_keys=True))


@app.command("status")
def status(ctx: typer.Context) -> None:
    """Show coverage metadata without exposing source text."""
    from parallax.context.repository import load

    root, path, exclusions = _context(ctx)
    try:
        doc = load(root, path, exclusions)
    except (OSError, ValueError, TypeError):
        typer.echo(json.dumps({"available": False, "next": "parallax context refresh"}))
        return
    typer.echo(
        json.dumps(
            {
                "available": True,
                "files": len(doc["files"]),
                "head": doc["head"],
                "head_stable": doc["head_stable"],
                "notice": doc["notice"],
            },
            sort_keys=True,
        )
    )
