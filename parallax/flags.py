"""Feature flags (02-git-workflow §7).

Resolution order, highest first:

1. ``PARALLAX`` / ``PARALLAX_<NAME>`` environment variables (``1``/``0``, ``true``/``false``,
   ``yes``/``no``, ``on``/``off``).
2. ``[tool.prism]`` in the nearest ``pyproject.toml`` at or above the working directory.
3. ``[tool.prism]`` in ``<prism config home>/config.toml``.
4. Built-in defaults: the master switch is off; sub-flags only apply when it is on.

This module must stay standard-library only and must not import the rest of ``parallax``.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - exercised only on 3.10
    try:
        import tomli as tomllib
    except ModuleNotFoundError:
        tomllib = None  # type: ignore[assignment]

MASTER = "parallax"

# Sub-flag defaults when the master switch is on.
SUBFLAG_DEFAULTS: Mapping[str, bool] = {
    "capture": True,  # P1 hook capture
    "cards": False,  # P4 automatic card delivery
    "distill": False,  # P5 hosted distillation (also needs per-provider consent)
    "sync": False,  # P6 team sync
    "notes": False,  # D19 automatic working notes (agent final messages)
}

_TRUE = frozenset({"1", "true", "yes", "on"})
_FALSE = frozenset({"0", "false", "no", "off", ""})


class FlagError(ValueError):
    """A flag value could not be interpreted. Never guess: report it."""


def prism_config_home() -> Path:
    """PRISM's per-user config directory (mirrors ``prism.consent.registry.config_home``)."""
    override = os.environ.get("PRISM_CONFIG_HOME")
    return Path(override) if override else Path.home() / ".config" / "prism"


def _parse_bool(name: str, raw: object) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        value = raw.strip().lower()
        if value in _TRUE:
            return True
        if value in _FALSE:
            return False
    raise FlagError(f"flag {name!r} has an invalid value {raw!r}; use true or false")


def _read_tool_prism(path: Path) -> Mapping[str, Any]:
    if tomllib is None or not path.is_file():
        return {}
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    tool = data.get("tool")
    section = tool.get("prism") if isinstance(tool, dict) else None
    return section if isinstance(section, dict) else {}


def _nearest_pyproject(start: Path) -> Path | None:
    for directory in (start, *start.parents):
        candidate = directory / "pyproject.toml"
        if candidate.is_file():
            return candidate
    return None


def tool_prism_settings(cwd: Path | None = None) -> dict[str, Any]:
    """Merged ``[tool.prism]`` settings: user config, then the nearest pyproject.toml."""
    start = (cwd or Path.cwd()).resolve()
    values: dict[str, Any] = {}
    values.update(_read_tool_prism(prism_config_home() / "config.toml"))
    project = _nearest_pyproject(start)
    if project is not None:
        values.update(_read_tool_prism(project))
    return values


@dataclass(frozen=True, slots=True)
class Flags:
    enabled: bool
    capture: bool
    cards: bool
    distill: bool
    sync: bool
    notes: bool


def load_flags(
    cwd: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> Flags:
    env = os.environ if environ is None else environ
    file_values = tool_prism_settings(cwd)

    def resolve(key: str, env_name: str, default: bool) -> bool:
        if env_name in env:
            return _parse_bool(env_name, env[env_name])
        if key in file_values:
            return _parse_bool(key, file_values[key])
        return default

    enabled = resolve(MASTER, "PARALLAX", False)
    subs = {
        name: enabled and resolve(f"parallax_{name}", f"PARALLAX_{name.upper()}", default)
        for name, default in SUBFLAG_DEFAULTS.items()
    }
    return Flags(enabled=enabled, **subs)


def is_enabled(cwd: Path | None = None, environ: Mapping[str, str] | None = None) -> bool:
    """Cheap master-switch check for hook paths. Invalid values count as disabled."""
    try:
        return load_flags(cwd, environ).enabled
    except FlagError:
        return False
