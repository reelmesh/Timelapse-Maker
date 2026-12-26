# User Guide

The desktop app runs on Linux Wayland. This guide describes the development build with project format 26. The screenshots illustrate the December workspace. Menu names and instructions below reflect the newer tools.

## What The App Does

Start with the individual photos from your camera. Keep the full frame for later reframing, clean up changes in light or camera position, and set the duration of a take. Deliver a high-resolution master and matching proxy for Resolve. You can also make a portrait version with its own camera move.

## The workspace

Press **Alt+1** for Media, **Alt+2** for Edit and **Alt+3** for Deliver. The bottom bar shows background work. The app reads your original photos and stores editing decisions in the project.

In **Media**, open a folder of numbered photographs. Each card shows sample frames and details about the capture. Check the takes you want, then choose **Review sequences**. In **Sequences**, inspect a photo's camera, lens and exposure metadata, change the clip order and choose **One file per sequence** or **Combined file**. Separate files are the default.

![Media page: Import, with a scanned folder and one detected sequence](images/media-import.jpg)

![Media page: Sequences, with the frame inspector and the export table](images/media-sequences.jpg)

In **Edit**, choose a tool in the rail or open its row in the Inspector. Both select the same tool and can switch it on. The Inspector groups related controls together. The renderer combines the corrections in a fixed order. Hover over a tool to check its shortcut and state. A disabled tool can keep modified values for later. Reset a correction on the current clip with **Reset**. Use **Undo** to bring it back. Compare the source and result side by side or select Wipe, Reference or a single viewer.

Open the quality menu beside the viewer to see what the image includes.

| Choice | When to use it |
|---|---|
| Auto | Adjust quickly, then pause for a refined view. |
| Interactive | Keep adjusting the composition. Some corrections are approximated or omitted while moving. |
| Accurate | Judge the processed picture at viewer resolution. Wait for the requested result to finish. |
| 1:1 | Inspect output pixels in the visible area. Pan to another part of the photograph to check it. |

**Show final result in Edit** includes later tools and delivery scaling. Turn it off to use the selected tool's handles. **Deliver** shows the final output you selected. If processing fails, read the detail in the quality menu. Use **Retry preview** or return to **Interactive**. Open **Background tasks…** to check the clip, requested photo, processing stage and remaining work. Cancelling a preview keeps your edits. Choose **Retry preview** to process that frame again.

![Edit page: a crop drawn on the Source, with the finished Output beside it](images/edit-framing.jpg)

The Inspector groups the following clean-up tools.

