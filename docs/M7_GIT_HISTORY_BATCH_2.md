# M7 bounded Git history batch 2

All **16 selected Git identities** verified: eight existing captures needing tags
and eight previously unmapped Python dependencies. The batch contains ten
annotated tags and six lightweight tags, **2,212,741 bytes** total. Every tag
peels to the pinned commit and every repository passes full Git verification.
All selected refs have zero offset. No prior repository or receipt was replaced.

Evidence: `benchmarks/engine/m7-git-history-batch2-validation-2026-11-29.json`.
Local captures, receipts and sealed material: `build-native-m7-history-batch2/`.

The cumulative `packaging/runtime-git-history-captures.json` now holds **34
identities** and binds the earlier receipts. Reconciliation uses that full index:
**185 entries remain unmapped** (139 Git repositories, 18 tar, 12 Git modules,
seven CPAN, three PyPI, three Cargo, two remote and one Anitya). The original
missing-tag backlog falls from 321 to **313 occurrences**. These measure different
gaps and are not additive package counts. Identity capture does not qualify every
element's source cache or module-parent relationships.

The newly captured **Calver** dependency passes a real BuildStream source checkout
with networking disabled, then identical source-cache readback with an empty
mirror. Verification checks its tracked file bytes, Git version metadata, capture
hashes and CAS objects. As before, staged `.git` is intentionally metadata-only;
complete captured repositories remain separate. Full component builds and
arbitrary staged Git blob queries are not qualified.

The collector and reconciliation helpers match their previously sealed versions.
Their prior **30 targeted unit checks** were not rerun. Focused review checked
selection identity, exclusions, limits and actual receipt counts; this batch's
capture and offline checks are new evidence. Existing limits remain 16 sources,
32 MiB per repository, 128 MiB aggregate and 45 seconds per Git command, plus the
unchanged AC, memory, zero-swap, disk and host/GPU guards. Heavy jobs remained
sequential; successful jobs recorded no memory-limit or OOM events.

Foundation, all installed branches, default selection and application settings
match before/after. Shared GUI/CLI/MCP behavior and atomic/stale-save protections
are unchanged. Next: continue bounded remaining Git and exact archive collection,
then module/plugin cache qualification. Full runtime rebuilding, corresponding
source closure, historical/native-wheel provenance, [M3 limitations](M3_FORMAT_STORAGE_SESSION.md)
and human/platform/release gates remain open. Broad application review and GUI
smoke were not repeated for this source-material-only batch.
