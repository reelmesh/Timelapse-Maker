# M7 runtime source archives

**All 1,532 checksum-pinned archive URL/hash records in the deployed GNOME Platform/SDK inventories are collected and independently verified offline.** They correspond to 1,532 distinct SHA256 files totaling **1,223,578,965 bytes** under `build-native-m7-sources/runtime-archives/`. The original source URLs and hashes remain unchanged; filenames use the digest plus `.source` to avoid basename collisions.

This closes the generated inventories' archive-download gap, not complete runtime source reproduction. The manifests explicitly say they are generated inventories, not runnable Flatpak Builder manifests. Exact BuildStream project materials remain recorded separately in [runtime project sources](M7_RUNTIME_SOURCES.md).

## Inventory and collection

The Platform inventory contains 389 modules and 2,676 archive occurrences; the SDK contains 537 modules and 2,726 archive occurrences. Deduplication across both produces 1,532 archive records, including 1,430 crates.io sources and 102 other archives. The remaining deduplicated source kinds are **348 Git records, 83 patch records and 20 directory records**, retained with their exact original references and owning modules. The archive collector does not claim these are absent elsewhere or resolved by downloading unrelated archives; they need source-specific reconciliation.

[The collector](../packaging/collect-runtime-sources.py) accepts only SHA256-pinned credential-free HTTPS URLs. It refuses conflicting URL pins, checks cached bytes, uses descriptor-anchored no-symlink writes, and publishes verified downloads without replacing existing files. It never extracts or executes downloaded material. Normal bounds are 128 MiB per file and 500 MiB per invocation. Download attempts use an absolute POSIX timer; partial failed HTTP transfers count against the byte budget. HTTP errors remain explicit per-source results, so one failed endpoint does not discard the inventory.

A continuation report must identify the same original manifests and pins. Cached content is rechecked; prior unresolved endpoints are retained rather than retried repeatedly, and deferred work resumes within the next bounded batch. Sources matching previously collected materials were reused by SHA256. GNU direct-endpoint failures were recovered through checksum-preserving GNU mirrors, with original URLs retained and acquisition records saved.

Example bounded collection into a new report:

```sh
python packaging/collect-runtime-sources.py \
  --report build-native-m7-sources/runtime-archive-reports/new-batch.json \
  --max-download-mib 500 --seconds 180
```

The report always marks complete corresponding source as false, regardless of archive count. Successful execution means the inventory/report was written; inspect its `collection.statuses` for verified, unresolved and deferred rows.

## Oversized source and checks

The one oversized archive is Firefox **140.17.0esr**, used by `sdk/mozjs.bst` in both inventories. Its **637,640,276-byte** source was collected separately using a 1 MiB streaming buffer under the existing memory/swap, AC, disk and deadline guards. No collector or memory limit was raised. The normal collector deliberately retains its 128 MiB file bound; use the full-cache checksum list to recheck this exception with the other archives.

Firefox SHA256: `4d6ed3b18b2069c55bab12d8ba95da6013ac0b036d8a031df8b9f39a25d05c33`.
Guarded acquisition: `build-native-m7-source-gaps/qualification/firefox-source.json`, `firefox-scope.json` and `firefox-outer.json`. The download completed in 33.51 seconds, with 634.10 MiB charged peak and no memory-limit/OOM events or guard stops. Final independent verification streamed its hash rather than loading it into memory.

**14 focused tests pass** for deduplication, conflicting pins, endpoint restrictions, verified cache reuse, corrupt downloads, symlink/race preservation, transfer accounting, hard download deadlines and report retention/continuation after broken HTTP responses. Independent offline verification forbade network access for the 1,531 ordinary cache entries and stream-verified the oversized entry. Exact file-set/count/size checks also pass.

```sh
cd build-native-m7-sources/runtime-archives
sha256sum -c ../runtime-archive-reports/OFFLINE_SHA256SUMS
```

The first batch's old timing guard stopped starting downloads rather than enforcing a whole-request deadline; independent review caught that and the guarded timer regression now passes. A task-local batch-3 reporting typo failed after verified downloads; its script and failure history were preserved, cached bytes reused, and all final files independently rechecked. Neither issue changed installed software or source pins.

[Machine-readable inventory](../packaging/runtime-source-archives.json) and `benchmarks/engine/m7-runtime-archives-validation-2026-11-29.json` record the full result. No runtime/application installation, BuildStream build, archive extraction, source checkout or media suite was run. Git/local-source reconciliation, recursive bootstrap/source-to-binary reproduction and the wider M7 release gates remain open.
