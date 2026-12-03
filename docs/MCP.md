# Local MCP automation

The initial MCP server exposes the shared project, edit and media-job operations over **stdio only**. It does not attach to a running desktop window or open a network listener. Project sessions belong to the server process; save before closing a session or ending the process.

The optional dependency is the [official Python MCP SDK](https://github.com/modelcontextprotocol/python-sdk), with `mcp>=2.3,<3` declared in `pyproject.toml`. SDK **2.3.0** is the tested version. Install it into the Python environment that runs the server:

```sh
python -m pip install 'mcp>=2.3,<3'
python -m timelapse_maker mcp \
  --read-root /absolute/path/to/photos \
  --write-root /absolute/path/to/jobs-and-exports \
  --cache-dir /absolute/path/to/jobs-and-exports/.preview-cache
```

`python -m timelapse_maker.mcp_server` is the equivalent direct module entry point. The ordinary CLI and GUI do not require the SDK, and `mcp --help` works without it. This dependency command does not install GTK, the native renderer, FFmpeg or its libraries. Preview, cropped/Deflicker/combined export need the existing qualified native environment and resource containment; plain exports can use the existing FFmpeg fallback.

Use the same command and argument array in the MCP client's stdio-server configuration. Set its working directory to the source checkout when running from source. The foundation/default Flatpak does not contain this adapter. The separate `m6-qualification` branch now packages and qualifies it; see [installed runtime/bridge](M6_RUNTIME_BRIDGE.md).

## File scope and lifecycle

- `--write-root` is required and repeatable. Its contents are also readable. `--read-root` adds optional read-only roots and is repeatable. Grant only the folders the job needs.
- `--cache-dir` is required and must be inside a write root. Tool paths must be absolute; tilde expansion is supported by the shared scope checks.
- Tool arguments and client-provided protocol roots cannot expand these startup permissions. Project references, scans, symlinks, output paths and caches are checked through the shared file scope. This is application access control for trusted local folders, not an OS sandbox against another process concurrently replacing filesystem entries.
- Project saves use `.tlmaker`, content-conflict checks, local writer locks and atomic publication. Replacing an unrelated project or existing video requires an explicit `overwrite: true`; stale edits are still rejected.
- There are at most eight open projects, 100 undo steps per project, sixteen retained jobs and one active media job. Logs and retained preview bytes are bounded. Four MCP handlers may execute concurrently.
- EOF, SIGTERM and SIGINT close the service, cancel active media work and wait for cleanup. Closing a project session discards its unsaved state; it does not delete a saved file. Restarting invalidates session and job IDs; clip IDs persist in saved schema-8 and newer projects; schema 9 also records source identity.

The SDK handles the [2026-07-28 per-request protocol and legacy negotiation](https://py.sdk.modelcontextprotocol.io/whats-new/). The adapter uses the SDK's [low-level Server](https://py.sdk.modelcontextprotocol.io/advanced/low-level-server/) to publish strict Pydantic schemas and return structured errors plus preview images. No custom JSON-RPC implementation is used.

## Operations

| Tool | Use |
| --- | --- |
| `capabilities` | Inspect operation names, renderer availability, limits and allowed roots. |
| `project_create`, `project_open`, `project_inspect`, `project_close` | Manage independent project sessions and inspect their current state. |
| `project_scan` | Refresh sources or import a new folder. |
| `project_edit` | Apply settings, inclusion/order, active clip, crop, timing, Pan & Zoom, Straighten, Warp and Lens Correction edits. |
| `project_history` | Undo or redo one edit. |
| `project_relink_review` | Compare replacement candidates against saved source identity without changing references. |
| `project_relink` | Recheck a review and explicitly chosen complete candidates, then retain edits in one undo step. |
| `project_save` | Save the current project with conflict and overwrite checks. |
| `render_validate` | Run cancellable native first-frame/output-contract preflight without rendering; inspect planned paths and unchecked items. |
| `render_start` | Start a render from an immutable project snapshot. |
| `frame_inspect` | Read bounded source-file metadata using a clip ID and zero-based source index. |
| `frame_preview` | Request a source or output frame, optionally an unscaled source region. |
| `job_status`, `job_cancel` | Inspect progress/results or cancel a job. |

Inspect tool schemas through `tools/list`; unknown arguments, string booleans and non-integer revisions fail. Edits, history changes, relinking, scans, saves and media requests require the latest `expected_revision`. Closing a session intentionally discards its unsaved state. A stale request returns a `ConflictError`; inspect current state and decide whether to retry. Rescans that only refresh availability do not change the document revision; newly registered clips or first-time source baselines do. Clip IDs persist through edits, relinking, undo and save/reopen. New saves use schema 14 and preserve schema-8 UUIDs and schema-9 source identity. Save migrated legacy projects and newly discovered clips before relying on IDs across processes. Older foundation builds cannot open schema-14 saves; retain an older original with Save As if needed.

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


## Verified relink continuation

`project_relink_review` takes `session_id`, `expected_revision`, `old_path` and `new_path`, returning `{revision, review}`. `project_relink` now requires `session_id`, `expected_revision`, that nested `review`, and `choices` mapping persisted clip IDs to candidate directories. The old automatic `old_path/new_path` apply arguments are intentionally rejected. Only explicitly chosen complete candidates can apply; ambiguous matches need an explicit choice, and partial/unverified clips stay offline. Apply does not save; call `project_save` afterward. Both operations recheck configured path scopes and apply rejects stale project/candidate tokens.

Open online legacy sources and save before moving them to retain a baseline. Already-offline legacy projects without one cannot be verified. New schema-9 metadata grows with frame count; saves exceeding the existing 8 MiB MCP reopen limit fail before publication. See [the complete relink contract](VERIFIED_RELINK.md).

## Qualification of this source slice

**300 focused regression tests, six SDK protocol tests and three guarded native checks pass.** Protocol coverage uses official SDK 2.3.0 clients in modern and legacy modes over real stdio subprocesses, checks strict arguments/structured errors/images, and verifies EOF/SIGTERM cleanup. The native tests run candidate Python source with the unchanged installed CPU renderer: source/output frame PNGs match color-managed FFV1 references exactly, including crop, trim/retime/hold and Deflicker. The real MCP workflow creates, edits, saves and reopens a project, renders it, returns the held-frame image, refuses unauthorized paths/stale revisions/implicit overwrites, and cancels a new job while preserving the completed export.

Guarded native campaigns peak at 145.14 MiB charged memory with no swap, hard-limit/OOM event or safeguard stop. Source/test hashes, exact test names and cleanup are recorded in `benchmarks/engine/mcp-validation-2026-11-28.json`; raw artifacts and isolated SDK support modules are under ignored `build-native-mcp/qualification/`.

The first protocol run in the execution sandbox stalled on the SDK's async thread wakeup; the same minimal SDK operation worked outside that sandbox, where protocol tests pass. An initial isolated-runtime MCP collection lacked `typing_extensions`; it was preserved as a skipped/failed qualification attempt, then rerun with the existing local SDK support modules. No system dependency installation or application install was changed. These checks qualify this local source slice, not a new distributed Flatpak, GPU path, other OS, or connection to a specific desktop MCP client.

The subsequent [schema-8 identity slice](SHARED_OPERATIONS.md#schema-8-identity-continuation--28-november-2026) extends this surface with durable IDs and offline registry retention; its separate validation record qualifies the newer source. The earlier MCP counts above describe the initial adapter checkpoint.


## M3 inspector continuation

`frame_inspect(session_id, expected_revision, clip_id, source_index=0)` returns the revision and shared file metadata without changing project state. It validates the original source index and checks the individual frame against the read scope before and after inspection. Optional fields are omitted when unavailable; a missing/offline source fails explicitly.

`frame_preview` additionally accepts `region: [x, y, width, height]` with `view: "source"`. Coordinates are stored-raster source pixels; width/height are 2–1152 and each coordinate is a strict integer. Native source bounds are checked. The PNG contains original-scale RGB48 pixels, and metadata reports the region and `sampling: "source-pixels"`. The request remains a cancellable job with an immutable project/region snapshot and the existing 8 MiB image transport cap. Output view plus a region is rejected. Omitting region preserves the existing reduced source/output preview behavior.

The GUI's Fit/zoom/pan state is transient view state, not a project edit or a remote GUI-control API. CLI/MCP inspect the same metadata and source-region pixels; GUI attachment remains an M6 task. See [M3 workspace acceptance](M3_WORKSPACE.md).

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


## Straighten, perspective and Flip

Use revision-checked `project_edit` with `clip` and a partial `straighten` object containing the [CLI Straighten fields](CLI.md#straighten-perspective-and-flip). No additional tool family is needed. `capabilities` advertises this edit surface and the current project schema; `project_inspect` exposes the persisted values. Horizon-only patches derive the angle, angle-only patches clear the horizon, and partial opposing-edge guides can be saved while constructing a perspective correction. Invalid types, non-finite values and completed invalid guides reject the whole edit without advancing its revision.

The shared operation preserves other clip edits and keeps bypassed values for later re-enabling. `project_history`, save/reopen and verified relinking retain the correction. Correction runs before Crop and Pan & Zoom on a fixed source-sized canvas; numeric crop and motion rectangles do not move when correction changes. Source `frame_preview` remains uncorrected; output preview and native CPU export apply the stored correction. Source-aware validation rejects out-of-image guides, and all existing revision, path-scope, immutable job, cancellation and overwrite rules remain in effect. GUI attachment and GPU correction are not added by this surface.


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

`gui_file`, `gui_playback`, `gui_export` and `gui_operation` extend the opt-in GUI bridge. File/playback/export actions require the inspected GUI session and project revision. File/export operations return promptly with an ID; poll `gui_operation`, not the headless `job_status`. New/Open may replace the GUI session identity. Unsaved replacement and overwrites require explicit `discard`/`overwrite`; stop/cancel remain available during preparation. See [GUI actions](M6_GUI_ACTIONS.md) for action fields, verified relinking, result scopes and latest-operation retention.

## Installed qualification branch

The x86_64/Python 3.14 candidate includes the pinned MCP SDK. A stdio client can use `flatpak` as its command and this argument prefix:

```text
run --user io.github.reelmesh.PyTimelapseMaker//m6-qualification mcp
```

Append the usual explicit read/write roots and optional `--gui-socket`. The current GUI source must separately opt in with `TIMELAPSE_GUI_SOCKET` and the two JSON root variables above; use a private mode-0700 directory visible at the same path to both processes. Do not use the sandbox-private `/tmp` for a host client. The existing Flatpak home filesystem permission does not grant bridge access beyond its configured roots. Foundation remains the default installation; [qualification and limits](M6_RUNTIME_BRIDGE.md) describe the separate candidate and do not qualify this later source change.

### NVIDIA hardware delivery

`capabilities.delivery_profiles` now includes three explicit NVIDIA NVENC IDs with `hardware: true` and `quality: cq`: `h264_nvenc_mp4`, `h265_nvenc_mp4`, `h265_nvenc_10bit_mp4`. Select a profile through `project_edit` / `gui_edit`; the existing saved `crf` field means CQ 0–51 for these profiles. `render_validate` checks the actual runtime/device; unavailable devices fail without software substitution. CPU image processing plus NVENC still requires native GPU memory containment. The [local NVIDIA gate](M6_HARDWARE_ENCODING.md) records actual CLI/stdio-MCP exports, device limits and tradeoffs.

## Functional workflow corrections — 1 December 2026

`lens_catalog(camera?)` returns the bundled camera/lens names. `frame_inspect` accepts optional `lens_selection:{camera,lens,focal}` and returns `selected_lens_profile` without editing. Apply it via the existing `project_edit` or `gui_edit` lens patch. Explicit overrides and centred sensor-crop limits match the [CLI](CLI.md#functional-workflow-corrections--1-december-2026).

`project_edit` and `gui_edit` accept the exclusive `framing_transfer:{source,targets,tools}` patch. The same validated atomic operation serves GUI Copy/Paste and CLI; existing revision, source-scope and busy-session protections remain in force. Schema 15 retains disabled End Hold durations.
