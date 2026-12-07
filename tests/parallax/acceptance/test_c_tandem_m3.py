"""Run Tandem's Stage C suites from the Parallax milestone registry."""

from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

import pytest

from parallax.sync.transport import TandemTransport


def tandem_test(path: str, cases: int, settings: dict[str, str]) -> str:
    required = ("TANDEM_M3_SOURCE", *settings.values())
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        pytest.skip("requires disposable M3 fixtures: " + ", ".join(missing))
    checkout = Path(os.environ["TANDEM_M3_SOURCE"]).resolve()
    result = subprocess.run(
        ["node", "--test", "--test-reporter=tap", path],
        cwd=checkout,
        env={
            **os.environ,
            **{destination: os.environ[source] for destination, source in settings.items()},
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=200,
        check=False,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert re.search(rf"^# pass {cases}$", output, re.M), output
    assert re.search(r"^# skipped 0$", output, re.M), output
    return result.stdout


def test_http_operation_receipts_and_replay() -> None:
    tandem_test(
        "apps/web/test/parallax-operations-e2e.ts",
        1,
        {
            "PARALLAX_TEST_DATABASE_URL": "TANDEM_M3_OPS_OWNER_DATABASE_URL",
            "PARALLAX_TEST_WEB_ORIGIN": "TANDEM_M3_OPS_WEB_ORIGIN",
        },
    )


def test_commit_order_and_dependencies() -> None:
    tandem_test(
        "apps/web/test/parallax-feed.test.ts",
        4,
        {
            "PARALLAX_TEST_DATABASE_URL": "TANDEM_M3_OPS_OWNER_DATABASE_URL",
            "PARALLAX_TEST_WEB_DATABASE_URL": "TANDEM_M3_OPS_WEB_DATABASE_URL",
        },
    )


def test_projection_access_after_field_revocation() -> None:
    tandem_test(
        "apps/mcp/test/parallax-e2e.ts",
        1,
        {
            "PARALLAX_TEST_DATABASE_URL": "TANDEM_M3_PROJECTIONS_OWNER_DATABASE_URL",
            "PARALLAX_TEST_WEB_ORIGIN": "TANDEM_M3_PROJECTIONS_WEB_ORIGIN",
            "PARALLAX_TEST_MCP_URL": "TANDEM_M3_PROJECTIONS_MCP_URL",
        },
    )


def test_deletion_retention_and_recovery() -> None:
    output = tandem_test(
        "apps/web/test/parallax-recovery-e2e.ts",
        1,
        {"TANDEM_S07_TEST_DATABASE_URL": "TANDEM_M3_RECOVERY_OWNER_DATABASE_URL"},
    )
    print(output, end="")


def test_claim_visibility() -> None:
    output = tandem_test(
        "services/events-gw/src/__tests__/parallax-e2e.ts",
        1,
        {
            "TANDEM_S06_TEST_DATABASE_URL": "TANDEM_M3_CLAIMS_OWNER_DATABASE_URL",
            "TANDEM_S06_TEST_WEB_ORIGIN": "TANDEM_M3_CLAIMS_WEB_ORIGIN",
            "TANDEM_S06_TEST_WAKE_URLS": "TANDEM_M3_CLAIMS_WAKE_URLS",
        },
    )
    print(output, end="")


def test_scheduled_active_store_purge() -> None:
    settings = (
        "TANDEM_M3_SOURCE",
        "TANDEM_M3_PSQL",
        "TANDEM_M3_PURGE_OWNER_DATABASE_URL",
        "TANDEM_M3_PURGE_WEB_ORIGIN",
    )
    if any(not os.environ.get(name) for name in settings):
        pytest.skip("requires the disposable M3 orchestrator and purge database")

    def sql(statement: str) -> str:
        result = subprocess.run(
            [
                os.environ["TANDEM_M3_PSQL"],
                "-d",
                os.environ["TANDEM_M3_PURGE_OWNER_DATABASE_URL"],
                "-XAtq",
                "-v",
                "ON_ERROR_STOP=1",
            ],
            input=statement,
            capture_output=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    workspace = "02000000-0000-4000-8000-000000000001"
    repo = "02000000-0000-4000-8000-000000000021"
    source = "02000000-0000-4000-8000-000000000031"
    fixture = Path(os.environ["TANDEM_M3_SOURCE"]) / "db/tests/parallax_projection_fixtures.sql"
    sql(
        "BEGIN;\n"
        + fixture.read_text(encoding="utf-8")
        + f"\nUPDATE parallax.feed SET recorded_at=now()-interval '29 days' WHERE workspace_id='{workspace}';"
        + "\nCOMMIT;"
    )
    reader = TandemTransport(os.environ["TANDEM_M3_PURGE_WEB_ORIGIN"], "s02-projection-alice")
    publisher = TandemTransport(
        os.environ["TANDEM_M3_PURGE_WEB_ORIGIN"], "s02-projection-publisher-only"
    )
    assert reader.snapshot().projections
    ticket = publisher.ticket(repo)
    started = time.monotonic()
    receipt = publisher.apply(
        {
            "operation_id": ticket.operation_id,
            "scope": repo,
            "object_type": "source",
            "object_id": source,
            "action": "delete_source",
            "expected_version": 0,
            "protocol_version": 1,
            "depends_on": [],
            "payload": {},
        }
    )
    assert receipt.result == "applied"
    assert not reader.snapshot().projections
    active_payloads = (
        f"SELECT count(*) FROM parallax.publication_revision WHERE workspace_id='{workspace}' "
        "AND projection IS NOT NULL;"
    )
    # Wait for the deployed one-minute maintenance loop. Never invoke purge from the test.
    while sql(active_payloads) != "0":
        assert time.monotonic() - started < 120, "the scheduled worker did not purge the fixture"
        time.sleep(0.5)
    elapsed = time.monotonic() - started
    assert elapsed < 24 * 60 * 60
    assert (
        sql(f"""
        SELECT
          EXISTS (SELECT 1 FROM parallax.feed WHERE workspace_id='{workspace}' AND seq=1),
          EXISTS (SELECT 1 FROM parallax.operation_receipt WHERE workspace_id='{workspace}'
            AND expires_at > now() AND expires_at - recorded_at <= interval '7 days'
            AND expires_at - recorded_at > interval '6 days 23 hours'),
          EXISTS (SELECT 1 FROM parallax.deletion_generation WHERE workspace_id='{workspace}'),
          EXISTS (SELECT 1 FROM parallax.revocation_marker WHERE workspace_id='{workspace}'),
          EXISTS (SELECT 1 FROM parallax.retired_identity WHERE workspace_id='{workspace}' AND object_id='{source}');
    """)
        == "t|t|t|t|t"
    )
    print(
        f"M3 scheduled purge: {elapsed:.3f} seconds from submission to observing zero active payloads"
    )
