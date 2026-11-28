# Larger-sequence and export qualification — 27 November 2026

**All 11,023 distinct source photos received a complete corrected CUDA playback pass, and four 999-frame exports passed decoding and sampled-quality checks.** Memory stayed within the unchanged limits. The catalog required two batches: the first respected its existing 1,200-second deadline, and the unfinished sequences were rerun completely in the second. This is headless workload coverage, not a new GUI presentation or concurrent-workload qualification.

## Catalog coverage

The supplied catalog contains **19 sequences of 115–999 distinct 4592×2584 JPEGs**, totaling **43,962,287,616 bytes**. Inputs were mounted read-only. Each sequence used full-resolution decoding/correction, full-frame Deflicker analysis at strength 0.6/window 31, and 1280×720 display frames. The existing two-window cache remained capped at **128 MiB**; no source-resolution, resampling-quality or working-precision shortcut was added.

- Completed sequence rates: **23.9136–23.9237 fps**, paced toward 24 fps; weighted rate **23.9193 fps**. This measures headless reads, not Wayland paints or maximum unpaced throughput.
- **57 beginning/middle/end comparisons** matched fresh CUDA-worker output exactly. Each completed sequence also passed a loop-to-start comparison, used one persistent playback worker, and released its worker/cache afterward.
- Charged-memory peak: **1284.023 MiB**. Controller plus worker RSS peak: **525.246 MiB**. Cache peak, including small analysis files: **126.585 MiB**.
- First-batch post-close controller RSS stayed between **41.012 and 41.199 MiB** across its 17 completed sequences; four descriptors remained open. Catalog metadata is still proportional to file count; these figures do not promise constant metadata memory for arbitrarily large catalogs.

Playback rates exclude analysis and initial preparation. Across the 19 completed records, analysis took **723.0 seconds**, with a longest individual analysis of **67.1 seconds**. Initial windows took **0.881–0.999 seconds**. Longer Deflicker clips therefore still have a substantial preparation cost.

The first batch completed 17 sequences/9,881 photos and read another 618 frames before its unchanged **1,200-second diagnostic deadline** stopped it. Cleanup passed; the stop was not a memory event. The second batch used symlinks to the remaining **1,142 original files**, reran the 999-frame clip from the beginning, then completed the last 143-frame clip. Its original-file identities and full-source inventory were verified. Total batch time was **1322.2 seconds**, including the interrupted work. This is complete catalog coverage across two bounded runs, not one uninterrupted full-catalog pass.

## Long exports

All jobs used the same 999-frame source clip beginning `P1280001.JPG`, input/output 24 fps, a centered 4032×2268 crop at (280,158), and the same full-frame Deflicker settings. One **63.7-second** analysis was reused. Production native commands rendered serially through direct FFmpeg libraries; CPU remains the app default. CUDA accelerates image processing, while encoding remains on CPU. MP4 retained CRF 23/medium and 8-bit 4:2:0; ProRes retained profile 3/HQ and 10-bit 4:2:2. No codec quality setting was reduced.

| Processing | Format | Output | Render time | Frames/s | File size |
| --- | --- | --- | ---: | ---: | ---: |
| CPU | H.264 MP4 | 1920×1080 | 103.63 s | 9.640 | 0.054 GB |
| CPU | ProRes 422 HQ | 3840×2160 | 438.31 s | 2.279 | 3.703 GB |
| CUDA | H.264 MP4 | 1920×1080 | 90.51 s | 11.037 | 0.054 GB |
| CUDA | ProRes 422 HQ | 3840×2160 | 439.84 s | 2.271 | 3.698 GB |

Times exclude analysis, full decoding and reference comparisons. CUDA delivered **14.5% higher MP4 throughput** in this run. The ProRes difference was **-0.35%**, which provides no meaningful performance advantage in this single comparison. These were sequential single measurements, not randomized repeated trials or a cold-cache speed comparison. Profile the 4K ProRes stages before choosing an optimization; these measurements alone do not identify the limiting stage.

Every output decoded to **999 frames / 41.625 seconds at 24 fps**, with the expected dimensions, pixel format, BT.709 tags and limited range. The four files contain **3,996 exported frames** in total. First, middle and last frames were compared to fresh lossless RGB16 reference renders using exact decoded frame indices. All **six ProRes comparisons** additionally matched fresh single-frame ProRes renders exactly. MP4 and ProRes are lossy formats; RGB48 PSNR measurements in the evidence characterize the sampled compression differences, not an artistic acceptance threshold or equality to lossless originals.

