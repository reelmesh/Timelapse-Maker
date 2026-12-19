# User Guide

The Linux GUI requires a Wayland desktop session. X11/XWayland fallback is unsupported in the development source; the previously built release bundle is unchanged.

## What The App Does

Timelapse Maker turns numbered still images into video files while preserving the creative value of the original photographs. It scans folders, finds contiguous numeric sequences, lets you choose which ones to render, and runs FFmpeg with the selected settings.

The app exists because high-resolution photographs give you more room than a standard video frame. Keeping that resolution lets you crop, pan, zoom, or reframe later instead of committing too early to 1080p, 4K, or another delivery size.

## The workspace

The window has three pages, chosen from the bar at the bottom (Alt+1, Alt+2, Alt+3). The status line beside them shows background work, and "Originals unchanged" is a promise: the app never writes to your photographs.

**Media** finds and reviews sequences. Add a folder in the tree on the left; each detected sequence gets a card with sample frames, frame count, size, interval and capture time. Check the ones you want and click **Review sequences**. The Sequences view then shows the frame inspector (file, camera, lens and exposure metadata) and the export table, where you reorder clips and choose **One file per sequence** or **Combined file**.

![Media page: Import, with a scanned folder and one detected sequence](images/media-import.jpg)

![Media page: Sequences, with the frame inspector and the export table](images/media-sequences.jpg)

**Edit** is where the sequence is cleaned, framed and retimed. The tool rail on the left selects a tool; the Inspector on the right lists every correction for the current clip, in the fixed order they are applied, each with its own on/off switch and a Reset button (↺) that returns that correction to its defaults on the current clip; Undo brings it back. The viewer modes are Source, Side by side, Wipe, Result and Reference; the timeline below shows the clips, correction badges, markers and the snapping toggle.

The Output viewer shows the finished picture. Frames with every correction applied are rendered in the background at viewer size and kept in a bounded cache ("Rendering effects · 23 of 115 frames" in the status line); until a frame is ready the viewer shows the framing-only preview.

![Edit page: a crop drawn on the Source, with the finished Output beside it](images/edit-framing.jpg)

The clean-up tools sit in the same Inspector:

- **Deflicker** evens out frame-to-frame brightness flicker; see [Deflicker](DEFLICKER.md).
- **Exposure ramp** smooths the steps a day-to-night ("holy grail") sequence gets when shutter, ISO or aperture change, using the photos' metadata.
- **Colour drift** evens out white-balance drift between frames.
- **Spots** heals dust and hot pixels: click a spot on the Source image, drag to move it, scroll to resize, right-click or Delete to remove.
- **Stabilize** removes camera shake, either locking the frame or keeping slow intended motion.
- **Denoise** averages 3, 5 or 7 neighbouring frames to reduce noise.

Details and limits are in [clean-up tools](CLEANUP_TOOLS.md). Grading and editing stay in your video editor.

![Edit page: two dust spots marked on the Source with the Spots tool](images/edit-spots.jpg)

