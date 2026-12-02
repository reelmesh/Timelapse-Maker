# M7 runtime local source reconciliation — 29 November 2026

All **103 local source records** in the generated GNOME Platform/SDK manifest inventory now have retained material: **83 patches and 20 local paths**. Owner-element definitions and their recipe includes identify **100 unique project matches**; three records retain both Freedesktop SDK and binary-seed contexts because the generated owner names omit junction identity. Nothing is silently assigned to a guessed root.

The collector writes only under `build-native-m7-sources/runtime-local/` and a new requested report. Installed builds, settings, original project archives and existing source inventories remain unchanged. This is source retention and integrity evidence, not a runtime rebuild or complete corresponding-source claim.

## Material and provenance

- [Local source inventory](../packaging/runtime-local-sources.json): every owner, exact project/revision/archive hash, matching local/patch/patch-queue source definition, recursively included recipe evidence, file path, mode, SHA256 and symlink target.
- [Validation evidence](../benchmarks/engine/m7-runtime-local-validation-2026-11-29.json): counts, collector/inventory hashes, focused checks, ambiguous contexts and preserved link targets.
- [Collector](../packaging/reconcile-runtime-local.py) and [focused tests](../tests/test_runtime_local_sources.py).

The existing eight pinned project archives are checked against [runtime source material pins](../packaging/runtime-source-materials.json). Sources are matched against the exact `elements/<owner>.bst` and its local includes. Patch queues match the requested `.patch` in the declared queue directory. Declared recipe Git sources must match exact generated-manifest URL and revision pairs; URL aliases are expanded only from retained project configuration and its local includes. Missing refs, unknown aliases and conflicting URL/ref pairs reject the candidate. Seven contexts also retain manifest-only Git identities (usually submodule entries) explicitly as unvalidated by this local collector; a matched primary recipe does not claim submodule closure. Filename presence alone never establishes ownership. Conditional source definitions are preserved as evidence; BuildStream expressions are not evaluated.

The **106 retained project contexts** contain 145 regular-file occurrences, 14 directory entries and ten symlink entries. Files and recipe evidence deduplicate to **255 SHA256-named blobs, 614,966 bytes** (three additional blobs from the initial reconciliation remain preserved). A source marked `dir` by the generated manifest may actually be a single local file; its original type is retained.

`blobs/<sha256>` contains the original bytes. Context `members` provides original paths and permissions; `tree_sha256` covers the canonical JSON list of members. Symlinks remain inert metadata with their exact target and target-byte SHA256, including bootstrap-root and relative targets. No symlink is created or followed, and no patch, project code or plugin is executed. To restore these source trees later, a separate safe staging operation must consume the tree metadata; the blob directory itself is not a build input layout.

Three records preserve both candidate projects:

| Source | Retained contexts |
| --- | --- |
| `elements/bootstrap/symlinks` | Freedesktop SDK and binary seed |
| `patches/bzip2/soname.patch` | Freedesktop SDK and binary seed |
| `patches/coreutils/coreutils-no-man-deps.patch` | Freedesktop SDK and binary seed |

These are explicitly `multiple-contexts-retained`, not uniquely resolved. All generated-manifest owners are covered; no local records or owners remain missing. The duplicate GNOME/Freedesktop `files/geoclue/sysusers.conf` resolves through its owner recipe to Freedesktop, rather than through a filename guess.

## Repeat the bounded check

The host collector uses Python and the already installed PyYAML 6.0.3; it adds no application dependency. PyYAML SafeLoader rejects aliases and unsafe tags. Archive/member totals, member count, recipe nodes/depth and include traversal are bounded. Only regular files, directories and inert symlink metadata are supported; duplicate paths, traversal, hardlinks, special files and descendants beneath links are rejected. Existing retained blobs are verified before reuse and are never overwritten.

```sh
python packaging/reconcile-runtime-local.py --report /tmp/runtime-local-new-report.json
python -m pytest -q tests/test_runtime_local_sources.py
```

Choose a new report filename. Existing blobs can be reused after integrity checks. Collection is offline and does not invoke BuildStream, builds, media processing or installed applications.

**20 focused tests pass.** Every selected member was compared again to its pinned archive; every retained recipe/content blob and context tree hash was rechecked from disk, and all eight original project archive hashes were reverified unchanged.

Remaining limits: three project-context ambiguities, seven contexts with manifest-only Git identities unvalidated here, unexecuted BuildStream graph/patch semantics, Git and other archive closure, complete bootstrap correspondence and controlled runtime reconstruction. No installed, platform, release or build qualification is implied.
