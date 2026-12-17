# Longer combined-export qualification — 28 November 2026

Historical baseline: the [updated EXIF renderer repeat](LONG_EXIF_COLOR_EXPORT.md) subsequently verifies correct tags and exact decoded-pixel equality against these retained outputs. Preserve this original campaign's payload and measurements.

This extends the [combined-delivery checks](COMBINED_EXPORT.md) using the unchanged installed foundation build. It exercises two distinct 999-photo sequences from the real test catalog, with source media mounted read-only. No renderer, library, codec setting, memory policy or installed payload is changed.

## Workload and quality checks

The saved schema-7 project orders `P1350001` before `P1280001`. Each clip retains independent crop position, trim, speed, hold and Deflicker settings. Both use a 4096 × 2304 crop of 4592 × 2584 JPEG sources and resize to 3840 × 2160. The source selection contains 1,998 photographs; trimming includes 1,992 of them. Retime and hold produce 1,111 output frames from the first clip and 800 from the second: **1,911 frames / 79.625 seconds at 24 fps**.

Each backend performs the same sequence, serially:

1. Load the saved project, preflight both clips, analyze each trimmed source independently, then produce one combined ProRes 422 HQ output.
2. Fully decode that file, verify every presentation timestamp, and confirm dimensions, frame count, 24 fps, HQ profile and 10-bit 4:2:2 format.
3. Reanalyze and render each clip separately using that backend's normal production path.
4. Compare **every encoded frame payload** against the matching segment of the combined file, including both sides of the join, dropped/duplicated frames and final holds.
5. Verify scratch cleanup and unchanged source inventory.

The separate references use the existing budget-admitted encoder parallelism; combined output retains its conservative two encoder threads. Exact payload equality is checked within each backend. This does not claim CPU and CUDA resizing produce identical encoded files to each other. Reference FFmpeg tools are used only for independent verification; production rendering continues through the native library worker.

## Safeguards and measurement

The existing 1,280 MiB soft-reclaim threshold, 2 GiB app hard cap, zero app swap, 1,536 MiB diagnostic early stop, 2 GiB aggregate RSS stop, 3 GiB host reserve, 512 MiB GPU reserve and 5 GiB disk reserve remain active. AC power is required throughout. Each backend has a 40-minute diagnostic deadline. Telemetry remains bounded to 2,048 samples per guard, with whole-run extrema retained. Benchmark events and progress are also bounded. No deliberate exhaustion probes or global cache flushes are used.

Charged memory includes source/output page cache as well as application allocations. The soft limit actively reclaims cache; `memory.high` events are expected and are not OOM events. Anonymous memory is reported separately to distinguish working allocations from reclaimable file cache.

The diagnostic helper is [combined_export_benchmark.py](../benchmarks/engine/combined_export_benchmark.py). Raw launchers, reports, saved projects, combined outputs and separate reference videos are under ignored `build-native-foundation/combined-export-long/`. The helper must run through the accompanying guards; it does not replace them.

## Results

| Processing backend | Combined export¹ | Complete campaign² | Peak app charged memory | Matched / fully decoded frames |
| --- | ---: | ---: | ---: | ---: |
| CPU | 18m24.6s | 29m25.1s | 1,285.977 MiB | 1,911 / 1,911 |
| CUDA | 18m19.6s | 29m02.5s | 1,284.246 MiB | 1,911 / 1,911 |

¹ Includes preflight, per-clip Deflicker analysis and the combined render. ² Also includes full decoding, timestamps, source checks and fresh separate references with full frame-payload comparisons. Both runs finish inside their original 40-minute deadlines.

**All 3,822 encoded output frames match their respective separate-render references exactly.** Both combined files fully decode with correct frame counts and continuous timestamps. Their output is 3840 × 2160, 24 fps, ProRes 422 HQ, `yuv422p10le`. A final guarded check confirms that codec/profile, pixel depth, color range/space/transfer/primaries, sample aspect and frame rate agree with all four separate reference files. **Existing color-tag gap:** `ffprobe` reports no explicit color primaries or transfer tags in either output path for these JPEG-source exports. The matrix is BT.709, range is limited and sample aspect is 1:1. Exact frame parity confirms preservation relative to the separate path; it does not establish a complete explicit color-tag policy. Review source color interpretation before assigning those tags in a later change. The original 11,023-file source inventory remains identical before/between/after both campaigns.

No app swap, hard-limit, OOM, OOM-kill or guard-stop event occurs. The soft-reclaim counter increases as intended: 130,817 events on CPU and 127,315 on CUDA. Total charged memory stays around 1,280 MiB while source/output file cache is reclaimed. Whole-campaign aggregate RSS peaks are 630.309 MiB on CPU and 822.641 MiB on CUDA; host available memory never falls below 20,705.926 MiB. GPU-wide usage peaks at 311 MiB during CUDA work and returns to 4 MiB after cleanup.

During the settled parts of combined rendering, anonymous memory has median values of **391.5 → 396.8 MiB** across the CPU clip boundary and **410.9 → 420.8 MiB** on CUDA. Within each second-clip sample window it varies by only **0.34 MiB**. These windows use progress samples from source frames 100–800 and 1,100–1,800. After each combined renderer exits, anonymous memory returns to about **30.8 MiB**; after the entire campaign it is about **33.2 MiB**. The chart includes the later separate-reference workers, whose existing encoder parallelism uses more working memory.

![CPU and CUDA memory during the longer qualification](design/combined-export-long-memory-2026-11-28.png)

The near-equal combined export times are measurements of this workload, not a general CPU/GPU ranking. CUDA handles correction/framing; ProRes encoding remains in the software encoder with the unchanged conservative two-thread combined policy. This task does not optimize that policy or lower image quality.

Cleanup verifies **all 35 tracked installed payload hashes**, unchanged memory policy, no render workers and no private render/analysis scratch directories. The installed commit remains `1e0d053fe2c84d917d45104662733730e268b2d4406e4edec3c8a6d549e7e054`. Completed videos and references are retained as qualification artifacts. No install, release, tag or push was performed.

**26 guard/diagnostic checks pass.** A preliminary smoke check verifies streaming packet hashes and full decode/timestamps on the earlier 48-frame output. The first long-run inventory assertion expected a 999/939 pair and stopped before analysis/rendering; inspection showed that both longest clips contain 999 frames. Only that diagnostic expectation was corrected. The complete production regression suite was not repeated because the installed production payload is unchanged.

See the [validation record](../benchmarks/engine/combined-export-long-validation-2026-11-28.json) for raw report paths, hashes, limits and per-phase memory summaries.

## Qualification limits

The missing primary/transfer tags observed in this campaign are addressed by the later [EXIF color follow-up](EXIF_COLOR.md). Preserve this campaign's original payload and measurements; the updated renderer has separate short CPU/CUDA full-resolution evidence.

This is a serial, headless, two-clip 4K ProRes/Deflicker workload on the current CPU and NVIDIA GPU. It does not repeat GUI presentation tests, qualify AMD/other platforms, establish multi-hour repeated-job stability, or cover every source format, clip geometry or codec. Cache state is not deliberately controlled. The previous short combined-output and high-bit-depth regression evidence remains separate.
