"""Card delivery from agent hooks (P4 · S08). Runs after capture, inside the same
time bound, only when ``parallax_cards`` is on. The prompt text is used transiently
for lexical matching and never stored (capture policy still governs storage)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from parallax.adapters import registry
from parallax.capture import identity
from parallax.cards.delivery import DELIVERY_POINTS, deliver
from parallax.cards.store import SqliteCardStore
from parallax.contracts.records import EventKind
from parallax.flags import load_flags
from parallax.store.sqlite import SqliteLedgerStore

RECENT_PATHS = 20


def deliver_for_hook(
    hook_name: str, payload: Mapping[str, Any], adapter_name: str | None = None
) -> str | None:
    if hook_name not in DELIVERY_POINTS:
        return None
    cwd_raw = payload.get("cwd")
    cwd = Path(cwd_raw) if isinstance(cwd_raw, str) and cwd_raw else Path.cwd()
    if not load_flags(cwd).cards:
        return None
    name = adapter_name or registry.detect(payload)
    if name not in registry.ADAPTERS:
        return None
    with SqliteLedgerStore(mode="hook") as ledger:
        adapter = registry.get(name, ledger.root)
        manifest = adapter.manifest(adapter.detect_version(payload))
        reg = identity.resolve(cwd, ledger)
        ref = adapter.session_ref(payload)
        if reg is None or ref is None:
            return None
        task_id = identity.selected_task(reg.dirs, ledger)
        session = ledger.find_session(name, ref)
        if task_id is None or session is None:
            return None
        paths = [
            str(e.fields["target_path"])
            for e in ledger.events(session.session_id)
            if e.kind is EventKind.FILE_EDITED and isinstance(e.fields.get("target_path"), str)
        ][-RECENT_PATHS:]
        query = adapter.request_text(hook_name, payload) or ledger.task(task_id).initial_goal
        result = deliver(
            SqliteCardStore(ledger),
            repo_id=reg.repo.repo_id,
            attempt_id=session.attempt_id,
            destination=f"{name}:{DELIVERY_POINTS[hook_name]}",
            hook_name=hook_name,
            manifest=manifest,
            cards_enabled=True,
            query=query,
            paths=paths,
            root=reg.dirs.toplevel,
        )
    if result.text is None:
        return None
    return adapter.render_delivery(hook_name, result.text)
