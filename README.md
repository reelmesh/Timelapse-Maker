# Timelapse Maker

**Continuing development in a new chat?** Start with the [development handoff](docs/DEVELOPMENT_HANDOFF.md) and [required agent workflow](AGENTS.md). They identify the committed source checkpoint, installed build, completed features, remaining work and safe validation process.

Current state (17 December 2026, branch `claude/workspace-redesign`, unreleased): the window is reorganised into **Media · Edit · Deliver** pages; Edit gains the clean-up tools (Exposure ramp, Colour drift, Spots, Stabilize, Denoise), Transform and timeline markers; Deliver gains an Editor-ready check. The Output viewer shows the finished picture from background-rendered frames, and previews use the Intel iGPU's hardware JPEG decoder where available. Projects saved now use format 21; older builds cannot read them. Hardware beyond the developer's NVIDIA laptop (AMD, Windows, macOS) remains untested. See the [development handoff](docs/DEVELOPMENT_HANDOFF.md) for what is covered, measured and still open.

<p align="center">
  <img src="icon.png" alt="Timelapse Maker’s lime camera with a clock in the lens" width="180" height="180">
</p>

Timelapse Maker is a Python GTK 4/libadwaita desktop app for turning full-resolution photo sequences into timelapse video files with FFmpeg.

It is built for artists, photographers, animators, and anyone who wants to keep the creative freedom of the original photographs. Instead of immediately shrinking a sequence to a standard video size, you can render from high-resolution stills, choose the timelapse speed, and preserve room for later crops, pans, zooms, and reframing in an editor.

It is a pipeline tool, not an editor: it cleans the photo sequence (flicker, exposure steps, colour drift, dust, shake and noise), frames and retimes it, and delivers a master file for your video editor. Grading and editing stay in the editor.

<p align="center">
  <img src="docs/images/edit-framing.jpg" alt="The Edit page: Source and Output side by side with a crop drawn on the source, the tool rail on the left, the Inspector on the right and the timeline below" width="900">
</p>

Version: `0.6.0` (pre-release, source only; see the [release notes](docs/RELEASE_NOTES_0.6.0.md))
Flatpak ID: `io.github.reelmesh.TimelapseMaker` (renamed from `io.github.reelmesh.PyTimelapseMaker` on 17 December 2026; builds installed earlier keep the old ID)

## Status

The maintained app lives in `timelapse_maker/`. The retired PyQt implementation was removed after the current GTK 4/libadwaita source passed its acceptance checks.

The checked-in `TimelapseMaker-0.5.1.flatpak` is a historical release bundle. The installed `m6-qualification` branch contains the current editor and audit fixes; foundation remains unchanged/default. Use the explicit branch command below. The development GUI requires Linux Wayland.

The [native renderer guide](docs/NATIVE_RENDERER.md) describes the C++ worker, managed 16-bit SDR processing and supported input limits. CPU is the default. NVIDIA processing/encoding has local qualification; AMD and other platforms remain unqualified. Native playback uses bounded disposable windows; the obsolete scaled-proxy API has been removed. See [M7 preparation](docs/M7_RELEASE_PREPARATION.md) for the release gates.

## Features

**Media**

- Scan a folder and its direct child folders for numeric image sequences (JPG, JPEG, PNG, TIFF, WebP); gaps split a folder into separate sequences.
- Review, include and order sequences; render separate files or one combined file.
- Recover missing sources through verified relinking.

**Edit**

- Use the full resolution of the source photographs when desired.
- Framing: ratio-locked crops and crop presets, Start/End Pan & Zoom, Straighten (horizon, perspective, flip), Transform (position, zoom, rotation, flip, with per-piece overrides), Warp and calibrated or manual Lens Correction.
- Clean-up: Deflicker, Exposure ramp for day-to-night ("holy grail") sequences, Colour drift, Spots (dust and hot pixels), Stabilize and temporal Denoise. See [clean-up tools](docs/CLEANUP_TOOLS.md).
- Timing: trims, holds, cuts and editable Retime curves on per-clip and combined timelines, with markers and snapping.
- The Output viewer shows the finished picture: frames are rendered in the background at viewer size, and the timeline shows which are ready.

