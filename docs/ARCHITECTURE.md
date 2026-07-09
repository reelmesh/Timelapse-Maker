# Architecture

Timelapse Maker is split into a small pure-Python rendering core and a GTK 4/libadwaita UI. The split keeps sequence detection and FFmpeg planning testable without launching the desktop app.

## Package Layout

- `timelapse_maker.engine`: pure filesystem and command-planning code. It knows how to detect numbered image sequences, split gaps, generate output filenames, build scale filters, and plan FFmpeg commands.
- `timelapse_maker.runner`: subprocess execution for FFmpeg. It inserts `-progress pipe:1`, parses progress lines, reports stderr, and supports cancellation.
- `timelapse_maker.monitoring`: optional CPU, memory, and NVIDIA GPU readings. The module returns `None` when platform tools are unavailable.
- `timelapse_maker.presets`: JSON-compatible preset import/save/load using the user config directory.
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
- CRF and preset
- scale choice and custom dimensions
- optional output base name

## FFmpeg Flow

1. The UI scans a folder using `scan_tree`.
2. The user selects detected `Sequence` rows.
3. `RenderSettings` captures codec, FPS, quality, scale, and naming choices.
4. `ffmpeg_command` returns an argv list and destination path for each selected sequence.
5. `FFmpegRunner.run` executes each command, emits progress from `frame=`, and can terminate the process on cancellation.

## Settings And Presets

Preset files remain JSON so old settings can be imported. New presets are written under the platform user config directory, usually `~/.config/timelapse-maker/presets`.

GSettings is reserved for small UI preferences such as theme and last folders. Render presets stay as explicit JSON files because users already have that format.

## Packaging Data

Flatpak and desktop integration files live under `data/`:

- desktop launcher: `data/io.github.reelmesh.PyTimelapseMaker.desktop`
- AppStream metadata: `data/metainfo/io.github.reelmesh.PyTimelapseMaker.metainfo.xml`
- GSettings schema: `data/schemas/io.github.reelmesh.PyTimelapseMaker.gschema.xml`
- install icon: `data/icons/hicolor/256x256/apps/io.github.reelmesh.PyTimelapseMaker.png`

The README uses the original `icon.png`. The install metadata uses a generated 256px copy because hicolor icon directories must match valid icon sizes.

## Legacy Code

The old PyQt files are still in the repository for reference during the v0.5.0 migration. New development should target the `timelapse_maker/` package.

The old files can be removed once the GTK app has been manually accepted for all parity workflows.
