"""Anchors and their digests (P4 · S02/S03; v5 §3).

Methods:

* ``file_digest``: SHA-256 of the file's bytes.
* ``symbol_digest``: SHA-256 of one qualified symbol's source (``Class.method``), with
  line endings normalised (CRLF checkouts are not changes). Python uses ``ast`` and
  includes decorator expressions. Other languages use PRISM's parsers
  (``prism.parsing``) when ``prism-ctx`` is installed;
  without PRISM they are ``unsupported``, never guessed. The parser and its version are
  recorded in ``parser_version``; if the current parser differs from the one that made
  the anchor, the probe says so (``stale_parser``) instead of reporting a change.
* ``config_key``: SHA-256 of the canonical value at a dotted key in a JSON, TOML or
  INI file. The key is kept in ``symbol``.
* ``manual``: cannot be verified mechanically; applicability is always ``UNKNOWN``.

Digest functions return a ``Probe``: the digest, or why none could be computed
(missing, unreadable, ambiguous, unsupported). They never guess.
"""

from __future__ import annotations

import ast
import configparser
import hashlib
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from parallax.contracts.cards import Anchor, AssumptionRole

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

PYTHON_PARSER = "python-ast/2"
CONFIG_PARSER = "config/1"
FILE_PARSER = "bytes/1"
MANUAL_PARSER = "manual/1"

ProbeStatus = Literal["ok", "missing", "unreadable", "ambiguous", "unsupported", "stale_parser"]


@dataclass(frozen=True, slots=True)
class Probe:
    status: ProbeStatus
    digest: str | None = None
    detail: str = ""
    parser: str | None = None  # parser that produced the digest


def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _read(root: Path, rel: str) -> bytes | Probe:
    path = (root / rel).resolve()
    try:
        path.relative_to(root.resolve())
    except ValueError:
        return Probe("unsupported", detail="path leaves the worktree")
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return Probe("missing")
    except (IsADirectoryError, PermissionError, OSError) as exc:
        return Probe("unreadable", detail=type(exc).__name__)


def file_probe(root: Path, rel: str) -> Probe:
    data = _read(root, rel)
    return data if isinstance(data, Probe) else Probe("ok", _sha(data))


def _symbols(
    tree: ast.AST,
) -> dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef]]:
    found: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef]] = {}

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = f"{prefix}{child.name}"
                found.setdefault(name, []).append(child)
                walk(child, name + ".")

    walk(tree, "")
    return found


