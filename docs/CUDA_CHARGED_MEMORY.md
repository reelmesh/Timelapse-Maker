# CUDA charged-memory investigation — 27 November 2026

**Follow-up:** the [cold application/runtime investigation](CUDA_COLD_LAUNCH.md) subsequently reproduced a larger file-dominated peak and triggered the unchanged early stop. The results below remain the earlier source-only comparison.

The controlled comparison confirms a substantial **source-file page-cache contribution**, without a corresponding increase in anonymous memory after reset. The same 115 photos peaked at **1,010.688 MiB when cold** and **644.469 MiB when already cached**. After reset, the difference in file-backed memory was **exactly 361.102 MiB**, matching the copied photos' page-rounded size; anonymous memory differed by only −0.199 MiB.

This explains how charged memory can change substantially while process RSS stays similar. It **does not fully attribute the historical 1,484.824 MiB peak** from the [two-hour soak](CUDA_TWO_HOUR_AC_SOAK.md). That magnitude did not recur, and the old run did not retain memory categories or peak timing. No production allocator, buffering or cache-policy change is justified by this experiment alone. All limits and image processing remain unchanged.

## Three guarded comparisons

Each run used the unchanged installed foundation build, the same Deflicker settings, a 128 MiB display cache forcing eviction/rebuild, and five minutes of playback followed by pause/resume, clip change and reset.

| Run | Charged peak | GUI + worker RSS peak | After-reset anonymous | After-reset file-backed | Painted fps |
|---|---:|---:|---:|---:|---:|
| Original photos, already warm | 651.770 MiB | 778.449 MiB | 124.262 MiB | 69.055 MiB | 23.9917 |
| Identical diagnostic copies, cold | 1,010.688 MiB | 774.551 MiB | 124.566 MiB | 430.156 MiB | 23.9995 |
| Same diagnostic copies, warm | 644.469 MiB | 768.586 MiB | 124.766 MiB | 69.055 MiB | 23.9998 |

All three runs completed, with 62 observed loops each, correct ready/presented frame order, no focus loss, unchanged source inventories and successful reset/cleanup. The cold and warm copies differ by 366.219 MiB in total peak charge, but the snapshots at these peaks occurred at different instants. The after-reset comparison isolates the file-backed difference more clearly than subtracting those two peaks.

![Controlled memory comparison](../benchmarks/engine/cuda-charged-memory-2026-11-27.png)

The left plot shows one-second sampled charge, not every transient or the exact kernel-recorded maximum. The right plot keeps top-level categories separate; small differences from `memory.current` are possible because reads/counters are not atomic.

## What the controlled fixture establishes

The fixture copied only the selected 115 photos, totaling 378,439,168 bytes (360.908 MiB); other catalog entries linked to the originals so the sequence list and navigation remained intact. Copies were verified against SHA-256 hashes and made read-only. After writing and syncing each copy, `POSIX_FADV_DONTNEED` was applied **only to the diagnostic copy**. A `mincore` check confirmed zero resident data pages before the cold launch. There was no global cache flush and no cache advice on the originals.

After the cold run exited, a read-only residency query confirmed all **92,442 pages** remained resident: **361.1015625 MiB** at 4 KiB per page. The same copies were then reopened in a fresh app scope without cache eviction. Their after-reset `file` charge fell by **361.1015625 MiB**, while their after-reset `anon` charge stayed around 125 MiB. This is evidence of page-cache charge ownership, rather than hundreds of MiB of retained image buffers.

Linux charges memory to the cgroup that instantiates it; cached pages can be reused by another group without becoming a new charge there. `memory.stat` separates anonymous mappings, file-backed data and kernel memory. The `file` category also includes shared memory; fields such as `shmem` and `file_mapped` are overlapping subcategories, not additional totals. See the kernel's [memory accounting and ownership documentation](https://docs.kernel.org/admin-guide/cgroup-v2.html#memory-ownership).

Only the copied input photos were deliberately cold. The application/runtime libraries, linked original catalog entries and the rest of the operating system were not. The original two-hour peak's remaining difference therefore stays unattributed; a fully cold launch may have other charges, but this experiment does not establish their identity or size.

## Bounded diagnostic changes

`prepared_playback_benchmark.py` now records byte-valued memory categories at its initial observation, minute checkpoints, reset, and each new highest sampled current charge. It keeps one maximum-current snapshot and at most **2,048 one-second tail samples**. The peak snapshot includes benchmark-relative time, phase and aggregate RSS. All categories are looked up by key, and malformed/missing accounting fails the diagnostic rather than silently returning zero.

The existing 50 ms safety checks remain separate from the one-second history. `memory.current` and the category file are read sequentially, so a snapshot describes nearby usage; it is not an exact atomic decomposition of `memory.peak`. Full-run kernel peak and maximum sampled current are reported separately. The three runs retained 316 one-second samples each, with 378/479/374 total composition snapshots including new sampled peaks. No profiler, forced garbage collection or allocator trimming ran.

Five fake-file accounting tests and six supervisor tests passed before playback (**11 total**). Actual GUI runs exercised the new reporting and cleanup path. No full application/GPU regression suite or new pixel-comparison suite was rerun: the installed application and all 33 recorded file hashes were unchanged. The copied source bytes were verified again after all runs.

## Safeguards, cleanup and evidence

Every run retained the verified app-wide **2 GiB hard limit**, **zero swap**, group OOM handling, native resource checks, **1,536 MiB diagnostic early stop**, 2 GiB aggregate RSS stop, 3 GiB available-host-memory reserve, 512 MiB free-global-VRAM reserve and automatic AC-disconnect stop. Inner/outer deadlines were 480/540 seconds. No swap, memory-limit/OOM event, monitor failure or guard stop occurred. No intentional OOM or memory-stop probes ran.

No renderer or benchmark process remained afterward. All three application preview caches contained only `playback/.lock`; GPU-wide memory returned to 4 MiB. Original photos stayed read-only, with the complete final inventory unchanged: 11,023 files, 43,962,287,616 bytes, metadata SHA-256 `d97614605aba799232fb24f01909c428f4cbc0c74c577fd05af0a1018bbb41a4`. The 361 MiB diagnostic fixture remains under ignored `build-native-foundation/cuda-charged-memory/fixture` for reproducibility; it is not a production cache or repository payload.

The [evidence record](../benchmarks/engine/cuda-charged-memory-validation-2026-11-27.json) preserves all three reports, guard summaries, comparisons, source/install hashes, cleanup and artifact hashes. Raw records and fixture scripts live under `build-native-foundation/cuda-charged-memory`; playback reports are in `build-native-foundation/flatpak-gpu/gui-cuda-charged-{warm,cold-copy,warm-copy}-300s`.

Next: retain this composition telemetry for a future naturally cold application/runtime launch to catch any recurrence of the larger peak. Do not raise the limits or add production cache eviction based on this partial attribution. Three five-minute comparisons do not extend the earlier two-hour duration qualification. Broader sources/devices, AMD and the separately recorded presentation stall remain open. No rebuild, push or release was made.
