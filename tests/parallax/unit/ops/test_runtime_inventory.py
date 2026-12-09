from __future__ import annotations

import json
from importlib.metadata import PackageNotFoundError
from pathlib import Path

import pytest

from scripts import inventory_parallax_runtime
from scripts.inventory_parallax_runtime import show_config


def test_inventory_withholds_untrusted_json_values(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "claude.json"
    path.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "Parallax": {
                        "command": r"C:\PRIVATE_COMMAND_PATH\python.exe",
                        "args": [
                            "-I",
                            "-m",
                            "parallax.understanding.mcp_server",
                            "--api-token",
                            "SYNTHETIC_TOKEN_ONLY",
                            "https://user:SYNTHETIC_URL_PASSWORD@example.invalid",
                            "AUTH=SYNTHETIC_INLINE_SECRET",
                        ],
                        "env": {"PARALLAX_HOME": "PRIVATE_STORE_PATH"},
                    },
                    "PRIVATE_UNRELATED_NAME": {
                        "command": "node",
                        "env": {"DESCRIPTION": "parallax"},
                    },
                    "PRIVATE_OTHER_PYTHON": {
                        "command": "python",
                        "args": ["worker.py", "--label", "parallax"],
                    },
                },
                "projects": {
                    "PRIVATE_PROJECT_PATH": {
                        "mcpServers": {
                            "PRIVATE_ALIAS": {
                                "command": "python",
                                "args": ["-m", "parallax"],
                            }
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    show_config("Claude Code user", path, claude_projects=True)

    captured = capsys.readouterr()
    assert not captured.err
    assert captured.out.splitlines() == [
        "Claude Code user: Parallax entry found; Python module launch (arguments withheld); "
        "store override configured",
        "Claude Code projects: Parallax entry found; Python module launch (arguments withheld); "
        "no store override in entry",
    ]


@pytest.mark.parametrize(
    "table",
    ["mcp_servers.parallax", 'mcp_servers."parallax"', "\"mcp_servers\" . 'parallax'"],
)
def test_codex_parses_toml_and_withholds_values(
    table: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        f"[ {table} ]\n"
        'command = "PRIVATE_WRAPPER_COMMAND"\n'
        'args = ["--token", "SYNTHETIC_TOML_TOKEN"]\n'
        "env = { PARALLAX_HOME = 'PRIVATE_PATH' }\n",
        encoding="utf-8",
    )

    show_config("Codex", path)

    assert capsys.readouterr().out == (
        "Codex: Parallax entry found; launch withheld; store override configured\n"
    )


@pytest.mark.parametrize(
    ("content", "status"),
    [
        (None, "config missing"),
        ("# no servers\n", "no Parallax entry found"),
        ("[mcp_servers.PRIVATE_INVALID_TOML", "invalid config"),
        ("mcp_servers = 42", "invalid server table"),
    ],
)
def test_codex_distinguishes_config_status(
    content: str | None, status: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "config.toml"
    if content is not None:
        path.write_text(content, encoding="utf-8")

    show_config("Codex", path)

    captured = capsys.readouterr()
    assert captured.out == f"Codex: {status}\n"
    assert not captured.err


def test_codex_reports_unreadable_config_without_exception_details(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def denied(*args: object, **kwargs: object) -> None:
        raise PermissionError("PRIVATE_PATH")

    monkeypatch.setattr(Path, "open", denied)

    show_config("Codex", Path("config.toml"))

    captured = capsys.readouterr()
    assert captured.out == "Codex: config unreadable\n"
    assert not captured.err


@pytest.mark.parametrize(
    ("installed", "status"),
    [("parallaxio", "present"), ("parallax-ctx", "present"), (None, "missing")],
)
def test_inventory_recognises_current_and_legacy_packages(
    installed: str | None,
    status: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def distribution_version(name: str) -> str:
        if name == installed:
            return "PRIVATE_VERSION"
        raise PackageNotFoundError(name)

    monkeypatch.setattr(inventory_parallax_runtime, "version", distribution_version)

    inventory_parallax_runtime.show_package_status()

    captured = capsys.readouterr()
    assert captured.out == f"Parallax package in inventory interpreter: {status}\n"
    assert not captured.err
