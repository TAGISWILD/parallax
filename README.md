# Parallax

Continue a coding task in another app with the work and understanding already recorded.

[PyPI](https://pypi.org/project/parallaxio/) · [Getting started](docs/getting-started.md) · [Documentation](docs/README.md) · [Release status](docs/release-status.md)

Parallax keeps task IDs, agent-authored understanding, checkpoints and recorded evidence in a private local store. A successor previews the handoff, explicitly accepts ownership and checks what changed before continuing. It also builds bounded Python, JavaScript and TypeScript repository context.

The package is **`parallaxio`**. The command and Python import are **`parallax`**. PRISM and Tandem are optional; neither is needed for a local handoff.

## Status

Version **0.0.1** is available on PyPI. This is an early development release, not a completed production qualification. A fresh public-PyPI installation, CLI startup and creation of a contract-v15 store have been verified on macOS with Python 3.12.

Recorded live handoff evidence exists, but held-out benefit measurements, full app/platform qualification and recovery gates remain open. See [release status](docs/release-status.md) and the [milestone evidence](build%20docs/gates.md). Installing an app integration does not establish that every capture event is supported.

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

## What is saved

Parallax stores explicit agent-authored summaries and evidence that actually reached its store. With consent and a supported log source, it can also retain allowed app-log content. It cannot recover hidden model reasoning, unavailable logs or work that was never persisted. A recorded claim is not a verified fact, and an unknown test outcome remains unknown.

The default store is user-local, outside the project. `PARALLAX_HOME` can select a different private local directory. Do not place it in Git, a network share or a cloud-synced directory. Review the [privacy and recovery guide](docs/privacy-and-recovery.md) before using sensitive projects.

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

## Documentation

- [Start here: installation, app setup and your first handoff](docs/getting-started.md)
- [Troubleshooting](docs/troubleshooting.md)
- [Privacy, backups and upgrades](docs/privacy-and-recovery.md)
- [What is shipped and what remains open](docs/release-status.md)
- [Handoff evidence: brief and search](docs/handoff-evidence.md)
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

Changes to shared contracts need coordination with the affected owners. See the [development workflow](build%20docs/02-git-workflow.md). Report security concerns through [SECURITY.md](SECURITY.md).

## License

The package metadata declares this project proprietary. A public repository or downloadable package does not itself grant an open-source license. No standalone license file is currently included.
