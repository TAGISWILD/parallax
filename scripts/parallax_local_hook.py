"""Local capture bridge; invoke with ADAPTER EVENT and send host JSON on stdin.

Detect the real installed version on every invocation: upgrading a host must not
silently reuse an older qualification. No raw payloads are logged by this bridge.
"""

from __future__ import annotations

import os
import subprocess
import sys


def main() -> int:
    if len(sys.argv) != 3 or sys.argv[1] not in {"codex", "claude_code"}:
        return 0
    adapter, event = sys.argv[1:]
    executable = os.environ.get("PARALLAX_HOST_BINARY")
    if not executable:
        return 0
    try:
        result = subprocess.run(
            [executable, "--version"], capture_output=True, text=True, timeout=2, check=True
        )
        from parallax.adapters.base import parse_version
        from parallax.adapters.registry import get

        version = parse_version(result.stdout)
        if not version or get(adapter).manifest(version) is None:
            return 0
        os.environ[f"PARALLAX_{adapter.upper()}_VERSION"] = version
        # Only explicitly registered worktrees with a selected task are captured.
        os.environ.setdefault("PARALLAX", "1")
        os.environ.setdefault("PARALLAX_CAPTURE", "1")
        # This capture-only bridge never starts optional delivery or model work.
        for feature in ("CARDS", "DISTILL", "SYNC"):
            os.environ[f"PARALLAX_{feature}"] = "0"
        from parallax.hook import main as hook_main

        return hook_main([event, "--adapter", adapter])
    except (OSError, subprocess.SubprocessError, ValueError):
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
