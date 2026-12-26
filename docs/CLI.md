# Headless CLI

Run `python -m timelapse_maker --help` in the source checkout or `timelapse-maker --help` in an installation that provides the CLI. Check subcommands with `COMMAND --help` on the build you intend to use. No arguments open the desktop. Headless commands do not require a display. Preview, analysis and export need a compatible native worker and its media libraries.

For a new sequence, scan the camera folder, create a project, inspect the saved clips and validate an export. The final command below starts rendering. Replace the paths with your own and prepare `edit.json` using [the patch examples](#edit-a-project).

```sh
python -m timelapse_maker scan /path/to/photos --json
python -m timelapse_maker create job.tlmaker --input /path/to/photos --output /path/to/videos --json
python -m timelapse_maker inspect job.tlmaker --json
python -m timelapse_maker edit job.tlmaker --patch edit.json --json
python -m timelapse_maker validate job.tlmaker --json
python -m timelapse_maker render job.tlmaker --json
```

`create` selects the detected sequences. Omit `--input` for an empty project. Existing projects require explicit `--overwrite`. Each `edit` validates the complete patch and saves a single history step when it changes the document. Cooperating writers share a local lock. A stale save fails so you can reopen and reconcile changes.

`inspect`, `timeline-inspect` and `frame-inspect` read the current document and its sources without loading the undo archive or desktop preferences. Use `versions` to check saved history.

`inspect --json` returns the project, `clips`, `variants` and the selected `active_variant`. Each clip has an `id`, physical `source_id`, complete `reference`, selection and availability flags, markers, label and frame count. Use saved UUIDs in scripts. Numeric clip selectors are **one-based positions in the inspected registry** before the edit. The registry order can differ from export order. Source frames, piece numbers and output ticks start at zero. Session IDs and revisions belong to the current process.

## Edit a project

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

## Protect a project and its originals

This checkout writes format **26**. Opening an older project leaves the file alone. Before an in-place migration, either work on a separate copy or use `--allow-upgrade` on the saving command. The latter preserves the original bytes beside the document as `NAME.v24-HASH.tlmaker` for a format 24 project. The suffix contains the first 12 hexadecimal characters of the original SHA-256 digest. Open that copy with the previous build to roll back. The current build protects it against another in-place upgrade. A named snapshot serves a different purpose and uses the current project format.

```sh
python -m timelapse_maker snapshot job.tlmaker --name "Before reframing" --json
python -m timelapse_maker versions job.tlmaker --json
python -m timelapse_maker compare-version job.tlmaker --id "$VERSION_ID" --clip "$CLIP_ID" --json
python -m timelapse_maker restore-version job.tlmaker --id "$VERSION_ID" \
  --clip "$CLIP_ID" --parameter timing --save-as revised.tlmaker --json
```

Use `versions[].id` from the list and `clips[].id` from inspection. Choose a changed group from `comparison.parameters` and repeat `--parameter` for more groups. Omit both clip and parameters for the whole revision. Use `--save-as` to preserve the original. This is required if comparison reports `save_as_required`. Choose an unused `.tlmaker` path under an existing parent with no symbolic links. Without `--save-as`, restoration saves to the current document.

When a saved Transform contains piece overrides and the cuts have changed, restore `--parameter timing --parameter transform` together. This keeps the overrides on the same photographs.

`undo PROJECT` and `redo PROJECT` each apply and save one available history step. Check the counts from `versions`. The project keeps a bounded history and saved versions in a hidden sibling archive. Named versions belong to the original document path. Before moving a project, save any versions you need as separate documents. Changes to the recorded sources can end the saved undo chain. A named snapshot is useful before replacing or extending media. Desktop crash recovery is separate.

Keep project files, snapshots, portable copies and queue records outside the application’s disposable cache folders. If a project drive is disconnected or replaced, reconnect the original folder or save a separate project before creating a named snapshot.

### Add, extend or locate photos

```sh
python -m timelapse_maker add-folder job.tlmaker --input /path/to/second-camera --json
python -m timelapse_maker review-sources job.tlmaker --json > source-review.json
python -m timelapse_maker extend-sources job.tlmaker --review source-review.json --clip "$SOURCE_ID" --json
```

`add-folder` includes new sequences and skips overlaps with recorded photos. Existing selections and saved sequence lengths stay intact. Read the report before the final command. Use the `clip_id` of a row with `status` equal to `append`, repeating `--clip` for each approved source. All edits sharing that source gain the contiguous photos. Cuts and explicit Out points still apply. A changed source invalidates the review. For moved originals, use [relink-review and relink](VERIFIED_RELINK.md#shared-cli-and-mcp-operations) with explicit complete matches.

Use `bridge-takes PROJECT --left UUID --right UUID --method METHOD --destination NEW_FOLDER` for two consecutive matching numbered takes separated by a gap. Review the space estimate and the missing numbers. Repeat with `--token TOKEN` and either `--save` or `--save-as NEW.tlmaker`. Choose a new folder outside the source trees. The operation copies the photos under contiguous names, records the mapping in `bridge.json` and adds a separate edit excluded from delivery. `skip` shortens the gap. `previous` or `next` repeats a neighbouring photo. `blend` adds an editable transition at the centre of the gap. Keep the project to retain that correction.

### Independent edits and delivery variants

To try a different timing on the same originals, send `{"duplicate_edit":1}` as a separate patch. The new edit inherits the current selection state, gets its own UUID and becomes active. Its `source_id` stays the same. Edit its trim, settings, markers and label independently. For example, `{"clip":1,"label":"Cloud study","colour":"blue","notes":"Keep the longer hold for the opening."}` sets the clip label and colour plus a project-wide note.

For several deliverables with shared timing, use an output variant. Pass **one** of these lines per `edit PROJECT --patch -` invocation.

```jsonl
{"variant":{"action":"duplicate","name":"Portrait"}}
{"variant":{"action":"configure","kind":"photos","mode":"ticks","format":"png"}}
{"variant":{"action":"select","id":"master"}}
{"variant":{"action":"proxy","name":"Review proxy"}}
```

Duplicate and proxy actions select the new output. Independent outputs retain their own destination, delivery settings, crop, Pan & Zoom and Transform. A linked proxy follows its parent’s framing and rate. Edit the parent or detach the proxy before changing those values. Shared edits move each output’s piece transforms with its surviving pieces. A split copies the original override to both halves. Restoring a removed piece uses the clip’s framing. In a combined timing and Transform patch, piece numbers refer to the resulting cut.

Copy a group of tools in one transaction with an exclusive patch such as `{"tool_transfer":{"source":1,"targets":[2,3],"tools":["trim","retime"]}}`. A blocked target stops the entire transfer. Check source dimensions and piece boundaries when copying geometry. A rescan during a running GUI transfer invalidates the check. Inspect the new catalog and retry.

### Templates and portable copies

`template-save PROJECT --name NAME` stores reusable project settings. Use `template-list`, then `template-review PROJECT --name NAME`. Use the returned `template.token` in `template-apply` with the same options plus `--token TOKEN --save-as NEW.tlmaker`. For delivery settings alone, pass `--delivery-only` on both review and apply. These commands accept `--directory DIR` for a separate template library.

`package PROJECT --destination NEW_FOLDER --json` reviews an entire portable project, including its original photos. Repeat with the returned `--token TOKEN` to copy and verify it. Move the entire folder and open `project.tlmaker`. Use Save As for an editable document. `--consolidate` produces an editable copy using fixed paths. Both modes clear delivery destinations. To include complete proxy bundles, add `--proxy-root DIR --quality medium` to both commands.

Repeat `--proxy-root` for up to nine cache directories. The command looks for each sequence’s complete proxy in the order you provide. Keep the same order when confirming. Independent edits share one set of photographs and one optional proxy bundle. If an original or proxy changes after review, repeat the review.

On an additional desktop cache drive, choose `.timelapse-maker-cache/proxies` inside the selected folder. Plain local cache directories remain supported. Use a direct path without symbolic links, including its ancestors. The desktop skips missing or redirected cache drives and can fall back to local storage.

To reuse the bundle after moving a package, open its project and select the matching clip in Proxy media. Import the `.ptmproxies` file from `Proxies` at the original quality. Timelapse Maker checks every original and the proxy data. Keep the originals connected during this step.

## Review and run the delivery queue

The CLI uses the desktop queue by default. To isolate a run, pass the same `--queue-dir` to **every** command. Choose a dedicated new or empty directory outside your media and output folders. The queue contains project snapshots and absolute paths. Keep it private.

The default queue lives in `$XDG_STATE_HOME/io.github.reelmesh.TimelapseMaker/delivery-queue`. If the state directory is unset or relative, the base is `$HOME/.local/state`. A Flatpak can have a different state directory from a host shell. To share jobs, use the same accessible paths for the queue, original photos, projects and output folders in each environment. Use Refresh in the desktop queue to see jobs added elsewhere. Starting a job from a terminal never arms a desktop power action.

```sh
queue="$HOME/Timelapse Queue"
python -m timelapse_maker queue-list --queue-dir "$queue" --json
python -m timelapse_maker queue-review job.tlmaker --queue-dir "$queue" \
  --variant master --full-verification --json
```

Inspect `jobs[].paths`, `jobs[].existing`, frame counts and `jobs[].settings`. The latter includes the codec, pixel format, expected dimensions, timing, verification and advice. The renderer and review use the photo at each clip’s In point to determine dimensions. The summary lists up to three distinct sizes. An unknown size stays pending until delivery checks the source. Retained photo batches have no playback rate or duration. Timed outputs include their hold frames.

Copy the review’s `token` into `TOKEN` and the list’s integer `revision` into `QUEUE_REV`. Adding a job leaves it waiting.

```sh
python -m timelapse_maker queue-add job.tlmaker --queue-dir "$queue" \
  --variant master --full-verification --token "$TOKEN" --expected-revision "$QUEUE_REV" --json
python -m timelapse_maker queue-list --queue-dir "$queue" --json
```

Use the latest list’s `jobs[].id` as `JOB_ID` and refresh `QUEUE_REV` before the next change. Start one job explicitly.

```sh
python -m timelapse_maker queue-run --queue-dir "$queue" --id "$JOB_ID" \
  --expected-revision "$QUEUE_REV" --json
```

- Omitting `--variant` reviews the active output. Repeat it with IDs from `inspect` to include several outputs. Reviewing a master and its proxy together makes the proxy depend on that master. `--output` overrides one variant’s destination. Use the same options on review and add.
- Linked proxies verify their master files before rendering and recheck the matching master before publishing each proxy. Duplicating a linked proxy keeps its original master. If the photos or master changed, review both outputs together again.
- Existing movies require `--overwrite` when adding the reviewed replacements. New or changed conflicts require another review. The snapshot freezes the edit, paths, source identities and processing preferences. Later project edits leave it intact. `--full-verification` requests a full movie decode before publication.
- Without `--id`, `queue-run` processes the waiting list captured at startup and stops if a delivery fails or pauses. New arrivals wait for another run. The runner reports progress on stderr. A second terminal can use `queue-pause ID` or `queue-cancel ID`. Poll `queue-list` until the request takes effect.
- `queue-resume ID` returns paused, failed, cancelled or interrupted work to the waiting list. Run the queue again explicitly. The worker verifies completed outputs and restarts unfinished outputs from their beginning. Completed files stay on disk.
- `queue-move ID --index N` uses a zero-based list position. Keep parents ahead of dependent jobs. `queue-duplicate ID --destination NEW_DIR` reviews a copy with a fresh destination. Repeat with `--token TOKEN` to add it. `queue-remove ID` forgets the record and keeps published files. Remove dependent records first.

### Choose where to start the queue

The queue freezes each job’s processing profile. The desktop applies the separate `delivery-mode` preference when you start a run there. Exclusive is the default. Background limits worker threads so you can edit using cached previews. Adaptive also asks a compatible native worker to yield during interaction or memory pressure. If feedback is unavailable, the desktop falls back to Exclusive and explains why in the activity details. Playback stays stopped throughout delivery.

The terminal and headless MCP server use the saved job profile. To use the desktop’s interactive scheduling, add jobs from the terminal, then choose Refresh and Run queue in the desktop app.

## Review photos and timing

`review-photos PROJECT --clip UUID --workflow artwork --policy suggest --json` starts a read-only review. Other workflows are `landscape` and `construction`. Read the findings, then use `review-apply` with the same options, `--token TOKEN` and `--choices decisions.json`. A choices file can contain `[{"source_index":4,"action":"mark","note":"Check the passing shadow"}]`. Choose one action per photo in this edit. If several keyframes or spot fixes are available, name the matching rule, for example `{"source_index":4,"action":"keyframe","rule":"exposure"}`. Excluding or restoring a replaced photo also removes its replacement. Apply selected workflow changes with repeated `--feature` flags. Automatic application requires the selected rules and explicit `--automatic`. Use `--save-as NEW.tlmaker` to branch.

`pace PROJECT --clip UUID --mode manual --target-seconds 10 --json` previews a duration including the end hold. Repeat with `--token TOKEN` to save. `progress` follows measured changes, `interval` requires increasing capture times, `adaptive` uses `--keep N` and `repair` takes `--frame N --method previous|next|blend|skip|restore`. The frame index is zero-based. Temporal effects use `--effects '[["average",3,0.5]]'`. Pass `[]` to clear them.

### Check photo review against human labels

The [source checkout’s evaluation script](../benchmarks/engine/photo_review_evaluation.py) compares a complete report with independently labelled frames. Each pair of source index and rule counts once. Label **all** relevant frames for each rule you evaluate. An empty list means no frame should trigger that rule. Omit a rule to leave it unscored.

Inspect the original photos and record your decisions before reading the findings. In `labels.json` use the clip’s exact ID, workflow, original photo count and zero-based indices. A sample with two passing shadows and no obstructions might look like this.

```json
{
  "clip_id": "74b73807-2294-4a2d-b27b-234ac5fea067",
  "workflow": "artwork",
  "frames": 115,
  "rules": {"shadow": [7, 42], "obstruction": []}
}
```

Save the complete report in a private location. It may contain filenames. Run the scorer from the checkout. The command below uses a new report file.

```sh
(set -C && python -m timelapse_maker review-photos job.tlmaker --clip "$CLIP_ID" \
  --workflow artwork --policy report --json > review.json)
python -m benchmarks.engine.photo_review_evaluation --review review.json --labels labels.json
```

Check `misses` for problems left unflagged and `false_alarms` for flagged frames you wanted to keep. The scorer lists up to 50 examples of each and totals by rule. Its output omits names, paths, project IDs and tokens. To bind labels to one exact review, include that report’s `token` in the label file. A partial MCP page cannot be scored.

Running `python -m benchmarks.engine.photo_review_evaluation --synthetic` on 23 December 2026 gave these results with 32 × 18 RGB samples, synthetic camera times and file numbering. It opens no media.

| Workflow | Frames | Labelled rules | Matches | Misses | False alarms |
| --- | ---: | --- | ---: | ---: | ---: |
| Artwork | 13 | Shadow, obstruction | 2 | 1 | 0 |
| Landscape | 15 | Exposure, colour | 2 | 0 | 1 |
| Construction | 10 | Numbering, interval, motion | 4 | 0 | 0 |

Artwork missed the faint shadow at index 7 and left a permanent stroke alone. Landscape flagged the brief natural cloud at index 11 as an exposure problem. These deliberately small fixtures exercise specific decisions. Real camera accuracy remains unmeasured. Keep approval enabled when in doubt.

## Frames, conversion and Resolve handoff

```sh
python -m timelapse_maker export-photos job.tlmaker --output /path/to/new-frames --format png --mode retained --validate-only --json
python -m timelapse_maker inspect-video /path/to/input.mov --json
python -m timelapse_maker convert-video /path/to/input.mov --mode frames --interval 1 \
  --output /path/to/new-extraction --validate-only --json
python -m timelapse_maker resolve-handoff job.tlmaker --edition free --profile prores \
  --destination /path/to/new-handoff --full-verification --json
```

Remove `--validate-only` to write the first or third example. `export-photos` uses the active photo output’s format and mode unless you override them. For a video output it defaults to PNG per output tick. `retained` emits each kept source photo once. `ticks` includes speed changes and holds. Choosing an animation selects ticks automatically and rejects an explicit `--mode retained`. Select a video variant for `render`.

Video conversion also supports `transcode` and `rewrap`. Check the input streams before consenting to video-only output with `--omit-other-streams`.

The final example reviews a folder for Resolve on Linux. Repeat the command with `--token TOKEN` to render and publish. The default includes matching proxy movies and trial assembly files. Use `--photos` for corrected PNGs, `--no-proxies` to omit proxies, or `--no-interchange` to omit assembly files. Check the [Resolve qualification notes](plan/RESOLVE_QUALIFICATION.md) before relying on any particular importer. The optional `resolve-import` command has separate Studio, local-permission and confirmation gates.

## File metadata and source-pixel inspection

`frame-preview` and `gui-capture` check the chosen PNG path again after generating the image. Even with `--overwrite`, a new file, a changed destination or an alias of a source photo stops the write. Choose a destination outside the application’s disposable cache folders.

```sh
python -m timelapse_maker frame-inspect job.tlmaker --clip CLIP_UUID --source-index 0 --json
python -m timelapse_maker frame-preview job.tlmaker --clip CLIP_UUID --output preview.png --json
python -m timelapse_maker frame-preview job.tlmaker --clip CLIP_UUID --region 0 0 256 256 --output output-detail.png --json
python -m timelapse_maker frame-preview job.tlmaker --clip CLIP_UUID --source --region 100 200 640 480 --output detail.png --json
```

`frame-inspect` reads one source frame's bounded headers through the same operation as the GUI and MCP. The index is zero-based in the original sequence, independent of trimming, viewing and inclusion. It reports detected type, bytes, dimensions and available color/capture/type-specific fields; absent fields are omitted. Multipage, MPO and animation counts describe metadata, not editing support. Header reads are limited to 2 MiB and 4,096 records; malformed or oversized metadata fails explicitly without decoding pixels.

`frame-preview` writes an RGB48 PNG. `--output-frame` is a zero-based tick in the edited timeline. The default output view includes crop, scale and exposure corrections. Add `--source` to inspect the corresponding original photo.

`--region X Y WIDTH HEIGHT` samples the selected view at 1:1. Coordinates start at zero on the processed output canvas or, with `--source`, in the stored source raster. Each side must be 2–1152 pixels and the rectangle must fit the selected view. Without a region, the preview fits within 1152 pixels. Publishing over a previous preview requires `--overwrite`. Project documents and registered originals are protected. These commands leave the edit unchanged.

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

Each piece between cuts can override the clip's values. Send one of the following patches at a time.

```jsonl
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

The viewer uses the internal workspace names `Sequences`, `Framing` (Edit), `Timing` and `Export` (Deliver). To inspect a delivery, send `{"workspace":"Export"}` with `gui-viewer`, refresh the viewer token and use `{"view":"output","zoom":"actual"}` for a 1:1 check. Inspect `viewer.viewports.output.visible`, `preview_ready`, `quality` and `final_result` before capturing a displayed result.

## Running-GUI file, playback and export actions

`gui-file --action add --path FOLDER` keeps existing edits. Use `--action import` to replace the source. Replacing a source requires `--discard` even after saving. New, Open and Import also require explicit discard when they would lose unsaved changes. Save accepts `--path` for Save As, `--overwrite` for replacing an unrelated file and `--allow-upgrade` to retain an older copy before an in-place migration. Relinking uses `relink_review` and `relink` with scoped `--review` and `--choices` JSON files.

`gui-playback --action start|stop` controls the running window. `gui-export --action start|cancel` applies only to immediate GUI exports. Replacing a movie requires `--overwrite`. Corrected photos always need a new folder and write access to its parent for staging. Use `queue-cancel ID` for queued work.

File and export requests return an operation ID. Poll `gui-operation --operation-id ID` with access to the reviewed destinations, including any staging parent. Other actions retain `--session` and `--expected-revision`. All actions require the socket and file roots. While a custom size or start timecode is unfinished, you can still inspect the committed state, stop playback or cancel an immediate export. Finish or clear the pending fields before editing. See [GUI actions](M6_GUI_ACTIONS.md) for result fields, latest-operation retention and safeguards.

### NVIDIA hardware delivery

The shared catalog includes `h264_nvenc_mp4`, `h265_nvenc_mp4`, and `h265_nvenc_10bit_mp4`. Select them through the existing `settings.codec_id` patch. The saved `settings.crf` value is CQ (0–51) for these profiles; discovery reports `quality: cq`, `hardware: true`. GPU video encoding is independent of image-processing backend choice. Native preflight must successfully open the encoder; no software substitution occurs. The native worker and GPU memory containment are required even with CPU processing. See [qualified device, measurements and limits](M6_HARDWARE_ENCODING.md).

## Functional workflow corrections — 1 December 2026

`lens-catalog --json` lists bundled cameras; `lens-catalog --camera "Panasonic DMC-G7" --json` lists compatible lens names. Add `--camera`, `--lens` and `--focal` together to `frame-inspect` to obtain `selected_lens_profile`; apply that snapshot through the existing `lens.lens_profile` edit. This explicit choice can override absent/different identity metadata. Raster size, focal calibration and stability checks still apply. Non-native aspect ratios assume a centred sensor crop; off-centre or stretched images need manual correction. Supported Panasonic MakerNotes now supply lens identity when standard EXIF omits it.

Copy framing with the existing `edit` / `gui-edit` command and this exclusive patch:

```json
{"framing_transfer":{"source":1,"targets":[2,3],"tools":["crop","straighten"]}}
```

Selectors accept existing clip IDs, references or one-based indices. Tools are `lens`, `crop`, `straighten`, `transform`, `pan_zoom` and `warp`. Transform copies the clip values and keeps the target’s piece overrides. The shared transfer operation validates all targets and applies one undoable transaction, preserving timing and inclusion. It cannot be combined with other patch fields.

Current saves retain the disabled End Hold duration and explicit lens-selection geometry introduced in format 15. Export container comments include a bounded workflow summary without absolute source paths.
