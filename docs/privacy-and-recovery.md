# Privacy, backups and upgrades

Parallax is local-first. Sharing task content with a coding app still exposes that content to the app and potentially its configured model provider. Local storage does not make provider delivery local inference.

## Data and consent

The user-local store contains task history, agent-authored understanding, checkpoints, notes and approved captured log material. The repository context index is bounded structural context, not a guarantee of a complete semantic graph. Available Python/JavaScript/TypeScript structure and current-checkout checks assist the successor; they do not establish that an earlier claim remains true.

`parallax setup` previews its changes. Applying its normal sharing step grants the selected adapters permission to copy supported app-session log content for Parallax tasks and share saved understanding/log content. This can include available messages, tool calls and app-provided reasoning summaries. It cannot expose hidden model reasoning or reconstruct absent logs. Additional action/test evidence has its own approval boundary.

Use `--no-share` on setup to skip new consent. Existing grants remain. The private store's `understanding-consent.toml` controls understanding sharing and transcript capture. Removing that file revokes these grants; it does not delete existing copies or revoke independent delivery approvals. Keep configuration backups private because a backup can contain older grants.

To remove Parallax's captured transcript copies for this repository:

```sh
parallax understanding forget --all --yes
```

This leaves payload-free receipts and does not delete the source apps' logs. It does not revoke consent, erase explicit understanding revisions or remove backups. Withdraw a particular understanding revision separately:

```sh
parallax understanding withdraw UNDERSTANDING_ID
```

Previously delivered text, exports, backups and provider-side copies cannot be recalled. Exclusions and secret filtering reduce exposure; they are not a promise to detect every secret. Review the content you approve and avoid sensitive first-test projects.

## Store placement and backups

The default is a user-local store under `~/.config/prism/parallax` unless configuration overrides it. The compatibility path does not require PRISM. `PARALLAX_HOME` selects a different store root; use the same one in terminal and app configuration.

Keep the store on a private local filesystem, outside Git, shared drives and cloud sync. Do not run multiple machines against one SQLite store. On Windows, filesystem ACLs matter; POSIX permission modes do not provide the same protections there.

Before a runtime upgrade, from the intended enabled project/store:

```sh
parallax backup /absolute/private/path/ledger-before-upgrade.sqlite3
parallax doctor --share
```

Use a new backup filename; existing destinations are refused. This is an online core-ledger backup including committed WAL data, not a complete project or app backup. Back up approvals, configuration, sidecars and Git work separately as needed. Do not copy only `ledger.db` while writers are active. Never publish private backups as issue attachments.

## Upgrade deliberately

1. Record the current package version, store path and app configuration. Make a verified backup with the old working runtime before changing it.
2. Close affected app sessions and workers so older writers cannot race migrations.
3. Upgrade the package in the stable environment: `python -m pip install --upgrade parallaxio`.
4. Read the release notes. Opening a writable store may migrate it; version 0.0.1 uses contract v15. Older writers must not continue against a migrated store.
5. Preview `parallax setup` again if the interpreter path or app entries need updating. Review the plan before applying it.
6. Restart apps, run `parallax --version` and `parallax doctor --share`, then test one save/read/preview/accept round trip in each affected app.

A package install does not prove the apps switched runtimes. A package downgrade does not undo a database migration. Restore only with all clients stopped, into a new private store root, following [local recovery operations](../scripts/parallax_demo.md#local-operations-and-manual-recovery). Experimental store conversion is a separate narrowly supported operation, not an automatic repair tool.
