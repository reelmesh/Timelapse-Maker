# M7 runtime Git configuration reconciliation — 29 November 2026

All **348 distinct Git source rows / 653 manifest-owner associations** in the exact
installed Platform and SDK manifests match their URL and original ref in the
hash-verified GNOME/Freedesktop-SDK project configuration. This closes the
configuration mapping gap; **it does not collect or verify those Git repositories**.
Installed builds, settings and runtime deployments are unchanged.

The generated inventory is [runtime-git-sources.json](../packaging/runtime-git-sources.json).
Each row retains the original manifest source, owners, full normalized 40-hex
commit, matching configuration node, include chain, source kind and unresolved
Git-object/submodule qualification flags. Both raw manifests are rehashed and
compared with the original inventory before reconciliation. Tags, branches,
abbreviated hashes and dirty refs are rejected; a descriptive ref is accepted only
when its trailing commit is already a full lowercase 40-hex value. This is pin
normalization, not proof that the commit exists remotely.

| Configuration evidence | Distinct Git rows |
| --- | ---: |
| `git_repo` | 291 |
| Explicit `git_module` | 17 |
| Go module Git refs | 38 |
| Cargo Git dependency pins | 2 |
| Pins inherited through includes | 31 |
| GNOME sources replacing FDSDK elements | 10 |
| Matching already-collected project snapshots | 0 |
| Unresolved exact configuration matches | 0 |

The categories after Cargo overlap the preceding source-kind rows. The eight
existing recipe/plugin archives are verified against their recorded SHA256s;
none has both the repository URL and revision of a runtime Git row. They must
not be counted as 348 collected repositories or as matching module snapshots.

GNOME's pinned FDSDK junction is checked against the collected FDSDK revision.
Both junction patches apply with `patch --fuzz=0` in a temporary directory:
one adds GNOME cache servers, one changes Ghostscript's local-zlib build flag.
Neither changes Git source URL/ref text. Before/after file hashes and exact patch
bytes are retained. Override mappings are recorded alongside GNOME owner nodes.

Local evidence under `build-native-m7-sources/runtime-git-reconciliation/`
contains **329 hash-recorded configuration/plugin files**, plus the two applied
junction patch files. The source-plugin files document the distinction between
repository pins, explicit submodule pins, Cargo and Go dependency pins. Source
`git_module` paths are recorded, but parent gitlinks, nested submodules, LFS
objects, Git tags/history and offline checkout completeness remain unverified.

The checker follows reachable includes and records the complete matching nodes;
it does not implement BuildStream's conditional/composition evaluator. In
particular, a matching conditional node is configuration evidence, not an
independent rebuild of the effective source configuration. The installed
manifest supplies the actual emitted source URL/ref being reconciled.

Run with the host Python and its existing PyYAML installation (no application
dependency was added). YAML aliases are rejected; each recipe is limited to
100,000 nodes and 80 nesting levels. Each owner traversal is limited to 100
include visits and 100,000 aggregate traversed nodes. Output destinations must be new:

```sh
python3 packaging/reconcile-runtime-git.py \
  --output /tmp/m7-git-reconciliation \
  --report /tmp/m7-git-reconciliation.json
python3 -m pytest -q tests/test_runtime_git_sources.py
```

**26 targeted checks pass**, covering immutable refs, exact URL/ref matching,
includes and missing/cyclic includes, junction overrides, Go/Cargo pins, snapshot
identity, archive integrity/path rejection, junction patch application/path
rejection, YAML alias/depth/node limits, repeated include budgets and full checked-in manifest-row coverage. The checker makes no network
requests and does not run BuildStream. Evidence:
[validation record](../benchmarks/engine/m7-runtime-git-validation-2026-11-29.json).

Remaining work is actual bounded Git object acquisition/verification and source
materialization, with explicit submodule handling, then the other runtime and
bootstrap closure gates. Configuration reconciliation alone is not corresponding
source completeness, offline reconstruction, runtime reproduction or release
qualification.
