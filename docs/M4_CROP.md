# M4 crop ratio locks and saved presets — 28 November 2026

This is the first M4 framing slice. The user authorized proceeding with M4 while retaining the [M3 format/storage/session limitations](M3_FORMAT_STORAGE_SESSION.md). It does not close the whole M3 or M4 gate and does not install or publish a new build.

## Shared behavior

`Crop` and `RenderSettings` now retain `crop_ratio`, either `null` (free) or a reduced pair of positive integers. Project schema **10** stores the lock per clip and in defaults. Versions 1–9 migrate to free crops; existing clip IDs, source identity, timing, inclusion/order and offline edits survive. Older installed builds cannot read new saves; retain older project originals with Save As when needed.

Coordinates remain original stored-raster pixels, before scaling and without EXIF auto-rotation. A lock changes editing constraints, not native pixel processing. Bypass and unlocking retain the stored rectangle. Source Fit, zoom and pan change only viewing. A completed drag, preset application or numeric submission is one project edit with Undo/Redo.

Ratio dimensions round to the nearest source pixel rather than jumping in whole-ratio units. For example a 16:9 width of 101 produces 101×57. Validation allows at most half a pixel on the derived axis (`2 * abs(width * rh - height * rw) <= max(rw, rh)`). Drawing and all eight resize handles preserve anchors and clamp to source bounds; edge handles preserve the opposite edge and perpendicular center, with at most one pixel of centering roundoff. Movement preserves size.

Explicit numeric edits retain the requested coordinates across GUI, CLI and MCP, including offline edits. Editing one locked dimension derives the other. Supplying both dimensions requires a consistent shape. Numeric edits do not silently clamp; an out-of-source crop is rejected by GUI source-aware save and native validation/export. The GUI retains the prior valid rectangle while text is incomplete, commits on Enter/focus leave, and resolves pending edits before Save, closing, switching clips or export. Invalid numeric submissions restore the prior crop and report an error.

The four built-ins are Square 1:1, Vertical 9:16, Portrait 4:5 and Widescreen 16:9. Selecting one keeps the previous centered, exact-ratio **even-dimension** fitting policy, now enabling its lock. This discrete choice preserves compatibility with default H.264 output; too-small sources are rejected. Subsequent manual locked edits use nearest-pixel rounding and may produce odd dimensions. Existing codec preflight still applies; choose compatible output dimensions or a compatible codec.

## Saved crop snapshots

The Framing panel follows the approved Crop design: one selector with Built-in and Saved sections, Draw crop, Lock ratio, numeric bounds and inline Save/Update controls. Removing a personal preset exposes Undo. Selecting Free crop unlocks without clearing bounds. Long names are abbreviated visually and remain available in tooltips.

A saved preset contains a complete enabled crop rectangle and its optional ratio lock, not an export preset or a link from a project. Application copies that snapshot as one history edit. Removing/updating the library entry never changes an applied crop. Saved coordinates are exact; applying to a smaller source fails atomically rather than rescaling. Saving/applying uses decoded dimensions already held by the GUI, or bounded first-frame metadata for headless operations. These operations require an available source; ordinary semantic project edits remain offline-capable.

The library is `$XDG_CONFIG_HOME/timelapse-maker/crop-presets` (default `~/.config/timelapse-maker/crop-presets`). It is created only on a write. Files are strict version-1 JSON containing `version`, `name` and the complete `crop` object. Limits are 256 presets, 8 KiB per file and 1–64 characters per name. Names accept letters/numbers, spaces, dots, underscores and hyphens; built-in names, path traversal and case-only duplicates are rejected. Symlinks and non-regular preset files are rejected; nonblocking reads prevent FIFOs from hanging the interface.

Writes use atomic publication. Nonblocking directory locks serialize cooperating Linux writers across name/count checks, writes and removals; contention returns a retry error without freezing the GUI. This is not a guarantee against unrelated writers that ignore the lock or hostile directory replacement, and is not cross-platform locking qualification. Removal returns a validated receipt; restoration never overwrites a later file with that name. A failed GUI restore keeps its Undo receipt.

All adapters use `framing.py`, the project models and `crop_presets.py` operations. [CLI commands](CLI.md#crop-ratio-locks-and-personal-presets) and [MCP tools](MCP.md#crop-ratio-locks-and-personal-presets) expose the same snapshots, conflicts and revision semantics. MCP checks source and library scopes independently, including a default library outside configured roots; denial happens before directory creation. Built-in application needs readable source access, not library access.

## Validation and remaining scope

**324 focused checks and ten distinct guarded GUI/media/protocol checks pass.** Coverage includes schema migration, eight handles and numeric rounding, unchanged-field focus, pending numeric Save/canvas edits, source-coordinate invariance, offline history, preset conflicts/scopes, exact source-array RGB16 crop pixels, and six separate/combined exports across GUI callbacks, CLI and real MCP. Normal, compact and maximized real-photo views, inline controls and native popovers were captured and inspected against the approved Crop composition. The highest guarded charged peak was **323.14 MiB**, with no swap, memory-limit/OOM event or safeguard stop.

Initial test-helper and stale-widget failures, and the popup-width issue found by visual inspection, are retained with their successful follow-ups. No repeated test runs are added to the distinct-check count. GTK deprecation warnings remain; no broad intentional memory-failure suite was run.

Qualification results and artifact provenance are recorded in `benchmarks/engine/m4-crop-validation-2026-11-28.json`. The native orientation candidate and installed Flatpak remain unchanged. The new Python source and schema are not installed.

Pan & Zoom, Straighten/perspective/Flip, Warp and Lens Correction remain in the approved M4 order. User visual acceptance is still open. M3 limitations remain: camera-native alternate formats, physical removable/network storage, multi-hour retention and sustained playback cadence, unsupported BigTIFF pixel decode, the misleading malformed-dimension native diagnostic, and legacy offline sources without identity baselines. This slice does not repeat unchanged long soaks or claim GPU/other-OS qualification.
