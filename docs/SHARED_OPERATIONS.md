# Shared operations and initial CLI

28 November 2026, source continuation from `e0c8296` on `codex/shared-operations`. This slice implements the handoff's first M2 workflow. It is not a release or an update to the installed foundation Flatpak.

Latest source continuation: [M3 verified relinking](VERIFIED_RELINK.md) adds schema-9 source records and shared review/recheck/apply operations, using the same identities/history and CLI/MCP layers. Dated schema-8 details below describe the earlier identity checkpoint.

## Behavior

`operations.py` owns scanning a project, importing a folder, collecting an editor snapshot, session mutations and guarded project-file writes. The GUI delegates its scanning/editor snapshot/save paths to these operations. `ProjectSession` reuses `ProjectHistory`, retains at most 100 undo snapshots, increments a session revision on edits/undo/redo and rejects stale expected revisions. Viewing and export inclusion remain independent; per-clip edits and offline references survive selection changes. Schema 8 stores a UUID registry independently of clip inclusion, active view and crop/timing overrides. IDs survive save/reopen, relinking and undo; schemas 1–7 migrate on load without modifying the source file.

`ProjectFile` checks content fingerprints before saving and serializes cooperating local Linux writers with a persistent sibling `.filename.lock` file. A conflicting save leaves the disk version and unsaved editor state intact. Save As can explicitly replace another project; ordinary Save cannot silently overwrite external edits. Atomic publication remains in `_storage.py`. Locks are advisory: an unrelated application ignoring them can race a replacement. Non-Linux file locking is not implemented.

`rendering.py` owns ordered output planning, validation, native queue preflight, separate/combined rendering, Deflicker sessions, cancellation and completed/failed output reporting. GUI and CLI consume the same immutable project snapshot and existing native worker. CPU/GPU algorithms, image precision, timing semantics and resource limits are unchanged. Export still pauses/releases playback and never restarts it automatically.

Existing outputs require explicit overwrite intent: the GUI shows a Cancel/Replace confirmation; CLI requires `--overwrite`. Native jobs receive that policy through final publication. Legacy FFmpeg jobs now render to private same-directory scratch, then publish using atomic replacement or a no-clobber hard link. Failed or cancelled jobs retain earlier exports. Cropped exports require the native renderer's bounds checks, avoiding FFmpeg's silent crop-position clamping.

The [CLI guide](CLI.md) documents `scan`, `create`, `inspect`, `edit` and `render`, JSON results, partial edit files and exit codes. `python -m timelapse_maker` opens the desktop; subcommands load no GTK. Meson and the launcher include the new modules, but the currently installed application is unchanged.

## Validation

**231 focused Python tests pass.** They cover bounded history, revision conflicts, offline scanning, GUI/headless edit-state parity, cooperating-process saves, concurrent edits during asynchronous save, export confirmations, failure recovery, native overwrite arguments, fallback atomic publication and CLI contracts. Syntax and whitespace checks pass.

**Eight distinct guarded native/GUI checks pass.** Guarded candidate-source checks use the installed native renderer/libraries with the new Python source; they are not installed-build acceptance. Synthetic 16-bit TIFF exports verify identical GUI/CLI decoded pixels and frame counts for crop, trim, retime and hold. Repeat CLI rendering refuses overwrite and preserves existing bytes. Actual Wayland checks cover scan cancellation, save/reopen, native batch preflight, and separate/combined success, queued cancellation and failure recovery.

The new confirmation was captured at 1440 × 960, 1180 × 760 and maximized 1920 × 1048 and compared with the approved Export composition. The centered native dialog has visible Cancel/Replace actions and cancellation preserves the output. The underlying two-column workspace is unchanged; the compact view needs scrolling to see lower progress/log content. User visual acceptance remains open.

The guarded campaigns peaked at **510.86 MiB** charged memory with no swap, limit/OOM event or guard stop. Cleanup found no media workers or private job scratch; the installed Flatpak commit is unchanged.

Raw reports, screenshots, source hashes and launchers are under ignored `build-native-operations/qualification/`. The first visual run found a missing `Gtk` import in the test; it was fixed and the visual/lifecycle rerun passed. The failed report is retained. Compact evidence is in `benchmarks/engine/shared-operations-validation-2026-11-28.json`.

## Next boundaries

At this initial checkpoint M2 was incomplete; the subsequent [M2 acceptance continuation](M2_ACCEPTANCE.md) now passes the Linux/CPU source gate. The subsequent [local MCP slice](MCP.md) now implements scoped sessions, atomic edits, cancellable jobs and frame inspection. Persisted identity/migration and offline final-override retention are implemented. The acceptance continuation closes the semantic/convention and current shared-operation parity checks; connected GUI sessions and full future-feature operation coverage remain later work. CLI invocations have independent sessions but can address the same saved clip IDs. History is bounded by count, not bytes; registry and catalog size still grow with discovered clips.

