# Preview memory and playback follow-up — 25–26 November 2026

The [bounded parallelism update](BOUNDED_PARALLELISM.md) is implemented and installed in the local `foundation` build: up to six budget-admitted ProRes encoder threads and two ordered JPEG decoder slots for Deflicker analysis. Full 999-frame CPU export improves **545.3 → 235.1 s (2.32×)**; repeated analysis improves **about 77.2 → 35.3 s (2.19×)**. Final CUDA export takes **227.3 s**. All 2,997 full-export frames and analysis results match their respective baselines; installed analysis and CPU/CUDA checks pass. Charged peak stays **1283.172 MiB** with unchanged safeguards, no hard-limit/OOM/swap/guard stop, and verified cleanup/source integrity. **385 regression and 25 diagnostic checks pass** (one compiler-dependent test skipped; four intentional memory-failure probes excluded). Next improve stage-specific performance and broaden source/device coverage; AMD remains pending.

The earlier [4K ProRes/Deflicker profile](EXPORT_ANALYSIS_PROFILE.md) identifies **ProRes encoding at 73–74% of export time** and **full-resolution JPEG decoding at 76% of analysis time**. Two 999-frame 4K HQ exports match all production encoded packets and fully decode; installed/control/profile analysis samples and curves are identical. Charged peak stays **1282.5 MiB** with unchanged guards and no OOM/swap/guard stop. Cleanup and source/install integrity pass; 31 precision/cache and 25 diagnostic checks pass. No production code or quality setting changed. Next assess bounded encoder parallelism and bounded analysis decoding, then qualify export transitions and cancellation; AMD and broader source/platform coverage remain open.

The [larger-sequence/export qualification](LARGER_WORKLOADS.md) covers **all 11,023 distinct photos / 19 sequences**, corrected headless CUDA playback at **23.91–23.92 fps**, and **four 999-frame CPU/CUDA exports** (1080p H.264 and 4K ProRes HQ). All 57 fresh-worker comparisons, full output decodes and six fresh ProRes frame comparisons pass. Charged peaks stay **1284.023 MiB for playback / 1319.094 MiB for exports** under unchanged limits. The catalog's existing 20-minute deadline stopped the first batch safely; the remaining sequences passed in a second batch. No OOM, swap or memory-guard stop occurred; cleanup/source/install integrity passed. CUDA improves measured MP4 throughput by 14.5%, with no meaningful 4K ProRes advantage. Production/quality settings are unchanged; 31 precision/cache and 25 diagnostic tests pass. ProRes/analysis costs are now profiled in the follow-up above; the later export workflow deliberately pauses playback; GUI cadence, AMD and broader input/platform coverage remain separate gates.

## Installed CUDA preview — 27 November 2026

The [one-hour history-capacity check](CUDA_TELEMETRY_HOUR.md) confirms that the earlier GUI-memory rise **largely levels off after the 2,048-entry charged-memory history fills**, about 34m51s into playback. GUI minute medians rise **1.109 MiB over minutes 10–30**, then only **0.059 MiB (60 KiB) over minutes 40–60**, with about 95% lower fitted growth. The unchanged policy holds charged peak at **1,283.102 MiB**; all safety, frame-order, reset, cleanup and integrity checks pass. Overall playback is **23.8551 fps across 3,600.529 s / 746 loops**; minutes 24 and 26 dip and the maximum paint gap is 15.535 s. User-confirmed desktop interaction is relevant context, not a proven cause. Post-capacity minute rates remain 23.9476–24.0140 fps. Processing and safety settings are unchanged; 25 diagnostic tests pass, and actual playback verifies the added fixed-size fill timestamp. Next broaden distinct input/export coverage; uninterrupted presentation, AMD and longer durations remain separate qualification limits.

The earlier [thirty-minute cold-start soak](CUDA_SOFT_RECLAIM_SOAK.md) completes **1,800.282 s at 23.9957 fps**, 43,199 frames and 375 loops under the unchanged 1,280 MiB soft-reclaim policy. Charged peak is **1,283.828 MiB**; all minute rates are 23.9626–24.0138 fps, maximum paint gap 79.908 ms, and frame order/reset/cleanup/integrity pass. No hard-limit, OOM, swap or guard-stop event occurs. GUI minute medians rise **1.320 MiB from minutes 10–30**; the 1,775/2,048-entry charged-memory history is still filling, so exact attribution and a later plateau remain open. Installed binaries, pixel processing, diagnostic code and policy are unchanged. Next check behavior after the history fills, then larger distinct sequences/exports and broader devices. This extends the selected-policy workload to thirty minutes, not the historical two-hour qualification.

The earlier [cold-start soft-reclaim follow-up](CUDA_SOFT_RECLAIM.md) adds **1,280 MiB MemoryHigh** to the existing local app scope. A verified cold-copy launch now completes five minutes at **23.9897 fps**, 62 loops and a **1,283.086 MiB** peak, down from 1,541.313 MiB. The 1,536 MiB early stop, 2 GiB hard cap, zero swap, native checks and other guards remain unchanged. A more aggressive 1 GiB candidate was rejected for poorer playback. **25 diagnostic and 31 precision/cache checks pass**; installed binaries, image processing and sources are unchanged, and cleanup passes. The observed short-workload cold-start failure is resolved; next qualify longer cold-start playback and larger sources/exports under this policy. It is local qualification configuration, not an automatically shipped or universally qualified budget.

The earlier [cold application/runtime investigation](CUDA_COLD_LAUNCH.md) reproduced a **1,541.313 MiB** charged peak and safely stopped at the existing **1,536 MiB diagnostic threshold**. Near the peak, **1,108.957 MiB was file-backed versus 417.324 MiB anonymous**. The same private files, reopened warm, completed five minutes at **24.0000 fps** with a **642.023 MiB** peak. No swap or limit/OOM events occurred; cleanup and source/install checks pass. This demonstrates a cold-cache contribution at the larger magnitude, but does not retrospectively reconstruct the historical peak. That baseline did not qualify within the diagnostic budget; the soft-reclaim follow-up above addresses the observed short-workload failure without raising safety ceilings. This was a verified cold-copy launch, not a cold boot.

The earlier [source-cache comparison](CUDA_CHARGED_MEMORY.md) isolated **361.102 MiB** of photo-page-cache charge after reset, with similar anonymous memory. Its bounded composition telemetry and 11 passing diagnostic tests are unchanged in this follow-up.

The [two-hour AC-powered CUDA soak](CUDA_TWO_HOUR_AC_SOAK.md) completed **7,201.111 seconds at 23.9556 fps**, 172,507 frames and 1,500 loops. Correct frame order, pause/resume, reset, source inventory and cleanup pass. GUI minute medians stay within 267.656–267.762 MiB over minutes 10–120 (+0.105 MiB); no checkpoint RSS step reaches 1 MiB. App charged memory peaks at **1,484.824 MiB**, below the 1,536 MiB early stop and 2 GiB hard limit, but higher than before; its exact historical composition was not captured. No swap, limit/OOM events or guard stop; AC remains connected. Installed application and all 33 hashes are unchanged; CPU stays default.

