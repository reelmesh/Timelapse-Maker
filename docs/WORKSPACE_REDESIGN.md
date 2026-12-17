# Workspace redesign: Media · Edit · Deliver

Branch `claude/workspace-redesign`, from `codex/ui-polish` at 2da11db. The user approved the design on 4 December 2026. The approved design system is [design/workspace/DESIGN.md](design/workspace/DESIGN.md). The interactive prototype is [design/workspace/prototype/index.html](design/workspace/prototype/index.html), and the display and scaling rule is [design/workspace/DISPLAY_REQUIREMENT.md](design/workspace/DISPLAY_REQUIREMENT.md). Where they conflict, these supersede the earlier Figcraft references in [design/README.md](design/README.md).

The work is planned in four slices. Each one is a complete, reviewable state that must pass its checks and get the user's look before the next starts:

1. **Window shell and foundations** (this checkpoint).
2. **Edit page:** Framing and Timing merge; tool rail; resizable panels; stacked Inspector wrapping the existing tool editors; viewer modes (Source / Side by side / Wipe / Result); curve panel; restyled timeline with correction badges and no track header.
3. **Media page:** Import and Sequences merge; folder tree; sequence table with export checkboxes and reordering; frame inspector.
4. **Deliver page:** render settings, output preview and render queue over the existing export code.

## Slice 1: window shell and foundations

Implemented:

- **Pages:** a bottom page bar (Media · Edit · Deliver, Alt+1/2/3), a slim header and a context strip.
  - The header has the unchanged mark, undo/redo, the project title with its save state, and Project/Save/Preferences.
  - The context strip shows the interim sub-tabs: Import/Sequences on Media and Framing/Timing on Edit. It is hidden on Deliver.
  - The five internal tabs (`window.tabs`) still drive `_show_page`, so tools, tests and GUI automation keep working. The page bar only selects them and follows them. Refusals, such as Edit before Review sequences, return the bar to the page actually shown.
- **Status in the page bar:** the hardware meters moved from Export into the page bar, next to "Originals unchanged".
- **Stylesheet:** `workspace.css` was rewritten to the design tokens.
  - Compact sizes: 12 px text, 24 px fields, 26 px buttons, 4 px corners. No panel shadows.
  - `suggested-action` is now Selection Blue. Lime appears only on `.render-action` (Export selected) and the brand.
  - All sizes are in px so the Interface scale can multiply them.
- **Icons:** two-tone symbolic icons in `timelapse_maker/icons/symbolic/` (`tm-*-symbolic.svg`). Accent parts use the `success`/`warning` classes and are coloured with `-gtk-icon-palette` from the `.fam-*` classes. GTK 4.22 does not recolour strokes in symbolic icons, so the icons are filled outlines.
- **Preferences:**
  - `interface-scale` (0.5–2.0, default 1.0). Without an explicit value, the app uses the largest scale that fits the monitor: `ui_scale.fitting_scale`, with a 1920 × 1000 design canvas.
  - `icon-style` (`color` / `mono`).
  - Both sit in an Appearance section of Preferences and are shared by the GUI, CLI and MCP.
  - `ui_scale.InterfaceScale` scales the stylesheet's px values. It also multiplies the system `gtk-xft-dpi` value instead of replacing it, so Large Text still applies to text without a px size.
- **Drawing colours:** custom-drawn colours (overlays, guides, playheads, curves, timeline) use `timelapse_maker/palette.py` roles instead of hard-coded lime and green.

Not yet changed: page contents. Import, Sequences, Framing, Timing and Export keep their current layouts inside the new shell, and slices 2–4 replace them. The Framing toolbar still has its own Undo/Redo next to the new header buttons; slice 2 removes them.

### Known limits

- The Interface scale reaches only the stylesheet (px sizes) and text that has no px size. Spacing, margins and icon pixel sizes set in Python stay at 1×, and so do the sizes of custom-drawn widgets. Slices 2–4 should read `ui_scale.current_scale()` as they rebuild each page.
- Large Text does not change px-sized CSS text. That matches the previous stylesheet, which also used px. A Large Text change made while the app is running applies after a restart.
- The automatic fit is computed when the window maps and whenever it enters a monitor. Reset to defaults clears the stored scale, so the automatic fit applies again.
- Guides are not yet backed by the dark hairline that DESIGN.md asks for. That comes in slice 2, with the viewer overlays.

## Slice 2: Edit page

Implemented:

- **One Edit page.** Framing and Timing no longer show as tabs; the context strip appears only on Media. Internally the 'Framing' and 'Timing' stack pages remain, so `window.tabs`, tests and automation work as before. A shared `edit_body` moves between them in `_show_page`.
- **Layout:** tool rail | viewer bar, stage and curve panel | Inspector, with the timeline full width beneath. The Inspector (352 px) and the curve panel (250 px) sit in `Gtk.Paned`s and can be resized.
- **Tool rail** (`inspector_ui.ToolRail`): Frame (Crop, Pan/Zoom, Level, Warp, Lens) and Time (Trim, Retime, Deflicker). Shortcuts C Z S W L T R D apply on the Edit page when no text field has focus. A dot marks corrections applied to the clip. The rail drives the existing `framing_tool` and Trim/Retime/Deflicker toggles and follows them back, including refusals.
- **Inspector** (`inspector_ui.Inspector`): clip header, then every correction in processing order (`timeline.EDIT_KINDS`) with a one-line summary and an applied dot. The active tool expands with its existing editor, reflowed into a narrow form. Clicking another row selects that tool.
- **Viewer bar:** clip picker, Source / Side by side / Wipe / Result, Before, guides and Copy/Paste framing. Wipe uses the existing split compare (`split_button`). The duplicate Framing Undo/Redo is gone; the header has them.
- **Curve panel:** under the viewer for Retime (speed curve) and Deflicker (brightness). The graphs are the existing ones, moved out of their editors.
- **Timeline** (`timeline_ui`): HH:MM:SS:FF ruler, no track header, correction badges in the tool family colours (neutral with Monochrome icons), hatched trim notches, an amber hold bar, and a transport row with a large timecode. Drag-to-reorder now starts in the clip title band, under the ruler.

