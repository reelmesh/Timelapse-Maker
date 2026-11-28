# Architecture

Timelapse Maker combines pure-Python project/render planning, a GTK 4/libadwaita UI and an optional C++ export worker. The split keeps sequence detection and FFmpeg planning testable without launching the desktop app.

## Package Layout

- `timelapse_maker.engine`: pure filesystem and command-planning code. It knows how to detect numbered image sequences, split gaps, generate output filenames, build scale filters, and plan FFmpeg commands.
- `timelapse_maker.native`: translates shared render settings to the direct-library worker protocol.
- `native/`: C++ FFmpeg worker and optional CUDA/HIP image-processing modules.
- `timelapse_maker.runner`: subprocess execution for FFmpeg or the native worker, with native temporary-output ownership. It inserts `-progress pipe:1`, parses progress lines, keeps a bounded stderr tail, and supports cancellation.
- `timelapse_maker._storage`: atomic text replacement for project and preset saves.
- `timelapse_maker.monitoring`: optional CPU, memory, and NVIDIA GPU readings. The module returns `None` when platform tools are unavailable.
- `timelapse_maker.export_ui`: compact format/codec/resolution choices and virtualized planned outputs. Metadata uses one worker, a coalesced visible-row queue, generation rejection and a 64-entry cache; no full source decode runs on the UI thread.
- `timelapse_maker.presets`: JSON-compatible preset import/save/load using the user config directory.
- `timelapse_maker.project`: `.tlmaker` project save/load, sequence references, missing-path detection, relinking, and undo/redo history.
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
- optional crop rectangle

`Project` represents document state:

- input and output folder references
- render settings
- included sequences, active sequence and per-sequence crop overrides
- retime toggle, speed, and curve preset

## FFmpeg Flow

1. The UI scans a folder using `scan_tree`.
2. The user selects detected `Sequence` rows.
3. `Project.settings_for` combines shared render settings with the crop for each sequence. The app captures the project once when starting the render queue.
4. `ffmpeg_command` returns an argv list and destination path for each selected sequence.
5. `native_command` selects the C++ worker when available; otherwise the existing command remains.
6. `FFmpegRunner.run` executes each command, emits progress from `frame=`, and can terminate the process on cancellation.

Crop filters run before scale and format filters. Blank custom dimensions produce no scale filter, preserving the input resolution.

Export is the final workflow stage. Accepting a render request pauses playback and disables Play immediately. The UI waits asynchronously for preview workers/cache cleanup before starting export; native preflight and processing retain the shared decode lock. Progress, cancellation and saving remain responsive. Completion, cancellation or failure re-enables Play without restarting playback. Simultaneous playback/export is not a development goal; see [the export workflow](EXPORT_WORKFLOW.md).

## Preview And Retime

The GTK shell uses one bounded native `PlaybackSession` source cache in Framing and Timing. `engine.TimingMap` gives output count, duration and source-index lookup without allocating a table proportional to sequence length or slowdown. Timing transports and filmstrip sample this map; source browsing remains in source-frame coordinates. Settings changes pause/invalidate pending presentation and reuse source windows. No PNG-proxy builder or filesystem-freshness thread remains in the GUI.

Timing cache preparation omits source frames that never survive output-clock quantization. Each window keeps at most 24 relative indices and uses the same native pixel pipeline; prefetch jumps past empty windows. A new speed map is applied to future builds, while already cached source pixels remain valid. Requests for omitted pixels rebuild only the affected window, including after undo or switching to source browsing. Disk slots still reserve a full window, with two native JPEG decoder slots and one background builder unchanged. Native exports continue to process their full included source range.

Export compiles the same map to `settb`/`setpts`/`fps` with explicit output-tick rounding, tail padding and an exact output-frame limit. Counts round half up, minimum one; duplicate input timestamps select the last source frame. Both native-library and CLI planners use this filter. The legacy curve presets are sixteen-segment inverse positional maps, preserved separately from the integrated speed-node model. Native source decode, color conversion and cache budgets are unchanged; display stays RGB8 while export retains high-bit-depth processing.

Version-4 projects add per-sequence `Timing` overrides, following the existing crop override pattern. Input FPS, retime toggle/speed/preset, inclusive zero-based trim bounds and hold duration are independent of export selection. Versions 1–3 keep their prior global defaults when no override exists. Relink transforms timing references, and missing-path discovery includes inactive edited clips. Save/preset validation rejects malformed ranges; scan/export validation checks them against actual source counts.

