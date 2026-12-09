# Pilot task intake

> Public release: install `parallaxio` (command: `parallax`). See [getting started](../../../../docs/getting-started.md) and [release status](../../../../docs/release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

Supply a JSON array of at least twelve consented recent tasks across PRISM, Tandem and a third repository. Each record has a unique `id`, `repository`, full starting `commit`, `family`, `size`, original `prompt`, executable `verification` command, `expected` outcome, and a `consent_ref` to an actual permission record. Record naturally occurring `switch` and `overlap` as booleans. Unknown occurrences require follow-up before inclusion. Keep sensitive task material in the team's approved storage.

Assign each record to a `split` of `development` or `heldout` before tuning. Reserve whole repositories and whole task families. Select connected groups when a family occurs in multiple repositories. Collect additional tasks if the held-out cohort lacks enough independent families or examples in either overlap stratum. Record selection dates, the source workload and frequency estimates with the pilot inventory.
