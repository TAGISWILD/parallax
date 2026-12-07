"""Parallax-owned comparison against the predecessor's saved commit.

Never refreshes the index or fetches Git objects. Results are advisory and pass
through the same approval, exclusion, framing and output budget as understanding.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from parallax.handoff.delivery import Approval, DeliveryBlock, Field, deliver
from parallax.handoff.delivery_log import LocalDeliveryLog


def continuation_impact(
    workspace: Path,
    base_commit: str | None,
    approval: Approval,
    exclude_globs: tuple[str, ...],
    receipt_path: Path,
    *,
    budget: int = 4000,
    store_root: Path | None = None,
) -> dict[str, Any]:
    if base_commit is None:
        return {"status": "unavailable", "reason": "no_saved_commit"}
    if Field.UNDERSTANDING not in approval.fields:
        return {"status": "withheld", "reason": "not_approved_for_destination"}
    try:
        from parallax.capture import identity
        from parallax.context.impact import compare
        from parallax.context.repository import index_path
        from parallax.store.sqlite import SqliteLedgerStore

        with SqliteLedgerStore(store_root) as ledger:
            reg = identity.resolve(workspace, ledger, refresh=False)
            if reg is None:
                return {"status": "unavailable", "reason": "workspace_not_registered"}
            path = index_path(ledger.root, reg.worktree.worktree_id)
        result = compare(workspace, base_commit, path, exclude_globs)
    except Exception:
        return {"status": "unavailable", "reason": "repository_or_saved_commit_unavailable"}
    blocks = [
        DeliveryBlock(
            Field.UNDERSTANDING,
            "Parallax advisory change impact since saved commit "
            + result["base_commit"]
            + ". Tracked and untracked files; callers and tests come from the local Python/JS/TS index and may be stale. "
            "An empty test list does not prove no coverage. Suggested tests have not been run. No fresh scan or Git fetch was performed.",
        )
    ]
    for row in result["changed"]:
        blocks.append(
            DeliveryBlock(
                Field.UNDERSTANDING, json.dumps(row, ensure_ascii=False), paths=(row["file"],)
            )
        )
    for path in result["unmapped_files"]:
        blocks.append(DeliveryBlock(Field.UNDERSTANDING, "Unmapped changed file: " + path))
    try:
        delivered = deliver(
            approval.destination,
            blocks,
            budget,
            recorder=LocalDeliveryLog(receipt_path),
            approval=approval,
            explicit_resume=True,
            exclude_globs=exclude_globs,
        )
    except Exception:
        return {"status": "unavailable", "reason": "impact_delivery_unavailable"}
    return {
        "status": "available" if delivered.payload else "withheld",
        "limited": result["limited"],
        "text": delivered.output or None,
        "notice": "Policy and budget may omit items; this is not a complete change inventory.",
    }