`TimingMap` restricts the source domain before retiming, quantizes hold seconds at output FPS, and maps hold frames to the final moving output frame. Export planners adjust input start/count through `trimmed_sequence`, so excluded images are never decoded. Padding uses an explicit positive frame count at the input rate, avoiding zero-duration rounding for a one-frame curved trim. The native worker rejects zero-output renders before atomic replacement.

`timing_ui.TrimEditor` implements the approved endpoint pair, numeric controls, wide-hit-area In/Out guides, zoom/scroll/Fit all and frame-count summaries. A single replaceable endpoint request uses the existing one-thread image executor and native decode lock; only two endpoint display textures are retained. Retime prepares balanced cache windows over the trimmed sequence itself, so source indices stay aligned and loops prefetch the included start. Changing trim bounds or moving back to full-source browsing invalidates that cache; speed/hold changes retain it. Source browsing and Retime playback retain their respective coordinate domains. Stable clip IDs and combined timelines remain M2/M5 work. Preview/cache data is never stored in project files.

`retime.py` stores immutable normalized speed nodes and calculates Auto/Straight/Linked/Split Bézier handles in log2-speed space. The time map integrates `dx / speed(x)` over the trimmed source domain, adds the final sample interval, then rounds half up. An adaptive piecewise-linear cumulative map targets 0.01 output-frame tick interpolation error at quarter checkpoints. Analytical log-linear and independent dense Bézier quadrature tests check the approximation; exact pixel tests check preview/native/CLI agreement. This is bounded numerical approximation, not a symbolic integral or a formal all-points error proof.

At most 64 nodes, 4 cached compiled maps and 4,097 points per map are retained. A precision-cap failure rejects the edit rather than degrading quality. The same map drives inverse source lookup and a balanced FFmpeg expression. Graph arguments above 16,000 characters use temporary filter files, capped at 1 MiB each and cleaned on success/failure/cancellation; the native reader rejects conflicting inline/file graphs, oversized, empty or NUL-containing files. No pixel buffers or decode workers are added. The GTK editor keeps drag drafts separate and commits/compiles on release; numeric edits share the same validation. Keyboard node selection and numeric handle coordinates complement pointer editing.

Version 5 adds `retime_nodes` to per-clip `Timing` and settings presets. Versions 1–4 retain previous defaults and legacy positional presets; unsupported newer project versions fail explicitly. Normalized node positions rescale with trim changes. Disabled curves retain their data. One-frame trims use the first node's speed. `Timing.apply` preserves node objects rather than recursively converting them to dictionaries; JSON parsing validates and reconstructs them.

## Deflicker foundation

The [Deflicker processing foundation](DEFLICKER.md) now measures every trimmed source frame over the full image or a reference region, writes disk-backed brightness/confidence records, and derives a bounded rolling correction in exposure stops. Native stills, sparse caches and exports can apply the same 16-bit linear-light correction before geometry/retime. The installed tests cover exact pixel agreement, gradual exposure ramps, invalid data and cleanup. The approved screen is now connected: per-sequence enable, draggable/numeric reference area, bounded source/corrected graph, strength, window and comparison controls. Schema-6 projects preserve these edits; the queue analyzes saved settings and applies correction through the native worker. Corrected cold playback, GPU/AMD execution and artistic acceptance remain qualification work.

## Settings And Presets

Preset files remain JSON so old settings can be imported. New presets are written under the platform user config directory, usually `~/.config/timelapse-maker/presets`.

The Export UI uses `apply_export_preset` to merge only codec/CRF, scale/custom dimensions and output FPS into the current project, committing one history operation. Existing full-settings preset APIs remain compatible for legacy files; new `save_export_preset` files contain only delivery fields. Save As and removal Undo publish atomically without replacing an existing filename; an explicit Update uses the existing atomic replacement path. Removal does not change project settings.

GSettings is reserved for small UI preferences such as last folders and hardware-meter visibility. Render presets stay as explicit JSON files because users already have that format.

## Planned Automation

The headless CLI and MCP server are planned as entry points to the existing project, preview, and render logic. See the [workflow roadmap](WORKFLOW_ROADMAP.md#phase-8-cli-and-mcp-automation) for planned capabilities.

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
