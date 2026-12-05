"""Shared Parallax test fixtures: fake clock and isolated app-data directories.

No test may touch the real user app-data directory: ``PARALLAX_HOME`` and
``PRISM_CONFIG_HOME`` point into a temporary directory for every test, and the
Parallax flag environment variables are cleared.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from parallax.contracts import clock
from tests.parallax.gitrepo import GitRepo


@pytest.fixture(autouse=True)
def parallax_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "parallax-home"
    prism_home = tmp_path / "prism-config"
    monkeypatch.setenv("PARALLAX_HOME", str(home))
    monkeypatch.setenv("PRISM_CONFIG_HOME", str(prism_home))
    for name in list(os.environ):
        if name == "PARALLAX" or (name.startswith("PARALLAX_") and name != "PARALLAX_HOME"):
            monkeypatch.delenv(name)
    return home


@pytest.fixture(autouse=True)
def fake_clock() -> Iterator[clock.FakeClock]:
    fake = clock.FakeClock()
    with clock.use_clock(fake):
        yield fake


@pytest.fixture
def git_repo(tmp_path: Path) -> GitRepo:
    repo = GitRepo(tmp_path / "repo")
    repo.path.mkdir()
    repo.git("init", "-q")
    repo.git("config", "core.autocrlf", "false")
    repo.write("README.md", "hello\n")
    repo.write("src/app.py", "print('hi')\n")
    repo.commit_all("initial")
    return repo