Average throughput and bounded retention pass for this workload; uninterrupted 24 fps does not. There is a **7.082-second paint gap**, one 19.831 fps minute and 402.871 seconds unfocused. Next: extend qualification of the selected soft-reclaim policy, collect timestamped stall evidence, then broaden input/storage coverage and portable GPU packaging; AMD awaits hardware. Operation beyond two hours remains unqualified. Earlier evidence: [successful one-hour soak](CUDA_HOUR_SOAK.md) and [incomplete battery attempt](CUDA_TWO_HOUR_SOAK.md).

## Earlier host GPU preview worker — 26 November 2026

The [reusable host GPU worker](GPU_PREVIEW_WORKER.md) now feeds the existing two-window cache at **24.00 fps for two minutes**, with one worker PID, 25 loops, 573.32 MiB aggregate RSS peak and 121.29 MiB disk peak. Full-resolution correction and precision are retained; no memory guard fired. This is headless cache delivery, not GTK/Wayland presentation. That host-only measurement preceded the [Flatpak qualification](FLATPAK_GPU.md). CPU remains the default; longer retention and AMD hardware remain open.

## Earlier GPU assessment — 26 November 2026

The [host GPU assessment](GPU_DEFLICKER_ASSESSMENT.md) now measures fused full-precision correction and Lanczos resizing at **21.44 fps** across short 24/19-frame jobs and **30.12 fps** across repeated 115-frame streams, including transfers and worker startup. The longer diagnostic keeps fixed pixel buffering and peaks at 558.46 MiB aggregate RSS with no guard events. Short jobs remain below 24 fps: next reuse one contained GPU worker/context across bounded windows, then qualify Flatpak containment/packaging and actual GUI delivery. CPU defaults, production renderer, installed app and cache policy are unchanged; AMD execution remains unqualified.

The [real-photo baseline](REAL_PHOTO_GUI_BENCHMARK.md) exposed growing RSS during repeat scrubbing and slow playback. The bounded JPEG decoder pipeline now reaches 24 fps through a cold 2,600-frame logical sequence and across its loop boundary. Residual paint jitter and hours-long retention remain open.

## Further Deflicker CPU investigation — 26 November 2026

The correction/resize experiments did not produce a useful replacement for the existing pipeline. Changing thread balance, using native-endian pixels, compiling an optimized scaler, correcting conversion stripes and vectorizing verified exposure arithmetic all retained the tested cache bytes but missed the throughput requirement. The additional complexity was rejected. Packaged worker startup is only about 2 ms, so the larger host-library startup overhead is not an installed-app bottleneck.

One small I/O change is retained: disposable session caches skip `fsync`, while retaining checked writes/flush/close and atomic publication. Exported media still synchronizes before publication. Alternating three 24-photo windows gives median 1.186 seconds with synchronization versus 1.140 seconds without it (about 4% less time); the barrier itself costs 35–40 ms per window. Larger write buffers did not add enough benefit to retain. Pixel processing, buffers, thread counts and cache limits are unchanged. Final installed tests: 481 passed, 24 skipped, four prohibited probes deselected; focused ASAN/LSAN: 51 passed. Compiler-dependent synchronization fault injection passes on the host. See the [full record](../benchmarks/engine/deflicker-resize-validation-2026-11-26.json).

The uninstrumented installed three-minute check improves from 19.15 to **19.68 fps**: 3,544 painted frames, 30 loops, 556.02 MiB aggregate RSS and 121.29 MiB disk peak. Final-minute GUI medians settle near 268.27 MiB. Loop gaps span 115–328 ms; order, pause/resume, reset, analysis/cache cleanup and read-only source inventories pass. No swap, focus loss or resource guard stop is recorded. This is a modest improvement, not a 24-fps qualification or a multi-hour retention result.

The corrected 24-fps gate remains open. The next processing assessment should measure an end-to-end GPU correction/resize path, including transfers and enforced Flatpak memory containment, while retaining the CPU reference and fallback. A faster GPU path has not yet been established; this is the next candidate to qualify, not a performance guarantee.

## Earlier corrected Deflicker preparation — 26 November 2026

The ordinary/retimed results below do not establish corrected playback performance. Deflicker adds full-resolution RGB48 conversion and linear-light exposure correction before resizing. Profiling found correction and resizing dominate its cold cache preparation. The retained change pre-encodes lookup-table byte order, caches loop bounds, overlaps preparation with the preceding frame's resize/write, and caps corrected-cache scaling at six threads. It adds at most one prepared image, retains two JPEG decoders and one cache builder, and preserves every tested display byte. Ordinary preview/export filter threading, disk budgets and image quality are unchanged.

Three repeated 24-photo host microbenchmarks fall from roughly 2.2 seconds to 1.13–1.20 seconds per window. The installed 60-second diagnostic improves from the previous 11.20 fps baseline to 19.75 fps, with a 554.86 MiB GUI-plus-worker peak and 121.29 MiB disk peak under the 128 MiB ceiling. It remains below the 23.5-fps acceptance threshold. More buffering, additional resize stages, SIMD/approximation experiments and planar intermediate formats were rejected because they did not provide sufficient speed/memory benefit or changed output pixels. The native host-library startup cost is separate from the installed-app measurement.

The longer three-minute confirmation paints 3,450 frames / 29 loops at 19.15 fps, with 553.50 MiB aggregate RSS and 121.29 MiB disk peak. GUI medians settle at about 265.89 MiB in the final minute. Loop gaps are 148–409 ms; retained heartbeat p99 is 21.84 ms. Frame order, pause/resume, clip change, reset and both playback/analysis cleanup pass, with no swap, guard stop or recorded focus loss. The original-photo metadata inventory is unchanged. This confirms improved bounded behavior over three minutes; the corrected-throughput gate remains open.

Validation: 480 installed regression tests and 49 focused ASAN/LSAN checks pass; four intentional memory-stop probes remain excluded. Exact cache hashes, full 16-bit component-domain tests, odd-sized managed JPEGs, sparse source indices and failure/cancellation cleanup protect the correction path. See [Deflicker scope](DEFLICKER.md) and the [qualification record](../benchmarks/engine/deflicker-playback-validation-2026-11-26.json). The remaining target requires faster full-resolution correction/resizing, not a larger disk-cache claim. Other formats/devices, GPU/AMD and multi-hour retention remain open.

## Retime-aware preparation — 26 November 2026

The bottleneck was processing every source image even when fast retiming drops it. More scaler threads did not improve total preparation; four decoder/four scaler threads used about 110 MiB more in the host profile and still missed the required rate. Neither variant was shipped. Instead, each existing source window now prepares only the indices selected by the shared `TimingMap`. Omitted image2 packets bypass decoding/scaling. Displayed images follow the same full-resolution decode, ICC and Lanczos/RGB48 path; no resolution or precision reduction was introduced.

In six paired host-library microbenchmarks over three real 24-photo windows, full-window preparation has a 0.845-second median; preparing the 12 displayed frames has a 0.531-second median (37.2% less time). Every selected display byte matches its full cache; full-cache hashes still match the earlier renderer. Host microbenchmarks are separate from the installed Wayland results below.

