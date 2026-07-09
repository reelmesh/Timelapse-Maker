# Architecture

## Package Layout

- `timelapse_maker.engine`: pure filesystem and command-planning code. It knows how to detect numbered image sequences, split gaps, generate output filenames, build scale filters, and plan FFmpeg commands.
- `timelapse_maker.runner`: subprocess execution for FFmpeg. It inserts `-progress pipe:1`, parses progress lines, reports stderr, and supports cancellation.
- `timelapse_maker.monitoring`: optional CPU, memory, and NVIDIA GPU readings. The module returns `None` when platform tools are unavailable.
- `timelapse_maker.presets`: JSON-compatible preset import/save/load using the user config directory.
- `timelapse_maker.app`: GTK 4/libadwaita UI.

## FFmpeg Flow

1. The UI scans a folder using `scan_tree`.
2. The user selects detected `Sequence` rows.
3. `RenderSettings` captures codec, FPS, quality, scale, and naming choices.
4. `ffmpeg_command` returns an argv list and destination path for each selected sequence.
5. `FFmpegRunner.run` executes each command, emits progress from `frame=`, and can terminate the process on cancellation.

## Settings And Presets

Preset files remain JSON so old settings can be imported. New presets are written under the platform user config directory, usually `~/.config/timelapse-maker/presets`.

GSettings is reserved for small UI preferences such as theme and last folders. Render presets stay as explicit JSON files because users already have that format.

