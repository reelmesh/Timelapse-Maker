# Timelapse Maker — development handoff

Prepared 28 November 2026 for a new development chat. This document describes the current source and qualified local application, preserves the user's decisions, and gives the next team a concrete starting point. **Agent implementation work is required:** read the root [AGENTS.md](../AGENTS.md), not just the historical conversation.

## 1. Start with the correct revision and environment

| Item | Current handoff baseline |
| --- | --- |
| Working directory | `/home/carlosm/.codex/worktrees/9ea7/Py-Timelapse-Maker` |
| Branch | `codex/release-0.5.1` |
| Complete development checkpoint | `100bdb1ce110b2b2ffedd44bf26a6e716eddd049` — `Checkpoint native engine and approved workflow development` |
| Older source base | `8381d6b89a783b3d9f68f5d2aa4f8471e89fc58d`; this predates most modern development |
| Remote | `git@github.com:reelmesh/Py-Timelapse-Maker.git` |
| Main working tree | `/home/carlosm/Documents/Dev/Py-Timelapse-Maker`, last inspected on `main` at `61c5e92`; it is not the current development checkout |
| Installed development app | Flatpak `io.github.reelmesh.PyTimelapseMaker//foundation` |
| Installed Flatpak commit | `95857d612ff7f82aa1dcfcaea7c90034a68b81e1037dc47b453a09e8b7750c62` |
| Advertised version string | Still `0.5.1`; this does not mean the development workspace is the old 0.5.1 release |
| Desktop/hardware used for qualification | Nobara Linux, Wayland, NVIDIA Quadro RTX 3000; driver recorded as `620.70.06` |

The development checkpoint commits **257 changed/new files**, including native source, the modern GUI, tests, design references, packaging, benchmark tools and validation records. Before it, 25 tracked files were modified and 232 files were untracked. The user's request to commit the work has now resolved that source-preservation risk. The following documentation commit adds this handoff, explicit agent instructions and entry-point links; find it with `git log -1 -- docs/DEVELOPMENT_HANDOFF.md`.

Use the current worktree for the easiest continuation. A new checkout must include the checkpoint **and the subsequent handoff commit**; checking out the old HEAD or `main` will not reproduce the application. Local commits are not a published release. Recheck Git status and revision before editing because later chats may advance them.

The Git commit and Flatpak commit are different identifiers for different artifacts. `build-native-foundation/app` is mutable staging, not proof of what is installed. The tracked `TimelapseMaker-0.5.1.flatpak` is an older, unchanged bundle. Do not install it expecting the new UI or native engine.

Useful initial read-only commands:

```sh
cd /home/carlosm/.codex/worktrees/9ea7/Py-Timelapse-Maker
git status --short
git log -3 --oneline
git show --stat 100bdb1
flatpak info --user --show-commit io.github.reelmesh.PyTimelapseMaker//foundation
```

To open the qualified development application in an appropriate Wayland session:

```sh
flatpak run --user io.github.reelmesh.PyTimelapseMaker//foundation
```

Do not open a second instance during a resource qualification unless the scenario explicitly calls for it.

## 2. Product intent and decisions that must survive the handoff

The user is a visual artist and uses DaVinci Resolve. They want a modern, visually coherent **timelapse application**, inspired by useful editing conventions, not a direct Resolve layout copy or a general editing/grading suite. Showing a design or actual screenshot is often more useful to them than describing a layout. They have repeatedly required implementation to match approved mock-ups before adding more unrelated features.

The agreed workflow is **Import → Sequences → Framing → Timing → Export**. Project opening/saving and Preferences use compact icons near Export. Keep workflow tabs centered, the small lime camera/clock identity vertically centered with the agreed spacing, and the preview/framing area central. The user rejected the old bars logo and prominent downward-arrow styling on inputs/selectors. Approved compact list-icon selectors and ordinary numeric controls are the current direction.

Important behavioral decisions:

