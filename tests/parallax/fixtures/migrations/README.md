# Migration lineage fixtures

> Public release: install `parallaxio` (command: `parallax`). See [getting started](../../../../docs/getting-started.md) and [release status](../../../../docs/release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

`006_working_notes_pr21.sql` is the real PR #21 schema from
`940b253b41163756a2c5f00cac07fef686952249`. Upgrade tests apply it after v5,
insert a working note with foreign keys enabled, and verify note preservation
and the new tables after opening with this branch.

The two `*_pr22_legacy.sql` fixtures are from PR #22 at `a530cce`. They
represent its incompatible experimental v6/v7 lineage. Tests assert refusal
before any version relabeling or working-note table creation. No original
user database is used or reset.
