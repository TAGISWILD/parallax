"""Render the three successor inputs of the handoff-evidence comparison.

    python tests/benchmarks/parallax/evidence_arms.py --cwd CHECKOUT --handoff ID --out DIR

For one accepted handoff in a store the operator controls, write the same three inputs
the plan compares, ready to hand to a successor as ``run.py arm --artifact``:

* ``handoff.txt``: the existing handoff alone, as ``parallax resume`` delivers it;
* ``handoff_brief.txt``: that handoff plus the evidence brief;
* ``handoff_brief_search.txt``: both, plus a statement that ``parallax_handoff_search``
  is available to the successor, which then searches (or not) during the run.

This only prepares inputs. It runs no agent and records no result. It reads the
store without writing, uses every field of the handoff for the successor's own
destination, and applies the same exclusions as production delivery. Use it only
on a store and checkout you may share with the evaluated model.

The comparison still needs a stage in ``run.py`` and agreed scorecard margins. The
scorecard is frozen and shared, so neither is added here.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from parallax.contracts.records import Session
from parallax.handoff.cli_service import Context
from parallax.handoff.delivery import Approval, Destination, Field
from parallax.store.sqlite import SqliteLedgerStore
from parallax.understanding.evidence import find_handoff
from parallax.understanding.retrieval import EVIDENCE_FIELDS, HandoffEvidence, render

ARMS = ("handoff", "handoff_brief", "handoff_brief_search")
# Everything a handoff can carry except captured reasoning, which this harness never uses.
HANDOFF_FIELDS: list[Field] = [f for f in Field if f is not Field.REASONING]
HANDOFF_BUDGET = 32_768

SEARCH_NOTE = (
    "Search tool: parallax_handoff_search(workspace, handoff_id, query) is available to you. "
    "It searches the same recorded evidence by filename, symbol, test or keyword. "
    "Use it if the brief is not enough. It never changes who holds the task."
)


def render_arms(cwd: Path, handoff_id: str, *, provider: str = "local") -> dict[str, str]:
    """The three inputs for one accepted handoff, keyed by arm name."""
    context = Context(cwd)
    try:
        handoff = find_handoff(context.store, handoff_id)
        if handoff is None:
            raise ValueError("no such handoff in this store")
        _selection, packet = context.packet(handoff.task_id, handoff.selected_checkpoint_id)
        baseline = context.prepare(
            packet, handoff.successor_session_id, provider, HANDOFF_FIELDS, HANDOFF_BUDGET
        )
    finally:
        context.store.close()

    with SqliteLedgerStore(read_only=True) as ledger:

        def destination(session: Session) -> Destination:
            return Destination(session.adapter, provider, "cli", session.adapter_version)

        service = HandoffEvidence(
            cwd,
            ledger,
            destination_for=destination,
            approve=lambda d: Approval(d, EVIDENCE_FIELDS),
            approval_hint=lambda _d, _missing: "not approved",
        )
        brief = service.brief(handoff_id)
    if brief["status"] not in {"ok", "empty"}:
        raise ValueError(f"the brief is {brief['status']}; fix the handoff or its approvals first")

    with_brief = f"{baseline.rstrip()}\n\nEvidence brief:\n{render(brief)}\n"
    return {
        "handoff": baseline,
        "handoff_brief": with_brief,
        "handoff_brief_search": f"{with_brief.rstrip()}\n\n{SEARCH_NOTE}\n",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cwd", type=Path, required=True, help="the successor's registered checkout"
    )
    parser.add_argument("--handoff", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--provider", default="local")
    args = parser.parse_args()
    arms = render_arms(args.cwd.resolve(), args.handoff, provider=args.provider)
    args.out.mkdir(parents=True, exist_ok=True)
    for name, text in arms.items():
        (args.out / f"{name}.txt").write_text(text, encoding="utf-8", newline="\n")
        print(f"{name}: {len(text.encode('utf-8'))} bytes")


if __name__ == "__main__":
    main()