- Viewing a sequence and including it in export are independent actions. Per-clip edits survive selection changes.
- **Separate output files are the default.** Combined mode and sequence order belong to Sequences. Export inherits them; do not add a competing mode switch there.
- Combined export already works. A combined interactive preview/timeline is a separate unfinished feature.
- **Export is the final processing step.** Pause playback, release preview resources, disable Play throughout preparation/rendering, and do not autoplay after completion/cancellation/failure. Concurrent playback/export is explicitly not a product goal.
- Edits compose non-destructively. Trim defines the source interval; Retime maps that interval; Deflicker and framing must preserve other edits; final holds retain the final moving image/framing.
- Crop presets should include useful/social ratios and saved user presets, visibly separated, with removal and Undo. Export presets already have their own completed delivery-only workflow.
- Framing guides remain visually thin with more generous invisible hit areas. Viewer zoom must never change source-coordinate edits.
- Keep the Framing title/tool group centered and the manual-preview label aligned to the output image's right edge. Timelines default to Fit all, with zoom and scrolling available for detail.
- Warp needs custom horizontal/vertical **cell** counts, including 2×2, plus separate Influence and Diffusion controls, pinned edges and Reset. The desired effect is smooth correction, not sharp creases following the visible mesh.
- Straighten includes horizon guides and two-line/four-corner perspective correction. Flip belongs after Clear Guides with a separator, not a separate bulky section.
- Lens Correction needs compatible profile selection, camera/focal information where available, an explicit manual-distortion enable switch and an independent grid toggle. Do not guess a profile from insufficient metadata.
- Retime uses editable nodes with per-node handle behavior, not only a global smooth/linear curve toggle. Its core/editor are implemented.
- Missing media must allow a native system folder chooser and offline continuation without discarding edits. Verified candidate matching and ambiguity review are not yet complete.
- The full application must eventually expose the same meaningful operations through GUI, a user-facing CLI and local MCP, including visual inspection/results for agents. Internal worker arguments do not satisfy this requirement.
- Linux GUI is Wayland-only. Windows/macOS ports are later goals and use their native display systems. Both NVIDIA CUDA and AMD HIP are desired; AMD execution remains unqualified until real hardware is available.
- Preserve full-resolution processing, high-bit-depth intermediates and bounded resource usage. The user experienced a memory-pressure application termination and explicitly rejected weak safeguards or quality shortcuts.
- Learn from HandBrake's architecture where useful; no HandBrake code import was requested. See [the reference notes](HANDBRAKE_REFERENCE.md).

RAW development, HDR/float processing, audio, multitrack compositing, a black-and-white effect and remote rendering are outside the first complete release boundary recorded in the plan. Do not quietly expand that scope.

## 3. Authoritative designs and how to review a UI slice

Read [the design index](design/README.md), [design manifest](design/manifest.json), and the relevant interaction requirements in [WORKFLOW_ROADMAP.md](WORKFLOW_ROADMAP.md). The 17 canonical PNGs are **approved designs**, not proof that their features are implemented.

| Workflow | Approved references |
| --- | --- |
| Import | [Empty](design/import-empty.png), [scanned](design/import-scanned.png), [maximized](design/import-maximized.png) |
| Sequences and details | [Manager](design/sequences.png), [frame inspector](design/frame-inspector.png) |
| Framing | [Crop](design/crop.png), [Pan & Zoom](design/pan-zoom.png), [Straighten](design/straighten.png), [Warp](design/warp.png), [Lens](design/lens.png) |
| Timing | [Trim](design/trim.png), [Retime](design/retime.png), [Deflicker](design/deflicker.png) |
| Export and settings | [Export](design/export.png), [Preferences](design/preferences.png) |
| Projects and recovery | [Project menu](design/project.png), [Relink](design/relink.png) |

Actual implementation captures are named `implemented-*` under `docs/design/`, with additional Trim/Retime captures in their ignored qualification directories. Keep those distinct from the designs. A screenshot comparison can demonstrate an implemented layout; it does not by itself establish the user's final acceptance.

Original interactive studies remain under:

```text
/home/carlosm/.codex/visualizations/2026/10/10/01a126d6-a77d-7562-bf89-ca85fedd2110/
```

Useful paths beneath that root include `framing-review/Crop.html`, `framing-review/Pan and Zoom.html`, `framing-review/Straighten.html`, `framing-review/perspective.html`, `framing-review/warp.html`, `retime-handles/Retime widescreen.html`, `export-review/export.html`, `preferences-review/preferences.html`, `project-review/project.html` and `project-review/relink.html`. Their JavaScript demonstrates interactions; it is not the production image-processing algorithm. The manifest identifies original assets and hashes. Later user decisions override older static details, especially Warp grids, Retime handles and Export/top-bar layout.

For each visible slice, compare the actual app at normal, compact and maximized sizes. Include empty/loading/error/offline states where relevant, keyboard/focus behavior and the complete edit → save → reopen path. Do not rebuild an arbitrary layout from a verbal summary when an approved design exists.

## 4. Implemented versus unfinished

