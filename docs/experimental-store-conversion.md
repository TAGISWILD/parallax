# Explicit recovery of experimental r0 stores

> Public release: install `parallaxio` (command: `parallax`). See [getting started](getting-started.md) and [release status](release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

This is a copy-only recovery command for the one known pre-merge understanding
lineage. It is **not a normal migration**, an app installer, or a cutover command.
Do not point any client at the copy while another client can still write the source.
The original database, original app logs, approvals, receipts and backups are not
modified. Raw tool arguments/output are removed **only from the new copy**.

## Why the version number is insufficient

Experimental v6 added understanding, and experimental v7 added transcripts. Main
uses v6 for working notes, v7 for understanding, v8 for transcripts, and v9 for
transcript integrity. Normal opening refuses the experimental lineage; changing
`contract_version` alone would silently skip tables and checks.

Conversion requires exactly the schema generated from main's first five migrations
plus the frozen historical SQL resources `legacy_understanding_v6.sql` and, for
v7, `legacy_transcripts_v7.sql` (fe6a06b-era DDL). Every SQL-bearing table, index and
trigger is compared by token stream, ignoring whitespace/comments only. Extra,
missing or changed objects are refused. The legacy resources are package data,
not entries in the normal migration sequence. Tests independently use the existing
historical fixture files, not the converter's reference builder.

## Copy and validation

1. Stop the apps' Parallax MCP servers and all hook, CLI and control-server writers.
   Keep them stopped until the separate cutover is verified. A read-only snapshot
   is consistent, but cannot fence a writer after the last change check.
2. Choose a **new** destination outside the source in an existing private local
   parent. Symlink/reparse store roots, linked database files, nonprivate POSIX
   paths and recognized cloud/network locations are refused. Windows relies on
   profile ACLs, not POSIX modes. Run:

   ```sh
   parallax convert-experimental-store --source /private/old-store \
       --destination /private/new-store --yes
   ```

3. The source is opened with SQLite `mode=ro`; the online backup API includes a
   committed WAL snapshot. The backup has a 30-second deadline. Conversion builds
   inside a private sibling staging directory, never at the destination path.
4. Current working-notes DDL is added. Understanding revisions are rebuilt with
   explicit named columns and revalidated under current CHECKs, preserving chains,
   withdrawal state, checkpoints and timestamps. Current ownership/immutability
   triggers are installed after loading history, because a historical author need
   not be today's holder. Foreign keys are checked explicitly before commit.
5. Legacy transcript-source columns are copied by name, `start_line` is 0, and
   all integrity anchors are NULL. These sources **cannot be delivered or resumed
   automatically**. Start a new session to establish a trustworthy log boundary.
   Other transcript text remains private recovery data; source consent and anchor
   checks still gate delivery.
6. Before sanitisation, hashes of each original table's original columns prove
   row-for-row preservation. Only `contract_version` changes in schema metadata;
   the existing `store_id` and every other metadata key remain unchanged. Then raw
   tool-call text becomes the fixed activity marker; raw tool results become the
   withheld marker with `withheld=1`; unsafe tool names are replaced. Row keys,
   timestamps and counts are retained. `secure_delete` and `VACUUM` apply to the
   **copy**, without a forensic-erasure guarantee for filesystem snapshots/journals.
7. Current-schema equality, foreign keys, identity and SQLite integrity are checked.
   Source `data_version` and auxiliary bytes are checked again before publication.
   `delivery.toml`, consent TOML and `delivery/receipts.jsonl` are copied unchanged,
   private and bounded; no approval is added. Missing/malformed consent stays
   fail-closed under current loaders. Old `backups/` remain only at the source.
   Unknown auxiliary files require manual review.
8. Files are flushed and publication uses atomic **no-replace** rename, including
   refusal of an existing empty destination (macOS `renamex_np`, Linux libc
   `renameat2`, Windows `rename`). Unsupported platforms refuse. This is atomic
   visibility, not a claim of power-loss durability on every filesystem.
   Handled failures remove only the fresh staging directory created by that
   invocation, including a failure before sanitisation. The source and destination
   are never removed. A kill/power loss or cleanup failure can leave staging with
   `.conversion-incomplete`; normal opening refuses that marker. Such remnants can
   hold original private payloads: never share them. Keep writers stopped, verify
   the failed attempt's exact sibling directory and marker, then remove only that
   generated staging directory. Never delete the original store to clean a retry.
9. `conversion.json` reports version, identity, original table counts, sanitised
   tool-row count and `clients_switched=false`, without transcript content. Inspect
   the destination with the current runtime before scheduling cutover. Successful
   conversion does not authorize running two copies with one identity.

## Runtime cutover runbook (separate operation, after PR review)

The currently installed r0 MCP entry uses the Parallax runtime's Python and
`-I -m parallax.understanding.mcp_server`, with `PARALLAX_HOME` selecting the store.
Inventory the actual entries before changing anything; do not assume only one app
configuration exists. On this Mac the inventory includes Codex `~/.codex/config.toml`,
Claude Code `~/.claude.json`, Gemini `~/.gemini/config/mcp_config.json`, and
Antigravity `~/.gemini/antigravity-ide/mcp_config.json`. Check Claude Desktop config,
per-repository settings, shells, hooks, launch services and the local control
server for additional writers. Do not print credentials or private config bodies.

1. Freeze the reviewed runtime commit, Python path, source and destination paths.
   Back up every existing configuration **byte-for-byte** into a unique owner-only
   local directory; files must be 0600. Record original paths and SHA-256 digests,
   including explicit absence for missing configs. Backups may contain credentials;
   never commit/upload them. Label them **rollback-only: old store identity**.
   Recheck live hashes immediately before edits to avoid overwriting later changes.
2. Disable/stop all Parallax servers and hook writers without restarting or closing
   an unrelated app/chat. Verify child processes have stopped, not merely that the
   UI says disconnected. If any writer cannot be proven stopped, do not cut over.
   Freeze writes through the entire conversion and configuration switch.
3. Run the fixture-qualified converter into a fresh destination. Compare source
   version/identity/counts with the report and destination, and verify the source
   still matches the snapshot immediately before switching. Do not convert in place,
   relabel the source, or fall back to a new empty store.
4. Point every inventoried `PARALLAX_HOME`/explicit store argument to the new path,
   keeping flags, runtime executable, consent and other servers unchanged. Stage
   complete validated JSON/TOML files as private siblings and replace each atomically.
   Multiple files do **not** have a cross-file atomic commit: keep every writer
   stopped and journal each completed replacement locally. On a partial failure,
   restore only files whose current hash matches the just-written version, validate
   all restored configs and remain stopped. Never silently overwrite concurrent edits.
5. After all replacements verify, write a private `MOVED_TO` note beside the old
   database (not in `schema_meta`) identifying the new path and cutover time. Keep
   old configs and the source archive labelled rollback-only. The note is a human
   warning, **not a technical fence against old binaries**. Do not expose an old
   config backup as a usable alternate profile. Rollback after new writes requires
   an explicit reconciliation plan, not switching paths back.
6. Reconnect one app server at a time. Confirm its executable, environment and
   actual store path, perform MCP initialize/tools-list, read an existing saved ID,
   and check that capture without fresh source anchors stays unavailable. Use a
   disposable new task for write/read tests across the actual apps; preserve real
   task ownership. Verify exact consent boundaries and that every app sees the same
   new store. If any client still points to the source, stop it before proceeding.
7. Resume hooks/control writers only after all app checks pass. Record completed
   steps, config hashes and remaining unqualified apps. Keep the source and backups;
   do not delete old logs or claim universal app qualification from a protocol test.

This PR deliberately performs **none** of these runtime/configuration changes.
Review and a controlled writer-stop window are prerequisites for the real cutover.
