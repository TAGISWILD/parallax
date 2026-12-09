# Local capture hooks

> Public release: install `parallaxio` (command: `parallax`). See [getting started](../docs/getting-started.md) and [release status](../docs/release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

The standalone package exposes `python -m parallax.hook EVENT --adapter ADAPTER`.
For normal app connection, first use `parallax setup` as described in
[getting started](../docs/getting-started.md). Setup installs MCP entries and
project instructions; it does not install these optional capture hooks automatically. Preserve existing host settings and
make a private backup before adding commands.

The capture-only bridge in `parallax_local_hook.py` checks the real host version
on every invocation. Copy it to a stable private location outside a development
worktree. Use an absolute Python interpreter with Parallax installed, and an
absolute host executable. For example, after expanding the paths to absolute
values, a Codex SessionStart handler invokes:

```sh
PARALLAX_HOST_BINARY=/absolute/path/to/codex \
  /absolute/path/to/venv/bin/python /absolute/path/to/capture_hook.py codex SessionStart
```

Add separate command handlers for each event in `registry.REQUIRED_HOOKS`, with
the corresponding event as the final argument. Codex uses `~/.codex/hooks.json`;
Claude Code uses `~/.claude/settings.json` and adapter `claude_code`. Both use the
`hooks.EVENT` array of matcher groups, each containing a `hooks` array with
`type: command`, `command` and `timeout` (seconds). A five-second host timeout
allows the version check plus Parallax's own bounded capture. Do not replace
existing groups or register the same command twice.

Review/trust new Codex hooks through `/hooks`, then restart the host sessions.
No hook-trust bypass is needed for normal use. Keep optional cards, distillation
and sync disabled during capture qualification; the bridge enforces this.

For each project, explicitly enable capture, register its worktree and select a task:

```sh
export PARALLAX=1
export PARALLAX_CAPTURE=1
parallax repo register --shared-worktree
parallax task start 'The task you are actually working on'
parallax task status
```

Choose isolated-worktree mode instead if the agents have separate Git worktrees.
Unregistered worktrees and worktrees with no selected task capture nothing.
The bridge never sets the master or capture flag. Ensure the app inherits your
explicit opt-in, or persist it in the project's `pyproject.toml`:

```toml
[tool.prism]
parallax = true
parallax_capture = true
```

The normal resolver honors environment overrides, then project settings, then
user settings in `<PRISM_CONFIG_HOME>/config.toml` (by default
`~/.config/prism/config.toml`). An explicit false value disables capture unless
an explicit higher-priority setting overrides it. With no opt-in, capture stays
disabled. Conflicting or malformed payload version fields are refused, even if
another payload version field matches the probed executable. Upgrading a host to
an unrecorded version refuses capture until that exact version has evidence and
a capability manifest. Do not pretend a newer host is an older version.

The macOS recordings cover Codex CLI 0.161.0 and Claude Code 2.1.317. Session
start, prompt, edits, commands and ordinary completion were observed. Claude's
failed-command hook and authentication-failure termination were also observed.
Successful command exit status was absent from both payload shapes, so it stays
UNKNOWN. Coverage remains UNKNOWN; no delivery-injection, complete-capture,
desktop-app or other-platform qualification is claimed by these recordings.

This connects capture. Switching the task holder still requires the explicit
`parallax resume` preview/approval flow; installing hooks does not take ownership
or inject an entire handoff automatically.
