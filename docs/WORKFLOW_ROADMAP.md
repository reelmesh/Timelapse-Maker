# Workflow Roadmap

Next planned work (16 December 2026): [Edit performance, effect stack and Stabilize v2](EDIT_PERFORMANCE_PLAN.md) — one native preview pipeline with a render cache and visible cache state, CPU/iGPU/NVIDIA roles, Stabilize v2 with a tracking sub-timeline, and four Inspector/import refinements. Plan only; awaiting review.

Current milestone: [UI consistency polish](UI_POLISH_2026-11-30.md) and human testing take priority. M7 dependency-source collection is paused at [batch 7](M7_GIT_HISTORY_BATCH_7.md); retain its evidence and unresolved gaps, and establish distribution requirements before resuming. The first focused GTK spacing/alignment pass is installed as `ui-polish`; six source checks and four installed GUI/CLI/MCP/save-protection checks pass. Previous builds and user settings are preserved; foundation remains default. Next: the user’s hands-on walkthrough of the polished candidate. Shared GUI/CLI/MCP operations, atomic/stale saves and [M3 limitations](M3_FORMAT_STORAGE_SESSION.md) remain preserved; human and release acceptance are still open.

Current audit follow-up: [Installed audit build](AUDIT_INSTALLED_BUILD.md) updates only `m6-qualification` with findings 1–20 fixes; **10 targeted installed smoke checks pass**, including actual GUI/CLI/MCP, atomic/stale-save protections, native percent-path playback/export and Main 10 NVENC. Foundation remains unchanged/default. Installed commit: `f801d69f06386c408ead7d0d468cd8e658c15a56214b772dfb9dbc8b96966ccc`. Existing [M3 limitations](M3_FORMAT_STORAGE_SESSION.md), scratch/durability, broader hardware/platform and human/release gates remain open.

Current M6 slice: [NVIDIA hardware encoding](M6_HARDWARE_ENCODING.md) passes **48 distinct guarded checks** on the Quadro RTX 3000/620.70.06 driver. Explicit H.264 High, HEVC Main and Main 10 NVENC profiles share GUI/CLI/MCP controls, CQ quality, preflight and bounded containment; failures/cancellation preserve existing outputs. The separate `m6-qualification` branch is updated; foundation remains unchanged/default. Small-sample speed/size/quality/memory results are recorded without a universal speed claim. Broader devices/platforms, GPU-processing-plus-encoding, human/M7 acceptance and [M3 limitations](M3_FORMAT_STORAGE_SESSION.md) remain open. Broad review stays with the user’s other model; no public release or push.

The preceding M4 slice: [Lens Correction](M4_LENS.md) adds schema-**14** portable calibrated profiles and independent manual distortion through shared GUI/CLI/MCP operations. Profiles require exact compatible camera/lens/focal/crop/aspect metadata; missing matches stay unresolved. **707 focused checks and 76 additional distinct guarded checks pass.** Installation and release artifacts are unchanged; [M3 limitations](M3_FORMAT_STORAGE_SESSION.md) remain open.

The preceding [Warp source gate](M4_WARP.md) passed **626 focused checks and 49 additional distinct guarded checks** with pinned smooth fields, retained cell-grid edits and composed CPU RGB16 rendering.

The preceding [Straighten/perspective/Flip source gate](M4_STRAIGHTEN.md) passed **537 focused and 33 distinct guarded checks**. Its schema-12 model, original-source guides and corrected-canvas composition remain part of the current schema-14 project.

The preceding [Pan & Zoom gate](M4_PAN_ZOOM.md) passed **457 focused checks and fourteen distinct guarded checks**, plus a repeated four-case GUI follow-up after the typed-entry fix. It is closed at source level; the follow-up does not add four distinct checks or imply installation.

The [M4 crop continuation](M4_CROP.md) implements ratio-locked drawing/resizing and numeric edits, four social ratios, and independent saved crop presets with removal Undo across GUI, CLI and MCP. Schema **10** preserves locks while migrating versions 1–9 and retaining clip/source identity. **324 focused checks and ten distinct guarded GUI/media/protocol checks pass**, including exact 16-bit crop pixels, separate/combined adapter parity, pending numeric Save and three-size real-photo layouts. Evidence: `benchmarks/engine/m4-crop-validation-2026-11-28.json`. Native and installed builds are unchanged; older builds cannot open schema-10 saves. This is the earlier Crop acceptance record; the current Lens slice is described above. Remaining M3 visual, format/storage, duration and native limitations stay documented in [M3 scope](M3_FORMAT_STORAGE_SESSION.md); proceeding with M4 does not close that gate.

