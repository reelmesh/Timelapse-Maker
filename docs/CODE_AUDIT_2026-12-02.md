# Code audit: 2 December 2026

Remediation status: must-fix findings 1–5 are fixed on `codex/ui-polish` (commit `a523c5c`), each with a regression test; the native tests for 4 and 5 fail on the previous renderer and pass on the fixed one. Installed in `ui-features`. Findings 6–20 remain open.

Branch `codex/ui-polish` at `68b6fa4` (after the UI polish, workflow features and installed `ui-features` build). This is a read-only review: nothing was changed, built or rendered for it.

**What this repo does:** Timelapse Maker is a GTK desktop app that turns folders of numbered photos into timelapse videos, using a C++ worker built on FFmpeg for 16-bit processing. A CLI and a local MCP server (a connection that lets an AI assistant drive the app) share the same project code and can attach to the running app.

**Load assumed:** one person on one machine, with 10,000+ full-size photos per project. Renders run for hours. An assistant may be editing or exporting at the same time as the GUI.

**How it was reviewed:** four read-only review agents each took one area — project saving and storage; export, jobs and automation; the GUI and its threads; the native C++ worker. Every finding below was then checked against the code by the primary reviewer, and several were reproduced (noted per finding). One agent claim was rejected after checking: `import_legacy_presets` is called at startup (`app.py:120`) and is not dead code.

## Must fix

**1. The app names export files differently from the CLI and MCP** (`app.py:1940`, `app.py:2017`)
- **What this is:** Export works out each output file name. When two scanned sequences would get the same name, each gets a short, stable ID added.
- **Problem:** The app passes only the *selected* sequences, while the CLI, MCP and GUI bridge pass *all* scanned ones. If Day1 and Day2 both start at `IMG_0001`, exporting Day1 today names it `Night – IMG_0001.mp4`; exporting Day2 tomorrow gets the same name, so the "Replace?" prompt offers to overwrite Day1's video. This gap came from the 2 December polish work.
- **Fix:** Pass `self.sequences` to `planned_outputs` and `render_project`. They already pick out the selection. Two lines.
- **If we skip it:** One click on "Replace" deletes a finished video of a different clip.

**2. Large PNG frames can't be inspected** (`metadata.py:229-259`)
- **What this is:** It reads PNG headers for the file details, lens choice and crop-preset bounds.
- **Problem:** It walks every chunk (a section of the file) and gives up after 4,096. Image libraries usually store pixel data as many small 8 KB chunks, so a 40 MB+ 16-bit PNG fails with "Too many PNG metadata chunks". Reproduced with a 5,000-chunk file.
- **Fix:** Stop at the first `IDAT` (pixel-data) chunk; the PNG format puts all metadata before it.
- **If we skip it:** File details, lens matching and crop presets break on high-bit-depth PNG sequences.

**3. The app and the CLI/MCP can export at the same time** (`playback.py:22`, `jobs.py`)
- **What this is:** The project allows only one heavy job at a time.
- **Problem:** That guard is a `threading.Lock`, which only works inside one process. While the app exports, an assistant can call `render_start` with overwrite on. Two 4 GiB workers then decode at once, and whichever finishes last replaces the other's file.
- **Fix:** Take a non-blocking `flock` (a file lock that works across processes) on a lock file in the cache folder around `render_project`. If it's taken, fail with "Another export is running".
- **If we skip it:** Memory doubles past the safety limits, and one export is silently thrown away.

**4. Deflicker exports get the wrong colour tags** (`native/renderer.cpp:1292`)
- **What this is:** The worker marks each frame as colour-managed or not, which decides the colour tags (labels that tell players how to show colours) written to the output.
- **Problem:** The flag is computed after the frame was replaced by the deflicker frame, so it is always true when deflicker is on. An untagged sRGB JPEG then gets forced to BT.709 tags. A combined export mixing deflickered and plain clips can also fail its "matching colour" check.
- **Fix:** Save `managed = working != decoded.p` right after `color.apply` (line 1272), before the deflicker swap. One line.
- **If we skip it:** Deflickered clips can play back with shifted colours, and some combined exports fail.

