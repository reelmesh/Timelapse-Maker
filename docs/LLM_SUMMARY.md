# Timelapse Maker LLM Summary

## One-Line Overview

Timelapse Maker is a Python GTK 4/libadwaita desktop app that scans numbered image sequences, builds proxy previews, and renders timelapse videos through FFmpeg.

## Current State

- App name: `Timelapse Maker`
- App ID: `io.github.reelmesh.PyTimelapseMaker`
- Version target: `0.5.1`
- Packaging target: Flatpak on GNOME Platform 50
- Main code path: `timelapse_maker/`
- Retired PyQt source removed; legacy JSON preset import retained
- Tracked 0.5.1 Flatpak is built from the accepted source and validated inside the sandbox

## What Is Implemented

- Sequence scanning from folders and direct child folders
- Project files using `.tlmaker`
- Undo/redo for project state
- Missing-path detection and relinking
- GTK 4/libadwaita UI shell
- Preview canvas that no longer resizes per frame
- Manual proxy-preview build and playback with a fixed built-in profile
- Crop controls, default-off
- Retime toggle and saved curve state
- CPU/memory/GPU metering
- Render progress, logs, and cancellation
- JSON presets
- Flatpak packaging and bundle creation

## User Workflow Today

1. Choose input and output folders.
2. Click `Scan`.
3. Use the sequence checklist to select what to render.
4. Use `Build Preview` to generate scaled proxy frames when smoother scrubbing is needed.
5. Adjust codec, FPS, scaling, crop, and retime settings.
6. Click `Render Selected`.

## Project State

The project file stores document state, not media payloads.

Stored:
- input/output folder references
- selected sequence references
- render settings
- crop state
- retime toggle, speed, and curve preset

Not stored:
- image files
- video files
- generated proxy media

## Roadmap Status

### Done

- GTK/libadwaita port
- Project file backbone
- Undo/redo
- Preview canvas stability
- Proxy preview generation
- Basic resource monitoring
- Packaging docs and Flatpak bundle

### Planned

- Input/output preview switching and zoom-to-fit
- Visual crop editor with custom and social-format presets
- Headless CLI, followed by end-to-end MCP automation

See the [workflow roadmap](WORKFLOW_ROADMAP.md) for scope and acceptance criteria.

## Current Design Direction

- Keep the project-file workflow
- Keep proxy preview on disk, not in project files
- Keep final render from the original sequence
- Prefer CPU FFmpeg proxy generation before GPU work
- Keep defaults conservative: original resolution unless the user asks otherwise

## Relevant Files

- `timelapse_maker/app.py`
- `timelapse_maker/engine.py`
- `timelapse_maker/project.py`
- `timelapse_maker/proxy.py`
- `docs/WORKFLOW_ROADMAP.md`
- `docs/ARCHITECTURE.md`
- `docs/USER_GUIDE.md`
- `docs/PACKAGING.md`
