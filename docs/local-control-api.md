# Local control API v1 (prototype)

> Public release: install `parallaxio` (command: `parallax`). See [getting started](getting-started.md) and [release status](release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

Parallax exposes a narrow backend boundary for a separate orchestrator. This does
not add a browser, job runner, model transport, shell command or deployment to
Parallax. Tandem's local controller lives in its own repository and talks HTTP.
The shared delivery destination gains `http`; it is an additive proposal, not a
claim of owner sign-off or network-service qualification.

## Run

Use a registered disposable worktree/store first. In a private terminal, generate
a URL-safe random token of at least 32 characters and set `PARALLAX_CONTROL_TOKEN`.
Do not put it in Git, a URL, browser storage or a process argument. Keep any shell
file containing it owner-only. Bind is fixed to `127.0.0.1`; there is no remote
bind option. `PARALLAX=1` and the intended `PARALLAX_HOME` must be set.

```sh
parallax --cwd /absolute/repo understanding approve \
  --adapter tandem --provider local --version v1 --point http
parallax --cwd /absolute/repo serve-control --port 8765
```

The explicit local approval authorizes understanding delivery to
`tandem/local/http/v1`, not to any model provider. It does not approve reasoning
search, enable capture or forward anything to a model. Remove that exact approval
from private `delivery.toml` to revoke it. Approval is checked on each request.
The credential controls one fixed registered workspace and store; anyone who
holds it can perform the approved operations there. Use separate tokens/processes
for separate workspaces. No public port forwarding or production exposure.

## Wire contract

Every request is `POST`, `Content-Type: application/json`, with an exact
`Host: 127.0.0.1:PORT` and `Authorization: Bearer TOKEN`. Any `Origin` is refused:
this is for a local backend, never direct browser access. Responses are JSON with
`Cache-Control: no-store`. No CORS or access logs. Body limit is 64 KiB, requests
are serialized and socket reads time out after five seconds. The stdlib server is
for a trusted local development boundary, not an Internet service.

Every body has `session_id`, a stable canonical UUID chosen by the controller for
one conversation. Session IDs are attribution/retry identifiers, not per-job
authorization: every bearer has the same whole-worktree authority and could reuse
a known ID. This v1 boundary is for one trusted controller, not mutually untrusted
workers; those require separately scoped credentials before deployment. It maps to an attributed `tandem` session, never Claude/Codex.
Reconnect with the same UUID to retry a committed handoff. Arbitrary workspace,
adapter, provider and approval fields are refused.

| Endpoint | Additional fields | Effect |
|---|---|---|
| `/v1/status` | none | Payload-free task/binding metadata; goals omitted |
| `/v1/tasks/start` | `goal` | Start/bind a task; excluded goals refused |
| `/v1/tasks/select` | `task_id` | Select within the fixed repository |
| `/v1/understanding/read` | none | Approved, framed latest understanding |
| `/v1/continue/preview` | none | Framed preview, token and existing staleness checks |
| `/v1/continue/accept` | `selection_token` | Existing atomic ownership transfer |
| `/v1/understanding/save` | `understanding`, explicit `expected_parent_id`, integer `expected_generation`, `request_seq`, optional `understanding_id` | Existing validated save with optimistic preconditions |

Except metadata status, all endpoints need the exact private content approval.
There is no endpoint to approve, delete originals, read arbitrary files, query
raw reasoning, execute code or change a provider. Reads/delivery reuse existing
exclusions, consent, budgets and receipts. Ownership still uses the existing
selection lock then SQLite transaction; no second lock/ownership model exists.
Errors return stable coarse codes without exception strings or private paths.

A UI transfer makes **Tandem's session** the holder. An actual model agent then
continues through its own MCP connection, retaining its own identity and provider
approval. Tandem must not silently forward this controller's content approval to
a model. No universal secret detection, atomic filesystem snapshot, secure network
sandbox or production certification is claimed.
