"""Direct Tree-sitter structure for JS/TS; never imports PRISM or executes code."""

from __future__ import annotations

import hashlib
import posixpath
import re
from importlib.metadata import version
from pathlib import Path

from tree_sitter import Language, Node, Parser

from parallax.context.repository import Symbol, module_name

EXTENSIONS = {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"}


def parser_version(path: str) -> str | None:
    if Path(path).suffix not in EXTENSIONS:
        return None
    grammar = (
        "tree-sitter-typescript" if path.endswith((".ts", ".tsx")) else "tree-sitter-javascript"
    )
    return f"tree-sitter-{version('tree-sitter')}/{grammar}-{version(grammar)}"


def parse(path: str, data: bytes) -> list[Symbol]:
    if path.endswith((".ts", ".tsx")):
        import tree_sitter_typescript as grammar

        language = Language(
            grammar.language_tsx() if path.endswith(".tsx") else grammar.language_typescript()
        )
    else:
        import tree_sitter_javascript as javascript

        language = Language(javascript.language())
    tree = Parser(language).parse(data)
    if tree.root_node.has_error:
        raise ValueError("source contains parse errors")
    module = module_name(path)
    imports: dict[str, str] = {}

    def text(node: Node | None) -> str:
        return (
            "" if node is None else data[node.start_byte : node.end_byte].decode("utf-8", "strict")
        )

    for node in tree.root_node.named_children:
        if node.type != "import_statement":
            continue
        source = text(node.child_by_field_name("source")).strip("'\"")
        if not source.startswith("."):
            continue  # external packages cannot be resolved from this repository
        target = module_name(posixpath.normpath(posixpath.join(posixpath.dirname(path), source)))
        for child in node.named_children:
            if child.type != "import_clause":
                continue
            for item in child.named_children:
                if item.type == "named_imports":
                    for specifier in item.named_children:
                        name = text(specifier.child_by_field_name("name"))
                        alias = text(specifier.child_by_field_name("alias")) or name
                        imports[alias] = target + "." + name
                elif item.type == "namespace_import":
                    imports[text(item.named_children[-1])] = target
                elif item.type == "identifier":
                    # Default export identity is not guessed.
                    continue
    out: list[Symbol] = []
    definitions = {
        "function_declaration",
        "generator_function_declaration",
        "class_declaration",
        "method_definition",
        "abstract_class_declaration",
    }

    def walk(node: Node, scope: tuple[str, ...], calls: set[str] | None) -> None:
        name = text(node.child_by_field_name("name"))
        is_function_variable = node.type == "variable_declarator" and any(
            c.type in {"arrow_function", "function_expression"} for c in node.named_children
        )
        if (
            (node.type in definitions or is_function_variable)
            and name
            and re.fullmatch(r"[\w$]+", name)
        ):
            own_calls: set[str] = set()
            for child in node.named_children:
                walk(child, (*scope, name), own_calls)
            out.append(
                Symbol(
                    ".".join((module, *scope, name)),
                    path,
                    node.start_point.row + 1,
                    node.end_point.row + 1,
                    hashlib.sha256(data[node.start_byte : node.end_byte]).hexdigest(),
                    tuple(sorted(own_calls)),
                )
            )
            return
        if node.type == "call_expression" and calls is not None:
            called = text(node.child_by_field_name("function"))
            if re.fullmatch(r"[\w$]+(?:\.[\w$]+)*", called):
                first, _, rest = called.partition(".")
                if first in imports:
                    called = imports[first] + ("." + rest if rest else "")
                elif first == "this" and len(scope) >= 2:
                    called = ".".join((module, *scope[:-1], rest))
                else:
                    called = module + "." + called
                calls.add(called)
        for child in node.named_children:
            walk(child, scope, calls)

    walk(tree.root_node, (), None)
    return sorted(out, key=lambda s: (s.name, s.start))
