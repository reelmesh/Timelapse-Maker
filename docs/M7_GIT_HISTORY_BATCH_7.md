# M7 bounded Git history batch 7

**15 of 16 selected identities verified**, covering 19 graph occurrences:
11 existing tag gaps and eight previously unmapped dependencies. Accepted
repositories total **9,720,373 bytes**. All accepted tags peel to their pinned
commits and their repositories pass full Git verification. Earlier stores and
receipts are preserved.

The cumulative `packaging/runtime-git-history-captures.json` now holds **113
verified identities**. Reconciliation leaves **145 unmapped entries**: 99 Git
repositories, 18 tar, 12 Git modules, seven CPAN, three PyPI, three Cargo, two
remote and one Anitya. The original missing-tag backlog is **263 occurrences**,
down from 274. These counts describe different gaps and are not additive.

## Excluded tag mismatch

The fetched libunwind `v1.8.3` annotated tag object
`c9bf259a87b41aa385362aa11e12714628306cd8` peels to
`7bda80a564cddc5b215a84509026030cf16dfd94`. The evaluated recipe requires
`44aa1a5be2ca68825a17acdf534be4d25cff09b3` at zero offset. This mismatch is
recorded in `qualification/tag-mismatch.json` and the cumulative index's
`unresolved_tags` list. The failed capture is retained as diagnostic material,
not admitted as verified source. The recipe remains unchanged; no tag was invented.
The capture command's nonzero exit is retained and is not counted as a full pass.

Do not blindly retry this identity in subsequent batches. It needs historical
pin/tag evidence reconciliation; changing the recipe would require separate
validation. This observation does not establish why the identities differ.

## Qualification and preservation

The accepted patchelf dependency passes offline BuildStream checkout and identical
cache-only readback with an empty download mirror. Verification checks tracked
file bytes, Git metadata, accepted capture hashes and CAS integrity. This
qualifies one representative element, not all 15. Staged `.git` is intentionally
metadata-only; complete captured repositories remain separate.

Evidence: `benchmarks/engine/m7-git-history-batch7-validation-2026-11-29.json`.
Local repositories, receipts and sealed materials: `build-native-m7-history-batch7/`.
The unchanged [batch method](M7_GIT_HISTORY_BATCH_6.md) retains its 16-source,
32 MiB per-repository, 128 MiB batch and 45-second Git-command limits, plus the
established AC, memory, zero-swap, disk and host/GPU guards. Heavy jobs remained
sequential. No memory-limit/OOM events occurred. Qualified helpers are unchanged;
their prior 30 unit checks were not rerun. Focused review checked exact pins,
partial-success admission and count changes.

Foundation, installed branches, default selection and settings match before/after.
Shared GUI/CLI/MCP behavior and atomic/stale-save protections remain unchanged.
Next: bounded remaining Git/archive collection and libunwind pin reconciliation,
then module/plugin cache qualification. Full runtime rebuilding, corresponding
source closure, historical provenance, [M3 limitations](M3_FORMAT_STORAGE_SESSION.md)
and human/platform/release gates remain open; broad application review was not rerun.
