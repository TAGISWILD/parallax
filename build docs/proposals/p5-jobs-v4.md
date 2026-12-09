# P5 contract v4 proposal for three-owner review

> Public release: install `parallaxio` (command: `parallax`). See [getting started](../../docs/getting-started.md) and [release status](../../docs/release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

Author: Atharva. This is proposed content, not an approved migration or release gate.

`003_cards.sql` is already in the merged v3 contract. P5 therefore adds
`004_jobs.sql`, updates the packaged schema registry and migration list, and bumps
`CONTRACT_VERSION` to 4. The existing migration runner uses one explicit exclusive
transaction and lock; it must apply this once and reject older v3 writers afterward.

Review this contract independently from `parallax/distill/` feature code. Required
reviewers are all three owners. Proposed files: `parallax/contracts/__init__.py`,
`parallax/contracts/schema/{__init__.py,004_jobs.sql}`, `parallax/store/migrate.py`,
the version assertions in `tests/parallax/unit/contracts/`, and the v3 upgrade/old
writer tests. The local feature worktree currently contains both sets for integration
verification; they must be split before PR submission.

Tables and invariants:

- `consent_generation`: named provider/model, positive monotonically allocated
  generation, allowed payload classes, grant/withdraw times. At most one active
  generation per provider. Re-consent withdraws the previous generation and erases
  its job/proposal payloads; old jobs are never revived.
- `hosted_job`: historical contract name retained for compatibility, although D16(b)
  permits only local transports. Exact provider/consent, source session/checkpoint
  and deletion generation, binary payload <=8 KiB, source-capture-based expiry (untraceable outcomes refused), state and
  bounded attempt count. A trigger rejects a checkpoint/session mismatch on insert;
  source session/checkpoint/deletion generation and provider/consent generation are
  immutable afterward, including after withdrawal and re-consent.
- `distill_cursor`: monotonic checkpoint sequence per provider/session. Admission or
  a payload-free loss marker and cursor advancement commit in the same transaction.
  Callers must process checkpoints in order rather than silently skip a range.
- `job_loss_marker`: identifiers, enumerated reason and time only; no rejected text.
  SQL constrains insert/update reasons to `no_consent`, `source_suppressed`,
  `capture_time_unavailable`, `expired_at_admission`, `queue_full` and
  `minimisation_failed`.
- `dispatch_attempt`: initiated/finished times, outcome, request/response byte counts,
  duplicate-cost possibility. No model payload or raw error is logged.
- `distill_source_generation`: P5 source suppression fence per session. All writers
  must use the same dispatch-boundary lock before changing consent/source state.
  P6 must coordinate this with its future source-content deletion transaction; the
  current API suppresses only P5 derivatives and never claims to purge P1 history.
- `distill_draft`: bounded, quarantined response keyed to the original job. Reads
  recheck exact consent/source/TTL. Withdrawal, source suppression and expiry purge
  its body. These are not CardStore revisions and cannot participate in retrieval.

The dispatcher records its attempt and releases the SQL transaction before the
transport starts. Its short inter-process boundary lock spans authorization and
request initiation; response waiting is outside that lock. A different worker lease
prevents active requests from being mistaken for crashed work. On recovery,
initiated attempts become ambiguous and retries remain bounded at two.

## S06 integration required before reusable cards

A public CardStore operation must atomically create the DISTILLED/DRAFT revision,
record its originating job/session/deletion generation, and finish the job under the
same ledger transaction. Source deletion and consent policy need a reviewed rule
for suppressing/purging materialized revisions and all recorded descendants before
any read/retrieval/cache can expose them. Crashes must not leave an unlinked orphan
card that escapes deletion. Retrying must return the same derivative rather than
creating duplicates. Existing `create`/`revise` each own a transaction and provide no
job/deletion link, so composing them is insufficient. No private P4/P1 API or raw card
SQL is used to bypass this missing public contract.

Until that operation and deletion policy are reviewed, P5 stops at quarantined
proposals. Evidence refs are restricted to the actual admitted checkpoint; model
text remains unverified. No conclusion, approval or publication is automated.
