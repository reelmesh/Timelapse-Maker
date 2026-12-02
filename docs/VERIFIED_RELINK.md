# Verified relinking and offline recovery

28 November 2026, source continuation on `codex/shared-operations`. This is the first M3 recovery slice after the [M2 source acceptance gate](M2_ACCEPTANCE.md). It is not an installed release or completion of the whole M3 workspace milestone.

## Recovery workflow

Open a project with unavailable or incomplete sources, choose **Continue offline** to retain edits, or **Choose folder…** to inspect a replacement. The system folder picker is followed by **Review folder matches**; choosing a folder alone does not change references. The review examines the chosen directory, its immediate children and corresponding relative source directories. It does not recursively search an entire drive.

Each candidate is classified:

| Result | Behavior |
| --- | --- |
| Complete | Every expected filename and size matches, the sampled contents match, and adjacent extra frames do not change the sequence boundary. A unique complete match is selected in the review. |
| Ambiguous | More than one complete candidate exists. None is selected automatically; choose one explicitly. |
| Partial | Files are missing, have different sizes/sample contents, or adjacent extra frames change the original sequence boundary. Applying is disabled for that candidate. |
| Missing | No matching source files were found. The clip stays offline. |
| Unverified | The saved project has no source baseline. Candidate names alone cannot establish a verified replacement; applying is disabled. |

Uncheck any complete match to leave it untouched. **Apply verified matches** applies only the chosen complete candidates as one undo step; other clips retain their references and edits. Candidate files and the project are rechecked before applying. Changed files, a stale review/revision, invalid choices or collisions fail without partially changing the project. Source media and the output destination are never rewritten by relinking. **Save** remains a separate action.

Source directories containing only part of a recorded sequence now remain offline. Ordinary scanning checks expected names/sizes and does not admit shortened sequences or their fragments as replacement clips. Additional adjacent frames do not silently extend a recorded clip. Relinking does not import unrelated sequences in the replacement folder. Missing export directories no longer trigger a source-relink prompt; use the Export destination controls for those.

The GUI performs scanning, baseline capture, candidate verification and apply rechecks off the GTK thread. Existing scan cancellation/generation checks discard stale results; project revisions guard the final publication. The scrollable review virtualizes its rows, including a 1,000-row diagnostic fixture.

## Source identity and compatibility

New saves use **schema 9**. Each clip can retain a metadata baseline containing the expected filenames/file sizes and SHA-256 samples for the first, middle and last file (fewer for short clips). Hashing streams one file at a time in bounded chunks. Missing baselines are captured when online sources are imported/opened/scanned; already recorded baselines are never silently refreshed to bless changed media. Ordinary reopen/rescan does not rehash known sources.

Schemas 1–8 remain readable; existing schema-8 UUIDs survive migration. Opening does not rewrite the file. If online legacy sources acquire a baseline in memory, the project becomes dirty; save while those originals are still available to enable verified recovery later. CLI `create` saves baselines; CLI `inspect` only reports its in-memory capture. To update a legacy file deliberately, use the GUI Save action or CLI `edit` with an empty `{}` patch while the originals are online.

**An already-offline legacy project without a baseline cannot be verified by this workflow.** Locate the original media to establish and save its baseline first; otherwise continue offline. There is no unchecked path-replacement bypass in the public relink tools. Older builds cannot open schema-9 saves; retain an older original with Save As if working between builds.

This is sampled identity, not a claim of full content equality: an earlier same-size modification to an unsampled file can go undetected. External processes can also modify media after verification; source files are not locked by the application. All filenames/sizes are recorded, so metadata grows with frame count, not image resolution. MCP rejects saves above its existing 8 MiB open limit before publication; the GUI/CLI do not inherit that MCP-specific document limit.

## Shared CLI and MCP operations

