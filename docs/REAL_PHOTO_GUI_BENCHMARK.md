# Real-photo GUI benchmark — 25 November 2026

The installed development Flatpak completed the real-photo workflow with modest memory use and responsive controls. **Preview playback is still too slow, and repeated-frame memory retention needs further investigation.** This qualifies one short workload, not M3 or release readiness.

This page preserves the initial measurements. The subsequent [memory/playback follow-up](PREVIEW_PERFORMANCE.md) investigates allocator retention and records the updated installed application's improvements and remaining limits.

## Workload and environment

Imported the complete supplied folder: **11,023 JPEGs, 19 sequences, 40.94 GiB**. Previewed first/middle/last frames across every sequence, then made six complete passes through the 115-frame sequence starting at 1290001: 690 sequential preview completions. Also exercised grid scrolling, 80 rapid scrub inputs, approximately 10 seconds of playback, a 9:16 crop, saving and three project reopen cycles, then New Project cleanup. There were 789 current-generation viewer completions across 169 distinct source files, plus thumbnail work. All measured source dimensions were 4592×2584; the viewer reduces these to at most 1280 pixels per axis.

The photographs were mounted read-only. Before/after filename, size, mtime and inode inventories match. No preview errors occurred; the final rapid-scrub frame matched the requested file; the crop survived every reopen. Reset cleared bound cards, the thumbnail cache and temporary still-preview folders. Automated Import, Sequences and Framing captures were inspected. This is a programmatic GUI walkthrough, not a human usability/accessibility review.

Intel Core i7-10850H, approximately 31 GiB RAM, Quadro RTX 3000 with 6 GiB VRAM; Wayland, GTK 4.24.2, libadwaita 1.10.0. GTK reported Vulkan rendering; native preview processing used CPU. All 25 previously recorded installed files still match the virtualization build. No application changes or package rebuild were needed.

## Corrected run: 251.65 seconds

| Measurement | Observed |
| --- | ---: |
| Scan and catalog application, before thumbnails settle | 90 ms |
| Initial synchronous GTK catalog commit | 15.27 ms |
| Import through initial preview/visible-thumbnail idle | About 1.8 s |
| GUI baseline / after import | 201.37 / 218.74 MiB RSS |
| GUI peak | 278.05 MiB RSS |
| Descendant-process peak, including native worker | 64.89 MiB RSS |
| Simultaneous GUI + descendant peak | 328.88 MiB RSS |
| Lowest host available RAM | 9,761.81 MiB |
| GUI swap use | 0 MiB |
| Grid-scroll heartbeat p95 / maximum interval | 16.40 / 37.38 ms |
| Sequential-scrub heartbeat p95 across passes | 18.77–22.24 ms |
| Largest heartbeat interval outside screenshot capture | 59.72 ms |
| Scrub control callback p95 / maximum | 3.28 / 6.43 ms |
| Sequential preview-ready median across passes | 244.90–264.07 ms |
| Mapped-viewer first-paint median / p95 | 265.99 / 303.15 ms |
| Playback completions in approximately 10 seconds | 37, about 3.7 fps |

The heartbeat is scheduled every 16 ms: these numbers are intervals, including that base period, not additional delay or measured display FPS. Screenshot encoding is intentionally separated; its maximum interval was 179.82 ms. A preliminary run observed a 209.53 ms project-roundtrip interval; it did not recur in the corrected run (maximum 31.54 ms), but remains an unresolved outlier.

Total NVIDIA device memory was 1,196 MiB before, peaked at 1,199 MiB, and returned to 1,196 MiB after exit. This includes the rest of the desktop and is not per-application accounting or a CUDA/HIP processing test.

## Memory trend and next work

| Scrub pass | GUI RSS, MiB | Cached thumbnails |
| --- | ---: | ---: |
| 1 | 250.30 | 35 |
| 2 | 253.46 | 35 |
| 3 | 268.40 | 35 |
| 4 | 268.98 | 35 |
| 5 | 272.50 | 35 |
| 6 | 275.98 | 35 |

The repeated workload added **25.68 MiB after the first pass**, with a fixed thumbnail count. After three reopens, idle GUI RSS was 277.91 MiB; reset reduced it to 267.49 MiB, still 66.12 MiB above baseline. This short measurement cannot distinguish allocator retention, GTK/driver caches, test instrumentation and a leak. Do not describe it as stable or leak-free. Profile retained allocations and repeat a longer bounded soak before setting a session-memory guarantee.

The next preview priority is sustained playback through the managed native path, with a bounded cache/transport and cancellation contract. The current per-frame worker/PNG round trip takes roughly a quarter second even on repeat visits. Stage profiling should identify how much comes from startup, decode, transforms and transfer before choosing the change. Preserve the current latest-request behavior and source-space crop correctness; do not add large in-memory frame queues to hide latency. Keep the single preliminary project-reopen stall on the profiling checklist.

## Evidence and limits

[Machine-readable record](../benchmarks/engine/real-photo-validation-2026-11-25.json) contains phases, distributions, checkpoints, installed provenance and artifact hashes. [The benchmark guide](../benchmarks/engine/README.md#installed-real-photo-gui-probe) includes reproduction and the sampler self-check. Local screenshots, raw samples and scratch project are in ignored `build-native-foundation/real-photo-run-2/`; GPU samples are in `build-native-foundation/real-photo-gpu-2.json`.

An initial sampler inspected only the main thread's children and missed worker-thread subprocesses. The corrected run enumerates every thread's children; a subprocess-from-worker-thread self-check passes. Initial aggregate/descendant numbers are excluded. Initial first-paint data also included results produced while the viewer was hidden; the corrected metric requires it to be mapped when ready.

The native worker budget was 2 GiB. Cooperative test guards stop above 2 GiB summed RSS or below 3 GiB host available RAM; neither triggered. These guards are not an aggregate kernel memory ceiling. Sampling at 50 ms can miss shorter peaks and RSS sums can count shared pages twice; filesystem cache and GPU allocations are excluded. Filesystem cache warmth and desktop activity were uncontrolled. The 19 real sequence cards complement the previous 10,000-card synthetic test; 11,023 imported images do not mean 11,023 rendered cards or decoded frames.

No export, intentional OOM, AMD/CUDA processing, slow-storage, TIFF/RAW/HDR or long-session qualification was performed. Existing application regression results remain those of the unchanged virtualization build; this task adds the benchmark and evidence only. No push or release.
