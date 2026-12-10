# Parallax documentation

The public package is `parallaxio`; run it with `parallax`. Start with version 0.0.1 and Python 3.10 or later. Local use does not require PRISM, Tandem, a hosted account or an API key for Parallax itself. Coding apps may need their own accounts.

## Users

1. [Getting started](getting-started.md): install, configure apps, start a task, save understanding and continue in another app.
2. [Troubleshooting](troubleshooting.md): Python, app connections, consent, stale previews and missing capture.
3. [Privacy and recovery](privacy-and-recovery.md): data boundaries, consent, backup and upgrades.
4. [Release status](release-status.md): shipped features, evidence and remaining work.
5. [Handoff evidence](handoff-evidence.md): attributed brief and search after acceptance.
6. [Local hooks](../scripts/local_hooks_setup.md): optional version-qualified capture, separate from MCP setup.
7. [Local handoff operations](../scripts/parallax_demo.md): CLI demonstrations, import/export and retention.

## Operators and contributors

- [Publishing](publishing.md): maintainers' PyPI release procedure.
- [Runtime upgrades](../build%20docs/operations/runtime-upgrade.md) and the [historical inventory record](operations/runtime-upgrade-record.md).
- [Experimental store conversion](experimental-store-conversion.md): narrowly scoped copy-only converter; not a general upgrade recipe.
- [Local control API](local-control-api.md): optional private backend integration.
- [Local distillation boundary](local-distillation-boundary.md): what the optional local-model worker may send and keep.
- [Phase/design index](../build%20docs/README.md), [contracts](../build%20docs/01-contracts.md), [decisions](../build%20docs/decisions.md) and [gates](../build%20docs/gates.md).
- [Benchmark harness](../tests/benchmarks/parallax/README.md) and [evaluation decision checklist](evidence/scorecard-freeze-checklist.md).

Design proposals, phase checklists and evidence reports retain their historical scope. A checked implementation slice, merged PR or passing fixture does not close an evaluation gate. Use the release-status page for the current public-release boundary.