def _normalised_sha(text: str) -> str:
    # Line endings are a checkout setting (core.autocrlf), not a change to the symbol.
    return _sha(text.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8"))


def _python_symbol(data: bytes, symbol: str) -> Probe:
    try:
        source = data.decode("utf-8")
        tree = ast.parse(source)
    except (UnicodeDecodeError, SyntaxError):
        return Probe("unreadable", detail="cannot parse", parser=PYTHON_PARSER)
    nodes = _symbols(tree).get(symbol, [])
    if not nodes:
        return Probe("missing", detail=f"symbol {symbol} not found", parser=PYTHON_PARSER)
    if len(nodes) > 1:
        return Probe(
            "ambiguous", detail=f"{symbol} is defined {len(nodes)} times", parser=PYTHON_PARSER
        )
    node = nodes[0]
    decorators = [ast.get_source_segment(source, expr) or "" for expr in node.decorator_list]
    definition = ast.get_source_segment(source, node) or ""
    segment = "\n".join([*(f"@{decorator}" for decorator in decorators), definition])
    return Probe("ok", _normalised_sha(segment), parser=PYTHON_PARSER)


def prism_parser_version(rel: str) -> str | None:
    """``prism-<version>/<language>`` for files PRISM can parse, else ``None``."""
    try:
        import prism
        from prism.discovery.language import detect_language
        from prism.parsing.base_parser import get_parser
    except ImportError:
        return None
    language = detect_language(rel)
    if language is None or get_parser(language) is None:
        return None
    return f"prism-{getattr(prism, '__version__', 'unknown')}/{language}"


def _prism_symbol(rel: str, data: bytes, symbol: str) -> Probe:
    version = prism_parser_version(rel)
    if version is None:
        return Probe("unsupported", detail="no parser for this language (install prism-ctx)")
    from prism.discovery.language import detect_language
    from prism.parsing.base_parser import get_parser

    language = detect_language(rel)
    parser = get_parser(language) if language else None
    if parser is None:  # pragma: no cover - prism_parser_version checked this
        return Probe("unsupported")
    parsed = parser.parse(rel, data, rel.rsplit(".", 1)[0].replace("/", "."), False)
    if parsed.parse_error:
        return Probe("unreadable", detail="cannot parse", parser=version)
    matches = [s for s in parsed.symbols if s.qualname == symbol]
    if not matches:
        return Probe("missing", detail=f"symbol {symbol} not found", parser=version)
    if len(matches) > 1:
        return Probe(
            "ambiguous", detail=f"{symbol} is defined {len(matches)} times", parser=version
        )
    start, end = matches[0].lines
    lines = data.decode("utf-8", "replace").splitlines()
    return Probe("ok", _normalised_sha("\n".join(lines[start - 1 : end])), parser=version)


def symbol_probe(root: Path, rel: str, symbol: str, parser_version: str | None = None) -> Probe:
    """Digest of ``symbol`` in ``rel``. With ``parser_version`` (from the anchor), the
    same parser must be available now, otherwise the result is ``stale_parser``."""
    use_ast = rel.endswith(".py") and (
        parser_version is None or parser_version.startswith("python-ast/")
    )
    if parser_version is not None:
        current = PYTHON_PARSER if use_ast else prism_parser_version(rel)
        if current != parser_version:
            return Probe(
                "stale_parser",
                detail=f"anchored with {parser_version}, now {current or 'no parser'}",
            )
    data = _read(root, rel)
    if isinstance(data, Probe):
        return data
    return _python_symbol(data, symbol) if use_ast else _prism_symbol(rel, data, symbol)


def _config_data(rel: str, data: bytes) -> Any:
    text = data.decode("utf-8")
    if rel.endswith(".json"):
        return json.loads(text)
    if rel.endswith(".toml"):
        return tomllib.loads(text)
    if rel.endswith((".ini", ".cfg")):
        parser = configparser.ConfigParser()
        parser.read_string(text)
        return {s: dict(parser[s]) for s in parser.sections()}
    raise ValueError("unsupported config format")


def config_probe(root: Path, rel: str, key: str) -> Probe:
    data = _read(root, rel)
    if isinstance(data, Probe):
        return data
    try:
        value: Any = _config_data(rel, data)
    except ValueError as exc:
        status: ProbeStatus = "unsupported" if "unsupported" in str(exc) else "unreadable"
        return Probe(status, detail=str(exc)[:80])
    except (UnicodeDecodeError, tomllib.TOMLDecodeError, configparser.Error):
        return Probe("unreadable", detail="cannot parse")
    for part in key.split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            return Probe("missing", detail=f"key {key} not found")
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return Probe("ok", _sha(canonical.encode("utf-8")))


def probe(root: Path, anchor: Anchor) -> Probe:
    if anchor.verification == "file_digest":
        return file_probe(root, anchor.path)
    if anchor.verification == "symbol_digest":
        return symbol_probe(root, anchor.path, anchor.symbol or "", anchor.parser_version or None)
    if anchor.verification == "config_key":
        return config_probe(root, anchor.path, anchor.symbol or "")
    return Probe("unsupported", detail="manual verification")


def make_anchor(
    root: Path,
    repo_id: str,
    rel: str,
    verification: str,
    observation_id: str,
    *,
    symbol: str | None = None,
    role: AssumptionRole = AssumptionRole.REQUIRED,
    expires_at: str | None = None,
) -> Anchor:
    """Build an anchor from the worktree's current content. Fails rather than record a
    digest it could not compute."""
    parser = {
        "file_digest": FILE_PARSER,
        "symbol_digest": PYTHON_PARSER,
        "config_key": CONFIG_PARSER,
        "manual": MANUAL_PARSER,
    }.get(verification)
    if parser is None:
        raise ValueError(f"unknown verification {verification!r}")
    if verification == "manual":
        digest = "manual"
    else:
        # For symbols the parser is chosen by the probe (ast or PRISM) and recorded.
        chosen = "" if verification == "symbol_digest" else parser
        candidate = Anchor(
            repo_id, rel, symbol, chosen, "", role, verification, observation_id, None
        )
        result = probe(root, candidate)
        if result.status != "ok" or result.digest is None:
            raise ValueError(f"cannot anchor {rel}: {result.status} {result.detail}".strip())
        digest = result.digest
        parser = result.parser or parser
    return Anchor(
        repo_id, rel, symbol, parser, digest, role, verification, observation_id, expires_at
    )