**28 November continuation:** [shared operations and initial CLI](SHARED_OPERATIONS.md) now connect GUI scanning/edit snapshots/saves/export with headless scan/create/inspect/edit/render. History is bounded and stale saves/revisions are checked. Schema 8 persists clip UUIDs and offline/deselected registry entries; versions 1–7 migrate on load. The subsequent [local MCP adapter](MCP.md) adds scoped sessions, atomic edits, cancellable jobs and source/output PNG inspection. Durable identity is implemented; the [M2 source acceptance gate](M2_ACCEPTANCE.md) now passes on Linux/CPU. Full future-feature automation and GUI attachment remain later work. Older installed builds cannot open schema-8 saves. Standalone CLI/MCP native preflight now reports planned outputs and unchecked limits without rendering. Stored-raster orientation parity now passes on synthetic JPEG/TIFF/PNG/still WebP through native and fallback paths; M3 verified relinking/workspace recovery is next. This source slice is not installed.

**M3 recovery continuation:** [verified relinking](VERIFIED_RELINK.md) now captures source names/sizes and sampled hashes in schema 9, reviews candidates, and applies explicit complete matches through GUI/CLI/MCP while preserving edits and IDs. Partial/unverified sources stay offline; existing schema-8 IDs migrate unchanged. Older builds cannot open new saves. Inspector/viewer/workspace operations are implemented in the continuation below; broader real-media/user acceptance remains open.

The [M3 inspector/viewer continuation](M3_WORKSPACE.md) adds bounded off-thread capture/color/type-specific metadata, Fit/zoom/pan and native 1:1 source tiles, shared CLI/MCP metadata and source-region inspection, and recovery fixes for New and viewing excluded clips. **459 focused checks, nine guarded GUI/media workflows and six MCP protocol checks pass**, including original-pixel parity, three-size layouts, dirty/offline Save As/reopen and playback/export regressions. Evidence: `benchmarks/engine/inspector-validation-2026-11-28.json`. At that checkpoint, source remained uninstalled and real-photo browsing, storage/format coverage and user visual acceptance remained open; see the continuation below.

The [M3 real-photo acceptance continuation](M3_REAL_PHOTO_ACCEPTANCE.md) covers all **11,023 supplied MPO/JPEG headers and navigation indices across 19 sequences**, 57 settled/render-submitted source samples, brief real playback and copied-media recovery through GUI, CLI and real MCP. **251 focused regressions and seven distinct guarded checks pass** (five real-photo checks plus two viewer regressions). Acceptance fixed shared relink-root inference that could import rejected candidates on reopen, and GTK snapshot label mutation that hid Source controls. Originals and the installed application are unchanged. Evidence: `benchmarks/engine/m3-real-photo-validation-2026-11-28.json`. M3 remains open for other real formats/storage, longer sessions and user visual acceptance; this is not a fresh full-catalog pixel/export or installed-release qualification.

The [M3 format/storage/session continuation](M3_FORMAT_STORAGE_SESSION.md) adds **251 focused regressions and four distinct guarded acceptance checks**. Eight copied/photo-derived format variants decode with GUI/CLI/MCP pixel parity; BigTIFF metadata reads but native pixel decoding remains unsupported. Actual local permission-denied/missing-parent saves preserve prior state, and Unicode/offline/split-folder recovery matches across adapters. A **605.8-second GUI/standalone MCP session completes 75 edit/play/inspect/save/reopen cycles** with bounded settled retention. The GUI now clears stale basic inspector details after failed previews. Evidence: `benchmarks/engine/m3-matrix-validation-2026-11-28.json`. User visual acceptance, camera-native alternate formats, physical removable/network storage and longer-duration qualification remain explicit boundaries. The native candidate and installed application are unchanged; malformed dimensions still have a misleading native memory-budget diagnostic.


The [long updated-renderer qualification](LONG_EXIF_COLOR_EXPORT.md) now passes on CPU and CUDA. Each backend verifies 1,911 combined frames against both fresh separate references and every decoded pixel of the pre-fix output. Explicit sRGB transfer/BT.709 primary tags are correct throughout. Roughly 33-minute sequential campaigns peak at 1,284.3 MiB charged memory, with unchanged safeguards, no hard-limit/OOM/swap/guard stop, and verified source/install/cleanup integrity. The installed payload is unchanged. A report-only wrapper misclassified expected soft reclaim; guarded reconciliation passes and the original result is retained. Multi-hour repetition, AMD and broader source/codec/platform coverage remain open.

