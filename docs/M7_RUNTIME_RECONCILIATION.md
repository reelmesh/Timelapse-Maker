# M7 runtime Git/local-source reconciliation

29 November 2026. This slice reconciles the installed runtime manifests against
the previously retained, pinned project recipes. It supplements the earlier
[source materials](M7_NATIVE_RUNTIME_GAPS.md); it does not close the release gate.

## Results

| Material | Verified coverage | Remaining limitation |
| --- | --- | --- |
| Git configuration | All 348 source records, across 653 manifest-owner associations, match exact recipe URL/ref identities | Configuration matching does not establish object or recursive submodule availability |
| Local sources | All 103 records retained: 83 patches and 20 local paths; 100 unique matches and three records with both possible contexts retained | Generated owner names omit junction identity for symlinks, bzip2 and coreutils |
| Local provenance | 106 contexts, 255 active content/recipe blobs totaling 614,966 bytes; eight original project archives reverified | Seven contexts explicitly retain additional manifest-only Git identities that the local collector does not validate |
| Git objects | Exact libffi and zlib-ng commits fetched, trees and objects verified offline, tar archives hashed | Remaining 346 Git records are not collected; neither selected tree has submodules |

Local files, modes and symlink targets are retained as inert content and metadata.
Archive links are never followed, patches are not executed, and three older
collection blobs are preserved. Both collectors reject conflicting identities;
the Git collector bounds YAML loading, recursion and include traversal. These
tools preserve recipe conditionals as evidence rather than implementing the full
BuildStream evaluator.

The Git qualification captured libffi commit
`12ffd1f9dc56fcea79d2f742f424301ae668d663` and zlib-ng commit
`12731092979c6d07f42da27da673a9f6c7b13586`. Each is a bare shallow repository
without checkout, hooks, source execution or historical commits. Exact commits,
root trees, shallow boundaries, gitlinks, `git fsck --strict --full` and archive
SHA256 values were checked. This runtime libffi pin is separate from the older
libffi recipe associated with the cffi wheel.

## Targeted validation and materials

**46 focused tests pass** (20 local-source and 26 Git-source tests). Independent
review identified and then verified fixes for missing/wrong repository identity
and unbounded YAML aliases. Negative fixtures now return unresolved. No broad
application review, build or media suite was run for this materials-only change.

The guarded two-repository acquisition completed in 2.427 seconds with 36.78 MiB
charged peak and zero memory-limit events or guard stops. Existing memory, swap,
power, disk and host/GPU reserve guards remain in force for collection/packaging.

- [Local collector and evidence](M7_RUNTIME_LOCAL_SOURCES.md)
- [Git configuration reconciliation](M7_RUNTIME_GIT_SOURCES.md)
- Aggregate receipt: `benchmarks/engine/m7-runtime-reconciliation-validation-2026-11-29.json`
- Supplementary material kit: `build-native-m7-reconcile/materials/`, with `MATERIALS_INDEX.json` and `SHA256SUMS`
- Raw qualification receipts: `build-native-m7-reconcile/qualification/`

The kit includes collector code/tests, inventories, content blobs, configuration
evidence, two bare repositories and source tar files. Verify from its directory
with `sha256sum -c SHA256SUMS`. Host-side collectors use the already installed
PyYAML; no application dependency was added. Prior kits are preserved.

Installed foundation, master, m6-qualification, m7-clean and m7-preferences commits,
the foundation default selection and user settings are compared before/after
packaging. No GUI, CLI, MCP, project storage or renderer behavior changes here;
the previously qualified shared operations and atomic/stale-save protections
remain intact. No application is rebuilt, installed, tagged or published.

## Next release work

Collect the remaining pinned Git objects and their required submodules under
the same resource guards, resolve the three ambiguous local project contexts,
then establish a controlled runtime rebuild. Original native-wheel compiler and
container provenance, broader platform/human acceptance and the documented
[M3 limitations](M3_FORMAT_STORAGE_SESSION.md) remain open. Full corresponding
source and reproducible runtime closure are not claimed by this receipt.
