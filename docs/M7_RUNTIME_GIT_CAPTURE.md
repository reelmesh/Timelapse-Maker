# M7 runtime Git source capture and module verification

Follow-up: [bounded libabigail capture](M7_LIBABIGAIL_CAPTURE.md) closes the last Git record. The results below preserve this earlier qualification snapshot.

29 November 2026. This continues [configuration reconciliation](M7_RUNTIME_RECONCILIATION.md)
using the same 348 exact source identities from the installed runtime manifests.
Collection receipts distinguish verified objects from unavailable sources; neither
configuration matching nor an attempted download counts as captured source.

## Result

**347 of 348 inventory records are captured and verified**, representing **345 of
346 distinct URL/commit identities**. Two descriptive-ref aliases share existing
identities; all original refs and owner associations are retained. Every record
was attempted. The sole unresolved source is libabigail: its incoming pack crossed
the 500 MiB per-source bound, so it was stopped and excluded from accepted material.
Its exact commit and failure remain in the capture inventory; no limit was raised.

**All 17 explicit module records pass across 39 owner/parent relationships.** Every
explicit pin matches its parent Git link. Another 67 Git links are recorded as not
staged by these pinned plugins. No possible LFS pointer text was found in the
accepted trees; this is not an independent guarantee about upstream LFS services.

**42 focused tests pass**. Independent review covered cache identity/symlinks,
subprocess cancellation, bounded collection, receipt/inventory binding and alias
coverage. The final collector reverified the first Linux capture offline. Checked
HTTPS redirect retries recovered GitLab/GNU sources; advertised branch history
provided the exact Fedora/VideoLAN pins, which passed subsequent offline checks.
The installed Git rejected the retry helper's FETCH_HEAD pseudoref update; those
intermediate failures are preserved rather than counted as successes. Final
acceptance comes from the standard collector's offline commit/tree/fsck checks.

Remaining work: a bounded collection strategy for libabigail, then effective
BuildStream source staging and controlled runtime rebuild qualification. This
slice does not close corresponding-source or release acceptance.

## Capture policy

The collector retains bare repositories, with no checkout, hooks, source execution,
credential prompts or inherited Git configuration. Each source is fetched by its
full pinned commit, verified with offline `git fsck --strict --full`, and inspected
for its root tree, Git links and possible LFS pointer text. Cache reuse requires
the original URL/commit identity and rejects symlinks and alternate object stores.
Receipts are written atomically and bound to the exact inventory checksum.

Each acquisition uses a separate guarded scope: MemoryHigh 1280 MiB, MemoryMax
2048 MiB, swap disabled, 1536 MiB early stop, 5 GiB disk reserve, 3 GiB host reserve,
512 MiB GPU reserve and AC power required. Git commands have a 90-second timeout
and source/batch storage is monitored against 500 MiB limits. Failed acquisitions
remain explicit and do not silently substitute branch heads or newer releases.

Automatic HTTP redirects are disabled. Qualification retries use narrowly checked
HTTPS destinations for GitLab's `.git` suffix and GNU's HTTPS Git endpoint, retaining
the original source identity and exact commit. Fedora/VideoLAN servers can reject direct
unadvertised pins; its bounded fallback fetches advertised branch history and still
requires the original commit to be present. Retrieval details and header hashes
are retained in the receipts. These exceptions do not enable general redirects.

## Submodule semantics

The pinned `git_repo` and `git_module` plugins do not automatically stage every
nested submodule. The verifier therefore checks the 17 explicit module records
against their owner recipes and captured parent Git links. A differing explicit
module pin is recorded as an override rather than falsely reported as a matching
parent link. Ambiguous/missing parents or unavailable module objects stay unresolved.

Other tree Git links are recorded separately as not staged by these plugins.
This is verification of the explicit recipe relationships, not a claim that every
upstream recursive submodule or LFS payload has been collected. Recipe conditional
evaluation, complete BuildStream graph reconstruction and a runtime rebuild remain
separate release gates.

## Evidence and preservation

- Collector: `packaging/collect-runtime-git.py`
- Module verifier: `packaging/verify-runtime-git-modules.py`
- Capture inventory: `packaging/runtime-git-captures.json`
- Module relationships: `packaging/runtime-git-modules.json`
- Qualification: `build-native-m7-git-capture/qualification/`
- Verified material index/checksums: `build-native-m7-sources/runtime-git-capture/`
- Aggregate receipt: `benchmarks/engine/m7-runtime-git-capture-validation-2026-11-29.json`

Only verified repositories appear in the material index. Failed partial fetches
are excluded from accepted material and retained for diagnosis. Earlier material
kits are preserved. The foundation, master, m6-qualification, m7-clean and
m7-preferences installed commits, foundation default and user settings are compared
before/after this work. No application build, install, tag or publication occurs.

GUI, CLI and MCP retain their shared operations; project atomic-save/stale-save
protections and renderer behavior are unchanged. The existing
[M3 limitations](M3_FORMAT_STORAGE_SESSION.md), native-wheel historical compiler/
container provenance, three ambiguous local source contexts, broader platform and
human acceptance remain open. No broad application or media suite is repeated for
this source-material-only change.
