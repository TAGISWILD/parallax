# Runtime upgrade record (issue #32): stopped at inventory

Date of inventory: 10 December 2026. Outcome: **no upgrade was performed.** The
inventory found nothing to upgrade on this machine, which contradicts the premise of
issue #32 and the "completed" comments on it. Per the safety protocol, nothing was
backed up, rehearsed, installed or repointed, and no app configuration or store was
modified. This document records only what was observed.

Runbook: [`build docs/operations/runtime-upgrade.md`](../../build%20docs/operations/runtime-upgrade.md)
(merged in PR #35). The inventory is repeatable with
`scripts/inventory-parallax-runtime.ps1` (read-only; prints entry names, commands and
args only, never env blocks or other entries).

## Observations (read-only)

| Area | Path | Observation |
| --- | --- | --- |
| Codex | `~\.codex\config.toml` (9705 bytes) | No `[mcp_servers.parallax]` table. MCP tables present: `node_repl`, `blackbox`, `stitch`, `tandem` (names only; contents not read). Project trust entries for `D:\Projects\parallax` exist; these are not MCP wiring. |
| Codex hooks | `~\.codex\hooks.json` | 0 references to parallax (only an unrelated `impeccable` hook). |
| Claude Code | `~\.claude.json` | User and per-project `mcpServers`: none. Only project-path entries mention parallax. |
| Claude Code hooks | `~\.claude\settings.json` | 0 references to parallax. |
| Claude Desktop | `%LOCALAPPDATA%\Claude-Data\claude_pzs8sxrjxfjjc\claude_desktop_config.json` | `mcpServers` empty. |
| Antigravity CLI/IDE | `~\.gemini\config\mcp_config.json` (23 bytes), `~\.gemini\antigravity-ide\mcp_config.json` (0 bytes) | `mcpServers` is `{}` / empty file. `~\.gemini\antigravity-backup\mcp_config.json` is also 0 bytes. |
| Store | `PARALLAX_HOME` unset; default root `~\.config\prism\parallax` | Does not exist. `%LOCALAPPDATA%\Parallax` does not exist (no `runtime\` or `upgrade-backups\`). No store file found under the profile. |
| Packages | system Python 3.14 | No `parallax` distribution installed (the only egg-info is the development checkout `D:\Projects\parallax`, editable metadata for `parallax-ctx` 0.1.0, unrelated to any app). |
| Processes | - | No running parallax MCP process. Other python processes belong to Blender MCP, uv caches and other sessions. |

Consequences: there is no pre-existing runtime at `43f0010`, no schema-9 store, no
store ID or understanding IDs to preserve, and no app entry to repoint. A store
backup, a rehearsal on a restored copy and a rollback test have no subject, so none
were run. Claims in the issue comments (migrated in place schema 9 to 12, four
configs repointed, Antigravity MCP reads verified) could not be reproduced on this
machine, and the state they describe is not present. Possible explanations, not
established: the work was done under another user profile or machine, or the
configuration was later reverted or removed. The owner should say which.

## Acceptance criteria

| Criterion | Status | Reason |
| --- | --- | --- |
| Inventory interpreter/package/store for Codex, Claude, Antigravity and legacy hooks | Met (result: none wired) | See table above. |
| Config backups and consistent store backup | Not met | Nothing to back up; no store exists. |
| Rollback documented; old client must not write to an upgraded v12 store | Partly | Covered by the merged runbook; not exercised here. |
| Install validated release into stable runtime, reconnect each app | Not met | Stopped before installing. |
| Verify preserved IDs and cross-app save/read/continue | Not met | No store or app wiring. |
| Record commit, schema, backups, per-app results | Partly | Only the negative inventory is recorded. |

Per-app live results for Codex, Claude Code, Claude Desktop and Antigravity:
**not verified**.

## What is needed to proceed

1. The owner confirms where the real store and runtime live (other profile, drive
   or machine), or that a fresh install is intended. A fresh install is a different
   operation from an upgrade: there is no data to preserve, but it would still
   create a store and edit app configs and needs explicit approval.
2. If a store is located: follow the runbook (backup with `parallax backup`, verify
   by restoring to a scratch folder and running `parallax doctor`, rehearse on the
   copy, then switch). An older client must never write to the upgraded store;
   verify refusal rather than assuming it.
3. After any real change, start a NEW conversation in each app to refresh tools.

## Rollback for the live system

No live change was made, so there is nothing to roll back. Current state equals the
state before this work.
