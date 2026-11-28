# CUDA cold-launch memory investigation — 27 November 2026

**Follow-up:** [1,280 MiB soft reclaim](CUDA_SOFT_RECLAIM.md) subsequently completed the controlled cold-copy workload within the unchanged diagnostic budget. The baseline failure and evidence below remain historical results.

The controlled cold application/runtime launch reproduced a high charged-memory peak: **1,541.313 MiB**. The existing **1,536 MiB diagnostic safeguard stopped it during the first pass**, well below the 2 GiB hard limit. This is a safely stopped investigation, **not a completed cold-playback qualification**. No swap or memory-limit/OOM event occurred.

At the highest sampled current charge, file-backed memory accounted for about **1,109 MiB**, versus **417 MiB anonymous memory**. Reopening the same private files while warm completed five minutes at **24.0000 fps**, with a **642.023 MiB** charged peak and similar anonymous memory. This establishes that cold file-cache charges can produce a peak of the previously observed magnitude without a comparable rise in anonymous buffers. It does not reconstruct the exact composition of the historical [1,484.824 MiB two-hour peak](CUDA_TWO_HOUR_AC_SOAK.md).

## Results

Both valid runs used identical copies, settings and corrected launch configuration: 115 full-resolution 4592×2584 JPEGs, Deflicker strength 0.6/window 31 with the same reference area, CUDA correction, 1280×720 display frames and the 128 MiB cache forcing eviction/rebuild.

| Measurement | Cold private files | Same private files, warm |
|---|---:|---:|
| Outcome | Early-stop safeguard | Completed |
| Kernel-recorded app charged peak | 1,541.313 MiB | 642.023 MiB |
| Highest sampled current charge | 1,538.188 MiB | 640.387 MiB |
| Snapshot time / phase | 14.478 s / first pass | 286.184 s / playback |
| Nearby `anon` | 417.324 MiB | 420.832 MiB |
| Nearby `file` | 1,108.957 MiB | 204.500 MiB |
| Nearby `kernel` | 10.797 MiB | 8.016 MiB |
| GUI + worker RSS peak | 761.555 MiB | 766.105 MiB |
| Measured playback | Not reached | 300.042 s / 7,201 frames |
| Painted fps / loops | Not qualified | 24.0000 / 62 |

The warm run passed ready/presented frame order, pause/resume, clip change and reset. It recorded one sequential CUDA worker, no held frames or focus loss, a 69.049 ms maximum paint gap and a 52.212 ms maximum loop gap. After reset, charged memory was **197.816 MiB**, including 122.492 MiB anonymous and 70.469 MiB file-backed memory. Its broader supervisor-descendant RSS peak was 1,049 MiB, below the unchanged 2 GiB stop; this is distinct from GUI + worker RSS.

![Cold and warm launch memory](../benchmarks/engine/cuda-cold-launch-2026-11-27.png)

The left plot shows one-second current-charge samples plus the cold stop snapshot. The right compares snapshots from different phases, not simultaneous allocations. Category/current/peak reads are not atomic: the nearby category totals need not equal current charge or the kernel peak. `shmem`, `file_mapped`, `file_dirty` and `inactive_file` overlap the top-level categories; they must not be added to `file`.

## What was made cold

The installed Flatpak's merged `/app` and `/usr` trees, including GPU/runtime extensions, were copied to new private inodes under ignored `build-native-foundation/cuda-cold-launch/payload`. All **31,613 regular files / 4,498,229,473 bytes** were SHA-256 verified. Preparation used 18 batches in separate 2 GiB, zero-swap scopes; the largest charged preparation peak was 312.559 MiB, with no memory events. Each copy was synced before advising only that private file's cache pages away. Originals and globally shared caches were never flushed or advised away.

Before the valid cold run, `mincore` confirmed **zero resident data pages** across 1,117,709 payload pages and 92,442 photo-copy pages. The 115 diagnostic photos came from the earlier [input-cache comparison](CUDA_CHARGED_MEMORY.md); the remaining catalog entries still linked to the read-only originals. No application binary, pixel-processing path, installed package or production cache policy changed.

