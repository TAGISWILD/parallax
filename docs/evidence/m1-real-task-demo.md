# M1 real-task demonstration: Codex to Claude Code

Evidence for issue [#33](https://github.com/TAGISWILD/parallax/issues/33). **This is one real run of one small synthetic task. It is evidence that the cross-app handoff works end to end on this machine. It is not the held-out evaluation, it passes no gate, and it says nothing about how often the handoff helps.**

| | |
|---|---|
| Product commit tested | `ae72107f45ce4a87010755a75a92d406ba61d0e6` (`main`). The pull request adds only tests and documents, so the product code under test is that commit. |
| Harness commit | `346ba106e5821f76091bf8d7cbae3d089b1548cb`, working tree clean (`parallax_tree_dirty: false` in the record) |
| Run time | 2026-12-09, about 21:55 to 22:02 UTC |
| Machine | Windows 11, Python 3.14.4, Node v24.14.1 |
| Agent A | Codex CLI `0.162.1`, model `gpt-6.1-sol` (the account's default model was not available), `workspace-write` sandbox, approval policy `never`, Parallax tools auto-approved because nobody is there to approve in headless mode |
| Agent B | Claude Code `2.1.337`, model `claude-sonnet-5-5`, headless (`claude -p`), only `mcp__parallax__*`, file tools, `Bash(node *)` and `Bash(git *)` allowed |
| Agent C | A third, fresh Claude Code conversation restricted to Parallax tools, to read the result back |
| Task | Fix a paging bug in a 4-file Node project so `node test.js` passes. Two interacting defects: `decode()` returns a string, and the next cursor encodes the last index instead of the next one. |
| Records | [`m1-real-task-demo-record.json`](m1-real-task-demo-record.json) (live run, sanitized), [`m1-protocol-checks.json`](m1-protocol-checks.json) (deterministic cases). Raw app transcripts were not committed. |

## How to reproduce

From the repository root, in a virtual environment with `pip install -e ".[dev]"`, with `codex` and `claude` signed in and `node` and `git` on PATH:

```text
python tests/benchmarks/parallax/real_task_demo.py all --out OUT --root EMPTY_DIR
python tests/benchmarks/parallax/baseline_pilot.py --out PILOT_OUT --root EMPTY_DIR2   # optional, see m1-baseline-pilot.md
```

`protocol` runs only the deterministic cases (no model, seconds); they also run in the test suite as `tests/benchmarks/parallax/test_real_task_demo.py`. `live` runs only the app-to-app task and spends model tokens.

**Isolation.** All state lives under `--root`: a throwaway Git repository and a private `PARALLAX_HOME`. `PARALLAX_HOME`, `PARALLAX_WORKSPACE` and `PARALLAX` are set only in the environment of the Parallax MCP server the apps are pointed at, through `-c mcp_servers.parallax...` for Codex and `--mcp-config ... --strict-mcp-config` for Claude. The apps keep their own existing sign-in; no authentication file was read, copied or written, and the real Parallax store was not touched. `parallax setup` was not run. The sharing consent file in the sandbox store (`understanding-consent.toml`, adapters `codex` and `claude_code`) was written by the harness in the format `parallax setup` writes. The in-app approval form was therefore not what allowed the takeover in the live run; it is covered separately below with a stand-in client.

## Live run: what each app did

All three conversations were headless and given scripted prompts (`PROMPT_A`, `PROMPT_B`, `PROMPT_C` in `real_task_demo.py`). The prompts instruct A to make exactly one attempt and then stop. The failed approach below was therefore requested, not spontaneous.

**Agent A (Codex), 81.8 s.** Ran `parallax_task_start`, ran `node test.js` (failed), read the code, tried one fix (`Number(cursor.decode(cur))`; the test still failed on the second page), tried `git checkout lib/paginate.js` (refused, see "What went wrong") and reverted by patch, verified a clean tree, then called `parallax_understanding_save` once and stopped. Parallax calls: `parallax_task_start`, `parallax_status`, `parallax_understanding_save`. The saved revision 1 (generation 0) recorded:

- a **failed approach** with its outcome (the single `Number()` attempt, second page 9..18 against 10..19, reverted);
- a **rejected approach** with a reason (numeric conversion as the whole fix);
- three **uncertainties** (what happens when the limit is omitted although `DEFAULT_LIMIT` reads 10; behaviour for zero, negative or invalid limits and malformed cursors; the terminal page not being reached);
- a hypothesis for the full fix, and a next action and next verification.

**Driver, between A's save and B's accept.** Landed a commit changing `DEFAULT_LIMIT` from 10 to 20 in `lib/config.js` (`2e7757d2736c...`). A had written the value 10 down as something it read. This is the stale-checkpoint case.

**Agent B (Claude Code), 30.5 s, 10 turns.** Parallax calls in order: `parallax_status`, `parallax_continue_preview`, `parallax_continue_accept`, `parallax_understanding_save`.

- The preview showed revision 1 by `codex` with labels `code_moved` and `unsummarized_activity:1_checkpoints`, and its change impact listed `Unmapped changed file: lib/config.js`.
- B passed the preview's `selection_token` to `parallax_continue_accept` unchanged (checked against the raw transcript: the token in the accept call equals the preview's).
- The accept returned `took_over: true`, handoff `01a25cd1-daa6-7118-99f8-e1f990f457a8`, holder generation 1, labels `written_by_previous_holder`, `code_moved`, `unsummarized_activity:1_checkpoints`.
- B then checked the changed code: `git log --oneline; git status --short; git diff; cat lib/*.js test.js; node test.js`. It found the new commit and recorded the handed-over claim "DEFAULT_LIMIT = 10" as **out of date** (repository now 20; the tests pass limit 10 explicitly so they are unaffected), and recorded the other claims as verified against the repository. B also noted the working tree was clean at takeover.
- B fixed `lib/paginate.js` (3 lines: `Number()` around the decoded start, and the cursor encodes the exclusive end), ran `node test.js` (`all tests passed`), ran extra ad hoc checks (empty input, exact multiple of the page size), and saved revision 2 (generation 1) with its verified, out-of-date and still-uncertain claims.
- Outcome: `node test.js` exits 0 in the sandbox after B (it exited 1 before, and after A).

**Agent C (fresh conversation), 8.4 s.** Parallax tools only: `parallax_status`, `parallax_understanding_read`. It correctly reported that a different Claude Code session held the task at generation 1, repeated the verified and out-of-date claims, and said it had not re-run the tests itself.

`parallax handoff show` after the run labels the handoff `unqualified_adapter`, `unknown_completeness` and `incomplete_handoff`, and states that the inherited adapter versions were not qualified by the source manifest. That is the product being honest about the version problem described below.

### Measured cost

Codex reports token counts only; Claude Code also reports a dollar figure. Token categories are those reported by each CLI and are not comparable across the two.

| Agent | Wall time | Input (cached part) | Output | Cost | Turns |
|---|---|---|---|---|---|
| A, Codex | 81.8 s | 191,732 (177,152 cached) | 2,027 (117 reasoning) | not reported | not reported |
| B, Claude Code | 30.5 s | 18 uncached, 30,439 cache write, 387,831 cache read | 2,975 | $0.1903 | 10 |
| C, Claude Code | 8.4 s | 8 uncached, 18,526 cache write, 116,661 cache read | 471 | $0.0905 | 4 |

Whole script, including the driver's checks: 125.3 s. A first run of the same flow on the same code with the harness still uncommitted gave the same outcome (B passed, B cost $0.1851, A took 105.8 s). Only the committed run is the recorded evidence.

### What went wrong or is not shown

- **A could not use `git checkout`.** Codex's `workspace-write` sandbox refused to create `.git/index.lock`; A reverted its edit with a patch instead and verified a clean diff. Parallax was not involved.
- **B's first write was refused.** Claude Code's default permission mode asked about a shell heredoc write (`Output redirection ... needs approval`), which cannot be answered headless; B switched to the `Edit` tool. Two of B's nine tool calls are counted as errors by the harness: this refusal and the first `node test.js`, which exits 1 because the test fails.
- **Neither app version is a qualified pin.** The scorecard and decision D1 pin Claude Code 2.1.247 and Codex 0.141.0. Installed were 2.1.337 and 0.162.1. The handoff says so (`unqualified_adapter`). Coverage is `unknown` for the same reason. v5 §2 requires re-qualification of a new adapter version before its paths are relied on. The MCP save, preview and accept path used here does not depend on hooks, but nothing in this run qualifies these versions.
- **The in-app approval form was not used in the live run.** Consent came from the consent file. The form's accept, decline and unticked outcomes are exercised only with the harness's stand-in client (cases N2 to N3 below). No claim is made about how the real apps render the form.
- **Single attempt.** Nothing here measures reliability. The task is tiny, and the prompts shaped the behaviour.
- **A summary field of the saved record is misleading.** In `b_final_save`, the field `error_code` holds the save result's `code` object (branch and head), not an error. `is_error` is `false`. The harness copies a field of that name from every tool result.
- **Record sanitizing.** The sandbox path was scrubbed from the committed JSON after the run, because the harness at `346ba10` missed paths inside doubly escaped strings. The next commit fixes the harness. No values were changed.

## Deterministic cases (no model)

Run through the real MCP server and a stand-in client. All 11 passed on `346ba10` (`protocol-checks.json`). They run in the test suite.

| Case | What it shows |
|---|---|
| N1 approval absent | A client with no recorded consent and no way to show a form gets `content_preview: null` and an omission reason; `parallax_continue_accept` returns `not_approved`; holder and generation are unchanged. |
| N2 approval declined | The in-app form is shown; declining gives `not_approved`, no understanding text in the reply, generation still 0. |
| N2b form not ticked | Submitting the form without ticking share is treated as a refusal. |
| N3 approval accepted | Ticking share allows the takeover; generation becomes 1. |
| N4 wrong and stale IDs | Garbage, foreign-task and malformed selection tokens, and a token that went stale because the author saved a newer revision after the preview, are all refused with `changed_since_preview`; nothing is taken over. |
| N5 | A fresh preview's token is accepted. A brief for a made-up handoff ID returns `handoff_required` and no evidence. |
| O1 ownership change | Generation 0 to 1. The old holder's late save is refused (`stale_not_holder`) and stored nowhere. The new holder's save is stored at generation 1. |
| O2 hand back | The first holder takes the task back (generation 2); the second holder's late save is then refused. |
| S1 stale checkpoint | A commit made after the save yields `code_moved` in the preview and after acceptance, with the HEAD recorded at save time and a change-impact note naming the changed file. |
| S2 request changed | Amending the task request after the save adds `request_changed:1->2`. |
| P1 privacy | A save whose claims name `.env`, `secrets/prod/token.txt` or `config/id_rsa` has exactly those fields withheld at save (`claims[1].text`, `claims[2].text`, `uncertainties[0]`). A canary string placed only in those fields never appears in the preview, accept, read, brief, search or in the stored history. The ordinary identifier `valid_cursor` in another field is delivered. |

## Limits of this evidence

- One task, one successful run, two apps, one machine. No variance, no failures sampled.
- The task, the interruption and the stale value are synthetic and simple. The driver, not chance, caused the code move.
- It does not show that Parallax makes a successor faster or more correct. That needs the held-out comparison against `prompt_diff` and `human_handoff` ([scorecard checklist](scorecard-freeze-checklist.md)). The small synthetic pilot is in [m1-baseline-pilot.md](m1-baseline-pilot.md).
- v5 §12 asks for a demonstration with staged edits, an untracked file, a captured failed test, a shared-worktree second adapter, forced scan limits and capture failure. This run did none of that; it used a different, MCP-based handoff. Existing scripted tests cover parts of §12 (`test_v5_s12_demo.py`), and they are not live-app evidence.