The [EXIF color follow-up](EXIF_COLOR.md) fixes missing primary/transfer tags for explicitly declared sRGB photos, preserving ICC precedence and leaving unidentified sources unchanged. All 1,998 P128/P135 photos declare sRGB. The shared native path now carries that declaration without changing pixels or source matrix/range. Its original qualification passes 425 distinct Python checks plus native assertions; short CPU/CUDA 4K ProRes + Deflicker exports match the previous renderer and separate-file references exactly, peaking at 975.535 MiB with unchanged safeguards. The tested renderer is installed locally; the longer repeat is recorded above.

The earlier [longer combined-export qualification](LONG_COMBINED_EXPORT.md) passes on CPU and CUDA: two 999-photo clips per job, 1,911 output frames each, all 3,822 frames identical to their respective separate-render references, and full decode/timestamps verified. Roughly 29-minute campaigns peak below 1,286 MiB with unchanged limits, no app swap/hard-limit/OOM/guard stop, and verified cleanup/source/install integrity. That campaign changed no production code or quality settings. Its missing-tag finding is addressed by the follow-up above. Many-clip/multi-hour repetition, AMD and broader codec coverage remain open.

[Combined export](COMBINED_EXPORT.md) now connects Sequences-owned mode/order to one native output, with schema-7 persistence and per-clip crop/timing/Deflicker. The common output contract is validated before rendering; separate files remain the default. At that installed baseline, combined preview/timeline and automatic canvas fitting remained pending. The later [M5 source timeline](M5_TIMELINES.md) now passes its recorded checks; automatic canvas fitting remains separate. The installed foundation build passes 538 distinct checks (153 repeated installed); short CPU/CUDA 4K ProRes + Deflicker combined exports peak at 952.871 MiB with unchanged safeguards and verified cleanup. See the linked qualification scope.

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

This roadmap records the approved behavior for Timelapse Maker’s project-based editor. The [plan to finish the application](IMPLEMENTATION_PLAN.md) is the authoritative execution order, with milestone dependencies, completion gates and the proposed Linux-first release scope.

**26 November — implemented Trim/Hold slice:** the approved endpoint-pair Trim layout now has inclusive numeric/drag bounds, generous guide targets, source timeline zoom/scroll/Fit all, and an explicit hold block/count. Version-4 per-sequence timing overrides survive deselection, undo, save/reopen, presets and relink while v1–v3 defaults remain readable. Shared native/CLI export skips excluded sources, and native preview uses balanced windows over the trimmed domain without extra decoder slots. This was the Trim/Hold baseline; the following node-curve slice supersedes its preset-only Retime view. See `benchmarks/engine/trim-validation-2026-11-26.json` for the qualification record.

**26 November — editable Retime slice:** the approved widescreen composition now pairs output preview with a logarithmic speed graph. Add/remove/move nodes, edit source frame and speed, and choose Auto/Straight/Linked/Split per node; linked/split handles support dragging and numeric entry. Speed is integrated into a bounded shared preview/export map; trim and hold compose around it. Version-5 projects and presets retain nodes, undo/reopen/relink preserve per-clip edits, and existing positional presets remain explicit legacy choices. Deflicker, combined timelines and stable clip IDs remain open. Validation: `benchmarks/engine/retime-validation-2026-11-26.json`.

**26 November — longer Retime qualification:** a ten-minute real-photo run confirms bounded memory and correct trim/curve/hold/loop behavior under a 128 MiB cache, but repeated uncached window preparation prevents sustained 24 fps. The same sequence reaches about 24 fps once cached under the existing production ceiling. This led to the preparation follow-up below, which preserves quality and existing limits. See `benchmarks/engine/retime-soak-validation-2026-11-26.json`.

**26 November — Retime-aware preparation:** playback now prepares only frames selected by `TimingMap`, keeping decoder/filter concurrency, pixel processing and cache ceilings unchanged. Installed reference-photo checks pass at 23.94 fps over three minutes with forced two-window eviction and 23.98 fps over two minutes with the production cache. Aggregate peak is about 406.89 MiB. 410 installed tests and 25 sanitizer checks pass; skipped/prohibited cases and exact scope are in the [qualification record](../benchmarks/engine/retime-selective-validation-2026-11-26.json). Proceed with the approved Deflicker analysis foundation; broad format/device, cadence and multi-hour qualification remain open.

