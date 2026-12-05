"""Hook entry point (P1 S08): ``python -m parallax.hook <HookName> [--adapter NAME]``.

The PRISM hook runner calls :func:`run_hook` after its own work (follow-up PR in the
``prism`` repo, decision D7). This module imports only the standard library and
``parallax.flags`` and ``parallax.store.limits`` until capture is known to be enabled, so a disabled install pays
nothing. Capture runs in a daemon thread bounded by ``HOOK_BUDGET_MS``; whatever
happens, the agent gets exit status 0 and, at most, a framed card delivery
(only with ``parallax_cards``).
"""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from parallax.flags import load_flags
from parallax.store.limits import HOOK_BUDGET_MS  # constants only; no store code


def parse_payload(raw: str) -> dict[str, Any]:
    try:
        data = json.loads(raw) if raw.strip() else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def capture_enabled(payload: Mapping[str, Any]) -> bool:
    cwd = payload.get("cwd")
    try:
        return load_flags(Path(cwd) if isinstance(cwd, str) and cwd else None).capture
    except Exception:
        return False


def run_bounded(fn: Callable[[], object], budget_ms: int) -> bool:
    """Run ``fn`` in a daemon thread for at most ``budget_ms``. True if it finished."""
    done = threading.Event()

    def target() -> None:
        try:
            fn()
        except BaseException:
            pass  # capture never affects the agent; ingest_hook logs its own failures
        finally:
            done.set()

    threading.Thread(target=target, name="parallax-capture", daemon=True).start()
    return done.wait(budget_ms / 1000)


def run_hook(
    hook_name: str,
    payload: Mapping[str, Any],
    *,
    adapter: str | None = None,
    budget_ms: int = HOOK_BUDGET_MS,
    output: list[str] | None = None,
    **ingest_kwargs: Any,
) -> bool:
    """Capture one hook payload if enabled, then (only with ``parallax_cards``) append
    any card delivery text for the agent to ``output``. Returns whether the work
    finished within the budget; unfinished delivery is simply not shown."""
    if not capture_enabled(payload):
        return True
    collected: list[str] = []

    def work() -> None:
        from parallax.capture.ingest import ingest_hook  # imported only when enabled

        ingest_hook(hook_name, payload, adapter_name=adapter, **ingest_kwargs)
        if output is None:
            return
        try:
            from parallax.cards.hooks import deliver_for_hook

            text = deliver_for_hook(hook_name, payload, adapter)
        except Exception:
            return  # delivery is optional; never affect the agent
        if text:
            collected.append(text)

    finished = run_bounded(work, budget_ms)
    if finished and output is not None:
        output.extend(collected)
    return finished


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    adapter = None
    if "--adapter" in args:
        i = args.index("--adapter")
        adapter = args[i + 1] if i + 1 < len(args) else None
        del args[i : i + 2]
    if not args:
        return 0
    try:
        raw = sys.stdin.read()
    except (OSError, ValueError):
        raw = ""
    output: list[str] = []
    run_hook(args[0], parse_payload(raw), adapter=adapter, output=output)
    if output:
        sys.stdout.write(output[0])
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
