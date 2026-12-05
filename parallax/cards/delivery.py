"""Automatic card delivery (P4 · S07/S08; v5 §5, §6).

``deliver(...)`` produces the framed block for one delivery point, or nothing:

1. Only when ``parallax_cards`` is on **and** the adapter's manifest says the delivery
   point is supported (``prompt`` for ``UserPromptSubmit``, ``session_start`` for
   ``SessionStart``). Otherwise cards are deliberate-lookup-only.
2. Correction and withdrawal notices for revisions delivered earlier in this attempt
   come first, paid from the reserved control budget.
3. Then eligible entries (filtered before ranking), skipping revisions already
   delivered to this destination, until the attempt's entry or token budget runs out.
   Each entry is logged in the same transaction that checks the budget.

The P2 handoff delivery path should wrap this block (P4 doc, S08).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from parallax.cards import budget
from parallax.cards.applicability import check_and_record
from parallax.cards.render import frame, reference, render_entry, render_notice
from parallax.cards.retrieve import automatic_candidates
from parallax.cards.store import SqliteCardStore
from parallax.contracts.adapters import CapabilityManifest
from parallax.contracts.cards import Applicability, CardRevision
from parallax.contracts.records import WorktreeObservation
from parallax.contracts.store import NotFoundError

DELIVERY_POINTS = {"UserPromptSubmit": "prompt", "SessionStart": "session_start"}


@dataclass(frozen=True, slots=True)
class DeliveryResult:
    text: str | None
    entries: tuple[str, ...] = ()  # revision IDs delivered as entries
    notices: tuple[str, ...] = ()  # revision IDs a correction notice was sent for
    reason: str = ""
    skipped: tuple[str, ...] = field(default_factory=tuple)


def supported(manifest: CapabilityManifest | None, hook_name: str) -> bool:
    point = DELIVERY_POINTS.get(hook_name)
    return manifest is not None and point is not None and manifest.delivery.get(point) == "yes"


def _notice_reason(
    store: SqliteCardStore,
    delivered: CardRevision,
    root: Path,
    observation: WorktreeObservation | None,
) -> str | None:
    latest = store.latest(delivered.card_id)
    if latest.revision_id != delivered.revision_id:
        if latest.state.value == "withdrawn":
            return "has been withdrawn"
        if (latest.conclusion or "") != (delivered.conclusion or ""):
            return "has a newer revision with a different conclusion"
    if store.is_quarantined(latest) or (
        delivered.revision_id != latest.revision_id and store.is_quarantined(delivered)
    ):
        return "has been quarantined"
    report, _ = check_and_record(store, delivered, root, observation)
    if report.result is Applicability.CHANGED:
        return "no longer matches the code it depends on"
    return None


def deliver(
    store: SqliteCardStore,
    *,
    repo_id: str,
    attempt_id: str,
    destination: str,
    hook_name: str,
    manifest: CapabilityManifest | None,
    cards_enabled: bool,
    query: str,
    paths: Sequence[str],
    root: Path,
    observation: WorktreeObservation | None = None,
    tokenizer: budget.Tokenizer | None = None,
) -> DeliveryResult:
    if not cards_enabled:
        return DeliveryResult(None, reason="automatic card delivery is off (parallax_cards)")
    if not supported(manifest, hook_name):
        return DeliveryResult(None, reason="this delivery point is not supported; use lookup")

    ledger = store.ledger
    parts: list[str] = []
    notices: list[str] = []
    already = budget.delivered(ledger, attempt_id, destination)
    told = budget.noticed(ledger, attempt_id, destination)
    for revision_id in sorted(already - told):
        try:
            delivered = store.revision(revision_id)
            reason = _notice_reason(store, delivered, root, observation)
            if reason is None:
                continue
            text = render_notice(delivered, reason)
        except NotFoundError:
            # The historical receipt still spends its budget, but purged source
            # text must not be rehydrated even to explain its withdrawal.
            prior = budget.historical_reference(ledger, attempt_id, revision_id, destination)
            label = reference(*prior, revision_id) if prior else f"revision {revision_id}"
            text = f"- correction: {label} delivered earlier is no longer available; do not rely on it."
        tokens, name = budget.estimate_tokens(text, tokenizer)
        try:
            budget.record(
                ledger, attempt_id, revision_id, destination, "control", "notice", tokens, name
            )
        except budget.BudgetExceeded:
            break
        except budget.AlreadyDelivered:
            continue
        parts.append(text)
        notices.append(revision_id)

    entries: list[str] = []
    skipped: list[str] = []
    for match, report in automatic_candidates(store, repo_id, query, paths, root, observation):
        revision = match.revision
        if revision.revision_id in already:
            continue
        if budget.spending(ledger, attempt_id).entries_left < 1:
            break
        text = render_entry(revision, report.result, match.checked_at, report.limitations)
        tokens, name = budget.estimate_tokens(text, tokenizer)
        try:
            budget.record(
                ledger,
                attempt_id,
                revision.revision_id,
                destination,
                "automatic",
                "entry",
                tokens,
                name,
            )
        except (budget.BudgetExceeded, budget.DeliveryUnavailable):
            skipped.append(revision.revision_id)
            continue
        except budget.AlreadyDelivered:
            continue
        parts.append(text)
        entries.append(revision.revision_id)

    if not parts:
        return DeliveryResult(None, reason="nothing eligible", skipped=tuple(skipped))
    return DeliveryResult(frame(parts), tuple(entries), tuple(notices), "delivered", tuple(skipped))
