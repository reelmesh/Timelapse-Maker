# M7 bounded libabigail capture

29 November 2026. The final outstanding runtime Git record is now verified.
Current coverage is **348 inventory records / 346 distinct URL/commit identities**,
with all **17 explicit modules matched across 39 owner/parent relationships**.
Earlier sealed material kits and installed applications are preserved.

## Bounded representation and verification

The exact libabigail commit is `768011858b2f4742ca41cda5808ed88678f0eca6`, with
root tree `70b82bb365abc1290049257346a7ad7ce136f53a`. The server's recorded Git v2
capabilities support filtered fetches. A shallow `blob:none` request captured
the commit and trees; subsequent requests captured all **2,763 distinct blobs**.

The result uses **45 independent blob stores**, each limited to **128 MiB**.
The largest accepted store is **126.61 MiB**. Three oversized attempts were stopped
and retried with smaller blob groups; failed stores are excluded from accepted
material. Combined accepted metadata, verification view and blob stores total
**531,479,521 bytes**. This is a segmented representation; the previous monolithic
collector's 500 MiB cap has not been raised or disabled.

Every accepted store passed full Git integrity checking. Final verification
rehashed the stores, copied metadata into a fresh view with promisor markers
removed, and checked the complete object graph offline. The clean entrypoint is
`build-native-m7-sources/libabigail-segmented/verify-0000.git`; its alternate-object
references are relative and confined to the accepted stores in the same kit.
Keep this directory structure together. The metadata capture remains unchanged
if final verification is interrupted, allowing a fresh verification view on retry.

The tree contains `big-tests` at commit
`c8afa6c77adb510cae0a84b5ed94296a10ee58d3`. It is not an explicit staged module in
the pinned recipe/plugin model, so it is recorded without fetching it. There are
now **68 other Git links** across captured sources that those plugins do not stage.
This is not recursive upstream source closure. Libabigail's Git blobs were verified;
an additional LFS-pointer scan was not performed for this supplemental capture.

## Qualification and materials

**34 focused tests pass** for segmented collection and rebuild preparation.
Independent review verified interruption recovery, source identity/status binding,
archive bounds and recipe lookup. Real filtered/blob fetches, per-store integrity
and final no-promisor connectivity passed under the existing guards. No source
code was checked out or executed.

MemoryHigh remains 1280 MiB, MemoryMax 2048 MiB, swap disabled and the early stop
1536 MiB; disk, host/GPU reserve and AC-power checks remain enabled. Before/after
checks preserve foundation, master, m6-qualification, m7-clean and m7-preferences
installed commits, the foundation default and user settings.

- Collector: `packaging/collect-segmented-git.py`
- Segmented receipt: `packaging/runtime-libabigail-capture.json`
- Updated aggregate captures/modules: `packaging/runtime-git-captures.json`, `packaging/runtime-git-modules.json`
- Supplemental kit: `build-native-m7-sources/libabigail-segmented/`, with `MATERIALS_INDEX.json` and `SHA256SUMS`
- Raw qualification: `build-native-m7-libabigail/qualification/`
- Aggregate evidence: `benchmarks/engine/m7-libabigail-rebuild-preparation-validation-2026-11-29.json`

## Runtime rebuild preparation

The guarded [preparation audit](M7_RUNTIME_REBUILD_PREPARATION.md) passed against
the actual retained recipes and refreshed source receipts. It records exact
BuildStream/BuildBox prerequisites and an isolated x86_64 rebuild sequence with
x86_64_v3 disabled. It does **not** declare the runtime ready to build.

Remaining prerequisites are the qualified tool/sandbox environment, effective
BuildStream graph evaluation, resolution of three local-source project contexts,
isolated source-cache import/staging and bootstrap-layer revalidation before use.
BuildStream/BuildBox executables are absent from the current PATH. No workspace
for the proposed runtime build, tool installation, runtime build or publication
was created by the audit.

GUI, CLI and MCP continue to share the same application operations. Atomic saves,
stale-save protection and renderer behavior are unchanged. Historical toolchain/
bootstrap reproducibility, [M3 limitations](M3_FORMAT_STORAGE_SESSION.md), broader
hardware/platform and human/release acceptance remain open. Full corresponding
source and runtime reproducibility are not claimed.