Retime and Trim work on the output timeline; see [Editing a speed curve](#editing-a-speed-curve).

![Edit page: Retime, with the output preview above the speed curve](images/edit-timing.jpg)

**Deliver** sets the output format and destination, lists the planned files in the render queue and runs the **Editor-ready check**, which flags settings that make a file awkward to grade or edit (for example 8-bit or limited-range output). See [Export workspace](#export-workspace).

![Deliver page: render settings, output preview, render queue and Editor-ready check](images/deliver.jpg)

### Hardware

The CPU always works on its own. An Intel iGPU, when present, decodes previews with its hardware JPEG decoder (VA-API); an NVIDIA GPU runs effects and exports with CUDA. Disk and memory budgets are computed for each machine. Background rendering pauses on battery and when memory is short. **Preferences → Performance** shows the detected hardware and the budgets, and **Copy diagnostic report** copies a sanitized report for bug reports. AMD, Windows and macOS are untested.

## Preparing Images

Use filenames with a stable prefix, a numeric counter, and a supported image suffix.

Good examples:

```text
P0001.JPG
P0002.JPG
P0003.JPG

plant_growth_0100.png
plant_growth_0101.png
plant_growth_0102.png
```

The app detects these image suffixes:

- `.jpg`
- `.jpeg`
- `.png`
- `.tif`
- `.tiff`
- `.webp`

Frame counters must be at most 2147483647; timestamp-sized counters above that limit are rejected before rendering.

Each folder is scanned on its own. The app also scans direct child folders of the chosen input folder.

## Rendering

In the current `m6-qualification` development build:

1. In **Import**, drop an image folder or click **Choose folder…**. Click a sample or **Review sequences**.
2. In **Sequences**, click a row to inspect its frames. Check the sequences to include in the render.
3. In **Framing**, draw on **Source** or choose a crop preset. The adjacent **Output** viewer shows the result at the same frame.
4. In **Timing → Trim**, choose the first and last included frames and an optional end hold. Switch to **Retime** to play the result.
5. Use the header’s save icon to save a `.tlmaker` project. **Project → Open…** restores the source browser, inclusion checkboxes, active sequence and framing.
6. In **Export**, choose an output folder and encoding settings, then click **Render Selected**.

The packaged 0.5.1 interface uses **Choose Input** and **Scan** in its main window.

The log panel shows the current output name and FFmpeg messages. The progress bar follows FFmpeg frame progress when available.

**Export is the final step.** Clicking **Render Selected** automatically pauses playback and releases preview resources before rendering. Play remains disabled during preparation and export. Progress, logs, cancellation and project saving remain available. After completion, cancellation or failure, Play becomes available again; playback stays paused until you choose to restart it. There is no manual pause requirement or simultaneous playback/export mode.

With the native worker built or installed, exports use direct FFmpeg libraries and preserve an existing output until the new file is complete. CPU is the default. See the [native guide](NATIVE_RENDERER.md) for optional GPU processing and high-bit-depth limitations. Conventional RGB/grayscale ICC photographs now convert to 16-bit sRGB for native export. HDR, floating-point, unsupported profiles and managed transparency still produce explicit errors. The main viewer now shares that native ICC conversion. Calibrated display accuracy still needs qualification; see the [color and memory contract](COLOR_AND_MEMORY.md).

Different sequences get distinct output names. Replacing an existing output requires explicit confirmation/overwrite permission. Failure or cancellation preserves it; choose another base name or folder to keep both versions.

## Projects

Project files use the `.tlmaker` extension. They store folder references, render settings, selected sequence references, the active sequence, individual crops, and per-sequence trim/hold, retime toggle, overall speed, legacy preset and speed nodes/handles. They do not store image or video files.

Use the Project menu for New, Open, Save, Save As, Undo and Redo. The window subtitle adds `*` when the project has unsaved changes. If sources move, review verified replacement candidates before applying relinks; incomplete or ambiguous candidates remain unresolved. See [verified relinking](VERIFIED_RELINK.md). Current saves use project format 21 and cannot be opened by older builds.

## Preview, Crop, And Retime

Scanning and project loading run in the background. The Import footer shows “Scanning folders…” and a **Cancel scan** button. Choosing another folder replaces the pending scan; cancellation or a failed import/open leaves the current document intact. Editing/export and saving are temporarily unavailable while a scan is pending. A filesystem call already blocked on a device must return before cancellation can finish.

Import, Sequences and the clip picker recycle visible rows as you scroll, so a large catalog does not create a full set of card widgets. Export checkboxes retain their state when cards scroll out of view; viewing a clip remains independent of including it in export.

After scanning, click a sequence card to change the preview independently of the export checkboxes. The filmstrip and transport controls scrub the active sequence. Use the transport buttons or scrubber to move through the sequence. The main viewer, sequence thumbnails and filmstrip load reduced images in the background through the native renderer. Thumbnails appear as they become ready; the current viewer takes priority. Hover over an unavailable thumbnail for its error. Reimport or reopen after changing source photos outside the app. Rapid scrubbing keeps only the latest pending request, and failed frames show an error without removing edits. Preview images are not stored in the project file. Display images are limited to 1280 pixels on each axis; crop measurements still use original image pixels. Playback waits for each frame to be ready, so it may run slower than the chosen output FPS.

In the native development build, pressing Play first prepares a small window around the current frame, with progress shown beside the viewer. Press Pause to cancel preparation. Following windows are prepared in the background, and older windows are evicted to keep the temporary disk cache within 5 GiB. Longer sequences can play without caching all their frames at once. An uncached seek may take time; the viewer shows “Buffering playback…” when decoding cannot keep up. Pausing and resuming keeps cached windows; changing sequences, rescanning or closing discards them. Opening another window does not create a second active cache. Original photos and project edits are preserved. Playback still depends on decoding, storage and display performance.

Timing now uses the same bounded native source cache as Framing. Press Play directly; no PNG proxy build is needed. The Timing scrubber and step buttons address **output frames**. The label identifies the output frame, corresponding source frame, and total duration. Changing speed, frame rate or a preset pauses playback and updates the timeline while retaining reusable source windows. Framing and Sequences continue to browse source frames at input FPS. Cached images stay outside the project file.

Crop is off by default. Drag on the source image to draw a box, drag inside it to reposition, or drag an edge or corner to resize. The Left, Top, Width and Height fields use original image pixels. The built-in sizes are 1:1, 9:16, 4:5 and 16:9. Crop is applied before scale during render. Leaving crop off preserves the full input frame.

Retime is off by default. Enable it to use an overall speed multiplier or an editable speed curve. A shared frame map determines native preview and export frame selection. Duration is rounded to the nearest output-frame count (half up, at least one frame). Source timestamps use output-frame ticks; when several source frames land on one tick, the last one is used, matching FFmpeg. Existing curve presets retain their original sampled positional maps under **Legacy presets**; choosing Reset or Load example explicitly replaces them with speed nodes.

### Trimming and holding a sequence

**Timing → Trim** shows the first and last included source photographs side by side. Frame numbers are positions within the sequence, starting at 1; both boundaries are included. Enter values or drag the thin In/Out guides on the source timeline. The guides have wider invisible selection areas. Clicking nearer either boundary moves that boundary. **Reset trim** includes every source frame while keeping speed and hold. The timeline starts in **Fit all**; use +/− and horizontal scrolling to inspect longer sequences.

**End hold · s** freezes the final moving output frame for the requested duration, rounded to the nearest output frame. The summary shows moving and held frame counts separately. For example, frames 12–87 at 24 fps contain 76 source frames; at 1× with a 1-second hold, the result is 100 frames / 4.17 seconds. Retiming operates only within the included range, and hold follows retiming. Fast playback can drop source frames; the hold freezes the last resulting output frame.

Input FPS, speed/preset, trim and hold now belong to each sequence. Switching clips or excluding one from export preserves its edits. Save/Open, undo/redo and manual folder relinking retain them. Projects now save as schema version 7; versions 1–6 remain readable with their original defaults. Older app builds cannot open newly saved version-7 files.

Endpoint previews load in the background with bounded resolution. Sources remain unchanged. Native and CLI export skip excluded files rather than decoding them; a trim beyond the available source range is rejected, preserving the existing document/output. An empty render also fails before replacing a completed export.

### Editing a speed curve

**Timing → Retime** places output preview beside the speed graph. Select a round node, use the previous/next node buttons, or double-click the graph to add an interior node. Enter its source frame and speed numerically or drag it. The first and last nodes stay on the trim boundaries; interior nodes can be removed. The graph uses a logarithmic speed scale: 0.5× is half speed and 2× is twice speed. **Overall speed ×** multiplies every node's speed.

Each node has its own tangent mode: **Auto** calculates a smooth tangent, **Straight** aims its handles at the neighboring nodes, **Linked** keeps both handles on one tangent, and **Split** allows independent incoming/outgoing slopes. Square handles have wider invisible drag targets. Expand **Handle coordinates** to enter their frame and speed numerically. A segment is fully straight when both of its endpoint tangents are Straight. Drags commit once on release and support undo/redo.

The app integrates the speed curve to calculate duration and source selection. Preview and both export paths use the same bounded approximation, followed by frame rounding; retiming selects/repeats source frames without synthesizing optical-flow frames. The final source frame contributes one frame interval at the last node's speed. For a one-frame trim, the first node sets that interval's speed. End hold follows the moving result. Node positions are stored relative to the trim: changing trim boundaries rescales their positions without discarding the curve. Bypass retains all nodes and handles.

Curves support up to 64 nodes. Complex curves on extremely long/slow clips can exceed the fixed timing-map precision budget; the edit is rejected with an explanation rather than silently reducing precision or allocating an unbounded table. Project files and saved settings presets retain the curve. Speed-node presets require this build or newer; older preset readers do not understand the nodes. Deflicker provides bounded per-clip brightness correction; see [the workflow](DEFLICKER.md).

## Export workspace

Export places **Video settings** and **Destination** on the left, with a static framing reference and **Planned files** on the right. Choose a format first; the codec menu offers the matching codec families. Profile and bit depth report the renderer's actual fixed configuration. Profile choices include software 8/10-bit delivery and explicit NVIDIA H.264/HEVC profiles; see [delivery profiles](M6_HARDWARE_ENCODING.md).

Open **Advanced encoding** for CRF quality (CQ for NVIDIA profiles). CRF is disabled for fixed-profile ProRes/DNxHR and lossless FFV1. Custom width/height fields appear only for Custom resolution. Incomplete dimensions clear the planned list and disable Export until valid. The framing reference uses the current frame; it is not a preview of encoded quality or every final correction.

Planned files show the actual generated filenames, dimensions, output FPS, frame counts and durations after trim/retime/hold. Hover a filename for its complete destination path. The list scrolls and renders cards on demand; one background worker reads visible source headers. Missing sources or invalid geometry appear as row errors, and native export preflight remains authoritative. In **Sequences**, choose **One file per sequence** (default) or **One combined file**, then use **Sequence order…** to move checked clips earlier/later. Export inherits the saved mode/order. Combined clips keep their individual edits and must produce matching dimensions and color metadata; incompatible clips fail before rendering. Unchecking retains edits, and rechecking appends the clip to the order. See [combined export](COMBINED_EXPORT.md).

**Export selected** pauses playback and waits for preview resources to be released. The delivery controls are disabled while it runs. The overall bar tracks files, and the current-file bar distinguishes checks, brightness analysis and rendering. **Cancel export** is enabled only during export. Completion, cancellation and errors keep playback paused and re-enable controls. Expand **Render log** for detail; it opens on failure and retains the latest 2,000 lines. Completed-file messages include output paths. At compact window sizes, scroll to reach lower controls and logs.

## Render Settings

### Codec

- H.264 MP4: default, widely compatible.
- H.265 MP4: smaller files, slower, not supported everywhere.
- VP9 WebM: useful for web workflows.
- ProRes MOV: editing-friendly intermediate output.
- DNxHR MOV: editing-friendly 8-bit 4:2:2 intermediate output.
- FFV1 MKV: lossless 16-bit RGB archival output; expect larger files.

### FPS

`Input FPS` controls how quickly the still frames are read. `Output FPS` controls the final video frame rate. Together, they determine the perceived speed of the timelapse within the limits of your image count and target format.

For a simple 24 FPS timelapse, set both to `24`.

Lower input FPS makes the timelapse play more slowly because fewer source images are consumed per second. Higher input FPS makes it move faster. Output FPS should usually match your editing or delivery timeline.

### CRF

CRF controls quality for CRF-based codecs. Lower values mean higher quality and larger files.

Useful starting points:

- H.264: `18` to `23`
- H.265: `22` to `28`
- VP9: `28` to `34`

### Scaling

- Original: keep source size. This is the best choice when you want room for later crop, zoom, pan, or reframing work.
- 6K, 4K, 1080p, 720p: scale width and keep height proportional.
- Custom: set exact width and height. Leave both fields blank to skip scaling.

Custom dimensions must be at least 2 pixels wide and 2 pixels high.

For a final upload, scaling directly to the delivery size is fine. For editing, original resolution or a high-resolution intermediate keeps more visual detail available.

## Presets

In Export, open **Export preset** to choose **ProRes master** (original dimensions, 24 fps, 10-bit ProRes 422 HQ MOV) or **MP4 for sharing** (1920-pixel width with the crop's aspect ratio, 24 fps, H.264 MP4, CRF 20). The menu separates built-in and saved presets and scrolls when needed. Changing delivery controls marks the selected preset **modified**.

Use **Save as preset…**, enter a name, then **Save preset**. To update the selected saved preset, keep its name and choose **Update preset**. Other existing names cannot be overwritten by Save As. **Remove preset** removes only the selected saved preset; **Undo removal** restores the most recently removed preset during this window session. If its name has since been reused, Undo reports the conflict without replacing the new file. Built-ins cannot be removed.

Presets store codec, quality, output scale/custom dimensions and output FPS. Applying one preserves destination, filenames, selections, crops, trim/hold, retime and Deflicker for every sequence. These applied delivery settings are saved in the project, so reopening does not require the preset file. Older full-settings preset files remain readable, but Export applies only their delivery fields. Unsupported output FPS outside the GUI's 1–120 range is rejected instead of silently changed.

Presets are saved in:

```text
~/.config/timelapse-maker/presets/
```

The app imports legacy presets from `timelapse_presets/` when that folder exists. Portable delivery choices such as output FPS, codec family, and supported scaling options carry over; creative edits in old preset files are not applied by the Export menu.

## Cancellation

`Cancel` asks the active FFmpeg process to terminate. If FFmpeg does not stop promptly, the runner kills it.

## Preferences

Use the preferences button in the header to manage app-level behavior. Current preferences cover restoring the last input/output folders and showing hardware meters. Project-specific choices stay in the project file.

Project saves and crop-bound checks also run in the background. A save records the project as it was when Save was pressed; later edits remain unsaved. New/Open and closing wait for a save to finish, and a Save-then-close/new operation asks again if edits were made during that save. Missing-folder checks and manual relinking keep the project's selection and crop references when sources are offline.

### Deflicker

Open **Timing → Deflicker** and enable the switch. Drag a rectangle over a stable part of the source image, away from moving subjects, deep shadows and clipped highlights. You can move/resize its thin guides using the wider invisible hit targets, enter **Reference coordinates**, or choose **Full frame**. Analysis runs in the background with progress and can be cancelled by changing the settings or leaving the sequence.

The graph compares source brightness (gray) with corrected brightness (lime); click it to seek. **Strength** adjusts the correction amount. **Window** is an odd number of source frames, from 3 to 301; larger windows smooth changes over a longer interval. Changing either reuses existing measurements. **Show correction** previews the result, including playback. Turn it off to edit the reference area. The graph is a sampled overview for long sequences; analysis still measures every included frame.

The switch controls whether Deflicker applies to export; the comparison checkbox only controls the preview. Retime previews use the enabled correction. Trimming changes which frames are analyzed, while speed and hold reuse those source measurements. Settings save separately for each sequence, including through folder relinking; reopening rebuilds analysis. **Analyze again** explicitly refreshes it after external photo changes.

Corrections are limited to one exposure stop in either direction. Unreliable regions receive no correction, and clipped detail cannot be recovered. Review intentional lighting changes before exporting. Corrected playback may buffer while preparing new full-resolution frames; current cold-cache performance is below 24 fps on the qualification machine. See [processing and measured limits](DEFLICKER.md).
