# Recording and requalifying adapter versions

> Public release: install `parallaxio` (command: `parallax`). See [getting started](../../../../docs/getting-started.md) and [release status](../../../../docs/release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

## Windows evidence, 2026-12-05

| Host | Demonstrated on this build | Remaining uncertainty |
|---|---|---|
| Claude Code 2.1.247 | Session start, prompt, Write edit, TaskCreate and TaskCreated, failed Bash command, ordinary stop and session end, PreCompact, and StopFailure with the structured `rate_limit` value. | The adapter normalizes TaskCreate as a completed tool. Full plan capture and successful command completion remain unverified. |
| Codex CLI 0.141.0 | Session start, prompt, post-tool plan update, and ordinary stop. | Shell and patch attempts produced no post-tool record in these runs. Submitting `/compact` through the noninteractive CLI acted as a prompt. |

The installed host binaries ran in a disposable Windows Git repository with synthetic input. A loopback service supplied scripted tool requests and an HTTP 429 for the rate scenario. The disconnected scenario used a refused local connection. The kill scenario terminated the host after the prompt hook; interrupt sent a Windows console break. Only Claude emitted SessionEnd on console break. File order describes recorder append order for that run. No durable host event sequence, general shutdown guarantee or payload ceiling has been established.

For delivery, each recorder also emitted a distinct synthetic context marker at session start and prompt submission. The loopback receiver saw both markers on each host. The receiver observations sit alongside the corresponding `delivery.jsonl`. Exact-version directories contain the captured evidence. Unmeasured hook capabilities default to `unknown` in the runtime manifest. The platform support decision D2 remains open.

The `hook_catalog.jsonl` scenarios used the vendor hook lists to configure scratch registrations. A registration alone establishes no capability. The pinned host's observed events are the evidence used by the manifests. [Claude hook catalog](https://code.claude.com/docs/en/hooks) · [Codex hook catalog](https://developers.openai.com/codex/hooks/)

## Requalification

Use a scratch Git repo with invented task content. Record the full CLI version and platform alongside the run. Configure each hook documented for that version to execute the absolute path to `python tests/benchmarks/parallax/recorder.py`. Use an absolute Python executable and script path in the actual hook configuration. If the host supplies the hook name separately, pass it as the first argument. Set `PARALLAX_RECORD_FILE` to an absolute file in a private directory outside the checkout. Start a fresh JSONL per scenario. Raw stdin may contain credentials or file contents.

1. Exercise session start, prompt, tool use, file edit, plan update, test command, normal stop, compaction, session end, user interrupt, process kill, and a real or explicitly labeled simulated rate limit. Test context delivery separately on the exact build. Keep an operator log of the action, host exit outcome, and observed hook sequence, including when no hook fired. The recorder sees only invoked hooks. Its exit-code field copies the incoming top-level value when present.
2. From the project root, run `python tests/benchmarks/parallax/sanitize.py RAW DEST`, where `DEST` is `tests/parallax/fixtures/adapters/<adapter>/<exact-version>/<scenario>.jsonl`. Create the version directory first. Check each result against the private source for preserved event order, identifier relationships, outcomes, and relevant tool semantics. Unknown fields and free text receive scenario-local aliases. Extend the sanitizer and its tests when a newly observed shape needs special handling.
3. Import `replay` from `tests.parallax.fixtures` and call `replay(adapter, version, scenario)` to normalize the sanitized sequence offline with a deterministic clock. Assert expected events for the recorded case. The existing single-event JSON fixtures are provisional regression examples.
4. Write a `manifest.toml` matching `CapabilityManifest` for the exact version. Reference the reviewed recordings, list omissions, and retain `unknown` for unverified behavior. Record the approved pin in D1 and coordinate the runtime manifest and exact-version match with P1 before enabling capture or delivery. Repeat qualification for each new version.

## Local macOS recordings (5 December 2026)

- Codex CLI 0.161.0: real `exec` run emitted session start, prompt,
  `apply_patch`, Bash and stop. Bash returned plain text without a structured
  exit code; command outcome remains UNKNOWN. `update_plan` was unavailable.
- Claude Code 2.1.317: real print-mode runs emitted session start, prompt,
  Write, Bash, PostToolUseFailure, stop and session end. A failed-login run
  emitted StopFailure with authentication_failed; this is not a rate-limit test.
- Both runs used a disposable Git repository and invented content. Sanitized
  recordings and exact-version manifests are stored in the version directories.
  Delivery injection, plans, compaction, forced shutdown, other platforms and
  complete coverage are unverified. Earlier Windows manifests remain unchanged.

`scripts/parallax_local_hook.py ADAPTER EVENT` is a capture-only local bridge.
Invoke it with an absolute Python interpreter and `PARALLAX_HOST_BINARY` pointing
  to the actual host executable. It detects the installed version every time,
  refuses unrecorded versions and never enables cards, distillation or sync.
  It uses the normal flag resolver, honoring project/user opt-outs and requiring
  explicit opt-in. It refuses every payload version that disagrees with the
  probed executable.
  Register and select a task with the CLI before expecting capture.
