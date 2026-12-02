# M7 bounded Git history batch 1

All **16 selected identities** were captured and verified, covering **20 graph
source occurrences**. Twelve supplement existing commit captures; four close
previously unmapped Python build dependencies. The batch retains seven annotated
tags and nine lightweight tags, **1,812,587 bytes** total. Every tag peels to its
exact pinned commit and every captured repository passes full Git verification.
All selected refs have zero commit offset; the preceding Readline qualification
remains the evidence for a nonzero history interval.

Evidence: `benchmarks/engine/m7-git-history-batch1-validation-2026-11-29.json`;
receipts, repositories and sealed material: `build-native-m7-history-batch1/`.

## Reusable bounded collection

`packaging/collect-runtime-history.py` takes an explicit selection and new output
paths. It reuses the existing guarded Git collector, with at most **16 sources**,
**32 MiB per repository**, **128 MiB per batch**, and **45 seconds per command**.
Described refs must contain the exact full commit. Offsets above 16 and merge
histories are rejected; accepted nonzero intervals require verified ancestry and
commit counts. Failures remain explicit, and batch resource exhaustion skips the
remaining records. Redirect following, hooks and lazy fetching remain disabled.
No prior capture, manifest or installed application is overwritten.

`packaging/runtime-git-history-captures.json` is the cumulative supplemental index:
**18 verified identities**, including the preceding bzip2 and Readline captures.
It hash-binds the original receipts. Use this index with the reconciliation
helper's `--git-supplement` option in later batches so earlier progress is retained.
A capture is not a claim that its full element or source cache has been qualified.

## Remaining source reconciliation

The four newly matched identities are Flit core, Installer, Packaging and
Pyproject Hooks. **193 entries remain unresolved**, down from 197:
147 Git repositories, 18 tar sources, 12 Git modules, seven CPAN, three PyPI,
three Cargo, two remote and one Anitya source. The original missing-tag backlog
falls from 337 to **321 occurrences** after this batch. These counts measure
different gaps and must not be added as a unique-package count.

The reconciliation helper now reads inline aliases from verified project
configuration, reports exact missing Cargo dependency identities, and accepts
hash-bound supplemental Git receipts only when their verification flags and
identities are valid. No additional existing retained matches were found for the
other missing archive/Git identities; they remain explicit collection work.
Module parent relationships, specialized plugin staging and bootstrap OCI
rehashing remain separate prerequisites.

## Targeted qualification and preservation

**30 targeted tests pass** with focused independent review. Actual Pyproject
Hooks checkout succeeds with networking disabled, then produces identical output
from the populated source cache with an empty download mirror. Its captured Git
metadata and tracked file bytes are checked independently; CAS objects are
rehashed. This representative check does not qualify all 16 elements.

As documented in [the preceding Git history slice](M7_GIT_HISTORY.md), the plugin
intentionally stages metadata-only `.git`; full source repositories remain in
the separate captures. Arbitrary staged Git blob queries and component builds
are not qualified by source checkout.

The established AC, disk, host/GPU, memory and zero-swap safeguards remained
active, and heavy jobs ran sequentially. Capture peaked at **28.90 MiB**;
representative checkout at **144.50 MiB**, cached-only readback at **126.83 MiB**.
No memory-limit/OOM events occurred. Foundation, all installed branches, default
selection and settings match before/after; shared GUI/CLI/MCP operations and
atomic/stale-save protection remain unchanged.

Next: continue bounded remaining Git identity/tag capture and exact missing
archive acquisition, then module/plugin cache qualification. Full runtime
rebuilding, complete corresponding source, historical/native-wheel provenance,
[M3 limitations](M3_FORMAT_STORAGE_SESSION.md), human/platform/release gates and
broad application review remain open.