The export campaign charged peak was **1319.094 MiB**, including full-file verification and reference jobs. The peak sample falls within the first CUDA 4K lossless RGB16 FFV1 reference-render interval, with about **1,293 MiB anonymous memory** nearby. This identifies the active verification job, not individual allocations; category reads are not atomic. Long multi-frame FFV1 exports remain unqualified. Growing multi-gigabyte output files did not require retaining the clip's pixel data in RAM. Quality comparisons transported at most one frame per decoder call and used fixed-size blocks for error calculations.

![Charged memory and export throughput](../benchmarks/engine/larger-workloads-2026-11-27.png)

## Quality, limits and cleanup

**31 installed CUDA/CPU precision and reusable-cache tests passed, with no skips**, before performance work. They cover independent Lanczos references, full 16-bit value ranges, exposure correction and fresh/reused worker agreement. **25 diagnostic/guard tests passed.** Real-photo checks above add longer-file and changing-sequence coverage; these JPEG originals are not a substitute for long high-bit-depth TIFF/PNG or HDR qualification.

The existing local Flatpak policy remained **1,280 MiB MemoryHigh, 1,536 MiB charged-memory diagnostic stop, 2 GiB hard cap, zero swap and grouped OOM handling**. Native CPU/data-allocation and GPU admission checks remained enabled, as did the 2 GiB aggregate-RSS stop, 3 GiB available-host reserve, 512 MiB free-global-VRAM reserve, AC-disconnect/read-failure stop and bounded telemetry. The export check additionally retained at least 5 GiB free disk space. No allocation-to-failure test, parallel performance job, profiler, forced garbage collection, allocator trim or global/original cache flush ran.

App-scope charged memory includes filesystem cache and is distinct from summed process RSS. Soft-reclaim events occurred as expected. There were **no hard-limit/OOM/swap events or memory/hardware guard stops**. The first catalog's time-limit stop is retained explicitly in the evidence. The catalog internal deadline stayed 1,200 seconds; its outer app/supervisor deadlines were 1,320/1,380 seconds. Export app/supervisor deadlines were 1,800/1,860 seconds.

Independent cleanup confirmed no remaining benchmark/renderer process, no native temporary job or reference file, and only the allowed playback lock files in caches. All **33 installed and 33 private app hashes** matched; the original **11,023-file metadata inventory** remained unchanged. The policy and processing binaries were unchanged. The machine was **NVIDIA Quadro RTX 3000, 6 GiB VRAM, driver 620.70.06**, on the existing Linux Flatpak foundation build. This local policy is not a universal shipped resource budget.

## Evidence and remaining work

The [validation record](../benchmarks/engine/larger-workloads-validation-2026-11-27.json) contains metrics, settings/stream metadata, reference results, limits/events, source and artifact hashes, and cleanup evidence. Raw data and the four exported videos remain in `build-native-foundation/larger-workloads/`; videos are under `exports/`. Large media are ignored build artifacts, not repository assets. The reused catalog benchmark gained optional Deflicker and persistent selected-backend checks; production code and quality settings did not change.

A provenance caveat is recorded in preflight: reusing the older `verify-before.py` regenerated `cuda-telemetry-hour/integrity-before.json` at its previous path. The prior evidence retains the old expected hash, but that one original timestamped snapshot is no longer available. Its current replacement is saved with this run. The prior hour's playback results, guard reports and final cleanup evidence remain unchanged; this does not replace or reinterpret those measurements.

Follow-up: [4K ProRes and long-clip analysis profiling](EXPORT_ANALYSIS_PROFILE.md) is complete and identifies encoding/decoding as the respective bottlenecks. [Bounded optimizations](BOUNDED_PARALLELISM.md) are now implemented and qualified; the later [export workflow](EXPORT_WORKFLOW.md) deliberately pauses playback. AMD hardware, other platforms, larger pixel dimensions, long high-bit-depth source sequences, HDR/RAW, cold-boot behavior and new multi-hour workloads remain unqualified. No rebuild, release, commit or push was performed.
