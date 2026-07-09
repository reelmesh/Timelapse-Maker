# Workflow Roadmap

This roadmap updates Timelapse Maker from a one-shot render form into a project-based desktop editor.

## Product Goals

1. Projects are the main unit of work.
   - Create an empty project when the app starts.
   - Save and open `.tlmaker` project files.
   - Store settings, folder references, selected sequences, crop/retime choices, and preferences that belong to the job.
   - Do not store image or video payloads in the project file.
   - When paths are missing, ask the user to relink them instead of failing silently.

2. Visual work happens in an input/output preview area.
   - Show the input sequence or rendered output in a playable canvas.
   - Keep transport controls near the canvas: play/pause, scrub, frame step, zoom, fit, input/output toggle.
   - Put crop and visually-driven operations directly over or beside the preview.
   - Default crop behavior keeps input resolution unless the user explicitly enables a crop/output transform.

3. Retime is an optional graph.
   - Keep timelapse speed constant by default.
   - Add a retime toggle before exposing curve editing.
   - Use a simple graph with time on X and speed multiplier on Y.
   - Store curve points in the project file.
   - Convert the curve into FFmpeg filter planning only after the UI behavior is settled.

4. Resource feedback is visible while rendering.
   - Show CPU, memory, and GPU readings before and during render.
   - Keep the existing frame-progress bar and log.
   - Add peak/current resource readings to the render status area.
   - Avoid blocking render progress when GPU metering is unavailable.

5. Defaults are explicit and conservative.
   - Input resolution is the baseline.
   - Blank output width/height means original input size.
   - Transform controls are disabled until toggled on.
   - Presets and projects should preserve blank/default states instead of writing fake dimensions.

6. Preferences are separate from project settings.
   - Preferences manage app behavior: theme, last folders, hardware-meter preference, preview cache size, FFmpeg path override.
   - Projects manage creative/job choices: inputs, outputs, selected sequences, codec, crop, retime, render settings.

## Open Questions

1. Should a project file reference one input root with many detected sequences, or allow multiple independent input roots?
2. Should missing paths be relinked one at a time, or should choosing a new root auto-repair all matching sequence folders underneath it?
3. For preview playback, is a generated proxy acceptable, or must the app decode the full-resolution image sequence directly?
4. Should crop be destructive to the render output only, or also affect generated preview proxies?
5. Should retime export as variable frame timing, frame blending, frame dropping/duplication, or a simpler speed-ramp approximation first?
6. Which GPU vendors matter for metering beyond the current NVIDIA path: AMD, Intel, or Flatpak portal-only?

## UI Structure

Use a workbench layout rather than a wizard.

- Header bar: New, Open, Save, Undo, Redo, Preferences, About.
- Left rail: project paths, scan, sequence list, render settings, toggles for crop and retime.
- Center: playable input/output preview canvas with transport controls.
- Right or bottom inspector: crop fields, retime graph, selected-sequence details, render status.
- Bottom panel: progress, resource meters, and FFmpeg log.

Avoid hiding primary operations in modal dialogs. Use dialogs only for file choosing, preferences, and path repair.

## Implementation Phases

### Phase 1: Project Backbone

Status: minimal slice implemented.

- Add `.tlmaker` JSON project model.
- Save/load input folder, output folder, render settings, selected sequence references, and retime placeholders.
- Add undo/redo history for project state.
- Make custom width/height blankable so original resolution is the real default.
- Detect missing referenced paths after load.

### Phase 2: Project-Aware UI

Status: minimal slice implemented.

- Add unsaved-change indication.
- Add path repair flow for missing folders.
- Restore selected sequences after scanning.
- Split project state from temporary render state.
- Add small self-checks for project open/save behavior.

### Phase 3: Preview Canvas

Status: minimal slice implemented.

- Add a preview service that can extract representative frames through FFmpeg.
- Show input preview first.
- Add output preview after a render exists.
- Add playback controls only after still-frame preview is reliable.
- Keep generated preview assets outside the project file.

### Phase 4: Crop And Visual Operations

Status: minimal slice implemented.

- Add crop toggle.
- Draw crop rectangle on the preview.
- Store crop rectangle in project settings.
- Add FFmpeg crop filter before scale/format filters.
- Preserve input resolution by default; cropping changes content bounds only when enabled.

### Phase 5: Retime Graph

Status: minimal slice implemented for project/UI state; FFmpeg planning deferred.

- Add retime toggle and graph widget.
- Store graph points in project state.
- Start with constant speed and linear point interpolation.
- Add FFmpeg planning once the retime model is testable.

### Phase 6: Resource Metering

Status: minimal slice implemented.

- Promote current CPU/memory/GPU label into persistent meters.
- Track current and peak values during renders.
- Include unavailable states without noisy errors.
- Add Flatpak-friendly fallbacks where direct tools are unavailable.

### Phase 7: Preferences

Status: minimal slice implemented.

- Add preferences window.
- Store UI preferences in GSettings.
- Keep project defaults and app defaults separate.
- Add FFmpeg path override only if bundled FFmpeg cannot cover developer workflows.

## Acceptance Criteria

- A user can save a project, close the app, reopen it, and recover paths/settings/selected sequences.
- A project file remains small JSON and contains no image/video bytes.
- Loading a project with stale paths clearly asks for repair.
- Undo/redo changes project settings before rendering.
- Blank resolution fields render at input resolution.
- Preview, crop, retime, meters, and preferences have clear toggles or default-off states where appropriate.
