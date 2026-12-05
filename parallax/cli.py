"""``parallax`` console script (P0 stub; P2 owns this file and adds subcommands)."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from parallax import __version__
from parallax.flags import FlagError, load_flags

DISABLED_MESSAGE = (
    "Parallax is disabled. Enable it with PARALLAX=1 or `parallax = true` under "
    "[tool.prism] in pyproject.toml."
)


def build_parser() -> argparse.ArgumentParser:
    from parallax.contracts import CONTRACT_VERSION

    parser = argparse.ArgumentParser(prog="parallax", description="Parallax handoff and memory")
    parser.add_argument(
        "--version",
        action="version",
        version=f"parallax {__version__} (contract v{CONTRACT_VERSION})",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    parser.parse_args(argv)
    try:
        flags = load_flags()
    except FlagError as exc:
        print(f"parallax: {exc}", file=sys.stderr)
        return 2
    if not flags.enabled:
        print(DISABLED_MESSAGE, file=sys.stderr)
        return 1
    print("Parallax is enabled. No commands are available yet.")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