| Area | Current source implements | Remaining work / limitations |
| --- | --- | --- |
| Import | First-open state, folder chooser/drop, asynchronous cancellable scanning, folder summaries, scrollable virtualized cards and responsive columns | Broader real-format/storage acceptance and all remaining visual states |
| Sequences | Independent active/included clip state, virtualized cards and clip picker, filmstrip, separate/combined mode, ordered selection controls | Stable clip identity; combined editing timeline/preview; richer inspector data |
| File inspector | File type, size and dimensions shown in the current UI; background metadata work | Approved capture/color/profile/bit-depth and format-specific details; displaying multipage/animation metadata must not imply editing support |
| Framing | **Crop only:** source/output views, numeric bounds, direct box/edge/corner dragging, four built-in ratios (1:1, 9:16, 4:5, 16:9) | Saved crop preset CRUD/Undo, locked-ratio resizing, true viewer zoom/pan, Pan & Zoom, Straighten/perspective/Flip, Warp and Lens Correction |
| Trim | Inclusive endpoints, endpoint previews, direct timeline guides, numeric fields, end hold, timeline zoom/scroll/Fit | Broader final acceptance; combined timeline integration |
| Retime | Shared time map, speed nodes, Auto/Straight/Linked/Split Bézier handles, numeric editing, persistence, native preview/export parity | Combined timeline and broader visual/artistic acceptance; do not replace it with prototype-only curves |
| Deflicker | Per-clip enable, reference-area selection, bounded graph, strength/window, bypass/comparison, disk-backed analysis/correction, saved projects and export integration | Broader real-world artistic, source/profile and hardware qualification |
| Playback | Native stills/thumbnails, bounded windowed disk cache, prefetch, loop handling, sparse Retime preparation, retained CUDA worker and resource release | Uninterrupted presentation under all desktop activity is not established; combined preview/timeline and calibrated display agreement remain open |
| Export | Approved two-column composition, format-compatible codec choices, actual profile/bit-depth labels, CRF where applicable, resolution/destination/names, progress/log/cancel, presets, separate/combined output | Additional profiles and separately qualified hardware encoding; full CLI/MCP coverage |
| Export presets | ProRes master/MP4 sharing, saved presets, explicit Update, removal/Undo, modified-state indication | Preserve delivery-only semantics; switching presets must not overwrite destination, naming or creative edits |
| Preferences | Small General dialog with three persisted toggles: restore folders, hardware meters, canvas overlay | Full approved screen and meaningful viewer/default/resource/cache/backend settings wired to real jobs |
| Projects | New/Open/Save/Save As, dirty-change protection, undo/redo, asynchronous save/load work, schema migrations, per-clip state | Stable identity/revisions for automation, bounded history policy, verified relink candidate matching |
| Relink | Missing-path prompt, native folder chooser, offline continuation, exact-directory reference replacement and rescan | Complete/partial identity review, ambiguity handling and verified batch matching |
| CLI/MCP | Reusable non-GTK model/planning/runner primitives and internal native command protocol | **No user-facing semantic CLI or MCP adapter/server is implemented** |
| Native engine | Direct FFmpeg-library rendering/preflight, managed SDR, high-bit-depth paths, CPU/CUDA processing, combined outputs and resource enforcement | AMD hardware, broader formats/profiles/devices, portable distribution and non-Linux runtime qualification |

The current project schema is **7**. Older paragraphs mentioning schema 6, generated-proxy Timing, pending Deflicker, a vertical Export screen or “next improve cold Deflicker” are chronological evidence, not the current state. `IMPLEMENTATION_PLAN_0_5.md` is explicitly historical. `IMPLEMENTATION_PLAN.md` remains the milestone dependency plan, but its dated “Immediate next work” paragraphs require reconciliation with this table and newer validation records.

## 5. Source architecture and integration boundaries

| File/module | Responsibility and guidance |
| --- | --- |
| [engine.py](../timelapse_maker/engine.py) | Frozen sequence/render settings, validators, scanning, codec/output planning and `TimingMap`. Reuse these semantics in all adapters. |
| [project.py](../timelapse_maker/project.py) | Immutable project/crop/timing/reference state, schema-7 JSON, migrations, history, atomic save and relinking. One agent owns schema changes at a time. |
| [app.py](../timelapse_maker/app.py) | GTK shell and much remaining application orchestration, asynchronous jobs, mutations, playback/export lifecycle. About 2,700 lines; major integration hotspot. |
| [framing.py](../timelapse_maker/framing.py) | Current crop geometry, hit testing and fitted image coordinates; drawing remains in `app.py`. Advanced transform tools do not exist here yet. |
| [timing_ui.py](../timelapse_maker/timing_ui.py), [retime.py](../timelapse_maker/retime.py), [retime_ui.py](../timelapse_maker/retime_ui.py) | Trim editor, shared speed-curve model/integration, Retime graph/editor. |
| [deflicker.py](../timelapse_maker/deflicker.py), [deflicker_ui.py](../timelapse_maker/deflicker_ui.py) | Analysis sessions, source signatures, disk samples/gains, ROI/graph/control UI. |
| [native.py](../timelapse_maker/native.py) | Native binary discovery and command construction for exports, stills and caches. |
| [runner.py](../timelapse_maker/runner.py) | Progress/logs, cancellation/escalation, private job cleanup, memory-scope launch and persistent worker support. |
| [playback.py](../timelapse_maker/playback.py) | Bounded native window cache, prefetch and display-session lifecycle. Do not move whole-sequence pixels into Python. |
| [combined.py](../timelapse_maker/combined.py) | Headless combined operation using ordered immutable project snapshots, common-output preflight, per-clip correction and one output worker. |
| [export_ui.py](../timelapse_maker/export_ui.py), [presets.py](../timelapse_maker/presets.py) | Delivery UI/format mapping and compatible preset persistence. |
| [_storage.py](../timelapse_maker/_storage.py) | Atomic publication primitives; reuse rather than writing ad hoc replacement logic. |
| [proxy.py](../timelapse_maker/proxy.py) | Older FFmpeg executable-based proxy builder; retained legacy/fallback code, not the modern Timing implementation. |
| [native/renderer.cpp](../native/renderer.cpp) | Direct FFmpeg decode/filter/encode/mux, preflight, stills, cache output, analysis, retained worker and combined manifest handling. One writer at a time. |
| [native/color.hpp](../native/color.hpp), [native/exposure.hpp](../native/exposure.hpp) | Source color interpretation and high-precision exposure correction. |
| [native/resample.hpp](../native/resample.hpp), [kernels.cu](../native/kernels.cu), [cuda_backend.cpp](../native/cuda_backend.cpp), [hip_backend.cpp](../native/hip_backend.cpp) | Geometry/reference resampling and optional native GPU backends. HIP source is not AMD qualification. |
| [native/memory.hpp](../native/memory.hpp) | Linux process limits, required cgroup checks and RSS watchdog. |
| [meson.build](../meson.build), [native/meson.build](../native/meson.build), [meson_options.txt](../meson_options.txt) | Build/install rules, optional backend flags and native checks. |

