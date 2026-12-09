# Runtime inventory for issue #32

> Public release: install `parallaxio` (command: `parallax`). See [getting started](../getting-started.md) and [release status](../release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

On 10 December 2026, a read-only inventory inspected the current Windows user
profile, project checkout and inventory Python interpreter. No recognised
Parallax MCP wiring or store location was found in the checks below. This was a
separate inventory from the deployment described in [PR #35] and [issue #32].
The Windows check left app configurations, runtimes and stores untouched.

Run `scripts/inventory-parallax-runtime.ps1` from the project directory with
Python 3.11 or newer on PATH. The script reports configuration status and
recognised launch categories. Its output omits config values, paths, argument
values, server names and project identifiers. It inspects files and path
metadata without launching configured commands or connecting to stores. An
unrecognised wrapper may require private inspection on the deployment host.

## Windows results

| Area | Observation |
| --- | --- |
| Codex | The parsed user config has no recognised Parallax server. The user hooks file has zero textual Parallax references. |
| Claude Code | No recognised server in the user config or its project entries. The checkout has no project MCP file. The user settings file has zero textual Parallax references. This check does not verify a separately installed capture bridge. |
| Claude Desktop | No recognised server in the packaged profile checked. The roaming config is missing. |
| Antigravity | No recognised server in the CLI config. The IDE config is empty and reported as invalid, so its wiring is unverified. |
| Store and package | `PARALLAX_HOME` is unset in the inventory environment. The default store and local app data locations are missing. Neither `parallaxio` nor the legacy `parallax-ctx` distribution is installed in the inventory interpreter. |

## Issue #32 deployment evidence

The [upgrade runbook] and [issue #32] record the following deployment evidence
from 7 December 2026. This Windows pass could not verify that deployment.

| Criterion | Recorded evidence and remaining verification |
| --- | --- |
| Inventory interpreters, stores and legacy hooks | Four app command entries were switched to the dedicated environment. The separate CLI bridge was exercised in 31 compatibility probes against its installed contract-5 runtime. Verify the effective interpreters and stores in the deployed profiles during live reconnect. |
| Back up configuration and store | The deployment record reports private backups for all four configurations and a consistent store snapshot, with rehearsal on a separate copy. Backup locations remain in the private deployment journal. |
| Document rollback and reject old writers | The runbook records the restore sequence and restrictions after acknowledged writes. The deployment record reports that the old runtime refused the v12 store. On rollback, restore the preserved configuration and pre-upgrade snapshot together with clients stopped, and reconcile any new acknowledged writes first. |
| Install and reconnect | The reported installed P6 commit is `fc5aaf5`; the single active store migrated in place from schema 9 to 12. Configured stdio reads passed for Codex, Claude Code and Antigravity. Actual Antigravity reconnect passed. The remaining live Codex and Claude checks require access to their deployed sessions. |
| Verify preserved IDs and cross-app save/read/continue | The deployment record reports that all pre-upgrade rows and the store identity were preserved. A new Antigravity conversation read both a preserved understanding and a fresh synthetic ID. A fresh cross-app save/read/continue flow across the remaining deployed clients is still unverified. |
| Record commit, schema, backups and app results | Record each remaining live result against the effective runtime commit and schema in issue #32. Keep private IDs, backup paths, secrets and raw config out of GitHub. |

To finish verification, reconnect Codex, Claude Code and Claude Desktop as
applicable in fresh conversations on the deployed profile. Read a preserved
understanding, save a synthetic understanding in a disposable workspace, and
verify that another deployed app can read and continue it. Record the app, the
commit and schema actually checked, and the result.

Team sync verification requires explicit authorization and a confirmed
compatible Tandem backend. The prior upgrade left team publication disabled.
The public release checks remain tracked in [issue #30]. Issue #32 remains
open for the outstanding live deployment verification.

[PR #35]: https://github.com/TAGISWILD/parallax/pull/35
[issue #32]: https://github.com/TAGISWILD/parallax/issues/32
[issue #30]: https://github.com/TAGISWILD/parallax/issues/30
[upgrade runbook]: ../../build%20docs/operations/runtime-upgrade.md
