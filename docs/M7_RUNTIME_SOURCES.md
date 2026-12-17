# M7 runtime project source materials

Continuation: [runtime archive collection](M7_RUNTIME_SOURCE_ARCHIVES.md) and [bootstrap/native-wheel follow-up](M7_NATIVE_RUNTIME_GAPS.md) add pinned inputs and verification. Earlier boundaries below describe the original project-recipe collection.

The exact BuildStream project behind the installed GNOME 51 runtime/SDK is now identified and collected, along with its selected builder/plugin/bootstrap recipe sources. **Eight archives (4,565,732 bytes)** are retained under `build-native-m7-sources/runtime-project/`. These are source recipes and project files, not a complete mirror or reproduction of every runtime dependency.

## Provenance chain

Both installed Flatpak commit records identify their source as `51.1-66-gdb69d872b`. The official [GNOME commit API](https://gitlab.gnome.org/api/v4/projects/GNOME%2Fgnome-build-meta/repository/commits/db69d872b) resolves this to `db69d872ba90a7bb96b53bbcc8a88ea8e9c6c9f0`; its exact source archive includes BuildStream elements, patches, plugins, bootstrap references and CI definitions. The local signed OSTree records and API response are preserved with checksums.

| Material | Exact revision / version | Evidence |
| --- | --- | --- |
| GNOME build metadata | `db69d872ba90a7bb96b53bbcc8a88ea8e9c6c9f0` | Installed runtime/SDK commit subjects and official API resolution. |
| Freedesktop SDK project | `114ae909ec9881958bd507c8b4414aa33f758d2b` | GNOME `elements/freedesktop-sdk.bst`; GNOME's patch queue is included in its own archive. |
| CI builder-image recipes | `0fadcdcabdb66c7b6cd3721072fd41abe38f5c10` | GNOME `.gitlab-ci.yml` image identifier; the builder project pins the same Freedesktop SDK revision. |
| Bootstrap binary-seed recipes | `8ed60c4787dfae5972514f87b7f0d4f6e8e643fc` | Freedesktop SDK bootstrap source's tracked image tag. This collects the corresponding recipe source, not proof of source-to-image reproduction. |
| BuildStream | `94f476e9fbb9a89094b6af59497fc5fcf73f6775` (2.8.1) | Freedesktop SDK `elements/components/buildstream2.bst`. |
| BuildStream plugins | `2681232038711d5c3d4ef1ecc962321c33ec72c1` (2.8.0) | Freedesktop SDK and builder-image plugin junctions. |
| GNOME BuildStream plugins | 2.7.0 | GNOME plugin junction's exact archive URL and SHA256. |
| Community plugins | 2.4.0 | Exact archive URL/SHA256 shared by GNOME, Freedesktop SDK and builder recipes. |

Both plugin versions are retained because the source projects pin different inputs; no version was silently substituted. [Machine-readable provenance](../packaging/runtime-source-materials.json) records every source URL, archive hash/size, parent reference and exact installed runtime commit.

## Targeted verification

The two installed runtime commits and their previously collected manifest/metadata hashes still match. All eight archives were inspected without extraction or execution: 7,395 members have unique relative paths, and each archive has one root directory. Six exact project-reference checks and both upstream-pinned plugin archive checksums pass. Git snapshot archives are tied to full revision URLs and their received bytes are SHA256-recorded; no independent upstream archive signature was supplied.

Recheck the retained materials locally:

```sh
cd build-native-m7-sources/runtime-project
sha256sum -c MATERIALS_SHA256SUMS
```

Results are recorded in `benchmarks/engine/m7-runtime-sources-validation-2026-11-29.json`. No runtime, application installation, package version, GUI/CLI/MCP behavior or original photo was changed.

## Remaining boundaries

The x86_64 bootstrap recipe pins OCI manifest digest `cc3395813209a6a6da63989a99c0463ec1eb67e5c90b68063a508b6d6b2640cc`; its image/layers and recursive bootstrap source chain are not collected or verified here. The CI image recipe/tag is known, but its exact deployed image digest and transitive build inputs remain unverified. The runtime's 389-module platform and 537-module SDK inventories still need their full source sets if undertaking complete runtime reproduction. No BuildStream build, offline source checkout, runtime reconstruction or distribution clearance is claimed.

The previous gap of an unidentified/missing top-level BuildStream project is closed. Runtime-wide source and bootstrap closure remains open alongside native-wheel provenance and the other release gates.
