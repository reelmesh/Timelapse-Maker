# Workflow Roadmap

This roadmap updates Timelapse Maker from a one-shot render form into a project-based desktop editor.

## Planned Order

1. **Preview workspace.** Add input/output switching and zoom-to-fit.
2. **Visual crop editing.** Build on the preview canvas with an editable crop box, saved custom presets, and social-format presets.
3. **Headless CLI.** Make the project-to-render workflow usable from a terminal and scripts.
4. **MCP automation.** Give agents end-to-end control through the same project and render operations.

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
   - Enable a retime toggle before selecting a tested curve preset.
   - Show the selected output-to-source time map in a simple graph.
   - Store the toggle, speed, and curve preset in the project file.
   - Apply the same time map to FFmpeg renders and transcoded previews.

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
   - Preferences manage app behavior: last folders, hardware-meter preference, and other app-level toggles.
   - Projects manage creative/job choices: inputs, outputs, selected sequences, codec, crop, retime, render settings.

## Open Questions

1. Should a project file reference one input root with many detected sequences, or allow multiple independent input roots?
2. Should missing paths be relinked one at a time, or should choosing a new root auto-repair all matching sequence folders underneath it?
3. For preview playback, is a generated proxy acceptable, or must the app decode the full-resolution image sequence directly?
4. Which social destinations should get named crop presets first?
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

Status: source-frame playback and generated proxy previews are implemented.

- Add a source/output switch once a render exists.
- Add zoom and fit controls that preserve framing during playback and scrubbing.
- Keep generated preview assets outside the project file.

### Phase 4: Crop And Visual Operations

Status: numeric crop controls are implemented. The visual editor and presets are planned after canvas zoom and fit.

- Add a dedicated Crop area. Draw a crop box on the preview, drag it to reframe, and resize it using edge and corner handles. Keep numeric fields for precise adjustments.
- Support freeform and locked aspect ratios. Offer social-ready starting presets such as 9:16 vertical, 1:1 square, 4:5 portrait, and 16:9 landscape. Let users reposition the box after applying a preset and save their own presets.
- Keep the crop rectangle in source-image coordinates so zoom and fit never change the saved crop. Apply the same crop to the preview and final render. Crop stays off by default, and export resolution remains a separate choice.

### Phase 5: Retime Graph

Status: implemented.

- Add retime toggle and graph widget.
- Store speed and the selected curve preset in project state.
- Provide constant, ease-in, ease-out, ease-in/out, and bullet-time maps.
- Apply the selected time map in FFmpeg before output-FPS conversion.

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
- Expand only the preferences that stay useful after real-world testing.

### Phase 8: CLI And MCP Automation

Status: planned. Start with a headless command-line interface (CLI), then expose the same project and render operations through MCP.

#### CLI

- Scan folders and list sequences, inspect `.tlmaker` projects, and render a saved project or an image sequence directly. Allow overrides for output folder, preset, codec, FPS, crop, and retime.
- Support terminal use and scripting with readable progress, optional JSON results, meaningful exit codes, and Ctrl+C cancellation. Report output paths and require explicit permission to overwrite existing files.
- Keep the existing desktop launch behavior. Make CLI commands usable without a display.

#### MCP

- Let agents create, open, inspect, edit, and save projects, scan and select sequences, and manage render and crop presets.
- Let agents set output paths, codecs, quality, scaling, crop, and retime, then build previews and start or cancel batch renders.
- Expose job status, progress, logs, errors, and output paths so an agent can verify results and handle failures.
- Use the same project, validation, preview, and render logic as the desktop app. Start with local operation and scope file access to approved folders. Require explicit authorization for overwriting outputs.

## Acceptance Criteria

- A user can save a project, close the app, reopen it, and recover paths/settings/selected sequences.
- A project file remains small JSON and contains no image/video bytes.
- Loading a project with stale paths clearly asks for repair.
- Undo/redo changes project settings before rendering.
- Blank resolution fields render at input resolution.
- Preview, crop, retime, meters, and preferences have clear toggles or default-off states where appropriate.
- A user can draw and resize a custom crop, apply a social preset, and reopen the project with the same framing. The preview and export use the same crop.
- A script can scan a folder and render a saved project without a display, read the resulting output paths as JSON, and distinguish success, failure, and cancellation by exit status.
- An MCP client can scan a sequence, apply crop and render settings, save the project, run a render, and retrieve its output path without GUI interaction. It can also cancel a running job and observe the result.
