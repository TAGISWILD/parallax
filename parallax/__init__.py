"""Parallax: cross-agent handoff and decision memory.

Keep this module import-light: hook paths import ``parallax.flags`` before deciding
whether to load anything else, so a disabled install pays nothing.
"""

from __future__ import annotations

__version__ = "0.0.1"

__all__ = ["__version__"]
