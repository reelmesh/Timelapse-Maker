# One-hour telemetry-capacity check — 27 November 2026

**The earlier GUI-memory rise largely levels off after the charged-memory history fills.** The 2,048-entry ring reached capacity about **34 minutes 51 seconds into playback**. GUI minute medians rose **1.109 MiB during minutes 10–30**, versus just **0.059 MiB (60 KiB) during minutes 40–60**. The fitted growth rate fell by approximately **95%**. This supports bounded diagnostic-history growth as a substantial contributor to the [previous thirty-minute observation](CUDA_SOFT_RECLAIM_SOAK.md); it is not an allocation profile or proof of universal leak freedom.

The one-hour cold-copy run completed under the **unchanged 1,280 MiB soft-reclaim policy**, with a **1,283.102 MiB charged peak**, no hard-limit/OOM/swap event and no guard stop. Image processing, installed binaries, cache budgets and all safety ceilings stayed unchanged. Only the diagnostic gained a fixed-size history-fill timestamp and checkpoint entry count.

## Before and after capacity

| GUI minute-median measurement | Before full: minutes 10–30 | After full: minutes 40–60 |
|---|---:|---:|
| RSS range | 264.578–265.688 MiB | 266.090–266.148 MiB |
| First-to-last change | +1.109 MiB | +0.058594 MiB (60 KiB) |
| Fitted slope | +0.056189 MiB/min | +0.002770 MiB/min |

The timestamps place capacity at **2,107.495 seconds from benchmark startup**, approximately **2,090.885 seconds into measured playback**. The history stayed at 2,048 records thereafter, replacing old samples. The run continued for about 25 minutes after that point. Minute checkpoints verify the retained count and unchanged fill timestamp; the final invariant also checks that a full ring has a recorded fill event.

![One-hour memory and playback trace](../benchmarks/engine/cuda-telemetry-hour-2026-11-27.png)

The middle plot uses a zoomed RSS scale and marks history capacity. The top plot combines minute checkpoints across the hour with the retained one-second tail, which begins **25.278 minutes after benchmark startup**. It does not show a complete one-second startup trace. Full-run peaks/counts, minute checkpoints and the fill timestamp remain available after tail eviction.

The small residual increase after capacity is real, not rounded away. Minute checkpoints and loop-gap records also continue accumulating within the diagnostic's existing bounds; they may contribute, but exact allocation ownership was not profiled. These observations do not justify changing the production allocator, forcing garbage collection or adding cache eviction to hide a small diagnostic footprint.

## Playback and timing context

| Measurement | Result |
|---|---:|
| Measured playback | 3,600.529 s |
| Overall painted rate | 23.8551 fps |
| Frames / loops | 85,891 / 746 |
| Rate range during minutes 40–60 | 23.9476–24.0140 fps |
| Maximum paint / loop gap | 15,534.870 / 56.291 ms |
| App charged peak | 1,283.102 MiB |
| GUI + worker RSS peak | 768.391 MiB |
| GUI RSS peak, including reset | 271.551 MiB |
| Cache disk peak | 121.289 MiB, within the 128 MiB budget |
| Playback threads / open descriptors | 29 / 79–80 |
| Recorded unfocused time | 21.330 s |

Frame order, pause/resume, clip change, reset and source-inventory checks passed. One sequential CUDA worker was observed, with no held presentations. The after-capacity comparison therefore includes continuing near-24-fps work, rather than only an idle window.

Two minutes fell below the coarse 23.5-fps threshold: **minute 24 at 22.9299 fps** and **minute 26 at 16.6649 fps**. When asked about the first event, the user confirmed interacting with the desktop or other apps. That is relevant context and a plausible contributor, not proof of the exact cause of either dip. The full-run maximum paint gap is retained, but its exact event timestamp is not. This run **does not qualify uninterrupted 24-fps presentation**, despite passing the overall average-rate gate. Its memory result remains useful and is reported separately from timing.

## Scope, quality and safeguards

This used the same private, byte-identical app/runtime/GPU-library payload and **115 full-resolution 4592×2584 JPEGs** as the earlier comparisons. Before launch, `mincore` verified zero resident pages across **31,613 payload files and 115 photo copies**. Only private diagnostic copies received cache advice. Original/global caches were not flushed, and live mappings verified the GUI and CUDA worker used the private payload. The host kernel, loaded GPU driver and shared host state were not reset: this was a **cold-copy launch, not a cold boot**.

The 115 photos repeatedly traversed the same 128 MiB eviction cache with unchanged Deflicker settings, full-resolution correction and 1280×720 display frames. The test does not represent one hour of unique source photos or a large export campaign.

All existing limits remained effective: **1,280 MiB MemoryHigh**, **1,536 MiB charged-memory diagnostic stop**, **2 GiB hard app cap**, zero swap, group OOM handling, native admission checks, 2 GiB aggregate RSS stop, 3 GiB available-host reserve, 512 MiB free-global-VRAM reserve, AC-disconnect stop and bounded telemetry. The requested duration set inner/outer deadlines to **3,780/3,840 seconds**. AC remained connected. The midpoint independently verified the policy and zero swap/OOM events.

The app recorded **27,687 expected soft-reclaim events**, with all other memory-event deltas zero. Full memory-pressure stall time accumulated **174.521 ms**. The broader supervisor-descendant RSS peak was 794.086 MiB; it is distinct from app charged memory and GUI + worker RSS. No profiler, forced garbage collection, allocator trimming, intentional allocation-to-failure probe, parallel build or other GPU test ran.

**25 diagnostic tests passed before launch.** The actual hour run exercised the new capacity timestamp and assert-based full-ring check. Installed/private processing hashes still match the preceding **31 precision/cache checks**; that pixel suite was not repeated because image processing did not change. The new diagnostic fields retain a single timestamp and small minute-checkpoint values, not a new growing sample stream.

## Cleanup, evidence and next work

After reset, app charge was **802.957 MiB**, including 124.332 MiB anonymous and 671.258 MiB file-backed memory. Remaining kernel file-cache charge is not equivalent to live image buffers. Charge, summed RSS and nearby category readings use different accounting; overlapping file subcategories must not be summed as independent totals.

Independent cleanup found no renderer/benchmark processes, only `playback/.lock` in the preview cache and GPU-wide memory back at **4 MiB**. All **33 installed hashes, 33 private app hashes and 115 copied-photo hashes** matched. The original inventory remained **11,023 files / 43,962,287,616 bytes**, metadata SHA-256 `d97614605aba799232fb24f01909c428f4cbc0c74c577fd05af0a1018bbb41a4`. The memory policy remained unchanged.

The [evidence record](../benchmarks/engine/cuda-telemetry-hour-validation-2026-11-27.json) includes the fill time, before/after statistics, bounded raw-data hashes, safety counters, user-reported desktop context, preflight/cleanup and source/install hashes. Raw artifacts are under `build-native-foundation/cuda-telemetry-hour` and `build-native-foundation/flatpak-gpu/gui-cuda-telemetry-cold-3600s`.

This resolves the immediate question about whether the measured rise substantially slows after the charged-memory history fills. Next qualification should broaden distinct input sequences and export workloads, with separate foreground timing investigation if needed. AMD, larger exports, other platforms and durations beyond one hour under this policy remain unqualified. No production-memory workaround, rebuild, commit, push or release was made.

Later coverage: [larger sequences and exports](LARGER_WORKLOADS.md). That report also records replacement of this run’s standalone raw preflight integrity snapshot during later verification; this run’s original snapshot hash is retained, while playback/guard/cleanup evidence is unchanged.