Important contracts to preserve:

- `SequenceRef` currently identifies directory/prefix/suffix/first number/padding, **not a durable UUID**. Selected references are the canonical combined-export order; active reference is separate. Crops and timings are per reference. Relink updates references in all these places.
- Projects contain edits and paths, not preview-cache pixels. Versions 1–7 load through the current migration path; unsupported newer versions fail. Invalid data must not silently replace an existing export or project.
- `ProjectHistory` currently retains snapshot lists without a configured bound. Catalog path metadata also grows with catalog size. Bounded pixel processing does not mean every application structure has constant memory. Address history/session policy deliberately in M2.
- Trim is inclusive and zero-based in the core. Reuse existing UI conversions and `TimingMap`; do not create a second time model in an adapter or framing animation.
- Retime integrates inverse speed through the trimmed domain, maps output ticks consistently and preserves final holds. Node/map caches have explicit caps and reject precision failures rather than silently degrading quality.
- Deflicker analyzes every included source frame and applies the same high-precision correction before geometry. Do not estimate correction only from displayed preview frames.
- Combined output uses one encoder/muxer, releases clip-local resources and requires a common output geometry/aspect/color contract. It deliberately uses two ProRes encoder threads; separate exports use budget-admitted parallelism. Do not increase either simply because a benchmark is slow.
- Separate and combined jobs publish atomically after success. Cancellation, invalid inputs and late worker failure must retain prior outputs and clean private scratch.

## 6. What has been developed and where the evidence lives

The history is extensive; the documents below are the evidence index rather than a suggestion to rerun every experiment.

| Development stage | Outcome | References |
| --- | --- | --- |
| Audit/refactor and 0.5.1 | GTK package separation, rendering/persistence hardening, Flatpak smoke checks; old release bundle preserved | [Release notes](RELEASE_NOTES_0.5.1.md), [historical migration plan](IMPLEMENTATION_PLAN_0_5.md), Git history before checkpoint |
| Approved redesign | Lime identity; reviewed Import, Sequences, Framing, Timing, Export, Preferences, Project and Relink studies | [Design index](design/README.md), [workflow decisions](WORKFLOW_ROADMAP.md) |
| Engine decision | C++ native processing selected after Rust/C++ assessment, retaining Python orchestration/GTK | [Assessment](ENGINE_ASSESSMENT.md), [direct libraries](DIRECT_LIBRARY_ASSESSMENT.md), [native renderer](NATIVE_RENDERER.md) |
| Native foundation | Pinned private FFmpeg libraries, required packaged worker, encoder preflight, managed SDR/precision and enforced process budgets | [Baseline](BASELINE.md), [color/memory](COLOR_AND_MEMORY.md), [packaging](PACKAGING.md) |
| Import responsiveness | Background scanning/metadata, native stills/thumbnails, bounded cache, virtualized cards | [Real-photo GUI benchmark](REAL_PHOTO_GUI_BENCHMARK.md), [preview performance](PREVIEW_PERFORMANCE.md), scan/thumbnail/virtualization records in `benchmarks/engine/` |
| Playback | Decode/resize preparation improvements, bounded windows, sparse Retime preparation, loop prefetch, retained native/CUDA worker | [GPU worker](GPU_PREVIEW_WORKER.md), [Flatpak GPU](FLATPAK_GPU.md), playback/retime validation records |
| Timing | Trim and holds, editable Retime nodes/handles, Deflicker analysis and approved screen | [Architecture](ARCHITECTURE.md), [Deflicker](DEFLICKER.md), trim/retime/deflicker validation JSON |
| Memory investigations | Retention and cold-cache attribution, AC-powered soaks, local soft reclaim, bounded telemetry and post-capacity plateau | [Two-hour AC soak](CUDA_TWO_HOUR_AC_SOAK.md), [cold launch](CUDA_COLD_LAUNCH.md), [soft reclaim](CUDA_SOFT_RECLAIM.md), [telemetry hour](CUDA_TELEMETRY_HOUR.md) |
| Larger workloads and parallelism | Entire supplied catalog; full-resolution exports; ProRes/analysis profiling; bounded encoder and decode parallelism | [Larger workloads](LARGER_WORKLOADS.md), [profile](EXPORT_ANALYSIS_PROFILE.md), [parallelism](BOUNDED_PARALLELISM.md) |
| Export workflow | Playback paused/released during export; presets; approved delivery layout; Sequences-owned combined mode/order | [Workflow](EXPORT_WORKFLOW.md), [presets](EXPORT_PRESETS.md), [layout](EXPORT_LAYOUT.md), [combined](COMBINED_EXPORT.md) |
| Color tagging | Explicit EXIF sRGB recognized without changing pixels, with ICC precedence and sequence validation | [EXIF color](EXIF_COLOR.md), [validation JSON](../benchmarks/engine/exif-color-validation-2026-11-28.json) |
| Latest long qualification | Full CPU/CUDA combined renders with correct tags and exact separate/previous-renderer parity | [Long updated-renderer report](LONG_EXIF_COLOR_EXPORT.md), [validation JSON](../benchmarks/engine/exif-color-long-validation-2026-11-28.json) |

