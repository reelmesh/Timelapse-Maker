# Architecture

Timelapse Maker combines pure-Python project/render planning, a GTK 4/libadwaita UI and an optional C++ export worker. The split keeps sequence detection and FFmpeg planning testable without launching the desktop app.

Current source continuation: [M5 Timing and timelines](M5_TIMELINES.md) passes Linux/CPU source acceptance. Schema 14 is unchanged; installation/release and the separate M3 limitations remain unchanged.

## Package Layout

- `timelapse_maker.timeline`: bounded ordered clip spans and global/local output-tick lookup using existing `TimingMap`; `operations.project_timeline` supplies shared mode selection and `timeline_ui` provides navigation/reordering.
- `timelapse_maker.engine`: pure filesystem and command-planning code. It knows how to detect numbered image sequences, split gaps, generate output filenames, build scale filters, and plan FFmpeg commands.
- `timelapse_maker.lens`: strict portable Lensfun calibration snapshots, exact compatible choices, independent manual distortion and shared corrected-to-original maps/Jacobians; `lens_ui` provides the GTK controls.
- `timelapse_maker.warp`: strict normalized anchor state, compact smooth fields, analytic Jacobians, conservative contraction validation and bounded inverse evaluation; `warp_ui` provides full-canvas mesh editing.
- `timelapse_maker.straighten`: source-guide validation, horizon angles, ordered perspective quads and shared forward/inverse transforms; `straighten_ui` provides direct guide editing.
- `timelapse_maker.pan_zoom`: strict source-box validation, fixed crop/source canvas and output-clock integer-edge interpolation; `pan_zoom_ui` provides the GTK editor.
- `timelapse_maker.native`: translates shared render settings to the direct-library worker protocol.
- `native/`: C++ FFmpeg worker and optional CUDA/HIP image-processing modules.
- `timelapse_maker.runner`: subprocess execution for FFmpeg or the native worker, with native temporary-output ownership. It inserts `-progress pipe:1`, parses progress lines, keeps a bounded stderr tail, and supports cancellation.
- `timelapse_maker._storage`: atomic text replacement for project and preset saves.
- `timelapse_maker.monitoring`: optional CPU, memory, and NVIDIA GPU readings. The module returns `None` when platform tools are unavailable.
- `timelapse_maker.export_ui`: compact format/codec/resolution choices and virtualized planned outputs. Metadata uses one worker, a coalesced visible-row queue, generation rejection and a 64-entry cache; no full source decode runs on the UI thread.
- `timelapse_maker.presets`: JSON-compatible preset import/save/load using the user config directory.
- `timelapse_maker.project`: schema-14 `.tlmaker` save/load, clip/source identity, sequence references and undo/redo history.
- `timelapse_maker.relink`: capture source metadata once, review complete/partial/ambiguous replacements, then recheck and apply explicit choices; `relink_ui` presents the virtualized GTK review.
- `timelapse_maker.proxy`: retained legacy FFmpeg PNG-proxy helpers; the GUI no longer imports or invokes them.
- `timelapse_maker.app`: GTK 4/libadwaita UI.

## Data Model

`Sequence` represents one contiguous image sequence:

- `directory`: folder containing the images.
- `prefix`: filename prefix before the numeric counter.
- `suffix`: image extension, preserving original case.
- `first_number`: first numeric frame in the sequence.
- `digits`: numeric padding width.
- `frames`: concrete frame paths in order.

`RenderSettings` represents UI choices that affect command planning:

- input and output FPS
- codec
- CRF; encoder speed uses the codec's safe default
- scale choice and custom dimensions
- optional output base name
- optional crop rectangle and ratio lock
- optional per-clip Pan & Zoom endpoints and motion curve
- independent Straighten rotation/perspective guides, auto-fill and flip settings
- independent Warp cell counts, Influence/Diffusion and normalized edited anchors
- independent Lens calibration snapshot and manual distortion enable/amount

`Project` represents document state:

- input and output folder references
- render settings
- included sequences, active sequence and independent per-sequence crop, timing, Pan & Zoom, Straighten, Warp and Lens overrides
- retime toggle, speed, and curve preset

## FFmpeg Flow

1. The UI scans a folder using `scan_tree`.
2. The user selects detected `Sequence` rows.
3. `Project.settings_for` combines shared render settings with crop, timing, Pan & Zoom, Straighten, Warp and Lens overrides for each sequence. The app captures the project once when starting the render queue.
4. `ffmpeg_command` returns an argv list and destination path for static framing; active Pan & Zoom, Straighten, Warp or Lens skips that unsupported fallback and requires native processing.
5. `native_command` selects the C++ worker when available; supported fallback jobs retain their existing command. Pan & Zoom, Straighten, Warp and Lens reject a missing worker or unsupported explicit GPU backend.
6. `FFmpegRunner.run` executes each command, emits progress from `frame=`, and can terminate the process on cancellation.

