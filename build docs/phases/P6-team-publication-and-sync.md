# P6 · Team publication and sync

| | |
|---|---|
| **Owner** | Atharva |
| **Wave** | 2 (weeks 4 to 7); starts after M1 |
| **v5 stage** | C |
| **Branch prefix** | `p6/` in `prism`; `parallax/p6-*` in `tandem-core` |
| **Status** | Not started |

## Goal

Let a developer deliberately publish a card revision to their team through Tandem, and let teammates discover it **manually**, with field-level access control, commit-safe sync, honest deletion and tested recovery. Automatic team reuse is not part of this phase (Stage D).

## Source of truth in v5

§1 (Tandem owns binding, projections, access, revocation, sync), §3 (publication/conflict, advisory claim, sync operation, sync state), §5 (publication previews), §8 (all), §10 Stage C row, §11 `C ·` and `B2/C ·` fixtures, §12 "Before Stage C" decisions.

## Before any code: decisions D9 to D12

Fill in `decisions.md` D9 (publication and review roles), D10 (deletion scope and numeric retention and purge targets), D11 (feed protocol; pilot: workspace feed lock), D12 (tested recovery point). v5 makes these preconditions for Stage C.

## Read before coding

- `docs/parallax/01-contracts.md` §4.3 (sync records)
- `tandem-core`: `README.md`, `docs/PLAN.md`, `docs/TANDEM_TECHNICAL_SPECIFICATION.md`, `apps/mcp/src/tools.ts`, and the existing `workspace`, `principal`, `entity_lease`, `event`/outbox tables and RLS policies
- PostgreSQL row security docs for the deployed version (owners and `BYPASSRLS` roles bypass policies; row policies do not give field-level projections)
- `parallax/cards/publish.py` (P4 S10 preview)

## Owned paths

- `prism`: `parallax/sync/`, `parallax/contracts/schema/004_sync.sql` (via contracts PR), `tests/parallax/unit/sync/`, `tests/parallax/acceptance/test_c_*.py`, `docker-compose.parallax.yml` for CI.
- `tandem-core`: a new `apps/parallax-publication/` (or the location chosen in S00), its migrations and tests, and `contracts/parallax/` (pinned copy of the sync contract, 02-git-workflow §9).

## Provides / consumes

- **Provides:** publication HTTP API (below), current viewer-specific projections, durable pull protocol, wake-up channel, deletion pipeline; client commands `parallax sync login|status|publish|withdraw|pull|rebuild`.
- **Consumes:** P4 card revisions and preview; P5 deletion-generation checks (jobs must not outlive deletion); Tandem auth and principals.

### API sketch (refine in S00)

```
POST /v1/ops                      body: SyncOperation + payload  → Receipt
GET  /v1/feed?cursor=…&limit=…    → { entries: [projection | tombstone], cursor, access_generation }
GET  /v1/snapshot                 → { projections[], watermark, access_generation }
GET  /v1/publications/{id}        → current viewer projection (fresh authorisation)
GET  /v1/search?q=…               → grants applied before matching, snippets, ranking, counts
WS   /v1/wake                     → opaque wake-ups only (no content)
```

---

## Slices

### S00 · Inspect tandem-core and fix the plan  [ ]

- Read the files above. Write findings into this doc: where auth, principals, RLS, events and outbox live; whether to extend existing services or add `apps/parallax-publication`; how tenants map to workspaces; which runtime database roles exist and their privileges.
- Confirm that the prerequisite MCP tools from earlier designs (`tandem_release_entity` and friends) are not needed for manual discovery; list anything that is.
- Update the API sketch and slices below if the inspection changes them. Merge as a docs-only PR.

### S01 · Server schema and roles  [ ]

- Tables: `publication`, `publication_revision` (approved field projection per audience), `audience_grant`, `moderation`, `conflict_set` / `conflict_member`, `deletion_generation`, `operation_receipt`, `feed`, `advisory_claim`.
- Tenant-scoped foreign keys; identity derived on the server, never taken from the client body.
- Runtime roles (request, MCP, worker) do not own protected tables and have no superuser or `BYPASSRLS`. Privileged maintenance roles are separate and audited (v5 §8).
- **Tests:** run with the real runtime roles, not mocks.

### S02 · Viewer-specific projections  [ ]

