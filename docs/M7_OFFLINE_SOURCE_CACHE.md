# M7 offline source-cache staging

A bounded offline rehearsal now passes for four real Freedesktop SDK elements:
**lzip, gzip, DocBook XML and bootstrap symlinks**. Eight retained archives
(1,434,879 bytes) seeded a new download mirror; BuildStream then populated its
source cache, applied the gzip patch and staged local files and links. All four
checkouts repeated successfully with an **empty download mirror and networking
disabled**, producing identical file bytes, executable flags and symlink targets.
This qualifies the selected source-cache path, not the entire runtime build.

Evidence: `benchmarks/engine/m7-offline-source-cache-validation-2026-11-29.json`.
Local receipts, logs, checkouts and sealed materials are in
`build-native-m7-offline/`. The existing project-v3 tree and venv are reused;
cache, mirrors, logs and launchers are isolated from earlier qualification.

## Graph mapping and remaining source coverage

`packaging/map-runtime-cache.py` exports evaluated sources from the pinned
BuildStream **2.8.1** graph without fetching. Its private export hook is version
checked; the standalone mapper uses ordinary JSON and does not import plugins.
For **718 elements / 894 source entries**, the current mapping finds:

| Result | Entries |
| --- | ---: |
| Exact archive URL/hash record | 123 |
| Exact Git URL/commit record | 348 |
| Verified local project context | 101 |
| Not mapped by this pass | 322 |

Counts are source occurrences, not unique packages or downloaded files. The
322 unmapped entries include 151 Git, 18 tar, 23 patch, 8 local, 20 patch-queue,
34 Git-module, 13 CPAN, 3 PyPI, 2 remote, 8 Cargo, 3 Anitya, 38 Go-module and
one OCI source. Some require specialized mapping or cover bootstrap/build-only
inputs absent from generated installed-runtime manifests. **Unmapped does not
mean that every corresponding byte is missing.** It does mean the earlier
manifest inventory alone cannot establish complete evaluated-graph closure.

The three formerly ambiguous paths resolve to **Freedesktop SDK** in this graph:
`elements/bootstrap/symlinks`, `patches/bzip2/soname.patch` and
`patches/coreutils/coreutils-no-man-deps.patch`. Exact retained bytes, modes,
member inventories and link targets were checked against their owning project.
The alternate binary-seed contexts remain retained as historical material.

Git identity matching does not establish cache readiness. In particular,
community `git_repo` checks the tag named by a described ref and may stage Git
objects/history. The retained bzip2 commit exists, but `refs/tags/bzip2-1.0.8`
is absent. Its exact tag/history needs reconciliation; do not manufacture a tag
from the commit or silently turn described refs into plain hashes. Segmented
libabigail and explicit modules also require plugin-aware staging.

## Bounded implementation and checks

`packaging/stage-runtime-cache.py` accepts selected elements from the mapping,
requires exact verified archive URL/hash identities, and streams independent
copies into BuildStream's original-alias mirror paths. It enforces a **64 MiB
aggregate limit**, bounded JSON, regular workspace inputs and a new destination.
Only hash/size-verified files are published. A failed run has no successful
report and must be retried into a fresh destination. Git and other source kinds
are explicitly deferred. No original source store is modified or hardlinked.

**30 targeted tests pass**: 14 mapping checks and 16 staging checks. Focused
independent review covered alias naming, exact identities, local modes/links,
bounded reads, checksum-before-publication and destination protection.

Actual qualification verifies all regular archive members for the selected tar
and ZIP sources, the exact expected gzip source edit, local wrapper bytes and
bootstrap link inventory. Cached-only readback matches all four output trees.
All **3,518 CAS objects / 13,491,255 bytes** were independently rehashed after
patching/readback; their content-addressed filenames match.

The host lacks usable FUSE. The existing copy-or-link runner alone is insufficient
for patches: CASD's own staging RPC initially failed. A separate launcher now
executes the **same bundled BuildBox 1.4.25 CASD** with a child PATH excluding
`buildbox-fuse`. Pinned BuildStream documents its **HardLinkStager fallback** in
this situation. The source-cache and patch checks above qualify that fallback;
no venv binary, installed package, sandbox or local-CAS setting was disabled.
Both launcher and bundled binary hashes are retained. This is still not the
historical builder or the target BuildBox 1.4.30 recipe.

All heavy qualification remained sequential with the established AC, disk,
host/GPU, memory and zero-swap guards. Successful full four-element source
checkout peaked at **135.44 MiB**; cached-only readback at **131.01 MiB**. No
memory-limit/OOM events occurred. Earlier export/argument/destination diagnostic
failures and the FUSE failure remain recorded; none is counted as a pass.

Foundation, m6-qualification, m7-clean, m7-preferences and master commits,
foundation default and application configuration hashes match before/after.
Shared GUI/CLI/MCP behavior and atomic/stale-save protections are unchanged.
No runtime component was compiled and no installed app was replaced.

## Next step

Reconcile the 322 unmapped graph entries, beginning with Git tag/history and
plugin-specific archive identities. Extend offline cache staging in bounded
batches only after identities are verified. Rehash the bootstrap OCI layer before
unpacking or use, then assess staged build resource feasibility before a runtime
rebuild. Complete corresponding source, historical/native-wheel provenance,
[M3 limitations](M3_FORMAT_STORAGE_SESSION.md), broader platform and human/release
acceptance remain open. Broad application review and GUI smoke were not repeated
for these packaging-only changes.
