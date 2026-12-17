# M7 bounded Git history batch 5

All **16 selected identities** verified, covering **22 graph occurrences**:
fourteen existing missing-tag occurrences and eight previously unmapped dependencies.
The new repositories total **3,931,673 bytes**. Each actual upstream tag peels to
the pinned commit and each repository passes full Git verification. All selected
refs have zero offset; no earlier capture or receipt was replaced.

The cumulative `packaging/runtime-git-history-captures.json` now holds **82
identities**. Reconciliation leaves **161 unmapped entries**: 115 Git repositories,
18 tar sources, 12 Git modules, seven CPAN, three PyPI, three Cargo, two remote
and one Anitya. The original missing-tag backlog is **282 occurrences**, down
from 296. These counts describe different gaps and are not additive package counts.

The initial checkout harness used an incorrect `python3-libcap-ng.bst` path;
the diagnostic is retained. The corrected `components/libcap-ng.bst` check passed.

The newly captured **libcap-ng** source passes offline BuildStream checkout
and identical cache-only readback with an empty download mirror. Verification
checks tracked file bytes, Git metadata, capture hashes and CAS integrity. This
qualifies one representative element, not every captured dependency. Staged `.git`
remains intentionally metadata-only; complete captures remain separate.

Evidence: `benchmarks/engine/m7-git-history-batch5-validation-2026-11-29.json`.
Local captures, receipts and sealed material: `build-native-m7-history-batch5/`.
The [previous batch](M7_GIT_HISTORY_BATCH_4.md) describes the unchanged method and
limits: 16 sources, 32 MiB per repository, 128 MiB aggregate, 45-second Git commands,
and the established AC, memory, zero-swap, disk and host/GPU safeguards. Heavy
jobs remained sequential; successful jobs recorded no memory-limit/OOM events.

Qualified helpers are unchanged, so their prior 30 unit checks were not repeated.
Focused review checked selection and actual receipt counts. Foundation, installed
branches, default and settings match before/after; shared GUI/CLI/MCP behavior and
atomic/stale-save protections remain unchanged.

Next: remaining bounded Git and exact archive collection, then module/plugin cache
qualification. Full runtime rebuilding, corresponding-source closure, historical
provenance, [M3 limitations](M3_FORMAT_STORAGE_SESSION.md), human/platform/release
gates and broad application review remain open.
