# 4K ProRes and long-clip Deflicker profiling — 27 November 2026

Follow-up: [bounded encoder and analysis parallelism](BOUNDED_PARALLELISM.md) is now implemented, qualified and installed locally. The measurements below remain the pre-optimization profiling record.

**Profiling is complete: ProRes encoding consumes 73–74% of 4K export time; JPEG decoding consumes 76% of first-time Deflicker analysis.** Both full exports match their production baselines frame-for-frame at the encoded-packet level. Charged memory stays below 1,283 MiB, with all safeguards unchanged. The next candidates are bounded encoder parallelism and bounded analysis decoding.

![Measured stage shares](../benchmarks/engine/export-analysis-profile-2026-11-27.png)

## Scope and controls

This campaign profiles the existing production paths using a disposable diagnostic renderer; it adopts no optimization and changes no installed binary, memory policy or quality setting. The fixture is the longest supplied sequence: **999 distinct 4592×2584 JPEGs**, beginning `P1280001.JPG`. Analysis uses every source frame, full-frame reference, strength 0.6 and window 31. Export retains the centered 4032×2268 crop at (280,158), 3840×2160 output, 24 fps, ProRes 422 HQ/profile 3, 10-bit 4:2:2 and the same correction curve. CUDA processes images; ProRes encoding remains on CPU.

Fifteen fixed-size wall-time/call counters instrument a separate copy of the native source. An untouched control uses the same compiler, headers, optimization flags and private FFmpeg/lcms2 libraries. The production renderer, application code and installation remain unchanged. The patch measures serial analysis/export stages, including waits; it does not measure CPU utilization, allocation stacks or isolated GPU kernels. GPU time includes synchronous processing and transfers. Initialization, frame ownership and teardown are partly unassigned. These timings cannot characterize overlapping preview pipelines.

## Deflicker analysis

| Variant | First analysis | Cached reuse | Strength edit |
| --- | ---: | ---: | ---: |
| Installed | 77.198 s | 5.44 ms | 19.21 ms |
| Uninstrumented control | 77.652 s | 5.30 ms | 15.94 ms |
| Instrumented | 77.008 s | 5.16 ms | 15.49 ms |

All three variants produced **identical luminance sample files and correction curves**. Cached reuse and strength edits started no additional native analysis; restoring strength restored the original curve hash. The graph contained 999 points, below its 1,024-point cap. No unreliable or limited samples were reported for this fixture.

The instrumented native pass took 76.981 seconds: **58.291 s decoding (75.72%)**, **13.936 s converting to RGB16 (18.10%)**, **2.757 s reading packets (3.58%)**, and **1.429 s measuring luminance (1.86%)**. About 0.560 s was unassigned. The installed Python signature work took 21.29 ms across two calls; writing corrections took 8.37 ms and reading the graph 2.65 ms. These Python timings cover the first prepare call only. They do not account for the tens of seconds spent preparing a long clip.

The first optimization candidate is bounded parallel full-resolution JPEG decoding, drawing on the existing preview decoder slots while preserving source order, color handling, cancellation and budget admission. RGB16 conversion is the second target. This evidence does not justify reducing analysis resolution or precision, or replacing the correction/graph algorithms. No such candidate was implemented here.

## Full 4K ProRes profiles

| Stage | CPU processing | CUDA processing |
| --- | ---: | ---: |
| JPEG decode | 67.676 s (12.39%) | 67.607 s (12.41%) |
| RGB16 conversion | 16.719 s (3.06%) | 17.197 s (3.16%) |
| CPU correction / GPU lookup preparation | 18.105 s (3.32%) | 1.898 s (0.35%) |
| CPU filters | 34.133 s (6.25%) | 16.564 s (3.04%) |
| GPU processing including transfers | 0.000 s (0.00%) | 25.008 s (4.59%) |
| ProRes encoding | 398.351 s (72.96%) | 405.333 s (74.38%) |
| Packet read | 8.654 s (1.58%) | 8.104 s (1.49%) |
| Mux | 1.509 s (0.28%) | 1.572 s (0.29%) |
| Finish / publication | 0.022 s (0.00%) | 0.053 s (0.01%) |
| **Complete render, including launch** | **546.013 s / 1.830 fps** | **545.107 s / 1.833 fps** |

The native elapsed totals are 546.004 and 544.972 seconds; approximately 0.825 and 1.633 seconds are unassigned. Percentages use native elapsed time. CUDA improves the measured correction/filter portion, but the 398.351/405.333 seconds spent in CPU ProRes encoding dominates both runs. The 0.17% total difference is not a meaningful speed advantage in these single measurements. The production encoder is currently configured for two threads; a bounded thread-count comparison is the next candidate, not an automatic switch to unrestricted threading.

