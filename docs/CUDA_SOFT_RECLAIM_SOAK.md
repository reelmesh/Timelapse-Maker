# Thirty-minute cold-start CUDA playback — 27 November 2026

**Capacity follow-up:** the [one-hour check](CUDA_TELEMETRY_HOUR.md) observes the history filling and confirms that GUI growth substantially slows afterward. The thirty-minute results below remain the evidence that prompted that investigation.

The selected **1,280 MiB soft-reclaim policy** completed **1,800.282 seconds of playback at 23.9957 fps**, presenting **43,199 frames across 375 loops**. Charged memory peaked at **1,283.828 MiB**, only 0.742 MiB above the preceding five-minute result and **252.172 MiB below the unchanged diagnostic stop**. No hard-limit, OOM, swap or guard-stop event occurred.

This extends the [five-minute cold-start qualification](CUDA_SOFT_RECLAIM.md) to thirty minutes for this workload. It does not establish perfectly flat process memory: GUI minute medians rose **1.320 MiB between minutes 10 and 30** while the bounded diagnostic history was still filling. No application, renderer, benchmark, image-quality or memory-policy change was made for this run.

## Playback and resource results

| Measurement | Result |
|---|---:|
| Measured playback | 1,800.282 s |
| Painted rate | 23.9957 fps |
| Minute-rate range | 23.9626–24.0138 fps |
| Frames / loops | 43,199 / 375 |
| Maximum paint / loop gap | 79.908 / 64.023 ms |
| App charged peak | 1,283.828 MiB |
| GUI + worker RSS peak | 764.566 MiB |
| GUI RSS peak, including reset | 270.535 MiB |
| GUI minute medians, minutes 10–30 | 263.250–264.570 MiB |
| Display-cache disk peak | 121.289 MiB, within 128 MiB budget |
| Playback threads / open descriptors | 29 / 79–80 |
| Unfocused time | 0 s |

All thirty minute checkpoints stayed above the diagnostic's 23.5-fps threshold. Ready and presented frame order, pause/resume, clip change, reset and source-inventory checks passed. One sequential CUDA worker was observed. No held presentations occurred. Zero focus loss is useful context, but does not prove the window was never covered or guarantee physical scanout cadence.

![Thirty-minute memory and playback trace](../benchmarks/engine/cuda-soft-reclaim-soak-2026-11-27.png)

The charged-memory trace retains the full run at approximately one-second intervals. The GUI plot deliberately uses a zoomed scale so the small RSS rise remains visible. Frame, heartbeat and frequent RSS samples retain bounded tails; their full-run maxima/counts and minute checkpoints survive tail eviction.

Analysis took **6.738 s**, initial window preparation **1.030 s**, and the first pass **4.750 s**. The supervisor's full wall time was 1,827.559 s, including launch and lifecycle checks. Its broader descendant-RSS peak was 790.121 MiB; that measurement is distinct from the app's charged memory and GUI + worker RSS.

## What the memory evidence supports

The larger charged-memory peak did not return after startup. The recorded peak was already present by the second minute and stayed unchanged through the end. Soft-threshold events totaled **28,286**, while hard-limit and OOM counters stayed zero. Full memory-pressure stall time accumulated **184.375 ms** over the run. The midpoint independently confirmed the effective scope settings and zero swap/OOM events.

GUI minute medians increased gradually from 263.250 MiB at minute 10 to 264.570 MiB at minute 30. No upward checkpoint RSS step reached 1 MiB; the only step exceeding that magnitude was a 1.363 MiB decrease between minutes 2 and 3. Median sampled anonymous charge was 416.363 MiB during the first five minutes and 420.240 MiB during the last five; these samples also reflect the worker's changing allocation phase.

The charged-memory history held **1,775 of its maximum 2,048 records** at completion. Its bounded storage was therefore still growing, which may contribute to the small GUI rise. The exact allocation attribution was **not established**, and this run does not show a plateau after that ring reaches capacity. It supports containment and good throughput for thirty minutes, not universal leak freedom or an extrapolated growth rate.

After reset, charged memory was **823.531 MiB**, including about 124.039 MiB anonymous and 691.664 MiB file-backed memory. Remaining kernel file-cache charge is not equivalent to live image buffers. Cgroup charge and summed process RSS differ; nearby category readings are not an atomic decomposition of the kernel peak, and shared-memory/file-mapped fields overlap `file`.

## Cold fixture, quality and safeguards

Before launch, installed/private application hashes and source inventory were checked against the preceding qualification. The existing private app/runtime/GPU-library copies and 115 diagnostic photos were then made cold: `mincore` verified zero resident pages across **31,613 payload files and 115 photo copies**. Only private copies received cache advice. No original-photo or global cache flush occurred, and live mappings verified that the GUI and renderer used the private payload.

The same **115 full-resolution 4592×2584 JPEGs** repeatedly traversed the 128 MiB eviction cache with unchanged CUDA/Deflicker processing and a 1280×720 display. This is thirty minutes of repeated playback, not thirty minutes of unique source frames. The host kernel, loaded GPU driver, shared host files and driver caches were not reset, so it is a controlled **cold-copy launch, not a cold boot**.

Every existing safeguard remained active: **1,280 MiB MemoryHigh**, **1,536 MiB charged-memory diagnostic stop**, **2 GiB hard app cap**, zero swap, group OOM handling, native admission checks, 2 GiB aggregate RSS stop, 3 GiB available-host reserve, 512 MiB free-global-VRAM reserve, AC-disconnect stop, bounded telemetry and 128 MiB cache. Inner/outer deadlines scaled with the requested duration to **1,980/2,040 seconds**. AC stayed connected. No profiler, forced garbage collection, allocator trimming, intentional memory-stop probe, parallel build or other GPU test ran.

Source hashes matched the previously passing **25 diagnostic and 31 precision/cache checks**. Those suites were not rerun because code, policy, installed processing binaries and image settings were unchanged. This run exercised actual cold playback, reclaim, long-session bookkeeping and lifecycle cleanup; it introduced no quality shortcut.

## Cleanup and next qualification

Independent cleanup found no benchmark or renderer processes, only `playback/.lock` in the preview cache, and GPU-wide memory back at **4 MiB**. All **33 installed hashes, 33 private application hashes and 115 copied-photo hashes** matched afterward. The complete original inventory remained **11,023 files / 43,962,287,616 bytes**, metadata SHA-256 `d97614605aba799232fb24f01909c428f4cbc0c74c577fd05af0a1018bbb41a4`. The installed memory policy also remained unchanged.

The [evidence record](../benchmarks/engine/cuda-soft-reclaim-soak-validation-2026-11-27.json) includes results, bounded traces, pressure/event data, midpoint verification, preflight/cleanup checks, source/install/artifact hashes and the preceding quality evidence. Raw artifacts are under `build-native-foundation/cuda-soft-reclaim-soak` and `build-native-foundation/flatpak-gpu/gui-cuda-soft-reclaim-cold-1800s`.

Next qualification should check behavior after the diagnostic history reaches capacity and cover larger distinct sequences/exports and broader storage/device conditions. The earlier two-hour result used a different memory policy and does not transfer automatically. AMD and other platforms remain unqualified. No rebuild, commit, push or release was made.