- **Deflicker** evens out frame-to-frame brightness flicker; see [Deflicker](DEFLICKER.md).
- **Exposure ramp** smooths the steps a day-to-night ("holy grail") sequence gets when shutter, ISO or aperture change, using the photos' metadata.
- **Colour drift** evens out white-balance drift between frames. Compare the chosen reference with a corrected frame in **Image scopes…**.
- **Spots** heals dust and hot pixels: click a spot on the Source image, drag to move it, scroll to resize, right-click or Delete to remove.
- **Stabilize** corrects camera shake. Use **Lock** for a stationary drawing or **Smooth** for a deliberate move. For a changing viewpoint, try **Rotation & scale** or **Flat canvas**. Set a reference, include stable details and exclude a moving hand. Check the crop cost before raising **Zoom to fill**. See [tracking controls and limits](plan/PHOTO_QUALIFICATION.md#subject-tracking).
- **Denoise** averages 3, 5 or 7 neighbouring frames to reduce noise.

Details and limits are in [clean-up tools](CLEANUP_TOOLS.md). Grading and editing stay in your video editor.

![Edit page: two dust spots marked on the Source with the Spots tool](images/edit-spots.jpg)

Retime and Trim work on the output timeline; see [Editing a speed curve](#editing-a-speed-curve).

![Edit page: Retime, with the output preview above the speed curve](images/edit-timing.jpg)

**Deliver** sets the output format and destination, lists the planned files in the render queue and runs the **Editor-ready check**, which flags settings that make a file awkward to grade or edit (for example 8-bit or limited-range output). See [Export workspace](#export-workspace).

![Deliver page: render settings, output preview, render queue and Editor-ready check](images/deliver.jpg)

### Hardware

Start with **Balanced** in **Preferences → Performance**. Choose **Interactive editing** to favor visible work, **Low power** to reduce background activity, **Rendering** for delivery or **Maximum performance** to use available headroom. **Custom** exposes resource limits. **Automatic** switches between Balanced and Low power according to the power source. Low power builds proxies for the sequence you are viewing and pauses background effects. Select **Build all** or request a range to build additional proxies. All profiles retain memory and disk safeguards.

Preview decoding, effect processing and hardware encoding have separate requirements. Automatic selection can fall back to the CPU. An explicit device selection can fail when its driver, memory or format support is unavailable. Use **Copy diagnostic report** to collect a sanitized report. AMD acceleration, Windows and macOS remain unqualified.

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

1. In **Media**, choose a folder of numbered photographs. For another shoot, **Add to project** keeps the existing edits and brings in new takes. **Replace sequences** starts over with that folder. Cancelling keeps your current project and its save location.
2. Check inclusion and order in **Sequences**. Keep separate files or choose combined output here. Use **Locate** for an offline clip, or **Exclude** to keep its edits and leave it out of delivery.
3. In **Edit**, choose Crop. Draw on Source or choose a preset. Check the matching frame in the result viewer.
4. Choose Trim to set the first and last included photographs and any end hold. Use Retime to adjust speed.
5. Save a `.tlmaker` project. Reopening it restores source references, selection and edits.
6. In **Deliver**, choose an **Export preset** and **Output folder**. Check **Planned files** and **Editor-ready check**, then click **Export selected** for the active movie output. To render several versions together, use [the queue](#export-workspace).

For Resolve Free on Linux, try [a full-resolution master with a linked proxy](DELIVERY_WORKFLOWS.md#take-a-master-and-proxy-to-resolve). Keep the original framing if you want to move the crop later in Resolve.

The native worker reads the original photographs. Conventional RGB and grayscale ICC images convert to 16-bit sRGB. Unsupported profiles, HDR and managed transparency can prevent export. Check the [native guide](NATIVE_RENDERER.md) and [colour and memory limits](COLOR_AND_MEMORY.md) before relying on a particular GPU or colour workflow.

## Projects

Save your work as a `.tlmaker` file from the Project menu. The subtitle shows an asterisk while changes are unsaved. A project holds links to your photographs, selections, corrections, markers, timing and output choices. To move it with its media, collect a package.

**Keep an older project usable.** This build writes format 26. The December 0.6.0 build reads up to format 24. When saving an older project, choose **Save As…** to give the new file a different name or **Keep copy and upgrade** to preserve the earlier version. Open the earlier copy in the earlier build if you need to go back.

### Two ways to make another version

- Choose **Project → Duplicate edit** for another take with its own timing, corrections, markers and framing. Both edits reference the same source photos.
- Choose **Project → Outputs…** for another delivery with shared timing and corrections. Duplicate a master to crop the copy independently. **Add proxy** keeps composition and timing linked to the parent. See [the portrait and proxy walkthrough](DELIVERY_WORKFLOWS.md#keep-a-full-frame-and-make-a-portrait-version).

### Check sources and extend a shoot

In Media, choose **Check sources…**. If the app has noticed a change, choose **Review changes…**. Look for missing or replaced photos and inspect any new frames and the proposed end time. Use **Extend selected** when the newly appended photos are part of the same take. **Keep current frames** leaves the existing selection alone. Locate moved originals through [verified relinking](VERIFIED_RELINK.md).

For a numbering gap that split a take, **Join takes…** offers a review before copying to a new folder. Choose how to handle the gap, check the result, then include the new take in Sequences. Exclude the earlier segments if you only want the joined result. Keep the joined folder with the project. Removing the edit from the project leaves the files on disk.

### Recover and compare

Open **Project → Versions and history…** to compare earlier states, save a named snapshot or restore selected settings. A restore adds an edit you can undo. If the project was changed elsewhere, choose **Restore and Save As…** to preserve both versions. After an interrupted session, review available recovery copies before discarding them. Recovery and undo storage have separate retention limits. Keep a second copy of important projects and the original photographs.

Select the output you want to restore before opening **Versions and history…**. Crop, Pan & Zoom and Transform follow that output even if you renamed it or had a different output selected when you took the snapshot. A new output with an old name has its own identity. For a linked proxy, restore framing on its parent. Timing and shared corrections affect all outputs of the edit, including exposure, colour, stabilization and cleanup. Restoring a whole version also restores all its outputs and the selection.

### Organize and move

**Project → Project library…** contains recent projects, notes, labels and templates. Use **Review on this project** to check a template against a new shoot. When the framing is incompatible, choose only frame rates and delivery settings or adjust the new shot manually.

Use **Collect media…** to make a portable copy. Decide whether to include proxies, choose a new destination, review space requirements and select **Copy and verify**. Choose **Open copy** and check media availability before disconnecting the original drive. Multiple edits of the same photos share one copy. If the shoot also contains hard links under different filenames, the destination must support hard links. Choose a folder outside the app’s caches and temporary work areas.

If a folder changes during copying, the app may leave the temporary folder in place to protect unfamiliar files. It won’t open that folder as a completed package. Check its contents before removing it.

## Preview, Crop, And Retime

Scanning and project loading run in the background. The Import footer shows “Scanning folders…” and a **Cancel scan** button. Choosing another folder replaces the pending scan; cancellation or a failed import/open leaves the current document intact. Editing/export and saving are temporarily unavailable while a scan is pending. A filesystem call already blocked on a device must return before cancellation can finish.

Import, Sequences and the clip picker recycle visible rows as you scroll, so a large catalog does not create a full set of card widgets. Export checkboxes retain their state when cards scroll out of view; viewing a clip remains independent of including it in export.

Click a sequence card to inspect it without changing inclusion. The filmstrip, main viewer and thumbnails load in the background. Hover over a missing thumbnail for details. Use **Check sources…** after changing photographs outside the app.

In Sequences, step through source photographs. In Edit and Deliver the playhead follows output frames, including cuts, retimes and holds. The frame label identifies the original photograph for the current tick. Playback waits for a correct frame, so it can run slower than the chosen rate. Choose **Pause** to cancel buffering.

**Project → Manage proxies…** shows storage use. Choose **Build range** around a difficult section or **Build whole sequence**. Import and export bundles for a whole sequence after checking the matching originals. An interactive preview proxy is disposable. A linked editing proxy for Resolve is a delivered movie. The final master reads your originals.

### Inspect an output at 1:1

1. Pause on a frame in **Edit**. Choose a view that shows the result. Select **1:1** under that image or in the quality menu. In a side-by-side view, the Source has separate zoom controls.
2. Wait for **Ready** and check the stage name. **Through Crop** includes the crop and earlier corrections. Choose **Show final result in Edit** to include the rest of the processing and the selected output size.
3. Hold the middle mouse button and drag to inspect another part of the frame. The arrow keys pan a focused viewer when a tool handle is not selected. Use **+** and **−** to zoom. If a large display shows **Zoom in for detail**, press **+** so the visible region fits the full-resolution preview limit.
4. Open **Deliver** to check the same output frame. The result keeps its zoom and centre as you move between Edit, Retime and Deliver. A different crop or output size can change the visible region. Wait for **Ready · Final result** to judge the processed pixels before encoding.
5. Choose **Fit** under the image or press **F** with the viewer focused. Leaving 1:1 this way switches the quality menu to **Accurate**. Choose **Auto** to resume automatic refinement.

Zoom and pan leave framing, export settings and undo history unchanged. **Trim** normally shows a contact sheet. **Deflicker** shows the source for selecting a reference area. Return to the result or open Deliver to check processed output pixels.

Use **Ctrl+1** to focus the source or main viewer, **Ctrl+2** for the result and **Ctrl+4** for the timeline. These shortcuts work where the corresponding area is visible. In Deliver, **Ctrl+2** focuses the output preview so you can pan with the arrow keys. Press **1** to inspect the focused image at actual size.

To match two clips, choose a tool such as **Transform** that allows **Reference**. Fit the result in the viewer, choose **Accurate** and wait for **Ready**. Choose **Reference** and select the other clip. **Processed** means the reference contains the completed result. **Quick** means the whole result was unavailable, for example during interactive work or when viewing individual 1:1 tiles. To replace it, leave Reference and choose it again once the whole result is ready. Use **Alt+Left** and **Alt+Right** to move the divider or choose **Overlay** and adjust opacity. A tool that needs the source can temporarily show both viewers. Returning to the earlier tool restores the reference. Opening another project or resetting the workspace releases it.

### Try an adjustment without committing it

In the selected tool's settings, **Changes…** shows altered values. Use **Before**, **Solo** or **Bypass all** for a temporary comparison. Hold **Alt+B** for Before or **Ctrl+Alt+B** for Bypass all. Release the keys to return to the edit. These shortcuts also work on layouts where the desktop reserves Alt plus the key above Tab. Saved custom bindings stay as you configured them. Store two alternatives with **Store A** and **Store B**. Viewing a slot leaves the export unchanged. Choose **Apply A…** or **Apply B…** to commit. A/B slots belong to the current clip and session. Use a preset or a project snapshot to keep a result longer. For fine positioning, use **Edit coordinates or node values…** where available.

Use **Ctrl+K** to find a command or open **Project → Keyboard shortcuts…** to change bindings. When typing in a field, finish the entry before invoking a shortcut. **Project → Workspace layout…** controls the panels. **F11** toggles fullscreen. **Second viewer** mirrors the current image, including a temporary comparison during Trim. **Reset workspace** restores both viewers to Fit, the default panels and Auto preview. Your project edits and named layouts remain available.

### Check the capture

Open **Project → Review photos…**. Choose the active take and workflow. Expand **Checks, reference and approval** to choose a comparison photograph and adjust the checks.

| Workflow | Start with | Inspect before applying |
|---|---|---|
| Artwork | Camera lock, a reference marker and pacing by visible progress | A passing arm can look like a real brushstroke. Check both neighbouring photos. |
| Landscape | Gentle flicker correction and a short average | Preserve the sunset trend. Check moving foliage and water for ghosting. |
| Long-term construction | Capture intervals and camera lock | Review gaps, changes of viewpoint and camera clock errors. |

A flag is a suggestion. Use **Show original** and check adjacent frames. On a duplicate, select **Match** to see the other photo, even when it came much earlier. This changes the view. Your decision still applies to the flagged photo. **Shift+L** loops near the playhead, **Ctrl+Shift+L** loops between markers and **Alt+L** clears the loop. Review the proposed changes before applying them. See [photo checks and known limits](plan/PHOTO_QUALIFICATION.md) for what the controls measure.

Each photo has one review decision. When a new decision would replace a saved note, the confirmation explains what will change. **Apply changes** saves the batch as one undoable edit. Use **Discard pending choices…** to clear it and change checks or workflows. Resolve pending choices before leaving the project.

Automatic review marks duplicates for inspection when cutting them would change the held photo at any output rate in the project, including outputs you aren’t viewing. It also protects the Artwork reference, markers and correction points. If you choose **Exclude** or **Restore** on a photo with a replacement, review the confirmation. The replacement will be removed. Restore uses the original photo. If another repair needs this photo, adjust that repair first in **Pacing and effects…**. Undo reverses the batch.

### Change pacing and repair a frame

Choose **Project → Pacing and effects…**. Keep the current pacing to fit a duration or adjust effects alone. **Visible progress** and **Capture intervals** replace the speed curve. **Select by change** proposes cuts to reach a photo count. **Replace or skip a photo** can keep the duration with a neighbour or blend, or shorten the sequence by excluding the photo.

Choose **Review changes**, check the frame count and duration, then **Apply**. Inspect the result with **Accurate** and loop across a cut. Temporal effects restart at cuts and splits. Trails keep bright samples until the selected reset interval. A blend can show double edges on a moving hand.

### Draw a crop

Select Crop and choose **Draw crop**. Drag on Source to draw a box, inside to move it or on an edge to resize it. Left, Top, Width and Height use original photo pixels. Ratio presets include 1:1, 9:16, 4:5 and 16:9. Crop applies before delivery scaling. To keep maximum room for later reframing, leave the master uncropped.

Retime is off by default. Enable it to use an overall speed multiplier or an editable speed curve. A shared frame map determines native preview and export frame selection. Duration is rounded to the nearest output-frame count (half up, at least one frame). Source timestamps use output-frame ticks; when several source frames land on one tick, the last one is used, matching FFmpeg. Existing curve presets retain their original sampled positional maps under **Legacy presets**; choosing Reset or Load example explicitly replaces them with speed nodes.

### Trimming and holding a sequence

**Timing → Trim** shows the first and last included source photographs side by side. Frame numbers are positions within the sequence, starting at 1; both boundaries are included. Enter values or drag the thin In/Out guides on the source timeline. The guides have wider invisible selection areas. Clicking nearer either boundary moves that boundary. **Reset trim** includes every source frame while keeping speed and hold. The timeline starts in **Fit all**; use +/− and horizontal scrolling to inspect longer sequences.

**End hold · s** freezes the final moving output frame for the requested duration, rounded to the nearest output frame. The summary shows moving and held frame counts separately. For example, frames 12–87 at 24 fps contain 76 source frames; at 1× with a 1-second hold, the result is 100 frames / 4.17 seconds. Retiming operates only within the included range, and hold follows retiming. Fast playback can drop source frames; the hold freezes the last resulting output frame.

Input FPS, speed/preset, trim and hold now belong to each sequence. Switching clips or excluding one from export preserves its edits. Save/Open, undo/redo and manual folder relinking retain them. Legacy projects keep their original defaults when opened.

Endpoint previews load in the background with bounded resolution. Sources remain unchanged. Native and CLI export skip excluded files rather than decoding them; a trim beyond the available source range is rejected, preserving the existing document/output. An empty render also fails before replacing a completed export.

### Editing a speed curve

**Timing → Retime** shows the output preview above the speed graph. Playback controls stay directly above the timeline when a graph opens or closes. Select a round node, use the previous/next node buttons, or double-click the graph to add an interior node. Enter its source frame and speed numerically or drag it. The first and last nodes stay on the trim boundaries; interior nodes can be removed. The graph uses a logarithmic speed scale: 0.5× is half speed and 2× is twice speed. **Overall speed ×** multiplies every node's speed.

Each node has its own tangent mode: **Auto** calculates a smooth tangent, **Straight** aims its handles at the neighboring nodes, **Linked** keeps both handles on one tangent, and **Split** allows independent incoming/outgoing slopes. Square handles have wider invisible drag targets. Expand **Handle coordinates** to enter their frame and speed numerically. A segment is fully straight when both of its endpoint tangents are Straight. Drags commit once on release and support undo/redo.

The app integrates the speed curve to calculate duration and source selection. Preview and both export paths use the same bounded approximation, followed by frame rounding; retiming selects/repeats source frames without synthesizing optical-flow frames. The final source frame contributes one frame interval at the last node's speed. For a one-frame trim, the first node sets that interval's speed. End hold follows the moving result. Node positions are stored relative to the trim: changing trim boundaries rescales their positions without discarding the curve. Bypass retains all nodes and handles.

Curves support up to 64 nodes. Complex curves on extremely long/slow clips can exceed the fixed timing-map precision budget; the edit is rejected with an explanation rather than silently reducing precision or allocating an unbounded table. Project files and saved settings presets retain the curve. Speed-node presets require this build or newer; older preset readers do not understand the nodes. Deflicker provides bounded per-clip brightness correction; see [the workflow](DEFLICKER.md).

## Export workspace

**Sequences** controls which clips are included, their order and whether you get **One file per sequence** or a **Combined file**. Separate files are the default. Combined clips keep their edits and must produce the same dimensions and compatible colour metadata. Review any conflicts before exporting. See [combined export](COMBINED_EXPORT.md).

**Deliver** shows the active output. Open its name in the header and choose **Manage outputs…** to make a copy with **Duplicate**, create a linked editing copy with **Add proxy**, or choose **Photos or animation** for an independent output. Selecting a name changes what you edit. The checkboxes choose which versions go into the queue. Light, cleanup and timing changes are shared. Crop, Pan/Zoom and Transform belong to each independent output. A proxy follows its parent until you choose **Detach proxy**.

1. Choose a preset or set **Format**, **Video codec** and **Codec profile / bit depth**. Set **Resolution** and **Frame rate (fps)**. The reference image shows framing. Check encoded quality on a short export.
2. Choose **Output folder** and, for movies, a **Filename prefix**. Hover over each planned filename to see its complete path. Check size, dimensions, rate, count and duration. File size can remain unknown for content-dependent formats. **Editor-ready check** flags potential editing limitations. If it warns about H.264, H.265 or AV1 for Resolve Free on Linux, try **MOV** with **ProRes 422 HQ** or **DNxHR HQX**. The native worker checks encoder compatibility again before rendering.
3. Use **Export selected** for the active movie output. For a batch, choose **Add to queue**, review every enabled output and confirm only the replacements you intend. You can choose **Fully decode each movie before publication** for a slower check. Open **Queue…** and choose **Run queue**. Later project edits leave the queued settings unchanged. For changed sources or destinations, review the job again.
4. Watch the overall and current file progress. Expand **Render log** for completed paths or the reason for a failure. The log shows up to 2,000 recent lines.
5. Choose **Show in folder** to open the first confirmed destination. A queued power action keeps the countdown in view and prevents automatic folder opening. When a batch stops partway through, check each path in **Queue…**. A file awaiting confirmation may already exist on disk.

See [delivery workflows](DELIVERY_WORKFLOWS.md) for a moving portrait crop, a Resolve handoff, corrected photo sequences, looping animations and local video conversion.

### Work during a delivery

Choose **Preferences → Performance → During delivery** before the next run. **Exclusive** defers preview work. **Background** reserves CPU for editing. **Adaptive** also slows the worker during interaction or memory pressure. If feedback is unavailable, the app falls back to Exclusive. Background and Adaptive can use cached pictures while heavy previews wait. Playback stays stopped in every mode. This choice is independent of the resource profile.

The queue defaults to **Keep computer on**. On supported desktops you can choose suspend or shutdown for this run only. A successful run starts a cancellable 30-second countdown when the project is saved and the app is idle. Failures, pending jobs or unsaved changes can prevent the power action.

## Render Settings

### Codec

| Goal | Starting point | What to check |
| --- | --- | --- |
| Edit and grade | ProRes 422 HQ or DNxHR HQX in MOV | Both use 10-bit 4:2:2. Try a short clip in the receiving editor. |
| Keep more chroma detail | ProRes 4444 or XQ, DNxHR 444 | The worker feeds 10-bit 4:4:4 without alpha. |
| Archive the processed RGB picture | FFV1 or FFmpeg HuffYUV in MKV | Preserves the RGB16 encoder input. Keep the camera originals for future edits. |
| Share a smaller movie | H.264 or HEVC in MP4, VP9 or AV1 in WebM | Check playback support for the chosen bit depth. |
| Exchange uncompressed frames | RGB16 or 8-bit YUV 4:2:2 in MOV | At 4592 × 2584 and 24 fps, RGB16 needs about 1,709 MB/s for real-time playback. |

Lossless H.264/H.265 preserves converted 10-bit YUV 4:4:4. HuffYUV preserves 8-bit YUV 4:2:2. Earlier processing and colour conversion still apply. Explicit NVIDIA profiles require a compatible GPU and driver. If preflight fails, select a software profile and review its settings. See [format and hardware limits](plan/OUTPUT_QUALIFICATION.md).

### FPS

Input FPS determines how quickly the source sequence advances. At 24 input fps, 240 kept photographs last ten seconds before retiming and holds. At 24 output fps this gives 240 frames. Choosing 30 output fps gives 300 frames over the same ten seconds by repeating some pictures.

For a fractional timeline, open **Advanced encoding** and choose the exact rate, such as **23.976 fps · 24000/1001**. Typing 23.976 with **Decimal or whole fps** keeps the literal decimal. For supported MOV profiles, enter **MOV start** as `HH:MM:SS:FF` and choose **Apply**. Drop-frame labels such as `01:00:00;00` require 30000/1001 or 60000/1001.

### CRF

Use **Advanced encoding** to adjust CRF or NVIDIA CQ where available. Lower values generally keep more detail and produce larger files. The scale depends on the encoder. Fixed profiles and lossless codecs have no CRF control. Software H.264, HEVC, VP9 and AV1 also offer bitrate and target size on supported profiles. A size target is an estimate. VP9 can use two passes with either target.

Keep **Colour** at **Keep source colour** unless you know the input and destination requirements. **Tag only** changes the declaration while keeping pixel values. **sRGB → Rec. 709** converts a tagged sRGB transfer. **Metadata** controls the workflow comment, which you can remove or replace with custom text. Check the comment before sharing.

### Scaling

**Original / cropped size** keeps the dimensions after framing. It does not undo a crop. For **Custom**, set both dimensions and choose how to fit the picture.

- **Fit inside · keep aspect** preserves the whole picture and may produce a smaller width or height.
- **Fill · crop from centre** fills the requested rectangle and trims the edges.
- **Fit · black padding** preserves the whole picture and fills unused space with black.
- **Resize to exact size** can stretch the picture if the aspect ratios differ.

Check the final dimensions in **Planned files**. **Advanced encoding** includes resampling and sharpening controls for movies.

## Presets

In **Deliver**, open **Export preset** to choose **ProRes master** (original or cropped dimensions, 24 fps, 10-bit ProRes 422 HQ MOV) or **MP4 for sharing** (1920-pixel width with the crop's aspect ratio, 24 fps, H.264 MP4, CRF 20). The menu separates built-in and saved presets. Changing delivery controls marks the selected preset **modified**.

Use **Save as preset…**, enter a name, then **Save preset**. To update the selected saved preset, keep its name and choose **Update preset**. Other existing names cannot be overwritten by Save As. **Remove preset** removes only the selected saved preset; **Undo removal** restores the most recently removed preset during this window session. If its name has since been reused, Undo reports the conflict without replacing the new file. Built-ins cannot be removed.

Presets store codec settings, size and scaling policy, rate, timecode, colour and comment options. Check custom text and timecode before reusing a preset. Applying one preserves destination, filenames, selections, framing, timing edits and corrections. The project saves the applied settings, so reopening it does not require the preset file.

Saved presets live under the application configuration directory, normally

```text
~/.config/timelapse-maker/presets/
```

The app imports legacy presets from `timelapse_presets/` when that folder exists. Deliver applies only their portable delivery settings.

## Cancellation

**Cancel export** asks the worker to stop. Export pauses playback before preparation. Play stays disabled during the job and playback remains stopped afterward.

The worker stages a movie beside its destination and verifies it before replacing a reviewed file. Cancellation or failure before publication preserves that previous file. A late cancellation leaves completed outputs in place. Check the log before restarting. In the queue, **Pause** and **Resume** can reuse verified completed files. An incomplete movie, including a combined movie, starts again from its beginning.

## Preferences

Use **Preferences** for application behavior, including remembered folders, hardware meters, storage roots, resource limits, backup retention and review policy. Named snapshots and edits belong to the project. Storage budgets for previews and effects are separate. **Proxy media** warns when a preferred cache folder is unavailable. New previews can use the next working folder. Choose **Refresh** after reconnecting the original drive. A previously used cache path that is now empty stays unavailable to avoid filling the internal disk. For a replacement drive, select a new named subfolder. Reopening the project checks for the most complete matching cache.

Project saves and crop-bound checks also run in the background. A save records the project as it was when Save was pressed; later edits remain unsaved. New/Open and closing wait for a save to finish, and a Save-then-close/new operation asks again if edits were made during that save. Missing-folder checks and manual relinking keep the project's selection and crop references when sources are offline.

### Deflicker

Open **Timing → Deflicker** and enable the switch. Drag a rectangle over a stable part of the source image, away from moving subjects, deep shadows and clipped highlights. You can move/resize its thin guides using the wider invisible hit targets, enter **Reference coordinates**, or choose **Full frame**. Analysis runs in the background with progress and can be cancelled by changing the settings or leaving the sequence.

Expand **References & passes** to add up to three more regions. Weight areas that stay steady more heavily. Try **Ignore moving subjects** when a hand crosses the photograph. Use an extra pass if residual flicker remains. Check flagged photos, especially clipped highlights and passing shadows.

The graph compares source and corrected brightness. Click it to seek. **Strength** adjusts the correction amount. **Window** is an odd number of source frames, from 3 to 301; larger windows smooth changes over a longer interval. Changing either reuses existing measurements. **Show correction** previews the result, including playback. Turn it off to edit the reference area. The graph is a sampled overview for long sequences; analysis still measures every included frame.

The switch controls whether Deflicker applies to export; the comparison checkbox only controls the preview. Retime previews use the enabled correction. Trimming changes which frames are analyzed, while speed and hold reuse those source measurements. Settings save separately for each sequence, including through folder relinking; reopening rebuilds analysis. **Analyze again** explicitly refreshes it after external photo changes.

Automatic brightness correction is limited to one stop in either direction. Manual exposure and colour nodes also affect the combined result. Clipped detail cannot be recovered. Review intentional lighting changes before exporting. Use **Image scopes…** to compare source and processed values and **1:1** to check local detail. For sunset footage, preserve the gradual change in light. See [measurement and correction limits](plan/PHOTO_QUALIFICATION.md#exposure-and-colour).