**5. Straighten and Warp blend in pixels from outside the crop** (`native/renderer.cpp:471-500`)
- **What this is:** The resampler mixes neighbouring source pixels (Lanczos taps) to compute each output pixel.
- **Problem:** The crop limits the sample *point*, but the neighbours are only kept inside the full image. With a crop starting at x=500 and a downscaled export, pixels at the crop edge take about half their colour from columns 491–499, which the user cropped out. A plain crop without Straighten/Warp does not do this.
- **Fix:** When cropped and lens correction is off, keep `ix`/`iy` inside the crop rectangle instead of the full image.
- **If we skip it:** A visible band of cropped-out content along the edges of straightened or warped exports.

## Should fix

**6. One badly named preset file breaks every preset list** (`presets.py:171-181`, `crop_presets.py:415-426`)
- **What this is:** The listing reads every `.json` file in the preset folder.
- **Problem:** It raises on the first bad name. A copied file like `My preset (copy).json` makes the preset list fail in the app, CLI and MCP alike (reproduced).
- **Fix:** Skip invalid files instead of raising.
- **If we skip it:** All presets disappear until someone finds and renames the file.

**7. Separate Deflicker exports lose their metadata comment** (`rendering.py:262`)
- **What this is:** Each export records its settings in a comment inside the video file.
- **Problem:** The command gets the comment, then is rebuilt from scratch for deflicker, which drops it.
- **Fix:** Add `('--comment', comment)` again after the rebuild.
- **If we skip it:** Deflickered videos carry no record of how they were made.

**8. A cancelled thumbnail stays "unavailable"** (`app.py:2886-2901`, cancel at `3728`)
- **What this is:** Thumbnails load one at a time and their results are cached.
- **Problem:** Pressing Play (or starting an export) cancels the thumbnail in progress without marking it cancelled, so "Preview cancelled" is cached as a real result.
- **Fix:** In `_thumbnail_done`, re-queue the thumbnail when its runner was cancelled.
- **If we skip it:** Cards show "Preview unavailable" until the folder is rescanned.

**9. "Save As" fails without the file extension** (`app.py:2460-2464`)
- **What this is:** The project save dialog.
- **Problem:** Typing `holiday` fails with "Project files must use the .tlmaker extension".
- **Fix:** Add `.tlmaker` when the name has no extension, and keep the overwrite check on for the changed name.
- **If we skip it:** A confusing error on the most natural way to save.

**10. The app's save skips a check that the CLI and MCP run** (`app.py:2469-2496` vs `operations.py:609-625`)
- **What this is:** The app calls `ProjectFile.save` directly; the CLI and MCP go through `ProjectSession.save`, which first runs `_validate_catalog` (checks every clip against its photos).
- **Problem:** The same rule lives in two places and they disagree. The app can save a project whose per-clip timing is invalid for its frame count; the CLI refuses it and it fails at export.
- **Fix:** Call `_validate_catalog` in the app's save worker, or use the shared save.
- **If we skip it:** Projects saved from the app fail later in the CLI and MCP.

**11. An MCP frame preview re-analyses the whole sequence every time** (`preview.py:99-131`)
- **What this is:** An assistant can ask for a preview of one output frame.
- **Problem:** With Deflicker on, each request builds a fresh brightness analysis in a temporary folder — decoding all 10,000 photos to return one image.
- **Fix:** Keep one analysis per clip, trim and reference area, as the app already does.
- **If we skip it:** Each preview takes minutes and runs a heavy job.

**12. Assistant requests stall the app on large projects** (`gui_control.py:103-104`, `189`)
- **What this is:** Every bridge request checks which files the assistant may touch.
- **Problem:** It resolves every frame path, two or three times per request, on the GTK main thread: about 0.45 s per 10,000 frames (measured). Around 50,000 frames requests hit the 5 s timeout, and progress polling during an export freezes the window.
- **Fix:** Check the sequence folders, not each frame, or cache the result per catalog change.
- **If we skip it:** Automation breaks on exactly the projects this app is built for.

**13. Relink review is slow on big folders** (`relink.py:82-113`, `182`)
- **What this is:** Relink finds moved photos in a new folder.
- **Problem:** It runs `stat` on every frame of every clip in every subfolder, then repeats the whole review on Apply. 20 clips of 10,000 frames and 100 subfolders means about 20 million file checks, twice.
- **Fix:** List each folder once (`set(os.listdir())`) and skip folders that contain none of the names.
- **If we skip it:** Relink appears to hang on real archives.

