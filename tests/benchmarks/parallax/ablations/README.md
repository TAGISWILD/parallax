# P5 ablation accounting (preliminary)

> Public release: install `parallaxio` (command: `parallax`). See [getting started](../../../../docs/getting-started.md) and [release status](../../../../docs/release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

Run `PARALLAX=1 parallax distill ablation-report observations.json
--training-repository TRAIN_REPO` after collecting actual reviewed measurements.
No model runs, downloads, vector index builds or automatic feature enablement occur
in this command. An empty/fabricated report is never a substitute for the experiment.

Each task/cache needs four arms: `no_retrieval`, `retrieval` (P4 lexical),
`distilled_drafts` (increment over lexical), and `vectors` (increment over the prior
arm). The first two names match Dhruv's candidate P3 tooling in
[PR #11](https://github.com/TAGISWILD/parallax/pull/11). That PR currently schedules
A/B baselines, not these extra B2 arms; coordinate the extension before running.

Required JSON row fields: `task_id`, `repository`, `family`, `split` (`held_out`),
`arm`, `success` (verified boolean), `benefit_usd`, `local_compute_usd`, `review_usd`,
`model_usd`, `distillation_tokens`, `cache` (`warm`/`cold`), `arm_order` (all four arms,
rotated across tasks), and `blinded_review` (`true`). All economic values must be
finite, nonnegative **measurements or explicitly agreed valuations**, in the same
USD units. Local compute has an economic cost even without provider billing.
Record ambiguous/duplicate model work and human review in those measurements.
The command validates values; it cannot independently certify their origin.

The report compares incremental net economic value and task success, separates
warm/cold cache, checks complete pairs and training-repository separation, and uses
seeded percentile task bootstrap intervals. Twenty pairs alone are not sufficient
release evidence. It does not infer family/repository-cluster intervals, workload
weights, harm-by-severity bounds, relevance/exposure, token prices or approval of
the scorecard. `evidence_supports_addition` is a preliminary accounting signal;
`default_enabled` is always false and `gate` stays pending.

Dhruv's PR #11 supplies candidate blinded measurement/scoring tools, but its
consented pilot inventory and scorecard freeze are still open. Do not overwrite or
weaken its family-cluster scoring. Integration must preserve its inventory/commit/
scorecard digests, exact versions, failed-attempt accounting and adverse-end gates.
Once approved, join P3 evidence to these arms with measured local compute/review
costs; do not substitute synthetic unit-test rows for held-out data. Actual P4,
local distilled-card and PRISM-vector runs remain pending the CardStore integration
and frozen P3 inputs. M2 is not recorded or claimed here.