Crop filters run before scale and format filters. Blank custom dimensions produce no scale filter, preserving the input resolution.

Export is the final workflow stage. Accepting a render request pauses playback and disables Play immediately. The UI waits asynchronously for preview workers/cache cleanup before starting export; native preflight and processing retain the shared decode lock. Progress, cancellation and saving remain responsive. Completion, cancellation or failure re-enables Play without restarting playback. Simultaneous playback/export is not a development goal; see [the export workflow](EXPORT_WORKFLOW.md).

## Preview And Retime

The GTK shell uses one bounded native `PlaybackSession` source cache in Framing and Timing. `engine.TimingMap` gives output count, duration and source-index lookup without allocating a table proportional to sequence length or slowdown. Timing transports and active Pan & Zoom in Framing sample this map at output FPS; source browsing remains in source-frame coordinates. Settings changes pause/invalidate pending presentation and reuse source windows. No PNG-proxy builder or filesystem-freshness thread remains in the GUI.

Timing cache preparation omits source frames that never survive output-clock quantization. Each window keeps at most 24 relative indices and uses the same native pixel pipeline; prefetch jumps past empty windows. A new speed map is applied to future builds, while already cached source pixels remain valid. Requests for omitted pixels rebuild only the affected window, including after undo or switching to source browsing. Disk slots still reserve a full window, with two native JPEG decoder slots and one background builder unchanged. Native exports continue to process their full included source range.

Export compiles the same map to `settb`/`setpts`/`fps` with explicit output-tick rounding, tail padding and an exact output-frame limit. Counts round half up, minimum one; duplicate input timestamps select the last source frame. Both native-library and CLI planners use this filter. The legacy curve presets are sixteen-segment inverse positional maps, preserved separately from the integrated speed-node model. Native source decode, color conversion and cache budgets are unchanged; display stays RGB8 while export retains high-bit-depth processing.

Version-4 projects add per-sequence `Timing` overrides, following the existing crop override pattern. Input FPS, retime toggle/speed/preset, inclusive zero-based trim bounds and hold duration are independent of export selection. Versions 1–3 keep their prior global defaults when no override exists. Relink transforms timing references, and missing-path discovery includes inactive edited clips. Save/preset validation rejects malformed ranges; scan/export validation checks them against actual source counts.

`TimingMap` restricts the source domain before retiming, quantizes hold seconds at output FPS, and maps hold frames to the final moving output frame. Export planners adjust input start/count through `trimmed_sequence`, so excluded images are never decoded. Padding uses an explicit positive frame count at the input rate, avoiding zero-duration rounding for a one-frame curved trim. The native worker rejects zero-output renders before atomic replacement.

`timing_ui.TrimEditor` implements the approved endpoint pair, numeric controls, wide-hit-area In/Out guides, zoom/scroll/Fit all and frame-count summaries. A single replaceable endpoint request uses the existing one-thread image executor and native decode lock; only two endpoint display textures are retained. Retime prepares balanced cache windows over the trimmed sequence itself, so source indices stay aligned and loops prefetch the included start. Changing trim bounds or moving back to full-source browsing invalidates that cache; speed/hold changes retain it. Source browsing and Retime playback retain their respective coordinate domains. Stable clip IDs and [combined timelines](M5_TIMELINES.md) are now implemented through shared operations. Preview/cache data is never stored in project files.

`retime.py` stores immutable normalized speed nodes and calculates Auto/Straight/Linked/Split Bézier handles in log2-speed space. The time map integrates `dx / speed(x)` over the trimmed source domain, adds the final sample interval, then rounds half up. An adaptive piecewise-linear cumulative map targets 0.01 output-frame tick interpolation error at quarter checkpoints. Analytical log-linear and independent dense Bézier quadrature tests check the approximation; exact pixel tests check preview/native/CLI agreement. This is bounded numerical approximation, not a symbolic integral or a formal all-points error proof.

At most 64 nodes, 4 cached compiled maps and 4,097 points per map are retained. A precision-cap failure rejects the edit rather than degrading quality. The same map drives inverse source lookup and a balanced FFmpeg expression. Graph arguments above 16,000 characters use temporary filter files, capped at 1 MiB each and cleaned on success/failure/cancellation; the native reader rejects conflicting inline/file graphs, oversized, empty or NUL-containing files. No pixel buffers or decode workers are added. The GTK editor keeps drag drafts separate and commits/compiles on release; numeric edits share the same validation. Keyboard node selection and numeric handle coordinates complement pointer editing.

