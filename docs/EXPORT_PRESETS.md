# Export presets — 28 November 2026

This slice connects the saved-preset workflow from the later approved `export-review/export.html` study. It does not complete the surrounding Export screen or change the final-stage playback policy.

## Behavior

- Built-in **ProRes master**: original output size, 24 fps, ProRes 422 HQ MOV with 10-bit 4:2:2 output.
- Built-in **MP4 for sharing**: H.264 MP4, 1920-pixel width preserving the crop aspect ratio, 24 fps, CRF 20 and the existing medium encoder preset.
- Compact list-icon selector, separated Built-in/Saved sections, scrolling saved list, modified-state label, Save As and explicit Update.
- Remove affects only the saved file; Undo restores the most recent removal in the current window. Built-ins are protected. Save As and Undo publish atomically without replacing an existing file; conflicts remain visible errors. Update uses atomic replacement. Failed writes preserve the previous preset.
- Only codec, CRF, scale/custom dimensions and output FPS apply. Project paths, names, selections, crops and each sequence's trim/hold, retime and Deflicker remain intact. Applying a preset is one project history operation. Projects persist the actual settings, not a dependency on a preset file.
- Legacy full-settings JSON files remain readable and are not rewritten by loading. Export applies only their delivery fields. New saved files contain only delivery fields. Updating a legacy file explicitly replaces it with the export-only form.
- Presets outside the GUI's supported 1–120 output-fps range fail before changing the project, avoiding silent spin-control clamping.

## Visual comparison

The real GTK walkthrough verifies the preset row above the codec controls and the approved list icon instead of a downward arrow. It exercises built-in selection, modified labels, saved menu entries, Save As/Update, removal, Undo and a conflicting restoration, then saves and reopens a two-sequence project with distinct edits.

The rest of Export still uses the earlier vertical layout. The approved two-column delivery composition, planned-file summary, remaining format/profile controls and expandable log presentation remain pending. The existing codec/scale dropdowns also remain older widgets. This slice is not a claim of full-screen visual acceptance.

## Scope and safeguards

Only `app.py`, `presets.py` and `_storage.py` change in the installed payload. The shared atomic writer retains its previous default replacement behavior; the new no-replace option supports Save As and Undo. Renderer, private libraries, color/precision, CUDA processing, preview/export admission and all memory limits are unchanged.

The qualification uses tiny generated images and isolated config/cache directories. It does not access the supplied full-resolution photo catalog or repeat the earlier heavy export/soak benchmarks. Tests run with the existing 1280 MiB MemoryHigh, 2048 MiB hard cap, zero swap, 1536 MiB early stop and host-memory/VRAM/AC/disk/deadline guards. No intentional OOM probes, release or remote push are included.

## Qualification and installation

The final candidate and installed foundation build each passed **125 checks**, including the actual GTK walkthrough. These are repeated checks, not 250 distinct tests. Installed checks completed in **20.65 seconds**. Peak charged memory was **271.20 MiB** for the final candidate and **291.34 MiB** for the installed check run. Neither run recorded swap, soft/hard limit, OOM or guard-stop events. Existing GTK/asyncio deprecation warnings remain.

All **33 tracked installed payload hashes** were verified; only the three Python modules above differ. Cleanup found no native render workers or temporary preview jobs. Global GPU usage returned to **4 MiB**. Installed foundation commit: `c14a9cabfda7ff865f5a366a2607e0ee2b5ea9b59e742377665931e13d6810a5`.

The [validation record](../benchmarks/engine/export-presets-validation-2026-11-28.json) contains hashes, guards, limits and test results. Raw launchers and reports are retained in ignored `build-native-foundation/export-presets/`. The first GTK attempt required correcting the test's traversal of GTK's automatic viewport wrapper; final runs passed.

![Actual installed Export preset controls](design/implemented-export-presets-2026-11-28.png)

Follow-up: [Export layout](EXPORT_LAYOUT.md) replaces the earlier vertical composition with the reviewed delivery layout. The visual-layout limitations above describe this preset-only slice at its original checkpoint.