The outputs remain approximately 3.703 GB (CPU) and 3.698 GB (CUDA). Every one of the **999 encoded packets per backend** matches the corresponding earlier installed-production export, including packet timing. The earlier files' SHA-256 hashes were checked before comparison. Each new file also decodes fully to **999 frames / 41.625 seconds, 3840×2160, 24 fps, yuv422p10le, BT.709 matrix and limited range**. This is equality to each backend's previous encoded output; CPU and CUDA are not asserted equal to one another, and lossy ProRes is not asserted equal to the original images. Verification took about 83 seconds after each render and is excluded from render timings. The complete export/verification scope ran for 1257.542 seconds.

## Calibration

Each backend rendered the same middle 24 frames with installed, untouched-control and instrumented binaries. CPU times were 13.344 / 13.343 / 13.330 seconds; CUDA times were 13.482 / 13.548 / 13.538 seconds. CUDA execution order was reversed. Every encoded packet and its timing matched within each backend. The largest instrumented-versus-installed timing difference was about 0.4%; these single measurements show no large instrumentation penalty, but are not a statistical overhead bound.

OS-cache warmth and desktop scheduling were not controlled. Today's uninstrumented controls closely match the instrumented runs. The full-render and first-analysis times differ from the earlier larger-workload campaign; that historical comparison does not establish a production regression or an instrumentation cost. No cause for the between-campaign difference was established.

## Quality, memory and cleanup

**31 diagnostic-renderer CPU/CUDA precision and reusable-cache tests passed with no skips**, and **25 diagnostic/guard tests passed**. They include independent resampling references, 16-bit correction coverage and fresh/reused worker agreement. Analysis-file and full-export equality checks add real-photo evidence without replacing those precision tests.

| Guarded phase | Charged peak | Aggregate RSS peak |
| --- | ---: | ---: |
| Three full analysis passes | 1282.391 MiB | 190.078 MiB |
| Six short calibration exports | 932.812 MiB | 610.387 MiB |
| Two full exports plus verification | 1282.500 MiB | 616.797 MiB |

Charged memory includes filesystem cache; process RSS is a different measurement. The local app policy remains **1,280 MiB soft reclaim / 1,536 MiB diagnostic stop / 2 GiB hard cap / zero swap / grouped OOM handling**. Native allocation/admission checks, 2 GiB aggregate-RSS stop, 3 GiB available-host reserve, 512 MiB free-global-VRAM reserve, AC checks, read-failure stops and 5 GiB disk reserve remain active. Telemetry retains at most 2,048 samples plus lifetime extrema; stage timing uses 15 fixed counters. The export app/supervisor deadlines were set to 1,800/1,860 seconds before launch. No limit was raised during a run.

Only expected soft-reclaim events occurred. There were **no hard-limit, OOM, swap, memory/hardware or deadline stops**. No parallel performance workload, intentional allocation-to-failure probe, resolution reduction, allocator trimming or global/original cache flush was used. This stage profiler is diagnostic only. Hardware remains the NVIDIA Quadro RTX 3000 with 6 GiB VRAM and driver 620.70.06, using the existing Linux Flatpak foundation libraries.

Independent cleanup found no diagnostic renderer/benchmark process or temporary job/cache files. All **33 installed and 33 private-app hashes**, seven production source/policy hashes and ten diagnostic-build/patch hashes match. The **11,023-file / 43,962,287,616-byte source metadata inventory** is unchanged. AC remains connected; global GPU memory returned to **4 MiB**. The small retained sample/curve files and completed movies are deliberate evidence artifacts, not abandoned temporary files.

The [validation record](../benchmarks/engine/export-analysis-profile-validation-2026-11-27.json) retains native commands, stage counts, stream metadata, source/build hashes, guard summaries and artifact hashes. The [diagnostic patch](../benchmarks/engine/export-analysis-profile.patch) is separate from production; [reproduction notes](../benchmarks/engine/README.md#serial-prores-and-deflicker-analysis-profiling) describe its scope. Raw scripts/logs and movies remain in ignored `build-native-foundation/export-analysis-profile/`. Existing production-baseline media and evidence were preserved. No installed rebuild, commit, push or release was performed.

## Next development gates

1. Prototype a small, bounded encoder-thread comparison for ProRes, starting from the current two encoder threads. Keep profile, pixel format and all quality options fixed. Measure both throughput and charged memory; compare every encoded frame or decoded pixels before adoption. More threads are a candidate, not a demonstrated improvement.
2. Assess bounded parallel JPEG decoding for first-time Deflicker analysis. Preserve every-frame full-resolution analysis, exact samples/curves and existing error/cancellation behavior; do not enlarge caches or relax memory guards.
3. Qualify export transitions, cancellation and responsiveness. The later [export workflow](EXPORT_WORKFLOW.md) deliberately pauses playback; simultaneous playback/export is not a development goal.

All real inputs here are 8-bit JPEGs. Synthetic precision tests cover high-bit-depth processing correctness separately; long high-bit-depth input, RAW/HDR, AMD, other platforms, larger pixel dimensions, longer distinct clips, cold-boot performance and new multi-hour workloads remain unqualified. Catalog metadata still scales with file count; bounded pixel buffers and telemetry are not a promise of constant total memory for arbitrary catalogs.