Historical concurrency experiments are superseded by the user's final export workflow. Old CPU-only packaging statements and open Deflicker/Export implementation tasks are also superseded by later slices. Read dated measurements as measurements of that artifact, not timeless current behavior.

### Latest verified facts

The installed EXIF-aware foundation passed **425 distinct Python checks** (20 new + 405 affected existing), plus native color assertions. Twenty focused checks repeated against the installed payload; they are not 20 additional distinct checks. One compiler/loader-dependent fsync fault-injection case skipped and four deliberate memory-failure cases were excluded. Historical suites overlap; do not add their totals together.

The latest long test uses two 999-photo sequences, 1,992 trimmed inputs and 1,911 output frames per backend, at 4K/24 fps/ProRes HQ 10-bit. CPU and CUDA run sequentially for roughly 33 guarded minutes each. All **3,822 frames** match current separate-export encoded payloads and the previous renderer's decoded YUV pixels. Combined outputs and all four references carry BT.709 primaries/matrix, sRGB transfer, limited range and 1:1 sample aspect.

App charged peaks are **1284.316 MiB CPU / 1284.320 MiB CUDA**. No export-campaign swap, hard-limit, OOM or guard-stop event occurs. Soft-reclaim events are expected. Settled second-clip anonymous-memory spans are 0.332/0.348 MiB; explicit completion events return to about 34 MiB. GPU-wide usage returns to 4 MiB. Source inventory, all 35 tracked installed hashes and scratch cleanup pass. Twenty-six guard/diagnostic checks pass; no unnecessary production-suite repeat was performed on the unchanged payload.

These are headless CPU/NVIDIA results. Earlier GUI playback tests include desktop interaction and focus changes; do not turn average near-24-fps throughput into a guarantee of uninterrupted visible presentation. The current soft-reclaim policy's one-hour evidence and the earlier two-hour artifact are distinct qualifications. AMD, multi-hour repeated exports, HDR and other-platform execution remain open.

Report-generation pitfall: the latest export campaigns pass both guards, but a later shared-scope summary wrapper rejects expected `memory.high` events after successful work. Its inner guard passes with no hard-limit/OOM event. Original failure reports are retained; guarded reconciliation passes without changing guards/limits. Preserve separate outer/app scopes and distinguish soft reclaim from genuine containment failures. Details are in the long report and local `finish-verification.json`.

## 7. Color, precision and resource policy

The production worker directly uses FFmpeg libraries; it is not a Python wrapper invoking the FFmpeg app for native exports. Python owns workflow/state and bounded metadata, not whole-sequence image arrays. Test FFmpeg/ffprobe tools independently verify outputs; the older proxy/fallback command paths still exist.

Managed conventional RGB/grayscale ICC sources convert through LittleCMS into **16-bit nonlinear sRGB** before geometry. Explicit decoded EXIF `ColorSpace=1` without ICC supplies BT.709 primaries and sRGB transfer without converting samples or replacing the JPEG matrix/range. ICC takes precedence. Missing, uncalibrated or unsupported EXIF preserves existing decoded color metadata; no default is guessed. Conflicting decoder tags or changing effective unprofiled primaries/transfer fail. This is not full raw-EXIF schema validation, an Adobe RGB EXIF implementation, wide-gamut output or HDR support.

Current delivery choices are H.264 MP4, H.265 MP4, VP9 WebM, ProRes 422 HQ MOV, DNxHR HQ MOV and FFV1 MKV. ProRes is 10-bit and FFV1 preserves 16-bit RGB; several other current presets are 8-bit. CUDA/HIP image processing is not hardware video encoding. Unsupported float/PQ/HLG input and unqualified managed transparency are rejected rather than silently reduced. Calibrated display agreement remains open; display transport is currently 8-bit even where processing/export is higher precision.

| Guard | Current value |
| --- | --- |
| App soft reclaim / hard cap | 1280 / 2048 MiB |
| App swap | 0 |
| Group handling | `OOMPolicy=kill`, verified `memory.oom.group=1` |
| Diagnostic app charged-memory stop | 1536 MiB |
| Aggregate RSS stop | 2048 MiB |
| Available host-memory reserve | 3 GiB |
| GPU free-memory reserve | 512 MiB globally |
| Disk reserve | 5 GiB |
| Telemetry | Bounded rings, normally 2048 samples; retain whole-run scalar extrema |
| Long combined deadline | 40 minutes inner per backend; 180 seconds per frame-hash command |
| Power | Require AC during sustained qualification |