**Deliver**

- Render through FFmpeg with H.264, H.265, VP9, ProRes, DNxHR and lossless 16-bit FFV1 presets, or NVIDIA hardware encoding.
- Control input FPS, output FPS, quality, scale (original, 6K, 4K, 1080p, 720p or custom) and file names.
- An Editor-ready check reviews the output settings for handing the file to a video editor.
- Progress, logs and cancellation; existing outputs are replaced only when you confirm.

**Preview and hardware**

- Bounded preview caches: scrub proxies, rendered-effect windows and playback windows, each with an automatic disk budget computed for the machine.
- Hardware roles: the CPU always works; an Intel iGPU decodes previews (VA-API); an NVIDIA GPU runs effects and exports (CUDA). Background rendering waits on battery and when memory is short.
- Preferences → Performance shows the detected hardware and budgets; `python -m timelapse_maker --diagnose` prints a sanitized hardware report for bug reports.

**Automation**

- The same project, delivery and preview operations through the [CLI](docs/CLI.md) and a scoped local [MCP server](docs/MCP.md).
- Delivery presets saved as JSON under the user config directory.
- Package as a Flatpak bundle.

## Why Full Resolution Matters

The original reason for this app is creative control.

Many timelapse tools push you straight into common video sizes such as 1080p or 4K. That is convenient, but it also throws away the extra resolution captured by modern cameras. If the final video is already baked at a standard size, later crops and zooms quickly lose detail.

Timelapse Maker starts from the numbered photographs themselves. You can keep the original resolution, export an editing-friendly intermediate, or scale only when you actually want to. That gives you room to:

- crop into a specific area of the frame after rendering
- add slow zooms or pans in a video editor
- reframe a shot without going back to the image sequence
- create multiple versions from the same render
- decide the timelapse speed by changing how many source frames become each second of video

The practical limit is still your machine, FFmpeg, codec choice, and final delivery format. The point is that those limits become choices you make, not defaults imposed too early.

## Expected Image Naming

Timelapse Maker looks for a text prefix, a numeric counter, and an image suffix.

Examples:

```text
P0001.JPG
P0002.JPG
P0003.JPG

shot_0100.png
shot_0101.png
shot_0102.png
```

Gaps split a directory into multiple sequences. For example, `P0001.JPG`, `P0002.JPG`, and `P0005.JPG` become two sequences.

## Launch the installed development build

```sh
flatpak run --user io.github.reelmesh.PyTimelapseMaker//m6-qualification
```

This local branch uses GNOME Platform 51 and includes the native worker and MCP SDK. It predates the Media · Edit · Deliver workspace; the redesign branch currently runs from source inside the same Flatpak runtime with a locally built renderer (see the handoff). Foundation stays the default. The checked-in 0.5.1 bundle predates this workflow; do not install it expecting current features. No new public release is available from this preparation.

## Run From Source

Install system dependencies from your distro:

