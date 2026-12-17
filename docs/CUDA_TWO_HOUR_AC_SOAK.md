# Two-hour CUDA soak on AC — 27 November 2026

**Memory follow-up:** [controlled cold/warm comparisons](CUDA_CHARGED_MEMORY.md) confirm 361 MiB of cache-dependent file charging. The full historical peak below remains unattributed; bounded category telemetry is now available for a recurrence.

The full unprofiled run completed **7,201.111 seconds of playback**, painting **172,507 frames at 23.9556 fps across 1,500 loops**. Frame order, pause/resume, clip change, reset, source inventory and cleanup passed. The average-throughput and bounded-memory gates pass for this workload. **Uninterrupted 24 fps does not:** a 7.082-second paint gap and 402.871 seconds without window focus remain explicit qualifications.

This supersedes the incomplete [battery attempt](CUDA_TWO_HOUR_SOAK.md), while preserving it as evidence. The application was not rebuilt or modified. All 33 installed hashes match before and after; foundation commit remains `b2da15689e80c29c909822734f468bec5a279346688e00ff1e3b2bc7f041a06d`. CPU remains the default; CUDA was selected for this test only.

## Memory over two hours

No checkpoint-to-checkpoint GUI RSS step reached 1 MiB. From minutes 10–120, GUI minute medians stayed between **267.656 and 267.762 MiB**, ending **0.105 MiB higher**. The second-hour increase was only **0.043 MiB**. Threads stayed at 29 and file descriptors at 77–78. The larger late GUI-memory step seen in an earlier short run did not recur in this run.

| Measurement | Result |
|---|---:|
| App-scope charged-memory peak | 1,484.824 MiB |
| GUI plus children RSS peak | 768.773 MiB |
| Supervisor plus descendants RSS peak | 794.012 MiB |
| GUI RSS after reset | 273.066 MiB |
| Playback disk-cache peak / limit | 121.289 / 128 MiB |
| Minimum sampled available host memory (app sampler) | 26,302.172 MiB |
| GPU-wide used memory | 4–207 MiB of 6,144 MiB |

**The charged-memory peak needs follow-up.** It is higher than the earlier full-hour run's 713.820 MiB even though process RSS is lower. It remained below the 1,536 MiB diagnostic stop and 2,048 MiB hard limit, but its margin to the early stop was only 51.176 MiB. The harness retained the cgroup peak, not a time series or `memory.stat` breakdown; this evidence cannot establish when it happened or whether file cache, anonymous memory or another accounted category explains it. Summed RSS and cgroup charged memory measure different things. Do not attribute the difference to file cache without further measurements. The outer supervisor's own 36.254 MiB cgroup peak is not app memory.

![Two-hour GUI memory and frame rate](../benchmarks/engine/cuda-two-hour-ac-2026-11-27.png)

The upper axis is deliberately zoomed; it shows GUI minute medians, not total charged app memory. These measurements support bounded retention for this device/input combination, not universal leak freedom.

## Timing and the late dip

Initial Deflicker analysis took 6.753 seconds, first-window preparation 1.019 seconds and the separately timed first pass 4.736 seconds. Across the two-hour playback, only minute 118 fell below 23.5 fps: **19.831 fps**. Minutes 119 and 120 recovered to 23.998 and 24.013 fps. The full-run maximum paint gap was **7,082.245 ms**; the maximum observed loop gap was **66.098 ms**. The report does not retain a timestamp for the maximum gap, so it cannot precisely align that gap with a focus event or the minute-118 dip.

Focus telemetry recorded 402.871 seconds unfocused and 9,376 unfocused paints. Most unfocused paints occurred early; the cumulative counter increased by three during minute 118. These observations do not prove causation, and focus is not proof that the physical window was unobscured. After the run, the user confirmed desktop interaction near the slowdown: “Yes, I interacted with the desktop.” The specific action and exact time were not supplied. This makes desktop interaction a plausible contributor, but does not establish that it caused the maximum paint gap. The memory findings remain valid; this run still does not qualify uninterrupted foreground presentation.

A GPU snapshot taken after detecting the late dip showed 1,845 MHz graphics / 6,801 MHz memory clocks, 77.72 °C, an 80 W ceiling and no software or hardware thermal-slowdown flag. Software power-cap and reliability flags were active. It was not captured during the gap and does not establish its cause. The late dip must remain in the result; average throughput passing is not a smooth-playback qualification.

Retained-tail paint p95/p99 were 54.45/63.98 ms. These distributions exclude earlier evicted samples and must not be presented as whole-run percentiles. The whole-run maximum above is recorded separately.

## Workload, safeguards and cleanup

The same 115 original 4592 × 2584 JPEG primary images were repeatedly decoded through full-resolution 16-bit Deflicker correction and Lanczos resize to 1280 × 720 RGB8 display frames. Strength/window/reference region remained `0.6 / 31 / (64,864,230,400)`, with the existing 9:16 crop. A 128 MiB diagnostic cache forced two-window eviction and rebuilding; this is not a whole-sequence cache or two hours of distinct photos. Operating-system file cache was not flushed. One CUDA worker/context served the entire sequential session.

All previous safeguards remained: verified app-wide 2 GiB cgroup limit, zero swap, group OOM handling, native buffer/resource checks, 1.5 GiB diagnostic charged-memory stop, 2 GiB aggregate RSS stop, 3 GiB available-host-memory reserve and 512 MiB free-global-VRAM reserve. Inner/outer deadlines were 7,380/7,440 seconds. No swap, memory-limit/OOM event, monitor failure or guard stop occurred; both launcher and guarded child exited zero. No intentional OOM or memory-stop probe ran.

The only code change was an optional `--ac-online` check in the diagnostic supervisor. It verifies the host's online file before launch and on every sample, using the existing termination path if AC disconnects or the status becomes unreadable. AC stayed connected. Six fake-process guard tests passed before the soak, including disconnect termination and bounded telemetry. No build or regression suite ran alongside playback. Production application tests were not rerun because the installed application was unchanged.

The app sampler collected 133,312 readings and the supervisor 32,920; each raw ring retained at most 2,048 entries. All 120 minute checkpoints and lifetime counters/extrema were preserved. No profiler, explicit garbage collection or allocator trimming was used.

After reset and exit, no renderer or benchmark process remained. Application preview sessions were removed, leaving only `playback/.lock`; GPU-wide memory returned to its initial 4 MiB. Original photos were mounted read-only, and the complete before/after metadata inventory matched: 11,023 files, 43,962,287,616 bytes, SHA-256 `d97614605aba799232fb24f01909c428f4cbc0c74c577fd05af0a1018bbb41a4`.

## Evidence and next work

The [evidence record](../benchmarks/engine/cuda-two-hour-ac-validation-2026-11-27.json) contains the complete result, guard summary, retention calculations, installed/source hashes, cleanup, GPU snapshot and raw artifact hashes. Exact local command: `python build-native-foundation/cuda-two-hour-ac/run-gui-ac.py 7200 gui-cuda-two-hour-ac-7200s`. Use the [Flatpak setup](FLATPAK_GPU.md), actual host AC-online path and a fresh output directory to repeat.

Next, capture bounded per-minute charged-memory composition and timestamp significant presentation gaps to investigate the higher cgroup peak and isolated stall. Preserve all limits and image processing. Broader formats/storage, portable GPU packaging, AMD hardware, calibrated display/HDR, other operating systems and operation beyond two hours remain unqualified. No push or release was made.