Canonical policy: [packaging/flatpak-memory.conf](../packaging/flatpak-memory.conf). Local installed drop-in:

```text
/home/carlosm/.config/systemd/user/app-flatpak-io.github.reelmesh.PyTimelapseMaker-.scope.d/50-memory.conf
```

Native CPU processing also uses address-space limits; GPU paths require verified cgroup containment and use data-allocation limits plus an RSS watchdog. Memory charged to a scope includes cache and kernel allocations and is not interchangeable with RSS or VRAM. The local drop-in is qualification configuration, not a completed portable distribution policy. Do not weaken these constraints to obtain a passing performance number.

## 8. Build, test and local artifact map

The captured foundation uses GNOME 51, app-private GTK **4.24.2**, libadwaita **1.10.0**, LittleCMS **2.19** and private FFmpeg **8.1.3** shared libraries. These are verified captured versions, not a claim that they remain the latest upstream releases. Pins and provenance are in [runtime-baseline.json](../packaging/runtime-baseline.json), [gtk.json](../packaging/gtk.json) and [native-dependencies.json](../packaging/native-dependencies.json).

The controlled FFmpeg build disables programs and enables the required image decoders, filters, encoders/muxers and external codec libraries. Its build enables GPL components; the app's own MIT license and the dependency package are separate release concerns. Complete the source/license/distribution review in [PACKAGING.md](PACKAGING.md); do not infer distribution readiness merely because the application is open source.

The ordinary Flatpak manifest is CPU-only. [build-flatpak-cuda.sh](../packaging/build-flatpak-cuda.sh) supports the current local optional module/PTX build with machine-specific toolchain inputs. That is not finished portable GPU release packaging. HIP defaults to disabled. Hosted native/portable CI workflows are now committed but their remote execution has not been demonstrated by this handoff.

| Local path | Purpose |
| --- | --- |
| `build-native-foundation/app` | Mutable package staging; verify hashes before using `--app-path` |
| `build-native-foundation/test-env/bin/python` | SDK-compatible test environment |
| `build-native-foundation/cuda-cold-launch/payload/usr` | Local reference test SDK/tools; machine-specific |
| `build-native-foundation/exif-color/installed.json` | Latest installation provenance and 35 payload hashes |
| `build-native-foundation/exif-color/run-regression.py` | Recent guarded affected-suite launcher |
| `build-native-foundation/exif-color/compile.sh` | Renderer compilation and native color assertion reference |
| `build-native-foundation/exif-color-long/run.py` | Known-good sequential installed long-test launcher pattern |
| `build-native-foundation/exif-color-long/scope-guard.py` | Memory-aware app-scope guard |
| `build-native-foundation/exif-color-long/` | Raw latest projects, reports, outputs, references and reconciliation |
| `build-native-foundation/combined-export-long/` | Retained pre-fix long outputs used for exact pixel comparison |
| `benchmarks/engine/*-validation-*.json` | Committed compact evidence/provenance; referenced raw artifacts remain local |

Ignored build directories, raw logs, completed videos, the installed Flatpak and original interactive HTML studies are **not recreated by cloning Git**. The checkpoint includes source, canonical PNGs and committed validation records, not the whole workstation. Rebuild missing artifacts through the documented process; do not represent archived local reports as fresh validation on another machine.

Original media, always read-only during tests:

```text
/home/carlosm/Documents/Dev/Py-Timelapse-Maker/timelapse_test_images
```

Inventory: 11,023 photos / 19 sequences, 43,962,287,616 bytes. Preserved metadata-inventory SHA-256:
`d97614605aba799232fb24f01909c428f4cbc0c74c577fd05af0a1018bbb41a4`.
The primary rendition of these photos is the tested image path; metadata about additional MPO/TIFF/WebP images is not broader format qualification.

### Safe validation workflow

1. Choose a fresh ignored artifact directory and capture source/installed/diagnostic hashes. Freeze the files under qualification.
2. Let the primary own the heavy-work queue. Verify AC, memory/disk/GPU headroom and existing policy before starting.
3. Reuse the established pattern: outer user `systemd-run` scope → [host guard](../benchmarks/engine/gpu_assessment_guard.py) → separately contained Flatpak → app-scope guard → **one** workload. Keep source photos mounted read-only.
4. Use the installed payload for installed claims; use explicit staging only after checking candidate hashes. Revalidate driver-extension/SDK paths if the environment changed.
5. Preserve failures and partial reports. Check exact frame/color/state behavior, cancellation/atomic replacement, resource bounds and cleanup—not just exit status or FPS.
6. Record skips and actual scope. Missing native/GPU/display prerequisites do not count as passed coverage. Stop after adequate checks pass unless a new concern justifies more.

Lightweight diagnostic command:

```sh
python -m pytest -q tests/test_gpu_guard.py tests/test_playback_benchmark.py
```