Flatpak's `--app-path` and `--usr-path` overrides mounted the private trees. These overrides relocate normal extensions under `/run/parent`; library discovery therefore needed an explicit private `/usr` GPU-extension search path, as described in the [Flatpak command reference](https://docs.flatpak.org/en/latest/flatpak-command-reference.html). The **initial fixture attempt failed to locate `libcuda.so.1`** and is retained as a setup failure, not a performance result. After correcting only the diagnostic launch environment, private-copy residency was reset and verified zero again before the valid cold run.

Live warm-run `/proc` mappings and mount information verified 197 distinct GUI paths and 24 native-worker paths against private-copy inodes, including the CUDA driver and PTX compiler. None of those mapped paths used `/run/parent`. The cold run used the same corrected launcher, but exited before live mapping capture; its provenance is supported by that configuration, not a separate captured cold mapping inventory.

After the cold run exited, a read-only residency query found **562.910 MiB of payload pages and 361.102 MiB of photo pages resident**. No cache eviction occurred before the warm comparison. Those post-exit residency counts are not an exact decomposition of the earlier cgroup peak. Linux assigns page-cache charge ownership when pages are instantiated; reuse in another cgroup need not become a new charge there. See [kernel memory accounting and ownership](https://docs.kernel.org/admin-guide/cgroup-v2.html#memory-ownership).

## Interpretation and next work

The cold snapshot contained **1,024.492 MiB of inactive file pages**, alongside 84.316 MiB shared memory and 116.375 MiB dirty file data. The file total includes libraries, input cache and generated preview files, not exclusively source photos. Similar anonymous memory in the two runs, comparable RSS and the large file-charge difference support a cache-accounting explanation for this reproduced peak. They do not assign exact charges to individual libraries or prove that every file page could be reclaimed immediately.

The safeguard is working, but cold startup still fails its diagnostic budget. **Keep the 1,536 MiB early stop and 2 GiB hard limit unchanged.** Next assess how cold startup and disposable-cache lifetime can fit within those budgets, including whether controlled soft memory pressure can reclaim clean file pages without compromising playback or desktop responsiveness. No reclaim policy, higher cap or further cold run was introduced in this investigation. Do not infer that reclaim will be sufficient merely from the `inactive_file` count.

This was a cold-copy application/runtime/source launch, **not a cold boot**: the host kernel, loaded GPU driver, shared host files and driver disk caches were not reset. The five-minute warm run does not extend duration qualification beyond the earlier two-hour soak. AMD, broader source/storage coverage and the separately observed desktop-interaction stall remain open.

## Safeguards, integrity and evidence

Both runs retained verified app-wide **2 GiB MemoryMax**, **zero swap**, group OOM handling, native resource checks, a **1,536 MiB charged-memory early stop**, 2 GiB aggregate RSS stop, 3 GiB host-available reserve, 512 MiB free-global-VRAM reserve, AC-disconnect stop, 480/540-second inner/outer deadlines and bounded 2,048-entry telemetry rings. The cold stop came from the inner GUI harness; the outer report's null `stop_reason` does not indicate success, and its child exit status is 1. The warm run exited 0. No intentional allocation-to-failure/OOM probe ran, and no guard was relaxed.

Independent cleanup found no renderer/benchmark processes, only `playback/.lock` in each preview cache, and GPU-wide memory back at **4 MiB**. All 33 recorded installed hashes, the same 33 private application hashes and all 115 copied-photo hashes matched afterward. The complete original metadata inventory stayed unchanged: **11,023 files / 43,962,287,616 bytes**, SHA-256 `d97614605aba799232fb24f01909c428f4cbc0c74c577fd05af0a1018bbb41a4`. The runtime copies were verified before use and mounted read-only; a complete post-run runtime rehash was not repeated.

The existing accounting/supervisor code and its 11 previously passing tests have unchanged source hashes. No broad regression or new pixel-comparison suite was repeated because application/engine code and image processing were unchanged. Diagnostic preparation, provenance, cleanup and evidence scripts use assert-based checks; both real GUI runs exercised the bounded telemetry and cleanup paths.

The [evidence record](../benchmarks/engine/cuda-cold-launch-validation-2026-11-27.json) includes reports, safeguards, sampled composition, hashes, launch configuration, mapping summary and the failed setup attempt. Raw reports are under `build-native-foundation/flatpak-gpu/gui-cuda-{cold-launch,cold-launch-fixed,private-warm}-300s`; private payload/manifests/scripts remain under ignored `build-native-foundation/cuda-cold-launch` for reproducibility (about 4.2 GiB). No rebuild, push or release was made.
