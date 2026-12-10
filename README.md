# Parallax

**Switch AI coding apps without losing the plot.**

Parallax lets one coding task move between AI coding apps, such as Codex, Claude Code and Antigravity, without losing what the last agent learned. Each agent saves its understanding of the task to a private local ledger. The next app previews it, takes ownership on purpose, and checks what has changed before it edits.

[PyPI: `parallaxio`](https://pypi.org/project/parallaxio/) · [Demo video](https://drive.google.com/file/d/1eHWg6jm2Oe-FFMYfXMzjr4fFDFNLywBP/view?usp=sharing) · [Getting started](docs/getting-started.md) · [Documentation](docs/README.md) · [Release status](docs/release-status.md) · [Security](SECURITY.md)

Built for NovaStark Hacks 2026 (Gen AI track) by Team Dimensions.

## The problem

Developers often move one task between AI coding apps: they hit a rate limit, another model suits the next step better, or a context window fills up. The code comes along. The understanding stays behind in the old app: why the code changed, which fixes already failed, which tests ran, and what is still uncertain. The next agent starts from zero and can repeat the same dead end. Nothing stops two agents from working the same task at once. Nothing warns that a handoff describes code that has since moved.

## How Parallax works

```mermaid
flowchart LR
  A["Codex<br/>(agent A)"] -- "save understanding" --> L[("Private local ledger<br/>SQLite · outside the repo")]
  L -- "preview · accept · verify" --> B["Claude Code<br/>(agent B)"]
  G["Git worktree"] -. "HEAD and diffs" .-> L
```

1. **Save.** Agent A records the goal, what changed, the evidence, failed attempts, what is uncertain, and the next check. Fields that name secret files, such as `.env` or `id_rsa`, are withheld when they are saved.
2. **Preview.** Agent B sees exactly what will be shared, with honest labels such as `code_moved` (commits after the save) or `request_changed` (the task was amended).
3. **Accept.** Ownership moves atomically: the holder generation goes up by one. A stale preview token is refused, and a late save from the previous holder is rejected.
4. **Verify.** Agent B reads an evidence brief tied to recorded checkpoints, then inspects the current checkout before editing.

Every app connects to the same local MCP (Model Context Protocol) server over stdio, and there is a `parallax` CLI for the terminal. Parallax doesn't call a hosted model, and the core handoff doesn't need an API key.

| Component | What it does |
| --- | --- |
| Understanding | Agent-authored revisions with stale-write checks, withdrawal and sharing controls |
| Handoff | Preview, atomic accept and comparison of the checkout against the checkpoint |
| Evidence | Read-only brief and search, limited to the proven handoff boundary |
| Capture | Checkpoints and worktree observation; supported app-log capture with consent |
| Repo context | Bounded structure for Python (AST), JavaScript and TypeScript (tree-sitter) |
| Store | SQLite in WAL mode, versioned schema (contract v15), outside the project |

## Evidence

- **Real cross-app run** (9 Dec 2026): Codex tried one fix, saw it fail and saved why. Claude Code previewed the handoff, saw `code_moved`, accepted with the selection token (generation 0 → 1) and fixed the bug. A fresh session then read the record back correctly. See the [demo record](docs/evidence/m1-real-task-demo.md).
- **11/11 deterministic protocol checks**: missing or declined approval, stale and foreign tokens, ownership change and hand-back, stale checkpoint, amended request, and a privacy canary that never appears in any read path.
- **1,566 tests passed locally** (10 skipped), plus Ruff and mypy.

These show that the handoff works end to end. They don't yet show how much it helps: the held-out evaluation against baselines is still open. See [release status](docs/release-status.md).

## Try it in one minute (no AI app needed)

This runs a scripted abrupt-stop handoff in a temporary repository and store, against the real MCP server. It calls no model and touches nothing outside a temporary directory.

```sh
git clone https://github.com/TAGISWILD/parallax.git
cd parallax
python -m pip install -e .
python scripts/handoff_evidence_demo.py
```

The successor receives the recorded file edit, the failed test run, the rejected approach and why, and an explicit list of what the brief does not cover.

## Requirements

- Python 3.10 or later. The examples use Python 3.12.
- Git and a local Git project.
- A coding app that can run a local stdio MCP server, such as Codex, Claude Code or Antigravity. Claude's Code tab is distinct from an ordinary Claude chat.

## Installation

Use an environment that will remain on disk: the apps will launch its Python interpreter.

macOS / Linux:

```sh
python3.12 -m venv ~/.venvs/parallaxio
source ~/.venvs/parallaxio/bin/activate
python -m pip install parallaxio
parallax --version
```

Windows PowerShell:

```powershell
py -3.12 -m venv "$env:USERPROFILE\.venvs\parallaxio"
& "$env:USERPROFILE\.venvs\parallaxio\Scripts\Activate.ps1"
python -m pip install parallaxio
parallax --version
```

If PowerShell blocks activation, use the environment's `Scripts\python.exe` and `Scripts\parallax.exe` directly. Do not change the machine's execution policy just to activate it.

Expected version: `parallax 0.0.1 (contract v15)`. See the [full installation and project guide](docs/getting-started.md) for shell alternatives and troubleshooting.

## Use in a project

Open a terminal in your Git project with that environment active. Enable Parallax for the current shell:

```sh
export PARALLAX=1
```

In PowerShell, use `$env:PARALLAX = "1"` instead. Preview the app configuration changes:

```sh
parallax setup --apps codex,claude
```

Read the plan before applying it. Setup can modify user-level app configs, add project instruction blocks, register the repository, index repository structure, and grant local transcript-capture and cross-app sharing consent. Changed files are backed up; the output reports the backup directory. Use `--no-share` to avoid granting new sharing/capture consent, or `--no-instructions` to leave project instructions alone. Existing consent is not revoked by `--no-share`.

When the plan matches what you want:

```sh
parallax setup --apps codex,claude --yes
parallax task start "Fix the login redirect and verify its tests"
parallax task status
```

Use only the apps you have. The accepted names are `codex`, `claude`, `antigravity` and `antigravity-ide`; omit `--apps` to use detection. Restart the affected apps and open this same project.

Ask the first app:

> Use Parallax in this project's absolute workspace. Show the selected task. Save my task understanding after meaningful discoveries and before stopping: the goal, what changed, evidence, failed attempts, uncertainty and the next check. Report the saved ID. Do not claim that unsaved work was captured.

In a new session in the second app, open the same project and ask:

> Continue the selected Parallax task. Preview the latest handoff and show me what will be shared before accepting it. After I agree, accept with the fresh selection token. Explain the recorded understanding, what is uncertain and your next verification. Inspect the current checkout before editing.

Keep the task ID to select the same task later. A saved understanding ID identifies a revision; it does not grant access or transfer ownership. See the [step-by-step handoff and verification checklist](docs/getting-started.md).

Useful commands:

| Command | Purpose |
| --- | --- |
| `parallax task status` | Selected task, holder and generation |
| `parallax handoff show` | Private local handoff history with its labels |
| `parallax understanding brief --handoff ID` | Evidence brief after accepting a handoff |
| `parallax doctor` | Read-only, share-safe counts and integrity check |
| `parallax backup PATH` | Consistent private database backup |

## What is saved

Parallax stores explicit agent-authored summaries and evidence that actually reached its store. With consent and a supported log source, it can also retain allowed app-log content. It cannot recover hidden model reasoning, unavailable logs or work that was never persisted. A recorded claim is not a verified fact, and an unknown test outcome remains unknown.

The default store is user-local, outside the project. `PARALLAX_HOME` can select a different private local directory. Do not place it in Git, a network share or a cloud-synced directory. Review the [privacy and recovery guide](docs/privacy-and-recovery.md) and the [security policy](SECURITY.md) before using sensitive projects.

## Configuration

Parallax is off by default. For project-level enablement, merge these keys into an existing `pyproject.toml` (do not create a duplicate table):

```toml
[tool.prism]
parallax = true
```

The legacy table name is retained for compatibility; PRISM does not need to be installed. Configuration precedence is environment variables, nearest project `pyproject.toml`, user config at `~/.config/prism/config.toml`, then defaults. `PRISM_CONFIG_HOME` overrides the user config directory.

| Variable | Project key | Default |
| --- | --- | --- |
| `PARALLAX` | `parallax` | `false` |
| `PARALLAX_CAPTURE` | `parallax_capture` | `true` when enabled |
| `PARALLAX_NOTES` | `parallax_notes` | `false` |
| `PARALLAX_CARDS` | `parallax_cards` | `false` |
| `PARALLAX_DISTILL` | `parallax_distill` | `false` |
| `PARALLAX_SYNC` | `parallax_sync` | `false` |

Optional cards, local-model distillation and team sync have additional setup and approval requirements. Leave them off for the first local handoff. Setup configures MCP; hook capture is a separate, version-qualified path described in [local hooks](scripts/local_hooks_setup.md).

## Tech stack

Python 3.10+ · Typer · SQLite (WAL) · Model Context Protocol over stdio · tree-sitter and Python AST · keyring (team-sync credentials) · pytest, Ruff, mypy · GitHub Actions matrix on Linux, macOS and Windows · published to PyPI. Optional team sync (Tandem) uses TypeScript and Postgres.

## Roadmap

| Now | Next | Later |
| --- | --- | --- |
| Available on PyPI | Measured evaluation on held-out tasks against two baselines | Decision cards with lexical retrieval |
| Cross-app handoff: Codex → Claude Code | Hosted CI on every release | Team handoff over Tandem sync |
| Privacy and ownership checks | Qualified app versions | More MCP-capable coding apps |

## Documentation

- [Start here: installation, app setup and your first handoff](docs/getting-started.md)
- [Troubleshooting](docs/troubleshooting.md)
- [Privacy, backups and upgrades](docs/privacy-and-recovery.md)
- [What is shipped and what remains open](docs/release-status.md)
- [Handoff evidence: brief and search](docs/handoff-evidence.md)
- [Security policy](SECURITY.md)
- [Maintainer publishing guide](docs/publishing.md)
- [All documentation](docs/README.md)
- [Design and phase history](build%20docs/README.md)

## Development

From a source checkout, in a Python 3.10+ virtual environment:

```sh
python -m pip install -e ".[dev]"
ruff check parallax tests
ruff format --check parallax tests
mypy
mypy --explicit-package-bases tests
python -m pytest
```

The configured CI matrix covers Linux, macOS and Windows on Python 3.10 and 3.13. A configured matrix is not evidence that the latest commit ran; hosted Actions are currently blocked by account billing. Local results and open gates are recorded separately.

Changes to shared contracts need coordination with the affected owners. See the [development workflow](build%20docs/02-git-workflow.md). Report security issues privately as described in [SECURITY.md](SECURITY.md).

## Team Dimensions

| Member | Branch | College |
| --- | --- | --- |
| Aashutosh Mahajan (lead) | INFT | Vidyalankar Institute of Technology |
| Atharva Chauhan | CS | SIES Graduate School of Technology |
| Dhruv Ingale | EXCP | KJ Somaiya School of Engineering |

## License

The package metadata declares this project proprietary. A public repository or downloadable package does not itself grant an open-source license. No standalone license file is currently included.
