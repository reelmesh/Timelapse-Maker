# Timelapse Maker v0.5.0 Implementation Plan

## Goal

Ship Timelapse Maker 0.5.0 as a GTK 4/libadwaita Python desktop app with feature parity for scanning image sequences, rendering through FFmpeg, managing presets, showing progress/logs, and producing Flatpak release artifacts.

For the next workflow shift, see `docs/WORKFLOW_ROADMAP.md`. That roadmap covers project files, undo/redo, preview/crop, retime graphs, resource metering, default-off transforms, and preferences.

## Phases

1. Split core logic from the UI.
   - Add `timelapse_maker.engine` for sequence detection, scaling, output naming, and FFmpeg command planning.
   - Add `timelapse_maker.runner` for FFmpeg progress, cancellation, and stderr reporting.
   - Add `timelapse_maker.monitoring` for optional system stats.

2. Port the shell to GTK 4/libadwaita.
   - Use `Adw.Application` and `Adw.ApplicationWindow`.
   - Keep H.264 MP4 as the default render path.
   - Keep codec, CRF, FPS, scaling, selection, progress, cancel, logs, presets, monitoring, and About available.

3. Package the app.
   - Add Meson project files, desktop metadata, AppStream metadata, GSettings schema, icons, and Flatpak manifest.
   - Bundle or install FFmpeg in Flatpak so renders work after installation.

4. Verify release readiness.
   - Run compile checks and engine/runner tests.
   - Build and smoke-run the Flatpak when Flatpak tooling is available.
   - Produce `TimelapseMaker-0.5.0.flatpak` with `flatpak build-bundle`.

## Acceptance Criteria

- `python -m compileall timelapse_maker` passes.
- `pytest` passes.
- A sample folder with one or more numeric image sequences is detected.
- Selected sequences generate correct FFmpeg commands and render to expected output names.
- A render can be cancelled without leaving FFmpeg running.
- Presets save to the user config area and legacy JSON presets are imported once.
- Launcher, generated 256px install icon from the existing logo, About dialog, README, AppStream metadata, and packaging docs identify the app as Timelapse Maker 0.5.0.

## Current State

Implemented:

- Package split under `timelapse_maker/`.
- Engine and runner tests.
- GTK 4/libadwaita application shell.
- Meson build files.
- Desktop, AppStream, GSettings, and icon metadata.
- Flatpak manifest.
- Original `TimelapseMaker-0.5.0.flatpak` release bundle; it predates the latest source fixes.

Completed source acceptance work:

- Real FFmpeg render checks for render timing and output naming.
- Render lifecycle tests covering cancellation, validation failures, and duplicate starts.
- Preset/project persistence and preview-cache checks.
- Legacy PyQt source removed after the current GTK source passed these checks.

Remaining release and product follow-ups:

- Rebuild the Flatpak from current source and verify FFmpeg plus all five advertised encoders inside it.
- Add screenshots after the GTK UI is visually accepted.
- Decide whether hardware encoder controls belong in v0.5.x or should wait for a later release.