**26 November — Deflicker foundation:** The [Deflicker processing foundation](DEFLICKER.md) now measures every trimmed source frame over the full image or a reference region, writes disk-backed brightness/confidence records, and derives a bounded rolling correction in exposure stops. Native stills, sparse caches and exports can apply the same 16-bit linear-light correction before geometry/retime. The installed tests cover exact pixel agreement, gradual exposure ramps, invalid data and cleanup. The approved screen is now connected: per-sequence enable, draggable/numeric reference area, bounded source/corrected graph, strength, window and comparison controls. Schema-6 projects preserve these edits; the queue analyzes saved settings and applies correction through the native worker. Corrected cold playback, GPU/AMD execution and artistic acceptance remain qualification work.

Previous CPU qualification: further correction/resize experiments did not provide enough benefit to retain. Skipping the durability barrier only for disposable session caches improves the three-minute eviction check from 19.15 to **19.68 fps**, with a 556.02 MiB aggregate peak and stable final-minute GUI medians near 268.27 MiB. Pixel processing and resource ceilings are unchanged; exported media retains synchronization. 481 installed tests and 51 sanitizer checks pass. The 24-fps gate remains open. The subsequent host GPU assessment above narrows the next step to worker/context reuse and enforceable Flatpak GPU containment, while keeping the CPU reference/fallback. See [qualification and rejected experiments](../benchmarks/engine/deflicker-resize-validation-2026-11-26.json).

## Current delivery context

The bounded native preview and direct-library export foundations are implemented; production-quality qualification remains incomplete. The Deflicker screen and project/export wiring now follow the approved Trim and Retime work; CPU corrected cold-playback performance remains below target; later CUDA results above are workload-specific, not universal cadence guarantees. The [25 November engine assessment](ENGINE_ASSESSMENT.md) compares Rust and C++ on real-photo exports, larger buffers, CPU/CUDA transforms and memory/cleanup diagnostics. It recommends C++ for the processing core on integration grounds; measured export speed is effectively tied. The user accepted C++ and requested direct FFmpeg-library testing. The [direct-library follow-up](DIRECT_LIBRARY_ASSESSMENT.md) uses privately bundled shared libraries; the [application-integrated renderer](NATIVE_RENDERER.md) now provides direct-library exports, optional CUDA/HIP processing and 16-bit FFV1. Retain Python/GTK and existing project compatibility. Qualify color/precision, asynchronous preview, hard resource budgets and actual AMD hardware before treating the new engine as production-ready.

1. **First native workflow (implemented in the development checkout).** Choose or drop a source folder, inspect midpoint thumbnails, select a sequence independently of its export checkbox, draw or adjust its crop, compare Source and Output, then save and reopen a `.tlmaker` project. Reopening scans the saved root and restores the active sequence, export checkboxes and independent crop rectangles. An empty selection stays empty. The model also retains crops on unchecked or unavailable sequences. Versions 1 and 2 still open with their original shared crop. That initial slice used version 3; current saves use version 8.
2. **Finish sequence and framing controls.** Add the richer file inspector, combined timeline and ordering, viewer zoom/pan, ratio locks, saved crop presets, Pan & Zoom, Straighten, Warp and Lens Correction. Fit-to-view, exact crop fields and built-in social crop sizes are part of the first workflow.
3. **Timing and delivery.** Trim, node-based Retime and Deflicker are implemented; qualify corrected playback further, the reviewed Export composition, presets, planned files and render status are now connected. Combined export now inherits saved mode/order from Sequences and preserves per-clip edits. The [combined preview/timeline](M5_TIMELINES.md) now passes source acceptance. Software profile choices, Preferences and delivery-preset automation now pass their targeted slices; runtime/hardware qualification and remaining GUI-session automation stay open. See [Export layout](EXPORT_LAYOUT.md).
4. **CLI and MCP.** Expose the same display-independent project, framing, timing and render operations incrementally. Shared operations, an initial headless CLI and a local MCP server with frame inspection are implemented in source. Crop/delivery presets and Preferences now have CLI/MCP coverage; running-GUI session/viewer and file/playback/export actions are implemented; local CPU semantic acceptance passes; runtime and installed bridge now pass the targeted M6 gate; local NVIDIA encoding now also passes; broader hardware and human qualification stay pending; see [current scope](MCP.md). Follow M2–M6 in the implementation plan.

