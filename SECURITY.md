# Security policy

Parallax keeps task history, agent-authored understanding and, with consent, copies of coding-app session logs in a private store on your machine. This page explains how to report a vulnerability, what Parallax protects, and what it does not.

## Supported versions

| Version | Supported |
| --- | --- |
| `parallaxio` 0.0.1 (contract v15) | Yes |
| Unreleased source builds and experimental stores | Best effort |

Security fixes are released as new `parallaxio` versions on PyPI. Upgrade with `python -m pip install --upgrade parallaxio`, after following the backup steps in [privacy and recovery](docs/privacy-and-recovery.md#upgrade-deliberately).

## Reporting a vulnerability

Please report vulnerabilities privately. **Do not open a public issue or pull request.**

1. On GitHub, open the repository's **Security** tab and choose **Report a vulnerability**.
2. Include:
   - the affected version (`parallax --version`) and operating system;
   - the coding app and its version, if one is involved;
   - the steps to reproduce, with what you expected and what happened;
   - the impact, for example which data could be read or changed, and by whom.

Never attach a real Parallax store, backup, consent file, transcript or credential. Reproduce the issue with a throwaway repository and a new store (set `PARALLAX_HOME` to an empty private directory), and share only that.

We will acknowledge your report, keep you updated while we work on a fix, and credit you when the fix is released, unless you prefer not to be named. Please give us reasonable time to release a fix before you disclose the issue publicly.

## Security model

Parallax runs locally, as the user who started it. It is designed to protect task content from other people and from the project repository. It cannot protect it from other software running under the same account.

### What Parallax does

- **Local store, outside the repository.** The SQLite ledger lives in a user-local directory (default `~/.config/prism/parallax`, or `PARALLAX_HOME`), never inside the Git checkout. Parallax creates its consent, approval and delivery-log files owner-only (mode `0600`) on POSIX systems.
- **No hosted model calls.** Core handoff calls no model and needs no API key. Optional distillation is restricted to a local model on a literal loopback address; see the [local distillation boundary](docs/local-distillation-boundary.md).
- **Consent before sharing.** Sharing understanding and capturing app logs need consent. Recorded actions and test results need their own approval, scoped to an adapter, provider and app version. Without approval, a preview carries no content and acceptance returns `not_approved`.
- **Explicit, atomic takeover.** Ownership moves only when a successor accepts with the selection token from a fresh preview. A garbage, foreign or stale token is refused (`changed_since_preview`). Each takeover raises the holder generation, and a late save from a previous holder is rejected (`stale_not_holder`).
- **Secret-path withholding.** Fields of a saved understanding that name secret files (for example `.env`, `id_rsa` or `secrets/…`) are withheld when saved. A canary test checks that such content never appears in the preview, accept, read, brief, search or stored history.
- **Bounded, re-checked retrieval.** Evidence briefs only include records inside the proven handoff boundary. Approvals, exclusions and withdrawal are checked before ranking and again before delivery. Access is tied to the worktree, and over MCP to the app session, that accepted the handoff.
- **Loopback-only control API.** The optional control API binds to `127.0.0.1`, requires a bearer token of at least 32 characters, and refuses any request with an `Origin` header. See [local control API](docs/local-control-api.md).
- **Reviewable setup.** `parallax setup` prints its plan before it changes anything, backs up each file it modifies, and can skip new consent with `--no-share`.
- **Credentials in the OS keyring.** Optional team-sync credentials are stored in the operating system's keyring, not in plain files.

### What Parallax does not protect against

- **Other software under your account.** Any process running as you can read or modify the store. Parallax does not encrypt the database at rest.
- **Every possible secret.** Exclusions and secret-path filtering reduce exposure, but they cannot detect every secret. Review what you approve, and avoid sensitive projects for a first trial.
- **Your coding app's provider.** Content you deliver to a coding app is visible to that app and to its configured model provider. Delivered text, exports, backups and provider-side copies cannot be recalled.
- **Forensic erasure.** Withdrawal and deletion remove rows logically. They do not scrub SQLite pages, full-text-search segments or the WAL file.
- **Windows file permissions.** POSIX permission modes don't apply on Windows; access there depends on the directory's ACLs. Keep the store in your own profile.
- **Shared or synced storage.** Do not place the store or its backups in Git, on a network share or in a cloud-synced folder, and do not point two machines at one store.

## Handling your data safely

- Run `parallax doctor --share` for diagnostics. Its output contains counts and integrity results, not task text or paths.
- Make backups with `parallax backup PATH` into a private location, and treat them as sensitive as the store itself.
- To revoke sharing and capture consent, delete `understanding-consent.toml` from the store. To remove captured transcript copies for a repository, run `parallax understanding forget --all --yes`. See [privacy and recovery](docs/privacy-and-recovery.md) for what each step does and does not remove.
