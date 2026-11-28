# Timelapse Maker v0.5.0 Implementation Plan

Historical plan, archived 25 November 2026. See [the current completion plan](IMPLEMENTATION_PLAN.md) for execution order.

## Goal

Ship Timelapse Maker 0.5.0 as a GTK 4/libadwaita Python desktop app with feature parity for scanning image sequences, rendering through FFmpeg, managing presets, showing progress/logs, and producing Flatpak release artifacts.

See the [workflow roadmap](WORKFLOW_ROADMAP.md) for the current development order, including preview, visual crop editing, CLI, and MCP automation.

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
- Current `TimelapseMaker-0.5.1.flatpak` release bundle built from the accepted source.

Completed source acceptance work:

- Real FFmpeg render checks for render timing and output naming.
- Render lifecycle tests covering cancellation, validation failures, and duplicate starts.
- Preset/project persistence and preview-cache checks.
- Legacy PyQt source removed after the current GTK source passed these checks.
- Installed Flatpak smoke checks for FFmpeg, all five advertised codecs, cancellation, and app launch.

Remaining release and product follow-ups:

- Add screenshots after the GTK UI is visually accepted.
- Decide whether hardware encoder controls belong in v0.5.x or should wait for a later release.