Version 5 adds `retime_nodes` to per-clip `Timing` and settings presets. Versions 1–4 retain previous defaults and legacy positional presets; unsupported newer project versions fail explicitly. Normalized node positions rescale with trim changes. Disabled curves retain their data. One-frame trims use the first node's speed. `Timing.apply` preserves node objects rather than recursively converting them to dictionaries; JSON parsing validates and reconstructs them.

## Deflicker foundation

The [Deflicker processing foundation](DEFLICKER.md) now measures every trimmed source frame over the full image or a reference region, writes disk-backed brightness/confidence records, and derives a bounded rolling correction in exposure stops. Native stills, sparse caches and exports can apply the same 16-bit linear-light correction before geometry/retime. The installed tests cover exact pixel agreement, gradual exposure ramps, invalid data and cleanup. The approved screen is now connected: per-sequence enable, draggable/numeric reference area, bounded source/corrected graph, strength, window and comparison controls. Schema-6 projects preserve these edits; the queue analyzes saved settings and applies correction through the native worker. Corrected cold playback, GPU/AMD execution and artistic acceptance remain qualification work.

## Settings And Presets

Preset files remain JSON so old settings can be imported. New presets are written under the platform user config directory, usually `~/.config/timelapse-maker/presets`.

The Export UI uses `apply_export_preset` to merge only codec/CRF, scale/custom dimensions and output FPS into the current project, committing one history operation. Existing full-settings preset APIs remain compatible for legacy files; new `save_export_preset` files contain only delivery fields. Save As and removal Undo publish atomically without replacing an existing filename; an explicit Update uses the existing atomic replacement path. Removal does not change project settings.

GSettings is reserved for small UI preferences such as last folders and hardware-meter visibility. Render presets stay as explicit JSON files because users already have that format.

## Automation

