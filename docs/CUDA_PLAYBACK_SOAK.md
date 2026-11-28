# Ten-minute CUDA playback soak — 26 November 2026

**Full-hour follow-up:** the [unprofiled CUDA soak](CUDA_HOUR_SOAK.md) completes 60 minutes at 23.9965 fps and records a small early memory step followed by a long plateau. The earlier measurements below remain historical evidence.

**Diagnostic follow-up:** [Twenty-minute CUDA retention investigation](CUDA_RETENTION.md) adds allocator measurements and a longer guarded run. It preserves the earlier unprofiled results below as the performance baseline.

The installed CUDA candidate sustained **23.995 painted fps for 600.09 seconds**, with 14,399 painted frames, 125 loops and correct ready/presented frame order. Every minute averaged 23.980–24.014 fps. The window remained active throughout; focus telemetry does not prove unobscured physical display scanout. This extends the earlier two-minute [Flatpak qualification](FLATPAK_GPU.md).

## Workload and safeguards

The unchanged installed foundation commit is `b2da15689e80c29c909822734f468bec5a279346688e00ff1e3b2bc7f041a06d`; all 33 recorded package hashes were verified before the run. The machine uses a Quadro RTX 3000, driver 620.70.06 and 6 GiB VRAM. CPU remains the application's default.

The same 115 original 4592 × 2584 JPEG primary images repeat through full-resolution Deflicker correction and Lanczos resizing to a 1280 × 720 RGB8 display cache. Working precision is unchanged. Strength is 0.6, window 31, reference region `(64,864,230,400)`. One CUDA worker/context remains alive across sequential requests. The 128 MiB diagnostic disk limit fits two windows and forces repeated eviction/reconstruction; this is not playback of a wholly cached sequence. Source filesystem cache was not flushed.

All previous safeguards remain: verified 2 GiB app-wide cgroup limit, zero swap, group OOM handling, native allocation/RSS checks, 1.5 GiB diagnostic app-charged-memory stop, 2 GiB aggregate RSS stop, at least 3 GiB available host RAM, at least 512 MiB free global VRAM, bounded queues and telemetry, read-only original photos and fail-closed monitoring. Inner/outer deadlines are 780/840 seconds for this 600-second run. There were no guard stops, limit/OOM events or swap use. Both child and launcher returned zero. No intentional memory-stop or OOM probes ran.

## Memory and responsiveness

| Measurement | Result |
|---|---:|
| App-scope charged-memory peak | 649.89 MiB |
| GUI plus children sampled RSS peak | 770.03 MiB |
| Supervisor plus all descendants RSS peak | 795.82 MiB |
| GUI minute medians, minutes 3–10 | 265.934–268.598 MiB |
| GUI RSS after reset | 271.715 MiB |
| Playback file descriptors | 77–78 |
| Playback threads | 29 |
| Disk peak / diagnostic limit | 121.29 / 128 MiB |
| Minimum available host memory | 12,641.43 MiB |
| GPU-wide used memory | 1,196–1,399 MiB of 6,144 MiB |

These memory measures have different scopes. Summed process RSS can count shared pages more than once. The supervisor occupies a separate cgroup; its 36.07 MiB charged-memory peak is **not** the app's footprint. GPU-wide usage includes unrelated desktop applications and returned to 1,196 MiB after cleanup.

GUI medians were nearly unchanged from minutes 3 through 9, then increased by 2.664 MiB in minute 10. Retained raw samples show one 2.637 MiB step at 563.827 seconds after benchmark startup (about 9 minutes 7 seconds into measured playback), followed by a flat remainder through playback end. Its allocation source was not traced. This is bounded ten-minute evidence, not a leak-free or multi-hour plateau claim. Aggregate minute peaks stayed within 766.06–769.57 MiB over minutes 3–10, without progressive file-descriptor/thread growth.

Analysis took 6.76 seconds; first-window preparation took 1.09 seconds. The worst paint interval over the whole run was 87.63 ms; the worst loop interval was 54.24 ms. Retained-tail paint p95/p99 were 53.68/59.28 ms. Average throughput passes, but cadence remains uneven; tail distributions must not be presented as full-run percentiles.

![Minute memory and throughput summaries](../benchmarks/engine/cuda-soak-2026-11-26.png)

The chart shows minute summaries; it is not a continuous memory trace. Its scale emphasizes resource headroom and does not resolve the small late GUI-memory step described above.

## Cleanup and evidence

Pause/resume retained the prepared session correctly. Clip change and reset removed playback/analysis sessions, and no native worker remained after exit. Only the normal playback `.lock` file remains in the isolated cache root. The complete source inventory is unchanged: 11,023 files, 43,962,287,616 bytes, metadata SHA-256 `d97614605aba799232fb24f01909c428f4cbc0c74c577fd05af0a1018bbb41a4`.

The only code change is to the diagnostic supervisor: a maximum 3,840-second deadline supports the existing one-hour benchmark plus startup/cleanup allowance, and a 2,048-sample ring replaces growing raw telemetry. Scalar extrema/counts still cover the whole run. The app's own telemetry was already capped. One new simulated test passes, explicitly checking eviction of the first sample while preserving its peak/minimum and unchanged memory limits. No real process or memory-pressure fault is used in that test.

This run sampled the app 11,626 times and the supervisor 2,865 times; each retains at most 2,048 raw tail samples. Minute checkpoints and scalar maxima cover the full run. Existing application/GPU suites and sanitizers were not repeated because the installed application is unchanged; the prior 507 regression and 62 selected GPU checks remain the package baseline.

The exact local invocation was `python build-native-foundation/flatpak-gpu/run-gui.py 600 gui-cuda-soak-600s`. The launcher wraps the installed Wayland benchmark with the verified systemd scope and GPU supervisor; its hash and raw artifact paths are preserved in the [machine-readable evidence](../benchmarks/engine/cuda-soak-validation-2026-11-26.json). Use the [Flatpak setup](FLATPAK_GPU.md) before reproducing it; do not bypass containment checks.

Next qualification should extend CUDA duration and investigate whether the late memory step repeats, followed by broader real sequences/formats and portable GPU packaging. AMD execution awaits hardware; HDR, calibrated display, non-Linux and device failure under real load remain open. No rebuild, push or release was made.
