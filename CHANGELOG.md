# Changelog

## 0.5.0

- Ported the app toward GTK 4/libadwaita.
- Added `timelapse_maker/` package with split engine, runner, monitoring, presets, and app shell.
- Added sequence detection tests for numeric filenames, multiple sequences, and gaps.
- Added FFmpeg runner tests for progress parsing, completion, stderr failures, and cancellation.
- Added Meson, desktop metadata, AppStream metadata, GSettings schema, install icon, and Flatpak manifest.
- Added `TimelapseMaker-0.5.0.flatpak` bundle.
- Updated README and project docs for source, Flatpak, packaging, and troubleshooting workflows.
- Removed the retired PyQt implementation after current GTK source acceptance.
- The tracked `TimelapseMaker-0.5.0.flatpak` predates the latest source fixes and must be rebuilt for an updated release.

## 0.4.x

- PyQt application used before the GTK 4 migration.
