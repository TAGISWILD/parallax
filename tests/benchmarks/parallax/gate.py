"""Run every registered acceptance test for one milestone."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import TypedDict

import pytest

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[2] / "parallax/acceptance"


class Scenario(TypedDict):
    name: str
    owner: str
    milestone: str
    tests: list[str]


class RequiredTests:
    def __init__(self, paths: set[Path]) -> None:
        self.paths = paths
        self.pending: set[str] = set()
        self.invalid: set[str] = set()

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        collected = {item.path.resolve() for item in session.items}
        self.invalid.update(str(path) for path in self.paths - collected)
        for item in session.items:
            self.pending.add(item.nodeid)
            if item.get_closest_marker("xfail"):
                self.invalid.add(item.nodeid)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.skipped or hasattr(report, "wasxfail"):
            self.invalid.add(report.nodeid)
        if report.when == "call" and report.passed:
            self.pending.discard(report.nodeid)


def registry() -> list[Scenario]:
    with (ROOT / "registry.toml").open("rb") as stream:
        entries: list[Scenario] = tomllib.load(stream)["scenario"]
    docs = ROOT.parents[2] / "build docs"
    design = (docs / "design/parallax-design-v5.md").read_text(encoding="utf-8")
    plan = (docs / "00-overview.md").read_text(encoding="utf-8")
    pattern = r"^\| ([ABC][ABCD2/]* · [^|]+?) \|"
    names = set(re.findall(pattern, design, re.M))
    assigned = {
        (name, milestone.strip())
        for name, milestones in re.findall(pattern + r" [^|]+ \| ([^|]+?) \|$", plan, re.M)
        for milestone in milestones.split("/")
    }
    registered = {(entry["name"], entry["milestone"]) for entry in entries}
    if (
        {name for name, _ in registered} != names
        or registered != assigned
        or len(entries) != len(registered)
        or any(not entry["tests"] for entry in entries)
    ):
        raise ValueError("registry diverges from design scenarios or assigned milestones")
    return entries


def main(milestone: str) -> int:
    entries = registry()
    selectors = {f for e in entries if e["milestone"] == milestone for f in e["tests"]}
    paths = {(ROOT / selector.split("::", 1)[0]).resolve() for selector in selectors}
    missing = sorted(p.name for p in paths if not p.is_file())
    if missing or not paths:
        print(f"{milestone} missing required tests: {', '.join(missing)}")
        return 1
    check = RequiredTests(paths)
    result = pytest.main([str(ROOT / selector) for selector in sorted(selectors)], plugins=[check])
    if check.invalid or check.pending:
        print("Missing, skipped or expected-failure cases:", sorted(check.invalid | check.pending))
        return 1
    return int(result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("milestone", choices=["M1", "M1b", "M2", "M3"])
    raise SystemExit(main(parser.parse_args().milestone))
