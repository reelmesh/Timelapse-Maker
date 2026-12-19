# Changelog

## Unreleased

- The Colour drift and Exposure ramp graphs take clicks and drags again: moved out of the Inspector, they kept its disabled state, so scrubbing and node editing did nothing.
- The Colour drift graph scrubs and shows the playhead while its analysis runs, keeps its curve through node edits, and its row shows the colour analysis as a progress bar before proxy and effect building.
- The Colour drift graph shows each frame's colour: Before and After strips of every frame's colour cast, a warm-above/cool-below backdrop, and the drift from the trend shaded orange (warmer) or blue (cooler).
- The Brightness, Camera motion, Exposure ramp and Speed curve graphs run over kept frames, like the timeline: frames cut with the Trim tools are skipped and each cut shows as an Amber line.
- The Exposure ramp graph shows the playhead as soon as the tool opens, not only after the frame changes.
- Exposure ramp nodes: double-click the Exposure ramp graph to add a node, drag it to brighten or darken the ramp there. Projects now save as format 23; older builds cannot read them.
- Each Inspector row ends with a smaller on/off switch and a Reset button that returns that correction to its defaults on the current clip, as one undo step.
- Stabilize shows its camera-motion analysis as a progress bar, like Deflicker. Exposure ramp, Colour drift and Denoise show proxy and effect-frame building in their own rows.
- Colour drift has its own graph: measured red/blue balance and the corrected trend, with nodes to warm or cool the trend at any frame. Projects now save as format 24; older builds cannot read them.
- Node controls (add, delete, node type, frame and speed) sit in a toolbar above each graph, as in Stabilize: Speed curve, Exposure ramp, Colour drift and Camera motion.
- Tool progress bars in the Inspector draw their blue fill (they showed only the grey trough). Spots and Stabilize also show proxy building in their rows, and Stabilize's analysis no longer waits behind the still preview.
- Level no longer fails the render when its horizon line lies outside a crop drawn later: rotation uses only the angle. Perspective edges outside the crop still need redrawing.

## 0.6.0 (pre-release, 17 December 2026)

- Reorganised the window into Media · Edit · Deliver pages with a tool rail, a stacked Inspector, viewer modes and a restyled timeline with markers and snapping.
- Added the clean-up tools: Exposure ramp, Colour drift, Spots, Stabilize and Denoise, next to Deflicker.
- Added Transform (position, zoom, rotation, flip) with per-piece overrides.
- Added the Editor-ready check on the Deliver page.
- The Output viewer shows the finished picture from frames rendered in the background into a bounded cache.
- Hardware roles: CPU always; Intel iGPU decodes previews through VA-API; NVIDIA runs effects and exports. Budgets are computed per machine; `--diagnose` prints a sanitized hardware report.
- Faster editing: a long-lived preview worker, display-ready 8-bit stills, and interactive decoding that pre-empts background builds.
- Projects now save as format 21; older builds cannot read them.
- Renamed the application ID to `io.github.reelmesh.TimelapseMaker` and the repository to `reelmesh/Timelapse-Maker`.
- Continuous integration runs on Linux only.

## 0.5.1

- Prevented selected sequences from overwriting each other's output files.
- Fixed constant and curved retiming so slow renders keep the requested duration and frame count.
- Hardened render cancellation, worker failures, preset/project validation, and atomic JSON saves.
- Bounded FFmpeg logs and preview-cache growth, with rollback-safe preview replacement.
- Restored complete preset state and migrated portable settings from legacy PyQt presets.
- Removed the retired PyQt implementation after GTK source acceptance.
- Rebuilt and validated the Flatpak bundle as `TimelapseMaker-0.5.1.flatpak`.

## 0.5.0

- Ported the app toward GTK 4/libadwaita.
- Added `timelapse_maker/` package with split engine, runner, monitoring, presets, and app shell.
- Added sequence detection tests for numeric filenames, multiple sequences, and gaps.
- Added FFmpeg runner tests for progress parsing, completion, stderr failures, and cancellation.
- Added Meson, desktop metadata, AppStream metadata, GSettings schema, install icon, and Flatpak manifest.
- Added `TimelapseMaker-0.5.0.flatpak` bundle.
- Updated README and project docs for source, Flatpak, packaging, and troubleshooting workflows.

## 0.4.x

- PyQt application used before the GTK 4 migration.