- Every read returns the server's current projection for the viewer, with publication revision and access generation.
- Grants are applied **before** matching, snippets, ranking, counts and export. References and derived output get the same treatment; an inaccessible reference reveals no label or existence beyond policy.
- **Tests:** `C · Private evidence behind a public conclusion`; `C · Field-only revocation before cursor catch-up` (direct read, MCP, list, title-only search, snippets, counts, export, delayed events).

### S03 · Mutations, receipts and replay  [ ]

- Each operation ID is bound to authenticated actor and scope, action and canonical request digest. Exact retry → minimal receipt after current authorisation. Same ID, different input → rejected. Receipts hold no private response bodies.
- Expected-version conflicts keep the submitted proposal and never silently replace the current one.
- Receipt, object mutation and feed entry commit together. Dependencies between operations are enforced. Unsupported protocol versions fail with an upgrade or export path. Operations older than the dedupe horizon are rejected and require reconciliation.
- **Tests:** `C · Operation ID reused with changed payload or expired horizon`; server half of `B2/C · Timeout after external/server commit`.

### S04 · Commit-safe feed  [ ]

- Pilot protocol (D11): every feed-producing transaction takes a transaction-held workspace feed lock, allocates the next sequence and writes the entry under it. Measure the throughput ceiling and record it.
- A cursor must never pass a lower sequence that commits later; a bare sequence allocation is not enough (v5 §8).
- **Tests:** `C · Opposite commit order and dependent operations`.

### S05 · Pull, snapshot and rebuild  [ ]

- Client applies each pulled page and its cursor atomically (local `004_sync.sql`: `sync_state`, `projection_cache`, `outbox`).
- Snapshot rebuild returns an authorised, consistent snapshot with a watermark from the same feed boundary; replay strictly after it. If the access generation changes during rebuild, discard and reconcile.
- Expired cursor → rebuild without deleting private drafts. Normal reads keep using current server projections during recovery.
- **Tests:** `C · Snapshot rebuild while new writes/access changes occur`; `C · Expired cursor and backup restore` (client half).

### S06 · Live wake-ups and advisory claims  [ ]

- WebSocket wake-ups are opaque, scoped to authorised subscriptions, and only trigger a pull. Delayed entries are reauthorised at delivery.
- Advisory claims: session/task, repository scope, claim generation, server expiry. Expiry removes presence only, never history or edit rights.
- Measure visibility latency: at least 95% of online claim updates visible within 5 seconds under the declared workload (v5 Stage C).

### S07 · Withdrawal, deletion and restore  [ ]

- Three operations, each with scope, actor and deletion generation: revision withdrawal, publication deletion, source-content deletion.
- Suppress reads transactionally first; then purge titles, bodies, search entries, vectors, queues and managed caches to the D10 targets. Workers check deletion generations before committing output; stale jobs cannot mint a new publication ID.
- Deletion markers are kept long enough to cover replay and restore windows. Before exposing a restored backup, apply deletion and revocation records up to the recovery point; if they cannot be recovered, keep affected serving paths down.
- **Tests:** `C · Offline stale edit, deleted source, new job/publication ID`; `C · Expired cursor and backup restore` (server half).

### S08 · Client sync  [ ]

- `parallax sync login` (Tandem token stored with OS keyring if available, otherwise owner-only file), `status`, `publish REVISION --audience A` (shows P4 preview, requires confirmation), `withdraw`, `pull`, `rebuild`.
- Local mutation and outbox entry commit together. Outbox respects operation dependencies.
- Cached team projections: render only fresh authorised fields; evict superseded fields; on access-generation mismatch, invalidate before displaying anything. Offline or failed validation hides team display; private local material stays usable.
- **Tests:** `C · Revoked membership or unavailable online validation`.

### S09 · Two-client CI and access matrix  [ ]

- `docker-compose.parallax.yml`: Postgres + the publication service + two client containers. Loopback only, so the socket blocker stays meaningful for unit tests; acceptance runs in a separate CI job.
- Access matrix tests over request, MCP, search, export, live-event and worker paths with real role privileges: `C · Production roles and tenant boundaries`.

### S10 · Run M3  [ ]

- All `C ·` fixtures green; purge targets frozen and met; load test for the 95%/5 s claim; record in `gates.md`.

---

## Phase gate (M3)

v5 Stage C: manual team discovery first; access matrix, retry, rebuild and restore fixtures pass; frozen purge targets met; at least 95% of online claim updates visible within 5 s under the declared workload.

## Out of scope

Automatic team reuse and team-level applicability enforcement (Stage D); globally exclusive task ownership (deferred by v5).

## Notes for the next slice

<!-- Each PR appends one or two lines here. -->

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