**14. The "needs the native renderer" rule is copied five times, and the copies disagree** (`rendering.py:59,222`, `engine.py:581`, `native.py:34-38`, `preview.py:108`)
- **What this is:** Each copy decides whether FFmpeg alone can do the job.
- **Problem:** `native.py` counts manual lens correction at amount 0 as needing native; the others don't. With `TIMELAPSE_RENDERER=ffmpeg`, one step accepts the export and the next rejects it (reproduced).
- **Fix:** One `engine.requires_native(settings)` used by all five; deletes about 20 lines.
- **If we skip it:** Contradictory errors, and every future tool must be added in five places.

**15. A bad deflicker curve fails hours into an export** (`native/exposure.hpp:126-146`)
- **What this is:** It opens the brightness-correction file.
- **Problem:** It checks only the header; each value is checked as it is read. A NaN (not-a-number value) at frame 50,000 aborts the export there.
- **Fix:** Check every value once in `open()`. The file is at most 80 MB and read once in order.
- **If we skip it:** Hours of rendering wasted on a broken file.

**16. The app has its own copy of the open/import/relink flow** (`app.py:1764-1803`)
- **What this is:** It chains scan, relink, source capture and missing-file checks.
- **Problem:** `cli.py:342-370` and `automation.py:76-80,260` do the same steps separately, against the project's "one shared set of operations" rule. Inside `app.py` the known-clips filter also runs twice (`1789-1791` and `1825-1827`).
- **Fix:** Add one `operations.load_sources(...)` for all three callers, and delete lines `1825-1827`.
- **If we skip it:** Fixes to opening or relinking must be made three times.

## Nice to have

**17. Dead code** (`app.py:3240`, `3249`, `3999`, `4034`, `4088`)
- **What this is:** `_lens_active`, `_warp_active`, `MainWindow._progress`, `_panel` and `_settings_set_bool`.
- **Problem:** None has a caller anywhere in the tree, tests included (grepped).
- **Fix:** Delete them, about 30 lines.
- **If we skip it:** Readers keep wondering what they do.

**18. The tool editors are near-copies** (`warp_ui.py:56-67`, `straighten_ui.py:126-135`, `lens_ui.py:75-87`, `pan_zoom_ui.py:76-82`)
- **What this is:** Each editor has its own apply, change and typed-entry steps.
- **Problem:** They are identical apart from the validator and attribute name, so a fix to one must be copied to all.
- **Fix:** One small shared base for the four editors, about 40 lines fewer.
- **If we skip it:** Fixes drift between tools.

**19. Latent number overflow in Pan & Zoom** (`native/renderer.cpp:568`)
- **What this is:** A pointer offset computed as `int × int`.
- **Problem:** It is only 131,000 below the `int` limit at the maximum image size today; extra row padding from a different FFmpeg build would wrap it and read from the wrong memory.
- **Fix:** Use `size_t(box[1]) * linesize`, as every other place already does.
- **If we skip it:** Fine today, but a crash waiting for an FFmpeg update.

**20. The 1-second meter timer is never stopped** (`app.py:238`)
- **What this is:** It updates the CPU, memory and GPU readings.
- **Problem:** `_stop_background_work` never removes it, so a closed window keeps ticking and starting GPU probes. This matters in tests that open many windows in one process.
- **Fix:** Store the timer ID, remove it on close, and return False once closed.
- **If we skip it:** Small leaks and CPU use during test runs.

Nine smaller findings were left out: relative clip folders block relink; a v1 project raises `TypeError`; palette PNGs are rejected as having alpha; `--encoder` is optional for `combine`; the CUDA and HIP copy code is duplicated; the preset helpers are duplicated; overrides are validated again on every commit; the order-row factory has no teardown; one command step runs twice.

**Verdict:** The core is sound — saves are atomic and file access is scoped. Fix 1 and 3 first, because both can overwrite a finished video. Then 2, 4 and 5 (wrong results on real photos).

**Lean:** about −90 lines possible (items 14, 16, 17 and 18), plus about 450 lines of preview scheduling that could move out of `app.py`; no dependencies to remove.

**Not checked:**
- **Not read:** the layout code in `_build_ui`, crop and preset UI code, `retime_ui`, `relink_ui` and `viewer` details, `tests/native/*`, and the docs.
- **Not run:** nothing was built or rendered. The native findings (4, 5, 15, 19) come from reading the code; finding 4's effect on combined exports was traced through FFmpeg's behaviour, not run.
- **Not tested:** AMD/HIP, and saving to network (FUSE) drives.