Headless edit/save validates settings and known frame counts; source-image crop dimensions are checked at native render preflight. Native availability remains a prerequisite for crop, Deflicker and combined export. New GPU/platform qualification, broad format testing, long soaks, portable packaging and a new installed bundle were not part of this slice.


## Schema 8 identity continuation — 28 November 2026

`Project.clips` stores UUID/reference pairs. References retain the existing directory/prefix/suffix/first-number/padding lookup, and existing crop/timing/export planning semantics remain unchanged. IDs identify project clips, not verified media content: relinking still needs M3 candidate verification. Different projects may assign different IDs to the same files.

Every referenced or scanned clip enters the registry, including unselected clips with default settings. Clearing the last crop/timing override or going offline no longer drops that clip. Exact-directory relink moves its reference without changing the ID and refuses collisions. Schema-8 loading rejects missing, incomplete, duplicate or invalid registries instead of silently repairing identity. Legacy IDs become durable when saved; separate loads of an unsaved legacy project can assign different migration IDs.

New catalog entries are document changes with revision/history; unchanged rescans are not. Importing a different folder retains the existing replacement behavior and starts a new registry; Undo restores the previous registry. GUI history restoration refreshes only registered clips, including same-root discovery and external-folder relink, preserving redo and avoiding accidental UUID regeneration. MCP scope/clip limits include registry-only offline clips. CLI/MCP can use saved IDs across reopen; session/revision/job tokens remain transient.

**Compatibility:** new saves use schema 8. Older application builds, including the unchanged installed foundation build, cannot open them. Use Save As to retain an older-format original when working between builds. Opening alone does not rewrite a project. No source media, renderer, dependency installation or installed application was changed.

The identity slice passes 331 focused regression tests and six real SDK protocol checks. Guarded native tests verify GUI/CLI saved-state and decoded-output parity plus the real MCP render/preview/cancel workflow. A third guarded check exercises the actual Wayland window through same-root discovery, Undo/Redo and save/reopen; all three pass. Charged peak across these runs is 182.47 MiB with no swap/limit/OOM event or safeguard stop. See `benchmarks/engine/identity-validation-2026-11-28.json` for the final qualification scope and hashes. This is not closure of the full M2 or release gates.


## Standalone native preflight and M2 conventions — 28 November 2026

`render_project(..., validate_only=True)` is the shared validation operation behind CLI `validate` and MCP `render_validate`. The GUI's normal export continues through this same preflight path. It validates selected references, settings/timing, existence of source files, output collisions/source protection and explicit overwrite intent, then runs native preflight for each separate output or the complete combined manifest. Combined dimensions/pixel-format/sample-aspect/color mismatches fail before analysis. It returns planned paths, progress, cancellation/failure and no completed outputs; separate and combined validation exit before Deflicker analysis and encoding/publication. No new GUI control or native algorithm was added.

Validation requires the native renderer; it does not claim equivalent preflight for the legacy fallback. `unchecked` explicitly declares **full-source decoding**, **Deflicker analysis and reference-area bounds**, and **final output writability/free space**. The native check decodes the first included frame and opens the encoder/output contract in memory. Later corrupt frames, an invalid analysis region or destination/resource failures may still prevent rendering. Destination/cache folders can be created; private manifests/filter/job scratch are removed. Overwrite intent does not authorize a validation job to replace an existing export. A subsequent render revalidates its own snapshot.

**Verified:** 351 focused regressions, six SDK protocol checks and five guarded native workflow checks pass. These include CLI separate/combined preflight with enabled Deflicker but no analysis, existing-file preservation, combined-canvas rejection, GUI/CLI saved-state/pixel parity and actual MCP preflight/render/preview/cancel. Charged peak is 155.17 MiB with no swap/limit/OOM event or safeguard stop. Evidence: `benchmarks/engine/preflight-validation-2026-11-28.json`. Candidate Python source uses the unchanged installed CPU renderer; this is not an installed release or new hardware qualification.

The existing M2 conventions are now recorded together:

