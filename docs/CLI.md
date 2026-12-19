# Headless CLI

Run `python -m timelapse_maker --help` from the source checkout, or use `timelapse-maker` after installing a build containing this slice. The foundation/default build does not include these commands. The separately installed M6 qualification branch does; see [installed runtime/bridge](M6_RUNTIME_BRIDGE.md). No arguments still open the desktop application. Commands and help do not import GTK or require a display.

The initial commands use the same project sessions, validators, sequence scanner and export operation as the desktop. JSON patches now validate atomically and produce one undo step through the shared edit operation. They do not bypass the native renderer's memory/device safeguards. Native rendering still requires the documented renderer and dependency environment; the source checkout alone does not install them.

```sh
python -m timelapse_maker scan /path/to/photos --json
python -m timelapse_maker create job.tlmaker --input /path/to/photos --output /path/to/videos --json
python -m timelapse_maker inspect job.tlmaker --json
python -m timelapse_maker edit job.tlmaker --patch edit.json --json
python -m timelapse_maker validate job.tlmaker --json
python -m timelapse_maker render job.tlmaker --json
```

`create` imports and selects detected sequences; omit `--input` for an empty project. Separate files remain the default. Existing project files are rejected unless `create --overwrite` is explicit. `edit` updates the opened file only if it has not changed on disk since opening. Cooperating local Linux writers share a file lock; an unrelated editor that ignores that lock can still race a replacement. Reopen a conflicting project instead of silently replacing newer work.

