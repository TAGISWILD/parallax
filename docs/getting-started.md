# Use Parallax in your project

This guide targets `parallaxio==0.0.1`, Python 3.10+ and a local Git repository. The Python import and command are `parallax`. No PRISM or Tandem installation is required.

## 1. Install a stable environment

Check your interpreter first. macOS's system Python may be 3.9 and cannot install this package. The following examples assume Python 3.12 is already installed.

macOS / Linux:

```sh
python3.12 --version
python3.12 -m venv ~/.venvs/parallaxio
source ~/.venvs/parallaxio/bin/activate
python -m pip install parallaxio==0.0.1
parallax --version
```

Windows PowerShell:

```powershell
py -3.12 --version
py -3.12 -m venv "$env:USERPROFILE\.venvs\parallaxio"
& "$env:USERPROFILE\.venvs\parallaxio\Scripts\Activate.ps1"
python -m pip install parallaxio==0.0.1
parallax --version
```

If activation is blocked, use these full paths for subsequent commands:

```powershell
& "$env:USERPROFILE\.venvs\parallaxio\Scripts\python.exe" -m pip install parallaxio==0.0.1
& "$env:USERPROFILE\.venvs\parallaxio\Scripts\parallax.exe" --version
```

Expected: `parallax 0.0.1 (contract v15)`. Keep this environment: app configuration points to its absolute Python path. A temporary environment that is later deleted breaks app connections.

## 2. Open the project and enable Parallax

Use a disposable Git project for your first test, without credentials or sensitive files. Enter its root with `cd`, and confirm it is a Git checkout:

```sh
git status --short
```

Enable Parallax in the current terminal:

```sh
export PARALLAX=1
```

PowerShell equivalent:

```powershell
$env:PARALLAX = "1"
```

For persistent project enablement, add `parallax = true` under `[tool.prism]` in `pyproject.toml`. Create the table only if it is absent; preserve existing settings. A project without a `pyproject.toml` can use the environment variable. Apps launched independently may not inherit terminal variables; setup writes explicit environment settings for its MCP server.

## 3. Preview and apply app setup

For Codex and Claude Code:

```sh
parallax setup --apps codex,claude
```

Supported setup targets:

| Name | Configuration target |
| --- | --- |
| `codex` | Codex CLI / Desktop, `~/.codex/config.toml` |
| `claude` | Claude Code CLI / Claude app Code tab, `~/.claude.json` |
| `antigravity` | `~/.gemini/config/mcp_config.json` |
| `antigravity-ide` | `~/.gemini/antigravity-ide/mcp_config.json` |

The paths above are relative to the user's home directory. Ordinary Claude Desktop chat is a different surface; do not assume configuring Claude Code connects ordinary chat. App versions and their MCP support must be checked in the actual app.

Use only installed targets, or omit `--apps` to use detection. Read the preview: it describes user-level MCP entries, repository registration, project instruction blocks, local structure indexing and sharing/transcript consent. The sharing grant covers the selected adapters across versions; that does not qualify all versions' capture behavior.

Apply the same reviewed options:

```sh
parallax setup --apps codex,claude --yes
```

Useful restrictions, included on both preview and apply commands:

- `--no-share`: do not grant new understanding-sharing or transcript-capture consent. It does not revoke existing grants.
- `--no-instructions`: leave `AGENTS.md` and `CLAUDE.md` alone.
- `--no-context`: skip native repository indexing.
- `--store ABSOLUTE_PRIVATE_DIRECTORY`: select a store for the configured servers. Set `PARALLAX_HOME` to that same directory for your terminal commands too.

Keep the printed backup directory. Setup backs up existing files before changing them, but a multi-step failure can leave earlier steps applied; inspect failures rather than assuming global rollback. A self-test verifies the local server, not a complete round trip from each app.

## 4. Restart the apps and check the connection

Restart the affected apps or reload their MCP connections as instructed. Open the same project in each one. Ask each app:

> Call `parallax_status` with this project's absolute workspace path. Tell me the selected task and current holder. Do not edit files.

Expected: an actual tool response identifying the workspace, or a clear message that no task is selected yet. If the app merely says it can use Parallax, that is not a connection test. Inspect its tool list for `parallax_status`, `parallax_understanding_save`, `parallax_continue_preview` and `parallax_continue_accept`.

## 5. Start one task

From the project terminal:

```sh
parallax task start "Fix a small bug and verify the relevant test"
parallax task status
```

Record the task ID. Starting a new task is different from selecting an existing one:

```sh
parallax task list
parallax task select TASK_ID
```

Replace `TASK_ID` with the real ID; do not paste the placeholder. The app can also call `parallax_task_start` or `parallax_task_select` with the absolute workspace. Start the task once and have the other app select that same task later.

## 6. Have the first app save understanding

Give the first app a small real task, then ask:

> Use the selected Parallax task in this absolute workspace. Inspect it and save your understanding after a meaningful discovery and before stopping. Include the goal, facts with evidence, failed attempts, uncertainties and the next verification. Use `parallax_understanding_save` with the latest parent ID, holder generation and request sequence from status/read/save. Report the returned understanding ID. Do not claim tests passed unless you observed them.

Confirm a save tool response with an ID. You can inspect local revisions:

```sh
parallax understanding history --task TASK_ID
```

This output can contain private task content. Do not publish it unredacted. Parallax does not guarantee that every conversational turn or hidden thought is captured; an interruption before persistence leaves a gap.

## 7. Continue in the second app

Open a fresh session in the same project. Give it the task ID and say:

> Select task TASK_ID in this absolute workspace. Call `parallax_continue_preview`. Show the saved understanding, its uncertainty and what will be shared, then wait for my agreement. After I agree, call `parallax_continue_accept` using the latest preview's selection token. If it is stale, preview again. State your next verification, inspect the current checkout and continue the task. Save your updated understanding before stopping.

Acceptance transfers recorded task ownership atomically. Reading an ID or searching records does not transfer ownership. It does not lock the filesystem: agents sharing a checkout must still coordinate edits. Use separate Git worktrees for simultaneous work.

If evidence access is approved, the successor can call `parallax_handoff_brief` with the returned handoff ID and use `parallax_handoff_search` for a specific test, file or symbol. Additional evidence approval is separate from setup's understanding/log sharing. See [handoff evidence](handoff-evidence.md).

## 8. Decide whether the first test passed

Check all of these:

- Both apps called the real tools against the same workspace, task and store.
- The first save returned an understanding ID and can be read back.
- The second app previewed and accepted; status shows the new holder.
- The second app cited recorded facts, disclosed missing/unknown evidence and checked the current checkout.
- Its follow-up test actually ran; the test outcome was not inferred from the old handoff.
- The second app saved a new revision that you can inspect locally.

A tool connection alone is not an end-to-end handoff. A successful small handoff is also not a measured claim of time savings or complete platform qualification.

## 9. Use it in another project

Keep the same installed environment. In each new project, run the setup preview again, review its project-specific changes, apply them and start/select the appropriate task. The private store can hold multiple registered projects. Always pass the actual absolute workspace to app tools so they cannot silently operate on another project.

Before upgrading, follow [privacy, backup and recovery](privacy-and-recovery.md). For problems, use [troubleshooting](troubleshooting.md).
