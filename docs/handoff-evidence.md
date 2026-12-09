# Handoff evidence: brief and search

After a session accepts a continuation, it can read the evidence Parallax had
committed for that handoff: recorded edits and test outcomes, the saved
understanding, and what is unknown. Retrieval is read-only and never changes who
holds the task.

Status: local pilot. Safety cases are tested; whether it makes a successor faster
or more correct **has not been measured**.

## Use

| MCP tool | CLI |
|---|---|
| `parallax_handoff_brief(workspace, handoff_id)` | `parallax understanding brief --handoff ID` |
| `parallax_handoff_search(workspace, handoff_id, query, limit)` | `parallax understanding search --handoff ID --query TEXT [--limit N]` |

`handoff_id` comes from `parallax_continue_accept` (and from `parallax resume`, on
stderr). Both entry points use one service and emit the same JSON.

Recorded actions and test results need their own approval. The sharing consent
given in `parallax setup` covers understanding and reasoning only, and is not
widened. Either answer the in-app form, or run once per app version:

```
parallax understanding approve --evidence --adapter codex --provider openai --version VERSION
```

The CLI follows `parallax resume`: approvals from `delivery.toml` for the `cli`
point, plus any `--allow-field` given on the command.

Demo: `python scripts/handoff_evidence_demo.py`.

## Boundary

A handoff pins the selected checkpoint and the ancestry that commit-time ownership
proves: that checkpoint's holding period up to it, then each earlier handoff's
selected checkpoint and holding period. Wall-clock order is never used. Later work,
late writers and the successor's own work stay out, and the response is labelled
`newer_work_not_included` when the task has moved on. If ownership cannot be proven,
only the selected checkpoint is used and the response says `ancestry_unproven`.

From inside the boundary:

- actions of those checkpoints;
- the newest non-withdrawn understanding revision carried by one of them (older and
  later revisions are not searched);
- the stored observation of the nearest checkpoint that has one. Nothing is scanned.

## Access

Each request requires the worktree that accepted the handoff, with that task still
selected. Over MCP it also requires the accepting app session. Approvals, source and
destination exclusions and withdrawal are checked before ranking and again before
delivery; a change discards the result and retries once.

## Source references

`checkpoint:<id>#actions[<n>]` and `understanding:<id>#<field path>`. A reference
names a record and grants no access; `HandoffEvidence.resolve` repeats every check.
It is not exposed as a tool. An author's citation is separate and is marked
`resolved` (a checkpoint inside the boundary), `unverified` (a path, command, test,
commit or event written as text) or `unavailable`.

## Responses

`status` is `ok`, `empty` (a finished search found nothing), `unavailable`,
`handoff_required` or `context_changed`. `search_incomplete` means the scan limit
(250 records, 2 MiB) was reached or a source could not be verified: an empty result
then proves nothing. `budget_truncated` means whole units did not fit in 4 KiB.

## Limitations

- **Working notes are never included.** `working_note` has no checkpoint reference,
  so a note's place relative to the boundary cannot be proven. The smallest fix is a
  contract change: a nullable `checkpoint_id` on `working_note`, set in the note's
  write transaction. It needs review and a migration, and old notes would stay out.
- The request revision **at acceptance** is not stored on a handoff. Responses give
  the selected checkpoint's revision and label `request_changed` against the current
  one.
- Hosts without a stable session identifier are bound to one MCP connection. After a
  restart they get `handoff_required`.
- Only hook capture records actions. Command text and error output are not stored,
  so search finds test paths, programs, outcomes and the author's words, not error
  messages that nobody wrote down.
- Matching is exact words and identifier parts. Paraphrases miss.
- Exclusions match inside text, as in all Parallax delivery, so they over-hide: the
  default `**/id_*` also hides evidence that merely contains `id_`.
- The brief cannot know what the consumer already holds, so it may repeat the
  proposed check and doubts that the continuation response showed.
- A bounded scan gives no timing or completeness guarantee about hidden records.

## Evaluation: not done

`tests/benchmarks/parallax/evidence_arms.py` renders the three inputs of the planned
comparison (handoff alone, plus brief, plus brief and a search tool note) from an
accepted handoff. It runs no agent and records no result.

The paired comparison (handoff alone, plus brief, plus brief and search) has not
been run. `tests/benchmarks/parallax` schedules fixed arm sets and a frozen
scorecard, has no arm set for this comparison, and needs a consented task inventory
of at least twelve tasks across three repositories. Adding the arms changes a shared
scorecard and needs its owners' agreement.