Fresh syntax check:

```sh
python -m compileall -q timelapse_maker
```

For native/media/GUI checks, adapt the guarded launchers rather than issuing an uncontained broad `pytest` command. Recorded task names/output directories deliberately refuse overwriting; use new ones.

**Do not blindly run `packaging/check-native.sh`.** It force-cleans staging, uses four build jobs and runs broad checks. Meson also contains deliberate memory-failure probes. Existing Flatpak qualification builds use `--disable-tests` where needed to prevent those probes; pytest exclusions alone do not prevent build-time tests. The broad pytest exclusion used when applicable is:

```text
not worker_kernel_limits_and_rss_watchdog
and not memory_watchdog_failure_cleans_partial_output
and not kernel_oom
and not scoped_forced_stop
```

Read the selected suite before scheduling it. Preserve compilation settings such as `-ffp-contract=off`, assertions, 64-bit file offsets and the private library paths. Refer to [NATIVE_RENDERER.md](NATIVE_RENDERER.md), [PORTABILITY.md](PORTABILITY.md), [PACKAGING.md](PACKAGING.md) and the actual recent launcher instead of guessing commands from old notes.

## 9. Remaining development and a useful next sprint

The milestone plan is [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md), M0–M8. Foundation, project semantics, workspace, Timing and delivery have substantial implementations but are not wholly complete. Successful benchmarks do not complete missing product features.

Recommended next focus is **M2 shared operations and safe project/session semantics**, followed by incremental automation and the missing UI workflows. This is a prioritization within accepted scope, not permission to redesign the app or remove approved features.

### First integration slice

Extract the smallest display-independent application-operation layer needed for an existing vertical workflow: open/create project, scan/select/view clips, set crop/timing, save/reopen, preflight/render/cancel, inspect result. Reuse `Project`, validators, history, `native_command`, `ExposureSession`, `render_combined` and the runner. Do not create a second engine or duplicate GUI business logic in CLI/MCP handlers.

Agree stable clip/session identifiers, revision/conflict behavior and the migration boundary before adding more persisted schema. Existing path-based references, save/relink behavior and old project loading must remain compatible. Establish a bounded history policy rather than allowing unlimited snapshot retention. Keep the initial API small and concrete; do not spend a sprint designing a universal framework.

The acceptance test is the same saved edit state and rendered result through GUI and a headless operation, with stale changes rejected predictably and previous files preserved on failure. Then expose the same operations through an initial CLI and local MCP adapter, with structured errors, progress, cancellation, capabilities and output paths. Add preview/frame inspection for visual verification. Explicit overwrite/file scope and revision behavior must be shared, not independently invented by each adapter.

### Subsequent complete slices

| Priority | Deliverable | Completion check |
| --- | --- | --- |
| Crop/viewer finish | Viewer Fit/zoom/pan, ratio locking, saved/social crop preset selector and removal/Undo | Source coordinates remain invariant; save/reopen and preview/export match |
| Preferences | Approved layout and real settings for relevant defaults, viewer, cache/resources/backend | Persisted settings reach actual operations and respect established safety ceilings |
| Pan & Zoom | Direct Start/End source boxes sharing one aspect ratio, selection/swap, generous hit targets, motion preview | One shared time/coordinate model; final framing fixed during end hold; project/automation parity |
| Recovery/inspector | Verified manual relink candidates with complete/partial/ambiguous review; richer real metadata | Preserve edits offline and after relocation; no guessed source identity or implied unsupported formats |
| Combined timeline | Fit-all by default, scroll/zoom detail, entire-clip selection and active-clip navigation | Sequences remains owner of mode/order; preview/time mapping agrees with combined export |
| Remaining geometry | Straighten/perspective/Flip, Warp, Lens Correction, one approved tool at a time | Neutral identity, calibrated/reference tests, smooth geometry, persistence/history, preview/export/automation parity |
| Release closure | Broader source/device failures, accessibility/visual acceptance, portable GPU packaging, release provenance | Honest supported matrix and reproducible tagged source/artifacts; actual AMD validation when available |
| Later ports | Windows/macOS process/loader/filesystem/UI packaging; platform GPU strategy | Actual target execution and project interchange, not merely cross-compilation |

For geometry, define coordinates and transform order first. The accepted plan places lens correction before perspective/warp/animated framing and prefers composing compatible transformations into one resampling pass. Evaluate suitable maintained calibration/image libraries rather than copying prototype math into production. Qualify CPU/reference behavior before advertising acceleration. Hardware encoding is a separate feature from CUDA/HIP framing/correction.

Do not start another unchanged long soak by default. The latest renderer already has the recorded long qualification. Schedule more when a changed code path, failure, release gate or explicit user request makes it useful.

## 10. Explicit agent operating plan

**This is an instruction from the user: use agents proactively, and give them implementation ownership when useful.** Review-only delegation while the primary implements everything does not meet the intended workflow. Root [AGENTS.md](../AGENTS.md) carries this requirement into future chats automatically.

