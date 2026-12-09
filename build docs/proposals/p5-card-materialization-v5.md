# P5 S06: atomic derived CardStore drafts (contract v5 proposal)

> Public release: install `parallaxio` (command: `parallax`). See [getting started](../../docs/getting-started.md) and [release status](../../docs/release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

Status: proposed; requires three-owner contract review before merge.

## Problem

P5 stages proposals outside CardStore. Calling `create` and `revise` separately
cannot atomically preserve job authority or undo every descendant on suppression.
Editorial quarantine alone is insufficient: it is liftable and retains content.

## Proposed contract

See `../01-contracts.md`, contract v5 section, and the public method docstring in
`parallax/contracts/cards.py`. `005_distilled_cards.sql` provides:

- One immutable, body-free job/card/original-revision link and an input digest
  staged with output. Original job fields remain the source/consent authority.
- One transaction for checked staged body/digest, live fences, draft creation,
  quarantine, search index and origin. No arbitrary question, caller-provided
  repository, callback or SQLite connection is accepted by the public API.
- Whole-card logical purge on discard, covering every human or model revision.
  Receipts prevent re-materialization after purge and retain delivery budgets.
- Conflict purge markers distinguish dissolved sets from surviving contradictions
  requiring re-review. Scope text and invalid resolutions are removed.
- Read/search guards for expired or invalid origins before lazy TTL cleanup runs.

v4 staged proposals without an input digest remain inspectable but cannot be
materialized. The worker records new digests only after contract v5 is available.
No evidence, approval, applicability or publication is inferred from model output.

## Lifetime and review decisions

Materialization does not reset capture TTL. All descendants remain subject to
expiry, provider withdrawal and source suppression, even after human edits. This
is a deliberately conservative proposal preserving existing P5 behavior; a durable
adoption exemption must be explicitly designed and reviewed separately. Manual
copying into an independent card is outside automatic lineage guarantees.

Logical purge does not claim physical database/FTS/WAL secure erasure or recall of
backups, exports, publications or previously displayed text. Later P6 publication
must consume the origin fence rather than use a cached card as authority.

## Verification and delivery

Contract tests cover live foreign keys, source/consent discard routes, three
revisions with evidence/assumptions/anchors, preserved token/entry spending,
immutable receipts, rollback and the complete FK dependency inventory. Feature
coverage must add concurrent materialize/suppress/withdraw, duplicate calls,
partial-write/crash rollback, current source policy changes, legacy digests,
expiry, wrong source identities and stale-object read/delivery paths.

Ship the contract PR separately from P4/P5 implementation. The feature PR stacks
on the contract and remains blocked from merge until all three owners approve
and the contract lands. Keep distillation and automatic reuse off by default.
