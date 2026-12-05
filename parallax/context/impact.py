"""Compare current code with a saved local Git commit using Parallax metadata."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from parallax.context.repository import MAX_FILE_BYTES, load, read_source, symbols
from parallax.handoff.delivery import is_excluded
from parallax.observe.git import GitError, run_git


def compare(root: Path, base: str, index: Path, exclusions: tuple[str, ...]) -> dict[str, Any]:
    if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", base) is None:
        raise ValueError("saved commit must be a full object ID")
    run_git(root, "rev-parse", "--verify", base + "^{commit}")
    diff = run_git(
        root,
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "--name-only",
        "-z",
        base,
        "--",
    )
    untracked = run_git(root, "ls-files", "--others", "--exclude-standard", "-z")
    paths = sorted(set((diff + untracked).decode("utf-8", "strict").split("\0")) - {""})
    try:
        snapshot = load(root, index, exclusions)
    except (OSError, ValueError, TypeError):
        snapshot = {"files": {}, "head": None}
    all_symbols: dict[str, dict[str, Any]] = {}
    reverse: dict[str, set[str]] = {}
    ambiguous: set[str] = set()
    for path, file in snapshot["files"].items():
        for symbol in file["symbols"]:
            name = symbol["name"]
            if name in all_symbols:
                ambiguous.add(name)
            all_symbols[name] = {**symbol, "path": path}
    for name in ambiguous:
        all_symbols.pop(name, None)  # never pick a winner for conflicting module layouts
    for name, symbol in all_symbols.items():
        for target in symbol["calls"]:
            # Python supports both importable src packages and the conventional
            # src-layout search root. Resolve only to an actual unique symbol.
            resolved = target
            if resolved not in all_symbols and resolved.startswith("src."):
                resolved = resolved[4:]
            if resolved in all_symbols:
                reverse.setdefault(resolved, set()).add(name)
    changed: list[dict[str, Any]] = []
    unmapped: list[str] = []
    limited = False
    for path in paths:
        if is_excluded(path, exclusions):
            continue
        if len(changed) + len(unmapped) >= 100:
            limited = True
            break
        if Path(path).suffix not in {".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"}:
            unmapped.append(path)
            continue
        try:
            current_data = read_source(root, path)
            current = {s.name: s for s in symbols(path, current_data)}
        except FileNotFoundError:
            current = {}
        except (OSError, ValueError, SyntaxError, UnicodeError, RecursionError):
            unmapped.append(path)
            continue
        try:
            listing = run_git(root, "ls-tree", "-z", base, "--", path)
            if not listing:
                old = {}
                size = 0
            else:
                # Resolve literal paths using ls-tree before reading a bounded blob.
                info = listing.split(b"\t", 1)[0].split()
                if len(info) != 3 or info[1] != b"blob" or info[0] == b"120000":
                    raise ValueError("saved path is not an ordinary blob")
                oid = info[2].decode("ascii")
                size = int(run_git(root, "cat-file", "-s", oid).decode())
            if size > MAX_FILE_BYTES:
                unmapped.append(path)
                continue
            if listing:
                old = {s.name: s for s in symbols(path, run_git(root, "cat-file", "blob", oid))}
        except (GitError, ValueError, SyntaxError, UnicodeError, RecursionError):
            unmapped.append(path)
            continue
        names = sorted(
            n
            for n in old.keys() | current.keys()
            if n not in old or n not in current or old[n].digest != current[n].digest
        )
        for name in names:
            if len(changed) >= 100:
                limited = True
                break
            callers: set[str] = set()
            frontier = {name}
            for _depth in range(3):
                frontier = {
                    caller for target in frontier for caller in reverse.get(target, ())
                } - callers
                callers.update(frontier)
                if len(callers) >= 100:
                    limited = True
                    break
            callers.discard(name)
            callers = set(sorted(callers)[:100])
            tests = sorted(
                {
                    all_symbols[n]["path"]
                    for n in callers
                    if n in all_symbols
                    and (
                        all_symbols[n]["path"].startswith("tests/")
                        or Path(all_symbols[n]["path"]).name.startswith("test_")
                    )
                }
            )
            changed.append(
                {
                    "symbol": name,
                    "file": path,
                    "change": "added"
                    if name not in old
                    else "removed"
                    if name not in current
                    else "modified",
                    "callers": sorted(callers),
                    "tests": tests,
                }
            )
        if not names:
            unmapped.append(path)  # changed imports/module-level code is still real work
    return {
        "base_commit": base,
        "changed": changed,
        "unmapped_files": unmapped,
        "index_head": snapshot["head"],
        "limited": limited,
        "notice": "Parallax advisory Python/JS/TS static graph; dynamic calls and other languages are unresolved. Index edges may be stale. An empty test list does not prove no coverage. Suggested tests have not been run. No Git fetch or full scan was performed.",
    }
