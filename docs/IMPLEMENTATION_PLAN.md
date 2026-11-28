# Plan to finish Timelapse Maker

**Export is the final workflow stage.** Starting export automatically pauses playback, releases preview resources, and then renders. Play is unavailable during preparation/rendering and becomes available after completion, cancellation or failure, without automatic playback restart. Progress, logs, cancellation and project saving remain responsive. Simultaneous playback/export and a shared allocator intended to enable it are **not development goals**. Optimize playback and export independently for speed, image quality and bounded memory. See [the export workflow](EXPORT_WORKFLOW.md).

Earlier experiments: [concurrent-workload measurements](CONCURRENT_WORKLOADS.md) and [manual-pause admission](PREVIEW_ADMISSION.md) are historical evidence; their concurrency recommendations are withdrawn. Automatic pause supersedes manual-pause queueing.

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

**Earlier host GPU implementation:** The [reusable host GPU worker](GPU_PREVIEW_WORKER.md) now feeds the existing two-window cache at **24.00 fps for two minutes**, with one worker PID, 25 loops, 573.32 MiB aggregate RSS peak and 121.29 MiB disk peak. Full-resolution correction and precision are retained; no memory guard fired. This is headless cache delivery, not GTK/Wayland presentation. That host-only measurement preceded the [Flatpak qualification](FLATPAK_GPU.md). CPU remains the default; longer retention and AMD hardware remain open.

**Earlier GPU assessment:** The [host GPU assessment](GPU_DEFLICKER_ASSESSMENT.md) now measures fused full-precision correction and Lanczos resizing at **21.44 fps** across short 24/19-frame jobs and **30.12 fps** across repeated 115-frame streams, including transfers and worker startup. The longer diagnostic keeps fixed pixel buffering and peaks at 558.46 MiB aggregate RSS with no guard events. Short jobs remain below 24 fps: next reuse one contained GPU worker/context across bounded windows, then qualify Flatpak containment/packaging and actual GUI delivery. CPU defaults, production renderer, installed app and cache policy are unchanged; AMD execution remains unqualified.

Planning baseline: 25 November 2026. This is the execution plan for the complete application. [WORKFLOW_ROADMAP.md](WORKFLOW_ROADMAP.md) retains the detailed approved interaction requirements. The [earlier 0.5 implementation plan](IMPLEMENTATION_PLAN_0_5.md) is historical.

Execution started: [BASELINE.md](BASELINE.md) freezes scope and records the source checkpoint, format/device matrix and test commands. [The design index](design/README.md) preserves approved references. The first M1 slice adds the required native Flatpak worker, pinned FFmpeg/codec sources, GNOME 51 packaging, runtime encoder preflight for the entire queue and CPU CI. The next slice implements managed SDR/ICC export, CPU address-space limits, GPU data-allocation limits and an RSS watchdog; see [COLOR_AND_MEMORY.md](COLOR_AND_MEMORY.md). M1 is **not complete**: broader profile/display qualification, GPU packaging/driver-memory qualification and actual non-Linux core execution remain. Generated wide-gamut/profile checks now cover ICC v2/v4 and catch grayscale-unpacking and profile/channel validation errors. Real-camera/LUT and display acceptance remain open. The GTK 4.24.2 patch is adopted and installed Wayland checks passed; see [PACKAGING.md](PACKAGING.md). AMD Linux testing is deferred until the user's machine is available; CPU/NVIDIA work continues.

