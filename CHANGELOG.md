# Changelog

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
