# P6 · Team publication and sync

> Public release: install `parallaxio` (command: `parallax`). See [getting started](../../docs/getting-started.md) and [release status](../../docs/release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

| | |
|---|---|
| **Owner** | Atharva |
| **Wave** | 2 (weeks 4 to 7); starts after M1 |
| **v5 stage** | C |
| **Branch prefix** | `p6/` in `prism`; `parallax/p6-*` in `tandem-core` |
| **Status** | **Merged to `main`** (#26, #27, #35 to #37, #40). D9–D12 approved; S01 through S09 implemented; S10 passed locally. Not deployed: installed apps run `43f0010` (issue #32). Hosted Stage C and the staging restore drill are pending. The M3 gate remains open. |

## Goal

Let a developer deliberately publish a card revision to their team through Tandem, and let teammates discover it **manually**, with field-level access control, commit-safe sync, honest deletion and tested recovery. Automatic team reuse is not part of this phase (Stage D).

## Source of truth in v5

§1 (Tandem owns binding, projections, access, revocation, sync), §3 (publication/conflict, advisory claim, sync operation, sync state), §5 (publication previews), §8 (all), §10 Stage C row, §11 `C ·` and `B2/C ·` fixtures, §12 "Before Stage C" decisions.

## Before any code: decisions D9 to D12

Fill in `decisions.md` D9 (publication and review roles), D10 (deletion scope and numeric retention and purge targets), D11 (feed protocol; pilot: workspace feed lock), D12 (tested recovery point). v5 makes these preconditions for Stage C.

## Read before coding

- [`01-contracts.md` §4.3](../01-contracts.md#43-sync-parallaxcontractssyncpy-extended-by-p6) (sync records)
- `tandem-core`: `README.md`, `docs/PLAN.md`, `docs/TANDEM_TECHNICAL_SPECIFICATION.md`, `apps/mcp/src/tools.ts`, and the existing `workspace`, `principal`, `entity_lease`, `event`/outbox tables and RLS policies
- [PostgreSQL 16 row security](https://www.postgresql.org/docs/16/ddl-rowsecurity.html), the version pinned by Tandem Compose. Verify the hosted major version before running deployment checks.
- `parallax/cards/publish.py` (P4 S10 preview)

## Owned paths

- Parallax: `parallax/sync/`, SQLite migrations `010_sync.sql` through `012_sync_intents.sql`, `tests/parallax/unit/sync/`, `tests/parallax/acceptance/test_c_*.py`, `docker-compose.parallax.yml` for CI.
- `tandem-core`: HTTP handlers in `apps/web/app/api/parallax/v1/`, publication logic in `apps/web/lib/parallax/`, and tests in `apps/web/test/`. Use `db/migrations/` and `db/tests/` for schema and role tests, `apps/mcp/` for projection adapters, and `services/events-gw/` plus `infra/nginx/templates/tandem.conf.template` for wake-ups. Pin the sync contract in `contracts/parallax/` (02-git-workflow §9).

## Provides / consumes

- **Provides:** publication HTTP API (below), current viewer-specific projections, durable pull protocol, wake-up channel, deletion pipeline; client commands `parallax sync login|status|publish|withdraw|pull|rebuild`.
- **Consumes:** P4 card revisions and preview; P5 deletion-generation checks (jobs must not outlive deletion); Tandem auth and principals.

### API sketch

HTTP routes are relative to `/api/parallax/v1` and served by `apps/web`. Nginx routes the exact `/api/parallax/v1/wake` upgrade path to `services/events-gw`.

```
POST /ops/ticket               { scope } → { operation_id, expires_at, protocol_version }
POST /ops/reconcile            publisher's source generation, publication version, revision status, and ticket ownership
POST /ops                      wire operation fields + payload → Receipt
GET  /feed?cursor=…&limit=…    → { entries, cursor, access_generation, has_more }
GET  /snapshot                 → { projections[], watermark, access_generation }
GET  /publications/{id}        → current viewer projection (fresh authorisation)
GET  /publications             → { projections[], total, access_generation }
GET  /search?q=…               → grants applied before matching, snippets, ranking, counts
GET  /export                   → downloadable JSON page of current viewer projections
GET  /claims?repo_id=…         → active advisory claims and server time
PUT  /claims                   → create or renew a session/task advisory claim
WS   /wake                     → opaque wake-ups only (no content)
```

The authenticated Tandem principal supplies `SyncOperation.actor`. The server authorises the requested scope against that principal's workspace access and computes the canonical request digest used to bind retries. Receipts contain operation metadata only. See [sync records](../01-contracts.md#43-sync-parallaxcontractssyncpy-extended-by-p6) and [design v5 §8](../design/parallax-design-v5.md#8-team-authorization-sync-and-recovery).

Manual discovery uses search and publication reads. Search applies current field grants before matching, snippets, ranking, and counts. Feed and snapshot requests authorise projections at read time and return the current access generation. Wake-ups prompt an authorised pull.

---

## Slices

### S00 · Inspect tandem-core and fix the plan  [x]

- Read the files above. Write findings into this doc: where auth, principals, RLS, events and outbox live; whether to extend existing services or add `apps/parallax-publication`; how tenants map to workspaces; which runtime database roles exist and their privileges.
- Confirm that the prerequisite MCP tools from earlier designs (`tandem_release_entity` and friends) are not needed for manual discovery; list anything that is.
- Update the API sketch and slices below if the inspection changes them. Merge as a docs-only PR.

The inspection and plan changes were recorded in `bd054e2` on `p6` and merged into `main` in [docs-only PR #26](https://github.com/TAGISWILD/parallax/pull/26).

#### Tandem findings and integration decisions

Source inspected on 2026-12-06 from the supplied `tandem-core-main` tree, through migration `20261103140000_auction_events.sql`. The tree has no Git metadata. The role findings describe source and deployment configuration. Live hosted configuration remains to be verified against the role tests in S01 and S09.

| Area | Finding and P6 consequence |
|---|---|
| Authentication | `apps/web/lib/session.ts` handles browser cookies. `apps/cli/src/auth-loopback.ts` and `apps/web/app/api/auth/cli/` implement passkey-backed CLI login with a PKCE exchange. `apps/mcp/src/server.ts` authenticates bearer requests via `apps/mcp/src/auth.ts`. Both services use `tandem_authenticate` from `20261103100200_auth.sql`. It checks revocation, expiry and current workspace membership, and intersects token scopes with the current role's scope cap. P6 reuses the CLI exchange and the database verifier. Publication permissions and eligible token kinds follow D9. |
| Tenant boundaries | `20261103100000_tenancy.sql` defines one tenant per `workspace.id`. `principal` is global and `membership(workspace_id, principal_id)` relates it to workspaces. Repos have a workspace and a workspace-unique name. `apps/web/lib/db.ts` sets `tandem.workspace_id` and `tandem.principal_id` for the transaction. P6 takes both values from authenticated identity. `20261103100300_entity_lease.sql` scopes lease reads by workspace, and its functions verify the repo and holder against that workspace. Its separate foreign keys do not establish those relationships on their own. P6 uses composite workspace-qualified keys for tenant-owned relationships. |
| Event store and outbox | `20261103100100_event_store.sql` writes a partitioned, append-only `event` log, with a locked `event_stream` head per workspace and stream. The event log doubles as the outbox. `services/events-gw/src/outbox-consumer.ts` polls `tandem_events_since` using `(tx, seq)` below snapshot `xmin` and persists it in `event_cursor`. Its legacy fallback uses `seq` alone. `services/events-gw/src/gateway.ts` sends event envelopes and scopes principal subscriptions by workspace. P6 uses the separate workspace-locked feed proposed in D11 and adds an opaque wake-up path with fresh delivery authorisation. |
| HTTP and MCP placement | Extend `apps/web` for HTTP. Its existing ingress, CLI login and transaction wrapper cover the publication request path. Keep socket delivery in `services/events-gw`. For MCP projection reads, use a thin adapter in `apps/mcp` that forwards authenticated caller credentials to the same HTTP read policy. This keeps field filtering in one place and avoids giving MCP a direct read grant on publication tables. |

The local role definitions are in `db/dev-init/10-roles.sh` and `docker-compose.yml`. `db/README.md` and the Fly staging manifests describe the Neon setup. The configured login roles below have no `SUPERUSER` or `BYPASSRLS` grant. PostgreSQL separates role attributes, table ownership, and RLS policies. [PostgreSQL 16 row security](https://www.postgresql.org/docs/16/ddl-rowsecurity.html)

| Login | Group | Existing access and P6 use |
|---|---|---|
| `tandem_web`, `tandem_mcp`, `tandem_git` | `tandem_app` | Workspace-scoped RLS and granted routine calls. Grant publication database access narrowly to the web request role. MCP uses the projection adapter. Git needs no publication access. |
| `tandem_orch` | `tandem_worker` | Merge jobs via definer routines and role-specific cross-workspace policies for upstream sync (`20261103120000_merge_queue.sql`, `20261103130000_upstream_sync.sql`). Use narrowly scoped publication worker routines and verify tenant and deletion generation before writes. |
| `tandem_events` | `tandem_relay` | Cross-workspace event reads and cursor updates by policy and grant. Migration ownership stays with the migration account. The relay receives opaque publication signals and needs no publication content access. |
| Migration account (`tandem` in Compose) | Separate owner | `scripts/dbmate.sh` applies migrations. Table owners typically bypass RLS. S01 must establish and test an audited publication maintenance path separate from runtime access. |

**Manual discovery prerequisites.** The current MCP registry has `tandem_ping`, `tandem_get_design_tokens`, `tandem_get_component`, and `tandem_claim_entity`. `tandem_release_entity` and `tandem_renew_lease` exist as database routines. Manual discovery requires a valid Tandem CLI session for the selected workspace and publication read permission. It requires no existing MCP tool, including `tandem_ping` or any lease tool.

### S01 · Server schema and roles  [x]

- Tables: `publication`, `publication_revision` (approved field projection per audience), `audience_grant`, `moderation`, `conflict_set` / `conflict_member`, `deletion_generation`, `operation_receipt`, `feed`, `advisory_claim`.
- Use tenant-scoped foreign keys, including `(workspace_id, repo_id)` for repository references. Validate active actor membership in the server request transaction and preserve historical actor IDs when membership is removed.
- Runtime roles (request, MCP, worker) do not own protected tables and have no superuser or `BYPASSRLS`. Privileged maintenance roles are separate and audited (v5 §8).
- **Tests:** extend `db/tests/` and `scripts/test-db.sh` to exercise the real request, MCP, and worker login grants and policies. Check effective role memberships, protected-table ownership, and tenant isolation across two workspaces.

The [S01 Tandem patch](../patches/P6-S01-tandem-publication.patch) contains the migration, database tests, and CLI scope allowlist. Apply it from the root of `tandem-core`. The schema uses routine-only request and worker grants, denies MCP direct table access, and provides a separate audited maintenance hold. S02 adds projection serving.

### S02 · Viewer-specific projections  [x]

- Every read returns the server's current projection for the viewer, with publication revision and access generation.
- Grants are applied **before** matching, snippets, ranking, counts and export. References and derived output get the same treatment; an inaccessible reference reveals no label or existence beyond policy.
- **Tests:** `C · Private evidence behind a public conclusion`; `C · Field-only revocation before cursor catch-up` (direct read, MCP, list, title-only search, snippets, counts, export, delayed events).

The [S02 Tandem patch](../patches/P6-S02-tandem-viewer-projections.patch) adds one database read policy shared by HTTP and MCP, with an explicit current revision, a digest of the reviewed fields and dependencies, and an access generation read from the same database snapshot. List, search and export page through authorised projections. Delayed reads resolve a retained publication ID against current grants. S05 and S06 wire durable pull and wake-up delivery.

### S03 · Mutations, receipts and replay  [x]

- Each operation ID is bound to authenticated actor and scope, action and canonical request digest. Exact retry → minimal receipt after current authorisation. Same ID, different input → rejected. Receipts hold no private response bodies.
- Expected-version conflicts keep the submitted proposal and never silently replace the current one.
- Receipt, object mutation and feed entry commit together. Dependencies between operations are enforced. Unsupported protocol versions fail with an upgrade or export path. Operations older than the dedupe horizon are rejected and require reconciliation.
- **Tests:** `C · Operation ID reused with changed payload or expired horizon`; server half of `B2/C · Timeout after external/server commit`.

The [S03 Tandem patch](../patches/P6-S03-tandem-mutations-and-replay.patch) adds seven-day operation tickets bound to the actor, repository, and recovery epoch. It implements source registration, submission, moderation, grant revocation, withdrawal, and publication deletion with metadata-only receipts. Version conflicts preserve the proposal separately. Applied mutations allocate feed positions while holding the workspace feed-head lock. S04 verifies commit ordering and throughput. S07 implements source deletion, physical purge, and scheduled retention cleanup.

### S04 · Commit-safe feed  [x]

- Pilot protocol (D11): every feed-producing transaction takes a transaction-held workspace feed lock, allocates the next sequence and writes the entry under it. Measure the throughput ceiling and record it.
- A cursor must never pass a lower sequence that commits later; a bare sequence allocation is not enough (v5 §8).
- **Tests:** `C · Opposite commit order and dependent operations`.

The [S04 Tandem patch](../patches/P6-S04-tandem-commit-safe-feed.patch) enforces a transaction-local reservation for each feed position and rejects an advance without its entry at commit. The private `parallax.feed_window` routine reads the head and ordered positions from one database snapshot. S05 owns public cursor validation and viewer-specific delivery.

#### Workspace throughput

Local PostgreSQL 16.16 on Windows, Intel Core Ultra 7 155H, with `fsync` and `synchronous_commit` enabled. Two runs of 800 distinct two-field submissions per writer count used one workspace, one repo, and the `tandem_web` login. Tickets and connections were prepared ahead of time. The timed workload included database authentication, mutation, receipt, and feed commit. HTTP and ticket issuance were outside the timed workload. All 9,600 timed submissions committed, and each run verified matching durable receipt and feed counts.

| Concurrent writers | Committed submissions per second | p95 database round trip (ms) |
|---:|---:|---:|
| 1 | 88–111 | 13.00–15.40 |
| 2 | 141–142 | 19.40–19.91 |
| 4 | 134–148 | 36.53–42.48 |
| 8 | 152–213 | 53.38–87.36 |
| 16 | 120–135 | 158.85–194.02 |
| 32 | 135–150 | 286.94–323.57 |

The best observed rate was **213 committed submissions/s** at eight concurrent writers. Higher concurrency increased tail latency without increasing the measured rate. Hosted capacity still needs a staging measurement.

### S05 · Pull, snapshot and rebuild  [x]

- Client applies each pulled page and its cursor atomically (local `010_sync.sql`: `sync_state`, `projection_cache`, `outbox`).
- Snapshot rebuild returns an authorised, consistent snapshot with a watermark from the same feed boundary; replay strictly after it. If the access generation changes during rebuild, discard and reconcile.
- Expired cursor → rebuild without deleting private drafts. Normal reads keep using current server projections during recovery.
- **Tests:** `C · Snapshot rebuild while new writes/access changes occur`; `C · Expired cursor and backup restore` (client half).

The [S05 Tandem patch](../patches/P6-S05-tandem-pull-snapshot-rebuild.patch) adds repeatable-read snapshots and viewer-bound encrypted feed cursors. Configure the same `TANDEM_PARALLAX_CURSOR_KEY` on all Tandem web replicas. Pull advances over filtered positions without exposing hidden IDs or raw tombstones. Visibility changes invalidate older cursors and trigger reconciliation from a fresh snapshot. The client stages a rebuilt cache until replay verifies its access generation. Rebuild replaces only the current credential's team cache and leaves private drafts and pending writes in place. S08 wires these services into the CLI.

Run `tests/parallax/acceptance/test_c_sync_rebuild.py` against a disposable migrated Tandem stack. Set `TANDEM_S05_TEST_WEB_ORIGIN`, `TANDEM_S05_TEST_DATABASE_URL`, `TANDEM_S05_TEST_PSQL`, and `TANDEM_S05_TEST_TANDEM_SOURCE` to its web origin, fixture-owner database URL, `psql` executable, and Tandem checkout respectively.

### S06 · Live wake-ups and advisory claims  [x]

- WebSocket wake-ups are opaque, scoped to authorised subscriptions, and only trigger a pull. Delayed entries are reauthorised at delivery.
- Add the dedicated upgrade path in the event gateway. Keep publication fields out of Tandem's general event envelopes and Redis fan-out. Recheck current workspace membership and publication read permission before sending each wake-up.
- Advisory claims: session/task, repository scope, claim generation, server expiry. Expiry removes presence only, never history or edit rights.
- Measure visibility latency: at least 95% of online claim updates visible within 5 seconds under the declared workload (v5 Stage C).

The [S06 Tandem patch](../patches/P6-S06-tandem-wake-and-advisory-claims.patch) adds the dedicated bearer-authenticated socket and repository claim endpoints. Both initial connection and reconnect produce an opaque `wake`. The gateway samples the dedicated committed Tandem outbox stream and active presence every 500 ms, with current authorization on each delivery. Clients pull the durable publication feed and current claims over HTTP. The main event and Redis dispatchers drop Parallax wake records before fan-out.

#### Online claim visibility

Local Windows test with PostgreSQL 16.16, one Tandem web process, and two independent event gateway processes without Redis. Four online observers watched two active sessions in one workspace and repository. The test made 40 alternating updates at 1.92 updates/s and measured from the start of each HTTP write until each observer received its wake and fetched the new generation. All **160 of 160** observations completed within 5 seconds. **p95 was 593 ms** and the maximum was **682 ms**. The test also verified publication wakes, repository and workspace isolation, revocation before delivery, and expiry without deleting the claim record. This run connected directly to the gateways. Hosted ingress and latency remain part of the phase gate.

### S07 · Withdrawal, deletion and restore  [x]

- Three operations, each with scope, actor and deletion generation: revision withdrawal, publication deletion, source-content deletion.
- Suppress reads transactionally first; then purge titles, bodies, search entries, vectors, queues and managed caches to the D10 targets. Workers check deletion generations before committing output; stale jobs cannot mint a new publication ID.
- Deletion markers are kept long enough to cover replay and restore windows. Before exposing a restored backup, apply deletion and revocation records up to the recovery point; if they cannot be recovered, keep affected serving paths down.
- **Tests:** `C · Offline stale edit, deleted source, new job/publication ID`; `C · Expired cursor and backup restore` (server half).

The [S07 Tandem patch](../patches/P6-S07-tandem-withdrawal-deletion-recovery.patch) adds source deletion, durable retired identities, scheduled purge and retention, and the workspace recovery command and runbook. The orchestrator removes managed payloads and transitive derivatives after transactional suppression. Parallax SQLite schema version 6 records the last successful validation and sweeps team projections older than 24 hours before pull or rebuild. Pending writes and private drafts survive the sweep.

The local PostgreSQL 16.16 drill restored a backup with a 6.318-second gap to the authoritative recovery point. The restore workflow, including an initial failed attempt with the authority unavailable, took 1.089 seconds through the verification queries. The target stayed closed until reconciliation, preserved the tested deletions and access revocations, and rejected old tokens, cursors and operation tickets. The hosted Neon recovery window, data loss and reopening targets remain staging gates.

### S08 · Client sync  [x]

- `parallax sync login` (Tandem token stored with OS keyring if available, otherwise owner-only file), `status`, `publish REVISION --audience A` (shows P4 preview, requires confirmation), `withdraw`, `pull`, `rebuild`.
- Local mutation and outbox entry commit together. Outbox respects operation dependencies.
- Cached team projections: render only fresh authorised fields; evict superseded fields; on access-generation mismatch, invalidate before displaying anything. Offline or failed validation hides team display; private local material stays usable.
- **Tests:** `C · Revoked membership or unavailable online validation`.

Use `parallax sync login --origin https://YOUR-TANDEM --workspace WORKSPACE` to sign in with Tandem's browser passkey flow. An existing Tandem CLI token can be imported with `--token-stdin`. Parallax stores the token in the OS keyring or in a file accessible only to the current user. SQLite uses a session fingerprint for cache and queue scoping.

Use `parallax sync publish REVISION --audience team --repo TANDEM_REPO_UUID` to review the P4 preview and submit it for independent approval. An updated revision uses the same publication ID and requires `--expected-version`. The `withdraw` and `delete` commands take the current publication version. `delete-source CARD --expected-generation GENERATION --repo TANDEM_REPO_UUID` retires the registered source lineage. Pass the Tandem repository UUID explicitly so the confirmation names the destination.

`sync status` reports online read authorization, operation state and the last version Tandem returned. `sync pull` checks current local eligibility before sending queued publications. Eligible retries keep their original tickets and reviewed fields. Pull returns current authorized projections together with `review_required` operation metadata. `sync rebuild` replaces the cache and preserves pending writes. A version conflict, rejected dependency or expired ticket leaves the queued entry for review. Tandem checks ticket expiry before it replays a receipt, so a retry of a submit that may already have committed can report expiry; Parallax keeps asking for that operation's receipt on later pulls and records the result without resending the submit. A confirmed retry after a version conflict uses the version returned by Tandem and a new ticket. After restore, authenticate again and rebuild. Entries from the old session remain local and are counted by status so the user can reconcile them.

- `publication_blocked` means the queued submit was held before transmission. Review its operation ID in `sync status` or `sync pull`, then run `parallax sync cancel OPERATION_ID` to discard the queued submit locally. Publish again from a fresh preview after resolving the eligibility blockers.
- `delivery_uncertain` means a prior attempt may have reached Tandem. Pull checks for its receipt without uploading the queued fields and keeps the operation available for review while the outcome is unresolved. Queue entries from older clients are treated as possibly attempted. If the receipt has expired, review the revision in Tandem and withdraw it if present.
- `suppression_required` means Tandem confirmed a prior submission that now fails the local eligibility check. Run `parallax sync withdraw PUBLICATION_ID REVISION_ID --repo TANDEM_REPO_UUID --expected-version VERSION` to suppress that revision remotely. Use the operation's object ID, revision ID, and repository ID, and supply the current Tandem publication version. If withdrawal reports a version conflict, review the returned version before retrying. After a successful withdrawal, `sync status` records `suppressed`. Cancel acts on unsent local queue entries only.

Deploy the [S08 Tandem patch](../patches/P6-S08-tandem-operation-receipts.patch) and its migration to enable read-only reconciliation of exact operation receipts. Parallax holds an uncertain blocked submission for review while the endpoint or its receipt is unavailable.

After re-login at the same Tandem origin, status and pull recover held submissions when Tandem verifies that the current publisher owns the operation. A confirmed withdrawal or publication deletion resolves those recovered reviews. Older entries without an origin are bound to their server when accessed from the original session.

After replacing a session or reaching review because a ticket or dependency failed, preview and confirm the revision again. Tandem checks the publisher's current source and publication state before the client requests new tickets. An already submitted revision is recorded as reconciled. A changed publication version requires a fresh confirmation with that version. Earlier envelopes from another session are retained when Tandem cannot confirm their ticket ownership. If an earlier submission was attempted, a replacement ticket also requires its exact receipt. A confirmed permission denial moves the operation to review and lets independent writes proceed.

The merged client upgrades SQLite stores to contract v12. Stores from `main` apply the sync migrations after the existing migrations through v9. Stores from the original `p6` branch already have some or all of the sync schema at v5–v7. The upgrader identifies that schema and applies the missing migrations in one transaction, keeping the store ID, cursor, cached projections, outbox, and publication intents.

Run `tests/parallax/acceptance/test_c_sync_cli.py` with a disposable migrated target and a loopback Tandem web process pointed at it. Use database names starting with `s08_` in the same PostgreSQL cluster. The test creates the authority as a clone of the target. Provide an existing recovery operator login and leave the authority database name unused. The remaining environment settings are listed in the test. The drill exercises the real HTTP API, a Tandem CLI PKCE grant, and the S07 recovery command. The test substitutes a one-use grant for the interactive browser passkey assertion.

The local PostgreSQL 16.16 and Tandem web drill verified exact replay after a lost response, field eviction after approval of an updated revision, all three deletion scopes, and rejection of a stale submission to a new publication ID. After the restore, the CLI rejected the old session and cursor, preserved the private draft and queued writes, and rebuilt under a fresh session with the acknowledged deletion enforced.

### S09 · Two-client CI and access matrix  [x]

- `docker-compose.parallax.yml`: Tandem Postgres, web and event gateway, plus two client containers. Loopback only, so the socket blocker stays meaningful for unit tests; acceptance runs in a separate CI job.
- Access matrix tests over request, MCP, search, export, live-event and worker paths with real role privileges: `C · Production roles and tenant boundaries`.

Run `TANDEM_SOURCE=/path/to/patched/tandem bash scripts/parallax-s09.sh` with Docker Compose and the Parallax development dependencies installed. Use a checkout with S01–S08 applied. The runner builds Tandem's web, MCP and event gateway images from that source, boots PostgreSQL with the Tandem login roles, applies migrations, and brings up two Parallax containers with separate SQLite volumes. It allocates loopback ports for web, MCP and wake-up traffic and probes PostgreSQL from within the stack. The runner removes its disposable Compose project at exit.

The separate `parallax-acceptance-s09` CI job checks out the public `TAGISWILD/tandem-core` repository at the pinned base `80474ecbc5e6e8800deded2e766d31dbe412653c` and applies the phase patches in order. All eight patches were checked against this exact base. The optional `TANDEM_P6_BASE_SHA` repository variable overrides it; verify patch applicability again before changing the base. No dedicated source-access secret is required. The workflow records both source revisions and each applied patch digest in its run summary. The job runs on trusted repository refs. Fork pull requests continue to run the existing CI jobs.

The access matrix exercises two workspaces, reader-specific fields and dependencies, discovery and export, MCP, and dedicated WebSocket delivery. It verifies direct SQL denials and scoped worker access under the actual Tandem service logins. Its two clients observe a field revocation independently, and the revoked client then loses its membership and local projection cache.

The local Docker run passed against the patched Tandem source. The revoked socket closed before it delivered another wake. The other workspace retained its approved publication and received no wake for the first workspace's mutations.

### S10 · Run M3  [ ]

- All `C ·` fixtures green; purge targets frozen and met; load test for the 95%/5 s claim; record in `gates.md`.

Run `python tests/benchmarks/parallax/gate.py M3` from Parallax with the S05, S08 and S09 acceptance settings and the Tandem test settings in `tests/parallax/acceptance/test_c_tandem_m3.py`. Use disposable fixture databases for operations, projection revocation, rebuild, client restore, the access matrix, claims, and scheduled purge. Tests that load the same projection fixture require separate databases. The claims fixture uses one web process and two gateways against its database. The purge fixture uses a running orchestrator connected as `tandem_orch`. Run the Node suites from a Tandem checkout with S01–S08 applied and the relevant workspace dependencies installed.

Local verification is complete. Hosted CI and the staging restore drill are deferred. See the [local M3 results](../gates.md#m3-local-run-on-2026-12-07) and the [evidence needed to close M3](../gates.md#m3-closeout-evidence).

---

## Phase gate (M3)

v5 Stage C: manual team discovery first; access matrix, retry, rebuild and restore fixtures pass; frozen purge targets met; at least 95% of online claim updates visible within 5 s under the declared workload.

## Out of scope

Automatic team reuse and team-level applicability enforcement (Stage D); globally exclusive task ownership (deferred by v5).

## Notes for the next slice

<!-- Each PR appends one or two lines here. -->

- S01 and S02 were validated on PostgreSQL 16 against the Tandem source snapshot identified above. Apply the patches in order to the tracked server checkout. Verify the hosted role bindings during deployment and run the full access matrix in S09.
- S02 builds on S01. S03 writers must store flat projection fields and exact revision-field dependencies before recording approval, select the current revision explicitly, and acquire the workspace feed-head lock before changing visibility rows.

## Kickoff prompt (first session of P6, run inside tandem-core)

```
Read docs/parallax/AGENTS.md and docs/parallax/phases/P6-team-publication-and-sync.md
from the prism repo (path given below), then v5 §8 completely.
We are on slice P6 · S00 in tandem-core. Do not write feature code yet. Inspect this
repo and report: where auth, principals, RLS policies, the event store and outbox live;
the runtime database roles and their privileges (owner? BYPASSRLS?); how workspaces
map to tenants; and whether a new apps/parallax-publication service or an extension of
an existing app fits better. Then propose edits to the P6 doc's API sketch and slices.
```

Legacy submissions whose original login is unavailable appear in sync status as legacy_origin_required. Run parallax sync bind-legacy OPERATION_ID against the intended Tandem origin to verify publisher ownership and bind that entry for receipt reconciliation. Binding moves the entry to the current login in one step, so it stays visible as delivery_uncertain while Tandem's receipt is unavailable, and a later sync pull records the receipt. Publishing the same publication while Tandem attributes such an entry to this publisher is refused until it is bound; entries Tandem does not attribute to this publisher are left alone. Confirmed deliveries then require explicit withdrawal.