Import, Sequences and Crop now use the reviewed native workspace composition. Import has the folder summary and responsive sample grid. Sequences uses a selectable thumbnail grid beside the viewer, filmstrip and existing file details. Crop shows Source and Output together above centered controls. Visual comparisons cover 1440 × 960 and Framing at 1180 × 760. The extended metadata fields, saved crop presets and additional framing tools are still pending.

The walkthroughs below are the design target. The delivery order above identifies the parts available in the native application.

## Performance and platform requirements

Recorded on 25 November 2026.

Use [HandBrake as an engineering reference](HANDBRAKE_REFERENCE.md) for reproducible FFmpeg builds, hardware capability checks, pipeline scheduling and precision negotiation. Prioritize the dependency build and export preflight, then benchmark any pipeline overlap with byte-budgeted buffers. The user explicitly chose learning from its design and writing our own implementation; copying HandBrake code or adding it as a runtime dependency is outside this scope.

- Support multithreaded processing with bounded queues, reusable frame buffers and explicit RAM, VRAM and disk-cache budgets. Include FFmpeg output/mux queues: the assessment found that input queue and filter thread limits alone did not bound the intermediate raw-frame buffering. Coordinate decoder, processing and encoder concurrency. Apply backpressure when a downstream stage is full.
- Keep filesystem scanning, decoding and expensive processing off the GTK main thread. Prioritize current preview requests and cancel obsolete work during seeking. Validate sustained operation and resource release after cancellation.
- Support NVIDIA CUDA and AMD HIP/ROCm processing through a shared engine interface. Define supported GPU, driver and operating-system combinations using vendor support matrices and real-device tests. Keep a CPU fallback. GPU encoding capabilities require separate validation from image-processing capabilities.
- Plan a Metal processing backend for macOS. Keep project operations, frame scheduling, image semantics and quality tests portable across Linux, Windows and macOS.
- Use shared definitions for color handling, precision, interpolation, transform order and output conversion. Compare CPU and GPU results with documented tolerances and check preview/export agreement.
- Use C++ for the native processing core. Evaluate established native processing libraries before implementing custom kernels. Direct FFmpeg-library integration is implemented for native preview and export, subject to continuing correctness and resource qualification. Preserve working FFmpeg operations and existing project behavior while replacing executable orchestration incrementally.
- Keep the approved GTK/libadwaita interface and expose shared project and engine operations to GUI, CLI and MCP. Pass commands and resource handles across the language boundary where practical, while retaining ownership of large frame buffers in the native processing layer.
- Target the latest stable GTK and libadwaita, with reproducible dependency versions and an explicit update policy. On 25 November 2026 the installed development Flatpak was validated with app-private GTK 4.24.2 and GNOME 51 libadwaita 1.10.0. The runtime itself still supplies GTK 4.24.1; remove the private module and requalify when it catches up. See [PACKAGING.md](PACKAGING.md) for pins, loaded-library checks and the update policy.
- Preserve GNOME integration through supported widgets and APIs, accessibility, keyboard navigation, file dialogs/portals, desktop metadata and appropriate system preferences. Recheck the approved visual layouts after toolkit updates.
- Support **Wayland only for the Linux GUI**. The source launcher restricts GDK to Wayland before GTK initialization, and the Flatpak manifest removes X11 fallback and shared IPC. Keep headless engine, CLI and MCP operations independent of display servers. This does not impose Wayland on the planned Windows/macOS ports.
- Bundle tested FFmpeg shared libraries with the app where appropriate; prefer private shared libraries over static embedding for replaceability and updates. Declare external codec libraries as installer dependencies, or compatible runtime/extension dependencies in Flatpak. Built-in codecs remain part of `libavcodec`; separate installation of an external codec does not enable a wrapper omitted at FFmpeg build time. Keep the app open source and select a compatible FFmpeg/codec build explicitly.
- Deliver Linux first, with Windows and macOS ports planned. Exercise portable core builds early and assess GTK/libadwaita packaging, menus, file access, shortcuts and display scaling on each platform. Release qualification requires real AMD and NVIDIA hardware, followed by Apple hardware for the macOS port.

