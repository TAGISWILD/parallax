# Parallax

Task handoff and decision memory for coding agents.

Parallax is being built to let you continue a coding task in another agent without reconstructing the entire conversation. The design tracks task state, checkpoints, worktree changes, and the decisions behind them. It includes local agent capture, handoff tools, repository context, and a team sync client for Tandem.

## Status

Under active development. The repository includes SQLite storage, Claude Code and Codex adapters, task handoff, working notes, repository context, distillation, and a Tandem sync client. See the milestone gates for recorded validation results and the build plan for remaining work.

The Python package is named `parallaxio`. The command is `parallax`.

## Requirements

- Python 3.10 or later
- Git

## 📦 Installation

Once the first PyPI release is published, install with Python 3.10 or later:

```sh
python -m pip install parallaxio
```

Or install from source:

```sh
git clone https://github.com/TAGISWILD/parallax.git
cd parallax
python -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

On Windows, activate the environment with `.venv\Scripts\activate` instead.

## Usage

Check the installed version and available options:

```sh
parallax --version
parallax --help
```

Parallax is disabled by default. Enable it for a single invocation:

```sh
PARALLAX=1 parallax
```

The current CLI prints:

```text
Parallax is enabled. Run `parallax --help` for commands.
```

To enable it for a project, add this setting to the project's `pyproject.toml`:

```toml
[tool.prism]
parallax = true
```

Then run Parallax from that project directory. To register the repository and start a task:

```sh
parallax repo register
parallax task start "Describe the task you want to work on"
parallax task list
```

Use `parallax setup --help` for agent integration options and `parallax handoff --help` for handoff history commands.

## Configuration

Settings are read in the following order, with the first taking precedence:

1. Environment variables.
2. `[tool.prism]` in the nearest `pyproject.toml`, starting at the working directory.
3. `[tool.prism]` in `~/.config/prism/config.toml`.
4. Built-in defaults.

Set `PRISM_CONFIG_HOME` to use a different user configuration directory.

| Environment variable | Project setting | Default |
| --- | --- | --- |
| `PARALLAX` | `parallax` | `false` |
| `PARALLAX_CAPTURE` | `parallax_capture` | `true` when enabled |
| `PARALLAX_CARDS` | `parallax_cards` | `false` |
| `PARALLAX_DISTILL` | `parallax_distill` | `false` |
| `PARALLAX_SYNC` | `parallax_sync` | `false` |

All feature flags require the main `parallax` setting to be enabled. Individual components may also require setup, provider consent, or a configured team service.

## 🛠 Development

Install the development dependencies in your virtual environment:

```sh
python -m pip install -e ".[dev]"
```

Run the checks used by CI:

```sh
ruff check parallax tests
ruff format --check parallax tests
mypy
mypy --explicit-package-bases tests
python -m pytest
```

CI runs on Linux, macOS, and Windows with Python 3.10 and 3.13.

### Project structure

```text
parallax/
  adapters/        Claude Code and Codex integrations
  capture/         Session events and checkpoints
  contracts/       Shared records, interfaces, and schemas
  context/         Local repository context
  handoff/         Task takeover and handoff delivery
  store/           SQLite persistence and migrations
  understanding/   Working understanding and continuity
  distill/         Hosted distillation
  sync/            Tandem publication and sync client
  cli.py           Command-line entry point
  flags.py         Configuration and feature flags
tests/             Unit and contract tests
build docs/        Design, implementation plan, and milestone gates
```

## 🗺 Roadmap

The build plan organizes implementation and validation into six phases:

1. Local capture, persistent storage, and agent adapters.
2. Task handoff, checkout comparison, and local recovery tools.
3. Adapter qualification and handoff evaluation.
4. Decision cards and local retrieval.
5. Hosted distillation and evaluation.
6. Team publication and synchronization.

See the [build plan](build%20docs/00-overview.md) for dependencies and the [milestone gates](build%20docs/gates.md) for acceptance criteria and recorded results.

## 📚 Documentation

- [Documentation index](build%20docs/README.md)
- [Design specification](build%20docs/design/parallax-design-v5.md)
- [Shared contracts](build%20docs/01-contracts.md)
- [Development workflow](build%20docs/02-git-workflow.md)
- [Decision log](build%20docs/decisions.md)

## Contributing

Read the [development workflow](build%20docs/02-git-workflow.md) and the relevant phase document before starting work. Keep pull requests focused and include tests for behavior changes. Changes to shared contracts should be coordinated with the affected phase owners.

## License

The package metadata currently declares this project proprietary. No standalone license file is included in this checkout.
