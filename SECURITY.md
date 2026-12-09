# Local distillation boundary

> Public release: install `parallaxio` (command: `parallax`). See [getting started](docs/getting-started.md) and [release status](docs/release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

D16(b), selected by Atharva on 5 December 2026: P5 supports **local models only**.
There is no hosted transport, API-key lookup, remote-provider fallback or model pull.
Capture, handoff delivery, distillation consent and publication remain independent.
`PARALLAX_DISTILL` defaults off even when Parallax is enabled. The worker runs only
through an explicit command, outside hooks; queued work alone never starts a model.

The optional Ollama transport accepts HTTP on the literal addresses `127.0.0.1` and
`::1`, exact `/api/generate`, without credentials/query/fragment. It ignores proxy
environment variables and follows no redirects. Consent is scoped to the complete
endpoint/model identity returned by `parallax distill identity ENDPOINT MODEL`.
Models whose names contain `cloud` are rejected as an extra safeguard.

**Loopback alone does not prove local inference.** Use a trusted daemon configured
with `OLLAMA_NO_CLOUD=1` or `disable_ollama_cloud: true` in its server configuration,
and restart that daemon. The `--local-only-server` flag confirms the operator has
done this; the client cannot attest another process's configuration or prevent a
malicious local proxy. See [Ollama's local-only configuration](https://docs.ollama.com/faq#how-do-i-disable-ollamas-cloud-features).

Source projection is intentionally narrow: enumerated completed-action kinds,
results and outcome-category summaries, capture coverage and the admitted checkpoint
ID. No prompt text, plans, file paths, command strings, transcript excerpts or
transcript pointers are copied. Exclusion/secret checks run again before requests
and before output storage; secret detection never grants authority. Excluded or
secret-bearing actions lose their associated counts/results as whole blocks. Opaque
path tokens in edit targets or test scopes also withhold the entire action. File
edits without a usable target (including a narrowed capture allowlist) are withheld.
Command outcomes without a verifiable test scope are also withheld: a program name
cannot establish whether capture omitted an excluded test dependency. Policy
is loaded from each job's registered source worktree, regardless of where commands
are invoked; missing/replaced worktrees and unreadable/malformed settings refuse
processing. Each selected user/project settings file is parsed once per check;
flags and exclusions use the same validated merged settings, with environment
flag overrides. The egress policy never reopens files through tolerant loaders. The
worker re-derives the projection from immutable checkpoints at initiation and output
storage; changed exclusion policy suppresses an old projection. It never reopens
transcripts. Request and
response bodies are capped at 8 KiB. Queue payloads are capped at 1 MiB per local
store/user, and expire 24 hours after the oldest covered source capture. Outcomes without
traceable source capture times are refused with a payload-free loss marker; an
empty checkpoint can use its commit time. Admission and delayed rewrites never
reset that age. Low
free space or the database soft cap pauses optional work without a false cursor
commit.

Withdrawal/source suppression serialize with actual transmission start, including
retries. Requests already initiated cannot be recalled. Their results are discarded
if consent, source generation, TTL or current policy is invalid. Socket operations
are bounded by timeouts; the 30-second response timeout is an inactivity timeout,
not a promise to terminate a misbehaving daemon's computation. Withdrawal may wait
for the short connection/send boundary but never for the model response.

Failure finalization preserves a job already discarded by withdrawal or source
suppression, while completing its attempt receipt. Observed response-body byte
counts include HTTP envelopes and rejected output; bodies are discarded. A definitive
HTTP 404 (missing model/endpoint) is terminal, including when its error body is
interrupted. It consumes one attempt without recording possible duplicate compute.

A crashed/incomplete request is an ambiguous send. At most two attempts may execute;
duplicate compute is possible and counted. Actual compute, review effort and token
cost are not invented from request counts. The OS worker lock prevents a second live
worker from recovering another worker's in-flight job.

Model output is untrusted, bounded and validated. The worker stages a quarantined
proposal and never automatically creates or releases a card. An explicit
`distill materialize --job ID --author NAME` rechecks source worktree policy,
canonical response and the worker's staged input digest, then uses CardStore's
atomic contract v5 method. The new revision is a quarantined `DISTILLED` `DRAFT`,
with no invented evidence, approval, applicability or publication. Proposed text
is not a verified conclusion. Rejected alternatives and checkpoint references
remain in the linked bounded staged proposal; they are not fabricated as evidence
or assumptions in CardStore.

The immutable origin follows every revision of that card, including later human
edits. Materialization and human edits never extend the original capture TTL or
exempt the card from withdrawal/source suppression. All serving reads, metadata,
search and candidate paths fence expired or invalid origins before lazy expiry
cleanup. Discard purges managed revisions, evidence/assumptions/anchors, approvals,
applicability, quarantine and FTS rows in the same transaction. Body-free origin
and delivery receipts survive; delivery tokens and entry spending never reset.
A purged/expired delivered card produces a content-free correction notice.

Affected conflict scopes are redacted and resolutions invalidated. Zero/one-member
sets dissolve; surviving contradictions require human re-review, with the original
scope no longer available. A new exact-revision resolution is recorded as reviewed.
Editorial quarantine release never removes the origin or overrides its lifetime.

P5 source suppression covers jobs, proposals and linked CardStore descendants,
not P1 capture, independently re-entered cards, backups, exports, provider memory
or text already shown. Logical row/FTS deletion is not forensic erasure of database
pages, FTS segments or WAL. Durable human adoption requires a separate reviewed
policy; no implicit exemption or automatic publication is supplied here.

Contract v4 was merged in #12. Proposed contract v5 is isolated in #17 and requires
all three owners' review before this integration can merge. Old v4 writers refuse
writes after v5 migration. Tests use throwaway stores; no valuable user store has
been upgraded by this development work. M2, real held-out ablations and default
enablement remain pending.

V5 review hardening freezes the capture instant and expiry in the schema. The
final origin insert samples a fresh timestamp after card/index/quarantine writes
and rejects expiry at that instant, rolling back the entire materialization. A
content-bearing delivery must still have live source/consent authority at its
final receipt write; expiry or revocation during tokenization skips the entry
without spending tokens or adding no-repeat state. The accepted receipt retains
its original budget cost through later purge. Writers stamp canonical UTC times
inside the owning write transaction; the schema is not protection against a local
SQL writer intentionally backdating timestamps or tampering with the database.

Conflict listings redact scopes involving expired sources before lazy purge.
Resolutions validate surviving members inside their write transaction and enforce
the final resolution timestamp in SQL. Human re-resolution of a redacted set
survives refresh only when all surviving cards still conclude on the same current
scope. One overlapping card that changed questions cannot pull a different scope
into the redacted set. Until
expired members are purged, resolution refuses and requests expiry cleanup rather
than accepting an unseen member.

The original deadline appears in staged-draft listings and before materialization
and human editing/concluding. New entries and corrections share a full card UUID,
revision number and full revision UUID. Body-free historical label metadata is
backfilled from v4 deliveries, so purged-content notices can retain the original
card identity without retaining its question or conclusion.