The same 999-photo JPEG sequence, 976 included frames, example 0.5×–2× node curve, crop and 24-frame hold are retained. The production comparison uses the existing 5 GiB ceiling and the same two-minute harness:

| Measurement | Previous full-window preparation | Retime-aware preparation |
|---|---:|---:|
| Whole-run painted fps | 23.42 | 23.98 |
| Slowest first-minute ten-second interval | 18.79 fps | 23.80 fps |
| GUI + worker peak RSS | 407.50 MiB | 406.74 MiB |
| Disk peak | 2.51 GiB | 2.09 GiB |
| Whole-run target | Failed | Passed |

A separate three-minute run forces eviction with the same 128 MiB diagnostic cap: 4,314 frames, 4 loops, 23.94 fps, 406.89 MiB aggregate peak and 126.56 MiB disk peak. Its retained-tail window-entry request p99 is 32.41 ms (previous ten-minute check: 359.26 ms). Maximum loop paint gap is 51.18 ms; ordinary cadence jitter remains, so this is approximately 24 fps throughput, not a promise that every presentation meets a 41.67 ms deadline. Both new runs report no unfocused time, swap or guard stop. Focus alone does not prove unobscured visibility.

Pixels, source map, frame order, holds, seeks, pause/resume, reset and cleanup pass their checks. The 11,023-file original-photo metadata inventory is unchanged, and originals were mounted read-only. The existing 2 GiB aggregate stop/worker budget, 3 GiB minimum host availability, 512 MiB minimum global VRAM availability, fail-closed monitoring and deadlines remain in force. No intentional OOM or memory-stop probes were run.

Validation: **410 installed tests passed**, 23 skipped, four prohibited probes deselected; **25 ASAN/LSAN checks passed**. Cases include exact managed JPEG and high-bit-depth pixels, fractional/node/legacy clocks, empty-window prefetch, two-slot eviction, changing speed/undo/source seeks, cancellation, malformed indices and preserving previous output on failure. All 29 installed file hashes match the tested build `d6579c8f87482418450ae088b417ace609141020d93b538e3e964b123b68f141`; only the app cache integration, Python/native cache planners and worker changed from the prior build. GTK and FFmpeg libraries are unchanged.

This closes the measured uncached fast-section gap for this JPEG curve on this machine. The common seek precheck prepares a few windows before timed playback, and the operating-system file cache was not flushed. Other curves/rates, storage devices, high-bit-depth throughput, multi-hour retention, HDR, AMD and other platforms remain unqualified. Preview selection is not full-source validation; exports continue to process the included source range. Proceed with Deflicker while preserving these performance gates. See [qualification record](../benchmarks/engine/retime-selective-validation-2026-11-26.json) for raw reports, profiling, hashes, safeguards and local artifact paths.

## Retime soak and cache comparison — 26 November 2026

The longer check completes the memory/correctness follow-up to the editable Retime slice, but exposes an uncached-throughput gap. The installed app is unchanged at `d3416c27bf2d7378ca108c4e486e41fb8f3049a143d9e0c9991c0b71c0825034`; all 29 recorded installed hashes match before and after testing. Only benchmark tooling and documentation changed.

Both runs use the largest real sequence in the supplied folder: 999 distinct 4592×2584 JPEGs beginning at `P1280001.JPG`. Trim includes source positions 12–987 (976 frames), the example node curve ranges from 0.5× to 2×, and the one-second hold follows 1,049 moving frames: 1,073 output frames total. The same crop, curve and source files are used in the comparison. Original files are mounted read-only; the 11,023-file metadata inventory remains unchanged.

| Check | Ten minutes, 128 MiB diagnostic cache | Two minutes, existing 5 GiB production ceiling |
| --- | ---: | ---: |
| Presented frames / loops | 12,928 / 12 | 2,814 / 2 |
| Whole-run painted rate | 21.54 fps | 23.42 fps |
| Aggregate RSS peak | 407.22 MiB | 407.50 MiB |
| Disk peak | 126.56 MiB | 2.51 GiB |
| GUI swap / guard stops | none / none | none / none |
| Frame order, source map, hold, cleanup | passed | passed |

After minute three, the diagnostic run's per-minute GUI RSS medians range from 266.699 to 266.738 MiB (0.039 MiB spread). Live GUI descriptors remain at 73–74 and threads at 28–29 during playback, varying with worker activity rather than accumulating. Twelve loop boundaries range from 18.48 to 50.75 ms. Pause/resume, end-hold seeks, clip change, reset and cache-file cleanup pass. This is evidence of bounded behavior over ten minutes, not a multi-hour leak guarantee.

The long run records 24.31 seconds without focus, so its wall average includes background delays. Other active checkpoint intervals still average about 22–23 fps. In the retained timing tail, requests crossing source-cache windows have p95/p99 latencies of 303.84/359.26 ms, versus 20.07/21.97 ms inside a window. Focus alone does not prove visibility, and the longest whole-run paint gap includes desktop activity.

The controlled production-cache comparison records no unfocused time. Its first pass falls to 18.79 fps in the fastest ten-second section, then the final cached minute averages about 23.96 fps. Final-minute request latency is p99 26.18 ms, maximum 31.90 ms. This strongly points to preparing uncached source windows as the remaining bottleneck, rather than a persistent cost in the curve editor or frame-map lookup. Both raw whole-run `target_met` values remain false; the cached final-minute figure is reported separately. No application cache default was raised, and image quality/decoder settings were unchanged.

Keep uncached fast-retime preparation ahead of Deflicker: profile decode, conversion, scaling and worker startup, then reduce the measured bottleneck while preserving bounded resources and source quality. Do not use a larger cache to claim the cold-playback target is solved.

Safeguards remain 2 GiB worker/aggregate RSS, at least 3 GiB host-available memory, each run's explicit disk cap and at least 512 MiB globally available VRAM. Three consecutive GPU-monitor failures or a memory-monitor failure abort the run. No intentional memory-stop probes were run. Native/app suites and sanitizers were not repeated because production code is unchanged; guard/sampler self-check, compilation/diff checks and the 20-second real-app precheck passed. Full scalar counts/peaks and checkpoint summaries cover the run; distributions/raw samples are bounded retained tails. AMD/GPU processing, other formats, HDR and other operating systems remain outside this check.

![Memory and playback comparison](../benchmarks/engine/retime-soak-2026-11-26.png)

Record and local artifact pointers: `benchmarks/engine/retime-soak-validation-2026-11-26.json`.

## Per-sequence Trim/Hold — 26 November 2026

The installed Trim workspace follows the approved source-endpoint design: inclusive numeric first/last frames, thin In/Out guides with wide selection targets, zoom/scroll/Fit all, and a visible held-frame block. Version-4 projects persist per-sequence input FPS, retime, trim and hold through switching, deselection, undo, presets, reopen and manual relink. Older project defaults remain readable. Native and CLI exports start at the included range and never decode excluded source files. Hold freezes the final moving output frame after retiming.