Not yet in slice 2:
- The transport is in the timeline header, not under the viewer as in the prototype.
- No thumbnails inside timeline clips.
- No per-row enable switches or resets, and no Reset clip; the editors keep their own enable controls.
- No Bézier/Linear or node tools in the curve panel header.
- The timeline height is not resizable.
- Panel widths set from Python follow the Interface scale only when the window opens.

## Slices 3–4: Media and Deliver pages

The user asked to see all three pages before deciding on changes. These slices restructure the existing Import, Sequences and Export widgets without changing their workflow logic. The internal stack pages remain.

- **Media › Import:** "Photo folders" tree (`folder_tree_ui.FolderTree`: lazy, image counts scanned in the background, Add folder…) beside the folder card, sample frames and Review. Activating a folder scans it, the same as dropping it on the window.
- **Media › Sequences:** tree | sequence viewer and scrubber strip | **Frame inspector** (file details and capture metadata as label/value rows), with the output mode and ordered sequence list in a resizable panel beneath.
- **Deliver:** **Render settings** (preset, video, destination) | **Output preview** | **Render queue** (planned files, progress, log, Cancel and Export selected).
- **Timeline scrubbing** (all Edit tools): drag on the ruler or clip body to scrub. Dragging a clip's title band still reorders.

Follow-up round (same day):
- **Media is one page:** no sub-tabs. Review moves to the sequence view, and **Change selection…** in the sequence panel returns to the sample frames.
- **Sequence table:** the rows gain Frames, Rate, Duration and Edits columns under column titles.
- **Deliver:** the queue shows the free space at the destination.
- **Inspector switches:** on/off switches on the Crop, Level, Pan/Zoom, Warp, Retime and Deflicker rows. Each is bound to the editor's own enable checkbox, which stays the source of truth (history and validation) and is hidden. Lens and Trim have no single on/off control, so they have no switch.
- **Wording:** "Open in Edit", "Go to Media" and "Change selection…" replace the old tab names. Tests that located widgets by the old structure were updated.

Not yet done:
- No Status column. Detection already splits a numbering gap into separate sequences, so a missing-frames count would always read "Complete"; `sequence_facts.status_text` exists for when that changes.

## Slice 5: timeline, transport and delivery details

The timeline now follows the prototype (`DESIGN.md` → Timeline):
- **Toolbar (32 px):** "Timeline", an output-time summary, move-clip buttons, the selected clip with its clip and project durations, zoom out/in and Fit.
- **Lane:** HH:MM:SS:FF ruler; clips inset 12 px with 4 px corners, a 22 px title band (name plus family-coloured two-tone correction icons, neutral in Monochrome) over a filmstrip of real thumbnails; hatched trimmed edges; a 4 px amber hold bar; a 2 px Selection Blue outline on the selected clip; a coral playhead with the pentagon marker.
- **Filmstrip:** each tile shows the source frame under its centre, through the existing bounded thumbnail cache (128 entries). Only visible tiles load; while playing, playing the whole timeline or resuming across a clip boundary it uses cached tiles only, so it never delays playback or the main preview.
- **Transport** moved out of the timeline to under the viewers (timecode, transport buttons, frame count).
- **Height:** the timeline opens at 208 px and is resizable with a splitter.
- **Deliver:** the same timeline sits under the output preview while Deliver is shown and returns to Edit afterwards.
- **Media:** a Resolution column (header-only read of the first frame, cached; `sequence_facts.py`).
- **Render queue:** each planned file shows an estimated size (`size_estimate.py`: ProRes/DNxHR from published rates; CRF/CQ codecs and FFV1 from bits-per-pixel heuristics, not yet checked against real renders).
- **Checks:** guarded runs of the timeline, Edit, page, workspace, framing and workflow suites: 87 pass, 1 skip, plus the 2 known stand-in failures. After review fixes: 26 timeline/Edit/page/export tests pass. Screens: `build-native-workspace-redesign/after5/`.
- **Independent review:** fixed: off-screen tiles stayed queued for decoding; cache hits didn't refresh recency; pixbufs were converted on every playback frame (now a 96-tile surface cache); clips under 3 px vanished; the seek/reorder hint and move-button labels were lost; filmstrips stayed grey while Play-all was on but paused; auto-scroll ran away while scrubbing a zoomed timeline; a no-op zoom left a stale anchor. Deliver's toolbar now reads "N of M sequences included · K files". Not verified: whether seeking on Deliver starts Timing-editor background work.
- **Not done:** Bézier/Linear buttons in the curve header. Retime curves have no interpolation choice in the model or renderer, so the buttons would do nothing; adding one is a timing-model and native change.

### Running this branch with working previews

The native renderer builds only run inside the app's Flatpak runtime, so `python -m timelapse_maker.app` on the host has no geometry previews. `build-native-workspace-redesign/run-dev.sh` runs this source tree inside the `m7-preferences` runtime with the newest renderer build (`build-native-ui-features/candidate`). The guarded test harness now uses the same renderer. Its old `build-native-m6-hardware` renderer predated `--lens-tca` and `--comment`, which caused the delivery and Trim-preview failures recorded below.

### Slices 3–4 checks (4 December 2026)

- **Guarded GUI runs:**
  - Media, Deliver, page, Edit, ordering, relink and workflow suites: 31 pass.
  - Workspace, viewer, compare and preferences suites: 30 pass, including the delivery render tests that previously failed with the old renderer.
  - The only remaining failures are the 2 stand-in-window unit tests in `test_m3_workspace.py`, which were already outdated before slice 1.
- **Independent review:** 9 findings. Fixed:
  - Clicking the current folder now works.
  - The tree keeps stable roots: Pictures, plus a parent only for folders outside it.
  - The footer counts refresh after a scan.
  - A folder is opened with a double-click or Enter, not a single click.
  - One rebuild per folder change.
  - A click seeks once.
  - Panels have accessible names.
  
  Still open: a scan stuck on a dead network mount can delay quitting. Python waits for the tree's scan threads at exit.
- **Reruns after review:** 37 pass. `test_relink_review_layout_normal_compact_maximized` failed once in a long combined run (empty window snapshot) and passed 3/3 alone. It is recorded as timing-dependent.
- **Screens:** `build-native-workspace-redesign/after3c/`.

### Slice 2 checks (4 December 2026)