The managed-color follow-up profiles the export stages and splits large ICC conversions across two CPU threads, preserving exact serial output. The generated 115-frame benchmark improves about 1.8× on CPU with stable RSS; see [COLOR_AND_MEMORY.md](COLOR_AND_MEMORY.md#bounded-color-threading-follow-up). This threading slice did not complete M1. The subsequent [bounded native still preview](NATIVE_RENDERER.md#bounded-native-still-preview) shares decode/ICC processing with the main viewer, coalesces requests off the GTK thread and preserves source-space crop coordinates. The thumbnail/filmstrip follow-up shares that worker, prioritizes the main viewer and caps the thumbnail pixel cache below 24 MiB. The next follow-up moves folder scanning, project open/save/relink work, selected-frame metadata and Timing-cache freshness checks off GTK, with cancellation/stale-result guards. The virtualized-card follow-up replaces both eager grids and the clip-picker buttons with GTK factory-backed views, separates inclusion from active-clip selection, and removes quadratic selection copying. A 10,000-sequence synthetic catalog validates bounded widgets and recycling. M2 semantics, native proxy migration, long-session real-catalog qualification and calibrated display qualification remain open.

The [real-photo GUI benchmark](REAL_PHOTO_GUI_BENCHMARK.md) imported all 11,023 supplied JPEGs in 19 sequences and exercised six 115-frame scrub passes, rapid scrubbing, playback and crop/save/reopen. Sampled GUI plus child-process peak was 328.88 MiB, with responsive controls and no preview errors. Playback reached only about 3.7 fps; GUI RSS rose 25.68 MiB between passes 1 and 6 with a fixed thumbnail count. Profile retained memory, investigate the preliminary reopen stall, and measure the per-frame preview stages before selecting a bounded native playback/cache improvement. This is partial M3 evidence, not a stable-memory or real-time playback guarantee.

The [memory/playback follow-up](PREVIEW_PERFORMANCE.md) now combines balanced windows of at most 24 frames, one-frame prefetch, GTK frame-clock scheduling and two fixed native JPEG decoder slots. Native first-window preparation improved from 1.75 to 0.81 seconds; latest installed preparation takes 0.73 seconds. Balancing windows removes the short-tail loop pause: the 2,600-frame symlink fixture sustains 24.005 fps over two minutes, with a 29 ms wrap interval instead of 434 ms. All 115 distinct photos, read through the new boundaries, reconstruct exactly the previous serial cache bytes. Latest GUI plus descendants peak is 397.47 MiB, with no extra buffers; disk peak stays at 126.56 MiB under a diagnostic 128 MiB limit. Production remains 5 GiB/128 windows. Installed tests: 245 passed. Native worker/FFmpeg/GTK are unchanged, retaining prior sanitizer evidence (112 passed); intentional memory-stop cases remain excluded. M3 remains partial: ordinary cadence jitter, hours-long retention, broader source/storage qualification and legacy Timing/shared time-model migration remain open. This throughput result covers 8-bit JPEG on the reference machine; preserve quality and fixed resource bounds.

A subsequent [30-minute memory soak](PREVIEW_PERFORMANCE.md#thirty-minute-memory-soak--26-november-2026) leaves production code unchanged and bounds benchmark telemetry. GUI minute medians from minutes 5–30 vary by only 0.094 MiB around 260 MiB; aggregate peak is 398.69 MiB, disk peak 126.56 MiB, with no swap or safeguard stop. The session displays 29,559 frames across eleven normal loop transitions. Alt-Tab/window visibility interrupts painting, so this is foreground/background retention evidence, not thirty minutes of continuous 24 fps qualification. A hidden-window screenshot failure occurs after measurement; the original report remains failed, its cache cleanup is verified, and a corrected short check passes capture-skipping and reset. No long-run reset RSS was measured. Continuous-visibility performance, multi-hour retention and broader source formats remain open.

The [full distinct-catalog cache pass](PREVIEW_PERFORMANCE.md#full-distinct-catalog-cache-pass--26-november-2026) now reads every one of the 11,023 source files in nineteen sequences through the installed headless playback cache. All 57 selected serial pixel comparisons, nineteen loop checks and cleanups pass. Paced reads average 23.929 fps; the 483.32-second complete run peaks at 182.72 MiB for consumer plus native worker, excluding GUI rendering. Disk stays at 126.56 MiB under the 128 MiB diagnostic cap. Parent post-close RSS spans 40.06–40.48 MiB, without fd/thread accumulation or guard stops. All sources are 8-bit 4592×2584 JPEG/MPO primary renditions; this expands distinct-file coverage, not the format matrix. Production code and all 26 installed hashes are unchanged. Shared Timing/native-preview migration remains the next development slice; continuous-visible GUI, multi-hour, other-format and secondary-image qualification stay open.

Native GPU/auto workers now require a verified cgroup-v2 memory limit supplied by a systemd user scope, including during preflight. This closes the host charged-memory containment gap; Flatpak GPU access, driver/VRAM accounting and AMD qualification remain gates.

Early [portable-core checks](PORTABILITY.md) now build the shared resampling tables independently and exercise headless project operations. GCC/Clang/UBSan pass locally; Windows/macOS CI jobs are configured but not yet executed. The full renderer remains Linux-specific.

The shared Timing foundation now routes the Timing viewer through the bounded native source cache and a common `TimingMap` for output-frame count/source lookup and both export planners. The GUI no longer builds or discovers PNG proxies. Speed/FPS edits pause and invalidate pending presentation while retaining source windows. Version-3 global timing settings, undo/reopen and source-space framing remain supported. Installed tests: 284 passed, 23 skipped, 4 intentional memory-stop cases deselected; 35 native/CLI exact pixel-selection combinations cover existing presets and fractional/fast/slow/single-frame cases. This is the existing-timing migration slice, not completion of M2 or M5: per-clip trim/hold and integrated editable speed nodes come next. See [the Timing validation](PREVIEW_PERFORMANCE.md#shared-timing-and-native-preview--26-november-2026).

The next slice implements per-sequence **Trim and Hold** with the approved side-by-side source endpoints, numeric inclusive bounds, draggable In/Out guides, source timeline zoom/scroll/Fit all and explicit hold counts. Version-4 projects retain these edits through clip switching, deselection, undo, reopen, presets and relink; versions 1–3 preserve their timing defaults. Export begins at the selected source frame and decodes only the included range. Hold follows retiming and freezes the final moving output frame. A one-frame padding edge case is covered, and the native renderer now rejects an empty export before replacing an existing file. At that baseline, editable speed nodes, Deflicker, stable clip identity and combined timelines remained open; M2/M5 are still partial. Validation is recorded in `benchmarks/engine/trim-validation-2026-11-26.json`.

The next completed slice adds per-node Auto/Straight/Linked/Split speed editing with Bézier handles, keyboard/numeric alternatives and undo. A bounded integrated speed map drives preview and both export paths. Version-5 projects and presets retain nodes and legacy presets retain their prior behavior. The UI follows the approved preview/graph composition. See `benchmarks/engine/retime-validation-2026-11-26.json` for checks and limitations. Deflicker, stable clip identity and combined timelines remain open; M2/M5 are not complete.

The uncached fast-retime follow-up now prepares only frames selected by `TimingMap`, keeping decoder/filter concurrency, pixel processing and cache ceilings unchanged. Installed reference-photo checks pass at 23.94 fps over three minutes with forced two-window eviction and 23.98 fps over two minutes with the production cache. Aggregate peak is about 406.89 MiB. 410 installed tests and 25 sanitizer checks pass; skipped/prohibited cases and exact scope are in the [qualification record](../benchmarks/engine/retime-selective-validation-2026-11-26.json). Proceed with the approved Deflicker analysis foundation; broad format/device, cadence and multi-hour qualification remain open.

The [Deflicker processing foundation](DEFLICKER.md) now measures every trimmed source frame over the full image or a reference region, writes disk-backed brightness/confidence records, and derives a bounded rolling correction in exposure stops. Native stills, sparse caches and exports can apply the same 16-bit linear-light correction before geometry/retime. The installed tests cover exact pixel agreement, gradual exposure ramps, invalid data and cleanup. The approved screen is now connected: per-sequence enable, draggable/numeric reference area, bounded source/corrected graph, strength, window and comparison controls. Schema-6 projects preserve these edits; the queue analyzes saved settings and applies correction through the native worker. Corrected cold playback, GPU/AMD execution and artistic acceptance remain qualification work.

Previous CPU qualification: further correction/resize experiments did not provide enough benefit to retain. Skipping the durability barrier only for disposable session caches improves the three-minute eviction check from 19.15 to **19.68 fps**, with a 556.02 MiB aggregate peak and stable final-minute GUI medians near 268.27 MiB. Pixel processing and resource ceilings are unchanged; exported media retains synchronization. 481 installed tests and 51 sanitizer checks pass. The 24-fps gate remains open. The subsequent host GPU assessment above narrows the next step to worker/context reuse and enforceable Flatpak GPU containment, while keeping the CPU reference/fallback. See [qualification and rejected experiments](../benchmarks/engine/deflicker-resize-validation-2026-11-26.json).

## What finished means

The proposed first complete release is **Linux/Wayland 1.0**: the approved editing workflow, reliable large-sequence processing, qualified NVIDIA and AMD processing, project persistence/relinking, and GUI/CLI/MCP access to the same operations. Windows and macOS follow as separate qualified releases, with portability checked during core development. “1.0” is a planning label, not a version bump performed by this document.

The product is a focused timelapse editor: Import → Sequences → Framing → Timing → Export. It includes the approved Crop, Pan & Zoom, Straighten/perspective/Flip, Warp, Lens Correction, Trim, node/handle Retime and Deflicker tools. It does not expand into a general video editor, audio workstation or grading suite. The user explicitly excluded a black-and-white look. Full RAW development, compositing/multitrack editing and remote/cloud rendering are outside this first-release proposal.

Required image quality includes managed conventional SDR/ICC photographs, preservation of supported high-bit-depth sources, correct range/chroma/output conversion and agreement between preview and export. HDR/float support needs its own qualified input/output matrix; high bit depth alone is not HDR support. Proposed 1.0 scope does not promise HDR or RAW: keep explicit unsupported-input errors until those paths are separately implemented and tested. Freeze that boundary in M0 rather than quietly changing it during release preparation.

## Starting point

These are source inspection and previously recorded validation results, not a fresh execution of the tests during this planning pass.

| Available in the development checkout | Still incomplete |
| --- | --- |
| GTK workspace close to reviewed Import/Sequences/Crop designs; original branding assets | Remaining screens/tools, final cosmetic alignment, accessibility and responsive states |
| Version-3 project documents, per-sequence crops, save/reopen, history and basic manual relinking | Stable clip identity, combined mode/order, all edits serialized, verified partial/offline relinking |
| C++ direct-library export; CPU and CUDA tested; HIP module compiled | Managed ICC/HDR policy, hard resource enforcement, real AMD qualification, native release packaging |
| 16-bit FFV1, 10-bit ProRes, tested delivery codecs and atomic native output replacement | Capability-aware export controls, reviewed presets/queue experience and hardware encoding qualification |
| Basic source preview, CLI-generated proxies and preset retiming | Asynchronous engine-backed preview, editable retime nodes, trim/hold and deflicker |
| Headless project/planning functions and worker protocol | User-facing CLI and MCP server, full command coverage and shared-session consistency |

The native validation record reports 127 regular passes with 8 device/display skips, 33 explicit CUDA passes and 26 sanitizer passes. The 1,150-frame repeated-photo runs peaked near 147 MiB worker RAM on CPU and 404 MiB with CUDA. These are useful baselines, not universal limits or AMD evidence. See [NATIVE_RENDERER.md](NATIVE_RENDERER.md).

Current code confirms key integration work: `app.py` now decodes viewer/thumbnail images off the GTK thread through the native worker, and scans/photo metadata/project I/O now run in background workers; card and clip-picker rendering now use bounded GTK factories; catalog metadata and history still scale with item/frame count; `proxy.py` uses a separate FFmpeg path and permits one active preview to exceed its cache target; `Project` lacks combined-mode/order and advanced clip edits. Refactor these owning paths incrementally rather than replacing the whole application.

## Working rules

- Preserve the approved UI. Each visible slice includes a design comparison and a user walkthrough before proceeding to the next major screen/tool.
- Every edit follows one route: shared validation/project operation → history/persistence → engine request → GUI, CLI and MCP adapters. No independent implementations of crop, timing or output naming in each frontend.
- Keep Python for GTK and orchestration; keep full-size frame processing and buffer ownership in C++. Evolve the worker protocol deliberately and version incompatible changes.
- Implement one complete feature at a time, including save/reopen, undo, preview, final render, automation and its failure states. A finished-looking control with no correct render path is incomplete.
- Preserve a working CPU path. Enable optimizations only after complete-job measurements and image-quality checks. Read HandBrake for engineering lessons; write our own code.
- Commit reviewable milestones on the current development branch after checks. Use temporary isolated work only where a risky experiment benefits from it; maintain one clear application baseline. Publishing a release is a separate final action.

## Milestones and completion gates

### M0 — Freeze scope, designs and baseline

**Deliver:** a concrete release checklist and reproducible starting point.

Inventory the latest approved mock-ups and interactive studies, marking older superseded screens. Create a small repository design index and retain the authoritative exports needed for review. Freeze the supported input-format/color policy, required output presets and initial hardware matrix. Separate detected metadata (for example multipage TIFF or animated WebP) from formats actually supported for rendering; do not imply that displaying metadata means all pages/frames are editable.

Record the current test/build commands, supplied-media inventory and known failures. Preserve the uncommitted development work through reviewed checkpoints without bundling unrelated changes blindly. Start continuous CPU unit/integration/build checks; keep real-device and Wayland checks explicit so skipped tests cannot masquerade as release coverage.

**Gate:** every approved feature maps to a milestone, design reference and acceptance scenario; a clean-checkout baseline can be reproduced. No existing project/media data is changed by baseline tests.

### M1 — Qualify the native foundation and build

**Depends on M0. Deliver:** an installable native engine whose precision and resource behavior are understood.

Build a pinned FFmpeg library set from traceable sources, with explicit image decoders, filters, encoders/muxers, external dependencies, patches, notices and corresponding source. Require the native worker in the release build. Resolve the current FFmpeg-8-worker versus FFmpeg-7-GNOME-SDK mismatch deliberately. Select and verify the latest stable GTK/libadwaita combination available for the release build, then pin it; do not rely on historical version claims in the roadmap. Test inside the actual Flatpak runtime with no reliance on development-host packages.

Define the supported color pipeline: source profile interpretation, working precision/transfer, display conversion and export conversion/metadata. Implement conventional ICC SDR input and test against reference results; retain explicit rejection for unsupported cases. Query actual encoder formats/ranges, profile constraints and device availability. Preserve high-bit-depth data through intermediate stages, not merely in the final codec label.

Replace geometry-only RAM guards with job-level accounting/enforcement, covering decoder/filter/encoder residency and driver overhead. Combine bounded queues, reusable buffers, cache limits and platform process limits where needed. Treat memory pressure as a recoverable job failure. Add pipeline overlap only if it beats the sequential baseline at acceptable RAM/VRAM cost.

Run CPU and NVIDIA correctness/stress tests; arrange real AMD access now and qualify HIP on a declared device/driver combination. Confirm resource release after cancellation, repeated jobs and GPU allocation failure. Add an early Windows/macOS core build check to expose platform-specific loader/process/filesystem assumptions before they spread.

**Gate:** clean native package, matching decoded reference outputs, managed SDR fixtures, enforced/documented budgets and safe failure behavior. Real AMD qualification is mandatory for an AMD-supported release; unrelated CPU/UI work may continue while hardware access is pending.

### M2 — Complete project semantics and shared application operations

**Depends on M0 and the engine contract in M1. Deliver:** one authoritative editing model.

Add stable clip identity, sequence order and separate/combined export mode. Store each clip's framing, trim/hold, retime and correction settings; preserve edits when deselecting, reordering, switching mode or going offline. Keep source media and caches outside small project documents. Migrate versions 1–3 without silently dropping settings; reject newer unsupported schemas safely.

Define source coordinates, orientation, frame numbering, inclusive trim boundaries, timestamp rounding and combined-output canvas rules. Establish the time map used by preview, motion, hold and export before building more timeline widgets. A combined file uses an explicit common output specification; validate differing source sizes/rates without stretching images unexpectedly.

Move project mutations and job planning out of `MainWindow` into display-independent operations, using existing project/history helpers. Treat a drag or multi-field edit as one undo step. Give jobs immutable project snapshots so later editing cannot mutate an active export. Add revision/conflict handling for GUI/CLI/MCP access and prevent competing writers from overwriting newer edits.

Introduce the CLI and local MCP adapters here: inspect/create/open/save projects, scan/select clips, set existing crops, validate/render/cancel and inspect jobs. Expand these adapters with each later milestone. Document structured errors, progress, cancellation, output paths and capability negotiation; an agent must be able to verify the result.

**Gate:** the same operation through GUI, CLI and MCP produces equivalent project state and rendered output without requiring a display for headless use. Old projects migrate, undo works and conflicting edits are detected.

### M3 — Responsive Import, Sequences, preview and project recovery

**Depends on M1–M2. Deliver:** the approved daily browsing/editing workspace.

Move scans, metadata probes, thumbnail generation and decoding off the GTK thread. Cancel stale preview requests, prioritize the current playhead and bound RAM/disk caches. Route preview through the same transform/color/timing definitions as export, using reduced-resolution processing and a full-resolution inspection mode. Choose frame transport based on measured copies and lifetime safety; Python must not become the owner of whole-sequence pixel arrays. Retire the parallel legacy preview/export paths only after parity is proven.

Finish first-open/scanned Import, responsive scrollable thumbnail grids, persistent preview/filmstrip, type-specific file details, viewer Fit/zoom/pan and Source/Output comparison. Viewing a clip must remain independent of including it in export.

Implement manual system-folder relinking plus complete/partial match review and offline continuation. Use source identity checks sufficient to flag ambiguity; avoid hashing all media on every open. Preserve edits until the user applies verified replacements. Complete New/Open/Save/Save As and dirty-project guards.

**Gate:** browse the entire supplied dataset without UI stalls or stale-frame flashes; save, move media, reopen offline, relink and recover exactly the same edits. Compare actual screens against the current designs at normal, compact and maximized sizes.

### M4 — Complete Framing, one tool at a time

**Depends on M2–M3 and M1 color/precision behavior. Deliver:** each approved framing tool in both preview and export.

| Review order | Required behavior | Specific check |
| --- | --- | --- |
| Crop and viewer finish | Free/locked ratios, numeric bounds, social and saved presets, removal with Undo | Zoom never changes source coordinates; preset deletion never removes an applied crop |
| Pan & Zoom | Start/End boxes selectable on the source, swap, direct manipulation and motion preview | Same mapped source frame and motion in preview/export; final framing stays fixed during end hold |
| Straighten/perspective/Flip | Horizon line, two-line/four-corner correction; flips after Clear guides with separator | Neutral identity, predictable orientation and no unintended crop changes |
| Warp | Custom H/W **cell** counts including 2 × 2; separate influence and diffusion; pinned edges/reset | Smooth displacement across cell boundaries, zero-influence identity and invalid-transform detection |
| Lens Correction | Compatible selected profile, camera/focal metadata, manual distortion switch and independent grid switch | Neutral bypass, reference calibration checks and no guessed profile when metadata is insufficient |

Evaluate existing maintained calibration/image-processing libraries before implementing equivalent algorithms. Apply lens geometry before perspective/warp/animated framing. Compose compatible spatial transforms into a single resampling pass where possible to avoid repeated quality loss. Establish how coordinates map between corrected images and editable guides; serialize that convention.

Keep the approved centered tool group, compact choice icons, thin guides with expanded hit areas, and right-aligned preview status. Each tool includes project/history, CLI/MCP operations and CPU/reference tests; qualify accelerated versions before exposing them as supported.

**Gate:** review each tool on actual photographs, including combined clips, then reopen the project and reproduce its output. No accepted tool remains a mock-up-only control.

### M5 — Complete Timing and the two timeline modes

**Depends on the time model in M2 and preview in M3; integrates with M4. Deliver:** precise non-destructive temporal editing.

Trim uses inclusive In/Out frames with direct source selection and numeric entry; the final-frame hold is a separate duration/frame count. Retime adds/removes/edits nodes and supports Auto, Straight, Linked and Split tangents with draggable Bézier handles. Keep endpoints on trim boundaries and enforce a valid forward time map. Derive duration by integrating speed, then invert that map for output-frame sampling; do not treat speed as a simple linear frame-position curve. Define exact boundary/rounding behavior and test it independently.

Trim limits the source domain. Retiming maps output time into that domain; source-anchored motion evaluates the same map. Holds are appended after retiming and hold the final processed image. Deflicker analyzes the trimmed source sequence before frame duplication/drop, with full-frame or stable-region analysis, strength/window controls and preserved intentional exposure trends. It remains per sequence across combined boundaries. These dependencies determine cache invalidation, independent of which UI panel is open.

Single mode edits one checked sequence through the selector. Combined mode supports whole-sequence selection/reordering, visible clip boundaries and per-clip edits. Start in Fit all; timeline zoom follows the playhead, horizontal scrolling reaches all clips, and switching views preserves selection/playback position. Export inherits mode/order from Sequences.

**Gate:** exact frame counts/durations across trims, ramps and holds; no unexpected dropped endpoints; deflicker reduces known flicker without flattening a deliberate brightness ramp. Preview, CPU/GPU export and automation agree within declared tolerances.

### M6 — Finish Export, Preferences and automation coverage

**Depends on M1–M5. Deliver:** the reviewed delivery experience and full semantic control.

Export shows compatible codec/container/profile/bit-depth controls, dimensions, FPS, destination, filename and planned output paths. Separate files remain the default; combined mode and order are inherited, not duplicated as competing export controls. Complete ProRes master/MP4 sharing and saved user presets, deletion with Undo, expandable advanced options/logs, overall/current-job progress and cancellation. Switching a preset retains the project destination and filenames.

**28 November delivery-preset slice:** ProRes master/MP4 sharing, saved presets, explicit update, removal/Undo and modified-state labels are connected. Only delivery fields apply; project paths, names and per-clip edits survive switching and reopening. The selector follows the later Export study with Built-in/Saved sections and a compact list icon. The subsequent [Export layout slice](EXPORT_LAYOUT.md) connects the two-column delivery composition, compatible format/codec choices, fixed profile/bit-depth information, virtualized planned outputs, stage-aware progress and expandable bounded logs. The [combined-export slice](COMBINED_EXPORT.md) now saves mode/order in Sequences and renders one continuous native output with independent per-clip edits. Multi-clip preview/timeline, additional profiles, Preferences and full automation coverage remain pending; this does not complete M6. See [export presets](EXPORT_PRESETS.md).

Preflight codec/device capabilities, geometry/format constraints, missing files, output collisions and disk requirements before expensive processing. Preserve existing files on failed/cancelled jobs. Require explicit overwrite intent in headless/agent operations and make GUI overwrite behavior clear. Publish each completed job atomically and report completed versus failed outputs accurately in a batch.

Qualify hardware encoding separately from CUDA/HIP processing: test the appropriate NVIDIA/AMD backend and driver/platform combination for each exposed codec/profile. Record speed, quality and memory tradeoffs against software encoding; unavailable combinations are explained rather than silently substituted.

Finish persistent Preferences for viewer/UI behavior, folders, resources/cache and backend selection. Preserve project-specific creative/export settings separately. Replace deprecated controls where necessary while matching the approved design; validate keyboard access, focus, tooltips, scaling and system dialogs.

Audit CLI/MCP coverage against every meaningful application action: all project/clip edits, ordering, presets, relinking, preferences, preview requests and job management. Provide preview images/frame inspection so agents can verify visual edits. Expose relevant viewer/session actions when connected to the running GUI while retaining headless operation. Use local, explicitly scoped file access, structured schemas and consistent revision/error handling; no remote service is required.

**Gate:** a human and an MCP agent can each complete import → frame → trim/retime/deflicker → save/reopen/relink → export and verify outputs. A CLI script reproduces the saved project without GUI intervention. No core editing feature is GUI-only.

### M7 — Beta, visual acceptance and Linux release

**Depends on M1–M6. Deliver:** a finished, installable Linux application.

Use the complete supplied media set plus synthetic 16-bit/color/geometry/timing fixtures, very large frames and long jobs. Exercise malformed/truncated images, permission/disk failures, cancellation at every stage, repeated jobs, cache exhaustion, low RAM/VRAM, project migration/relinking and GPU failure. Retain native sanitizers and add device-memory diagnostics where available. Confirm supported NVIDIA and AMD configurations in the installed sandbox, not just host builds.

Freeze measurable performance targets after M1/M3 baselines: supported source/output sizes, reference hardware, peak residency and warm/cold preview latency. A proposed interaction target is a responsive UI with visible feedback within 100 ms and warm 1080p preview at project playback rate on the declared reference machine; this is a target to validate, not a current guarantee. Final frames must be correct even when preview intentionally drops intermediate requests.

Review every approved screen/state individually, including empty/loading/offline/error/cancel states, compact and maximized windows, HiDPI, keyboard and assistive access. Resolve defects in a user beta on real projects. No correctness/data-loss defect or unsupported advertised capability may be waived by a passing test count.

Update user/developer documentation, CLI/MCP examples, screenshots, packaging metadata, license/source inventory and release notes. Build from a tagged reproducible source revision, verify clean install/update and produce artifacts/checksums/source materials. Publishing occurs after the concrete release candidate passes technical and visual acceptance.

**Gate:** all agreed Linux scope is implemented and tested in the distributed artifact, with an honest supported-format/hardware matrix and no dependency on this development workstation.

### M8 — Windows and macOS releases

**Early portability checks start in M1; complete after the Linux baseline stabilizes.** Adapt process control, library loading, atomic filesystem operations, configuration paths and GTK/libadwaita packaging. Validate native menus/dialogs, shortcuts, scaling and accessibility against the same design intent. Windows/macOS use native display backends; Wayland-only is a Linux GUI policy.

Qualify Windows NVIDIA/AMD processing and encoding on actual hardware. Implement/qualify Metal processing and evaluate VideoToolbox encoding on actual Apple hardware. Repeat project interchange, color/precision, full-workflow, resource and installer tests. Address platform signing/notarization and distribution requirements for the chosen release channel.

**Gate:** projects exchange across all platforms without lost edits and supported outputs meet the same quality requirements; each installer is tested on its target OS. A successful cross-compile alone does not qualify a port.

## Visual review references

Existing local studies are under `/home/carlosm/.codex/visualizations/2026/10/10/01a126d6-a77d-7562-bf89-ca85fedd2110/`. Relevant inventories include `import-review`, `file-inspector-review`, `retime-handles`, `export-review`, `preferences-review`, `project-review` and `native-design-comparison`. These folders are pointers for M0, not a claim that every older image remains authoritative. Reconcile the later tool revisions with the recorded approvals before choosing each comparison image.

## Immediate next work and scheduling

The reference-photo Retime throughput gate now passes after preparation was limited to displayed source frames: 23.94 fps with repeated eviction and 23.98 fps with the normal cache. Quality checks and resource ceilings are unchanged; see `benchmarks/engine/retime-selective-validation-2026-11-26.json`. The Deflicker CPU analysis/correction foundation is now implemented and tested. The approved Deflicker layout, cancellable analysis, bounded graph, per-sequence controls and native queue integration are now connected. Next, improve corrected cold-cache throughput without changing quality or resource ceilings, then continue the reviewed delivery/preferences workflow. See [foundation scope and qualification](DEFLICKER.md). Keep broad format/storage/device, display-cadence and multi-hour qualification open. The broader milestone sequence below remains the release dependency order.


Start with M0, followed by the reproducible native package and encoder-capability preflight from M1. In parallel where dependencies permit, specify the M2 project/time model and arrange AMD test access. Then deliver the shared operations and responsive preview before adding more editing controls. Framing and Timing can advance in small complete slices once the shared model/preview contract is stable.

Do not commit a completion date from the current feature list. Estimate effort after M0/M1 expose packaging, color-management and GPU gaps; update the schedule at each acceptance gate. Largest uncertainties are AMD hardware access, managed color, smooth calibrated geometry, editable retime integration and cross-platform GTK packaging. If any threatens the release, propose an explicit scope/date change rather than silently omitting an approved feature.

This planning change does not implement features, change application behavior, publish a release or claim new tests passed.