Both adapters use the same `capture_sources`, `review_relink` and `apply_relink` functions as the GUI. Review is read-only. The returned token binds the project and candidate observations; apply recomputes it and accepts only explicit clip-ID-to-directory choices. UUIDs, crop, trim/hold, retime nodes, Deflicker, inclusion, export order, active clip and output mode are preserved.

```sh
python -m timelapse_maker relink-review project.tlmaker \
  --old /old/photos --candidate /archive/photos --json > review.json
python -m timelapse_maker relink project.tlmaker \
  --review review.json --choices choices.json --json
```

`choices.json` contains an object such as `{"<persisted-clip-id>": "/archive/photos/day-one"}`, using candidate directories from the report. CLI review reads the saved snapshot without capturing new identity or saving it; CLI apply saves only after complete revalidation and normal competing-writer checks. Failure leaves the original file intact.

MCP `project_relink_review(session_id, expected_revision, old_path, new_path)` returns `{revision, review}`. Pass the nested review and choices to `project_relink(session_id, expected_revision, review, choices)`, then save explicitly with `project_save`. **The earlier `project_relink` arguments `old_path/new_path` are replaced by reviewed choices.** Discover the updated strict schema with `tools/list`. Source candidates are checked against the configured roots before filesystem reads; stale revisions and out-of-scope symlinks are rejected. Review and apply are synchronous MCP requests; they do not create render jobs or expose a new job-cancellation API.

## Validation and remaining M3 work

**405 focused regressions, ten distinct guarded GUI/media checks and six MCP protocol checks pass.** The guarded campaigns peak at **292.91 MiB** charged memory, with unchanged safeguards and no swap/limit/OOM event or guard stop. Live GUI Undo/Redo returns between the offline and recovered states without losing the crop; save/reopen retains recovery. A separate open-worker check proves legacy identity capture does not overwrite the file or mark the captured baseline as already saved.

The [validation record](../benchmarks/engine/relink-validation-2026-11-28.json) records the final focused regressions, real MCP protocol/native recovery, actual GTK recovery and review-layout checks, source hashes, retained failed attempts and unchanged guards. Screenshots are retained under ignored `build-native-m3/qualification/`; the actual app dialog is compared with [the approved relink design](design/relink.png) at normal, compact and maximized sizes. The system picker remains native. The review keeps the centered heading, candidate paths/counts and lime Apply action from the reference; native response buttons stack vertically instead of the prototype’s horizontal actions. All actions remain visible at the three checked sizes, with extra rows reachable by scrolling. User visual acceptance remains open.

The first recovery campaign passes its media and actual save/move/reopen/relink checks; two review-layout tests initially fail because their test applications reused one D-Bus object path. Giving each fixture its own application ID resolves that fixture issue; failed reports are retained. Earlier focused checks caught a duplicate missing-root entry and unintended scan-order change, both corrected, plus baseline-aware fixture updates.

The [inspector/viewer/workspace continuation](M3_WORKSPACE.md) and [real-photo acceptance](M3_REAL_PHOTO_ACCEPTANCE.md) now cover those controls/states and supplied-catalog browsing. Real recovery found and fixed a shared import-root bug: reopen must follow explicitly chosen replacement folders without importing rejected siblings. Split/renamed layouts use the registered sources when no safe common root exists; partial root recovery retains the old root, while unrelated external offline clips do not block updating a fully recovered root. GUI/CLI/MCP recovered documents and preview pixels match on three copied original photos. The [format/storage/session continuation](M3_FORMAT_STORAGE_SESSION.md) additionally passes local permission/missing-parent save failures, Unicode paths, offline restoration, split-root recovery and ten-minute GUI/MCP lifecycle checks. M3 remains active for user visual acceptance, with physical storage, camera-native alternate formats and longer-duration qualification boundaries retained. Larger storage/candidate catalogs and already-offline legacy recovery remain explicit limits. Keep M4 framing, M5 combined preview/timeline and M6 Preferences/full automation/GUI attachment in their planned order. No native algorithm, GPU setting, source photo, installed Flatpak or MCP client configuration is changed here.