- **Fast tests:** `test_inspector_ui.py`, `test_timeline_style.py`, `test_inspector_widths.py` and `test_ui_scale.py` pass.
- **Guarded GUI runs:**
  - New `test_edit_page.py`: rail, Inspector, refusals, curve panel, view modes and applied dots.
  - Framing, timing, Edit and page suites: 50 pass, 1 skip.
  - Workspace, viewer, preferences and ordering suites: 46 pass. The 5 failures are the same 5 as at the end of slice 1, all at the outdated test renderer.
  - Two tests were updated for the new layout: the Pan/Zoom box rows are now labelled Position and Size, and the timeline drag starts at the new title band.
- **Independent review:** 9 findings, all fixed and rerun.
  - A refused tool switch now stays on the current tool.
  - View modes that would hide the viewer a tool edits on are disabled for that tool: Crop, Pan/Zoom and Level use Source; Warp uses Result.
  - Trim summaries are one-based.
  - The Inspector size comes from the preview.
  - Tool letters work anywhere on the Edit page except while typing.
  - The transport header CSS now applies.
  - Expanded-row summaries meet contrast.
  - Pan/Zoom fields keep their full accessible names.
  - A stray hold sliver is gone.
- **Reruns after review:** Edit, framing, timing and compare suites: 38 pass, 1 skip. Workspace suites: 41 pass, plus the same 5 pre-existing renderer failures.
- **Screens:** `build-native-workspace-redesign/after2c/`: every tool, Wipe, Result, and 80 % scale on real photos.

### Slice 1 checks (4 December 2026)

- **Fast tests:** 92 pass across the scale, preferences, sequence-order, recolour and workflow-revision tests.
- **Guarded GUI runs:** 2 GiB cap, no swap, Flatpak runtime `m7-preferences`, staged schema. Artifacts are in `build-native-workspace-redesign/qualification/`.
  - New tests: `test_workspace_pages.py`, which covers page bar navigation, refusal, the shortcut action, the mono class and live scale.
  - Framing and timing suites: 26 pass.
  - Shell, ordering, preferences and viewer suites: 16 pass.
  - Workspace suites: 39 pass and 5 fail. Delivery and session suites: 46 pass and 23 fail.
  - 8 of the 28 failures were re-run on an untouched copy of the starting point and fail there identically, at the same lines. The other 20 are delivery-profile tests that fail with the same stale-renderer messages (`unknown argument: --comment`, `invalid combined export configuration`). The blank Trim endpoint previews (`unknown argument: --lens-tca`) have the same cause.
  - Cause: the staged test renderer (`build-native-m6-hardware`) predates those arguments. The two non-renderer failures are stand-in-window unit tests that were already out of date.
  - Peak memory stayed under 1.2 GiB, with no OOM events.
- **Independent review:** four findings. Three were fixed: the row gap in Sequences ordering at non-100 % scales, reset to defaults disabling the automatic fit, and Preferences showing 100 % while the app had fitted itself. The fourth, text being scaled twice, was measured and is not a bug: changing the DPI leaves px text unchanged.
- **Screens:** captured at 1920 × 1000 on the real app with real photos, plus monochrome icons and an 80 % scale, in `build-native-workspace-redesign/after/`.
- **Not run:** installed-Flatpak checks. `test_installed_ui_polish.py` compares hashes against the earlier `ui-polish` record and needs a new record after an install.

## Slice 6: excluded sequences stay in place (project format 17)

- **Model:** `Project.sequence_order` is the display order of every clip, exported or not; `selected_sequences` stays the export set and output order, so rendering, combined export, CLI and MCP are unchanged. Normalisation keeps excluded clips in their slots and drops the order when nothing is excluded (so equal edits stay equal across GUI, CLI and MCP). `with_included`, `move_sequence`/`move_sequence_to` work in display order; CLI/MCP `select` keeps deselected clips in place like the GUI. Files are version 17; older files load unchanged, older app builds refuse version 17 files.
- **Media:** the table lists every sequence with an Export checkbox; excluded rows are faded and numbered "—". Toggling is one undo step and updates rows in place.
- **Timeline:** excluded clips stay in their place with a faded filmstrip and an unticked Export box in the title band (click it, or Space for the selected clip). The ruler and timecode count exported clips only; clicking an excluded clip seeks the nearest exported frame. Excluding the clip being edited moves Edit to the nearest exported clip.
- **Import page** cards follow Export changes and undo, so Review sequences no longer re-includes a clip.
- **Checks:** model, timeline, operations, relink and identity tests: 181 pass on the host. Guarded GUI runs: inclusion, Edit, page, timeline, workspace, workflow, acceptance and CLI/MCP suites pass, apart from the 2 known stand-in failures and `test_long_lived_gui_mcp_workspace_cycles`, which times out waiting for 1:1 detail tiles. It already failed at that line in a slice 1 run (`gui-batch-3`), before the filmstrip existed; not yet investigated. Screens: `build-native-workspace-redesign/after6/`.
- **Independent review:** 10 findings, all fixed: Import selection drift, a typed value lost on toggle, a stale checkbox after a refused toggle, full table rebuilds, drag distance with offline clips, toggling at drag start, no keyboard path, the playhead on an excluded active clip, Import unchecks losing the slot, and the footer label.


### `test_long_lived_gui_mcp_workspace_cycles` detail-tile timeout (4 December 2026)

- **Cause:** the test was out of date, not the viewer or the filmstrip. It never reached 1:1 detail work: `_start_detail` was not called once.
  1. It opened Framing straight after a dropped import. Since the Review confirmation gate (`7d1e268`), that bounces back to Import, where the viewer is not zoomable, so `_viewer_zoom(..., 'actual')` did nothing.
  2. Imports now auto-detect a lens profile for the real photos. On the Crop stage the Source view is therefore lens-corrected, and 1:1 tiles are intentionally off ("Reduced corrected preview").
