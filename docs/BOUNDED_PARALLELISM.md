# Bounded ProRes encoding and Deflicker decoding — 27–28 November 2026

**Implemented and installed in the local `foundation` build.** The complete 999-frame CPU ProRes export improves from **545.3 to 235.1 seconds (2.32×)**; two-slot Deflicker analysis improves from about **77.2 to 35.3 seconds (2.19×)** across reversed-order comparisons. Encoded outputs and analysis files match their baselines exactly. All safeguards remain enabled; the campaign's highest charged peak is **1283.172 MiB**. The campaign began on 27 November and completed just after midnight UTC on 28 November.

![Before and after throughput](../benchmarks/engine/bounded-parallelism-2026-11-27.png)

## Production changes

The native renderer now admits **up to six ProRes `prores_ks` encoder threads**, retaining the existing two-thread floor and adding workers only when the reported CPU count and memory budget allow. It starts from two threads. Each extra worker reserves output width × height × 16 bytes plus 8 MiB for frame/scratch storage and its stack, in addition to the existing geometry estimate. If there is insufficient headroom, it retains fewer workers. A 4K regression check under a 600 MiB native budget verifies the two-thread fallback. Native ProRes `threads` and `thread_type` overrides are rejected so encoder options cannot bypass this selection. Other encoders retain their existing two-thread policy. These estimates are admission safeguards; the existing process/cgroup limits and watchdogs remain the enforcement backstop.

Deflicker analysis now shares the existing **two-slot, single-thread-per-slot JPEG decoder** with preview. The consumer processes frames in source order; color management, RGB16 conversion, reference-area measurement and correction calculations remain unchanged. This path applies only to multi-frame 8-bit JPEG input. Single frames and other formats retain the serial decoder. There is no new growing queue, cache, public setting or dependency. The shared decoder was renamed to reflect its use beyond preview.

## Repeated Deflicker comparison

| Order | Installed serial | Parallel candidate/final | Speedup |
| --- | ---: | ---: | ---: |
| Serial then candidate | 77.737 s | 35.583 s | 2.18× |
| Final then serial | 76.669 s | 35.074 s | 2.19× |

Both rounds analyze all **999 distinct 4592×2584 JPEGs** in the longest supplied clip. The full-frame reference, strength 0.6 and window 31 are unchanged. All four luminance sample files and correction curves are byte-identical. Reuse and strength edits start no extra native pass. Charged peaks are **1283.172 / 1282.164 MiB**; aggregate RSS peaks are **275.902 / 275.316 MiB**. Order reversal supports the measured improvement; filesystem-cache warmth and desktop scheduling remain uncontrolled, so these are local measurements rather than universal speed guarantees.

## Encoder selection

The same middle 24 source frames were exported at 3840×2160, ProRes 422 HQ/profile 3, 10-bit 4:2:2, 24 fps, with the existing centered crop and Deflicker curve. CPU candidates ran in forward and reverse order:

| Encoder ceiling | First CPU run | Reverse CPU run |
| --- | ---: | ---: |
| 2 | 13.199 s | 13.354 s |
| 4 | 7.770 s | 7.879 s |
| 6 | 6.513 s | 6.445 s |

The CUDA comparison took **13.539 s installed / 6.431 s at six threads**. CUDA still accelerates image processing; ProRes encoding remains on CPU. All encoded packets and their timing match within each backend across the thread-count comparison. The calibration scope charged peak was **1196.070 MiB**, with aggregate RSS **746.820 MiB**. Six threads provides a useful improvement over four within the existing limits; larger counts were not tried.

## Full exports and installed qualification

A fresh unmodified installed CPU baseline and the final CPU/CUDA builds each exported the entire 999-frame clip sequentially, followed by full-file verification. No timer instrumentation was present in these renderers.

| Renderer | Processing | Complete render | Frames/s |
| --- | --- | ---: | ---: |
| Installed baseline, 2 encoder threads | CPU | 545.273 s | 1.832 |
| Final, 6 encoder threads | CPU | 235.078 s | 4.250 |
| Final, 6 encoder threads | CUDA | 227.325 s | 4.395 |

The CPU improvement is **2.32×**, or about **57% less render time**, against the fresh full-length baseline. The new CUDA render takes 227.325 seconds; no new full-length two-thread CUDA baseline was run in this campaign, so its controlled thread-count comparison is the short calibration above. CUDA versus CPU differences should not be generalized from these single long renders.