`inspect` scans referenced folders and includes offline references. Its `clips` array contains a persisted UUID for each project clip, a complete `reference` object, inclusion/view state and available frame count. Use the saved ID for edits across CLI invocations, a complete reference object, or a displayed **1-based** index from the unchanged registry. Indices refer to the list before the edit, not the new export order. Session IDs and revisions remain invocation-local. Legacy schemas 1–7 receive IDs on load; save the current schema before relying on those IDs across invocations. Schema-8 UUIDs and schema-9 source identity are preserved in current saves, together with crop ratio locks and per-clip geometry. Discovery of new clips must also be saved to make their IDs durable. A running GUI connection remains pending. See [schema compatibility](SHARED_OPERATIONS.md#schema-8-identity-continuation--28-november-2026).

An edit file is a JSON object. Use `--patch -` to read it from stdin. Unknown keys and invalid values fail without saving any part of the edit.

```json
{
  "clip": 1,
  "crop": {
    "crop_enabled": true,
    "crop_x": 100,
    "crop_y": 100,
    "crop_width": 1080,
    "crop_height": 1920
  },
  "timing": {"trim_start": 12, "trim_end": 99, "hold_seconds": 1.0},
  "view": 1,
  "select": [2, 1],
  "combine_sequences": true,
  "settings": {"output_fps": 24, "codec_id": "h264_mp4"},
  "output_folder": "/path/to/videos"
}
```

- `clip` chooses the target of partial `crop`, `timing`, `pan_zoom`, `straighten`, `transform`, `warp` and `lens` edits. Omitted fields retain their effective value. Crop coordinates are stored source pixels, before scaling; EXIF tags do not rotate/flip them (see [orientation policy](SHARED_OPERATIONS.md#stored-raster-orientation-parity--28-november-2026)). Trim endpoints are inclusive and zero-based.
- Mid-clip cuts: `timing` also accepts `trim_cuts` (sorted, separate `[start, end)` source ranges removed between the trim endpoints) and `trim_splits` (source frames that start a new piece without removing anything). Moving only `trim_start`/`trim_end` refits existing cuts and splits. Instead of fields, `timing` may hold exactly one action on an online clip: `{"split": F}`, `{"remove_piece": F}` (removing the first or last piece moves In/Out instead), `{"restore_cut": F}` (the cut containing or ending at F; its edges remain as splits) `{"clear_cuts": true}`, `{"ripple": {"boundary": B, "side": "in"|"out", "delta": D}}`, `{"roll": {"boundary": B, "delta": D}}`, `{"slip": {"piece": P, "delta": D}}` or `{"slide": {"piece": P, "delta": D}}`. `F` is a zero-based source frame. Edit points `B` of a clip with n pieces are 0 (the In edge), n (the Out edge) and 1..n-1 (the cut or split between two pieces). Ripple moves one side of an edit point and changes the clip's length: point 0 takes only `"in"` (In, which may also move earlier into unused frames), point n only `"out"` (Out); at an inner point `"out"` moves the end of the left piece (only into the cut; reaching its far side leaves a split) and `"in"` the start of the right piece. Roll shifts an inner cut or split by D frames and keeps the length. Pieces `P` are numbered 0..n-1. Slip keeps piece P in place but shows the source frames D later (or earlier): the cuts or splits on either side shrink or grow (an empty one opens only when the shift removes more frames), and for the first or last piece In or Out moves instead. Slide moves an inner piece P along the timeline: the previous piece ends D frames later and the next starts D frames later, so one neighbour gains what the other loses; the first and last pieces cannot slide. Both keep the length. Each piece keeps at least one frame, and D is clamped to the nearest valid value instead of failing. The MCP `project_edit` patch is identical.
- Markers: `{"clip": C, "markers": A}` edits a clip's markers, where `A` is exactly one action: `{"add": [F, ...]}`, `{"remove": [F, ...]}`, `{"set": [F, ...]}` or `{"clear": true}`. `F` is a zero-based source frame, so a marker stays on its picture when the clip is trimmed or cut. `add` and `set` need the clip online and reject frames outside `0..frame_count-1`; frames are stored sorted without duplicates, and removing absent frames is a no-op. Markers are saved with the project (format 19; older files load without markers), are undoable, and do not affect rendering. `inspect` lists each clip's `markers`. The MCP `project_edit` patch is identical.
- `select` replaces inclusion and export order. `[]` deselects all clips; saved per-clip edits are retained. `view` changes the active clip independently, or accepts `null`.
- `combine_sequences` controls separate/combined mode. Export inherits this project setting.
- Clean-up tools also live in `timing`: `deflicker_*`, `ramp_enabled`, `ramp_window`, `ramp_nodes` (`[[source_frame, delta_ev], ...]` sorted by frame, \|delta\| ≤ 4), `color_drift_enabled`, `color_drift_strength`, `color_drift_window`, `color_drift_nodes` (`[[source_frame, delta_stops], ...]`, red−blue, \|delta\| ≤ 2), `spots_enabled`, `spots` (`[[x, y, radius], ...]` in source pixels, at most 512), `stabilize_enabled`, `stabilize_smoothing` (0 = Lock, else an odd window), `stabilize_region`, `stabilize_fill`, `stabilize_nodes` (`[[source_frame, axis, delta], ...]`, axis 0 = X, 1 = Y, sorted by axis then frame), `denoise_enabled`, `denoise_frames` (3, 5 or 7) and `denoise_strength`. See [CLEANUP_TOOLS.md](CLEANUP_TOOLS.md).
- `settings` updates project defaults using existing `RenderSettings` fields. Per-clip framing/timing overrides take precedence; use the corresponding clip edit to change them.
- Clip selectors accept a saved clip ID, an integer index or the complete `reference` object from inspection. Partial references, booleans, invented clips and duplicate selected clips fail.

`validate` runs the same source/path/overwrite checks and native first-frame/encoder/output-contract preflight used by rendering, then stops before Deflicker analysis or media publication. It requires the native renderer. It accepts `--output`, `--overwrite` and `--cache-dir` with the same meanings as render; overwrite only permits checking an existing destination and does not replace it. Validation never saves project changes. It can create destination/cache folders and temporary manifests, which are cleaned up; empty destination/cache folders may remain.

Successful validation says **Native preflight passed** and reports `planned` paths with an empty `completed` list. The `unchecked` result explicitly lists full-source decoding, Deflicker analysis/reference-area bounds and final output writability/free space. A successful preflight is not a guarantee the whole render can finish; final rendering repeats the checks against its own snapshot. Progress, Ctrl+C and exit codes match render. See [scope and conventions](SHARED_OPERATIONS.md#standalone-native-preflight-and-m2-conventions--28-november-2026).

`render --output /new/folder` overrides the destination for that invocation without changing the project. Existing videos are rejected unless `render --overwrite` is explicit. Output publication remains atomic, so failed/cancelled work retains previous files. `--cache-dir` changes the export-analysis scratch location; by default it is under `$XDG_CACHE_HOME/timelapse-maker/export-analysis` (or `~/.cache`). Ctrl+C cancels the runner and waits for cleanup.

`--json` may appear before or after the command. Results go to stdout; progress events and renderer logs go to stderr. Renderer logs are plain text, while progress events are JSON when requested. Render results include `success`, `planned`, `completed`, `failed`, `cancelled`, `message` and `unchecked`; a failed batch can still report completed earlier files. Errors contain an `error` object with `type` and `message`. Exit codes are 0 for success, 1 for operation/validation/conflict failure, 2 for command-line usage errors and 130 for cancellation.

The CLI now also provides `relink-review` and `relink` using saved identity and explicit verified choices; see [verified relinking](VERIFIED_RELINK.md#shared-cli-and-mcp-operations). Review never saves; apply rechecks the report and saves atomically. To record identity for online legacy sources before moving them, edit with an empty `{}` patch and retain an older-format original if needed.

Crop preset management is now available below. Export-preset management, future framing tools and GUI attachment remain pending. The [MCP subcommand](MCP.md) now exposes long-lived sessions and frame inspection. Cropped export requires the native renderer so bounds are checked rather than silently clamped by the legacy FFmpeg path; headless editing does not decode images merely to inspect a project.


## File metadata and source-pixel inspection

```sh
python -m timelapse_maker frame-inspect job.tlmaker --clip CLIP_UUID --source-index 0 --json
python -m timelapse_maker frame-preview job.tlmaker --clip CLIP_UUID --output preview.png --json
python -m timelapse_maker frame-preview job.tlmaker --clip CLIP_UUID --source --region 100 200 640 480 --output detail.png --json
```

`frame-inspect` reads one source frame's bounded headers through the same operation as the GUI and MCP. The index is zero-based in the original sequence, independent of trimming, viewing and inclusion. It reports detected type, bytes, dimensions and available color/capture/type-specific fields; absent fields are omitted. Multipage, MPO and animation counts describe metadata, not editing support. Header reads are limited to 2 MiB and 4,096 records; malformed or oversized metadata fails explicitly without decoding pixels.

`frame-preview` uses the existing native RGB48 operation. `--output-frame` is zero-based in the edited time map. The default output view includes current crop, scale and exposure corrections; `--source` inspects the mapped stored source. `--region X Y WIDTH HEIGHT` requires source view, nonnegative source coordinates and dimensions 2–1152 pixels. Region pixels are not downsampled; native bounds validation rejects out-of-frame regions. Without a region, the preview fits within 1152 pixels. PNG publication is atomic; `--overwrite` is required to replace an existing preview. Project files and registered source frames cannot be preview destinations. These commands do not save edits. Ctrl+C exits 130 and preserves previous output.

See [M3 inspection and workspace evidence](M3_WORKSPACE.md) for qualification and remaining limits.

## Crop ratio locks and personal presets

Schema 10 adds `crop_ratio: [16, 9]` (or `null` for Free) to a crop edit. Ratios normalize to reduced integer pairs. One changed dimension derives its counterpart to the nearest source pixel; both explicit dimensions must agree with the lock. Numeric coordinates are retained exactly, including offline edits; native validation/export rejects an out-of-source rectangle. Gestures in the GUI clamp to source bounds. See [the crop contract and precision policy](M4_CROP.md).

```sh
python -m timelapse_maker crop-preset-list --json
python -m timelapse_maker crop-preset-apply job.tlmaker --clip CLIP_UUID --name 'Vertical · 9:16' --json
python -m timelapse_maker crop-preset-save job.tlmaker --clip CLIP_UUID --name 'Studio portrait' --json
python -m timelapse_maker crop-preset-apply job.tlmaker --clip CLIP_UUID --name 'Studio portrait' --json
python -m timelapse_maker crop-preset-remove --name 'Studio portrait' > removed-crop.json
python -m timelapse_maker crop-preset-restore --record removed-crop.json --json
```

All five commands accept `--preset-dir DIRECTORY`; the default is the application config library. List includes four built-ins plus saved snapshots and never creates a directory. Apply changes and atomically saves the project; Save writes only the library and accepts `--overwrite` explicitly. Save/Apply require readable source metadata and reject saved bounds that do not fit. They preserve timing, delivery settings, inclusion/order and clip IDs. Removal always prints its JSON Undo receipt, even without `--json`; keep that receipt to restore. Restore refuses to overwrite a newer preset. Removing a library entry leaves applied project framing intact. Busy cooperating writers return a retry error; linked/non-regular preset files are rejected.

## Pan & Zoom

Schema 11 adds a separate per-clip `pan_zoom` edit. For example, in an 800×600 source or matching Crop domain:

```json
{"clip":"CLIP_UUID","pan_zoom":{"pan_zoom_enabled":true,"pan_zoom_start":[0,0,800,600],"pan_zoom_end":[200,150,400,300],"pan_zoom_motion":"ease_in_out"}}
```

Pass this JSON through the existing `edit --patch` command. Partial fields preserve other values; `{"clip":"CLIP_UUID","pan_zoom":{"swap":true}}` swaps endpoints as one edit and cannot be mixed with other motion fields. Bypass with `pan_zoom_enabled:false` retains both boxes. Motion is `linear` or `ease_in_out`. These are source-pixel rectangles inside the effective Crop, sharing its aspect ratio; they do not change the output canvas. Crop presets remain crop-only.

`frame-preview --output-frame N`, `validate` and `render` consume the same saved motion. Output motion advances after retiming and stays at End throughout holds; source preview bypasses framing. The native CPU renderer is required; automatic backend selection uses CPU for motion and explicit GPU requests fail clearly. See [Pan & Zoom behavior and qualification](M4_PAN_ZOOM.md). Schema-11 saves cannot be opened by older builds.


## Level (Straighten) and perspective

Schema 12 adds the per-clip `straighten` object to `edit --patch`:

```json
{"clip":"CLIP_UUID","straighten":{"straighten_enabled":true,"straighten_mode":"rotation","straighten_angle":3.5,"straighten_auto_fill":true}}
```

Every field is optional in a partial edit. `straighten_mode` is `rotation` or `perspective`; `straighten_angle` is a finite number from −45 to 45 degrees. A rotation can also be set with `straighten_horizon: [x1,y1,x2,y2]`. Editing only the horizon derives the angle; editing only the angle clears the stored horizon. Supplying both requires agreement. Guides use finite stored-source pixel coordinates, with a line at least one pixel long. EXIF metadata does not rotate those coordinates.

Perspective uses two opposing lines, `straighten_edge_a` and `straighten_edge_b`, each `[x1,y1,x2,y2]`. A single line is retained while constructing the second and does not apply perspective correction. Completed crossing or degenerate guides fail validation. Set guide fields to `null` to clear them. `straighten_enabled:false` bypasses the correction while retaining guides, angle and auto-fill. Flips and manual rotation belong to [Transform](#transform) since schema 20.

The correction preserves source canvas dimensions and runs before Crop and Pan & Zoom. Existing crop and motion coordinates remain unchanged on that corrected canvas. `straighten_auto_fill:true` fills the frame; disabling it permits uncovered black edges. Output frame previews and export apply the correction; `frame-preview --source` continues to return the stored source. Editing validates field and guide geometry without decoding photos; source-aware preview/export additionally checks the guides against actual image dimensions. All edits retain the existing atomic save, clip identity, history and path protections. Native CPU rendering is required for active correction; this does not qualify GPU correction or automatic lens calibration. Schema-12 saves require a compatible build.


## Transform

Schema 20 adds the per-clip `transform` object (Position, Zoom, Rotation, Flip), applied after Level and before Pan & Zoom:

```json
{"clip":"CLIP_UUID","transform":{"transform_enabled":true,"transform_position":[0.05,0],"transform_zoom":[1.1,1.1],"transform_rotation":3.5,"transform_flip_horizontal":false,"transform_flip_vertical":false,"transform_fill":true}}
```

Every field is optional. `transform_position` offsets the image centre in fractions of the crop (or source) canvas width and height, each from −2 to 2. `transform_zoom` scales X and Y from 0.05 to 20. `transform_rotation` is in degrees from −360 to 360 with the same sign as Level's angle. Uncovered canvas is black; `transform_fill:true` adds the smallest uniform zoom that hides the edges a rotation opens (rotation only, so a moved position can still uncover edges).

Each piece between cuts can override the clip's values:

```json
{"clip":"CLIP_UUID","transform":{"piece":1,"values":{"rotation":-2,"zoom_x":1.2,"zoom_y":1.2}}}
{"clip":"CLIP_UUID","transform":{"piece":1,"reset":true}}
```

`piece` is the zero-based piece index (as in `slip`/`slide`), and the clip must be online. `values` takes any of `x`, `y`, `zoom_x`, `zoom_y`, `rotation`, `flip_horizontal`, `flip_vertical` and `fill`; omitted values come from the piece's current values. Overrides are stored in `transform_pieces` and only apply while `transform_enabled` is true. Cut actions keep them with their pieces: `split` copies the piece's override to the new piece, `remove_piece` drops it, `clear_cuts` keeps only piece 0's, and ripple, roll, slip and slide keep the indices. `inspect --json` reports each clip's `transform` values and its `pieces` overrides.

Opening a schema-19 or older project converts it with the same picture: Level's flips move to Transform, and a manual rotation angle (rotation mode without a horizon guide) moves to `transform_rotation` with `transform_fill` taken from Level's auto fill. A horizon-driven angle and perspective stay in Level. Schema-20 saves cannot be opened by older builds.


## Warp

Schema 13 adds the per-clip `warp` object to the existing `edit --patch` command:

```json
{"clip":"CLIP_UUID","warp":{"warp_enabled":true,"warp_columns":4,"warp_rows":4,"warp_influence":0.3,"warp_diffusion":0.65,"warp_points":[[0.5,0.5,0.01,-0.015]]}}
```

`warp_columns` and `warp_rows` are integer **cell** counts from 2 to 16. `warp_influence` and `warp_diffusion` are independent finite numbers from 0 to 1: Influence scales the correction, while Diffusion changes its spatial spread. Edges remain pinned. The result is a smooth field rather than a separate transform for each visible cell.

Each `warp_points` entry is `[u,v,dx,dy]`: a normalized anchor and displacement on the full corrected source canvas. Anchors must be strictly inside the canvas (`0 < u,v < 1`), displacements must lie between −0.5 and 0.5, and up to 256 unique anchors are allowed. Zero displacements are removed. Changing grid cell counts retains every edited anchor, including points not shown on the new grid. Send `warp_points:[]` to reset the deformation while retaining grid, Influence and Diffusion settings. `warp_enabled:false` bypasses the effect while retaining all values.

Partial edits preserve omitted fields and other clip operations. Warp runs after Straighten and before Crop/Pan & Zoom, on the same fixed source-sized canvas; existing numeric crop and motion rectangles do not change. Source frame previews remain raw; output previews and native CPU exports apply the correction in the shared geometry pass. GUI corrected views are reduced display previews, not RGB16 export proofs.

Offline edits validate structure without decoding photos. Source-aware validation additionally requires a conservative global deformation bound of at most 0.5, rejecting unsupported folding or excessive distortion before rendering; a structurally valid saved mesh may therefore need a lower Influence or milder offsets when sources become available. It is never silently clamped to pass validation. Existing revision/history, atomic storage, path-scope and overwrite protections remain. Schema-13 saves require a compatible build; GPU Warp is not qualified.


## Lens Correction

Schema 14 adds the per-clip `lens` object to `edit --patch`. Manual correction is independent of an explicitly selected calibration profile:

```json
{"clip":"CLIP_UUID","lens":{"lens_manual_enabled":true,"lens_manual_amount":0.11}}
```

`lens_manual_amount` is a finite number between −0.25 and 0.25. Setting `lens_manual_enabled:false` retains the amount and leaves a selected profile active. Set `lens_profile:null` to clear the profile without changing the manual controls. Defaults are no profile, manual disabled and amount zero. The alignment grid is a transient GUI option rather than a project correction.

Discover profiles with the existing source-inspection command:

```sh
python -m timelapse_maker frame-inspect job.tlmaker --clip CLIP_UUID --source-index 0 --json
```

The result includes `lens_profiles`, a list of compatible calibration snapshots, and `lens_profile_unavailable_reason` when none can be offered. Available camera make/model and numeric focal length accompany the existing display metadata. Discovery does not edit the project or select a profile. Missing or incompatible metadata returns no guessed match; manual correction remains available.

Copy a complete returned snapshot into `lens_profile` in a clip edit. Its fields are `camera`, `lens`, `focal`, `crop_factor`, `aspect_ratio`, `size`, `model`, `coefficients` and `source`. The saved snapshot retains the chosen calibration rather than resolving a mutable profile label each time a project opens. Supported snapshots use `poly3`, `poly5` or `ptlens` geometry and record their bundled Lensfun source provenance. This provenance is descriptive, not cryptographic authentication of caller-supplied calibration. Structurally valid snapshots remain portable when the database changes; source-aware validation checks compatibility and safe geometry before use.

Lens correction runs before Straighten, Warp, Crop/Pan & Zoom and delivery scaling. The corrected canvas retains its source dimensions and existing downstream coordinates. Native output preview/export uses the shared RGB16 CPU geometry path; native source previews remain stored pixels. Offline edits validate structure and retain the selected snapshot, while missing or incompatible sources cannot silently substitute another calibration. Exact calibration discovery does not imply every lens, focal length, crop mode or camera-native format is supported. GPU Lens Correction and automatic profile selection are not qualified.

## Timing timelines

`timeline-inspect` uses the same bounded output clock as the GUI. In combined mode it includes every checked clip in saved order; in separate mode it shows the active checked clip, falling back to the first checked clip. Optional `--clip` inspects one checked clip. Each span reports its zero-based start and exclusive end, moving frames and appended hold frames. `--output-frame` resolves a global tick into clip ID, local output tick, original source index and hold state. Empty selections and unavailable selected media fail explicitly; inspection never changes selection or saved edits.

```sh
python -m timelapse_maker timeline-inspect job.tlmaker --output-frame 240 --json
python -m timelapse_maker frame-preview job.tlmaker --timeline --output-frame 240 --output preview.png --json
```

`frame-preview` requires exactly one `--clip` or `--timeline`. Timeline preview reuses the existing native per-clip output operation. The result retains its existing local frame fields and adds `timeline_position` with global frame/count, clip ID, local frame, source index and hold state. Source/region inspection and explicit overwrite rules are unchanged. The timeline describes temporal boundaries; use `validate` to qualify the common combined output canvas and export inputs.

## Hardware report

`python -m timelapse_maker --diagnose` prints a sanitized hardware report (GPUs, the renderer's device probe, the hardware policy and the relevant preferences) for bug reports. It is the same report as **Preferences → Performance → Copy diagnostic report**.

## Application preferences

See [M6 Preferences](M6_PREFERENCES.md) for the shared settings, persistence, revision checks, runtime effects and remaining limits. Use `preferences-get --json` and `preferences-set --patch changes.json --expected-revision REV --json`.

## Delivery presets

`delivery-preset-list` lists built-ins and saved settings. `delivery-preset-save PROJECT --name NAME` saves delivery fields without changing the project; add `--overwrite` for an explicit update. `delivery-preset-apply PROJECT --name NAME` applies and atomically saves, preserving destinations, names and creative edits. Both work offline without scanning sources.

Every command accepts `--preset-dir DIR` and `--json`. `delivery-preset-remove --name NAME` always prints a JSON restore receipt; retain it as a file and use `delivery-preset-restore --record FILE`. Restore never replaces a newer preset. See [M6 delivery presets](M6_DELIVERY_PRESETS.md) for limits and shared behavior.

## Delivery profiles and storage preflight

`delivery-profiles --json` lists the shared software codec/profile IDs, pixel formats and quality modes. Select one with the existing edit patch `{"settings":{"codec_id":"vp9_10bit_webm"}}`; delivery presets also retain this ID. New choices include VP9 Profile 2, ProRes 422/LT/Proxy and DNxHR HQX. HEVC Main 10 is also available as `h265_10bit_mp4` in the qualified multilib runtime; older runtimes still reject it during preflight.

`validate` and export test current output write access and a 5 GiB admission reserve before native encoder/geometry checks. Validation may create the output directory and a transient write probe, but never publishes encoded media. Final encoded size and future free space remain unreserved. See [M6 profiles/preflight](M6_DELIVERY_PROFILES.md).

## Running-GUI session and viewer

With a fresh GUI launched using `TIMELAPSE_GUI_SOCKET=/private/directory/desktop.sock`, the `gui-inspect`, `gui-edit`, `gui-history`, `gui-viewer` and `gui-capture` commands target that actual window. The GUI also requires `TIMELAPSE_GUI_READ_ROOTS` and `TIMELAPSE_GUI_WRITE_ROOTS`: JSON lists of existing absolute directories that set its maximum access at startup. Reads may be `[]`; writes must be nonempty and also permit reads. No home-folder access is implicit. Missing/invalid roots or socket startup failure disable the bridge with a toast while leaving the GUI usable.

All clients require `--socket` and explicit file roots. Each client root must fall inside the matching GUI ceiling; broader requests are rejected, and narrower client scopes remain narrow. Edits require the inspected session/revision, and viewer/capture also require the inspected viewer token. These operations are separate from headless project commands. See [GUI automation](M6_GUI_AUTOMATION.md) for setup and limits. This ceiling is a source audit follow-up; earlier installed qualification does not establish that an installed build contains it.

## Running-GUI file, playback and export actions

`gui-file --action new|open|import|save|relink_review|relink` extends the same scoped GUI connection. Use `--path` for Open/Import/Save As, `--discard` explicitly for unsaved New/Open/Import, and `--overwrite` for replacing an unrelated project. Relinking takes scoped `--review`/`--choices` JSON files.

`gui-playback --action start|stop` and `gui-export --action start|cancel` operate the actual GUI; export requires `--overwrite` to replace existing outputs. File/export requests return an operation ID: poll `gui-operation --operation-id ID`. Other actions retain `--session`/`--expected-revision`; all retain socket/read/write-root flags. See [GUI actions](M6_GUI_ACTIONS.md) for result fields, latest-operation retention and safeguards.

### NVIDIA hardware delivery

The shared catalog includes `h264_nvenc_mp4`, `h265_nvenc_mp4`, and `h265_nvenc_10bit_mp4`. Select them through the existing `settings.codec_id` patch. The saved `settings.crf` value is CQ (0–51) for these profiles; discovery reports `quality: cq`, `hardware: true`. GPU video encoding is independent of image-processing backend choice. Native preflight must successfully open the encoder; no software substitution occurs. The native worker and GPU memory containment are required even with CPU processing. See [qualified device, measurements and limits](M6_HARDWARE_ENCODING.md).

## Functional workflow corrections — 1 December 2026

`lens-catalog --json` lists bundled cameras; `lens-catalog --camera "Panasonic DMC-G7" --json` lists compatible lens names. Add `--camera`, `--lens` and `--focal` together to `frame-inspect` to obtain `selected_lens_profile`; apply that snapshot through the existing `lens.lens_profile` edit. This explicit choice can override absent/different identity metadata. Raster size, focal calibration and stability checks still apply. Non-native aspect ratios assume a centred sensor crop; off-centre or stretched images need manual correction. Supported Panasonic MakerNotes now supply lens identity when standard EXIF omits it.

Copy framing with the existing `edit` / `gui-edit` command and this exclusive patch:

```json
{"framing_transfer":{"source":1,"targets":[2,3],"tools":["crop","straighten"]}}
```

Selectors accept existing clip IDs, references or one-based indices. Tools are `lens`, `crop`, `straighten`, `pan_zoom` and `warp`. The shared transfer operation validates all targets and applies one undoable transaction, preserving timing and inclusion. It cannot be combined with other patch fields.

Schema 15 saves disabled End Hold duration and explicit lens-selection geometry. Older projects still load; earlier builds cannot open newly saved schema-15 files. Export container comments include a bounded workflow summary without absolute source paths.
