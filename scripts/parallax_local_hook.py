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

        host = get(adapter)
        version = parse_version(result.stdout)
        if not version or host.manifest(version) is None:
            return 0
        os.environ[f"PARALLAX_{adapter.upper()}_VERSION"] = version
        # This capture-only bridge never starts optional delivery or model work.
        for feature in ("CARDS", "DISTILL", "SYNC"):
            os.environ[f"PARALLAX_{feature}"] = "0"
        from parallax.hook import parse_payload, run_hook

        payload = parse_payload(sys.stdin.read())
        # Every explicit version must agree, including lower-priority aliases.
        # Payload fields otherwise override the binary-probed environment version.
        for key in host.version_keys:
            if key in payload:
                declared = payload[key]
                if not isinstance(declared, str) or parse_version(declared) != version:
                    return 0
        # The normal resolver owns opt-in: environment, project/user config,
        # then disabled defaults. No output collector means no delivery.
        run_hook(event, payload, adapter=adapter)
        return 0
    except (OSError, subprocess.SubprocessError, ValueError):
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