All **2,997 exported frames** decode successfully to 3840×2160, yuv422p10le, 24 fps, 41.625 seconds per file, with the expected BT.709 matrix and limited range. Every encoded packet and its timing matches its corresponding earlier production output; the new CPU render also matches this campaign's fresh baseline. CPU and CUDA are compared to their respective baselines, not asserted equal to each other or to lossless original images. File sizes remain approximately 3.703 GB for CPU and 3.698 GB for CUDA. Render timings exclude the approximately 83–84-second complete-file verification per job. The complete export/verification scope took 1259.684 seconds.

Export/verification charged memory peaked at **1282.500 MiB**, with **789.316 MiB aggregate RSS**. Charged memory includes filesystem cache and is distinct from process RSS. Expected soft-reclaim events occurred; all hard-limit/OOM/swap counters stayed zero and no deadline or hardware/memory guard stopped a job.

The local Flatpak commit is `457884ab5b2d96b1c446ce69a5f287c7a10ac2c330440e0b1c87d7c4f5a7ec05`. Only `bin/timelapse-render` changed among the **33 verified installed files**; app data, FFmpeg/GTK/CUDA libraries, the private baseline payload and existing release bundle were preserved. The installed-runtime check reran all 999 analysis frames in **34.821 seconds**, with exact samples and correction curve, then verified 24-frame CPU and CUDA ProRes exports against the calibration packets and decoded them completely. Those installed exports took **6.384 / 6.702 seconds**. Restart an already-open development app to load the updated installation.

Independent cleanup confirms no remaining test workers, job directories or analysis-cache files. All 33 installed hashes match the selected build, all 33 private-baseline hashes remain unchanged, and final source/candidate hashes match. The original **11,023-photo / 43,962,287,616-byte metadata inventory** and memory policy are unchanged. Global GPU memory returned to **4 MiB** and AC remained connected. Completed movies, tiny analysis files and the development bundle are deliberate ignored evidence artifacts.

The [validation record](../benchmarks/engine/bounded-parallelism-validation-2026-11-27.json) contains the production diff, exact commands, build/source hashes, test summaries, guard results, output metadata and artifact hashes. Raw scripts/reports/media remain under `build-native-foundation/bounded-parallelism/`. Earlier [profiling](EXPORT_ANALYSIS_PROFILE.md) identified the bottlenecks that motivated this change.

## Regression coverage and limits

The final renderer passes **385 tests**, with one compiler-dependent fsync fault-injection test skipped and four intentional memory-failure probes excluded. **25 diagnostic/guard tests** also pass. The earlier candidate's 378 passing tests overlap this final suite and should not be added to it. New tests compare parallel analysis against ordered single-frame serial analysis for baseline/progressive JPEG, grayscale, three chroma layouts, embedded profiles, full-frame and custom reference areas. Both sample records and generated correction curves must match exactly. Corrupt images, changed geometry/profile and cancellation must preserve existing destinations and remove temporary jobs. ProRes tests retain 10-bit pixel/reference checks, verify budget fallback and reject threading-option bypasses. Preview worker reuse, cancellation and CPU/CUDA precision are covered by the existing suites. Test native budgets were reduced from the older 4 GiB fixture to 2 GiB.

The unchanged local policy is **1280 MiB soft reclaim, 1536 MiB charged-memory diagnostic stop, 2 GiB hard cap, zero swap and grouped OOM handling**. Native admission/allocation checks, aggregate-RSS limit, host-memory/VRAM reserves, AC/read-failure stops, disk reserve and bounded telemetry remain active. No intentional OOM probe, allocator trimming, source-cache flush or concurrent performance job ran. Analysis, calibration and full-export jobs have separate fixed deadlines; the full export campaign uses the existing 1800/1860-second app/supervisor bounds.

## Remaining qualification

The later [export workflow](EXPORT_WORKFLOW.md) deliberately pauses playback; simultaneous playback/export is not a product goal. This work does not qualify arbitrary catalog lengths, larger pixel dimensions, long high-bit-depth source clips, RAW/HDR, AMD, other platforms or a new multi-hour workload. Synthetic precision tests cover high-bit-depth processing correctness separately. Source metadata still scales with catalog length; bounded pixel queues are not a constant-total-memory promise. Sanitizers were not repeated in this slice. No commit, push or release is part of this local development update.
