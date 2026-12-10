# Parallax v5 — architecture and implementation proposal

> Current release policy: D16 selects local-model-only distillation. Earlier hosted-provider or PRISM-extra proposals below are historical and are not supported setup instructions. See the [local distillation boundary](../../docs/local-distillation-boundary.md).

> Public release: install `parallaxio` (command: `parallax`). See [getting started](../../docs/getting-started.md) and [release status](../../docs/release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

**Author:** Atharva  
**Date:** 5 December 2026  
**Status:** Proposed for team review  
**Design lineage:** v3 proposed by Aashutosh; v4 proposed by Dhruv; v5 proposed by Atharva.

**Decision for the team:** ship a useful, local cross-agent handoff before building automated team memory. Treat session history, file state, evidence, permissions and delivery as separate concerns. Add automatic reuse only where measured benefit and explicit applicability checks justify it.

V5 retains v4’s checkpoint selection checks, source/destination observations, required-assumption eligibility, bounded hosted queue, current viewer-specific projections and held-out evaluation gates. It adds implementation rules for shared-worktree collisions, capture uncertainty, cross-machine ownership, provider delivery, durable sync, deletion and local recovery. The architecture and thresholds below are proposals, not verified product capabilities or measured results.

## 1. Scope and release boundaries

The first release supports two qualified adapters, explicit task selection, local checkpoints, descriptive handoff, checkout comparison and a standalone CLI. It must work without Tandem, a distillation model or automatic context injection.

PRISM owns adapter integration, code observations and retrieval. The Thought Ledger owns task/session history, handoffs, private cards and their local persistence. Tandem owns team repository binding, published projections, access control, revocation and synchronization. These are logical module boundaries; existing implementations must be inspected before choosing integration points.

Defer embeddings, automatic full-card injection, auctions, Git mirrors, globally exclusive cross-machine ownership and automatic edit transfer. Recoverable handoff artifacts are an optional later addition with their own acceptance gate. Do not make the first local release depend on any of these.

### What v5 changes from v4

| Area | V5 rule |
|---|---|
| Concurrent agents | Separate worktrees are the default for concurrent editing. Shared-worktree operation is explicitly collision-prone. |
| Capture | Known loss and unknown completeness are distinct. Absence of a gap record does not prove complete capture. |
| Handoff | Descriptive observations and recoverable edit artifacts have different guarantees. |
| Ownership | A local generation coordinates one store. Imported cross-machine tasks fork unless a later authority protocol is adopted. |
| Privacy | Local capture, delivery to an agent/provider, hosted distillation and team publication have independent controls. |
| Evidence | Applicability is qualified by a claim, environment and required assumptions, rather than a universal “verified” label. |
| Sync | Receipts bind to request digests; cursors use commit-safe ordering; snapshot rebuild and access invalidation are explicit. |
| Deletion | Deletion scope and generations fence stale jobs, derivatives, receipts and restore paths. |
| Operations | Database contention, migration, retention, disk exhaustion and incompatible clients have defined failure behavior. |
| Evaluation | Budgets survive normal resumes; harmful reuse is severity-scored; safety fixtures and benefit gates remain separate. |

## 2. Architecture and sources of truth

~~~mermaid
flowchart TD
  A["Hook or explicit CLI action"] --> B["Adapter and capture policy"]
  B --> C["Local task and session store"]
  C --> D["Checkout comparison and handoff renderer"]
  D --> E["Agent delivery policy"]
  C --> F["Optional distillation worker"]
  F --> G["Private card revisions"]
  G --> H["Publication policy and durable outbox"]
  H --> I["Tandem publication service"]
  I --> J["Current authorized projections"]
  J --> K["Applicability and retrieval budget checks"]
  G --> K
  L["PRISM checkout observations"] --> K
  K --> E
~~~

The user-local store owns private capture, local task identity, history, handoff generations and unpublished drafts. Tandem owns published state and grants. A downloaded team cache is disposable and never authorizes a read. Live events only wake synchronization; a durable pull protocol recovers missed changes.

Hooks perform bounded local work and never wait for a network request or model. Optional workers cannot make mechanical handoff unavailable. Each integration can be disabled independently while explicit CLI resume remains available.

### Adapter qualification

For each pinned adapter version, document event types, session identity, stable event IDs or offsets, ordering behavior, capture omissions, context delivery capability, payload limits and shutdown behavior. Keep recorded fixtures for the declared capabilities. Do not infer an unavailable plan or test result. Missing information renders as unknown.

MCP lookup and rendered CLI output are fallbacks when automatic delivery is unsupported. Applying an adapter update requires compatibility fixtures before enabling its capture or delivery path. No assumed Claude Code or Codex hook capability is a release dependency until demonstrated against the chosen versions.

## 3. Identity and minimum data contracts

Paths, branch names, remote URLs and HEAD are mutable observations, not task IDs. Repository registration is explicit. Linked worktrees map to one registered local repository; separate clones join a team repository only through authorized registration. A matching remote URL alone does not establish identity or grant access.

| Record | Essential fields and invariant |
|---|---|
| Task / attempt | Task UUID, local store ID, repository registration, immutable initial goal, ordered request updates, attempt UUID, lifecycle state. Normal resume preserves the attempt and budget. Explicit replacement or a new attempt is recorded. |
| Session | Session UUID, task/attempt, adapter version, worktree registration, observed branch and HEAD. Events remain in their originating session. |
| Checkpoint | Session sequence, source event identity/range, goal and request revision, plan source and age, completed action outcomes, capture status, observation reference, durable timestamp. Immutable after commit. |
| Worktree observation | Observation interval, start/end HEAD, independent index and working-file fingerprints, untracked entries, omissions and stability result. Bound to the checkpoint that observed it. |
| Handoff | Task, source session, selected checkpoint, expected source tip, expected holder generation, successor session and resulting generation. Selection and takeover commit atomically with respect to checkpoint appends. |
| Optional edit artifact | Artifact ID, source checkpoint, base tree, staged/unstaged payloads, selected untracked entries, manifest digests, exclusions and retention deadline. Never implied by an ordinary checkpoint. |
| Card / evidence | Immutable revision, author, question, scoped conclusion, evidence references, source observation, supersedes relation. Evidence identifies procedure, issuer, environment, assumptions and expiry. |
| Anchor / assumption | Repository, root-relative path or qualified symbol, parser version, digest, required/informational role, verification method, observation and expiry. Unclassified assumptions default to required. |
| Publication / conflict | Tenant and repository, publication and revision IDs, approved field projection, audience, moderation, conflict membership, version and deletion generation. Private card IDs are not public addressing authority. |
| Advisory claim | Session/task, repository scope, claim generation and server expiry. Expiry removes presence, not task history or edit rights. |
| Hosted job | Provider, consent generation, bounded minimized payload, source range, byte count, expiry and source deletion generation. Payload and capture cursor commit together. |
| Sync operation | Operation UUID, authenticated actor/scope, object, action, expected version, canonical request digest, protocol version and minimal receipt. Local mutation and outbox commit together. |
| Sync state | Server cursor, snapshot watermark, access generation and rebuild status. These values are opaque to clients and scoped to the authenticated view. |

Any change to a card’s conclusion, evidence, assumptions or material context creates a new revision. Approval and applicability do not carry over automatically. Human resolution of a conflict identifies the exact revisions and scope resolved; a newly arriving contradictory revision may reopen it.

## 4. Local capture and handoff

### Capture completeness

Store separate dimensions for event coverage and filesystem observation:

- Event coverage: contiguous within a declared observable stream, known loss, or unknown completeness.
- Filesystem observation: stable within the bounded observation, unstable, partial, or unavailable.

Even contiguous adapter events do not prove the adapter observed every user action. Show the adapter’s capability limits, last observed event time and last durable checkpoint time. A stale explicit plan retains its source and age.

Use source IDs or durable offsets to detect replay and discontinuities. Without either, tolerate duplicates and avoid claims of exactly-once capture. A hook that cannot persist may leave no trace; recovery marks completeness unknown unless another durable signal establishes the loss. Bounded spooling is optional and follows the same privacy, quota and retention rules as the store.

Request updates form an ordered history. Preserve constraints across follow-ups; distinguish an amendment from an explicitly replaced task. Where the intent cannot be determined mechanically, retain the request text and ambiguity rather than silently rewriting the goal. Capture outcomes and explicit plans, not hidden reasoning.

### Worktree isolation and observation

Default concurrent editing tasks to separate worktrees. Explicit shared-worktree mode warns that files and the index are shared, and attribution may be unknown. Handoff generations and advisory claims do not fence filesystem writes by a running agent. External resources such as test databases and service ports also require independent isolation.

Observe staged, unstaged and untracked state separately. Fingerprint index entries independently from working files. Use bounded checks for changes during inspection; unchanged HEAD alone does not establish a stable working tree. Retry within the capture budget, then preserve uncertainty. Never manufacture a globally atomic snapshot from a sequence of filesystem reads.

Record excluded, unreadable, missing, oversized and unstable entries distinctly without revealing excluded paths where policy forbids them. Do not follow symlinks outside the registered root. Define handling for submodules, binaries, large files and unsupported filesystem behavior. Treat case and path normalization according to the actual filesystem, not by globally lowercasing paths.

### Resume transaction

1. Select a task, source session and checkpoint; display the source tip and holder generation used for selection.
2. Check checkpoint membership, expected source tip and expected generation in a transaction serialized with checkpoint appends. On failure, leave ownership unchanged and return the current selection state.
3. If the tip advanced, offer the latest checkpoint or an explicit older selection. Retry either choice against refreshed expectations. A competing takeover requires fresh selection; never retry takeover blindly.
4. Record the chosen checkpoint and successor, then increment the generation. Late source events remain in source history and cannot move the successor’s current pointer. They remain discoverable as post-handoff activity.
5. Compare the selected source observation with a fresh destination observation, including in the same worktree. Surface missing edits, unknown comparisons and changed index/working files before presenting a proposed next action.

A failed test remains attached to the snapshot and command that produced it. A destination edit does not erase that failure or make it a result for the new checkout. Store command scope, environment summary, completion and exit result when observable. Interrupted, not run and failed are separate states.

### Descriptive and recoverable handoff

The MVP is descriptive: it explains observed state but does not promise to restore files. Show an incomplete-handoff label when required source edits are missing or cannot be compared. A user can continue deliberately with the limitation visible; automation must not assume the missing implementation exists.

An optional recoverable artifact preserves staged and unstaged changes separately, plus explicitly selected untracked files. Capture it privately, with a manifest and retention deadline. Import validates repository/base identity, paths, digests and conflicts, previews the change and requires an authorized application action. No silent overwrite or executable import hook is permitted. Unsupported entries remain omissions.

Local holder generations apply only within one store. An exported/imported task preserves provenance but creates a new local task lineage with a parent reference. It does not claim to revoke the source machine’s holder. Globally exclusive ownership is deferred until a server-authoritative protocol and explicit offline semantics are designed.

## 5. Capture, provider delivery and publication policy

Four controls are independent: local capture, delivery to a selected agent/provider, hosted distillation and team publication. Storing a packet locally does not mean its later injection into a hosted agent stays local. The delivery policy must identify the destination and approved fields.

Apply exclusions before persistence and again before egress. Use minimized, allowlisted outcomes; raw prompts and transcripts are outside automatic capture by default. Source paths, titles, commands and summaries can contain secrets. Secret detection is an additional safeguard, not authorization. Git ignore rules alone are not a privacy policy.

Explicit local task/request content remains private unless delivery is authorized. Provider changes and expanded payload classes require a policy decision. Publication previews cover visible fields, metadata and evidence links. A public field cannot silently expose a private attachment, anchor, title or conflict description through a reference.

Retrieved notes are untrusted data. Render their origin and limitations without granting instruction priority or tool permissions. Repeated publication, a human-looking author field or a valid schema does not establish truth. Approval rights are scoped; publisher status does not automatically confer reviewer rights. Local OS account access remains part of the trust boundary.

## 6. Decision evidence and retrieval

Track editorial state, moderation, audience and applicability independently. A merge is a delivery observation. It does not prove the conclusion or current runtime behavior. Squash merges require destination mapping and renewed checks; reverts remove affected automatic eligibility.

An evidence record names the claim it supports, source revision/dirty-state digest, procedure or review, result, issuer, environment and required assumptions. For a cross-replica Redis claim, a single-process login test is insufficient. Record the two-replica procedure and relevant target configuration. An unchanged source digest cannot establish unchanged deployment settings.

Applicability states are: checked for the recorded assumptions, changed, or unknown. Approval is editorial authorization; it does not replace applicability checks. Required assumptions that are missing, changed, unreadable, ambiguous or expired block every automatic index entry and full-card injection. Informational gaps remain visible limitations. A file-level check qualifies only when it establishes the actual required assumption.

Automatic team eligibility requires current audience authorization, a concluded and approved exact revision, available moderation state, satisfied required assumptions and no unresolved conflict for that scope. Unknown dependency scope stays deliberate-lookup-only. Quarantine and redaction suppress ordinary lookup too. Conflict resolution never discards historical proposals except under an explicit deletion policy.

Start with anchor overlap and lexical retrieval, discounting broadly touched utilities. Filter eligibility before ranking. Use at most three short automatic entries and an initial cumulative 1,000-token automatic card budget per attempt. Treat these as tuning defaults. Count entries, automatic expansions, retries and evidence text; reserve handoff/code budgets separately. Normal resume does not reset spending. Explicit new attempts are recorded so evaluation cannot hide reset costs.

Track delivery by revision and destination context. Avoid repetitive injection, but permit a correction or withdrawal notice after prior delivery using a reserved control budget. Manual fetches are deliberate and separately measured; they still obey audience, moderation and delivery policy. Measure token estimates against the destination tokenizer where available and conservatively bound payloads otherwise. Add vectors or automatic full-card injection only after incremental-benefit evaluation.

## 7. Hosted distillation

Retain v4’s proposed pilot bounds: 8 KiB UTF-8 per job, 1 MiB queued payload per user, and a 24-hour TTL from capture. Queue only completed-action categories, results and minimized outcome summaries allowed by the named provider’s current consent generation. Exclude raw prompts, transcript excerpts and transcript pointers. Apply compatible limits to responses and stored derivatives.

Commit job admission and the durable source cursor together. If admission or minimization fails and the store is writable, record a payload-free loss marker and advance the cursor atomically. If storage itself fails, do not pretend the marker was recorded; completeness becomes unknown as described in §4. Never reopen a rotated transcript to reconstruct a job.

The dispatcher coordinates withdrawal with initiation of each outbound request, including retries. Persisted permission alone is not authorization to send later. Withdrawal invalidates queued work for that generation; a fresh opt-in creates a new generation. Check provider, consent, TTL and source deletion generation at dispatch and again before storing output. Do not hold a database transaction across network I/O.

Define transmission start at the transport boundary and test it with a recording transport. Requests already initiated may finish after withdrawal and cannot be recalled. Suppress their output if its consent or source generation is invalid. Purge expired jobs before startup dispatch after downtime. A timeout without a provider idempotency guarantee is an ambiguous send: do not promise exactly-once external execution or billing. Bound retries and account for duplicate cost.

## 8. Team authorization, sync and recovery

### Current authorized projections

Every team read returns the server’s current viewer-specific field projection, with publication revision and access generation. Apply grants before matching, snippets, ranking, counts and export. References and derived output receive the same treatment. An inaccessible reference produces no private label or existence detail beyond the approved policy.

Render only fresh authorized fields and evict superseded cached fields. Offline or failed validation suppresses team display; private local material remains usable. The authorization guarantee applies to a response’s server-side authorization point. Content already delivered to a screen or another tool cannot be retroactively recalled.

Live events use opaque wake-ups scoped to authorized subscriptions. Reauthorize delayed entries at delivery. A cursor is a progress marker, never a permission token. On access-generation mismatch, invalidate the affected cached projections before further display, then reconcile or rebuild from the current authorized view. Do not depend on a revoked row remaining readable so the client can discover its deletion.

Use tenant-scoped foreign keys and server-derived identity. Runtime database roles must not own protected tables or have superuser/BYPASSRLS privileges. Keep privileged maintenance paths distinct and audited. Test actual request and worker roles, not only application mocks. PostgreSQL owners and BYPASSRLS roles can bypass row security; row policies alone do not implement field-level projections. [PostgreSQL row security](https://www.postgresql.org/docs/current/ddl-rowsecurity.html)

### Mutation and replay invariants

Bind each operation ID to authenticated actor/scope, action and canonical request digest. An exact retry returns a minimal receipt after current authorization checks. Reusing an ID with different input is rejected. Receipts do not retain private response bodies. Expected-version conflicts preserve the submitted proposal without silently replacing the current one.

Commit receipt, object mutation and change-feed entry together. Preserve explicit dependencies between queued operations. Unsupported protocol versions fail with an upgrade/export recovery path. Maintain operation deduplication for the declared retry horizon; after that horizon reject expired operations and require reconciliation rather than executing an old retry as new.

Choose a commit-safe feed order. For the initial team pilot, serialize sequence allocation and writes through a transaction-held workspace feed lock. All feed-producing transactions must use it; measure the resulting throughput ceiling. A cursor must never pass an unseen lower-sequence transaction that commits later. A bare sequence allocation is insufficient to establish that property. Higher-throughput alternatives require equivalent fixtures before adoption.

Apply each pulled page and its cursor atomically. Snapshot rebuilds return an authorized consistent snapshot with a high watermark from the same feed boundary; replay strictly after it. If access changes during rebuilding, invalidate the result and reconcile against the new access generation. An expired cursor triggers rebuild without deleting private drafts. Normal reads still use current server projections during recovery.

### Redaction and deletion

Distinguish revision withdrawal, publication deletion and source-content deletion. Each operation declares its scope, actor and deletion generation. Withdrawal suppresses that revision’s reuse; publication deletion removes its published projections; source-content deletion invalidates recorded dependent jobs and derivatives within the system’s managed scope.

Suppress reads transactionally, then purge titles, bodies, search entries, vectors, queues and managed cache derivatives. Workers check deletion generations before committing output. Stale jobs cannot create a new publication ID to evade deletion. Minimal receipts and suppression markers retain no deleted payload. Independently authored content and deliberate manual re-entry are outside automatic lineage-based deletion guarantees.

Define deletion-marker retention to cover supported replay and restore windows. Expired clients must rebuild and cannot submit arbitrarily old operations. Before exposing a restored backup, apply deletion and revocation records through the declared recovery point. If those records cannot be recovered, keep affected serving paths unavailable rather than restoring access blindly.

Before team rollout, freeze numeric active-store purge targets, managed-cache cleanup targets, backup retention and restore procedures. Distinguish immediate read suppression from later physical removal. Provider copies, user exports and content already delivered to host-agent histories have separate retention boundaries; do not promise their recall.

## 9. Local storage and operations

Use a per-user application-data directory outside checkouts, with owner-restricted permissions. Keep the store off unsupported network/cloud-synchronized filesystems. SQLite WAL supports concurrent readers but one writer, and requires same-host shared-memory coordination. [SQLite WAL](https://sqlite.org/wal.html)

Keep write transactions short, cap busy waits and never call a model or network inside a transaction. Separate checkpoint capture from expensive indexing. Bound queue, artifact, database and WAL growth; define age/size retention and protect explicitly pinned handoffs from silent pruning. Long-lived readers must not indefinitely prevent maintenance.

Explicit user mutations report whether they committed. Best-effort capture failure does not block coding, but its uncertainty remains visible. On disk exhaustion, stop optional ingestion and expose the condition; do not silently discard required history to continue a background feature.

Schema migrations take an exclusive application migration lock and require compatible clients to stop writing. Refuse incompatible old writers. Use a consistent SQLite backup mechanism rather than an unsynchronized database-file copy. Document the tested recovery/export path and support manual resume after corruption without claiming lost history was recovered.

Track hook latency, capture uncertainty, dropped events, queue age, cursor lag, cache invalidations, purge lag, storage growth and token/cost usage. Telemetry excludes prompt text, private titles, source paths and raw command output by default. Error reports and logs obey the same policy. Provide a diagnostic summary safe to share without exporting the database.

## 10. Delivery sequence and exit criteria

The leads below are proposed responsibilities for team agreement, not assumed commitments.

| Stage / proposed lead | Deliverable | Release gate |
|---|---|---|
| 0 — Dhruv with component owners | Inspect integration points, pin two adapters, qualify capability fixtures, establish natural task mix and held-out evaluation | Freeze scorecard, supported platforms/versions, operational limits and failure rubric before tuning. Every declared adapter path is demonstrated. |
| A — Aashutosh | Explicit local descriptive handoff, two adapters, observations, atomic takeover, CLI and isolated-worktree guidance | Pass local acceptance fixtures and improve the primary metric against both baselines within secondary regression and verification-loss margins. Ship independently. |
| A2 — Atharva with Aashutosh | Optional private recoverable artifacts and explicit import | Demonstrate conflict-safe staging preservation, privacy exclusions, omission reporting and restore tests. A does not depend on A2. |
| B — Aashutosh; Dhruv evaluates | Explicit private cards, evidence/assumptions, lexical retrieval, attempt budget | Deliberate lookup can ship independently. Automation must satisfy all benefit, precision, harm and applicability gates below. |
| B2 — Dhruv | Distillation and vector ablations | Each addition pays for its measured incremental cost and preserves task success. Hosted processing also passes consent, size, TTL and crash fixtures. |
| C — Atharva | Publication projections, authorization, deletion, commit-safe replay and two-client recovery | Manual team discovery first. Pass access matrix, retry/rebuild/restore fixtures and frozen purge targets. At least 95% of online claim updates are visible within five seconds under the declared workload. |
| D — Team | Automatic team reuse on qualified repository/language/environment combinations | Required-assumption checks and conflict suppression pass on every output path; benefit exceeds coordination cost with harm within the frozen limits. Unsupported scopes remain deliberate lookup. |

### Economics and evaluation

Retain the v4 B targets: at least 20% net token reduction on overlapping tasks, less than 10% overhead on unrelated tasks, at least 70% relevance precision, and positive workload-weighted overall savings. These are necessary proposed gates, not sufficient proof of useful or safe reuse. At 10% overlap with equal baseline costs, saving 20% on overlap and adding 9% elsewhere increases total consumption by 6.1%.

Stage 0 chooses A’s primary metric: time or tokens to first correct action. Freeze numeric secondary regression and verification-loss margins, harm limits by severity, minimum exposure, operational budgets and supported workloads. Compare A separately against original-prompt-plus-diff and a structured handoff template. Compare B against the same setup without retrieval and include ordinary repository documentation as an additional practical baseline.

Score failures and timeouts at common limits and retain them in denominators. Define harmful reuse as an exposed decision causing an incorrect action or corrective work. Record severity, event count, exposed attempts and exposure rate; report errors that occur despite an apparently relevant match. A critical security disclosure or destructive harmful-reuse event blocks the pilot pending remediation and new validation, regardless of average savings. Zero observed harm does not establish zero risk.

Split by task family and repository before tuning. Use paired commits, varied arm order, blinded outcome review and separated warm/cold cache results. Count billed/cached input, output, distillation, manual correction time, publication/review effort and local compute. Report workload weights and sensitivity when natural overlap estimates are uncertain. Benefits from handoff cannot conceal losses from team discovery.

Keep 12 tasks × 3 repeats as a pilot, not an assumed release-sized sample. Predeclare 95% interval methods respecting families and repeated runs. Apply each gate to the adverse interval end, including an upper harm bound when no events occur. Collect more held-out evidence when intervals cross boundaries. Passing security fixtures is a scoped test result, not a claim that every disclosure is impossible.

## 11. Acceptance fixtures

| Scope / scenario | Required observation |
|---|---|
| A · Delayed hook after takeover | Source history survives; the old session cannot move the successor pointer. |
| A · Checkpoint 13 arrives after selection of 12 | Initial takeover fails without mutation; refreshed selection can explicitly choose either checkpoint; only one racing successor wins. |
| A · Shared-worktree intervening edit | Preserve source staged/untracked observations and failed test; show current index and working-file differences with unknown attribution where appropriate. |
| A · Concurrent editing | Default workflow offers separate worktrees; shared mode exposes collisions without claiming that holder generations prevent writes. |
| A · Hook dies before writing a gap | Completeness is unknown unless another durable signal proves loss; no false complete label. |
| A · Branch rename, moved worktree, staged/untracked-only edits | Stable identity and distinct state categories; source/destination omissions remain visible. |
| A · Files/index/HEAD change during scan | Bounded retry or unstable/partial label; no fabricated atomic snapshot. |
| A · Unsupported adapter, transcript rotation, stalled worker | Declared fallback works; unavailable observations remain unknown; local handoff needs no server. |
| A · Two offline machines resume one task | Imported lineage does not claim exclusive global ownership or revoke the source machine. |
| A/A2 · Disk full, corruption, migration, old writer | Explicit mutations report failure, optional ingestion stops, incompatible writes are rejected, and documented recovery preserves only what can be recovered. |
| A2 · Artifact with conflicts, symlink escape, binary and exclusions | Import rejects unsafe paths and silent overwrites, preserves staged/unstaged distinctions, and reports unsupported or missing content. |
| B · Unrelated merge, squash, revert, external config drift | Delivery and applicability evolve independently; unchanged symbols do not approve a conclusion. |
| B/D · Required configuration unreadable, changed or expired | Zero automatic index entries/full cards on prompt and mid-session paths; authorized deliberate lookup explains the limitation. |
| B/D · Three contradictory revisions, later resolution, new arrival | Preserve proposals; suppress affected automatic reuse until scoped resolution; reopen when warranted. |
| B · Restart, normal resume, new session, new revision | Attempt spending survives restarts; revisions do not evade budget; correction notices can use their reserved allowance. |
| B2 · Withdrawal before dispatch and restart | No later transmission starts for the revoked generation; re-consent does not revive old jobs. |
| B2 · Withdrawal/deletion during an initiated request | Output is not stored or published under an invalid generation; prior external transmission is reported honestly. |
| B2 · Queue full, oversized payload, expiry after downtime | Bounds hold; writable loss markers and cursor updates are atomic; startup purges before dispatch. |
| B2/C · Timeout after external/server commit | Provider duplicate cost is bounded/reported; server retries produce one logical mutation. |
| C · Operation ID reused with changed payload or expired horizon | Reject without mutation; require reconciliation where the receipt horizon has expired. |
| C · Opposite commit order and dependent operations | Feed cursors never skip a later-committing change; dependencies cannot apply out of order. |
| C · Snapshot rebuild while new writes/access changes occur | Snapshot watermark and replay have no gap; stale access generations invalidate the rebuild. |
| C · Field-only revocation before cursor catch-up | Direct read, MCP, list, title-only search, snippets, counts, export and delayed events disclose no revoked field-derived content. Other viewers retain their authorized projections. |
| C · Revoked membership or unavailable online validation | Cached team display is suppressed; private local handoff remains usable. |
| C · Private evidence behind a public conclusion | References, labels, previews, conflict metadata and derived search obey field visibility. |
| C · Offline stale edit, deleted source, new job/publication ID | Deletion generation fences stale descendants; deleted payloads do not survive in receipts or queued work. |
| C · Expired cursor and backup restore | Rebuild preserves private drafts; serving waits for required deletion/revocation replay. |
| C · Production roles and tenant boundaries | Exercise request, MCP, search, export, live-event and worker paths with actual role privileges. |
| A/B · Synthetic release scoring | Hold A on either baseline regression; hold B on the 6.1% overall-loss example, excessive harm bound or inconclusive benefit interval. |

## 12. First demonstration and decisions before coding

Run the first demonstration with the team server disconnected. Start a task in one qualified adapter, stage an edit, leave an untracked file and capture a failed test. In explicit shared-worktree mode, start an unrelated task in the second adapter, modify and restage the same file, then edit it again. Resume the original task and show both histories, exact selected checkpoint, original failed result, current staged/unstaged differences and any attribution uncertainty. Then show the ordinary concurrent workflow with separate worktrees.

Repeat with a forced scan limit and a capture failure. The renderer must display omissions and unknown completeness without claiming recovery. Compare with both baselines only after the fixtures pass.

Before Stage A, agree the supported adapters/platforms, capture/privacy policy, attempt lifecycle, schema and local operational limits. Before Stage C, agree publication/review roles, deletion scope and retention, commit-safe feed protocol and tested recovery point. Before automatic reuse, freeze applicability procedures, severity limits and the evaluation scorecard.

These decisions bound what Parallax promises: useful local continuity first, traceable and qualified decision reuse second, and team automation only after access and recovery behavior are demonstrated.

## Implementation references

- [Git worktree semantics](https://git-scm.com/docs/git-worktree): worktree-specific state and shared repository behavior.
- [SQLite WAL](https://sqlite.org/wal.html): concurrency, same-host requirements and checkpoint behavior.
- [PostgreSQL row security](https://www.postgresql.org/docs/current/ddl-rowsecurity.html): role bypass behavior and policy semantics. Pin documentation to the deployed database version during implementation.
