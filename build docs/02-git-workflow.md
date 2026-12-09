# Git workflow for Parallax

> Public release: install `parallaxio` (command: `parallax`). See [getting started](../docs/getting-started.md) and [release status](../docs/release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

Goal: three people, each driving one or more coding agents, merge into one repo every day with almost no conflicts.

The short version:

1. **Trunk-based.** Everything merges to `main` through small pull requests. No long-lived phase branches.
2. **One slice = one branch = one PR.** Every phase doc lists its slices; each is sized to one reviewable PR.
3. **One agent = one worktree.** Never run two agents in the same checkout. (This is v5's own §4 rule, applied to ourselves.)
4. **Own your paths.** Each phase owns directories (see the phase doc and `CODEOWNERS`). Shared files change only in tiny, fast PRs.
5. **Contracts change only through a `contracts/` PR** approved by all three.
6. **Off by default.** Parallax code on `main` is inert unless `PARALLAX=1` or `[tool.prism] parallax = true`, so unfinished work never reaches PRISM users.

---

## 1. Repositories and branches

| Repo | Default branch | Who merges there |
|---|---|---|
| `prism` | `main` (protected) | All phases (client side) |
| `tandem-core` | its existing default (protected) | P6 (server side) |

Branch names:

```
p1/s03-sqlite-store        phase/slice-short-name
p6/s07-feed-lock
contracts/add-card-tables  any change under parallax/contracts/
plan/p4-update-slices      docs-only changes to docs/parallax/
fix/p2-render-unicode      a fix after the slice merged
```

Tags:

```
parallax-m0     contracts frozen
parallax-m1     local handoff gate passed (and so on per milestone)
parallax-v0.1.0a1  first installable pre-release, cut from a milestone tag
```

## 2. One-time setup (each teammate)

```bash
git clone git@github.com:Aashutosh-Mahajan/prism.git
cd prism
git config pull.rebase true
git config rebase.autoStash true
git config rerere.enabled true          # remembers conflict resolutions
git config fetch.prune true
python -m pip install -e ".[dev]"
```

## 3. Daily loop with worktrees

Each slice gets its own worktree next to the main checkout. Each coding agent runs inside exactly one worktree.

```bash
# start a slice
git fetch origin
git worktree add ../prism-p1-s03 -b p1/s03-sqlite-store origin/main
cd ../prism-p1-s03
# … agent works here; commit small steps …
git fetch origin && git rebase origin/main      # at least once a day, and before opening the PR
ruff check prism parallax tests && ruff format --check prism parallax tests && mypy && python -m pytest tests/parallax -q
git push -u origin p1/s03-sqlite-store
gh pr create --fill --label p1
# after merge
cd ../prism && git worktree remove ../prism-p1-s03 && git branch -D p1/s03-sqlite-store
```

Running two slices at once (for example two agents) means two worktrees. If the second slice depends on the first, branch it from the first slice's branch and rebase onto `origin/main` after the first merges (`git rebase --onto origin/main p1/s03-sqlite-store`).

## 4. Pull requests

- **Size.** Aim for under 400 changed lines excluding fixtures and generated files. Split anything bigger.
- **Title.** Conventional Commits with the phase as scope: `feat(p1): sqlite LedgerStore passes contract suite`.
- **Body.** Use the existing `.github/PULL_REQUEST_TEMPLATE.md`, which now has a Parallax section: slice ID, fixtures added, contract impact (usually "none"), flag state.
- **Checks required to merge:** lint (`ruff check`, `ruff format --check`), `mypy`, `pytest` with the network blocked, and the Parallax contract suite.
- **Review.** One approval from a teammate. Contracts PRs need all three. The author merges.
- **Merge method:** squash merge. One slice becomes one commit on `main`, which keeps history readable and makes reverting a slice a single `git revert`.
- **Update the phase doc in the same PR.** Tick the slice in the phase doc's checklist, so the doc stays the live status for both humans and agents.

## 5. Changing contracts

`parallax/contracts/` and `docs/parallax/01-contracts.md` are shared. To change them:

1. Open a branch `contracts/<what>` containing **only** the contract change, the migration (if any), the updated contract tests, and the doc update. Bump `CONTRACT_VERSION`.
2. Label it `contracts` and request review from all three owners.
3. Merge it before the feature PR that needs it. The feature PR then rebases onto `main`.

Additive changes (a new optional field, a new table for your own phase) are quick to approve. Breaking changes need a call.

## 6. Hotspot files

These files are touched by more than one phase. Change them in small PRs that merge the same day.

| File | Primary owner | Rule |
|---|---|---|
| `pyproject.toml` | P0, then whoever needs a dependency | One dependency per PR; say why in the PR |
| `prism/hooks/runner.py`, `prism/hooks/entry.py` | P1 | Others ask P1; Parallax calls stay behind the enable flag and inside `_run_bounded` |
| `prism/integrations/*.py` | P1 | Same |
| `parallax/cli.py` | P2 | Other phases add subcommands in their own module (`parallax/cards/cli.py`) and register with one line in `cli.py` |
| `tests/parallax/acceptance/conftest.py` | P3 | Shared fixtures; additive changes only |
| `.github/workflows/ci.yml` | P3 | Coordinate before adding jobs |

## 7. Feature flags

```toml
# pyproject.toml of the repo being worked on, or ~/.config/prism/config.toml
[tool.prism]
parallax = true                 # master switch (default false)
parallax_capture = true         # P1 hook capture
parallax_cards = false          # P4 automatic card delivery
parallax_distill = false        # P5 local-only distillation (also needs scoped consent)
parallax_sync = false           # P6 team sync
```

`PARALLAX=1` and `PARALLAX_<NAME>=0|1` environment variables override the file. Every hook path checks the flag before importing Parallax code, so a disabled install pays nothing.

## 8. Integration milestones

| Milestone | Integration step | Owner of the integration PR |
|---|---|---|
| M0 | P0 contracts PR merged, tag `parallax-m0` | Aashutosh opens; all approve |
| M1 | P2 swaps `InMemoryLedgerStore` for P1's SQLite store in its acceptance tests; run v5 §12 demo | Atharva |
| M2 | P5 drafts flow into P4's card store; B evaluation runs on `main` | Dhruv |
| M3 | P6 client sync publishes P4 revisions to a local `tandem-core` instance in CI (docker compose) | Atharva |

At each milestone: freeze merges for an hour, run the gate, record the result in `docs/parallax/gates.md`, tag, then unfreeze.

## 9. Cross-repo work (P6)

- Server code lives in `tandem-core`; client code in `prism/parallax/sync/`.
- The sync contract (`parallax/contracts/sync.py` and the HTTP API description in the P6 doc) is the only coupling. `tandem-core` keeps a copy at `contracts/parallax/` with the `prism` commit it came from; a CI check in `tandem-core` fails if the copy's hash differs from the pinned commit.
- Merge order for a cross-repo change: server PR first (backward compatible), then client PR, then remove compatibility code in a later server PR.

## 10. Rules for coding agents

PRISM's `.gitignore` excludes the root `AGENTS.md` and `CLAUDE.md` (they are generated by `prism init` or kept private), so the shared agent rules live in **`docs/parallax/AGENTS.md`**, with short pointers in `parallax/AGENTS.md` and `parallax/CLAUDE.md`. Each teammate should add one line to their own local root `AGENTS.md` / `CLAUDE.md`, outside PRISM's managed block:

```
For Parallax work, read and follow docs/parallax/AGENTS.md before doing anything else.
```

The rules, in brief:

- Work only inside your worktree and only in the paths your phase owns. If you need to change another phase's file, stop and write the request in the PR description.
- Never commit to `main`, never force-push a branch someone else is using, never rewrite history after a PR has review comments.
- Commit early and often within the slice; squash happens at merge.
- Before every commit: format, lint, type-check, run `tests/parallax`. Do not disable or skip a failing test to make CI pass.
- Never add network calls to tests; `tests/conftest.py` blocks sockets on purpose.
- Never commit real transcripts, prompts, secrets or `.env` files as fixtures. P3 provides sanitised fixtures.
