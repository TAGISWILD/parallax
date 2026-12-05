"""One-way import of PRISM decisions (P4 · S04, decision D17 option b).

PRISM's decisions (``.aicontext/decisions/*.md``) are read, never changed. Each becomes
a **draft** card with no assumptions, so its applicability is ``UNKNOWN`` and it is
never delivered automatically until a person revises and concludes it with real
evidence. Re-running skips decisions already imported (matched by question text).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from parallax.cards.store import SqliteCardStore
from parallax.contracts.cards import CardSource

DECISIONS_DIR = Path(".aicontext") / "decisions"
_HEADER = re.compile(r"^- (\w+): (.*)$", re.MULTILINE)


@dataclass(frozen=True, slots=True)
class PrismDecision:
    ident: str
    title: str
    status: str
    body: str


def read_decisions(root: Path) -> list[PrismDecision]:
    folder = root / DECISIONS_DIR
    if not folder.is_dir():
        return []
    found = []
    for path in sorted(folder.glob("*.md")):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        first = text.splitlines()[0] if text else ""
        title = first.split(":", 1)[1].strip() if ":" in first else first.lstrip("# ").strip()
        meta = dict(_HEADER.findall(text.split("\n## ", 1)[0]))
        body = text.split("\n## ", 1)[1] if "\n## " in text else ""
        if title:
            found.append(
                PrismDecision(
                    path.stem.split("-", 1)[0], title, meta.get("status", "accepted"), body
                )
            )
    return found


def import_decisions(store: SqliteCardStore, repo_id: str, root: Path, author: str) -> list[str]:
    """Create draft cards for PRISM decisions not imported yet. Returns new card IDs."""
    existing = {r.question for r in store.latest_revisions(repo_id)}
    created: list[str] = []
    for decision in read_decisions(root):
        question = f"[PRISM decision {decision.ident}] {decision.title}"
        if question in existing:
            continue
        revision = store.create(repo_id, question, author, CardSource.HUMAN, None)
        summary = decision.body.strip()[:2000] or None
        if summary:
            revision = store.revise(revision.card_id, 1, conclusion=summary)
        created.append(revision.card_id)
    return created
