# Local app runtime upgrade

> Public release: install `parallaxio` (command: `parallax`). See [getting started](../../docs/getting-started.md) and [release status](../../docs/release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

Updating the Git checkout does not update an app's cached MCP process, its Python
environment, or a separately copied CLI hook. Treat these as separate components.

## Upgrade procedure

1. Record the current package commit, interpreter, schema version and exact
   Parallax MCP entries in each app. Keep secrets out of logs and issue comments.
   Preserve unrelated app configuration and any separate CLI capture store.
2. Install the reviewed candidate in a dedicated environment. Run the final
   source/test checks there, with disposable stores and the correct dependencies.
   Identify acceptance tests that require a separate Docker backend; a skip is
   not a passing deployment test.
3. Rehearse against a consistent, read-only online SQLite backup. Copy private
   delivery/consent sidecars without widening permissions or following symlinks.
   Verify schema upgrade, integrity, foreign keys, store identity and fingerprints
   of every existing table's rows. Exclude only the expected schema-version change
   from comparisons. The rehearsal must never become a second active writable
   store with the same identity.
4. Prepare private configuration backups and individually atomic replacements.
   Parse the replacements and prove that only the intended Parallax command has
   changed. Recheck file hashes immediately before replacing files.
5. Stop only Parallax MCP children using the active store. Account for remaining
   SQLite connections and auto-respawning clients. Take a fresh database and
   sidecar backup after writers are stopped; a rehearsal is not this backup.
6. Prefer migrating the single active store **in place**. Keeping the same
   authoritative path avoids old apps writing to an obsolete copied store.
   Verify that the old runtime rejects the new schema and that existing records,
   consent and delivery settings are preserved.
7. Switch the prepared app entries. Each file replacement is atomic; the four
   apps do not participate in a shared configuration transaction. Journal each
   replacement and leave clients disconnected on an interrupted upgrade until
   the recorded state has been inspected.
8. Reconnect each actual app. A fresh conversation may be needed to refresh the
   tool inventory even when the server is healthy. Read an existing understanding,
   then perform a synthetic save/read in a disposable workspace and read that ID
   from another app. Distinguish configured stdio protocol tests from live app
   verification.

## Rollback and failure handling

- Preserve the pre-upgrade runtime and the private snapshot. A v9 client must not
  write to a v12 store. Verify refusal rather than assuming version fencing works.
- Before any new acknowledged writes, a failed upgrade can be repaired using the
  recorded configuration backups and complete pre-upgrade store snapshot while
  all clients remain stopped. Never mix a database file with WAL files from a
  different snapshot.
- After new acknowledged writes, restoring the old snapshot would lose those
  writes. Reconcile them or fix forward; do not automatically downgrade.
- A copied standalone capture bridge has its own deployment lifecycle. Review the
  replacement and test it with the actual installed hook interpreter/package, then
  back up and replace it separately. Updating the package alone does not refresh
  that file; a local replacement also does not merge its source PR.
- Do not interrupt unrelated agent work merely to get a green reconnect check.
  Record the exact pending app/restart step if the current app cannot reconnect.

## Local-only P6 boundary

The MCP understanding server exposes eight local understanding tools. Installing
P6 does not deploy the Tandem publication patches, create team credentials, or
prove staging recovery.

In the P6 implementation at `fc5aaf5`, `PARALLAX_SYNC=0` is **not** an enforcement
boundary for deliberate CLI sync commands: those commands require credentials but
do not check the sync sub-flag. Do not describe it as a security fence. During a
local-only upgrade, verify the absence of a team credential profile and team
outbox, avoid all sync login/publish/pull operations, and keep publication
enablement pending the quarantine defect in [issue #28](https://github.com/TAGISWILD/parallax/issues/28).

## Evidence from 7 December 2026

The dedicated `fc5aaf5` environment passed 1,403 tests; nine Docker-dependent tests
were skipped. Ruff check/format and source/test mypy passed. The in-place v9 to
v12 upgrade preserved all existing rows in 48 tables, store identity and private
sidecars. Integrity and foreign-key checks passed, the old runtime refused v12,
and all four app MCP command entries were switched with private backups.

Configured stdio checks for Codex, Claude Code and Antigravity read the preserved
understanding successfully. A synthetic save/read succeeded using the configured
new runtime. Actual app reconnect results and remaining gates are tracked in
[issue #32](https://github.com/TAGISWILD/parallax/issues/32); these protocol checks
alone do not claim that every currently open app session reconnected.

Actual Antigravity MCP calls subsequently verified both the preserved record and
the fresh synthetic understanding in a new conversation. The standalone capture
bridge was independently tested in 31 disposable probes against its separate
installed contract-5 runtime, then backed up and atomically replaced. Its package,
hook registrations and store were not changed; source PR #19 still needs fresh
review before merge.

Hosted CI, independent P6 release validation and the open publication quarantine
defect remain separate release gates. This runtime operation does not close them.