| Area | Current contract and owning source |
| --- | --- |
| Clip/frame references | `SequenceRef` describes directory/prefix/suffix/first file number/padding; schema-8 UUID is independent. Sequence frame offsets are zero-based and do not equal numbered filenames (`project.py`, `engine.py`). |
| Crop coordinates | Source-pixel rectangle, top-left origin, before delivery scaling. Viewer fitting does not alter the saved rectangle (`framing.py`, `engine.crop_filter`, native geometry). EXIF orientation does not rotate/flip the stored raster; see the orientation policy below. |
| Trim | Core In/Out are zero-based and inclusive; absent Out means the final source frame. Trim UI displays one-based positions and converts at the boundary (`TimingMap`, `timing_ui.py`). |
| Retime/rounding | Moving count, hold count and timestamps round half up; moving count is at least one. Integrated node curves and legacy presets feed the same map. When source timestamps share an output tick, select the last source frame at that tick (`TimingMap`, `retime.py`). |
| Hold | Append after moving output; repeat the final mapped/processed moving frame, rather than re-evaluating motion or assuming the last filename is sampled (`TimingMap.source_index`). |
| Combined output | Selected order belongs to Sequences; separate files remain default. Per-clip input timing/crop/correction uses one common output codec/rate. Native preflight rejects incompatible resulting dimensions, pixel format, sample aspect or color metadata. No automatic fit/stretch is added to reconcile clips. |
| Scaling | Original/blank custom dimensions preserve cropped size; fixed-width presets preserve aspect with an even computed height. Explicit custom width and height request exactly those dimensions and can change aspect (`engine.scale_filter`). Automatic canvas-fit choices remain future work. |

**Subsequent closure:** the orientation continuation below closes the bounded still-image parity check, and [M2 acceptance](M2_ACCEPTANCE.md) closes the remaining source-level semantic/operation matrix. M3 verified relinking/workspace recovery is next. Full Preferences, geometry tools, combined timeline, GUI attachment and full automation remain in their original later milestones.


## Stored-raster orientation parity — 28 November 2026

**Policy:** source coordinates describe the pixels as stored, with a top-left origin. EXIF Orientation does not automatically rotate or flip preview/export pixels. Existing crop rectangles keep their meaning through save/reopen; no schema migration or automatic upright feature is introduced. Source files remain unchanged. This preserves the existing native viewer/export coordinate convention and makes fallback rendering agree with it.

The native shared frame preparation now removes only display-matrix side data before managed-color processing, preventing preview PNGs from being rotated later by metadata-aware readers. ICC profiles, EXIF color declarations and the existing color/precision processing remain intact. The fallback FFmpeg command and retained legacy proxy helper disable autorotation, normalize the input display matrix to identity before decode, and remove output display-matrix side data. Input normalization also prevents changing EXIF tags within a sequence from rebuilding the timing filter graph and repeating the wrong frame. Old legacy proxy caches are invalidated by the orientation policy in their metadata. The modern GUI still uses the native cache.

The executable fallback requires FFmpeg's `-display_rotation` input option and `sidedata` filter; the checked executable and probe are **8.1.3**. See the [FFmpeg option reference](https://www.ffmpeg.org/ffmpeg-all.html) for `-autorotate` and `-display_rotation`. The native worker uses its pinned private libraries and does not require the fallback's sidedata filter.

**Verified:** 362 focused Python regressions and 50 guarded native/media checks pass. The latter comprise 40 synthetic orientation cases and 10 existing preview, managed-color, GUI/CLI operation and real MCP render/preview/cancel checks. JPEG, 16-bit TIFF, 16-bit PNG and lossless still WebP cover EXIF values 1–8 plus changing tags within a sequence. Checks inspect decoded pixels, dimensions, frame order, output metadata and unchanged input bytes. Crop/source-output preview and save/reopen cases retain stored-raster rectangles; JPEG cache coverage exercises the two decoder slots. JPEG/WebP tagged outputs are compared with identical untagged inputs through each pipeline separately; this is orientation parity, not a new cross-pipeline color qualification.

A candidate CPU worker was compiled against the installed private libraries; native color assertions also pass. Successful media checks peak at **155.70 MiB** charged memory, compilation at **367.06 MiB**, with unchanged safeguards and no swap/limit/OOM event or guard stop. Initial failing baseline and intermediate fixture/timing failures are retained alongside the successful reports. The independent code review found no outstanding issue. Evidence: [orientation validation](../benchmarks/engine/orientation-validation-2026-11-28.json); raw reports and candidate binary are under ignored `build-native-orientation/qualification/`.

The candidate is **not installed**. The shared native preparation is used by preview, analysis and exports, but this slice does not requalify GPU processing, combined/Deflicker tagged-source workflows, arbitrary video/container matrices, animated WebP, new devices/platforms or real-camera/display acceptance. No new UI layout or full GUI visual acceptance was claimed. The subsequent [M2 acceptance continuation](M2_ACCEPTANCE.md) reconciles and passes the local source gate; it preserves these qualification limits.
