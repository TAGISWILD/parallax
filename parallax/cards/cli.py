"""``parallax card ...`` commands (P4 · S05). Registered with one line in ``parallax.cli``.

Deliberate and explicit: every command acts on the repository registered for the
current directory. ``conclude`` is the only way a card becomes eligible for automatic
delivery, and it records the human as the revision's source.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from parallax.capture import identity
from parallax.capture.policy import load_policy, load_token_key
from parallax.cards import conflicts
from parallax.cards.anchors import make_anchor
from parallax.cards.applicability import check_and_record
from parallax.cards.prism_import import import_decisions
from parallax.cards.publish import preview
from parallax.cards.retrieve import lookup
from parallax.cards.store import SqliteCardStore
from parallax.contracts import ids
from parallax.contracts.cards import (
    Anchor,
    Assumption,
    AssumptionRole,
    CardRevision,
    CardSource,
    Evidence,
    RevisionConflictError,
)
from parallax.contracts.records import Outcome
from parallax.contracts.store import StoreError
from parallax.observe.worktree import observe_worktree
from parallax.store.sqlite import SqliteLedgerStore

Handler = Callable[[argparse.Namespace], int]


class CliError(Exception):
    pass


def _author(root: Path) -> str:
    try:
        out = subprocess.run(
            ["git", "config", "user.name"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        out = ""
    return out or "local user"


class _Context:
    def __init__(self, args: argparse.Namespace) -> None:
        self.cwd = Path(args.cwd).resolve() if getattr(args, "cwd", None) else Path.cwd()
        self.ledger = SqliteLedgerStore(mode="cli")
        reg = identity.resolve(self.cwd, self.ledger)
        if reg is None:
            self.ledger.close()
            raise CliError("this worktree is not registered with Parallax (parallax repo register)")
        self.reg = reg
        self.store = SqliteCardStore(self.ledger)
        self.author = getattr(args, "author", None) or _author(reg.dirs.toplevel)

    def card(self, ref: str) -> CardRevision:
        matches = [c for c in self.store.cards(self.reg.repo.repo_id) if c.startswith(ref)]
        if len(matches) != 1:
            raise CliError(f"{'no' if not matches else 'more than one'} card matches {ref!r}")
        return self.store.latest(matches[0])

    def observe(self) -> str:
        obs = observe_worktree(
            self.ledger.worktree(self.reg.worktree.worktree_id),
            load_policy(self.reg.dirs.toplevel),
            10_000,
            token_key=load_token_key(self.ledger.root),
            root=self.reg.dirs.toplevel,
        )
        self.ledger.save_observation(obs)
        return obs.observation_id


def _show(revision: CardRevision, store: SqliteCardStore) -> dict[str, Any]:
    record = store.applicability(revision.revision_id)
    return {
        "card": revision.card_id,
        "revision": revision.revision_no,
        "state": revision.state.value,
        "author": revision.author,
        "source": revision.source.value,
        "source_expires_at": store.distilled_deadline(revision.card_id),
        "question": revision.question,
        "conclusion": revision.conclusion,
        "evidence": [
            {
                "claim": e.claim,
                "procedure": e.procedure,
                "result": e.result.value,
                "environment": e.environment,
            }
            for e in revision.evidence
        ],
        "assumptions": [
            {
                "text": a.text,
                "role": a.role.value,
                "verification": a.verification,
                "anchors": [f"{x.path}{'::' + x.symbol if x.symbol else ''}" for x in a.anchors],
            }
            for a in revision.assumptions
        ],
        "applicability": record.result.value if record else "never checked",
        "approvals": store.approvals(revision.revision_id),
    }


def _emit(value: object) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=False, default=str))


def _revise(ctx: _Context, args: argparse.Namespace, **changes: Any) -> int:
    current = ctx.card(args.card)
    deadline = ctx.store.distilled_deadline(current.card_id)
    if deadline is not None:
        print(
            f"This derived card and its later revisions expire at {deadline}; editing or concluding does not extend that deadline.",
            file=sys.stderr,
        )
    expected = args.expected if args.expected is not None else current.revision_no
    try:
        revision = ctx.store.revise(current.card_id, expected, author=ctx.author, **changes)
    except RevisionConflictError as exc:
        _emit(
            {
                "error": str(exc),
                "your_proposal": exc.proposal,
                "current": _show(exc.current, ctx.store),
            }
        )
        return 3
    conflicts.refresh(ctx.store, ctx.reg.repo.repo_id)
    _emit(_show(revision, ctx.store))
    return 0


def cmd_new(ctx: _Context, args: argparse.Namespace) -> int:
    revision = ctx.store.create(
        ctx.reg.repo.repo_id, args.question, ctx.author, CardSource.EXPLICIT, args.task
    )
    _emit(_show(revision, ctx.store))
    return 0


def cmd_revise(ctx: _Context, args: argparse.Namespace) -> int:
    changes = {
        k: v
        for k, v in (("question", args.question), ("conclusion", args.conclusion))
        if v is not None
    }
    return _revise(ctx, args, **changes)


def cmd_conclude(ctx: _Context, args: argparse.Namespace) -> int:
    changes: dict[str, Any] = {"state": "concluded", "source": CardSource.HUMAN}
    if args.conclusion is not None:
        changes["conclusion"] = args.conclusion
    return _revise(ctx, args, **changes)


def cmd_withdraw(ctx: _Context, args: argparse.Namespace) -> int:
    return _revise(ctx, args, state="withdrawn", source=CardSource.HUMAN)


def cmd_assume(ctx: _Context, args: argparse.Namespace) -> int:
    current = ctx.card(args.card)
    anchors: tuple[Anchor, ...] = ()
    if args.path:
        observation_id = ctx.observe()
        anchors = (
            make_anchor(
                ctx.reg.dirs.toplevel,
                ctx.reg.repo.repo_id,
                args.path,
                args.verify,
                observation_id,
                symbol=args.symbol,
                role=AssumptionRole.INFORMATIONAL
                if args.informational
                else AssumptionRole.REQUIRED,
            ),
        )
    assumption = Assumption(
        args.text,
        AssumptionRole.INFORMATIONAL if args.informational else AssumptionRole.REQUIRED,
        anchors,
        args.verify,
        args.expires,
    )
    args.expected = current.revision_no
    return _revise(ctx, args, assumptions=(*current.assumptions, assumption))


def cmd_evidence(ctx: _Context, args: argparse.Namespace) -> int:
    current = ctx.card(args.card)
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=ctx.reg.dirs.toplevel,
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    evidence = Evidence(
        ids.new_id(),
        args.claim,
        args.source_revision or head or "unknown",
        args.procedure,
        Outcome(args.result),
        args.issuer or ctx.author,
        args.environment,
        (),
        args.expires,
    )
    args.expected = current.revision_no
    return _revise(ctx, args, evidence=(*current.evidence, evidence))


def cmd_show(ctx: _Context, args: argparse.Namespace) -> int:
    revision = ctx.card(args.card)
    data = _show(revision, ctx.store)
    data["history"] = [r.revision_no for r in ctx.store.revisions(revision.card_id)]
    _emit(data)
    return 0


def cmd_list(ctx: _Context, args: argparse.Namespace) -> int:
    _emit(
        [
            {
                "card": r.card_id[:8],
                "revision": r.revision_no,
                "state": r.state.value,
                "question": r.question,
            }
            for r in ctx.store.latest_revisions(ctx.reg.repo.repo_id)
        ]
    )
    return 0


def cmd_check(ctx: _Context, args: argparse.Namespace) -> int:
    revision = ctx.card(args.card)
    observation = ctx.ledger.observation(ctx.observe())
    report, _ = check_and_record(ctx.store, revision, ctx.reg.dirs.toplevel, observation)
    _emit({"result": report.result.value, "items": report.items, "limitations": report.limitations})
    return 0


def cmd_lookup(ctx: _Context, args: argparse.Namespace) -> int:
    _emit(
        [
            {
                "card": m.revision.card_id[:8],
                "revision": m.revision.revision_no,
                "question": m.revision.question,
                "conclusion": m.revision.conclusion,
                "automatic": m.eligible,
                "why_not": m.reasons,
                "applicability": m.applicability.value if m.applicability else "never checked",
                "limitations": m.limitations,
            }
            for m in lookup(ctx.store, ctx.reg.repo.repo_id, args.query, args.path or [])
        ]
    )
    return 0


def cmd_conflicts(ctx: _Context, args: argparse.Namespace) -> int:
    found = conflicts.refresh(ctx.store, ctx.reg.repo.repo_id)
    _emit(
        [
            {
                "conflict": c.conflict_id,
                "scope": c.scope,
                "members": c.members,
                "resolved": c.resolved,
                "chosen": c.chosen_revision_id,
                "reopens": c.reopens,
            }
            for c in found
        ]
    )
    return 0


def cmd_resolve(ctx: _Context, args: argparse.Namespace) -> int:
    conflicts.resolve(ctx.store, args.conflict, args.choose, args.scope, ctx.author)
    return cmd_conflicts(ctx, args)


def cmd_import(ctx: _Context, args: argparse.Namespace) -> int:
    created = import_decisions(ctx.store, ctx.reg.repo.repo_id, ctx.reg.dirs.toplevel, ctx.author)
    _emit({"imported": len(created), "cards": [c[:8] for c in created]})
    return 0


def cmd_preview(ctx: _Context, args: argparse.Namespace) -> int:
    result = preview(ctx.store, ctx.card(args.card), args.audience)
    _emit(
        {
            "publishable": result.publishable,
            "blockers": result.blockers,
            "visible": result.visible,
            "withheld": result.withheld,
            "leaks": [(leak.field, leak.kind) for leak in result.leaks],
        }
    )
    return 0


def _run(fn: Callable[[_Context, argparse.Namespace], int]) -> Handler:
    def handler(args: argparse.Namespace) -> int:
        try:
            ctx = _Context(args)
        except (CliError, StoreError) as exc:
            print(f"parallax card: {exc}")
            return 2
        try:
            return fn(ctx, args)
        except (CliError, StoreError, ValueError) as exc:
            print(f"parallax card: {exc}")
            return 2
        finally:
            ctx.ledger.close()

    return handler


def _serve_mcp(args: argparse.Namespace) -> int:
    import sys

    from parallax.cards.mcp_server import serve

    cwd = Path(args.cwd).resolve() if args.cwd else Path.cwd()
    serve(sys.stdin, sys.stdout, cwd)
    return 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    card = subparsers.add_parser("card", help="decision cards")
    card.add_argument("--cwd", default=None)
    card.add_argument("--author", default=None)
    sub = card.add_subparsers(dest="card_command", required=True)

    def add(
        name: str, fn: Callable[[_Context, argparse.Namespace], int], help_text: str
    ) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text)
        p.set_defaults(handler=_run(fn))
        return p

    p = add("new", cmd_new, "create a draft card")
    p.add_argument("question")
    p.add_argument("--task", default=None)
    for name, fn, text in (
        ("revise", cmd_revise, "new revision"),
        ("conclude", cmd_conclude, "conclude (human)"),
        ("withdraw", cmd_withdraw, "withdraw"),
    ):
        p = add(name, fn, text)
        p.add_argument("card")
        p.add_argument("--expected", type=int, default=None, help="revision you are revising")
        if name != "withdraw":
            p.add_argument("--conclusion", default=None)
        if name == "revise":
            p.add_argument("--question", default=None)
    p = add("assume", cmd_assume, "add an assumption (anchored to the current worktree)")
    p.add_argument("card")
    p.add_argument("text")
    p.add_argument(
        "--verify", choices=["symbol_digest", "file_digest", "config_key", "manual"], default=None
    )
    p.add_argument("--path", default=None)
    p.add_argument("--symbol", default=None, help="qualified symbol or config key")
    p.add_argument("--informational", action="store_true")
    p.add_argument("--expires", default=None)
    p = add("evidence", cmd_evidence, "add evidence for a claim")
    p.add_argument("card")
    p.add_argument("--claim", required=True)
    p.add_argument("--procedure", required=True)
    p.add_argument("--result", choices=[o.value for o in Outcome], default="ok")
    p.add_argument("--environment", required=True)
    p.add_argument("--issuer", default=None)
    p.add_argument("--source-revision", default=None)
    p.add_argument("--expires", default=None)
    for name, fn, text in (
        ("show", cmd_show, "show a card"),
        ("check", cmd_check, "check applicability now"),
    ):
        p = add(name, fn, text)
        p.add_argument("card")
    add("list", cmd_list, "list cards")
    p = add("lookup", cmd_lookup, "deliberate lookup")
    p.add_argument("query")
    p.add_argument("--path", action="append")
    add("conflicts", cmd_conflicts, "detect and list conflicts")
    p = add("resolve", cmd_resolve, "resolve a conflict")
    p.add_argument("conflict")
    p.add_argument("--choose", default=None, help="exact revision ID to keep (omit for none)")
    p.add_argument("--scope", required=True)
    add("import-decisions", cmd_import, "import PRISM decisions as drafts")
    p = sub.add_parser("serve-mcp", help="serve the card MCP tools on stdio")
    p.set_defaults(handler=_serve_mcp)
    p = add("preview", cmd_preview, "publication preview")
    p.add_argument("card")
    p.add_argument("--audience", choices=["team", "public"], default="team")