The final installed suite passes **339 tests** (23 skipped, 4 intentional memory-stop cases deselected). Focused model/project/cache/app tests pass 93 checks. Thirty trim/hold pixel cases cover five legacy presets, single-frame and wider ranges, slow/fast retiming and deliberately corrupt excluded files; exact RGB16 output agrees with the map in native and CLI renders. Sixty-six focused cases pass Address/Undefined/Leak sanitizers; the final empty-output fixture using the packaged trim filter also passes separately. An empty native export now fails before replacing an existing file. One-frame padding uses an explicit positive count because duration padding could round to zero at the input rate.

The first short real-photo check exposed unnecessary preparation at trimmed loop boundaries. The final app prepares the unchanged bounded `PlaybackSession` over the included source domain, producing balanced windows at both ends. Editing trim bounds invalidates this cache; changing speed or hold retains it. No new decoder slots or per-output-frame pixel storage were added. Two bounded endpoint textures load through the existing image executor and decode lock, with cancellation and stale-result guards.

On the approved 115-photo example, frames **12–87** give **76 moving + 24 held frames = 100 frames / 4.17 seconds** at 24 fps. The final ten-second playback check presents 239 frames (**23.89 fps**), including 48 hold presentations and two loop gaps of **51.84 / 52.76 ms**. Frame order, pause/reset cleanup and source-inventory preservation pass. Aggregate peak RSS is **401.37 MiB**, and cache peak **100.20 MiB** under the 128 MiB diagnostic cap. No RAM/VRAM guard stopped the run. This is a short functional/performance check, not a sustained-playback or retention claim.

The [record](../benchmarks/engine/trim-validation-2026-11-26.json) contains all 27 installed hashes, source hashes, logs, guarded harness and captures. The actual installed Trim capture was compared with `docs/design/trim.png`. Editable speed nodes, Deflicker, combined timelines, AMD hardware and longer-session qualification remain open. The earlier sections below document previous builds and their narrower capabilities.

## Shared Timing and native preview — 26 November 2026

Timing now plays directly through the bounded native source cache. The GUI no longer builds or discovers the legacy PNG proxies. `TimingMap` determines output-frame count, duration and source lookup, and both export planners compile that same map. Constant speed/FPS conversion and existing curve presets use deterministic output-tick rounding; no array grows with output duration. Framing/Sequences continue to use source-frame coordinates. Timing edits pause pending playback while preserving reusable source windows.

The installed development build passed **284 tests** (23 skipped, 4 intentional memory-stop cases deselected); the host passed 275/32/4. Thirty-five exact RGB16 pixel-selection cases compare the map with native and CLI exports across five existing presets, fractional rates, fast/slow speeds and very short clips. GUI tests cover output-clock playback/loop, seeking, setting changes, cache reuse, undo/redo, save/reopen and return to source browsing. Counts overlap across suites.

A short installed Wayland/Vulkan check uses 115 original 4592×2584 JPEG/MPO photos at 0.5×, giving **230 output frames / 9.583 seconds** at 24 fps. After the first pass, thirty seconds of measured playback painted 720 frames (**23.984 fps**) through three loops. Preparation took 0.709 seconds; loop gaps were 23.35–34.59 ms. GUI plus worker peak RSS was **400.05 MiB**; cache disk peak **121.29 MiB**, below the diagnostic 128 MiB/two-window cap. No GUI swap or guard stop occurred. RAM/VRAM guards, pause/resume, crop preservation, clip change and reset cleanup passed, and the complete source metadata inventory stayed unchanged. The screenshot was inspected for the source/output frame label and retained crop.

Only installed `app.py`, `engine.py` and the retained legacy `proxy.py` helper changed among the 26 hashed files. The native worker, FFmpeg, GTK and `PlaybackSession` are unchanged. Their fixed resource bounds and managed pixel path remain in use; no new full-resolution or per-output-frame cache was introduced. See the [validation record](../benchmarks/engine/timing-preview-validation-2026-11-26.json) for exact hashes, telemetry, limitations and artifact locations.

This qualifies the existing Timing migration, not M2/M5 completion or a fresh long-session soak. Timing settings are still project-wide version-3 settings; per-clip trim/hold, integrated editable speed nodes, combined timelines and the approved full Timing layout remain open. The existing preset curves remain sampled positional maps. Fast-playback cold-decode throughput and multi-hour retention were not measured here. Sanitizers were not repeated for unchanged native code; intentional memory-stop tests stayed excluded.

## Full distinct-catalog cache pass — 26 November 2026

The unchanged installed `PlaybackSession` and native worker processed **all 11,023 distinct source files in 19 sequences**, covering the supplied 40.94 GiB catalog. Distinct device/inode identities were checked before reading; this pass does not construct a repeated symlink fixture. It runs without GTK and reads at a paced maximum of 24 frames per second, so Alt-Tab cannot suspend this consumer. A two-window, 128 MiB diagnostic cache forces continuous eviction.

| Measurement | Result |
| --- | ---: |
| Total elapsed, including references/preparation/cleanup | 483.32 s |
| Paced frame reads | 460.65 s / 23.929 fps |
| Per-sequence paced rate | 23.925–23.933 fps |
| Headless parent peak RSS | 40.50 MiB |
| Parent + native worker peak RSS | 182.72 MiB |
| Parent RSS after each sequence closes | 40.06–40.48 MiB |
| Disk-cache peak / diagnostic limit | 126.56 / 128 MiB |
| Maximum individual cache-read time | 24.42 ms |
| Loop-back read + hash check | 9.36–40.17 ms |
| Post-close parent file descriptors / threads | 6–8 / 2–3 |

Every frame was read sequentially and included in its sequence's streaming RGB8 digest. First/middle/last frames of each sequence were separately prepared through the one-frame serial decode path; **all 57 pixel-hash comparisons matched** the windowed decoder. Serial references were removed before starting each session. All nineteen loop-back checks and cache cleanups passed. The parent grew only 0.42 MiB from the first to last post-close checkpoint, including bounded telemetry warm-up and accumulated per-sequence summary records. No parent swap or guard stop occurred; minimum available host RAM stayed at 10,761 MiB. These measurements support bounded residency for this catalog, not indefinite leak freedom.

The safeguards remained a 2 GiB worker budget, 2 GiB aggregate RSS stop, 3 GiB host-available-memory minimum, 128 MiB disk-cache cap, monitor-failure abort and 1200/1260-second internal/external deadlines. The supervisor retained the global VRAM guard; minimum available global VRAM was 4,948 MiB. No GPU image processing or GUI drawing occurs in this run, so the 182.72 MiB peak **excludes GUI/driver rendering allocations**. It is not an application memory reduction relative to the GUI soak. Paced timing includes hash/sleep overhead and is not maximum decoder throughput or GTK frame rate.

A metadata-only inspection after timing found all files to be 4592 × 2584, 8-bit RGB JPEG/MPO files with two declared images. This test qualifies the primary image rendition only; it does not exercise the secondary MPO images or broaden the real-source format/size matrix. Original files were mounted read-only, and the full inventory remained unchanged. All 26 installed file hashes still match the prior build; no production code, libraries or image-quality options changed.