- Python 3.11 or newer
- GTK 4.14 or newer (Warp display uses GSK path clips)
- libadwaita
- PyGObject
- FFmpeg with the `-display_rotation` input option and `sidedata` filter for fallback rendering (checked with 8.1.3). Photos retain stored-raster orientation; see the [orientation policy](docs/SHARED_OPERATIONS.md#stored-raster-orientation-parity--28-november-2026).
- `psutil`, optional, for CPU and memory monitoring
- `nvidia-smi`, optional, for NVIDIA GPU monitoring
- Optional hardware: an Intel iGPU with VA-API speeds up previews; an NVIDIA GPU with CUDA runs effects and exports

Then run:

```bash
python -m timelapse_maker.app
```

On Fedora-like systems the dependencies are usually packages such as `python3-gobject`, `gtk4`, `libadwaita`, `ffmpeg`, and `python3-psutil`. Package names vary by distro.

## Basic Workflow

1. **Media** (Alt+1): import a photo folder, then review and check clips in **Sequences**. Choose separate outputs or one combined file and arrange checked clips.
2. **Edit** (Alt+2): adjust **Framing** and **Timing**, apply clean-up tools, compare Source and Output, and save a `.tlmaker` project.
3. **Deliver** (Alt+3): select a delivery preset/profile and destination, run the Editor-ready check, review planned files, then export.
4. Follow progress/logs or cancel. Existing outputs require explicit replacement; failed/cancelled jobs preserve them.

| Media | Deliver |
|---|---|
| ![Media page: the folder tree, the frame inspector with camera metadata and the export sequence table](docs/images/media-sequences.jpg) | ![Deliver page: render settings, output preview, render queue and the Editor-ready check](docs/images/deliver.jpg) |

Export pauses playback and releases preview resources. CPU processing/software delivery are the defaults; explicit NVIDIA profiles fail rather than silently fall back when unavailable. The [user guide](docs/USER_GUIDE.md), [CLI reference](docs/CLI.md) and [MCP setup](docs/MCP.md) cover the same project operations.

## Presets

Export provides **ProRes master**, **MP4 for sharing**, and saved presets with explicit update, removal and Undo. Preset changes preserve sequence edits, destination and filenames. See the [preset workflow](docs/USER_GUIDE.md#presets). New export presets contain delivery settings only and are saved as JSON under:

```text
~/.config/timelapse-maker/presets/
```

Old presets in a repo-local `timelapse_presets/` folder are imported if they exist. The JSON format remains intentionally simple so settings can be inspected or copied by hand.

## Development

```bash
python -m compileall -q timelapse_maker
python -m pytest -q tests/test_operations.py tests/test_cli.py tests/test_automation.py
```

These are focused headless checks. Follow [AGENTS.md](AGENTS.md) and the handoff for guarded media/GUI checks; do not run intentional memory-stop probes casually.

Useful docs:

- [User guide](docs/USER_GUIDE.md) and [troubleshooting](docs/TROUBLESHOOTING.md)
- [Architecture](docs/ARCHITECTURE.md), [contributing](CONTRIBUTING.md), and [packaging](docs/PACKAGING.md)
- [0.6.0 release notes](docs/RELEASE_NOTES_0.6.0.md), [0.5.1 release notes](docs/RELEASE_NOTES_0.5.1.md) and [changelog](CHANGELOG.md)
- [Development handoff](docs/DEVELOPMENT_HANDOFF.md), [completion plan](docs/IMPLEMENTATION_PLAN.md), [workflow roadmap](docs/WORKFLOW_ROADMAP.md), and [historical development summary](docs/LLM_SUMMARY.md)

## Roadmap

The first native workflow covers folder import, sequence selection, visual cropping, Source/Output comparison, and saving and reopening projects. The [workflow roadmap](docs/WORKFLOW_ROADMAP.md) records the reviewed designs and the remaining work on framing, timing, export, CLI and MCP.

## Build A Flatpak

Use the manifest and controlled workflow in [packaging](docs/PACKAGING.md). The source manifest is CPU-processing-only; the incremental local development build is not proof of a clean reproducible release. [M7 preparation](docs/M7_RELEASE_PREPARATION.md) records source snapshots, rehearsal artifacts and remaining gates.

## Project Layout

```text
timelapse_maker/             Current GTK/libadwaita app package
tests/                       Engine, runner, storage, and UI tests
data/                        Desktop, AppStream, GSettings, and icon metadata
docs/                        User, developer, packaging, and release docs
packaging/timelapse-maker    Installed launcher script
icon.png                     App icon displayed on GitHub
```

## License

Application source: MIT, see `LICENSE`. Packaged dependencies carry their own notices and source obligations; see the [dependency inventory](docs/M7_DEPENDENCY_INVENTORY.md).
