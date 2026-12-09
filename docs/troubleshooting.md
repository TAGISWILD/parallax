# Troubleshooting

Start with `parallax --version`, `parallax --help` and, in an enabled project, `parallax doctor --share`. Share-safe diagnostics omit task text; still inspect output before publishing it.

| Symptom | What to check |
| --- | --- |
| Python 3.9 is rejected | Install Python 3.10+ and create a new environment with that interpreter. The guide uses 3.12. Upgrading pip does not upgrade Python. |
| `parallax` is not found | Activate the environment or invoke its absolute `bin/parallax` / `Scripts\parallax.exe` path. |
| PowerShell refuses activation | Run the environment's executables directly; see [getting started](getting-started.md). |
| Parallax is disabled | Set `PARALLAX=1` in the current shell, or merge `parallax = true` under `[tool.prism]` in project `pyproject.toml`. An explicit false environment value takes precedence. |
| No apps detected | Pass an installed target explicitly with `--apps`. Detection is a convenience, not proof that an app is connected. |
| Setup reports a conflicting entry | Review the existing MCP entry first. `--replace-existing` is an explicit replacement option; do not use it blindly. Keep the printed backup directory. |
| App has no Parallax tools | Restart/reload it, inspect its MCP server errors and check that the configured absolute interpreter still exists and has `parallaxio` installed. Claude's Code tab and ordinary Claude chat use different integration surfaces. |
| App sees a different task | Pass the absolute workspace, select the real task ID, and confirm terminal/app `PARALLAX_HOME` values identify the same store. |
| Read/preview returns not approved | Review the requested sharing scope and destination. Setup sharing and evidence approval are separate. Approve only intended content; do not work around the check by changing identity/version. |
| Preview becomes stale | Read status and preview again. Use the new token. Do not reuse a token after another checkpoint, request or holder change. |
| Save is rejected as stale | Re-read status/understanding and reconcile against the current revision, generation and request sequence before saving. |
| No transcript or an unknown test outcome | Supported app logs or events may be missing, unqualified, excluded or not yet persisted. Save explicit understanding and report the gap. Do not mark it as captured or verified. |
| `unqualified_adapter` | The exact host version has not met the recorded qualification requirements. A working MCP call is not full capture qualification. Do not forge a pinned version. |
| A moved/deleted environment breaks MCP | Reinstall into a stable location and preview setup to update app entries; preserve store/config backups. |
| Store is newer than the writer | Stop the old runtime and follow the deliberate upgrade procedure. Do not edit the version marker or downgrade the schema by hand. |
| Store is damaged or unavailable | Stop writing, preserve the store and sidecars, and use [backup/recovery](privacy-and-recovery.md). Do not delete the store to make the error disappear. |

For a useful issue report, include the package version, Python version, OS, app name/version, a share-safe diagnostic and a minimal reproduction from a disposable project. Remove credentials, raw transcripts, private paths and task content. A screenshot of a configured server alone cannot establish that a save or takeover succeeded.
