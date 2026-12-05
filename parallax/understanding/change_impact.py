"""Optional PRISM comparison against the predecessor's saved commit.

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
) -> dict[str, Any]:
    if base_commit is None:
        return {"status": "unavailable", "reason": "no_saved_commit"}
    if Field.UNDERSTANDING not in approval.fields:
        return {"status": "withheld", "reason": "not_approved_for_destination"}
    try:
        from prism.navigator.changed_impact import changed_impact
        from prism.navigator.store import IndexStore
    except ImportError:
        return {"status": "unavailable", "reason": "prism_not_installed"}
    try:
        store = IndexStore.open(workspace)
        try:
            result = changed_impact(store, 600, base_commit=base_commit)
        finally:
            store.close()
    except TypeError:
        return {"status": "unavailable", "reason": "prism_saved_base_api_required"}
    except Exception:
        # Do not leak exception text containing excluded paths or local secrets.
        return {
            "status": "unavailable",
            "reason": "index_or_saved_commit_unavailable",
            "next": "Check PRISM index and local saved commit availability; no scan was run.",
        }
    blocks = [
        DeliveryBlock(
            Field.UNDERSTANDING,
            "PRISM advisory change impact since saved commit "
            + result["base_commit"]
            + ". Tracked files only; callers and tests come from the existing index and may be stale. "
            "Suggested tests have not been run. No fresh scan or Git fetch was performed.",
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
        "text": delivered.output or None,
        "notice": "Policy and budget may omit items; this is not a complete change inventory.",
    }
