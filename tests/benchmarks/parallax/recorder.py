"""Scratch-repository hook command. Raw output belongs outside the checkout."""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone


def main() -> int:
    destination = os.environ.get("PARALLAX_RECORD_FILE")
    if not destination:
        return 0
    try:
        stdin = sys.stdin.buffer.read().decode("utf-8")
        try:
            payload = json.loads(stdin)
        except ValueError:
            payload = None
        context = payload if isinstance(payload, dict) else {}
        hook = sys.argv[1] if len(sys.argv) > 1 else context.get("hook_event_name")
        row = {
            "hook": hook,
            "time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "stdin": stdin,
            # A hook cannot observe its parent's eventual exit status.
            "exit_code": context.get("exit_code"),
            "pid": os.getpid(),
            "parent_pid": os.getppid(),
        }
        line = (json.dumps(row) + "\n").encode("ascii")
        fd = os.open(destination, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "ab", buffering=0) as stream:
            if sys.platform == "win32":
                import msvcrt

                stream.seek(0)
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX)
            stream.seek(0, os.SEEK_END)
            stream.write(line)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass  # Recording is best effort and must never interrupt the host.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
