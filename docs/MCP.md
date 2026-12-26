# Local MCP automation

The MCP server exposes project editing, preview, delivery and local file operations over **stdio only**. It opens no network listener. Project sessions belong to the server process. Save before closing a session or ending the process. The optional [running-GUI bridge](#running-gui-connection) uses a separate socket and session.

The optional dependency is the [official Python MCP SDK](https://github.com/modelcontextprotocol/python-sdk), with `mcp>=2.3,<3` declared in `pyproject.toml`. SDK **2.3.0** is the tested version. Install it into the Python environment that runs the server:

```sh
python -m pip install 'mcp>=2.3,<3'
python -m timelapse_maker mcp \
  --read-root /absolute/path/to/photos \
  --write-root /absolute/path/to/jobs-and-exports \
  --cache-dir /absolute/path/to/jobs-and-exports/.preview-cache
```

`python -m timelapse_maker.mcp_server` is the equivalent direct module entry point. The ordinary CLI and GUI do not require the SDK, and `mcp --help` works without it. This dependency command does not install GTK, the native renderer, FFmpeg or its libraries. Preview, cropped/Deflicker/combined export need the existing qualified native environment and resource containment; plain exports can use the existing FFmpeg fallback.

Use the same command and argument array in the MCP client's stdio-server configuration. Set its working directory to the source checkout when running from source. Check `capabilities` and `tools/list` on the installed build before using a workflow. Older qualification branches have smaller tool sets.

## File scope and lifecycle

- `--write-root` is required and repeatable. Its contents are also readable. `--read-root` adds optional read-only roots and is repeatable. Grant only the folders the job needs.
- `--cache-dir` is required and must be inside a write root. Tool paths must be absolute; tilde expansion is supported by the shared scope checks.
- Tool arguments and client-provided protocol roots cannot expand these startup permissions. Project references, scans, symlinks, output paths and caches are checked through the shared file scope. This is application access control for trusted local folders, not an OS sandbox against another process concurrently replacing filesystem entries.
- Project saves use `.tlmaker`, content-conflict checks, local writer locks and atomic publication. Replacing an unrelated project or existing video requires an explicit `overwrite: true`; stale edits are still rejected.
- The service accepts at most eight open projects, 10,000 clips per project and 8 MiB per project file. It retains up to 100 in-session undo steps per project and sixteen recent media jobs. One media job can run at a time. Four MCP handlers may execute concurrently.
- Reopening a project restores saved undo and redo steps up to the configured history limit. Without GSettings, the server uses the default limit of 20 saved steps.
- EOF, SIGTERM and SIGINT close the service, cancel active media work and wait for cleanup. Closing a session discards its unsaved edits. Restarting invalidates session and media-job IDs. Saved clip IDs, protected versions and durable delivery records survive independently.

The SDK handles the [2026-07-28 per-request protocol and legacy negotiation](https://py.sdk.modelcontextprotocol.io/whats-new/). The adapter uses the SDK's [low-level Server](https://py.sdk.modelcontextprotocol.io/advanced/low-level-server/) to publish strict Pydantic schemas and return structured errors plus preview images. No custom JSON-RPC implementation is used.

## Operations

| Tool | Use |
| --- | --- |
| `capabilities` | Inspect operation names, renderer availability, limits and allowed roots. |
| `project_create`, `project_open`, `project_inspect`, `project_close` | Manage independent project sessions and inspect their current state. |
| `project_scan` | Refresh availability, add a folder or explicitly replace existing sources. |
| `project_sources_review`, `project_extend_sources` | Review changes and extend committed take boundaries for chosen originals. |
| `project_edit` | Change settings, selection, framing, timing, corrections, notes, labels, edit instances or output variants. |
| `project_history` | Undo or redo one edit. |
| `project_version` | List protected versions, create a named snapshot, compare revisions or restore a whole project or selected groups. |
| `template_list`, `project_template` | List, save, review and apply reusable settings in a scoped library. |
| `project_package`, `project_bridge` | Review a portable copy or a join across missing photo numbers, then confirm a cancellable job. |
| `project_relink_review` | Compare replacement candidates against saved source identity without changing references. |
| `project_relink` | Recheck a review and explicitly chosen complete candidates, then retain edits in one undo step. |
| `project_save` | Save the current project with conflict and overwrite checks. |
| `render_validate` | Run cancellable native first-frame/output-contract preflight without rendering; inspect planned paths and unchecked items. |
| `render_start` | Start a render from an immutable project snapshot. |
| `queue_list`, `queue_add`, `queue_duplicate`, `queue_change`, `queue_run` | Manage durable, explicitly reviewed jobs in a private folder. |
| `review_start`, `review_report`, `review_apply` | Analyze one sequence, inspect findings and commit selected decisions. |
| `project_pacing` | Preview and apply timing, dropped frames, repairs or temporal effects. |
| `photo_export`, `video_inspect`, `video_convert` | Deliver corrected photos or animations, inspect a local movie or prepare a conversion. |
| `resolve_handoff` | Review and create a self-contained folder for Resolve. The MCP operation never contacts Resolve. |
| `timeline_inspect` | Map output frames to source photos, clips and end holds. |
| `frame_inspect` | Read bounded source-file metadata using a clip ID and zero-based source index. |
| `frame_preview` | Request a source or output frame, optionally a 1:1 region in either view. |
| `job_status`, `job_cancel` | Inspect progress/results or cancel a job. |

Inspect argument schemas through `tools/list`. Unknown arguments, string booleans and non-integer project revisions fail. Session changes and requests that depend on the edit use the latest `expected_revision`. On `ConflictError`, inspect current state before retrying. Availability-only scans keep the document revision. Discovering clips or capturing missing source identities can advance it.

Current saves use format **26**. A migrated project can be saved to a new `path`. Saving or restoring an open document to another path advances the session revision even when its contents stay the same. Use the returned revision for the new file and its archive. For an in-place migration, use `allow_upgrade: true` to preserve the original in a versioned sibling file. The project and backup both need write access. Open the protected original in the older build to roll back. An unrelated existing project also requires `overwrite: true`. Save new clips and migrated legacy IDs before relying on them across sessions.

Start with `project_create` or `project_open`. Read `session_id`, `revision` and the `clips` list from the result. For example:

```json
{
  "session_id": "<returned-session-id>",
  "expected_revision": 1,
  "patch": {
    "clip": "<returned-clip-id>",
    "crop": {"crop_enabled": true, "crop_x": 100, "crop_y": 100, "crop_width": 1080, "crop_height": 1920},
    "timing": {"trim_start": 12, "trim_end": 99, "hold_seconds": 1.0}
  }
}
```

Call `project_edit` with that object, then use its returned revision for `project_save`, `frame_preview` or `render_start`. Crop coordinates are stored source pixels, before scaling; EXIF tags do not rotate/flip them (see [orientation policy](SHARED_OPERATIONS.md#stored-raster-orientation-parity--28-november-2026)). Trim endpoints are inclusive and zero-based. `project_edit` shares the [CLI edit fields](CLI.md); MCP can use the project's persisted clip IDs in addition to complete references or displayed indices. Separate outputs remain the default; combined mode and clip order are project edits.

`frame_preview` takes `clip_id`, zero-based `output_frame` and `view: "source"` or `"output"`. A request returns a job immediately. Poll `job_status` until `state` is `succeeded`, `failed` or `cancelled`. For an available completed preview, the tool returns PNG `ImageContent` alongside JSON metadata identifying the source frame, output frame and dimensions. Only the latest preview image is retained; older jobs can remain inspectable without image bytes. Previews preserve the native RGB48 pixel path and are limited to 1152 pixels per dimension and 8 MiB per PNG. Only the newest image is retained; logs retain at most 200 lines of 2048 characters each. A source preview and its corresponding output preview use the same timing map.

Render jobs report planned/completed paths, failure/cancellation and bounded logs. `render_validate` has the same session/revision/output/overwrite arguments as `render_start`, consumes the same single media-job slot and returns a job with kind `validation`. It uses the same scoped immutable snapshot and shared preflight. Successful checks return planned paths and no completed files. The `unchecked` list explicitly excludes full-source decoding, Deflicker analysis/reference-area bounds and final output writability/free space. It requires the native renderer, may create destination/cache folders and uses cleaned-up temporary manifests; it never publishes media or saves project changes. A later render repeats all checks. A later batch failure can coexist with earlier completed files. `job_cancel` requests cancellation; poll until terminal state before treating cleanup as complete. Project edits after a job starts do not alter its snapshot.

Normal results appear as JSON text and `structuredContent`. Tool failures set `isError: true` with `{"error": {"type": "...", "message": "..."}}`, leaving the server available for recovery. Preview images use a native image content block instead of embedding image bytes inside project JSON.

The initial surface has since expanded to all implemented framing tools, export presets and opt-in GUI-window control; see the subsequent sections and [semantic coverage map](M6_SEMANTIC_ACCEPTANCE.md). Crop preset management is available below. Verified relink review/apply is now available; see [recovery and compatibility](VERIFIED_RELINK.md). Real AMD hardware, other operating systems and clean release packaging remain subject to their existing qualification gates.


## Manage a shoot

1. Open a saved document with `project_open` using `{"path":"/absolute/path/to/jobs-and-exports/job.tlmaker"}`. For a fresh shoot, use `project_create` with `input_folder` and `output_folder`. Keep `session_id` and refresh `revision` after each operation.
2. Call `project_scan` with only the session and revision to refresh. To include a second camera folder, add `input_folder` and `add: true`. Replacing an existing source requires `replace_existing: true`. These two options are mutually exclusive.
3. If a shoot continued after import, call `project_sources_review`. Inspect the nested `review.clips`, including the timing impact of any `append` row. Pass the entire `review` object to `project_extend_sources` with `clip_ids` containing the approved rows’ `clip_id` values. All edits sharing each original receive the extra frames. Use verified relink for moved originals.
4. To keep alternative cuts of the same photos, send a standalone `project_edit` patch `{"duplicate_edit":1}`. The new clip has its own `id` and the same `source_id`. For different framing at the same timing, send `{"variant":{"action":"duplicate","name":"Portrait"}}` instead. Each action selects the new item. See [independent edits and delivery variants](CLI.md#independent-edits-and-delivery-variants).
5. Save with `project_save`. The first save requires an absolute `path`. A saved session can use `project_version` with `action: "snapshot"` and a descriptive `name`. Use `action: "list"` to read `versions[].id`, `undo` and `redo`. For comparison, pass `action: "compare"`, `version_id` and optionally `clip_id`. Restore with `action: "restore"` and the same `version_id`. Supply both `clip_id` and an array of changed `parameters` from `comparison.parameters` for a selective restore. An ordinary restore leaves the edit unsaved.

If a saved Transform contains piece overrides and the cuts have changed, pass `parameters: ["timing", "transform"]` to restore the matching boundaries with the framing.

To keep both versions, include `save_as` when restoring. This is required if comparison reports `save_as_required`. Choose an unused absolute `.tlmaker` path under a write root, with an existing parent and no symbolic links. The call saves the new document immediately and binds the session to that copy. Future saves use the returned `path` and require the new `revision`. The original stays untouched. A failed write leaves the session on the old file. The [CLI](CLI.md#protect-a-project-and-its-originals) offers the same option.

`project_template` takes a scoped `directory`, `name` and `action`. Save reusable settings with `save` or preview a template with `review`. Pass the review’s `template.token` as `token` on `apply`. Keep `delivery_only` consistent between these two calls. Application changes the session, so save afterward.

## Review a durable delivery

Use the same absolute `directory` throughout. A new queue needs a new or empty folder under a write root. Choose a directory without symlinks, separate from media and exports. Scopes must cover the project and source files, all output folders and the queue records. A dedicated queue avoids exposing unrelated jobs.

To work with the [existing desktop or CLI queue](CLI.md#review-and-run-the-delivery-queue), grant its specific directory as a write root and pass that absolute path. Ensure the client can address the same original, project and delivery locations. Refresh the desktop queue after adding a job. The next update must use the current queue revision even if the change came from another interface.

| Value | Where it comes from | Where to send it |
| --- | --- | --- |
| Project revision | `project_inspect.revision` | `queue_add.expected_revision` |
| Queue revision | `queue_list.revision` or the latest updated queue | `queue_add.queue_revision`, or `expected_revision` for queue changes, duplicates and runs |
| Delivery ID | `queue_list.jobs[].id` | `identifier` for a specific queue entry |
| Media-job ID | `queue_run.id` or another started media job | `job_status.job_id` or `job_cancel.job_id` |

First call `queue_list` with `{"directory":"/absolute/path/to/jobs-and-exports/queue"}`. Then call `queue_add` **without a token**. Use the actual project and queue revisions in place of the sample numbers.

```json
{
  "session_id": "<current-session>",
  "expected_revision": 3,
  "directory": "/absolute/path/to/jobs-and-exports/queue",
  "queue_revision": 0,
  "variant_ids": ["master"],
  "full_verification": true
}
```

Read `jobs[].paths`, `jobs[].existing`, frame counts and `jobs[].settings`. The settings include the codec, pixel format, verification method, advice, timing and up to three expected canvas sizes based on the photos at each clip’s In point. `unknown_sizes` counts clips that require a later dimension check. Retained photo batches have null `rate` and `duration_seconds`. Their `hold_frames` is zero.

The review returns a top-level `token`. Repeat the same call with that token. Only add `overwrite: true` when the listed replacements are intentional. The job is now waiting. A changed project, output or input can invalidate the review. Repeat the review before approving a changed plan.

Omit `variant_ids` to queue the active output. To queue a master and its linked proxy together, include both IDs from `project_inspect.variants`. A single variant can use `output_folder` to override its destination. Linked proxies verify the master files before rendering and recheck each matching master before publication. A duplicate stays linked to the original master. If the photos or master changed, review both outputs together again.

Queue changes return the whole list. The configured file roots must cover every job in that directory, including the source photos of finished or cancelled jobs. Use a separate queue directory for projects that need different access.

Each queue entry stores the processing profile. [Desktop scheduling](CLI.md#choose-where-to-start-the-queue) applies if the desktop starts a run. A headless `queue_run` uses the saved profile and cannot arm desktop shutdown or suspend.

Start a waiting job with `queue_run` using the new **queue** revision. For example, an initially empty queue can look like this after one addition.

```json
{
  "directory": "/absolute/path/to/jobs-and-exports/queue",
  "identifier": "<delivery-id>",
  "expected_revision": 1
}
```

Poll `job_status` with `{"job_id":"<id-from-queue-run>"}` until it reaches a terminal state. The result includes completed paths. Omit `identifier` on `queue_run` to process the jobs waiting at startup in order. A pause or failure stops the run. Use `queue_list` again to read the current durable state.

`queue_change` takes `directory`, `identifier` and `action`. Actions are `pause`, `resume`, `cancel`, `move` and `remove`. A move also needs a zero-based `index`. An interrupted worker requires explicit resume followed by run. Completed outputs are verified before restarting unfinished ones. The queue never resumes a partially encoded movie midstream. Removing a record leaves its delivered files alone. `queue_duplicate` reviews a new `destination` for an existing delivery, then accepts the token to add a separate copy.

## Analyze and prepare media

- `review_start` takes a session, revision and `clip_id`. Poll `job_status` for `result.token`. `review_report` accepts this token and pages through the latest findings with `offset` and `limit` up to 500. Use `review_apply` with the token and `choices` such as `[{"source_index":4,"action":"mark"}]`. Only one decision per clip and source index is kept. If several corrections apply, select the rule explicitly, for example `{"source_index":4,"action":"keyframe","rule":"exposure"}`. Excluding or restoring a replaced photo removes that replacement. Save the resulting revision explicitly. See [checking photo review against human labels](CLI.md#check-photo-review-against-human-labels) for measuring misses and false alarms.
- `project_pacing` previews a duration, repair or pacing change. For measured pacing, supply `changes` or the matching photo review’s `review_token`. Inspect the proposed frame counts and repeat with the pacing preview’s own `token` to apply the edit.
- `project_bridge` takes `left_id`, `right_id`, `method` and a new `destination` outside the original photo trees. Review the gap, copy cost and source numbering. Confirm with the token, poll the job, then inspect and save the changed session. The joined edit starts excluded from delivery.
- `project_package` reviews a new portable folder. Set `portable: false` for a fixed-path consolidated copy. To include complete proxy bundles, pass `proxy_root` as one absolute cache directory or an ordered list of up to nine. Each path must be directly readable under a configured root, without symbolic links. Follow the [cache directory guidance](CLI.md#templates-and-portable-copies). Repeat with the returned token to copy, then poll the job.
- `resolve_handoff` reviews masters, optional proxies, photos and assembly files. Use `edition: "free"` or `"studio"` and `profile: "prores"` or `"dnxhr"`. Repeat with the returned token, then poll the job. See [Resolve qualification](plan/RESOLVE_QUALIFICATION.md).
- `photo_export` accepts a new folder and optional `format` and `mode`. Omit both to reuse the active photo output. A video output defaults to PNG per output tick. `ticks` includes holds and speed changes. `retained` emits each kept photo once. Choosing an animation selects ticks automatically and rejects explicit retained mode.
- `video_inspect` reads stream metadata from a regular local movie. `video_convert` uses `input_path` and `destination` for `frames`, `transcode` or `rewrap`. For both conversion and photo export, inspect `review` and `planned`, then repeat with `token`. Pass `validate_only: true` on both calls for a validation job. Grant write access to the destination parent for staging.

## Verified relink continuation

`project_relink_review` takes `session_id`, `expected_revision`, `old_path` and `new_path`, returning `{revision, review}`. `project_relink` now requires `session_id`, `expected_revision`, that nested `review`, and `choices` mapping persisted clip IDs to candidate directories. The old automatic `old_path/new_path` apply arguments are intentionally rejected. Only explicitly chosen complete candidates can apply; ambiguous matches need an explicit choice, and partial/unverified clips stay offline. Apply does not save; call `project_save` afterward. Both operations recheck configured path scopes and apply rejects stale project/candidate tokens.

Open online legacy sources and save before moving them to retain a baseline. Already-offline legacy projects without one cannot be verified. Relinking preserves the IDs of all edits sharing an original. Two independent originals cannot be relinked to the same sequence, including through folder aliases. Project saves and packaged project files must fit the 8 MiB MCP reopen limit. Choose locations outside the application’s disposable caches for durable files. See [the complete relink contract](VERIFIED_RELINK.md).

## Historical protocol qualification

**300 focused regression tests, six SDK protocol tests and three guarded native checks pass.** Protocol coverage uses official SDK 2.3.0 clients in modern and legacy modes over real stdio subprocesses, checks strict arguments/structured errors/images, and verifies EOF/SIGTERM cleanup. The native tests run candidate Python source with the unchanged installed CPU renderer: source/output frame PNGs match color-managed FFV1 references exactly, including crop, trim/retime/hold and Deflicker. The real MCP workflow creates, edits, saves and reopens a project, renders it, returns the held-frame image, refuses unauthorized paths/stale revisions/implicit overwrites, and cancels a new job while preserving the completed export.

Guarded native campaigns peak at 145.14 MiB charged memory with no swap, hard-limit/OOM event or safeguard stop. Source/test hashes, exact test names and cleanup are recorded in `benchmarks/engine/mcp-validation-2026-11-28.json`; raw artifacts and isolated SDK support modules are under ignored `build-native-mcp/qualification/`.

The first protocol run in the execution sandbox stalled on the SDK's async thread wakeup; the same minimal SDK operation worked outside that sandbox, where protocol tests pass. An initial isolated-runtime MCP collection lacked `typing_extensions`; it was preserved as a skipped/failed qualification attempt, then rerun with the existing local SDK support modules. No system dependency installation or application install was changed. These checks qualify this local source slice, not a new distributed Flatpak, GPU path, other OS, or connection to a specific desktop MCP client.

The subsequent [schema-8 identity slice](SHARED_OPERATIONS.md#schema-8-identity-continuation--28-november-2026) extends this surface with durable IDs and offline registry retention; its separate validation record qualifies the newer source. The earlier MCP counts above describe the initial adapter checkpoint.


## M3 inspector continuation

`frame_inspect(session_id, expected_revision, clip_id, source_index=0)` returns the revision and shared file metadata without changing project state. It validates the original source index and checks the individual frame against the read scope before and after inspection. Optional fields are omitted when unavailable; a missing/offline source fails explicitly.

`frame_preview` accepts `region: [x, y, width, height]` in either view. Each value is an integer. The origin is zero-based and each side must be 2–1152 pixels. Source view uses the stored photo raster. Output view uses the processed canvas. Inspect the returned `region` and `sampling` fields for `source-pixels` or `output-pixels`. Output regions also report `output_width` and `output_height`. Omitting the region yields a reduced preview. The image limit is 8 MiB.

Desktop Fit, zoom and pan are transient view state. Use [the opt-in GUI tools](#running-gui-connection) to control that viewer.

## Crop ratio locks and personal presets

Schema 10 adds the same `crop_ratio` edit field as the [CLI](CLI.md#crop-ratio-locks-and-personal-presets). GUI, CLI and MCP share the nearest-pixel ratio geometry, strict snapshot validation and immutable applied crop. See [M4 crop behavior, persistence and limits](M4_CROP.md).

| Tool | Arguments and effect |
| --- | --- |
| `crop_preset_list` | Optional `directory`; returns built-ins and saved snapshots without creating the library. |
| `crop_preset_save` | `session_id`, `expected_revision`, `clip_id`, `name`; optional `directory` and boolean `overwrite`. Writes an independent crop snapshot; no project/history revision change. |
| `crop_preset_apply` | `session_id`, `expected_revision`, `clip_id`, `name`; optional `directory`. Applies a built-in or saved crop as one undoable edit; call `project_save` separately. |
| `crop_preset_remove` | `name`, optional `directory`; returns `name` and `contents` for restoration. Applied project crops are unchanged. |
| `crop_preset_restore` | `name`, `contents`, optional `directory`; restores a removal receipt without overwriting a later preset. |

Saved preset Save/Apply require available source metadata. Source reads and library reads/writes must satisfy their respective configured roots; the default config folder receives no implicit permission. An explicit scoped `directory` is useful for automation. Built-in application does not touch the preset library. Library writes use atomic publication and nonblocking cooperating Linux locks; busy operations return a retryable `BlockingIOError`. Undo receipts remain the caller's responsibility. No GUI attachment or new media worker protocol is involved.

## Pan & Zoom

The existing revision-checked `project_edit` accepts the same per-clip `pan_zoom` patch as the [CLI](CLI.md#pan--zoom), including atomic `{"swap":true}`. No additional tool family or GUI attachment is needed. `project_inspect` returns the effective fields; project history, save/reopen and verified relink retain them. Crop and motion may be supplied together in one atomic patch.

`frame_preview` output frames use the edited output clock, including retiming and final holds; source view bypasses motion. `render_validate` and render jobs use shared bounds/aspect validation and the native RGB16 path (CPU, or CUDA geometry when the processing backend allows it). Invalid framing fails rather than being silently clamped. Capabilities expose Pan & Zoom support and its CPU backend. All existing path scopes, immutable jobs, expected revisions, cancellation and overwrite rules apply. See [M4 Pan & Zoom](M4_PAN_ZOOM.md) for pixel/GUI/protocol evidence and remaining limits.


## Straighten, perspective and Transform

Use revision-checked `project_edit` with `clip` and a partial `straighten` object containing the [CLI Straighten fields](CLI.md#level-straighten-and-perspective). No additional tool family is needed. `capabilities` advertises this edit surface and the current project schema; `project_inspect` exposes the persisted values. Horizon-only patches derive the angle, angle-only patches clear the horizon, and partial opposing-edge guides can be saved while constructing a perspective correction. Invalid types, non-finite values and completed invalid guides reject the whole edit without advancing its revision.

The shared operation preserves other clip edits and keeps bypassed values for later re-enabling. `project_history`, save/reopen and verified relinking retain the correction. Correction runs before Crop and Pan & Zoom on a fixed source-sized canvas; numeric crop and motion rectangles do not move when correction changes. Source `frame_preview` remains uncorrected; output preview and native CPU export apply the stored correction. Source-aware validation rejects out-of-image guides, and all existing revision, path-scope, immutable job, cancellation and overwrite rules remain in effect. For flips, position, rotation and piece-specific overrides, use the [Transform fields](CLI.md#transform).


## Warp

Use `project_edit` with `clip` and the same partial `warp` object documented by the [CLI](CLI.md#warp). `capabilities` exposes Warp support and the current project schema; `project_inspect` returns the effective mesh fields. No extra tool family or GUI connection is required. Reset with `warp_points:[]`; bypass with `warp_enabled:false`. Grid changes preserve edited anchors, including anchors hidden by the new grid, and the outer edges are always pinned.

Malformed fields, non-finite values, duplicate anchors and exceeded storage limits reject the entire edit without advancing its revision. Offline editing validates structure; preview/render validation uses actual source dimensions to enforce the conservative global deformation bound. It can reject a structurally valid mesh that is too strong. `frame_preview` source view remains raw, while output preview and native CPU render jobs apply Straighten, Warp and then Crop/Pan & Zoom. Save/reopen, history, relinking and existing file-scope/cancellation/overwrite rules retain the per-clip mesh. GPU Warp and GUI attachment are not added by this interface.


## Lens Correction

Existing `frame_inspect` returns `lens_profiles` calibration snapshots and a `lens_profile_unavailable_reason` when compatible profiles cannot be offered. Discovery uses the same metadata and bundled profile selection as the GUI and CLI, respects source read scopes, and does not change project revision or selection. Missing camera/lens/focal data does not trigger an automatic guess.

Use the existing revision-checked `project_edit` with `clip` and a partial `lens` object: `lens_profile` (one complete snapshot or `null`), `lens_manual_enabled` (boolean), and `lens_manual_amount` (finite −0.25 to 0.25). See the [CLI fields and profile workflow](CLI.md#lens-correction). Profile presence activates its correction independently of the manual switch. Manual bypass retains its amount; clearing a profile retains manual settings. `capabilities` reports Lens support and the current project schema.

Snapshots are immutable saved calibration data with source provenance, not dynamically resolved labels or authenticated database membership. Invalid fields reject the whole edit; offline editing validates structure, and source-aware preview/render validation checks actual compatibility and geometry. History, save/reopen, verified relinking, immutable jobs, cancellation and existing path/overwrite protections retain their behavior. Output previews compose Lens before Straighten/Warp/framing in the native CPU path; source previews remain raw. No new tool family, GUI attachment or GPU Lens capability is introduced.

## Timing timelines

`timeline_inspect(session_id, expected_revision, clip_id?, output_frame?)` returns `mode`, `output_fps`, `output_frames`, `duration` and `spans`. Spans retain saved checked-clip order and include `clip_id`, `reference`, zero-based `start_frame`, exclusive `end_frame`, `moving_frames` and `hold_frames`. Optional `output_frame` adds a resolved `position` with global tick, clip ID, local output tick, original source index and hold state. Combined mode includes all checked clips; separate mode shows the active checked clip or the first checked clip. An explicit `clip_id` inspects that checked clip alone. No edit or selection change occurs.

`frame_preview` accepts either the existing `clip_id` or `timeline:true`, never both. With `timeline:true`, `output_frame` is a global tick in the same mode-aware timeline. The job uses the existing native per-clip preview operation; polled results preserve local frame metadata and add `timeline_position` with the global frame/count and resolved clip/local/source/hold values. Requests retain revision checks, path scopes, one-media-job admission and cancellation. Invalid ticks, empty selections and unavailable checked clips fail before media work. This temporal inspection does not replace `render_validate` for the common combined output contract.

## Application preferences

See [M6 Preferences](M6_PREFERENCES.md) for the shared settings, persistence, revision checks, runtime effects and remaining limits. Use `preferences_get` and `preferences_set`; writes require the current preference revision. Remembered folders must be inside the configured file scope. No project session is changed.

## Delivery presets

`delivery_preset_list`, `delivery_preset_save`, `delivery_preset_apply`, `delivery_preset_remove` and `delivery_preset_restore` share the GUI/CLI library. Optional `directory` selects a scoped library. Save/apply require `session_id`, `expected_revision` and `name`; save optionally accepts `overwrite`. Apply creates one undo step and requires a separate `project_save` for persistence. Remove returns `name`/`contents`; pass these to restore, which cannot replace a newer preset. Built-ins are immutable and may be applied without library access. See [M6 delivery presets](M6_DELIVERY_PRESETS.md).

## Delivery profiles and storage preflight

`capabilities.delivery_profiles` exposes the same software profile catalog as GUI and CLI, including IDs, pixel formats, containers and CRF/fixed-quality behavior. Use `project_edit` with `settings.codec_id` to select a profile. New profiles persist in projects and delivery presets. `render_validate` and `render_start` share output write-access and 5 GiB free-space admission checks before processing. Validation may create the output directory and a temporary write probe; it does not publish an encoded file. Catalog membership does not replace actual runtime preflight. See [M6 profiles/preflight](M6_DELIVERY_PROFILES.md), and the subsequently qualified [HEVC Main 10 runtime](M6_RUNTIME_BRIDGE.md).

## Running-GUI connection

Passing `--gui-socket PATH` enables the explicit `gui_inspect`, `gui_edit`, `gui_history`, `gui_viewer` and `gui_capture` tools for an opted-in GUI process. Existing `project_*` sessions remain independent. The GUI separately requires `TIMELAPSE_GUI_READ_ROOTS` and `TIMELAPSE_GUI_WRITE_ROOTS`, JSON lists of existing absolute directories fixed at GUI startup. Reads may be `[]`; writes must be nonempty and also permit reads. No home-folder access is implicit. Missing/invalid roots or socket startup failure leave the GUI usable and show an unavailable-automation toast.

Before dispatch, the bridge rejects any MCP read/write root outside the matching GUI ceiling. Accepted narrower scopes remain narrow; the GTK handler applies them before exposing state or changing files. Project and viewer revision checks detect human edits/navigation; captures return actual displayed pixels as MCP image content. See [GUI automation](M6_GUI_AUTOMATION.md) for setup and limits. This ceiling is a source audit follow-up, separate from the earlier installed qualification.

## Running-GUI file, playback and export actions

Use `gui_viewer` with `{"workspace":"Export"}` for Deliver, then refresh the viewer revision and use `{"view":"output","zoom":"actual"}` for a 1:1 check. Other workspaces are `Sequences`, `Framing` (Edit) and `Timing`. Check `viewer.viewports.output.visible`, `preview_ready`, `quality` and `final_result` before capturing the displayed result.

`gui_file`, `gui_playback`, `gui_export` and `gui_operation` extend the opt-in GUI bridge. File, playback and export actions require the inspected GUI session and project revision. File and export operations return an ID to poll with `gui_operation`. New and Open may replace the GUI session identity. Use `gui_file` action `add` for another folder. Action `import` requires `discard: true` to replace an existing source, even just after saving. For in-place format migration use `allow_upgrade: true` on action `save`. Unsaved replacement and overwrites require explicit `discard` or `overwrite`.

`gui_export` starts or cancels an immediate GUI export. Use `queue_change` with `action: "cancel"` for queued work. Keep write access to the reviewed destinations when polling or cancelling. Corrected photos need a new folder and access to its parent for staging. While a custom size or start timecode is unfinished, you can still inspect the committed state, stop playback or cancel an immediate export. Finish or clear the pending fields before editing. See [GUI actions](M6_GUI_ACTIONS.md) for action fields, verified relinking, result scopes and latest-operation retention.

## Historical installed qualification branch

The x86_64/Python 3.14 candidate includes the pinned MCP SDK. A stdio client can use `flatpak` as its command and this argument prefix:

```text
run --user io.github.reelmesh.PyTimelapseMaker//m6-qualification mcp
```

Append the required `--write-root` and `--cache-dir`, any `--read-root` flags and the optional `--gui-socket`. The current GUI source must separately opt in with `TIMELAPSE_GUI_SOCKET` and the two JSON root variables above; use a private mode-0700 directory visible at the same path to both processes. Do not use the sandbox-private `/tmp` for a host client. The existing Flatpak home filesystem permission does not grant bridge access beyond its configured roots. Foundation remains the default installation; [qualification and limits](M6_RUNTIME_BRIDGE.md) describe the separate candidate and do not qualify this later source change.

### NVIDIA hardware delivery

`capabilities.delivery_profiles` now includes three explicit NVIDIA NVENC IDs with `hardware: true` and `quality: cq`: `h264_nvenc_mp4`, `h265_nvenc_mp4`, `h265_nvenc_10bit_mp4`. Select a profile through `project_edit` / `gui_edit`; the existing saved `crf` field means CQ 0–51 for these profiles. `render_validate` checks the actual runtime/device; unavailable devices fail without software substitution. CPU image processing plus NVENC still requires native GPU memory containment. The [local NVIDIA gate](M6_HARDWARE_ENCODING.md) records actual CLI/stdio-MCP exports, device limits and tradeoffs.

## Functional workflow corrections — 1 December 2026

`lens_catalog(camera?)` returns the bundled camera/lens names. `frame_inspect` accepts optional `lens_selection:{camera,lens,focal}` and returns `selected_lens_profile` without editing. Apply it via the existing `project_edit` or `gui_edit` lens patch. Explicit overrides and centred sensor-crop limits match the [CLI](CLI.md#functional-workflow-corrections--1-december-2026).

`project_edit` and `gui_edit` accept the exclusive `framing_transfer:{source,targets,tools}` patch. The same validated atomic operation serves GUI Copy/Paste and CLI; existing revision, source-scope and busy-session protections remain in force. Schema 15 retains disabled End Hold durations.
