# Handoff evidence: brief and search

> Public release: install `parallaxio` (command: `parallax`). See [getting started](getting-started.md) and [release status](release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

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
- working notes anchored inside the boundary (below);
- the stored observation of the nearest checkpoint that has one. Nothing is scanned.

### Working notes

Contract v15 records, inside each note's own write transaction, the note's session's
latest checkpoint and the task's holder at that moment. A note is eligible when that
checkpoint is inside the boundary and the note's session held the task then. A note
written later by a displaced session names the new holder and is left out, as are the
successor's own notes, notes without a session and notes written before v15.

A note says where it stands: `before_selected_checkpoint` (a later checkpoint of its
session exists inside the boundary) or `after_selected_checkpoint` (it was written
after the selected checkpoint was captured and may describe work that state lacks).
Notes are free text and need the `notes` approval, which `--evidence` includes.
A note longer than the remaining 4 KiB is omitted whole.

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

- **Notes written before contract v15 are never included.** Before v15 a note carried
  no checkpoint reference, so its place relative to the boundary could not be proven
  and timestamps do not prove order. Those rows keep NULL anchors and stay out.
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
