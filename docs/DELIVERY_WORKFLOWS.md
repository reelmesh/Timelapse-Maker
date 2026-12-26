# Delivery workflows

[User guide](USER_GUIDE.md#export-workspace) · [Command line](CLI.md) · [Format and verification limits](plan/OUTPUT_QUALIFICATION.md)

## Keep a full frame and make a portrait version

Suppose your camera produced 4592 × 2584 photographs. You want room to reframe the shot in Resolve, a smaller copy for editing, and a 1080 × 1920 clip with its own camera move.

1. In **Sequences**, check the clips and their order. Leave **One file per sequence** selected to bring separate shots into the editor. Set the trim, timing and light corrections in **Edit**.
2. Select the master in the output menu at the top. For a full frame, leave Crop, Pan/Zoom and Transform at their defaults. **Manage outputs… → Reset framing** clears those settings for the independent output across its clips. Duplicate an existing crop first if you want to keep it. Check any stabilization or other shared adjustments that affect the edges.
3. In **Deliver**, choose **ProRes master** and set the rate to match the editor timeline. Choose an output folder. Check for **4592 × 2584** in **Planned files**. If the dimensions are smaller, check framing and **Resolution** before continuing.
4. Open **Manage outputs…**, type a name such as `Proxy` and choose **Add proxy**. The proxy inherits framing, output rate, timecode and timing. Choose a smaller resolution and a separate folder. **Detach proxy** makes its framing independent and stops it following the master.
5. Select the master again. Type `Portrait` and click **Duplicate**. With **Portrait** active, choose **Edit → Crop → 9:16**. Position the crop and use Pan/Zoom to follow the subject. Scrub the start, middle and end, including any speed changes or holds. In the framing tools, use **Manage outputs… → Compare** on the master to check that its edges have stayed in place.
6. For Portrait, choose **Deliver → Resolution → Custom**, enter **1080 × 1920** and choose **Fill · crop from centre**. Review the edges. Use **Fit · black padding** if retaining the whole crop matters more than filling the canvas.
7. Check the three versions in **Manage outputs…**. Use **Review queue…** and check every path before adding the job. A duplicate can start with a subfolder under its parent's destination. Change it in Deliver if needed. Save the project so you can return to this setup.

To keep a later light adjustment in all three versions, make it before queueing. A queued job keeps its own copy of the settings. To hand the shot to Resolve as one portable folder instead, use the next workflow directly from the master. There is no need to export a separate proxy first.

Save finished files and editing proxies in a folder you keep. For example,
on a drive selected for preview caching, create `Deliveries/` alongside
`.timelapse-maker-cache/`. The app checks for its own cache folders when
you review the output and again before publishing it. Clearing previews
can remove files inside those folders. On drives where folder names
ignore case, changing the capital letters in a cache name still points
to the same folder.

## Take a master and proxy to Resolve

1. Select the independent master, confirm the framing and check **Frame rate (fps)**. For fractional timelines, choose an exact rate in **Advanced encoding**. For example, select **24000/1001** instead of typing the decimal 23.976. Leave **MOV start** blank for the handoff's default `00:00:00:00` or enter your own start and click **Apply**.
2. Open **Deliver → Resolve handoff…**. Choose **Resolve Free on Linux** and **ProRes 422 HQ** with its Proxy companion, or **DNxHR HQX** with LB. If a linked proxy is selected, the handoff derives both movies from its parent output. It keeps a custom canvas when present and otherwise uses the original or cropped size. Compare the master and proxy dimensions in the review. Some custom sizes must stay large to preserve the same framing.
3. Choose a parent folder and a new folder name. If needed, include corrected 16-bit PNGs or request a full movie decode during verification. The PNGs follow the output timing and can take substantial space. Choose only the trial assembly formats you want.
4. Select **Review handoff**. Check rate, frames, paths, marker warnings and available space. Click **Create folder**. Move the entire folder as a unit.
5. Read `README.txt`. Import the MOV files in `Masters/` into a test project. Try a UHD timeline at the same rate and reframe from the original-resolution picture. Link the matching filenames in `Proxies/`. Toggle proxy and original at the first, middle and last frames. If linking fails or the pictures do not line up, detach the proxies in Resolve and generate new ones there from the masters.

Check colour and cadence on a short render before relying on a particular editor version or GPU. The app verifies the files. Actual import, external proxy linking and trial assemblies still need confirmation in Resolve on your machine.

The folder includes `manifest.json` with relative paths, counts and checksums, and `markers.csv` with zero-based frame positions. Review excluded markers and ambiguous ones near replacements or blends. Try one assembly at a time in a separate timeline. EDL describes cuts. FCPXML and OTIO can include mapped markers. The assembly omits audio and editable effects. Add voice-over and other footage in Resolve.

### Optional Studio import

Resolve Free and Flatpak users can use the folder directly. The 64-bit Linux host application also offers an experimental Studio import after creating a Studio handoff. Select an empty bin in the intended Studio project. Choose **Review import…** and allow local contact only if you have enabled local scripting in Studio. Check the project, bin and file list before **Import reviewed masters**. This sends only the master files. If the import is interrupted, check the bin before trying again. Direct import still needs testing against a real Studio installation.

## Export corrected photographs or a loop

Open **Manage outputs…**. Duplicate the master to make an independent copy. Choose **Photos or animation**, then a format. A master with linked proxies must stay a video, so change the copy.

| Choice | What you get |
| --- | --- |
| **Retained photos** | One image for each kept photograph after trims and cuts. Speed changes and end holds do not add or remove images. |
| **Output ticks** | One image for each output frame, including retiming, repeated pictures and holds. Use this for moving framing, per-piece Transform, temporal effects and photo replacements. |
| APNG, animated WebP or GIF | One looping file per clip. The app selects output ticks automatically. Each clip needs at least two frames. |

For example, 240 kept photographs at 24 input and output fps give 240 images in **Retained photos**. With 2× speed and a one-second end hold, **Output ticks** gives 120 moving frames plus 24 held frames. Check both counts in **Planned files**. If time-based edits require it, choose **Use output ticks** to keep those edits.

In Deliver, **Resolution** applies to both modes. Tick-based outputs also have **Frame rate (fps)** and **Output timing** for exact broadcast rates. A start timecode copied from a MOV output appears as **Manifest start**. Only the manifest carries that value. Clear it to omit it. Retained photos use the input clock and omit the timecode.

PNG and TIFF are good starting points for RGB16 photographs. DPX writes RGB16 without a log conversion. OpenEXR uses linear float samples from supported SDR inputs. It cannot restore clipped highlights. JPEG is lossy. WebP stores the converted 8-bit RGB image losslessly. For loops, APNG retains 16-bit RGB, animated WebP stores 8-bit RGB, and GIF uses a 256-colour palette at up to 50 fps. Test loop timing in the intended viewer. These workflows require opaque images.

Choose a **new folder** in Deliver and click **Export photos** or **Export animations**. The app checks the staged folder before publishing it. It never merges files into an existing folder. Numbered sequences begin at `0001/frame-00000001.png` for PNG. Keep `manifest.json` and `frames.csv` with the files. Source indexes in the map start at zero. The exported photographs omit the original camera EXIF and location data.

## Extract frames or convert a local video

Choose **Media → Convert video…** and select a local MP4, MOV, MKV or WebM file. **Inspect** reads stream metadata. Choose an operation, a new destination, then **Review**. Check what happens to each stream before clicking **Convert**.

| Operation | Example |
| --- | --- |
| **Extract numbered photos** | Set **Start (s)** to 0, **End, exclusive (s)** to 10 and **Every (s)** to 0.5. The result contains the first presented frame in each nonempty half-second interval, up to 20 photos. |
| **Transcode or sample** | For a normal-speed conversion, leave **Every (s)** and the frame indexes empty and choose the output rate. For a timelapse, set **Every (s)** to 1 and **Output fps** to 24. With a frame in each second, 240 seconds become ten seconds of video. |
| **Rewrap · copy compatible streams** | Change a compatible MOV to MP4, or MKV to WebM, in either direction. Rewrap copies complete streams without recoding them. Trimming, sampling, resizing or dropping streams requires a different operation. |

Times are relative to the first presented frame. Start is inclusive and end is exclusive. For exact frames, leave the time fields at their defaults and enter increasing zero-based indexes such as `0, 5, 15` instead. Explicit sampling packs selected frames together. Gaps without a frame contribute no sample.

Extraction and transcoding produce video-only results. If the source includes audio, subtitles or other streams, you must explicitly agree to omit them. Keep the source for sound and edit it in Resolve. Rewrap requires all the streams to be compatible. It verifies the packet bytes and exact timing, audio trim and channel layout, picture orientation, pixel shape and colour tags before publishing. If a destination cannot represent the original timestamps exactly, choose another container or transcode a video-only copy. Keep the original with its sound. It omits descriptive container tags, but the copied streams can still carry embedded metadata. Check them before sharing.

For transcoding, the app checks the finished file against the colour matrix reported by the encoder pipeline. If a worker omits that information or reports an unknown matrix, the result flags the unchecked colour matrix. Compare levels and colour before grading.

## Preview a command-line plan

From a configured source checkout, replace the example paths below with your own. The first command checks output counts. The second reads stream information. The last checks a conversion for a source where you have decided to omit non-video streams.

```sh
python3 -m timelapse_maker export-photos shot.tlmaker --mode ticks --format png \
  --output corrected --validate-only --json
python3 -m timelapse_maker inspect-video shot.mov --json
python3 -m timelapse_maker convert-video shot.mov --mode transcode --codec prores_mov \
  --output-fps 24000/1001 --interval 1 --omit-other-streams --output sampled.mov \
  --validate-only --json
```

Remove `--validate-only` from the first or last command to create that output. Use a fresh destination each time. To reuse a saved photo or animation output, select it before saving the project and omit `--mode` and `--format`. On a video output the defaults are PNG and output ticks. The [CLI guide](CLI.md) covers project edits, queue review and handoff approval.
