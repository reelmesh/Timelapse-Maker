# CUDA memory-retention investigation — 26 November 2026

**Full-hour follow-up:** the [unprofiled CUDA soak](CUDA_HOUR_SOAK.md) completes 60 minutes at 23.9965 fps and records a small early memory step followed by a long plateau. The earlier measurements below remain historical evidence.

A **twenty-minute profiled CUDA run passes** at 23.977 painted fps, with 28,782 painted frames, 250 loops, correct source/presentation order and no focus loss. The earlier 2.637 MiB GUI step did not recur as a sustained step in the minute checkpoints. The measurements support bounded allocator retention, but do **not** identify the original allocation stack or establish leak-free multi-hour operation.

## What the investigation found

The earlier increase of 2.63671875 MiB equals exactly `1280 × 720 × 3` bytes: one RGB8 display frame. The existing viewer reads one frame from disk, creates a `GLib.Bytes` copy and a pixbuf, then shares pixel bytes with a GTK memory texture. This is a plausible source of a frame-sized allocation; size equality alone does not establish which object or allocator retained it.

The new optional `--profile-memory` benchmark mode records one-level Python tracing, tracer overhead, glibc used/free/mapped bytes, GUI `smaps_rollup` and native-worker memory at checkpoints. It retains only baseline/current Python snapshots and writes the top 30 differences at four diagnostic checkpoints. Existing raw telemetry stays capped at 2,048 entries; minute checkpoints are bounded by the benchmark's one-hour maximum. Screenshots are skipped to keep capture allocations out of the comparison. No application code, buffers, precision or cache policy changed.

Across minutes 3–20:

| Counter | Range | First-to-last change |
|---|---:|---:|
| GUI minute-median RSS | 282.516–282.941 MiB | +0.426 MiB |
| Live traced Python bytes | 6.699–6.760 MiB | +0.053 MiB |
| Tracer metadata | 5.033–5.065 MiB | +0.032 MiB |
| glibc used heap | 63.083–63.219 MiB | +0.098 MiB |
| glibc free heap | 39.210–39.507 MiB | +0.266 MiB |
| glibc mapped allocations | 1.301 MiB | unchanged |

These counters overlap and must not be added together: glibc accounting includes Python allocator use and does not classify every GTK/driver mapping. Python tracing begins after initial window construction. The trace includes the benchmark itself; its bounded memory/frame/heartbeat rings dominate the post-reset retained allocations. One apparent app allocation entry is the generation integer retained by the benchmark's 2,048 frame records, rather than evidence of 2,048 retained image buffers.

After reset, GUI RSS was 282.895 MiB. Explicit diagnostic garbage collection changed it by only +0.012 MiB. A subsequent diagnostic `malloc_trim(0)` released **37.594 MiB**, leaving 245.313 MiB. Reclaiming that much RSS while live allocation counters remain broadly similar demonstrates reusable allocator-held space in this run. The 30-second preliminary diagnostic similarly recovered 34.656 MiB after trim.

This supports allocator retention as a substantial component of the footprint. It does not prove that the original 2.637 MiB event had that exact cause: profiling changes allocation timing, and the old run did not record allocation stacks. There is no evidence here justifying periodic GC/trim in production, nor an application change to conceal the RSS difference. GC and trim were performed only after playback and reset in the diagnostic process.

![Profiled memory and allocator counters](../benchmarks/engine/cuda-retention-2026-11-26.png)

## Longer-run qualification

The installed foundation commit and all 33 previously recorded package hashes are unchanged: `b2da15689e80c29c909822734f468bec5a279346688e00ff1e3b2bc7f041a06d`. The same Quadro RTX 3000 / driver 620.70.06, 115 original 4592 × 2584 JPEG primary images, full-resolution 16-bit correction, Lanczos resize and 1280 × 720 RGB8 display path were used. Deflicker strength/window/region remain 0.6 / 31 / `(64,864,230,400)`. The 128 MiB two-window disk cache forces repeated rebuilding; source filesystem cache was not flushed.

| Measurement | Result |
|---|---:|
| Measured playback | 1,200.411 seconds |
| Painted throughput | 23.977 fps |
| Frames / loops | 28,782 / 250 |
| App-scope charged-memory peak | 663.85 MiB |
| GUI plus children RSS peak | 786.50 MiB |
| Supervisor plus descendants RSS peak | 811.49 MiB |
| Disk cache peak | 121.29 MiB |
| Lowest sampled available host memory | 12,609.72 MiB |
| Global GPU memory used | 1,196–1,399 MiB of 6,144 MiB |
| Worst paint / loop interval | 84.78 / 60.52 ms |

One sequential CUDA worker remained alive throughout playback. Frame order, pause/resume, clip change, reset and session cleanup passed. No native worker remained after exit; GPU-wide memory returned to 1,196 MiB. Only the normal `.lock` file remains in the isolated preview cache. The full read-only source inventory is unchanged: 11,023 files, 43,962,287,616 bytes, metadata SHA-256 `d97614605aba799232fb24f01909c428f4cbc0c74c577fd05af0a1018bbb41a4`.

All guards remain: 2 GiB app scope, zero swap, group OOM handling, native resource checks, diagnostic charged-memory stop at 1.5 GiB, aggregate RSS stop at 2 GiB, host available-memory reserve of 3 GiB, global free-VRAM reserve of 512 MiB and 128 MiB disk cache. Inner/outer deadlines were 1,380/1,440 seconds. No swap, limit/OOM event, monitor failure or guard stop occurred; launcher and child returned zero. The supervisor sampled 5,629 times and the app 21,251 times, retaining at most 2,048 raw samples each while keeping full-run scalar counts/peaks and minute summaries.

Profiling perturbs allocation and presentation timing. The [unprofiled ten-minute run](CUDA_PLAYBACK_SOAK.md) remains the clean performance comparison; this longer run qualifies instrumented retention. Cadence still varies despite meeting average throughput. Focus state is context rather than proof of unobscured physical scanout; summed RSS and cgroup charged memory use different accounting, and GPU totals include unrelated desktop processes.

## Validation and reproduction

A 30-second guarded diagnostic smoke passed before the long run. Its checks verified populated allocation counters, deliberate screenshot exclusion, reset/GC/trim checkpoints, unchanged source inventory and clean guard completion. The longer run also passed the benchmark's existing frame-order, cache, worker-identity and cleanup assertions. Application/native/GPU suites and sanitizers were not rerun because installed files are unchanged; previous package qualification remains applicable. No deliberate OOM or memory-stop probe ran.

The local launcher was `python build-native-foundation/cuda-retention/run-profile.py 1200 gui-cuda-retention-1200s`; it adds `--profile-memory` to the existing installed Wayland CUDA benchmark under the same scopes and guards. The [evidence record](../benchmarks/engine/cuda-retention-validation-2026-11-26.json) contains exact source/launcher/artifact hashes, both run reports, guard summaries and allocation deltas. See [Flatpak setup](FLATPAK_GPU.md) before reproduction.

Next: an hour-scale unprofiled CUDA session to check for recurrence without tracer perturbation, then broader real source/format/storage samples and portable GPU packaging. AMD awaits hardware. Multi-hour retention, original-step allocation-stack attribution, device failure under real load, HDR, calibrated display and non-Linux execution remain open. CPU remains default. No rebuild, push or release was made.
