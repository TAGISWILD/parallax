# Local distillation boundary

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

Model output is untrusted, bounded and validated. It stays a **quarantined proposal**,
not an approved/concluded/published/retrievable card. P4 needs an atomic CardStore
materialization and deletion-link contract before S06 can be enabled. P5 source
suppression purges P5 jobs/proposals; it does not delete P1 capture, backups, exports,
provider memory, or text already shown to a user. Logical row deletion is not a
forensic disk-erasure guarantee.

The proposed contract v4 migration and its writer-version fence require a separate
contracts PR and all three owners' review before this feature can merge. Existing
v3 writers must refuse writes once that migration is applied. Do not apply this
unreviewed proposal to a valuable store; tests and local smoke checks use new
throwaway stores only. No M2 or held-out benefit gate is claimed by unit fixtures.
