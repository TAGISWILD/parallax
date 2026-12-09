# R0 capability matrix: app integration surfaces (v1)

> Public release: install `parallaxio` (command: `parallax`). See [getting started](../../docs/getting-started.md) and [release status](../../docs/release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

Roadmap v6 · R0. Recorded 5 December 2026 on one macOS machine (Darwin 27.0.0)
against a disposable store (`~/.local/share/parallax-r0/store`) and a throwaway
probe repository. Evidence: the opt-in server trace (`PARALLAX_MCP_TRACE`; it records
client name/version, capability keys, process directory and the *names* of identity
variables, never values or content), the store's revision history, and the hosts'
own MCP logs. **observed** = seen on this build; **unavailable** = checked and
absent; **unverified** = not yet tested. CLI results are not counted.

## Builds

| Surface | App build | MCP client as reported | Protocol |
|---|---|---|---|
| Claude Code in the Claude Mac app (Code tab) | Claude.app 6.28899.6, bundled Claude Code 2.1.330 | `claude-code` 2.1.330 | 2025-11-25 |
| Codex Desktop | `ChatGPT.app` (bundle `com.openai.codex`) 26.1013.40934 | `codex-mcp-client` 0.163.0-alpha.10.2 | 2025-06-18 |
| Antigravity IDE | `Antigravity IDE.app` 2.7.0 → 2.9.0 after a restart the person approved (`com.google.antigravity-ide`) | not reached | — |

| Antigravity (standalone app, not the IDE) | `Antigravity.app` 2.35.2 (`com.google.antigravity`), update pending | `antigravity-client` v1.0.0 | 2025-11-25 |

The person asked to try the standalone Antigravity app after the IDE failed. Owners
should decide whether it replaces "Antigravity IDE" as the third target surface.

## Capabilities

| Capability | Claude Mac (Code tab) | Codex Desktop | Antigravity IDE |
|---|---|---|---|
| *(standalone Antigravity 2.35.2, for comparison)* | | | config `~/.gemini/config/mcp_config.json` (linked from `~/.gemini/antigravity/`) **observed** loaded without restart; cwd `/`; no session variable; elicitation declared, no form seen; tools exposed only to conversations started **after** the server connected (first conversation saw none, the next one did); tool list cached to `~/.gemini/antigravity/mcp/<server>/` |
| Local stdio MCP server from user config | **observed** (`~/.claude.json` user scope) | **observed** (`~/.codex/config.toml` `[mcp_servers.*]`) | config written (`~/.gemini/antigravity-ide/mcp_config.json`); **not loaded** in the first session after onboarding |
| Agent actually calls the tools when asked | **observed** | **observed** | unverified |
| Server process directory | the session's project folder | `~/Projects` (app-level) or `~/.codex` (background connections) — **not** the thread's project | unverified |
| ⇒ workspace identity | process directory unusable in general; the explicit `workspace` tool argument was required on both apps | same | — |
| Host session identity exposed to the server | **observed**: `CLAUDE_CODE_SESSION_ID` (also `CLAUDE_CODE_HOST_SESSION_ID`, `CLAUDE_CODE_DESKTOP_APP_VERSION`) | **unavailable**: no Codex session/thread variable; bound per MCP connection | unverified |
| Several connections per app | one per session | several `initialize` per app start (7 observed); whether one process serves several threads is **unverified** — risk for per-connection binding | unverified |
| Elicitation (in-app approval form) declared | **observed** (`elicitation`, `roots`, `extensions`) | **observed** (`elicitation`, `experimental`, `extensions`) | unverified |
| Elicitation form shown to the person | **unverified**: in unattended sessions the request returned without a visible form and no approval | **unverified**: request returned without approval; agent saw no prompt | unverified |
| Tool permission prompt | none (session ran with bypass permissions) | none (thread in "Full access") | unverified |
| Restart needed after config change | new session picks it up | a new chat picked it up without restarting the app | unverified |
| Lifecycle hooks | present (PR #19 capture hooks configured) | present (`~/.codex/hooks.json`, PR #19 hooks configured) | unverified |

## Round trips (disposable store, probe repo)

| # | Direction | Result | Evidence |
|---|---|---|---|
| 1 | Claude Mac: start task, save | **failed**: server crashed at import — the app starts the server in the project folder and `python -m` imported an older `parallax/` checkout from there. Fixed by launching with `python -I`; regression test added. | Claude Code MCP log |
| 2 | Claude Mac: start task, save, read | save **observed** (revision 1, gen 0, `host_env:CLAUDE_CODE_SESSION_ID`); read returned metadata, content withheld: not approved | trace, store |
| 3 | Codex Desktop: preview, accept (not approved) | **refused** `not_approved`, nothing taken over | trace |
| 4 | Codex Desktop after approval in private `delivery.toml` | takeover **observed** (gen 1); agent stated its understanding before acting, read code to verify, saved revision 2 (parent = rev 1), kept the rejected approach, recorded the predecessor's unchecked claim as a hypothesis | store |
| 5 | Claude Mac continues from Codex | takeover **observed** (gen 2); agent ran the test, promoted the hypothesis to a finding, saved revision 3; a deliberate stale save was **rejected** | store, trace |
| 6 | Antigravity IDE | first-run consent completed by the person. The agent (Gemini 4 Hydrogen) listed only built-in tools and **no MCP servers**; the server was never started (no trace, no MCP lines in the IDE logs). Config is at the path the bundled agent resolves (`[".gemini", ideName]` + `mcp_config.json`). The agent backend was installed after launch and the IDE reports extensions requiring restart; a restart was the next check | screenshot, trace, IDE logs |
| 7 | Antigravity IDE 2.9.0 after restart | **still no MCP servers** in the agent (Gemini 4 Hydrogen); server never started. The bundled agent reads `~/.gemini/<applicationName>/mcp_config.json` (= `antigravity-ide`, confirmed in `product.json`), and has an in-app MCP manager with per-server enable toggles and an enterprise `mcpEnabled=false` switch ("Your administrator has disabled MCP servers"). Whether `parallax` appears there disabled, or whether the file is not read at all, is **unverified** | agent reply, trace, bundle |
| 8 | Antigravity standalone 2.35.2, first conversation | server started and listed tools, but the agent saw **no MCP tools** (connection completed after the conversation began) | trace, tool cache |
| 9 | Antigravity standalone, new conversation | preview/accept **observed**; refused `not_approved` (no form shown); after approval in the private config, takeover **observed** (gen 3), agent read the code and saved revision 4 (parent = rev 3), kept its own unrun test as a hypothesis | trace, store |

Approvals for rounds 4–5 and 9 were granted with `parallax understanding approve` against
the disposable store only. That is the private-config route; it is not the in-app
flow R3/R4 require.

## Blockers and decisions

1. **In-app approval is unproven.** Both hosts declare elicitation, but no form was
   seen. Next: repeat with an attended session (Claude) and a non-"Full access"
   thread (Codex) and capture the UI. If neither shows a form, fall back to the
   host's tool-permission prompt plus a dedicated `parallax_approve` tool whose call
   requires host confirmation — an owner decision, since an agent-callable approval
   is weaker.
2. **Codex workspace/session identity.** No project directory and no thread ID
   reach the server. The `workspace` argument works but is agent-supplied; MCP
   `roots` (declared by Claude, not by Codex) is the better source where present.
   Per-connection binding is only safe if each Codex thread gets its own connection
   — unverified.
3. **Adapter version.** Codex reports its MCP client version, not the app version;
   approvals and qualification must key on the reported client version and treat a
   change as unqualified (R4).
4. **Antigravity IDE** is an open R0 blocker: on 2.7.0 and on 2.9.0 after restart the agent saw no MCP servers. Next: open the agent's MCP manager and check whether `parallax` is listed and toggled off, or whether an admin policy disables MCP. If it still does not load, record it as a blocker and choose an extension/plugin route (the bundle documents `plugins/<name>/mcp_config.json`).
