"""P4 · S02: symbol anchors for non-Python files through PRISM's parsers."""

from __future__ import annotations

import dataclasses

import pytest

from parallax.cards import anchors
from parallax.cards.anchors import prism_parser_version, symbol_probe
from parallax.cards.applicability import check
from parallax.contracts.cards import Applicability
from tests.parallax.unit.cards.conftest import Cards

CART_TS = (
    "export class Cart {\n  total(items) {\n    return items.length;\n  }\n}\n"
    "function helper() { return 1 }\n"
)
DUPLICATED_TS = "function f() {}\nfunction f() {}\n"


def test_without_prism_other_languages_are_unsupported(
    cards: Cards, monkeypatch: pytest.MonkeyPatch
) -> None:
    cards.repo.write("web/cart.ts", CART_TS)
    monkeypatch.setattr(anchors, "prism_parser_version", lambda rel: None)
    probe = symbol_probe(cards.repo.path, "web/cart.ts", "Cart.total")
    assert probe.status == "unsupported" and "prism-ctx" in probe.detail
    with pytest.raises(ValueError, match="unsupported"):
        cards.anchor("web/cart.ts", "symbol_digest", "Cart.total")


def test_python_symbols_never_need_prism(cards: Cards, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(anchors, "prism_parser_version", lambda rel: None)
    anchor = cards.anchor("app/session.py", "symbol_digest", "SessionStore.save")
    assert anchor.parser_version == anchors.PYTHON_PARSER


prism = pytest.importorskip("prism.parsing.base_parser", reason="prism-ctx is not installed")


@pytest.fixture
def ts_supported() -> None:
    if prism_parser_version("web/cart.ts") is None:
        pytest.skip("this PRISM install has no TypeScript parser")


def test_prism_symbol_anchor_and_change_detection(cards: Cards, ts_supported: None) -> None:
    cards.repo.write("web/cart.ts", CART_TS)
    anchor = cards.anchor("web/cart.ts", "symbol_digest", "Cart.total")
    assert anchor.parser_version.startswith("prism-") and anchor.parser_version.endswith(
        "/typescript"
    )
    rev = cards.store.latest(
        cards.concluded(
            "Cart total",
            "counts items",
            cards.assumption("total counts", "symbol_digest", (anchor,)),
        )
    )
    path = cards.repo.path / "web/cart.ts"
    path.write_text(CART_TS.replace("return 1", "return 2"))  # unrelated symbol
    assert check(rev, cards.repo.path).result is Applicability.CHECKED
    path.write_text(CART_TS.replace("items.length", "items.length + 1"))
    assert check(rev, cards.repo.path).result is Applicability.CHANGED


def test_parser_change_is_unknown_not_changed(cards: Cards, ts_supported: None) -> None:
    cards.repo.write("web/cart.ts", CART_TS)
    anchor = cards.anchor("web/cart.ts", "symbol_digest", "Cart.total")
    old = dataclasses.replace(anchor, parser_version="prism-0.0.0/typescript")
    rev = cards.store.latest(
        cards.concluded("Cart total", "counts", cards.assumption("total", "symbol_digest", (old,)))
    )
    report = check(rev, cards.repo.path)
    assert report.result is Applicability.UNKNOWN
    assert "parser changed since anchoring" in report.items[0]["reason"]
    assert (
        symbol_probe(cards.repo.path, "web/cart.ts", "Cart.total", old.parser_version).status
        == "stale_parser"
    )


def test_prism_ambiguous_and_missing(cards: Cards, ts_supported: None) -> None:
    cards.repo.write("web/cart.ts", CART_TS)
    assert symbol_probe(cards.repo.path, "web/cart.ts", "Cart.nope").status == "missing"
    # PRISM keeps the later of two same-named declarations, as JavaScript does at
    # runtime, so this is one symbol (the second), not an ambiguous one.
    cards.repo.write("web/dup.ts", DUPLICATED_TS)
    assert symbol_probe(cards.repo.path, "web/dup.ts", "f").status == "ok"
