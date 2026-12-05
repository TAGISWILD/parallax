"""Native continuation impact: real Git data, policy and safe failures."""

from __future__ import annotations

from pathlib import Path

import pytest

from parallax.capture import identity
from parallax.context.impact import compare
from parallax.context.repository import build, index_path, load, read_source, symbols
from parallax.handoff.delivery import Approval, Destination, Field
from parallax.store.sqlite import SqliteLedgerStore
from parallax.understanding.change_impact import continuation_impact
from tests.parallax.gitrepo import GitRepo


def approved() -> Approval:
    return Approval(Destination("codex", "openai", "mcp", "test"), frozenset({Field.UNDERSTANDING}))


def test_impact_uses_saved_commit_with_callers_and_filters_before_persistence(
    git_repo: GitRepo, tmp_path: Path
) -> None:
    git_repo.write("example/logic.py", "def calculate():\n    return 1\n")
    git_repo.write(
        "example/caller.py", "from .logic import calculate\ndef run():\n    return calculate()\n"
    )
    git_repo.write(
        "tests/test_logic.py",
        "from example.caller import run\ndef test_calc():\n    assert run()\n",
    )
    git_repo.write("secrets/prod.py", "def secret():\n    return 'PRIVATE_MARKER'\n")
    base = git_repo.commit_all()
    with SqliteLedgerStore() as ledger:
        reg = identity.register(git_repo.path, ledger)
        path = index_path(ledger.root, reg.worktree.worktree_id)
        build(git_repo.path, path, ("secrets/**",))
    raw = path.read_text()
    assert "PRIVATE_MARKER" not in raw and "secrets/prod.py" not in raw
    before = path.read_bytes()
    git_repo.write("example/logic.py", "def calculate():\n    return 2\n")
    git_repo.write("secrets/prod.py", "def secret():\n    return 'LEAK'\n")
    result = continuation_impact(
        git_repo.path, base, approved(), ("secrets/**",), tmp_path / "receipts"
    )
    assert result["status"] == "available", result
    assert "example.logic.calculate" in result["text"]
    assert "example.caller.run" in result["text"] and "tests/test_logic.py" in result["text"]
    assert "secrets" not in result["text"] and "LEAK" not in result["text"]
    assert path.read_bytes() == before


def test_denied_delivery_does_not_read_git_or_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise AssertionError("must not scan without approval")

    monkeypatch.setattr("parallax.context.impact.compare", fail)
    denied = Approval(approved().destination, frozenset())
    assert (
        continuation_impact(tmp_path, "a" * 40, denied, (), tmp_path / "receipts")["status"]
        == "withheld"
    )
    assert (
        continuation_impact(tmp_path, None, approved(), (), tmp_path / "receipts")["reason"]
        == "no_saved_commit"
    )
    assert not (tmp_path / "receipts").exists()


def test_graph_js_ts_python_relative_imports_and_duplicates() -> None:
    ts = symbols("src/logic.ts", b"export function calculate(): number { return 1; }")
    assert ts[0].name == "logic.calculate"
    caller = symbols(
        "src/caller.ts",
        b"import { calculate as calc } from './logic'; export const run = () => calc();",
    )
    assert caller[0].calls == ("logic.calculate",)
    js = symbols(
        "web/cart.js",
        b"export class Cart { total() { return this.count(); } count() { return 1; } }",
    )
    assert next(s for s in js if s.name == "web.cart.Cart.total").calls == ("web.cart.Cart.count",)
    with pytest.raises(ValueError, match="ambiguous"):
        symbols("dup.py", b"def f(): pass\ndef f(): pass\n")
    with pytest.raises(ValueError):
        symbols("broken.ts", b"function (")


@pytest.mark.parametrize("state", ["staged", "untracked", "committed", "deleted"])
def test_diff_includes_each_local_change_state(
    git_repo: GitRepo, tmp_path: Path, state: str
) -> None:
    git_repo.write("logic.py", "def f():\n    return 1\n")
    base = git_repo.commit_all()
    path = tmp_path / "index.json"
    build(git_repo.path, path, ())
    if state == "deleted":
        (git_repo.path / "logic.py").unlink()
    elif state == "untracked":
        git_repo.write("new.py", "def g():\n    return 3\n")
    else:
        git_repo.write("logic.py", "def f():\n    return 2\n")
        if state == "staged":
            git_repo.git("add", "logic.py")
        elif state == "committed":
            git_repo.commit_all()
    result = compare(git_repo.path, base, path, ())
    assert result["changed"]
    assert result["changed"][0]["change"] == (
        "removed" if state == "deleted" else "added" if state == "untracked" else "modified"
    )


