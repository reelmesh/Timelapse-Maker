# M7 Git tag/history and unmapped-source reconciliation

This slice reconciles **125 of the 322 previously unmapped graph entries** and
qualifies two real Git source-cache cases: bzip2's annotated release tag and
Readline's six-commit interval after its release tag. Both pass offline checkout
with their recipe patches, then identical readback from an empty source mirror.
Foundation, all installed branches, the default and application settings remain
unchanged. Shared GUI/CLI/MCP operations and atomic/stale-save behavior are untouched.

Evidence: `benchmarks/engine/m7-git-history-validation-2026-11-29.json`;
local receipts and sealed material: `build-native-m7-history/`.

## Reconciliation results

`packaging/reconcile-runtime-unmapped.py` supplements the previous mapping:

| Newly reconciled evidence | Entries |
| --- | ---: |
| Local, patch and patch-queue bytes verified against pinned project archives | 51 |
| Git-module or Go-module URL/commit records matched | 60 |
| Derived archive URL/checksum records matched | 8 |
| All identities in a Cargo source matched | 5 |
| OCI repository/manifest identity matched | 1 |
| Still unresolved | 197 |

The remaining 197 entries comprise 151 Git repositories, 18 tar sources,
12 Git modules, seven CPAN, three PyPI, three Cargo, two remote and one Anitya
source. The receipt retains exact identities and reasons. These are source
occurrences; one Cargo entry may contain many dependency identities.

Local proofs freshly hash-check the retained project archives and compare staged
member bytes, modes and links. Other matches are inventory identity evidence,
not new source-cache qualification. Module parent relationships still need to
be checked against the evaluated graph; the OCI layer still needs rehashing before
use. Existing source stores and manifests are preserved.

`packaging/reconcile-runtime-history.py` audits all **499 git_repo occurrences**
without fetching or modifying repositories. The original captures yield **339
missing tags**, **nine plain-commit metadata matches**, and **151 unmapped
identities**. Results are deduplicated for probing. Nonzero shallow or merge
histories stay unresolved rather than being inferred from a commit hash.
The two supplemental captures below address two of those missing-tag occurrences;
**337 remain without qualified tag/history capture**. The original audit is
retained as the pre-capture baseline.

## Two qualified supplemental captures

`packaging/runtime-git-history-materials.json` records new independent repositories,
file hashes, exact upstream identities and qualified graph occurrences:

- **bzip2:** upstream annotated tag `bzip2-1.0.8`, tag object
  `75a94bea3918e612b879d6a11ca64b8689526147`, peels to the pinned
  `6a8690fc8d26c815e798c588f796eabe9d684cf0`; zero offset.
- **Readline:** upstream lightweight tag `readline-8.3` points to
  `447b8290b3e2e2d117dc8e9cdb83b0dc6448a638`; the pinned tip
  `f95e81428a77b37d83e56c0c7099956e8a7adfc8` is exactly six linear commits
  later. The original Savannah URL redirects to its official
  `https.git.savannah.gnu.org` endpoint; that endpoint was inspected and recorded,
  without enabling arbitrary redirect following.

Each capture had a 64 MiB repository/batch bound, 60-second command timeout and
full Git object verification. The new stores total **4,871,437 bytes**. No tag
was fabricated and no described recipe ref was rewritten. Bzip2 uses depth one;
Readline uses a bounded depth-seven fetch with ancestry/count checks. Neither
claims full upstream repository history.

The exact community `git_repo` plugin stages both sources from independent
mirror copies, applies the pinned patches and imports them into CAS with networking
disabled. Empty-mirror readback verifies actual cache reuse. Verification compares
all tracked file bytes to captured blobs with the exact expected patch changes,
checks tag objects, HEAD, described refs and commit counts, and rehashes all **2,718 CAS objects / 14,193,614 bytes**.

The plugin intentionally stages commits, trees and symlink blobs in `.git`, while
regular file content is populated from the mirror into the worktree. Consequently,
a full `git fsck` of staged `.git` fails by design; that diagnostic is retained.
Full verification passed for the separate captured repositories. Staged `.git`
is **not a self-contained Git repository**; arbitrary Git blob queries and full
component builds remain unqualified. The pinned plugin was not changed.

## Checks and next step

**26 targeted tests pass**, with focused independent review. Existing AC, disk,
host/GPU, memory and zero-swap guards remained active and heavy jobs sequential.
The real bzip2 checkout peaked at **142.06 MiB**, Readline at **145.45 MiB**;
both cache-only readbacks peaked below 124 MiB. No memory-limit/OOM event occurred.
The supplemental repositories, checkouts, source-cache receipts and installed
before/after comparison remain available for review.

Next, reconcile/capture the remaining evaluated Git identities and tag/history
requirements in bounded batches, then close the remaining specialized archive
identities and module-parent relationships before expanding offline cache staging.
Bootstrap/resource qualification, full runtime rebuild, complete corresponding
source, historical/native-wheel provenance, [M3 limitations](M3_FORMAT_STORAGE_SESSION.md)
and human/platform/release gates remain open. Broad application review and GUI
smoke were not repeated for these packaging-only changes.