- **Fix (test only):** call `_confirm_import()` before opening Framing, and inspect 1:1 tiles on the Lens stage (uncorrected source), then return to Crop. No app code changed. Thumbnail requests were idle (`_still_runner` free, nothing pending) when detail was due, so there was no starvation.
- **Check:** passes in the guarded harness (`detail-fix-2`, 38 s). One diagnostic run hit a separate playback flake: only 7 frame ticks in 5 s while the window was inactive. The next run passed.
- **Proxy playback update (7 December 2026):** after Play moved to proxy media, the test still waited for `_playback_cache`, which only the Deflicker path sets now. It now waits for `_proxy_play` without `_proxy_waiting`, counts frames shown through `_scrub_preview` as well as `_present_playback_frame`, and asserts no playback cache was created. Passes twice in the guarded harness (`detail-fix-4`, `detail-fix-5`).

## Window size and maximized state

- The window reopens at its last unmaximized size (`window-width`/`window-height`), raised to at least 1920 × 1080 and capped at the monitor; the first start uses 1920 × 1080. On a monitor with no room for that (logical width ≤ 1920 or height ≤ 1080, so panels would push it off-screen) it opens maximized.
- Whether it was maximized is saved when the window closes (`window-maximized` in the app's GSettings schema) and restored at the next start. It is window state, not a preference: `preferences.WINDOW_KEYS` keeps it out of Preferences and Reset to defaults.
- Wayland gives apps no window position, so the size check uses the first monitor; the compositor chooses where the window appears.
- `window_for_test` unmaximizes test windows so layout tests never inherit a saved state. Checks: `test_window_state.py` (rule plus save/restore), preferences and layout suites. `test_timeline_seek_reorder_modes_history_reopen_and_three_size_layout` failed once at its zoom-to-fit check and passed on rerun; the same intermittent failure appeared in earlier rounds.

## Review round 1 (Media)

- **Import cards:** an included card has a 2 px Selection Blue border and the selection background, following its checkbox (`.sample-card.selected`).
- **Review table:** lists only the sequences in the export, in output order; choosing happens on the Import cards (Change selection…), so the table has no Export column. The Edit/Deliver timeline still shows excluded clips faded with their Export box. Move up/down steps past the next exported sequence, so a hidden excluded one never swallows a press.
- **Output mode:** "One file per sequence / Combined file" is centred in the Media footer, larger, with the selected option highlighted. Combined file is greyed out with fewer than two sequences in the export (it stays switchable while it is the active mode, so it can be turned off).
- **Viewer filmstrip** (under the Media viewer) scrubs on click and drag.
- **Checks:** page, inclusion, workflow, workspace, timeline and Edit suites: 31 pass. Screens: `build-native-workspace-redesign/after7/`.
- **No dark flash while scrubbing:** a new frame of the same sequence is decoded behind the last one, which stays on screen (`_request_still_preview` keeps `preview_pixbuf` when the previous and new paths belong to the current sequence). Changing to another clip still clears the viewer, since its size may differ. `test_real_photo_geometry_three_size_layout_and_originals_unchanged` failed once in a long run reading the preview size before the preview loaded, and passed 3/3 alone; that test does not wait for the preview.

## Real-time scrubbing

- **Reduced JPEG decoding (native):** `timelapse-render --decode-scale N` (N = 1, 2, 4, 8) decodes MJPEG/JPEG/MPO at 1/N through FFmpeg `lowres`, only for still previews and preview-cache windows, never with crop, geometry or Pan & Zoom arguments. Reported source size stays the full size; N = 1 output is byte-identical to before. Built at `build-native-workspace-redesign/candidate/` (hard-link copy of the ui-features candidate with a new `timelapse-render`); `run-dev.sh` and the guarded harness use it.
- **Viewer-sized previews:** `scrub_cache.decode_plan` picks the smallest decode covering the viewers in device pixels (crop areas scaled to the full source; zoomed views keep the full decode, 1:1 adds detail tiles). Side by side at 1920 × 1080 this is 1/4 decode at 1148 px. Thumbnails decode at 1/8. A reduced decode that fails falls back to a full decode. No file reads happen on the main thread: until a clip's first frame reports its size, it decodes as before.
- **Scrub cache:** `ScrubCache` keeps 24-frame viewer-sized windows (playback cache format) on disk for the shown clip, filled in the background nearest the playhead first, within half the preview-cache budget. Scrubbing reads it (about 13 ms per step on the real photos, against about 120 ms per decode plus PNG transfer); a frame whose window is being built waits for it, others decode as before and keep the last frame on screen. Play and export discard it (Play has its own cache; export waits for the release), detail tiles pause it, a cancelled window is retried. Each cache folder holds a lock; abandoned folders are removed by the next cache.
- **Measured (real 4592 × 2584 JPEGs, CPU):** still preview 0.124 s at full decode → 0.067 s at 1/4; cache window 32.9 → 24.8 ms per frame; JPEG Huffman decoding sets the floor. CUDA was not added: the Quadro RTX 3000 has no hardware JPEG decoder, and the remaining cost is not scaling.
- **Checks:** host 24 (`test_scrub_cache.py`, `test_decode_scale.py`); guarded native/playback suites 354 + 111 pass with the handoff's memory-failure exclusions; real-photo browsing of all 11,023 catalog frames and 1:1 detail pass (peak 1.3 GiB, no OOM); interface suites pass except `test_workflow_selection_navigation_and_layout`, which fails only when the desktop pointer rests over the sequence list (the list selects rows on hover, so a rebuilt row under the pointer becomes the active clip).
- **Tests brought up to date:** `test_m3_real_browsing.py` now confirms the import before opening Sequences/Edit and inspects 1:1 tiles on the Lens stage; two tests' `_load_still` stand-ins accept the new arguments.
- **Not done:** keeping caches for several clips at once (combined-mode clip changes rebuild it), and the Result viewer's corrections are not cached (they render as before).

### Caching every exported clip (follow-up)

- **One manager, every clip:** `ScrubManager` keeps a `ClipCache` per clip in the export (plus the shown clip). One builder fills the shown clip around its playhead first, then its timeline neighbours by distance; within a clip, windows outside the output (trimmed) come last. When the budget or the 384-window descriptor cap is reached, the least important window is evicted; filling stops when everything cached matters more than what is missing.
- **Budget shared with Play:** the preview-cache preference covers both. The scrub caches use what Play may grow to (`PlaybackSession.capacity`); when Play starts they stop building and trim to leave Play its allowance (a new session gets at least half; `prepare_playback(reserved_bytes=)`). Under a 1 GiB preference they are discarded instead, as before.
- **Indicators, only while it matters:** "Caching previews N / M" with a thin progress bar in the status bar while work remains (hidden when complete, paused or full); a 2 px cache bar above each timeline clip and along the Media filmstrip, green where frames are cached. Bars redraw only when windows change.
- **Robustness (from review):** a replaced clip never receives a window built for its old frames; disk use is counted per window (aspect ratios differ) with an upper-bound estimate before the first; a failing window is skipped, not the whole clip; detail tiles pause filling; abandoned folders and evicted windows are deleted on the builder thread; a finer viewer plan replaces the cache only after it has lasted a second.
- **Checks:** host `test_scrub_cache.py` (8) and `test_decode_scale.py`; guarded `test_scrub_gui.py` (all exported clips cached, another clip scrubs from cache, label shows only while caching), Play budget and playback suites passed before the review fixes; the remaining guarded runs wait for mains power (the harness stops heavy work on battery). Screens: `build-native-workspace-redesign/after8/`.
- **Sequence list hover:** rows now only highlight on hover and load into the viewer on click. GTK's single-click-activate mode selected a row on hover, so passing the pointer over the list changed the shown clip; this also caused the pointer-dependent `test_workflow_selection_navigation_and_layout` failures.

### Faster scrub steps (profiled)

- **Measured first** (real photos, 48 frames, Python side of one step): Edit 20.3 ms, Media 42.0 ms.
- **Causes:** each step rebuilt and re-validated the render settings about seven times (lens validation about 0.8 ms each), ran the full preview update twice, and in Media cleared the photo metadata, which made Lens re-match the lens database twice per frame.
- **Light scrub path:** when only the frame index changed since the last full update, a step updates the picture, the frame labels and the playhead (`TimelineEditor.sync_position`) using that update's settings and per-step viewer bounds; the full update (Inspector summaries, dots, details) runs once 150 ms after scrubbing stops. Settings are frozen only inside the step, so edits never see stale values.
- **Metadata** is kept while scrubbing within one clip; a clip's first frame still loads normally so its metadata arrives with it.
- **Prefetch:** the two frames ahead and one behind are read from the scrub cache on a background thread and turned into the picture and its GPU texture, which share one buffer (no second copy at paint time). Windows are closed under a lock so a prefetch never reads a closed file.
- **Result:** Edit 9.3 ms, Media 6.8 ms per step (Python side; GTK painting comes on top).
- **Checks:** host 27; guarded scrub/playback/preferences (114 pass), workspace/pages/viewer/workflow (25 pass), Edit/timeline/inclusion/Straighten/Warp/Lens/review (pass after the fixes). `test_pan_zoom_gui.py` fails in the latest runs because its windows were not being drawn (only 10 main-loop iterations in 3 s; "Window did not finish allocating for capture"); it needs a rerun with the test windows visible.

### Corrected-preview frame swap

When Lens, Straighten, Warp or Pan & Zoom is active, the viewer draws the frame through a mesh of up to 3,200 triangles. The clip path and texture matrix of each triangle now depend only on the view (geometry, zoom, position). They are computed once per view and reused, so a new frame during playback or scrubbing only swaps the texture.

- Measured swap time: about 17 ms for 2,000 triangles, down from about 190 ms.
- The Pan & Zoom real-photo playback test passes again.
- Covered by `tests/test_warp_preview_reuse.py`.

### Proxy media (replaces the temporary scrub cache)

Review feedback: scrubbing after import did not really scrub, and Play stopped and restarted while it buffered. Raw cached frames (about 2.2 MB each) filled the budget after a few hundred frames.

**What proxies are.** Each sequence in the export, plus any sequence you view, gets proxy media: its frames, viewer-sized, stored as JPEGs on disk.
- **Where:** `<cache>/timelapse-maker/proxies/<fingerprint>/`. This sits beside the disposable preview cache, so *Clear cache* does not remove proxies.
- **Fingerprint:** quality plus each frame's name, size and modification time. A changed photo gets a fresh proxy; stale ones are evicted least-recently-used first.
- **Window files:** one `PTMPROXY` file per 24-frame window, written atomically.
- **Size:** `proxy_plan`. The largest JPEG reduced-decode scale that keeps the long edge at 1024 px or more, capped at 1280 px; 4592×2584 photos give 1148 px at 1/4 decode.
- **Decoding:** the native renderer decodes (colour-managed, as before) and GdkPixbuf encodes the JPEGs.
- **Quality and budget:** Preferences › Proxy media sets the quality (Low 75 / Medium 88 / High 95) and the disk budget (default 20 GB). Clear proxies is in the same section.

**Build order and budget.**
- The shown clip is built first, around the playhead; then the export in review order.
- Clips that do not fit the budget are marked *Not cached* and are built when viewed. The shown clip may evict the lowest-priority clip's windows.
- Proxies persist, so each sequence is built once.

**Playback.**
- Play reads proxies through the light scrub path, prefetching 4 frames ahead.
- It starts only when the frames ahead are cached, or will be built before the playhead reaches them, at the measured build rate with a 30 % margin. Until then the viewer label reads "Preparing preview · N% · plays when ready". If the builder falls behind, Play waits again instead of stuttering.
- Play All crosses clip boundaries through the timeline as before.
- Deflicker's corrected-exposure preview still uses the old playback cache, because exposure is applied while the original is decoded.

**Status.**
- The status bar shows "Building proxies · R of N sequences ready · P%" only while building, or "N sequences not cached: proxy disk budget full (built when viewed)".
- Review rows and import cards show a badge: Proxy ready, Caching N%, Queued, Not cached or Proxy failed.

**Tests.**
- `tests/test_scrub_cache.py` (persistence, invalidation, budget, corruption, clearing).
- `tests/test_scrub_gui.py` (scrub, Play from proxies, reuse after reopening with no rebuild, real photos).
- The playback tests in the Warp, Lens, Pan & Zoom, M5 and real-browsing suites now expect proxy playback. Three `test_workspace.py` tests are pinned to the legacy playback-cache path that Deflicker still uses.

**Review round (proxy UX).**
- The proxy state follows the build queue, so it no longer flickers between 24-frame windows. Proxies are built one sequence at a time; the first in the queue reads *Caching N%* and the others *Queued #N*, plus their share already built.
- The status bar names the sequence being built.
- Cards and review rows take the state colour: green when ready, yellow while caching or queued, red when failed or over the disk budget.
- Badges are about 15 % larger and carry tooltips explaining each state.
- The redundant "Output" label beside the output-mode buttons is gone.
- The Edit timeline lays out only the exported (imported) sequences. An excluded sequence keeps its slot in `display_order`, so re-including it from Media restores its place.

**When proxies are built.**
- Nothing is built while choosing a folder and its sequences (the Import step). Building starts when the import is confirmed (Review sequences) and pauses again on *Change selection…*.
- The builder drives itself: each result schedules the next job. If stills, detail tiles or thumbnails come first, it checks back 250 ms later instead of waiting for another event. Before this, it could sit at "Checking files" until Play.
- Exports larger than `PROXY_WINDOW` (32) sequences roll through a window of the next 32 unfinished sequences in review order. Finished ones are remembered and shown as *Proxy ready*; ones beyond the window show *Queued #N*. Each step stays cheap however large the import: the 10,000-sequence catalog test takes 45 s, not over 10 minutes.

### Storage management and reopening projects

**Preferences › Storage** replaces the collapsed cache rows. The Processing expander now holds only the backend choice.
- **Stored proxies:** usage against the budget ("1.5 of 20 GB · 41 sequences", one folder per sequence and quality) with a level bar. Sizes under 1 GB read in MB.
- **Open folder** opens the proxy store in the file manager.
- **Remove unused** deletes every proxy the open project's export does not use. Folders another instance holds are kept.
- **Clear all…** asks first, showing the size and that proxies rebuild when sequences are viewed again.
- **Proxy quality** and **Proxy disk budget** work as before.
- **When proxies are missing** (`proxy-on-open`): Ask (default), Build now, or Build when viewed.
- **Working files:** the preview disk cache (stills, trim and deflicker analysis) with its usage and Clear cache.
- Owner operations live in `app.py`: `proxy_media_summary`, `proxy_media_folder`, `remove_unused_proxy_media` and `clear_proxy_media`. The two removals run off the GTK thread and refresh the dialog when done.

**Opening a project whose proxies are gone.**
- Building is held from the moment the project applies. `proxy_coverage` then compares names and sizes only (no decoding) off the GTK thread: how many sequences lack windows, how many frames, and an estimated size. The size estimate comes from built windows, or else one file header at 4 bits per pixel.
- **Everything present:** the project opens quietly.
- **Something missing:** the preference decides. *Ask* shows "Build proxies for this project?" with the counts, a warning when the estimate exceeds the budget or the free disk space, and a *Remember my choice* tick box. Closing the dialog means *Build when viewed*.
- **Build when viewed:** the builder gets only the sequence on screen. The status bar reads "Proxies built when viewed" with **Build all**. Badges read *Built when viewed* (no colour), and sequences whose proxies are complete stay green.
- **Missing photos:** the relink step comes first, and proxies then build as usual, without the check. A new import or New project always builds every chosen sequence.
- **No time estimate:** the build rate is only known once building starts.

Tests:
- `tests/test_scrub_cache.py::test_coverage_counts_missing_frames_and_keep_spares_named_proxies`.
- `tests/test_scrub_gui.py::test_opening_a_project_without_proxies_asks_and_builds_when_viewed`: quiet open; hold while asking; build when viewed; Build all; Remove unused; remembered choice.
- `tests/test_preferences.py`: the Storage rows, confirmation, Open folder, Remove unused, the new key's schema and validation.

### Page bar

The Media · Edit · Deliver bar is 15 % taller (46 px), and its page icons are 18 px (from 16).

### Hidden test windows fail with a clear message (8 December 2026)

- **Problem:** Wayland stops drawing a test window that is hidden, covered or on another workspace. GUI tests then failed far from the cause, for example with stalled playback ("7 frame ticks in 5 s") or "Window did not finish allocating for capture".
- **Helper:** `require_drawn(window)` in `tests/test_relink_ui.py`, next to `settle` and `window_for_test`. It forces redraws for 0.5 s and counts the frames actually painted. Below 5 it fails with "Test window is not being drawn … keep the test window visible on the current workspace and rerun." It fails rather than skips, so a qualification run can never pass without exercising playback.
- **Used by:** `snapshot` in `test_m3_viewer.py` (and so every test that captures screens); before Play and on a playback failure in `test_m3_session.py`; before Play and on a stalled playback in `test_pan_zoom_gui.py`. `test_require_drawn_tells_a_hidden_window_apart` checks that the helper passes for a visible window and fails for a hidden one.
- **Not covered:** `test_workflow_selection_navigation_and_layout`'s recorded failures were not about drawing. The sequence list selects rows on hover, so the desktop pointer resting over it changes the active clip. It only gets the clearer message through `snapshot`.
- **Checks:** guarded `drawn-check-1` (relink UI, Pan & Zoom, the workflow test: 7 passed, 1 existing locale skip) and `drawn-check-2` (`test_m3_session.py`: passed).

## Edit tools: independent Inspector rows, pointer tools, mid-clip cuts (project format 18)

**Inspector rows.**
- A row header opens or closes its row. Any number of rows stay open, and the panel scrolls.
- Opening a row makes its tool the active one; the active tool is what the viewers follow and edit on the image.
- Re-syncing the same tool leaves a closed row closed.
- A newly active tool's row scrolls to the top of the panel.
- Editor bodies stay shown inside their rows, and the Trim and Retime rows refresh whenever they are open.

**Tool rail = pointer tools.** Each rail tool changes what the pointer does:
- **Crop** arms drawing: a crosshair on Source, then a drag draws the crop.
- **Level** shows a crosshair and arms edge A; edge B follows automatically once A is drawn (`StraightenEditor.arm`).
- **Pan/Zoom** and **Warp** keep their on-image handles.
- **Trim** acts on the timeline: dragging a clip's first or last moving frame trims In or Out; the piece under the playhead is outlined; Delete removes it.
- **Blade** (B) shows a crosshair with a hover line; a click splits the clip there. The viewers keep their tool.
- **Retime** and **Deflicker** open their curve editors.
- **Lens** has nothing to do on the image, so it lives only in the Inspector.
- Ctrl+B splits at the playhead and Shift+Delete removes the piece at the playhead, from anywhere on the Edit page.

**Mid-clip cuts (model).**
- `trim_cuts` holds removed source ranges `[start, end)`. `trim_splits` holds piece boundaries that remove nothing. Both are on `RenderSettings` and `Timing`, with project format 18; older files load with neither.
- `TimingMap` counts only kept frames: `trimmed_count`, `kept_ranges`, `pieces`, `kept_source` and `kept_position`. `source_index` skips cut frames. Retime curves and Pan & Zoom run over the kept frames.
- `timelapse_maker/cuts.py` holds the shared editing operations: `split`, `remove_piece` (removing the head or tail piece moves In or Out instead), `restore_cut`, `clear_cuts` and `normalize` (refits cuts after In/Out edits).
- The timing patch in operations, CLI and MCP accepts the fields, or exactly one action: `split`, `remove_piece`, `restore_cut` or `clear_cuts`.

**Mid-clip cuts (rendering).**
- The native renderer still decodes the contiguous In..Out range.
- The bundled FFmpeg is built with only buffer, buffersink, crop, scale, format, setpts, settb, tpad, fps and trim, so there is no `select`. Instead, `cut_select_filter` stamps each frame with the kept index of the first kept frame at or after it (`settb=expr=1,setpts=N-clip(N-a,0,len)…,fps=1`). `fps` keeps the last frame per stamp, which is the kept one. Frames cut at the very end fall past the retime chain's `trim`.
- The filter goes before the retime setpts in both graphs, in combined export and in the FFmpeg fallback.
- Deflicker still analyses the contiguous range. It fits corrections over kept frames only (cut frames get 0), and its curve key includes the cuts.

**Trim panel.** Cut ranges are hatched on the source strip and splits are ticks. A Cuts list offers Restore and Restore all. "Split at playhead" and "Remove piece at playhead" buttons sit with the strip, and the detail line reads "N of M source frames kept · K cuts".

**Tests.**
- `tests/test_cuts.py`: model, operations, project v18.
- `tests/test_cuts_render.py`: filter chains, playback and deflicker; native pixel checks that a 30-frame clip with cuts [5,10) and [20,25) exports exactly frames 0–4, 10–19 and 25–29, on the plain and Pan & Zoom paths and in a combined export.
- `tests/test_trim_cuts_ui.py`, `tests/test_straighten_gui.py::test_perspective_edge_b_is_armed_after_edge_a`, and `tests/test_edit_page.py::test_inspector_rows_toggle_rail_arms_tools_and_blade_cuts`.

### Revision: Resolve-style timeline edit modes and tool cursors

Review: the Blade felt incomplete. It moved the playhead; nothing showed what was selected; deleting needed another tool and went by the playhead; and the cursors hardly changed. This revision follows DaVinci Resolve's Edit page.

**Timeline edit modes.** Three buttons sit in the timeline toolbar. The mode is independent of the viewer tool, and the Blade left the rail.
- **Select (A).** The plain arrow. A click selects the piece under the pointer (blue outline and tint) and seeks there, and the drag scrubs. Delete or Backspace removes the selected piece and the clip closes up (Resolve's ripple delete). Escape clears the selection.
- **Trim (T).** The Trim cursor (arrow with ][), like Resolve's smart trim.
  - On an inner edit point (±4 px): **Roll**. Both sides move together, so the clip's length is unchanged.
  - Just left of it: **Ripple out** (the outgoing piece's end). Just right: **Ripple in** (the incoming piece's start).
  - The clip's In and Out edges ripple too.
  - The cursor changes to the matching roll or ripple glyph. Drags work from the settings at the start of the drag, and the playhead goes to the edit point so the viewer shows the frame being trimmed. The rail's Trim also switches the timeline to Trim.
- **Blade (B).** A razor cursor with a hover line. A click cuts the clip under the pointer at that frame, without moving the playhead or changing the shown clip; a clip other than the active one is edited in the project directly.
- **Ctrl+B** cuts at the playhead in any mode. **Shift+Delete** removes the piece at the playhead when nothing is selected.

**Edit operations.** `cuts.ripple(settings, frame_count, boundary, side, delta)` and `cuts.roll(...)` act on edit points 0..n (In, the boundaries between pieces, Out). Out-of-range deltas are clamped, so drags stay smooth. The timing patch exposes them as `{"ripple": {...}}` and `{"roll": {...}}` (see CLI.md).

**Cursors.** `timelapse_maker/cursors.py` draws white-on-dark 32 px cursors with cairo; each falls back to a CSS cursor name.
- Timeline: select, trim, roll, ripple-in, ripple-out and blade.
- Viewers: Crop shows the crop cursor on Source, Level the level cursor, Pan/Zoom `move`, Warp a crosshair on Result, and Deflicker a crosshair for its reference area.

Cursors are fixed 32 px textures and may look soft on 2× displays.

### Slip, Slide and the trim view

**Slip and Slide.** In Trim mode, over a piece:
- **Slip** moves the source frames the piece shows. The content follows the hand, so dragging right shows earlier frames. The piece keeps its place and length.
- **Slide**, over the bottom 14 px band (Resolve: over the clip name), moves the piece between its neighbours: the previous piece gains frames and the next loses them, or the reverse.
- Both keep the clip's length.
- They can only borrow frames that were cut away; for the first piece Slip also uses frames before In, and for the last frames after Out. These are the piece's handles, as in Resolve. With none, the first drag step explains that once.
- Operations: `cuts.slip(settings, frame_count, piece, delta)` and `cuts.slide(...)`; timing patch actions `{"slip": {...}}` and `{"slide": {...}}`; cursors `slip` and `slide`.

**Trim view.** While a Trim drag runs, `trim_view.TrimView` covers the stage and shows, live:
- Roll and Ripple: the outgoing piece's last frame | the incoming piece's first frame. The clip's In or Out edge shows just that frame.
- Slip: the piece's first | last frame.
- Slide: previous out | piece first | piece last | next in, like Resolve.
- Each pane has a title, the frame number and the timeline timecode. The side the drag changes has a Selection Blue border.
- Frames come from the proxies (`ScrubManager.peek`; the first missing window is requested from the builder). Until a window is built, a 1024 px background decode fills the pane (scaled JPEG decode on its own thread). Textures are cached per drag (48 frames), and a proxy that lands refreshes the view.
- During the drag the timing is applied with `preview=False`: the timeline relays out, but no viewer frame is decoded under the trim view. The normal viewer returns on release.

**Measured** with 60 real 4592×2584 photos and proxies built: a Roll drag step costs 12–30 ms (applying the edit, relaying the timeline, fetching frames), and drawing the trim view about 1 ms. Before proxies existed, the first trim view filled within 0.03 s.

Tests: `tests/test_trim_view.py` (pane layout, moving border, placeholder, four panes in 600 px); `tests/test_edit_page.py` (trim view panes and captions during a Roll, Slip and Slide drags and their cursors); `tests/test_cuts.py` (slip/slide clamps and actions).

### Section navigation

- A section is a piece between cuts in an exported clip; an end hold is its own section, and clip boundaries are section edges too.
- **Up**, or the transport button left of the frame-step arrows, goes to the first frame of the section under the playhead; from there, to the previous section's first frame. **Down**, or the button right of the arrows, goes to the section's last frame; from there, to the next section's last frame. Resolve uses Up and Down for the previous/next edit.
- Both work on the Edit and Deliver pages; the buttons are hidden on the Media review page.
- Code: `TimelineEditor.sections`, `to_section_start` and `to_section_end`.
- Tests: `tests/test_edit_page.py`.

## Markers, snapping and graph playheads

- **Markers (M).** M, or the marker button in the timeline toolbar, adds a marker on the source frame under the playhead; M on a marked frame removes it. Markers are stored per clip as zero-based source frames (`Project.markers`, project format 19), so a marker stays on the same picture through trims, cuts, slips and slides. A marker on a frame that is cut away is hidden. Shift+Up/Down go to the previous/next marker. They are not render settings, so adding one never invalidates render, playback or deflicker caches. CLI/MCP: `{"clip": C, "markers": {"add"|"remove"|"set": [frames]}}` or `{"clear": true}`.
- **Snapping (N).** On by default; the magnet button or N toggles it. Within 8 px, Roll/Ripple edit points, both ends of a sliding piece, the Blade and playhead scrubs snap to the playhead, markers, every edit point and clip end. Targets are taken before a trim drag moves the playhead to the edit point, so an edit can be dragged onto where the playhead was. The snapped target is drawn as a white line. Slip moves no edge and does not snap.
- **Retime and Deflicker playheads.** Both graphs draw the playhead with the timeline's handle. Pressing the line grabs it; pressing elsewhere on the plot (not a Retime node or handle) seeks; dragging scrubs; Left/Right step a frame (Shift: 10), Home/End go to the ends. Retime: the playhead follows kept frames, a dragged node snaps to it, Add node adds at it, and a readout shows the frame and speed. Deflicker: scrubbing onto a cut frame goes to the next kept frame; the readout shows the frame, source brightness and correction.
- **Icon colours and states.** The snapping magnet is red with light poles when on and a dim crossed-out magnet when off (`tm-snap-off-symbolic`). The marker icon is marker blue (`@marker`, `palette.MARKER`). While the playhead is on a marker, the marker button lights up (`.on-marker`) and its tooltip says M removes it. On the timeline, that marker gets a thicker line and an outlined tag. Markers are drawn mid-frame, like the playhead. With mono icons the colours follow the text colour, and the lit marker button still shows.

## Transform (project format 20)

Contract and coordinates: [TRANSFORM.md](TRANSFORM.md).

- **Tool.** Transform is a Frame tool (rail, Inspector row, shortcut X) between Level and Pan & Zoom in the chain Lens → Crop → Level → **Transform** → Pan & Zoom → Warp. It provides Position X/Y (canvas pixels), Zoom X/Y (linked by default), Rotation, Flip H/V and Zoom to fill. Uncovered canvas is black.
- **Pieces.** Transform edits what is selected, with no scope buttons. An uncut clip edits the clip's values. Once a clip is cut, edits go to the piece selected on the timeline (or, with none selected, the piece under the playhead) as that piece's own fixed values. The Inspector names the target, e.g. "Piece 2 of 3 · uses the clip's values". The timeline marks overridden pieces with a dot. Reset clears the target's values. When the playhead is on a removed frame, nothing can be edited.
- **Result viewer.** Drag moves the image, Shift+drag rotates about the image centre, and Ctrl+scroll zooms. A drag is one undo step. The display mesh lets cells overhang the source edge, so rotated borders are drawn straight. Lens keeps the old cell rule.
- **Level** keeps only guides and perspective. Its angle is read-only. Format-20 migration moves a manual Level angle and the Level flips into Transform.
- **Export.** CPU and CUDA render per-piece matrices (`--geometry-pieces`). HIP is not covered.

## Reference view mode

- **Purpose.** Compares the Result against a saved frame from any clip, for example to line up a landmark across two sequences with Transform. Wipe is unchanged and still compares Before and After within the current clip.
- **Setting the reference.** Choosing Reference keeps the frame the Result viewer shows at that moment: its photo, the clip's corrections up to the current tool, and the Pan & Zoom rectangle. To compare against a different frame, leave Reference and choose it again on that frame. Edits made while comparing are ordinary edits and stay when you leave the mode.
- **Viewing.** Reference shows the saved frame on the left and the current Result on the right, with a draggable divider. Each side is fitted into the output box. Transform drags still work on the right side.
- **Overlay.** In Reference mode the Output header shows **Overlay** and an opacity slider (default 50%). With Overlay on, the reference is drawn over the whole Result at that opacity, without a divider. The label shows the opacity. Wipe mode does not show these controls.
- **Limits.** Reference is unavailable for the tools that edit on Source (Crop, Pan & Zoom and Level), like Wipe. The reference is view state only: it is not saved with the project and survives clip changes and Open.

## Button states

Every toggle button looks pressed in while on: sunk, tinted and outlined (`button:checked`). Momentary buttons darken while held (`button:active`). The comparison modes have their own colours: Wipe and Before are amber (the past), Reference and its Overlay are violet (another frame). The other view modes use the selection blue.
