# Full-hour unprofiled CUDA soak — 26 November 2026

The requested full hour passes: **23.9965 painted fps for 3,600.525 seconds**, 86,400 painted frames and 751 loops. Every minute averaged 23.964–24.015 fps, with correct ready/presented frame order and no focus loss. Profiling, explicit garbage collection and allocator trimming were disabled throughout.

## Did the memory increase return?

A **smaller sustained step did recur**: checkpoint GUI RSS increased by 1.648 MiB between minutes 5 and 6, from 266.598 to 268.246 MiB. The minute medians spread this transition across minutes 6–7. This differs from the earlier 2.637 MiB step; neither observation identifies an allocation stack.

Afterward, memory settled. Across minutes 10–60, GUI minute medians stayed between **267.977 and 268.332 MiB**, a 0.355 MiB range. Minute 60 ended **0.273 MiB below minute 10**, following a small decrease around minute 52. No later checkpoint-to-checkpoint increase reached 1 MiB. File descriptors stayed at 77–79 and threads at 29 during playback. These measurements show an early step followed by a long plateau, without continuing image-buffer accumulation in this workload.

The [earlier allocation diagnosis](CUDA_RETENTION.md) demonstrated substantial reusable allocator-held space, but this unprofiled test cannot prove the owner or cause of either step. No application change is justified solely by this stable plateau. This is one-hour evidence for this device/input combination, not a universal leak-free claim.

![Hour-long memory and throughput](../benchmarks/engine/cuda-hour-2026-11-26.png)

The GUI-memory axis is zoomed and shows minute medians. The chart does not show every transient allocation or identify its owner. No profiler, forced GC or trim was used to obtain the plateau.

## Workload and resource limits

The unchanged installed foundation commit is `b2da15689e80c29c909822734f468bec5a279346688e00ff1e3b2bc7f041a06d`; all 33 recorded package hashes match before and after the run. Hardware remains Quadro RTX 3000, 6 GiB VRAM, driver 620.70.06. CPU remains the application's default; CUDA was selected only for the test invocation.

The same 115 original 4592 × 2584 JPEG primary images repeatedly pass through full-resolution 16-bit Deflicker correction and Lanczos resize to a 1280 × 720 RGB8 display cache. Strength/window/reference region are 0.6 / 31 / `(64,864,230,400)`. The 128 MiB cache fits two windows and repeatedly evicts/rebuilds frames. This is not a whole-sequence display cache, but it is also not an hour of unique photos. Source filesystem cache was not flushed. One CUDA worker/context served the complete sequential playback session.

| Measurement | Result |
|---|---:|
| App-scope charged-memory peak | 713.82 MiB |
| GUI plus children RSS peak | 781.13 MiB |
| Supervisor plus descendants RSS peak | 807.22 MiB |
| GUI RSS after reset | 273.19 MiB |
| Disk cache peak / diagnostic limit | 121.29 / 128 MiB |
| Minimum sampled available host memory | 12,854.87 MiB |
| GPU-wide used memory | 1,196–1,399 MiB of 6,144 MiB |
| Initial analysis / first-window preparation | 6.68 / 1.03 seconds |
| Worst full-run paint / loop interval | 114.62 / 58.55 ms |

App charged memory and summed process RSS use different accounting; shared pages can be counted repeatedly in RSS. The outer supervisor occupies a separate scope; its 41.59 MiB charged-memory peak is not the app footprint. GPU totals include unrelated desktop applications.

All safeguards remained: verified 2 GiB app-wide cgroup limit, zero swap, group OOM handling, native resource checks, early diagnostic stop at 1.5 GiB app charged memory, aggregate RSS stop at 2 GiB, host available-memory reserve of 3 GiB, global free-VRAM reserve of 512 MiB and the 128 MiB diagnostic cache. Inner/outer deadlines were 3,780/3,840 seconds. **No swap, cgroup limit/OOM event, monitor failure or guard stop occurred.** Both launcher and guarded child exited zero. No intentional OOM or memory-stop test ran.

Average throughput passes, but frame cadence remains uneven. Retained-tail paint p95/p99 are 52.93/61.59 ms; the full-run maximum is separately recorded above. Focus telemetry does not prove unobscured physical display scanout. Physical display timing, HDR and calibrated color are not qualified by these GTK callbacks.

## Cleanup and evidence

Pause/resume, clip change and reset passed. Playback/analysis sessions were removed; only the normal cache `.lock` remains. No native worker remained after exit, and GPU-wide used memory returned to 1,196 MiB. The original photos were mounted read-only and the complete metadata inventory was unchanged: 11,023 files, 43,962,287,616 bytes, SHA-256 `d97614605aba799232fb24f01909c428f4cbc0c74c577fd05af0a1018bbb41a4`.

The app sampler collected 67,321 readings and the supervisor 16,575. Both retained at most 2,048 raw samples; 60 minute checkpoints and scalar extrema/counts cover the whole run. Only the end of the run remains in raw sample rings, so the early step's exact second cannot be reconstructed from them. The minute logs preserve the sustained transition.

Exact local command: `python build-native-foundation/flatpak-gpu/run-gui.py 3600 gui-cuda-hour-3600s`. The [evidence record](../benchmarks/engine/cuda-hour-validation-2026-11-26.json) preserves results, guard summaries, source/package hashes and raw artifact paths. Use the [Flatpak setup](FLATPAK_GPU.md) before reproducing it. The harness already supported this duration: no application or benchmark code changed. Application/GPU suites and sanitizers were not rerun; the unchanged package retains its previous qualification.

Next work should broaden real input/format/profile/storage coverage and portable GPU packaging. AMD awaits hardware. Multi-hour operation beyond this hour, device failure under real load, exact allocation-stack attribution and non-Linux execution remain unqualified. No rebuild, push or release was made.
