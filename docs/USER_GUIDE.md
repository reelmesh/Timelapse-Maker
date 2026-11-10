# User Guide

## What The App Does

Timelapse Maker turns numbered still images into video files while preserving the creative value of the original photographs. It scans folders, finds contiguous numeric sequences, lets you choose which ones to render, and runs FFmpeg with the selected settings.

The app exists because high-resolution photographs give you more room than a standard video frame. Keeping that resolution lets you crop, pan, zoom, or reframe later instead of committing too early to 1080p, 4K, or another delivery size.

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

Each folder is scanned on its own. The app also scans direct child folders of the chosen input folder.

## Rendering

1. Open Timelapse Maker.
2. Start with the empty project, or open an existing `.tlmaker` project.
3. Choose the input folder.
4. Choose the output folder.
5. Click `Scan`.
6. Check the sequences you want to render.
7. Pick render settings.
8. Click `Render Selected`.

The log panel shows the current output name and FFmpeg messages. The progress bar follows FFmpeg frame progress when available.

Different sequences get distinct output names. Rendering again to an existing output path replaces that file, so choose a different base name or output folder to keep both versions.

## Projects

Project files use the `.tlmaker` extension. They store folder references, render settings, selected sequence references, and the retime toggle, speed, and curve preset. They do not store image or video files.

Use the header buttons to create, open, save, undo, and redo project changes. The window subtitle adds `*` when the project has unsaved changes. If a loaded project points to folders that no longer exist, the app warns you and can relink the first missing folder.

## Preview, Crop, And Retime

After scanning, the preview area shows frames from the first selected sequence. Use the transport buttons or scrubber to move through the sequence. Preview frames are loaded from the original images and are not stored in the project file.

Use `Build Preview` to create scaled proxy frames for smoother playback and scrubbing. Proxy previews are stored in the user cache folder, not inside the project file, and are rebuilt when the source sequence metadata changes.

Crop is off by default. Enable `Crop`, then set X, Y, width, and height. Crop is applied before scale during render. Leaving crop off preserves the full input frame.

Retime is off by default. Enable it to choose a constant speed or curve preset. The same time map is used by transcoded previews and final FFmpeg renders.

## Render Settings

### Codec

- H.264 MP4: default, widely compatible.
- H.265 MP4: smaller files, slower, not supported everywhere.
- VP9 WebM: useful for web workflows.
- ProRes MOV: editing-friendly intermediate output.
- DNxHR MOV: editing-friendly intermediate output.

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

Use `Save Preset` to write the current settings as JSON. Presets are saved in:

```text
~/.config/timelapse-maker/presets/
```

The app imports legacy presets from `timelapse_presets/` when that folder exists. Portable settings such as FPS, codec family, and supported scaling options carry over.

## Cancellation

`Cancel` asks the active FFmpeg process to terminate. If FFmpeg does not stop promptly, the runner kills it.

## Preferences

Use the preferences button in the header to manage app-level behavior. Current preferences cover restoring the last input/output folders and showing hardware meters. Project-specific choices stay in the project file.