The [initial assessment](ENGINE_ASSESSMENT.md) now records measured results and compatibility gaps. CUDA execution and bounded benchmark-buffer residency have been exercised on the local NVIDIA card; HIP compilation alone does not qualify AMD support. The application worker now passes targeted 16-bit precision, cancellation and streaming checks, with real CUDA execution. Full-dataset operation, managed color/HDR, hard aggregate memory budgets, native Flatpak dependencies, real AMD qualification and production preview latency remain open. CPU remains the default; short runs favored CPU, longer runs were close and CUDA used more host RAM.

Reference documentation includes the [GTK release archive](https://download.gnome.org/sources/gtk/4.24/), [libadwaita release archive](https://download.gnome.org/sources/libadwaita/1.10/), [AMD HIP support information](https://rocmdocs.amd.com/projects/HIP/en/latest/faq.html), and [Apple Metal compute documentation](https://developer.apple.com/documentation/metal/selecting-device-objects-for-compute-processing).

## Projects and application preferences

- Start in an empty Import workspace. Use the lime camera mark at the left with space before the app and project names. Center the four workflow tabs. Place compact Project, Save and Preferences icons just left of the labeled Export action. Offer visible labels in Preferences.
- The Project menu offers New, Open, Save and Save As. Show the active filename and unsaved changes. Guard edits before replacing or closing a dirty project. Project documents contain source references and editing decisions. Media and preview caches stay on disk.
- On reopening moved media, keep offline sequences, checkboxes, ordering and edits. Offer **Choose folder…** using the system folder picker, alongside the option to continue offline. In the full relink workflow, compare expected filenames and sizes, show complete and partial matches, let the user explicitly apply verified matches, and save updated references on request. The [verified relink slice](VERIFIED_RELINK.md) now adds schema-9 source records, complete/partial/ambiguous review and explicit application in GUI/CLI/MCP. Already-offline legacy projects without records remain unverified; large-catalog and real-media/user acceptance remain pending.
- Preferences cover remembered folders, frame information overlay, resource meters and icon/label style. Keep these choices across projects. Encoding, dimensions and creative edits belong to the project. Keep original resolution and neutral transforms as defaults.

## UI Structure

Resolve is one reference for viewer controls, scrubbing, and direct manipulation. Center the labeled Import, Sequences, Framing, and Timing tabs on the window and underline the active tab. Keep Export labeled at the far right beside the project and app controls. Preserve the selected sequence and playhead when changing workspaces.

| Task | What the editor does |
| --- | --- |
| Import | On first open, drop an image folder, choose one from disk, or open a saved project. After the scan, show one midpoint frame per detected sequence with its filename and sequence ID. Fit as many readable thumbnail columns as the window allows. Scroll extra rows inside the grid and keep the Review sequences button visible. |
| Sequences | Browse every detected sequence in a vertically scrollable thumbnail grid. Keep the preview and filmstrip fixed beside it. Scrubbing updates the source photograph and its File details panel. Show detected type, file size, dimensions, and available color and capture metadata. Include format-specific details such as embedded image count for MPO, transparency for PNG, page count and bit depth for TIFF, or animation frames for WebP when applicable. Omit absent optional fields. Viewing a sequence or changing frames preserves the export checkboxes. |
| Frame | Draw, move, or resize a crop directly on the image. Choose a ratio or saved preset and fine-tune the coordinates numerically. Compare Source and Output at the corresponding frame to check composition before exporting. Zoom and Fit change only the view. |
| Timing | Scrub or play the same sequence while adjusting speed and curve. Show the resulting duration beside the timing controls. |
| Export | Inherit the selected sequences, export mode, and clip order from the editing workflow. Choose a container, compatible codec, codec-specific quality or profile, output resolution, frame rate, destination folder, and filename. Offer ProRes master and MP4 sharing presets plus named user presets for video settings. Removing a saved preset offers Undo and preserves the current export settings. Keep the destination and filenames project-specific when switching presets. Preview the resulting file paths. Keep advanced encoder controls and the render log expandable. Show overall progress, current file and frame, and cancellation during rendering. |

### Timeline modes and sequence tools

- **Single sequence** is the default. Sequences shows one output per checked sequence. In Framing a dropdown selects one checked sequence for editing. **Multiple sequences** makes one combined movie. Each clip represents a whole sequence and can be selected, dragged, or moved earlier or later. Crop, geometry, motion, timing, and corrections belong to the clip and follow it through a reorder. Preserve the selection and edits when switching modes.
- **Crop presets** share one dropdown. Keep built-in ratios above a divider and personal presets under **Saved**. Removing a saved preset offers Undo. Previously applied framing remains in the project.
- **Pan & Zoom** interpolates between Start and End boxes of the same aspect ratio across the trimmed moving portion of a sequence. Select Start and End directly on the source as well as through the controls. Use generous invisible hit targets on thin guides. Include swap and a motion preview. Hold the final framing during an end hold.
- **Straighten and perspective** support one horizon guide or two opposing lines with four draggable endpoints. Place horizontal and vertical flip actions after Clear guides, separated by a divider.
- **Warp** uses a straight mesh with custom horizontal and vertical cell counts (including 2 × 2). Keep mesh influence and spatial diffusion independent so a mild adjustment can extend smoothly beyond a single cell. Support pinned edges and a reset.
- **Lens correction** is implemented in [schema 14, source acceptance passed](M4_LENS.md), with an explicitly selected compatible profile and manual barrel/pincushion distortion adjustment with a grid and before/after preview. Show the camera and focal length when available. Leave automatic profile matching unresolved when the lens metadata or profile is missing. Correct lens geometry before perspective, warp and animated framing. Default corrections to neutral. The current bounded scope uses exact rectilinear Lensfun calibration matches, without focal interpolation or guessed metadata. Saved snapshots carry the calibration independently of the local catalog. Lens editing compares raw Source with a full-canvas Lens-only Output; Straighten guides then use the Lens-corrected source at the unchanged numeric extent, while Crop/Pan & Zoom retain their saved coordinates.
- Center the Framing heading and tool group on the window. Mark choice fields with a compact list icon. Use numeric entries for precise values. Put independent switches on manual distortion and the alignment grid. Bypassing manual distortion retains its setting. Align the preview status to the right edge of the output image.
- Open each timeline in **Fit all**, including every selected clip and its end hold. Zoom into the timeline around the playhead, scroll horizontally through the full range, and return to Fit all in one action. When switching zoom levels, preserve clip order, selection, and playback position.
- **Timing and exposure** add non-destructive inclusive In/Out frames, a final-frame hold, and optional per-sequence deflicker. Preview brightness changes across the sequence, using the full frame or a stable reference region, adjustable strength and sampling window, and before/after comparison. Derive output duration from the trimmed and retimed clip plus its hold.
- Timing groups Trim, Retime, and Deflicker into focused views. In Retime, plot the speed multiplier against source frame within the trim. Let users add, move, numerically edit, or remove interior nodes, with endpoint positions pinned to the trim boundaries. Each node has its own Auto, Straight, Linked or Split tangent behavior. Edit Bézier handles directly, including independent incoming and outgoing handles on a split node. Derive the output-to-source time map from that curve and use it for both playback and export. Apply end hold after retiming and show moving and held frame counts separately.

**First design walkthrough.** Open the real-photo test folder, select the 115-frame sequence starting at 1290001, apply a 9:16 crop, and reposition it around a subject. Scrub to a later frame, compare Source and Output at fit-to-view. The subject should keep its chosen framing. Visit Timing and return to Frame to check that the editor remembers where you were. Export a short clip and compare its framing with Output.

Avoid hiding primary operations in modal dialogs. Use dialogs only for file choosing, preferences, and path repair.

## Feature inventory from the earlier implementation phases

The entries below preserve feature status and existing links. Use milestones M0–M8 in [the completion plan](IMPLEMENTATION_PLAN.md) for execution order; CLI and MCP develop alongside features rather than waiting for the final phase.

### Phase 1: Project Backbone

Status: minimal slice implemented.

- Add `.tlmaker` JSON project model.
- Save/load input folder, output folder, render settings, selected sequence references, and retime placeholders.
- Add undo/redo history for project state.
- Make custom width/height blankable so original resolution is the real default.
- Detect missing referenced paths after load.

### Phase 2: Project-Aware UI

Status: the native workflow restores the editor on reopen. Matching moved folders by file identity remains planned.

- Add unsaved-change indication.
- Add path repair flow for missing folders.
- Restore selected sequences after scanning.
- Split project state from temporary render state.
- Add small self-checks for project open/save behavior.

### Phase 3: Preview Canvas

Status: source-frame playback, fit-to-view and crop Source/Output comparison are implemented. Timing also supports generated proxies.

- Add a source/output switch that compares the source with the current settings before export. When timing changes, compare each output frame to the source frame it represents.
- Add zoom and fit controls that preserve framing during playback and scrubbing.
- Keep generated preview assets outside the project file.

### Phase 4: Crop And Visual Operations

Status: drawing, moving, edge/corner resizing, exact pixel fields, Source/Output and four built-in social sizes are implemented. Personal presets, locked-ratio resizing and viewer zoom/pan are pending.

- Add a dedicated Crop area. Draw a crop box on the preview, drag it to reframe, and resize it using edge and corner handles. Keep numeric fields for precise adjustments.
- Support freeform and locked aspect ratios. Offer social-ready starting presets such as 9:16 vertical, 1:1 square, 4:5 portrait, and 16:9 landscape. Let users reposition the box after applying a preset and save their own presets.
- Keep the crop rectangle in source-image coordinates so zoom and fit never change the saved crop. Apply the same crop to the preview and final render. Crop stays off by default, and export resolution remains a separate choice.

### Phase 5: Retime Graph

Status: editable speed nodes and Auto/Straight/Linked/Split handles are implemented in the local foundation build, with integrated bounded preview/native/CLI timing. Legacy positional presets remain available. User acceptance and the broader format/platform matrix remain open.

- Add retime toggle and graph widget.
- Store speed and the selected curve preset in project state.
- Provide constant, ease-in, ease-out, ease-in/out, and bullet-time maps.
- Apply the selected time map in FFmpeg before output-FPS conversion.

### Phase 6: Resource Metering

Status: minimal slice implemented.

- Promote current CPU/memory/GPU label into persistent meters.
- Track current and peak values during renders.
- Include unavailable states without noisy errors.
- Add Flatpak-friendly fallbacks where direct tools are unavailable.

### Phase 7: Preferences

Status: minimal slice implemented.

- Add preferences window.
- Store UI preferences in GSettings.
- Keep project defaults and app defaults separate.
- Expand only the preferences that stay useful after real-world testing.

### Phase 8: CLI And MCP Automation

Planned across the workspace phases. For each operation, let the GUI, CLI, and MCP call the same display-independent code. For example, dragging a crop handle, entering coordinates numerically, or setting a crop from a script should produce the same saved rectangle and output. Zoom, Fit, and panel layout are viewer controls.

#### CLI

- Scan folders and list sequences, inspect `.tlmaker` projects, and render a saved project or an image sequence directly. Allow overrides for output folder, preset, codec, FPS, crop, and retime.
- Support terminal use and scripting with readable progress, optional JSON results, meaningful exit codes, and Ctrl+C cancellation. Report output paths and require explicit permission to overwrite existing files.
- Keep the existing desktop launch behavior. Make CLI commands usable without a display.

#### MCP

- Let agents create, open, inspect, edit, and save projects, scan and select sequences, and manage render and crop presets.
- Let agents set output paths, codecs, quality, scaling, crop, and retime, then build previews and start or cancel batch renders.
- Expose job status, progress, logs, errors, and output paths so an agent can verify results and handle failures.
- Use the same project, validation, preview, and render logic as the desktop app. Start with local operation and scope file access to approved folders. Require explicit authorization for overwriting outputs.

## Acceptance Criteria

- A user can save a project, close the app, reopen it, and recover paths/settings/selected sequences.
- New projects and older project files without an export mode start with separate files. Saving and reopening a project restores its chosen export mode and sequence order. Preferences such as viewer overlays and resource meters apply across projects.
- For three selected sequences the default export lists and writes three distinct files. Combining those same sequences lists and writes one file, in the displayed order. Changing modes preserves the selection. The GUI, CLI, and MCP use the same output plan.
- A project file remains small JSON and contains no image/video bytes.
- Loading a project with stale paths clearly asks for repair.
- Undo/redo changes project settings before rendering.
- Blank resolution fields render at input resolution.
- Preview, crop, retime, meters, and preferences have clear toggles or default-off states where appropriate.
- A user can draw and resize a custom crop, apply a social preset, and reopen the project with the same framing. The preview and export use the same crop.
- A script can scan a folder and render a saved project without a display, read the resulting output paths as JSON, and distinguish success, failure, and cancellation by exit status.
- An MCP client can scan a sequence, apply crop and render settings, save the project, run a render, and retrieve its output path without GUI interaction. It can also cancel a running job and observe the result.