The initial [headless CLI](CLI.md) and [local MCP server](MCP.md) use the [shared operations](SHARED_OPERATIONS.md) for project edits and rendering. MCP also provides source/output frame inspection. Sessions are independent of the running GUI; schema-8 IDs persist across sessions; preset management and full semantic coverage remain pending. See the [implementation plan](IMPLEMENTATION_PLAN.md#current-execution-checkpoint--28-november-2026) for the milestone order.

## Packaging Data

Flatpak and desktop integration files live under `data/`:

- desktop launcher: `data/io.github.reelmesh.PyTimelapseMaker.desktop`
- AppStream metadata: `data/metainfo/io.github.reelmesh.PyTimelapseMaker.metainfo.xml`
- GSettings schema: `data/schemas/io.github.reelmesh.PyTimelapseMaker.gschema.xml`
- install icon: `data/icons/hicolor/256x256/apps/io.github.reelmesh.PyTimelapseMaker.png`

The camera mark and launcher artwork are kept as SVGs in `data/branding/`. The README uses the 512 px `icon.png` export. Meson installs the 256 px launcher export.

## Legacy Compatibility

The retired PyQt source is no longer shipped. Import of its repo-local JSON presets remains so existing user settings are not lost.

## Native Engine Assessment

The [November 2026 assessment](ENGINE_ASSESSMENT.md) recommends a C++ processing core with CUDA/HIP backends while retaining the Python GTK shell and project commands. Rust and C++ measured similarly in complete exports; the recommendation is based on shared native GPU integration. The original prototypes remain under `benchmarks/engine/`. The [integrated native worker](NATIVE_RENDERER.md) now lives in `native/` and is used by exports when built or installed. Managed color, hard resource accounting, asynchronous preview, packaging and real AMD qualification remain gates before release.

## Direct Libraries and Linux Display Policy

The user accepted the C++ direction and requested bundled FFmpeg libraries with external codec dependencies. The [direct-library experiment](DIRECT_LIBRARY_ASSESSMENT.md) tests that boundary in an isolated native executable. The follow-up worker now replaces export commands when available, using the existing runner/progress interface. Proxy generation still uses the FFmpeg executable. Built-in codecs are part of `libavcodec`; external wrappers depend on the chosen FFmpeg build.

The Linux GUI allows only GDK Wayland, selected before GTK initializes, and reports an actionable error without a display. The Flatpak manifest grants Wayland without X11 fallback or shared IPC. Headless project/engine operations remain display-independent; future Windows/macOS builds retain their native display backends.

## Combined delivery

Schema 7 stores `combine_sequences` and uses `selected_sequences` as the canonical export order. `combined.py` is the GUI-independent operation; the Sequences controls and Export planner consume the same immutable project snapshot. The C++ `--combined` mode streams bounded per-clip arguments into one encoder/muxer, releasing clip-local decode/filter/GPU resources at each boundary. Deflicker samples are released per clip; compact disk curves remain until rendering completes. See [limits and validation](COMBINED_EXPORT.md).


The [M4 crop slice](M4_CROP.md) adds optional ratio locks to `Crop`/`RenderSettings` in schema 10. `framing.py` owns nearest-pixel geometry and `crop_presets.py` owns independent crop snapshots, bounds validation and guarded library mutations consumed by GUI, CLI and MCP. Native processing continues to receive the same explicit source-pixel rectangle; the ratio is an editing constraint.

## Pan & Zoom continuation

[Pan & Zoom](M4_PAN_ZOOM.md) adds a separate `PanZoom` model and `Project.pan_zooms` in schema 11; versions 1–10 default to disabled motion. The shared edit transaction merges crop/timing/motion fields before validation, and swap is one revision-checked undo step. Save/load, editor snapshots, clip retention and both relink paths carry the override independently of Crop presets.

The motion domain and fixed canvas are the effective static crop or full source. Native and Python interpolate source edges half up with linear or smoothstep progress on `TimingMap`'s moving output frames, selecting End for one moving frame and all held frames. Source-aware validation checks endpoint bounds/aspect; incompatible later crop edits retain the move and fail validation until refitted.

The native CPU path temporally maps full-source RGB16 pixels before Lanczos sampling into the fixed delivery canvas. Output-frame inspection supplies the same output index and moving count. Live GTK uses the existing bounded RGB8 source cache and compositor for an approximate display of that geometry; it is not a native pixel-precision preview. The native candidate is locally rebuilt but uninstalled; final acceptance/evidence status is tracked in the continuation document.

## Straighten continuation — source acceptance passed

[Straighten/perspective/Flip](M4_STRAIGHTEN.md) adds independent `Straighten` overrides in `Project.straightens` and schema 12. Versions 1–11 migrate with the tool disabled, preserving existing crop/motion/timing state and clip/source identity. Shared editor collection and atomic semantic edits, history, save/reopen, offline clip retention and both relink paths carry the new override. Crop and delivery presets remain independent.

Guides use original source-edge coordinates in `[0, width] × [0, height]`; pixel centers are half-integers. Horizon correction chooses the nearest horizontal/vertical axis. Opposite edges form a validated convex four-corner surface, mapped to a rectangle centered at that surface's centroid with mean opposing-edge dimensions. Auto-fill scales about the source center; flips follow correction, and the master bypass disables all of it. Partial perspective guides persist with neutral geometry until both edges are present. Singular, crossing and projective-pole cases fail visibly.

The corrected canvas retains the full source extent. Crop/Pan & Zoom keep their numeric rectangles and operate on that corrected canvas. Sequences/source inspection remains tied to the original raster. With the subsequent Lens tool active, Straighten guides use the Lens-corrected full-source canvas at the same numeric extent; without Lens correction this is the original raster. Crop/Pan & Zoom's source panel shows the corrected canvas when the tool is enabled; original 1:1 detail tiles are not overlaid on corrected pixels. The candidate native CPU path composes inverse correction with Crop/Pan & Zoom/delivery geometry in one RGB16 sampling pass. Live GTK display remains an approximation; qualification and exact supported limits are tracked in the linked continuation, not implied by this architecture description. The candidate remains uninstalled; the subsequent Warp continuation is described below.

## Warp continuation — source acceptance passed

[Warp](M4_WARP.md) adds independent `Warp` overrides in `Project.warps` and schema 13; versions 1–12 migrate with the tool disabled. Grid dimensions count cells, from 2 to 16 per axis. Up to 256 unique normalized interior anchors retain their offsets across grid changes; zero offsets are removed. Influence scales displacement and Diffusion controls support radius. Boundaries remain pinned. Shared operations preserve this state through atomic edits, editor collection, history, save/reopen, offline retention and relinking.

The field operates on the full corrected source canvas after Straighten and before Crop/Pan & Zoom. Warp editing shows that full canvas without changing saved crop or motion rectangles; those edits still compose in delivery. The live display uses a bounded RGB8 smooth-field approximation, while the native candidate composes exact inverse Warp, inverse Straighten and Crop/Pan & Zoom/delivery coordinates into one CPU RGB16 sampling pass. Display rendering is not native pixel-precision evidence.

The compact polynomial kernel vanishes smoothly at its support boundary, with support truncated at each canvas edge. An analytic Jacobian and conservative global contraction bound protect points between visible mesh vertices as well as the vertices themselves. Source-aware validation rejects excessive strength instead of silently lowering Influence; offline validation checks structure without guessing source aspect. Inverse evaluation has a fixed iteration cap and explicit residual threshold. Current acceptance and resource limits are recorded in the linked continuation; 626 focused and 49 additional distinct guarded checks pass, and installation/release are unchanged. The Lens continuation below also passes source acceptance.

## Lens continuation — source acceptance passed

[Lens Correction](M4_LENS.md) adds an independent `Lens` override in `Project.lenses` and schema 14. Versions 1–13 migrate with no selected profile and manual distortion disabled at zero. `lens_profile` stores a frozen calibrated snapshot; `lens_manual_enabled` and `lens_manual_amount` are independent of the transient display grid. Clearing the profile and bypassing manual correction are separate operations. Shared GUI/CLI/MCP edits, history, save/reopen, offline clip retention and verified relinking preserve this state.

The packaged Lensfun distortion-only subset retains its CC BY-SA 3.0 license, attribution and original XML hashes. Choices require exact camera/lens identity, focal calibration, mount, crop factor and image aspect compatibility; unsupported or missing matches remain unresolved. Only rectilinear poly3/poly5/ptlens distortion is supported, without interpolation, TCA or vignetting correction. Selected coefficients, identity, focal/crop/aspect, raster size and provenance are embedded in the project, so rendering has no Darktable or Lensfun runtime dependency. Additional numeric focal and camera identity metadata preserve the existing display fields. Source-aware preflight checks every consumed photo header for compatibility and supports cancellation before output creation.

The forward editing order is **Lens → Straighten → Warp → Crop/Pan & Zoom → delivery scale**. The native CPU path composes the inverse coordinates into a single RGB16 adaptive Lanczos sampling pass. Lensfun's correction map samples original pixels from corrected coordinates; independent manual radial correction precedes the calibrated map in this inverse direction. Conservative radial/Jacobian bounds reject folds or excessive footprints, including the domain reached by inverse Straighten. Raw-source samples outside the image use black extension; Lens has no implicit auto-fill. The GTK display is a bounded RGB8 approximation, not native precision evidence.

Lens editing isolates the full-canvas Lens result against raw Source while preserving downstream edits. Straighten guides use Lens-corrected Source; Warp uses Lens-plus-Straighten Source. All retain the original full-source numeric extent. Crop/Pan & Zoom retain their stored rectangles. 707 focused checks and 76 additional distinct guarded reference/native/GUI/protocol checks pass. Installed artifacts and release state remain unchanged. Continue M5 Timing/timelines, keeping the separate M3 acceptance boundaries open.

## M5 timeline continuation — source acceptance passed

`Timeline` stores one span and timing map per included clip, with half-open global output boundaries and appended holds. The shared mode-aware operation selects the active checked clip in Single mode or all checked clips in Combined mode. GUI navigation, CLI `timeline-inspect` and MCP `timeline_inspect` use this model; global frame previews resolve to the existing per-clip native operation and retain global position metadata in async job results.

The GUI retains transient playhead/zoom and source/output bookmarks without changing schema 14. Whole-clip reordering uses existing saved sequence order and history. Combined preview closes the old bounded source cache before preparing the next and cancels pending continuation on edits/navigation/export. The shared model does not qualify a common export canvas; rendering retains its existing validation. This source integration passes 378 focused and 33 additional distinct guarded checks; the [M5 scope](M5_TIMELINES.md) preserves display/native precision and M3/platform/release boundaries.

## M6 Preferences

[Shared preferences](M6_PREFERENCES.md) use GSettings independently of schema-14 project/history state. GUI, CLI and MCP share validation and revision snapshots; headless operations import Gio lazily without GTK. Native operations freeze backend preferences per batch, environment overrides retain precedence, and each playback session caps its slots against both the configured budget and existing hard limits. The source slice passes 71 targeted checks; broader review and remaining M6 coverage are separate.

### Opt-in running desktop bridge

`gui_bridge.py` carries bounded one-request JSON exchanges over a private same-user Unix socket. `gui_control.py` dispatches project/viewer operations on GTK's main thread and validates file scope plus session/project/viewer revisions before changing the actual window. CLI/MCP share the client; standalone `project_*` sessions retain their original ownership. Captures use the mapped GTK viewer and return display PNGs. No bridge is started without `TIMELAPSE_GUI_SOCKET`; see [M6 GUI automation](M6_GUI_AUTOMATION.md) for lifecycle, limits and outstanding actions.
