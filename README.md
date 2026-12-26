# Timelapse Maker

**Development build · Linux Wayland · Project format 26**

Keep full-resolution photographs editable from import through delivery to DaVinci Resolve or another video editor. [Try the workflow](docs/USER_GUIDE.md) or [check the current build and its limits](docs/DEVELOPMENT_HANDOFF.md).

<p align="center">
  <img src="icon.png" alt="Timelapse Maker’s lime camera with a clock in the lens" width="180" height="180">
</p>

Timelapse Maker prepares numbered photographs for editing. Correct a light change, repair an interrupted capture or remove camera shake. Then deliver a full-frame master, a matching proxy and a portrait crop with its own camera move from one project. The original photographs stay untouched.

The desktop app uses GTK 4 and libadwaita. A native worker processes the photographs and writes media through FFmpeg. Bring the results into your editor for narration, B-roll, grading and assembly.

<p align="center">
  <img src="docs/images/edit-framing.jpg" alt="The Edit page: Source and Output side by side with a crop drawn on the source, the tool rail on the left, the Inspector on the right and the timeline below" width="900">
</p>

## Status

This checkout contains the [approved development work](docs/plan/README.md). Check [measurements and remaining validation](docs/plan/PROGRESS.md) before relying on a particular workflow. This is a development candidate. The [December 0.6.0 baseline](docs/RELEASE_NOTES_0.6.0.md) wrote format 24. For an older project, choose **Save As…** or **Keep copy and upgrade**. Use the original copy for rollback. Older builds cannot open format 26.

The current Flatpak app ID is `io.github.reelmesh.TimelapseMaker`. Older installations can still have the ID `io.github.reelmesh.PyTimelapseMaker`. Check the installed branch before opening a project.

## Features

**Media**

- Scan folders and their immediate children for numbered JPEG, PNG, TIFF and WebP files. Add further folders to a project, inspect gaps and review changed or appended frames.
- Duplicate a take for an independent edit. Reorder the included takes in **Sequences** and choose separate files or one combined output.
- Find recent projects, restore a snapshot, locate moved originals, or prepare a portable package.

**Edit**

- Move between the tool rail and Inspector. Compare the tool input, its result and the final output. Use a processed 1:1 view to check edges and texture.
- Set a crop, animate Pan/Zoom, straighten, transform or warp, correct a lens and track camera or subject motion.
- Review suspect frames and loop a region. Correct flicker and colour drift, preserve an intended exposure ramp, heal dust spots or reduce noise.
- Trim, hold, cut, change speed or repair gaps. See the [photographic tests](docs/plan/PHOTO_QUALIFICATION.md) for supported inputs and experimental limits.

**Deliver**

- [Prepare a high-resolution master and matching proxy](docs/DELIVERY_WORKFLOWS.md), an independently framed output, numbered corrected photos or an animation.
- Inspect and convert local video. Check the [format matrix](docs/plan/OUTPUT_QUALIFICATION.md) for codecs, pixel formats and validation limits.
- Review destinations, queue outputs from several projects, and recover incomplete jobs. The [Resolve notes](docs/plan/RESOLVE_QUALIFICATION.md) distinguish file checks from import and linking in the editor.

**Preview and hardware**

- Manage separate budgets for preview proxies and processed frames. Store reusable caches on dedicated drives.
- Start with **Balanced** in **Preferences → Performance**. Automatic device selection checks available roles separately. The CPU is the reference path. See the [native guide](docs/NATIVE_RENDERER.md) for processing limits.
- Run `python -m timelapse_maker --diagnose` for a sanitized report. AMD acceleration, Windows and macOS remain unqualified.

**Automation**

Use the [CLI](docs/CLI.md) and [local MCP server](docs/MCP.md) for project, preview and delivery operations. Access is limited to the configured roots.

## Why Full Resolution Matters

A 4592 × 2584 photograph leaves room to reframe on a 3840 × 2160 timeline. Keep the master at original size to preserve that room. For a fixed 16:9 canvas, review the crop or padding because the camera frame has a slightly different aspect ratio. A linked proxy follows the master's composition and timing. A portrait output can use a separate animated crop while sharing light and timing changes.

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

## Launch a local development build

Check which Flatpak branches are installed on this machine. For the December workspace baseline use the following commands.

```sh
flatpak list --user --app --columns=application,branch,version
flatpak run --user io.github.reelmesh.TimelapseMaker//workspace-redesign
```

That branch runs its installed payload. Editing a checkout leaves the installed app unchanged. See the [handoff](docs/DEVELOPMENT_HANDOFF.md) for the tested candidate, prerequisites and verification limits.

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

1. Press **Alt+1** to open Media. Import a folder, review the sequences and check their order and inclusion.
2. Press **Alt+2** for Edit. Review flagged photographs. Compare framing and corrections, check the timing and save a `.tlmaker` project.
3. Press **Alt+3** for Deliver. Choose an output and destination. Check the planned files and warnings before exporting or adding a job to the queue.
4. Open **Render log** for details. Cancelling leaves completed files in place. Review any existing destinations before approving replacement.

The following screenshots show the original December workspace. The current build adds controls for preview quality, outputs, versions and the persistent queue.

| Media | Deliver |
|---|---|
| ![Media page: the folder tree, the frame inspector with camera metadata and the export sequence table](docs/images/media-sequences.jpg) | ![Deliver page: render settings, output preview, render queue and the Editor-ready check](docs/images/deliver.jpg) |

Export pauses playback, disables Play during preparation and rendering, and leaves playback stopped afterward. An explicit NVIDIA profile requires the corresponding hardware and a compatible driver.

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

Follow the [implementation checklist](docs/plan/README.md) and [current handoff](docs/DEVELOPMENT_HANDOFF.md). The [earlier workflow roadmap](docs/WORKFLOW_ROADMAP.md) records the design history.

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
