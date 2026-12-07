"""Bounded Python/JS/TS symbol/call index; no PRISM imports or code execution.

The index is advisory: dynamic dispatch, aliases assigned at runtime and other
languages are not resolved. Files are filtered before reading and serialization.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import stat
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from parallax.handoff.delivery import is_excluded
from parallax.observe.git import GitError, run_git

MAX_FILES = 2000
MAX_FILE_BYTES = 1 << 20
MAX_TOTAL_BYTES = 16 << 20
MAX_INDEX_BYTES = 32 << 20


@dataclass(frozen=True)
class Symbol:
    name: str
    path: str
    start: int
    end: int
    digest: str
    calls: tuple[str, ...]


def module_name(path: str) -> str:
    value = str(Path(path).with_suffix("")).replace("\\", "/")
    parts = value.split("/")
    if parts[0] == "src":
        parts = parts[1:]
    if parts[-1] in {"__init__", "index"}:
        parts = parts[:-1]
    return ".".join(parts)


def _parts(path: str) -> tuple[str, ...]:
    parts = tuple(path.split("/"))
    if not parts or any(p in {"", ".", ".."} or "\\" in p for p in parts):
        raise ValueError("unsafe repository path")
    return parts


if sys.platform != "win32":

    def read_source(root: Path, path: str) -> bytes:
        """Descriptor-relative traversal refuses all symlinks and special files."""
        parts = _parts(path)
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for part in parts[:-1]:
                child = os.open(
                    part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory
                )
                os.close(directory)
                directory = child
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, "rb") as stream:
                before = os.fstat(stream.fileno())
                if (
                    not stat.S_ISREG(before.st_mode)
                    or before.st_size > MAX_FILE_BYTES
                    or before.st_nlink != 1
                ):
                    raise ValueError("source is not a bounded regular private file")
                data = stream.read(MAX_FILE_BYTES + 1)
                after = os.fstat(stream.fileno())
                if len(data) > MAX_FILE_BYTES or (
                    before.st_size,
                    before.st_mtime_ns,
                    before.st_ctime_ns,
                ) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                    raise ValueError("source changed during scan")
                return data
        finally:
            os.close(directory)
else:

    def read_source(root: Path, path: str) -> bytes:
        """Windows refuses reparse points; directory-swap races remain unqualified."""
        parts = _parts(path)
        target = root
        for part in parts:
            target /= part
            info = target.lstat()
            if (
                stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                raise ValueError("source traverses a reparse point")
        with target.open("rb") as stream:
            before = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_size > MAX_FILE_BYTES
                or before.st_nlink != 1
            ):
                raise ValueError("source is not a bounded regular private file")
            data = stream.read(MAX_FILE_BYTES + 1)
            after = os.fstat(stream.fileno())
        current = target.stat()
        if len(data) > MAX_FILE_BYTES or (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
        ) != (current.st_dev, current.st_ino, after.st_size, after.st_mtime_ns):
            raise ValueError("source changed during scan")
        return data


def symbols(path: str, data: bytes) -> list[Symbol]:
    if not path.endswith(".py"):
        from parallax.context.javascript import parse

        return parse(path, data)
    tree = ast.parse(data)
    module = module_name(path)
    imports: dict[str, str] = {}
    package = module if path.endswith("/__init__.py") else module.rpartition(".")[0]
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports[alias.asname or alias.name.split(".")[0]] = (
                    alias.name if alias.asname else alias.name.split(".")[0]
                )
        elif isinstance(node, ast.ImportFrom):
            prefix = node.module or ""
            if node.level:
                base = package.split(".") if package else []
                prefix = ".".join(base[: len(base) - node.level + 1] + ([prefix] if prefix else []))
            for alias in node.names:
                if alias.name != "*":
                    imports[alias.asname or alias.name] = ".".join(
                        p for p in (prefix, alias.name) if p
                    )
    definitions: dict[str, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef] = {}
    calls: dict[str, set[str]] = {}

    class Visitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.scope: list[str] = []
            self.current: str | None = None

        def definition(self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> None:
            name = ".".join([module, *self.scope, node.name]).strip(".")
            if name in definitions:
                raise ValueError("ambiguous duplicate symbol")
            definitions[name] = node
            old = self.current
            self.current = name
            self.scope.append(node.name)
            calls[name] = set()
            for child in node.body:
                self.visit(child)
            self.scope.pop()
            self.current = old

        visit_FunctionDef = definition
        visit_AsyncFunctionDef = definition
        visit_ClassDef = definition

        def visit_Call(self, node: ast.Call) -> None:
            if self.current:
                name = ast.unparse(node.func)
                if all(part.isidentifier() for part in name.split(".")):
                    first, _, rest = name.partition(".")
                    if first in imports:
                        name = imports[first] + ("." + rest if rest else "")
                    elif first == "self" and len(self.scope) >= 2:
                        name = ".".join([module, *self.scope[:-1], rest])
                    else:
                        name = module + "." + name
                    calls[self.current].add(name)
            self.generic_visit(node)

    Visitor().visit(tree)
    return [
        Symbol(
            name,
            path,
            min([node.lineno, *[d.lineno for d in getattr(node, "decorator_list", [])]]),
            node.end_lineno or node.lineno,
            hashlib.sha256(ast.dump(node, include_attributes=False).encode()).hexdigest(),
            tuple(sorted(calls[name])),
        )
        for name, node in sorted(definitions.items())
    ]


def excluded_symbol(name: str, globs: tuple[str, ...]) -> bool:
    # A reference in a public file can point into an excluded module. Do not
    # retain that target's metadata merely because the caller is public.
    parts = name.split(".")
    for length in range(1, len(parts) + 1):
        stem = "/".join(parts[:length])
        for prefix in ("", "src/"):
            for suffix in (
                ".py",
                ".js",
                ".jsx",
                ".ts",
                ".tsx",
                "/__init__.py",
                "/index.ts",
                "/index.js",
            ):
                if is_excluded(prefix + stem + suffix, globs):
                    return True
    return False


def index_path(store_root: Path, worktree_id: str) -> Path:
    from parallax.contracts.ids import is_id

    if not is_id(worktree_id):
        raise ValueError("invalid worktree identity")
    return store_root / "repository-context" / f"{worktree_id}.json"


def build(root: Path, destination: Path, exclude_globs: tuple[str, ...]) -> dict[str, Any]:
    """Explicit setup/refresh only. Atomically publish bounded metadata, never code."""
    started = time.monotonic()
    root = root.resolve()

    def current_head() -> str | None:
        try:
            return run_git(root, "rev-parse", "--verify", "HEAD").decode().strip()
        except GitError:
            return None  # an unborn repository still has useful working files

    head = current_head()
    paths = sorted(
        set(
            run_git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
            .decode("utf-8", "strict")
            .split("\0")
        )
        - {""}
    )
    files: dict[str, Any] = {}
    total = 0
    skipped = 0
    for path in paths:
        if is_excluded(path, exclude_globs):
            continue  # no excluded path, digest, count or source is persisted
        if len(files) >= MAX_FILES or time.monotonic() - started > 10:
            skipped += 1
            continue
        if Path(path).suffix not in {".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"}:
            skipped += 1
            continue
        try:
            data = read_source(root, path)
            if total + len(data) > MAX_TOTAL_BYTES:
                skipped += 1
                continue
            parsed = symbols(path, data)
        except (OSError, ValueError, SyntaxError, UnicodeError, RecursionError):
            skipped += 1
            continue
        total += len(data)
        files[path] = {
            "digest": hashlib.sha256(data).hexdigest(),
            "symbols": [
                {
                    **asdict(s),
                    "calls": [c for c in s.calls if not excluded_symbol(c, exclude_globs)],
                }
                for s in parsed
            ],
        }
    head_after = current_head()
    document = {
        "format": 1,
        "workspace": str(root),
        "head": head,
        "head_stable": head == head_after,
        "files": files,
        "skipped": skipped,
        "notice": "Python/JS/TS static structure only; not a complete or authoritative call graph.",
    }
    raw = json.dumps(document, sort_keys=True).encode()
    if len(raw) > MAX_INDEX_BYTES:
        raise ValueError("repository metadata exceeds index budget")
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, destination)
    finally:
        temp.unlink(missing_ok=True)
    return {
        "files": len(files),
        "skipped": skipped,
        "head_stable": head == head_after,
        "notice": document["notice"],
    }


def load(root: Path, source: Path, exclude_globs: tuple[str, ...]) -> dict[str, Any]:
    if source.stat().st_size > MAX_INDEX_BYTES:
        raise ValueError("repository index exceeds budget")
    doc = json.loads(source.read_text(encoding="utf-8"))
    if (
        doc.get("format") != 1
        or doc.get("workspace") != str(root.resolve())
        or not isinstance(doc.get("files"), dict)
    ):
        raise ValueError("repository index identity or format mismatch")
    if len(doc["files"]) > MAX_FILES:
        raise ValueError("repository index exceeds file budget")
    for path, file in doc["files"].items():
        _parts(path)
        if not isinstance(file, dict) or not isinstance(file.get("symbols"), list):
            raise ValueError("invalid file metadata")
        for symbol in file["symbols"]:
            if (
                not isinstance(symbol, dict)
                or not isinstance(symbol.get("name"), str)
                or not isinstance(symbol.get("calls"), list)
                or not all(isinstance(c, str) for c in symbol["calls"])
            ):
                raise ValueError("invalid symbol metadata")
    # Policy may have tightened since setup; filter all metadata before using it.
    doc["files"] = {p: f for p, f in doc["files"].items() if not is_excluded(p, exclude_globs)}
    for file in doc["files"].values():
        for symbol in file["symbols"]:
            symbol["calls"] = [c for c in symbol["calls"] if not excluded_symbol(c, exclude_globs)]
    return dict(doc)