Use available slots, typically a primary plus three agents. Start with a short source/status check, then assign bounded work with named files and acceptance criteria. Keep dependent interface decisions sequential; implementation behind an agreed interface can proceed concurrently. The primary integrates and has useful work of its own rather than only waiting for agents.

Example first sprint allocation:

| Owner | Concrete assignment | Ownership / dependency |
| --- | --- | --- |
| Primary / integrator | Agree the operation contract, preserve schema compatibility, wire GUI operations, integrate and run final checks | Own `app.py` integration; assign `project.py`/`engine.py` ownership explicitly. Control the single heavy-work queue. |
| Agent A — operations | Implement the small shared operation/session layer and focused state/revision/history tests | New operation module and its tests; any shared-model changes require explicit sole ownership. |
| Agent B — CLI | Implement a thin user-facing adapter and contract tests for the agreed existing workflow | New CLI files/tests; consume Agent A's contract, do not duplicate editing/rendering logic. Can prepare parser/schema tests before A finishes. |
| Agent C — independent UI or MCP slice | Implement a dedicated Preferences module **or**, once the operation contract is stable, the initial local MCP adapter | Assigned new module and tests. Primary wires `app.py`. Choose one coherent package, not both by default. |

For a later Framing slice, split native/reference algorithm work, model/persistence work and UI interaction only after the transform interface is fixed. Assign `renderer.cpp`, `project.py` and `app.py` to one writer each. Independent review can use an agent after its implementation task finishes or when a slot opens.

Every task message should specify: objective, current source baseline, owned files, interface assumptions, forbidden overlaps, required checks, resource restrictions and expected completion report. Agents should return code and evidence, not merely recommendations. Integrate their changes, resolve conflicts, review edge cases and finish the whole slice.

**Heavy work is globally sequential across agents.** No agent independently launches builds, native/media suites, GPU jobs, GUI stress runs or soaks. The primary runs them or explicitly grants the slot. During a long run, agents can review, author tests or implement unrelated assigned work, but must not modify the frozen payload, source inputs or diagnostics being measured. Do not create extra worktrees as a substitute for coordination unless isolation is actually needed.

If a task genuinely cannot be split or tools are unavailable, explain that briefly. Avoid token agent use for trivial edits. Commit coherent reviewed slices rather than accumulating another large uncommitted development state. User authorization for this handoff/checkpoint is not blanket authorization to publish a release or force-push.

## 11. Release and risk register

- Actual AMD/HIP hardware qualification awaits the user's future Linux machine. A compiled HIP module is not a passed device test.
- Windows/macOS application/native execution remains unqualified. Portable CI configuration and local GCC/Clang/sanitizer checks are not hosted Windows/MSVC or macOS evidence.
- Portable GPU toolchain/driver packaging and distribution of resource containment are unfinished. The local policy must not be mistaken for a universal installed default.
- Real-camera/LUT profiles, calibrated display agreement, HDR and broader format/color cases remain open within their documented boundaries.
- Stable media identity, revisions/conflicts, bounded history and verified relink matching need implementation work; current project/menu/undo behavior should be reused, not rebuilt blindly.
- Advanced Framing, full Preferences, combined preview/timeline and user-facing CLI/MCP remain product gaps despite polished mock-ups and many passing tests.
- Complete visible acceptance, keyboard/accessibility/HiDPI, cancellation/failure matrix and source/license/release packaging remain release gates.
- Historical reports are scoped to their source/artifact/hardware. Read dates/hashes and limitations; do not advertise all past results as measurements of a new build.
- Original photos, existing exports, project edits and atomic replacement behavior are protected throughout development. Never normalize destructive actions as a testing convenience.

## 12. Copyable kickoff for the next chat

```text
Continue Timelapse Maker development from this project.

Read AGENTS.md and docs/DEVELOPMENT_HANDOFF.md first. Verify the current
branch/status and that the complete development checkpoint 100bdb1 and
the subsequent handoff commit are present. The easiest local workspace is:
/home/carlosm/.codex/worktrees/9ea7/Py-Timelapse-Maker

Use agents proactively for substantive implementation, not only reviews.
Assign independent workstreams and explicit file ownership early; keep
the primary responsible for integration and a concrete workstream.
Agree shared interfaces first. Only one heavy build/render/media/GPU/GUI
qualification may run at a time across the team, with all existing guards.

Start with a short current-state check, then propose a concrete M2 shared
operations/session slice and delegate its independent implementation
packages. Reuse the existing immutable models, history, validators,
native worker and runners. Develop CLI/MCP adapters against the same
operations. Do not repeat unchanged long soaks instead of implementing
missing approved functionality.

Keep the approved UI designs and user workflow decisions. For visible
changes, compare actual screens with the designs as the work proceeds.
Preserve source photos, image precision, project compatibility, atomic
output behavior and bounded memory. Commit coherent reviewed slices and
report actual checks, skips and remaining qualification limits honestly.
```

This handoff was assembled using three agents for independent source/architecture, roadmap/design and validation/commit-inventory review. Its creation does not claim a fresh GUI walkthrough, rebuilt package or new media qualification. Current validation is cited above; fresh syntax, link/inventory and commit checks accompany the handoff.