The new [catalog harness](../benchmarks/engine/catalog_playback_benchmark.py) passed a 49-file smoke run before the full pass, alongside the existing guard/process-sampler self-check. Runtime assertions cover pixel consistency, read counts, distinct files, slot limits, guard results and cleanup. Application suites and sanitizers were not repeated for this benchmark-only work. The [validation record](../benchmarks/engine/catalog-playback-validation-2026-11-26.json) contains all sequence digests/timings, header counts, source/install hashes and artifact paths; [reproduction](../benchmarks/engine/README.md#full-distinct-catalog-cache-qualification) states the guards and measurement scope. No rebuild, push or release was made.

This expands real-photo coverage beyond the repeated 115-image fixture. Continuous-visible GUI performance, multi-hour retention, other real source formats and secondary-image semantics remain separate qualification gates. Shared Timing/native-preview migration remains the next development slice.

## Thirty-minute memory soak — 26 November 2026

The unchanged installed app completed 1,800.25 seconds of memory measurement with a two-window, 128 MiB diagnostic disk cache. GUI memory settled near 260 MiB: minute medians from minute five through thirty ranged from **259.703 to 259.797 MiB**, a spread of **0.094 MiB**, with the final median slightly below the first. This is evidence of a plateau for the measured session, not a guarantee of indefinite leak freedom.

![Thirty-minute memory and presentation measurements](../benchmarks/engine/soak-memory-2026-11-26.png)

| Whole-session observation | Result |
| --- | ---: |
| GUI peak RSS | 259.82 MiB |
| GUI + descendants peak RSS | 398.69 MiB |
| Disk-cache peak / diagnostic cap | 126.56 / 128 MiB |
| GUI swap | 0 MiB |
| GUI file descriptors during playback checkpoints | 73–74 |
| GUI thread count during playback checkpoints | 17–29, without progressive growth |
| Displayed frames / observed loops | 29,559 / 11 |
| Observed last-frame → first-frame paint intervals | 26.74–50.10 ms |
| Minimum available host RAM | 10,830 MiB |

Window switching with Alt-Tab was reported during the run; visibility was not controlled, and there were prolonged intervals without painting. The delivered frames represent **20.53 minutes of frames at 24 fps** within the 30-minute wall-clock session, not 30 minutes of uninterrupted foreground playback. The raw average is 16.42 painted fps and its throughput target is false. These observations do not establish a decoder regression: presentation was interrupted, while all eleven observed loop transitions remained within normal cadence. They also do not qualify sustained foreground frame rate. Memory stayed flat through the active/background transitions; worker RSS disappeared when work was idle.

The benchmark itself previously accumulated frame rows, timing samples and generation dictionaries. It now caps each telemetry ring at 2,048 records and each request/generation map at four entries. Scalar counters retain lifetime counts, order, maxima and resource peaks; thirty minute checkpoints retain the memory trend. Distributions and raw samples cover only retained tails and can refer to different activity periods. The rings fill within approximately two minutes. There is no forced garbage collection, allocator trimming or production cache change. The final record contains 34,021 memory samples counted, with only 2,048 retained in memory.

All safeguards remained active: a 2 GiB worker budget, a 2 GiB aggregate RSS stop, a 3 GiB minimum available-host-memory stop, the 128 MiB diagnostic disk limit, and a 512 MiB minimum global-VRAM reserve. A monitor failure or timeout also stops the probe. No guard fired; global VRAM peaked at 1,199 MiB, leaving at least 4,945 MiB available. These GPU-wide numbers include other applications and do not measure this app's individual VRAM allocation. No intentional memory-stop/OOM test was run.

The original harness failed **after measurement**, during optional screenshot capture: the hidden window supplied no drawable render node. Its raw report is preserved as `completed=false`; the long run therefore has no reset-RSS checkpoint. The final cleanup removed its cache sessions, verified after process exit. The harness now records an unavailable screenshot as skipped and continues with reset/cleanup. A separate 20-second installed-app check deliberately hid the window for capture and passed the skip, reset, source-inventory and cache-cleanup assertions. An earlier 20-second smoke check and the guard/process-sampler self-check also passed. The 30-minute run was not repeated after this capture-only correction.

All 26 installed hashes still match the loop-qualified build. Application code, native renderer, FFmpeg and GTK are unchanged; application suites and sanitizers were not rerun for this harness-only work. Sources were mounted read-only, and the 11,023-file inventory stayed unchanged. The fixture still repeats 115 distinct full-resolution JPEGs through 2,600 logical references, with OS file-cache warmth uncontrolled. The [validation record](../benchmarks/engine/playback-soak-validation-2026-11-26.json) preserves the measured/final harness hashes, original failure, corrected short check, safeguards, minute summaries and artifact paths. No rebuild, push or release was made.

Next qualification: a continuously visible session for long-duration presentation timing, then multi-hour retention and broader distinct-source/format workloads. This memory soak supports bounded residency under the observed workload, including background periods; it does not close those remaining gates.

## Balanced windows remove the loop pause — 26 November 2026

The earlier 2,600-frame fixture ended in an eight-frame window. At 24 fps that allowed only a third of a second to prepare the evicted beginning, causing a 434 ms pause. Windows now divide the sequence evenly, differing in length by at most one frame while remaining at most 24 frames. This fixture uses 23/24-frame windows and ends with 23 frames, giving the existing builder enough lead time. The initial window, seeks, reads and next-window selection use the same direct integer calculation. No window table, extra worker, RAM buffer, cache slot or disk allowance was added.

| Installed cold playback, 120 seconds | Before | Balanced windows |
| --- | ---: | ---: |
| Last-frame → first-frame paint interval | 433.90 ms | 29.00 ms |
| Average painted throughput | 23.923 fps | 24.005 fps |
| Maximum paint interval anywhere | 433.90 ms | 65.44 ms |
| GUI + descendants peak RSS | 402.18 MiB | 397.47 MiB |
| Disk cache peak / diagnostic limit | 126.56 / 128 MiB | 126.56 / 128 MiB |
| First-window preparation | 0.69 s | 0.73 s |
| GUI swap | 0 MiB | 0 MiB |

All 2,600 logical indices were observed painted in order, with one measured wrap. Each ten-second interval sustained 24.0–24.1 fps. The probe observed 2,882 painted frames from 2,883 ready frames; one ready frame was not separately observed painted. Paint p95/p99 is 51.32/60.46 ms; heartbeat p95/max is 18.67/38.63 ms. The loop is now within normal frame cadence, while ordinary presentation jitter remains. These are GTK after-paint measurements, not physical monitor timing. Small RSS differences are run variation, not evidence of a new memory reduction.

The native renderer, FFmpeg and GTK binaries match the prior qualified build exactly. Streaming all 115 distinct real photos through five balanced 23-frame windows reconstructs the exact previous serial whole-cache SHA-256, including every display pixel, while using only two disk slots. Tests cover balanced coverage at chunk boundaries, non-divisible lengths and all 2,600 indices, plus a native pixel/read test that starts in the final window, prefetches zero and loops with only two slots. Cancellation, eviction, distant seeking, source metadata, crop preservation and cleanup tests still pass. Host: **237 passed/31 skipped/4 deselected**; installed: **245/23/4**. All 26 installed hashes were verified. Native sanitizer results are retained from the unchanged worker, not rerun; intentional memory-stop and device GPU tests were excluded.

The actual Framing capture was inspected. Sources were read-only and the original metadata inventory is unchanged. Production remains bounded to 5 GiB and 128 windows, one builder and two native decoder slots. The test's 128 MiB allowance forces constant eviction. GUI checkpoints rose from 256.39 MiB at ten seconds to 259.54 MiB at 120 seconds and fell to 254.55 MiB after reset; accumulating benchmark samples contribute to this, and hours-long retention is still unqualified.

The [validation record](../benchmarks/engine/loop-playback-validation-2026-11-26.json) contains exact hashes, pixel verification, loop intervals, checkpoints and artifact paths. This is the same fixture of 2,600 symlinks to 115 distinct full-resolution photos, with fresh application caches and an unflushed operating-system file cache. Throughput on slower storage, other formats and longer sessions still needs qualification. The local `foundation` installation is updated; no push or release was made.

## Parallel full-resolution JPEG decoding — 26 November 2026

This earlier measurement exposed the loop-tail issue fixed above.

Two persistent native decoder slots now overlap full-resolution 8-bit JPEG decoding with the existing color/filter processing. Frames are consumed in source order. The pipeline holds two packet/frame slots plus one consumer frame, rather than accumulating images with sequence length. Each decoder uses one codec thread. No reduced-resolution decoding, fast-quality flags, new dependency or export change was introduced; other formats and high-bit-depth inputs retain the existing serial path.

| Measurement | Previous serial decode | Parallel decode |
| --- | ---: | ---: |
| Native first 24-frame window | 1.75 s | 0.81 s |
| Native complete 115-frame cache | 7.84 s | 3.25 s |
| Native worker peak, complete cache | 102.53 MiB | 179.82 MiB |
| Installed first-window preparation | 1.71 s | 0.69 s |
| Cold logical-sequence playback | 14.34 fps over 20 s | 23.92 fps over 120 s |
| GUI + descendants peak, long fixture | 317.98 MiB | 402.18 MiB |
| Disk cache peak / diagnostic limit | 126.56 / 128 MiB | 126.56 / 128 MiB |

The native comparison covers five windows spanning all 115 supplied 4592 × 2584 JPEGs, then the complete sequence. Every complete cache file has the same SHA-256 as the serial worker, including every display pixel. Window preparation runs at 28.61–29.89 fps, including startup and output publication. Verification streams files after timing/RSS measurement. Baseline runs first, so file-cache warmth and run order are not controlled.

The installed Wayland run uses 2,600 symlinks to those 115 photos, fresh application caches, a 9:16 crop and 1280 × 720 source display. All 2,600 logical indices were observed painted in order. Before looping, throughput is **24.006 fps**. The short eight-frame final window leaves insufficient preparation time for the evicted beginning: wrapping 2,599 → 0 causes one **433.9 ms** paint gap. The two-minute average is **23.923 fps**, with 2,872 painted frames; one of 2,873 ready frames was not separately observed painted. Other maximum paint gaps remain below 66 ms. Paint p95/p99 is 51.70/59.80 ms; heartbeat p95/max is 18.60/33.28 ms. This qualifies cold-cache throughput on this fixture, not perfectly even cadence or physical monitor delivery. The operating-system file cache was not flushed, and these are not 2,600 distinct photographs.

The fixed overlap cost is visible: native peak rises about 77 MiB, and the longer GUI run peaks at 402.18 MiB. GUI checkpoints rise from 260.41 MiB at ten seconds to 265.96 MiB at 120 seconds, then fall to 258.45 MiB after reset. Telemetry records accumulate during the benchmark; hours-long retention remains unqualified. There was no GUI swap, no memory guard fired, and minimum available host RAM stayed above 10 GiB. Production disk limits remain 5 GiB/128 windows; the small diagnostic cache demonstrates eviction without increasing RAM with sequence length. Catalog metadata, GTK/driver allocations and reclaimable filesystem page cache remain separate from bounded playback buffers.

Generated tests compare baseline/progressive, grayscale, three JPEG chroma-sampling layouts and embedded ICC profiles against serial managed still output. Corruption, missing frames, geometry/profile changes and cancellation preserve existing destinations and remove partial files. Host suite: **227 passed/31 skipped/4 deselected**; installed: **235/23/4**; native ASan/UBSan/LSan: **112/8/4**. Suites overlap; private FFmpeg itself was not sanitizer-instrumented. Intentional memory-stop and real GPU/cgroup tests were excluded. All 26 installed files were verified; only the native worker changed, with FFmpeg/GTK unchanged. Local `foundation` installation updated; no push or release.

Source metadata inventory is unchanged. Distant seeking, eviction, pause/resume, crop preservation and cleanup passed, and the actual Framing capture was inspected. The [validation record](../benchmarks/engine/decode-pipeline-validation-2026-11-26.json) stores hashes, results and artifacts. [Reproduction](../benchmarks/engine/README.md#parallel-jpeg-decode-comparison) includes the native comparison and installed GUI harness. A disposable profile confirms overlap: 5.61 seconds of summed decoder calls and 2.23 seconds of filter calls fit into 3.17 seconds elapsed, with 0.30 seconds of consumer decode wait; these are overlapping call totals, not additive stages.

Next: prepare across short loop tails without enlarging the cache, qualify longer sessions and broader source formats, then continue legacy Timing/shared time-model migration. GPU image processing/AMD, calibrated display/HDR and non-Linux execution remain unqualified by this slice.

## Windowed playback and frame scheduling — 26 November 2026

This historical stage precedes the parallel decoder above.

The current implementation prepares 24 frames around the playhead, reads one display frame ahead, and builds following windows with one background worker. Least-recently-used windows are evicted before exceeding 5 GiB; a 128-window cap also bounds cache descriptors and metadata for tiny images. A decoder lock prevents native still/thumbnail jobs and window preparation from allocating source buffers concurrently. There are no full-sequence pixel arrays or mappings.

GTK's frame clock now controls presentation. Late frames wait without a catch-up burst; prefetch leaves the displayed filename and metadata intact. Source/Output share a texture, and unchanged crop guides reuse one render node.

| Windowed implementation measurement | Result |
| --- | ---: |
| First-window preparation | 1.71 s, previously 7.99 s for the whole sequence |
| First cold pass after preparation | 7.18 s |
| Warm playback over 120 s | 24.00 painted fps |
| Scheduled interval p95 / maximum | 50.08 / 50.98 ms |
| After-paint interval p95 / p99 / maximum | 60.63 / 63.05 / 74.60 ms |
| Peak GUI + descendants, short sequence | 320.54 MiB |
| Peak GUI + descendants, long fixture | 317.33 MiB |
| Long-fixture disk peak / diagnostic limit | 126.56 / 128 MiB |
| Long-fixture cold playback | 14.34 fps, with buffering |
| GUI swap, both runs | 0 MiB |

GTK reports approximately 60 Hz, so 24 fps naturally alternates roughly 33/50 ms scheduled intervals. Worst after-paint gaps improved from 80.21 to 74.60 ms and p99 from 66.22 to 63.05 ms; p95 did **not** improve (59.86 to 60.63 ms). Scheduling and paint completion are not physical monitor delivery. Jitter is not eliminated.

Startup is about 4.7 times shorter because it no longer waits for the whole sequence. Full-resolution decoding is not faster: profiling attributed 5.07 of 7.70 seconds to JPEG decode and 2.05 seconds to filters. Disposable reduced-resolution JPEG and single-thread decoder experiments took 8.23 and 7.86 seconds and were not adopted. Image quality, the production native worker and export precision are unchanged. The first cold pass still buffers; warming the sequence takes roughly nine seconds including startup.

The long fixture contains 2,600 symlinks to the 115 supplied full-resolution photographs, representing 6.69 GiB of uncached display frames. A 128 MiB diagnostic budget forces two-window eviction. The test checks window boundaries, seeks to indices 1,200 and 2,599, revisits evicted frames, plays cold for 20 seconds, pauses/resumes and resets. Frame order, source metadata and cleanup all passed. This does not decode all 2,600 frames or qualify 2,600 distinct photos.

Longer sequences did not increase pixel-memory residency, but overlap has a small fixed cost: short-run aggregate peak increased from 308.89 to 320.54 MiB. The long run stayed below that. Catalog metadata scales with the imported catalog; GTK/driver allocations, benchmark records and reclaimable filesystem page cache are separate. These runs do not establish hours-long retention stability.

The final installed suite passes **224 tests**, with 23 skips and four intentional memory-stop cases deselected. Checks include eviction, distant seeks, active-builder cancellation, lease release, descriptor bounds, no catch-up burst and visible-frame metadata during prefetch. All 26 installed hashes were checked. Native worker, FFmpeg and GTK binaries match the prior sanitizer-qualified build; sanitizers and device-specific GPU tests were not repeated for these Python changes. The local `foundation` installation is updated; no push or release was made. A final status-only correction restores the frame label when pausing during buffering. Its installed suite passed the same 224 tests, and the long fixture was rerun with a pause-label assertion (317.98 MiB aggregate peak, 14.34 fps cold). The record retains separate hashes for the measured performance build and this final correction.

The [validation record](../benchmarks/engine/windowed-playback-validation-2026-11-26.json) stores hashes, distributions, checkpoints and artifact paths. [Reproduction](../benchmarks/engine/README.md#prepared-native-playback) separates cold and warm phases and documents the diagnostic budget. Actual Framing captures were inspected; originals were mounted read-only and their metadata inventory was unchanged.

Next: accelerate cold decoding without reducing preview quality, investigate residual display jitter and long-session retention, then migrate the legacy Timing proxy through the shared timing/export model. Increasing RAM buffering is not the next step.

## Prepared native playback — 26 November 2026

This historical whole-sequence-cache stage is superseded by windowed playback above.

Play prepares one disposable native cache, then reads reduced RGB8 display frames through the existing image thread. Native decode/ICC/geometry still use the existing 16-bit processing path. Source and Output share one GTK memory texture; Cairo draws the guides rather than rescaling both photographs each tick. A monotonic playback deadline replaces repeated relative frame delays, and starting/stopping cannot leave duplicate playback clocks. Thumbnail work yields to active playback.

The full 11,023-file catalog was imported read-only. Playback repeatedly used the 115-frame, 4592 × 2584 JPEG sequence at 1280 × 720 display resolution, with a 9:16 crop and GTK's Vulkan renderer on the existing i7-10850H/Quadro RTX 3000 machine. The final installed run used a fresh cache directory, correctly set inside the Flatpak shell.

| Final 120-second run | Measured result |
| --- | ---: |
| Preparation before Play | 7.99 s |
| Cache on disk | 303.22 MiB |
| GTK painted frames / average fps | 2,882 / 24.00 |
| Each ten-second interval | 23.9–24.1 fps |
| Frame-ready median / p95 | 2.80 / 7.72 ms |
| Paint interval median / p95 / maximum | 41.17 / 59.86 / 80.21 ms |
| GTK heartbeat median / p95 / maximum | 16.09 / 20.32 / 32.01 ms |
| Peak GUI + descendant RSS | 308.89 MiB |
| Peak GUI RSS | 268.27 MiB |
| GUI at playback 10 s → 120 s | 258.24 → 262.84 MiB |
| GUI after reset / initial baseline | 257.89 / 237.43 MiB |
| GUI swap | 0 MiB |

The first cache implementation delivered frames quickly but painted only 22.76 fps through Cairo. Sharing a GTK texture reached 24.02 fps over 60 seconds; the final memory-texture implementation confirmed 24.00 fps over 120 seconds. These are GTK `after-paint` observations, not physical monitor measurements. One of 2,883 ready frames was not separately observed painted, and the p95 interval shows remaining cadence jitter. The small RSS rise includes the benchmark's accumulating sample records; neither these measurements nor the reset residual prove leak-free operation. Reclaimable filesystem page cache is separate from process RSS.

Pause/resume reused the same cache. Sequence change and reset stopped playback, closed its descriptor and removed its session directory. Source metadata inventory was unchanged. The actual Framing capture was inspected for source/output crop alignment and unchanged layout. Cache pixels exactly match the existing managed still display conversion in the generated ICC/16-bit fixture; original photos and export precision are unchanged.

The cache is bounded to 5 GiB, with the expected size checked before writing, exact-length validation on opening, one-frame reads and a single active-cache lease. Cancelled/failed jobs clean partial output; a later preparation reclaims abandoned cache sessions after a crash. Oversized clips fail visibly. This is a disk-backed preparation stage, not live 24 fps decoding of the full-resolution originals. Metadata and GTK/driver allocations are outside the fixed playback pixel storage.

Validation: **222 installed tests passed**, 23 skipped, four intentional memory-stop cases deselected. Native **ASan/UBSan/LSan: 99 passed**, eight skipped, four deselected. The host suite passed 214 tests before the final texture constructor change; the final installed suite includes that change and a displayed-color check. Existing deprecation warnings remain. All 26 installed file hashes were checked; FFmpeg/GTK binaries are unchanged. The native worker and local `foundation` installation were rebuilt. No push or release was made.

The [validation record](../benchmarks/engine/prepared-playback-validation-2026-11-26.json) contains exact source/install hashes, distributions and checkpoints. [Reproduction](../benchmarks/engine/README.md#prepared-native-playback) uses the new bounded playback harness. Local raw results and captures are under `build-native-foundation/prepared-playback-run-{1,2,3}/`.

Next: reduce cadence jitter and preparation delay, support clips beyond the disk budget through a windowed or compressed cache, then qualify longer sessions and migrate the legacy Timing/Build Preview path with shared timing/export semantics. This run does not qualify GPU image processing, AMD, HDR/display calibration or non-Linux platforms. No intentional OOM probes were run.

## Historical 25 November investigation

## Memory investigation

Separate diagnostic runs used Python allocation tracing, glibc heap accounting and `/proc/self/smaps_rollup`, with screenshots omitted. In the original implementation, three 115-frame passes raised GUI RSS from 262.54 to 276.97 MiB. Over the same interval glibc free heap space rose from 22.14 to 32.24 MiB; live Python growth was largely the benchmark's sample lists. After reset, explicit Python collection left RSS essentially unchanged, while diagnostic `malloc_trim(0)` reduced it from 283.78 to 256.99 MiB. No forced collection or trimming was added to the application.

A controlled experiment reused one thread for image loading. Its first/third pass RSS was 257.90/268.86 MiB. Results still varied after project reopening, so this is evidence of reduced allocation churn, not proof of a plateau. The production change reuses the complete viewer/thumbnail job thread through a one-worker executor. Existing dispatch logic retains one active job and the latest pending viewer request. Failed thread startup cancels queued work before recovery; close cancels the renderer and shuts down the executor without blocking GTK. Regression checks exercise reuse, coalescing, stale completion, failed startup and recovery.

## Playback investigation

A disposable instrumented copy of the unchanged native worker measured decode, filters, encoding and other stages against the same private libraries. On six real JPEGs, default PNG encoding took roughly 100 ms per frame; level-zero encoding took roughly 8 ms. Overall worker median improved from 190.68 to 103.61 ms. The reusable benchmark confirmed the result independently at 191.77 versus 108.16 ms.

The app now requests compression level zero only for disposable still/thumbnail PNGs. Every tested variant decoded to exactly the same RGB48 bytes. Generated RGB/grayscale ICC and 16-bit preview/export regression checks also pass. Typical intermediate file size grows from about 3.7 to 5.3 MiB; it remains bounded by the 1280-pixel per-axis preview limit and is removed after loading. No persistent full-frame cache or whole-sequence image allocation was added. The native executable and private libraries are byte-for-byte unchanged.

## Installed application comparison

Both unprofiled runs import all 11,023 supplied JPEGs in 19 sequences, preview across the catalog, scrub the 115-frame sequence six times, rapidly scrub, play for approximately ten seconds, crop/save/reopen three times and reset. Original photos are mounted read-only; before/after metadata inventories match. All operations completed without preview errors, crop loss or GUI swap use.

| Measurement | Before | Updated |
| --- | ---: | ---: |
| Complete workload | 251.65 s | 164.77 s |
| GUI peak RSS | 278.05 MiB | 259.90 MiB |
| Simultaneous GUI + descendant peak RSS | 328.88 MiB | 311.94 MiB |
| GUI RSS growth, scrub passes 1 → 6 | 25.68 MiB | 12.30 MiB |
| GUI RSS after reset above baseline | 66.12 MiB | 47.63 MiB |
| Repeated-frame ready median, passes 2–6 | 244.90–247.65 ms | 132.72–133.81 ms |
| Mapped-viewer first paint median | 265.99 ms | 151.42 ms |
| Playback completions in ~10 seconds | 37 (~3.7 fps) | 59 (~5.9 fps) |
| Sequential-scrub heartbeat p95 | 18.77–22.24 ms | 24.93–26.23 ms |

Faster decoding makes drawing more frequent: the heartbeat p95 rises slightly, while median scheduling remains about 16 ms and the maximum outside screenshot capture is 52.20 ms. It measures event-loop intervals, not physical input or compositor latency. The earlier isolated project-reopen outlier did not recur. Import, Sequences and Framing appearance is unchanged; the updated Framing capture was inspected.

GUI memory at the six pass checkpoints was 245.45, 248.41, 248.73, 251.70, 254.73 and 257.75 MiB, with 35 thumbnails throughout. Reopen checkpoints were 259.83, 259.84 and 259.89 MiB. Reset emptied bound cards and thumbnails and removed temporary still folders. These observations do **not** establish leak-free long sessions: native/GTK/driver caches and allocator slack still need longer-duration qualification. The faster test also records fewer telemetry samples, so not all RSS improvement can be attributed solely to the executor.

## Validation and next work

- Installed Wayland suite: **214 passed, 23 skipped, 4 deselected**.
- Host suite: **207 passed, 30 skipped, 4 deselected**; focused application suite: **23 passed**. Suites overlap.
- Transport benchmark: two runs of 24 variants each, six distinct JPEGs, exact RGB48 agreement for each photograph.
- Sampler/guard self-check passes. All 25 installed file hashes verified; only application `app.py` and `native.py` changed among them.
- Intentional memory-stop tests excluded. Native/private-library hashes are unchanged, so GPU/sanitizer suites were not repeated for these Python changes.

The local `foundation` development installation is updated. The [validation record](../benchmarks/engine/preview-performance-validation-2026-11-25.json) stores distributions, allocator checkpoints, transport timings, hashes and artifact locations. [Benchmark reproduction](../benchmarks/engine/README.md#installed-real-photo-gui-probe) includes the optional allocation diagnosis; `stage-profile.patch` was refreshed for the current renderer. An initial diagnostic aborted in screenshot capture and was rerun without captures; its incomplete metrics are excluded.

Flatpak replaced the outer `XDG_CACHE_HOME` override in both GUI runs: temporary previews actually used the application's normal cache directory. Cleanup passed. JSON, screenshots and scratch projects are under the explicit ignored build output directories. The reproduction command now sets the cache override inside the sandbox shell for subsequent runs.

Next, profile and implement sustained native preview delivery with a bounded proxy/transport policy instead of starting and encoding a separate still for each displayed frame. Retain managed color, latest-request cancellation, source coordinates and explicit budgets. Continue monitoring remaining allocator/GTK retention during longer sessions. These short warm-cache CPU runs do not qualify 24 fps, slow storage, all-frame decoding, calibrated display output, GPU processing or long-duration stability. No push or release.

## Editable speed curves — 26 November 2026

The installed Retime workspace now integrates node speeds into the shared preview/export map. Auto/Straight/Linked/Split handles, numeric/keyboard editing, trim/hold, per-clip persistence and legacy preset compatibility are included. There are no new decode slots, pixel buffers or unbounded frame tables. The final installed suite passed 373 tests (23 skipped, four intentional memory-stop cases deselected); nine focused native sanitizer checks passed. Exact 16-bit frame selection matches native and CLI exports, including a 2,600-frame synthetic curve sent through a bounded filter file.

The final guarded original-photo run used source frames 12–87 from the 115-frame sequence, the approved example nodes, and a one-second hold: 81 moving + 24 held frames. It presented 232 frames in 10.005 seconds (23.19 fps), with correct order/hold and loop intervals of 33.04/50.31 ms. Aggregate RSS peaked at 412.86 MiB and disk at 100.20 MiB under the 128 MiB diagnostic cap. All 11,023 source entries retained their path/size/mtime inventory; the original folder was mounted read-only. No guards triggered. Normal 1440×960, compact 1180×760, expanded numeric handles with scrolling, and maximized 1920×1048 layouts were inspected against the approved design.

This is a short retimed playback check, not proof of sustained 24 fps or long-session stability. The longer retimed soak, other source-format combinations and AMD qualification remain open. Record and artifact paths: `benchmarks/engine/retime-validation-2026-11-26.json`.
