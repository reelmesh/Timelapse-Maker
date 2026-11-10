# Architecture

Timelapse Maker is split into a small pure-Python rendering core and a GTK 4/libadwaita UI. The split keeps sequence detection and FFmpeg planning testable without launching the desktop app.

## Package Layout

- `timelapse_maker.engine`: pure filesystem and command-planning code. It knows how to detect numbered image sequences, split gaps, generate output filenames, build scale filters, and plan FFmpeg commands.
- `timelapse_maker.runner`: subprocess execution for FFmpeg. It inserts `-progress pipe:1`, parses progress lines, keeps a bounded stderr tail, and supports cancellation.
- `timelapse_maker._storage`: atomic text replacement for project and preset saves.
- `timelapse_maker.monitoring`: optional CPU, memory, and NVIDIA GPU readings. The module returns `None` when platform tools are unavailable.
- `timelapse_maker.presets`: JSON-compatible preset import/save/load using the user config directory.
- `timelapse_maker.project`: `.tlmaker` project save/load, sequence references, missing-path detection, relinking, and undo/redo history.
- `timelapse_maker.proxy`: FFmpeg proxy-preview command planning, cache paths, freshness metadata, and proxy build execution.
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
- selected sequence references
- retime toggle, speed, and curve preset

## FFmpeg Flow

1. The UI scans a folder using `scan_tree`.
2. The user selects detected `Sequence` rows.
3. `RenderSettings` captures codec, FPS, quality, scale, crop, and naming choices.
4. `ffmpeg_command` returns an argv list and destination path for each selected sequence.
5. `FFmpegRunner.run` executes each command, emits progress from `frame=`, and can terminate the process on cancellation.

Crop filters run before scale and format filters. Blank custom dimensions produce no scale filter, preserving the input resolution.

## Preview And Retime

The GTK shell can preview scanned source frames directly from the selected sequence. For smoother playback and scrubbing, the user can build a scaled proxy frame sequence. Proxy frames are written under the user cache directory and paired with JSON metadata derived from the source frame paths, sizes, modification times, FPS, crop state, and retime state. Preview data is temporary UI/cache state and is not written into `.tlmaker` files.

Successful preview builds prune old cache entries toward a 5 GiB target. The active preview is kept even if it exceeds that target.

Retime state is saved in the project file as a toggle, speed, and curve preset. FFmpeg applies the selected time map before converting to the requested output FPS.

## Settings And Presets

Preset files remain JSON so old settings can be imported. New presets are written under the platform user config directory, usually `~/.config/timelapse-maker/presets`.

GSettings is reserved for small UI preferences such as last folders and hardware-meter visibility. Render presets stay as explicit JSON files because users already have that format.

## Planned Automation

The headless CLI and MCP server are planned as entry points to the existing project, preview, and render logic. See the [workflow roadmap](WORKFLOW_ROADMAP.md#phase-8-cli-and-mcp-automation) for planned capabilities.

## Packaging Data

Flatpak and desktop integration files live under `data/`:

- desktop launcher: `data/io.github.reelmesh.PyTimelapseMaker.desktop`
- AppStream metadata: `data/metainfo/io.github.reelmesh.PyTimelapseMaker.metainfo.xml`
- GSettings schema: `data/schemas/io.github.reelmesh.PyTimelapseMaker.gschema.xml`
- install icon: `data/icons/hicolor/256x256/apps/io.github.reelmesh.PyTimelapseMaker.png`

The README uses the original `icon.png`. The install metadata uses a generated 256px copy because hicolor icon directories must match valid icon sizes.

## Legacy Compatibility

The retired PyQt source is no longer shipped. Import of its repo-local JSON presets remains so existing user settings are not lost.