def test_policy_tightening_filters_old_index(git_repo: GitRepo, tmp_path: Path) -> None:
    git_repo.write("private/logic.py", "def secret(): return 1\n")
    path = tmp_path / "index.json"
    build(git_repo.path, path, ())
    assert "private/logic.py" not in load(git_repo.path, path, ("private/**",))["files"]


def test_unborn_repository_and_symlink_are_safe(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git = GitRepo(repo)
    git.git("init", "-q")
    git.write("ok.py", "def ok(): return 1\n")
    try:
        (repo / "link.py").symlink_to(repo / "ok.py")
    except OSError:
        pass
    else:
        with pytest.raises((OSError, ValueError)):
            read_source(repo, "link.py")
    result = build(repo, tmp_path / "index.json", ())
    assert result["files"] == 1


def test_excluded_module_references_are_filtered_even_from_public_callers(
    git_repo: GitRepo, tmp_path: Path
) -> None:
    git_repo.write("internalplans/prod.py", "def reveal(): return 1\n")
    git_repo.write(
        "caller.py", "from internalplans.prod import reveal\ndef run(): return reveal()\n"
    )
    base = git_repo.commit_all()
    index = tmp_path / "index.json"
    build(git_repo.path, index, ("internalplans/**",))
    assert "internalplans" not in index.read_text()
    build(git_repo.path, index, ())
    assert "internalplans" in index.read_text()
    filtered = load(git_repo.path, index, ("internalplans/**",))
    assert "internalplans" not in str(filtered)
    git_repo.write(
        "caller.py", "from internalplans.prod import reveal\ndef run(): return reveal() + 1\n"
    )
    result = compare(git_repo.path, base, index, ("internalplans/**",))
    assert "internalplans" not in str(result)


def test_noncode_and_unreadable_changes_remain_unmapped(git_repo: GitRepo, tmp_path: Path) -> None:
    git_repo.write("bad.ts", "export function f() {return 1;}")
    git_repo.write("README.txt", "a")
    base = git_repo.commit_all()
    index = tmp_path / "index.json"
    build(git_repo.path, index, ())
    git_repo.write("bad.ts", "function (")
    git_repo.write("README.txt", "b")
    assert set(compare(git_repo.path, base, index, ())["unmapped_files"]) == {
        "bad.ts",
        "README.txt",
    }


def test_file_budget_is_explicit_and_never_claims_complete(
    git_repo: GitRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git_repo.write("one.py", "def f(): return 1\n")
    git_repo.write("two.py", "def f(): return 2\n")
    monkeypatch.setattr("parallax.context.repository.MAX_FILES", 1)
    result = build(git_repo.path, tmp_path / "index.json", ())
    assert result["files"] == 1 and result["skipped"] >= 1
    assert "not a complete" in result["notice"]


def test_src_package_imports_resolve_to_unique_indexed_symbols(
    git_repo: GitRepo, tmp_path: Path
) -> None:
    git_repo.write(
        "src/pagination.py", "def decode(c): return int(c)\ndef page(c): return decode(c)\n"
    )
    git_repo.write(
        "tests/test_page.py",
        "from src.pagination import decode, page\ndef test_direct(): return decode('1')\ndef test_page(): return page('1')\n",
    )
    base = git_repo.commit_all()
    index = tmp_path / "index.json"
    build(git_repo.path, index, ())
    git_repo.write(
        "src/pagination.py",
        "def decode(c): return 0 if c is None else int(c)\ndef page(c): return decode(c)\n",
    )
    change = next(
        c
        for c in compare(git_repo.path, base, index, ())["changed"]
        if c["symbol"] == "pagination.decode"
    )
    assert set(change["callers"]) == {
        "pagination.page",
        "tests.test_page.test_direct",
        "tests.test_page.test_page",
    }
    assert change["tests"] == ["tests/test_page.py"]
