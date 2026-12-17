# M7 isolated toolchain qualification and project staging

The isolated host toolchain passed source checkout, a CAS artifact roundtrip and
an actual sandbox command. The pinned GNOME SDK/platform graph loads **718
elements with networking disabled**. This closes toolchain smoke and project
staging preparation, not the runtime rebuild or corresponding-source gate.
Evidence: `benchmarks/engine/m7-toolchain-staging-validation-2026-11-29.json`;
local receipts and sealed materials: `build-native-m7-toolchain/`.

## Qualified environment

`build-native-m7-runtime-rebuild/toolchain/venv` contains BuildStream **2.8.1**,
buildstream-plugins **2.7.0**, community plugins **2.4.0**, and the pinned graph's
Dulwich, Requests and TOMLKit dependencies. Installation reports retain download
URLs/hashes; `qualification/qualified-versions.txt` records the resolved packages.
The host uses Python **3.14.8**. Comparing the installed Python files against the
retained source archives matched **256 files**, excluding generated version
files. Compiled extension provenance is not established by that comparison.

The official BuildStream wheel bundles BuildBox CASD/run/Fuse **1.4.25**. It meets
BuildStream's CASD minimum **1.3.41** and the runner capability checks, but differs
from the FDSDK **target recipe** pin **1.4.30**. This is a qualified local host
environment, not a reconstruction of the historical CI builder. The receipt
keeps `versions_match_recipe` and `historical_builder_provenance_verified` false.

The host has no usable `/dev/fuse`. Qualification uses the same bundled
Bubblewrap runner with its supported **copy-or-link** staging mode through a
fixed, hash-recorded launcher. It does not disable the sandbox or mix BuildBox
versions. Source checkout, CAS import/checkout and a tiny shell action all pass
inside an isolated user/network namespace. Persistent caches and configuration
stay in the workspace; short-lived sockets use `/tmp` to fit Unix socket limits.
The helper cleans owned subprocess groups on failure, timeout and cancellation.

The graph also needs `lzip`. Version **1.26** was compiled from its already
hash-verified source with the host compiler, one job, and placed only in the
isolated venv. A compression/decompression roundtrip passed. Its source, binary
hash and compiler identity are recorded in `qualification/lzip.json`.

## Staged projects and graph

`packaging/stage-runtime-projects.py` stages exact archives into a new destination,
checks bounded decompression before tar parsing, rejects unsafe members/links,
and applies the two retained GNOME patches with exact before/after hashes and
zero fuzz. It configures local junction workspaces and isolated caches, disables
remote cache servers and remote execution, and limits scheduling to one job.
Direct source networking must additionally be restricted by the caller.

The accepted tree is **`build-native-m7-runtime-rebuild/project-v3`**: nine
projects and seven local junction workspaces. The supplemental manifest
`packaging/runtime-staging-junctions.json` retains GNOME's exact
freedesktop-sdk-extra revision `1c3778a286f87e2202d9af7b92542e5d49d50929`, its
227,041-byte archive and SHA256. Its parent FDSDK override and nested community
plugin pin are checked. Original archives and earlier source kits are preserved.

With x86_64 selected and x86_64_v3 disabled, `bst show --deps all` for
`sdk-platform.bst` and `sdk.bst` succeeds in a network namespace: **718 elements**,
including **595 fetch needed**, **118 waiting** and **5 buildable**. Thus the graph
loads, but the collected source stores have not yet been imported into its cache.
The final receipt is `qualification/graph-v4.json`. Earlier diagnostic attempts
are retained: missing Dulwich, an unstaged extra junction and missing lzip were
resolved. Earlier smoke failures recorded a CLI flag, checkout proof-path and
FUSE requirement; only the final v4 run is claimed as successful.

## Checks and preservation

**47 targeted tests pass**: 25 staging checks and 22 toolchain checks, including
archive boundaries, exact patching, supplemental junction identity, launcher
selection, bounded subprocess handling and failure receipts. Focused independent
agent reviews were completed; no broad application review was performed.

All guarded jobs retained MemoryHigh 1280 MiB, MemoryMax 2048 MiB, swap zero,
early stop 1536 MiB, disk reserve 5 GiB, host reserve 3 GiB, GPU reserve 512 MiB
and AC checks. Final sandbox smoke peaked at **130.37 MiB**; graph loading at
**185.49 MiB**; isolated lzip build at **177.95 MiB**. These jobs recorded no
memory-limit or OOM events. This does not establish full-build resource needs.

Before/after checks match foundation, m6-qualification, m7-clean, m7-preferences
and master commits, the foundation default and application configuration hashes.
No installed build, shared GUI/CLI/MCP operation, atomic save or stale-save
protection was changed. Application smoke was not repeated for packaging tools.

## Next bounded step

Map the evaluated graph's source identities and local paths to the retained
material, resolve the three ambiguous local-source contexts, and prepare a
small offline source-cache import rehearsal. Handle segmented Git stores and
any required tag/history semantics explicitly. Rehash the retained bootstrap OCI
layer before unpacking or use. Carry the copy-or-link launcher forward explicitly
for subsequent sandbox jobs; the graph-load command itself did not need it.

Do not start a full runtime rebuild until those prerequisites and a staged
resource-feasibility check pass. Historical builder/native-wheel provenance,
complete source closure, user/platform/release acceptance and the existing
[M3 limitations](M3_FORMAT_STORAGE_SESSION.md) remain open. No release is made.
