# Parallax docs

Parallax gives coding agents a safe handoff when you switch agents mid-task, and later a qualified way to reuse decisions across a team. It is built on PRISM (local client) and Tandem (team server).

| File | What it is |
|---|---|
| [00-overview.md](00-overview.md) | The six phases, owners, dependency graph, milestones, schedule, code layout, PRISM integration points |
| [01-contracts.md](01-contracts.md) | Shared records, local SQLite schema and interfaces (the P0 PR) |
| [02-git-workflow.md](02-git-workflow.md) | Branches, worktrees, PRs, contract changes, flags, milestones |
| [AGENTS.md](AGENTS.md) | Rules every coding agent follows |
| [decisions.md](decisions.md) | Decisions log (P0 decisions first) |
| [gates.md](gates.md) | Gate results with commit SHAs |
| [design/parallax-design-v5.md](design/parallax-design-v5.md) | The design (source of truth for behaviour) |

## Phases

| Phase | Owner | Doc |
|---|---|---|
| P1 Local capture core | Aashutosh | [phases/P1-local-capture-core.md](phases/P1-local-capture-core.md) |
| P2 Handoff and local ops | Atharva | [phases/P2-handoff-and-local-ops.md](phases/P2-handoff-and-local-ops.md) |
| P3 Qualification and evaluation | Dhruv | [phases/P3-qualification-and-evaluation.md](phases/P3-qualification-and-evaluation.md) |
| P4 Decision cards and retrieval | Aashutosh | [phases/P4-decision-cards-and-retrieval.md](phases/P4-decision-cards-and-retrieval.md) |
| P5 Distillation and ablations | Dhruv | [phases/P5-distillation-and-ablations.md](phases/P5-distillation-and-ablations.md) |
| P6 Team publication and sync | Atharva | [phases/P6-team-publication-and-sync.md](phases/P6-team-publication-and-sync.md) |

## Starting a coding agent on a slice

From a fresh worktree for the slice (see 02-git-workflow §3), give the agent:

```
Read docs/parallax/AGENTS.md, then docs/parallax/phases/<YOUR PHASE FILE>.
Work on slice <SLICE ID>. Restate the goal, files and done-when criteria, then build it.
```

Each phase doc also ends with a longer kickoff prompt for the first session of that phase.
