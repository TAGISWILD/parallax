"""Read-only inventory for one Windows profile. Report only fixed labels."""

from __future__ import annotations

import json
import os
import re
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path, PureWindowsPath
from typing import Any

if sys.version_info >= (3, 11):
    import tomllib
else:
    try:
        import tomli as tomllib
    except ImportError:
        raise SystemExit("The runtime inventory requires Python 3.11+ or tomli.") from None

PARALLAX_MODULES = {"parallax", "parallax.understanding.mcp_server"}


def launch_summary(server: dict[str, Any]) -> tuple[str, bool]:
    command = server.get("command")
    if not isinstance(command, str):
        return "launch withheld", False

    executable = PureWindowsPath(command).name.lower()
    if executable in {"parallax", "parallax.exe"}:
        return "Parallax CLI (arguments withheld)", True

    args = server.get("args")
    if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
        return "launch withheld", False
    if not re.fullmatch(r"(?:py|python(?:3(?:\.\d+)?)?)(?:\.exe)?", executable):
        return "launch withheld", False

    module_args = args[1:] if args[:1] == ["-I"] else args
    if module_args[:1] == ["-m"] and len(module_args) >= 2 and module_args[1] in PARALLAX_MODULES:
        return "Python module launch (arguments withheld)", True
    return "Python launch (arguments withheld)", False


def show_servers(scope: str, groups: list[Any]) -> None:
    if any(
        not isinstance(group, dict) or any(not isinstance(spec, dict) for spec in group.values())
        for group in groups
    ):
        print(f"{scope}: invalid server table")
        return

    found = False
    for group in groups:
        for name, spec in group.items():
            launch, recognised = launch_summary(spec)
            if name.casefold() != "parallax" and not recognised:
                continue
            found = True
            env = spec.get("env")
            override = isinstance(env, dict) and "PARALLAX_HOME" in env
            store = "store override configured" if override else "no store override in entry"
            print(f"{scope}: Parallax entry found; {launch}; {store}")
    if not found:
        print(f"{scope}: no Parallax entry found")


def show_config(label: str, path: Path, *, claude_projects: bool = False) -> None:
    is_toml = path.suffix == ".toml"
    try:
        with path.open("rb") as stream:
            config = tomllib.load(stream) if is_toml else json.load(stream)
    except FileNotFoundError:
        print(f"{label}: config missing")
        return
    except OSError:
        print(f"{label}: config unreadable")
        return
    except (ValueError, RecursionError):
        print(f"{label}: invalid config")
        return
    if not isinstance(config, dict):
        print(f"{label}: invalid config")
        return

    key = "mcp_servers" if is_toml else "mcpServers"
    show_servers(label, [config.get(key, {})])
    if claude_projects:
        projects = config.get("projects", {})
        if not isinstance(projects, dict) or any(
            not isinstance(v, dict) for v in projects.values()
        ):
            print("Claude Code projects: invalid project table")
            return
        show_servers("Claude Code projects", [v.get(key, {}) for v in projects.values()])


def show_hooks(label: str, path: Path) -> None:
    try:
        body = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        print(f"{label}: config missing")
    except (OSError, UnicodeError):
        print(f"{label}: config unreadable")
    else:
        print(f"{label}: {body.casefold().count('parallax')} textual Parallax references")


def show_path_status(label: str, path: Path) -> None:
    try:
        path.expanduser().stat()
    except FileNotFoundError:
        print(f"{label}: missing")
    except (OSError, RuntimeError, ValueError):
        print(f"{label}: inaccessible")
    else:
        print(f"{label}: present")


def show_package_status() -> None:
    for name in ("parallaxio", "parallax-ctx"):
        try:
            version(name)
        except PackageNotFoundError:
            continue
        print("Parallax package in inventory interpreter: present")
        return
    print("Parallax package in inventory interpreter: missing")


def main() -> None:
    home = Path.home()
    codex = Path(os.environ.get("CODEX_HOME") or home / ".codex")
    claude = Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude")
    appdata = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
    localappdata = Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local")

    print("Scope: current Windows profile, current project, and inventory interpreter")
    show_config("Codex", codex / "config.toml")
    show_config("Claude Code user", home / ".claude.json", claude_projects=True)
    show_config("Claude Code current project", Path(".mcp.json"))
    show_config("Claude Desktop roaming", appdata / "Claude" / "claude_desktop_config.json")
    desktop_data = localappdata / "Claude-Data"
    try:
        profiles = list(desktop_data.iterdir())
    except FileNotFoundError:
        print("Claude Desktop packaged: profile directory missing")
    except OSError:
        print("Claude Desktop packaged: profile directory unreadable")
    else:
        packaged = [p for p in profiles if p.name.casefold().startswith("claude_")]
        if not packaged:
            print("Claude Desktop packaged: no matching profile directory")
        for profile in packaged:
            show_config("Claude Desktop packaged", profile / "claude_desktop_config.json")

    gemini = home / ".gemini"
    show_config("Antigravity CLI", gemini / "config" / "mcp_config.json")
    show_config("Antigravity IDE", gemini / "antigravity-ide" / "mcp_config.json")

    show_hooks("Codex user hooks", codex / "hooks.json")
    show_hooks("Claude Code user hooks", claude / "settings.json")
    show_hooks("Claude Code project hooks", Path(".claude/settings.json"))
    show_hooks("Claude Code local project hooks", Path(".claude/settings.local.json"))

    store_override = os.environ.get("PARALLAX_HOME")
    if store_override:
        show_path_status("Inventory environment store override", Path(store_override))
    else:
        print("Inventory environment store override: unset")
    prism = Path(os.environ.get("PRISM_CONFIG_HOME") or home / ".config" / "prism")
    show_path_status("Default store location", prism / "parallax")
    show_path_status("Local app data Parallax location", localappdata / "Parallax")
    show_package_status()


if __name__ == "__main__":
    main()
