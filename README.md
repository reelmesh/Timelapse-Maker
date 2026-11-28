# Timelapse Maker

**Continuing development in a new chat?** Start with the [development handoff](docs/DEVELOPMENT_HANDOFF.md) and [required agent workflow](AGENTS.md). They identify the committed source checkpoint, installed build, completed features, remaining work and safe validation process.

Latest development update: [Export is the final workflow step](docs/EXPORT_WORKFLOW.md). Export automatically pauses playback, releases preview resources and renders under the existing memory limits. Simultaneous playback/export is not planned.

<p align="center">
  <img src="icon.png" alt="Timelapse Maker’s lime camera with a clock in the lens" width="180" height="180">
</p>

Timelapse Maker is a Python GTK 4/libadwaita desktop app for turning full-resolution photo sequences into timelapse video files with FFmpeg.

It is built for artists, photographers, animators, and anyone who wants to keep the creative freedom of the original photographs. Instead of immediately shrinking a sequence to a standard video size, you can render from high-resolution stills, choose the timelapse speed, and preserve room for later crops, pans, zooms, and reframing in an editor.

Version: `0.5.1`
Flatpak ID: `io.github.reelmesh.PyTimelapseMaker`

## Status

The maintained app lives in `timelapse_maker/`. The retired PyQt implementation was removed after the current GTK 4/libadwaita source passed its acceptance checks.

The tracked `TimelapseMaker-0.5.1.flatpak` passed in-sandbox codec, cancellation, and launch smoke tests. The new editing workspace and lime camera identity are in the development checkout. Run `python -m timelapse_maker.app` from a **Wayland session on Linux** to try them. The development launcher and Flatpak manifest no longer support X11/XWayland; the previously built 0.5.1 bundle is unchanged.

The [native renderer development guide](docs/NATIVE_RENDERER.md) covers the integrated C++ export worker, optional CUDA/HIP processing, 16-bit FFV1 output, build instructions and current validation limits. CPU remains the default; proxies and installations without the worker retain the existing FFmpeg executable path. The [one-hour cold-start check](docs/CUDA_TELEMETRY_HOUR.md) confirms that GUI-memory growth largely levels off after bounded diagnostic history fills, with a 1,283 MiB charged peak and unchanged safety ceilings/image processing. Timing dips occurred around reported desktop interaction; uninterrupted presentation, larger exports and AMD still need qualification.

## Features

- Scan a folder and its direct child folders for numeric image sequences.
- Detect common image suffixes: JPG, JPEG, PNG, TIFF, and WebP.
- Split gaps into separate sequences.
- Select or deselect sequences before rendering.
- Use the full resolution of the source photographs when desired.
- Keep extra image detail for later crop, zoom, pan, and reframing work.
- Render through FFmpeg with H.264, H.265, VP9, ProRes, DNxHR, and lossless 16-bit FFV1 presets.
- Control input FPS, output FPS, CRF quality, scale, and output base name.
- Scale to original, 6K, 4K, 1080p, 720p, or custom dimensions.
- Show render progress, log output, and cancellation.
- Show basic CPU, memory, and NVIDIA GPU monitoring when platform tools are available.
- Save JSON presets under the user config directory.
- Import old repo-local JSON presets from `timelapse_presets/` when found.
- Build a scaled proxy frame sequence for smoother scrubbing and playback.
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

## Install The Flatpak Bundle

From the repository root, install the checked-in 0.5.1 bundle:

```bash
flatpak install --user TimelapseMaker-0.5.1.flatpak
flatpak run io.github.reelmesh.PyTimelapseMaker
```

The app targets GNOME Platform 50. Flatpak may ask to install or update that runtime.

## Run From Source

Install system dependencies from your distro:

- Python 3.11 or newer
- GTK 4
- libadwaita
- PyGObject
- FFmpeg
- `psutil`, optional, for CPU and memory monitoring
- `nvidia-smi`, optional, for NVIDIA GPU monitoring

Then run:

```bash
python -m timelapse_maker.app
```

On Fedora-like systems the dependencies are usually packages such as `python3-gobject`, `gtk4`, `libadwaita`, `ffmpeg`, and `python3-psutil`. Package names vary by distro.

## Basic Workflow

1. Choose an input folder that contains image sequences, or direct child folders containing sequences.
2. Choose an output folder.
3. Click `Scan`.
4. Leave the sequences you want checked.
5. Pick codec, FPS, quality, scaling, and optional output base name.
6. Optionally click `Build Preview` to generate scaled proxy frames for smoother preview playback.
7. Click `Render Selected`.
8. Watch progress and logs. Use `Cancel` to stop the current FFmpeg process.

H.264 MP4 is the default safe output path. For maximum editing flexibility, render at original size or use ProRes/DNxHR as an intermediate, then crop, zoom, or export delivery versions in your video editor. Hardware encoders are intentionally not assumed, because FFmpeg builds and GPU access differ across systems.

The [Export workspace](docs/EXPORT_LAYOUT.md) now groups delivery controls, a framing reference, planned files, overall/current-file progress and expandable logs. [Combined export](docs/COMBINED_EXPORT.md) inherits mode and sequence order from Sequences while preserving per-clip edits. Additional codec profiles and the multi-clip preview timeline remain pending.

## Presets

Export provides **ProRes master**, **MP4 for sharing**, and saved presets with explicit update, removal and Undo. Preset changes preserve sequence edits, destination and filenames. See the [preset workflow](docs/USER_GUIDE.md#presets). New export presets contain delivery settings only and are saved as JSON under:

```text
~/.config/timelapse-maker/presets/
```

Old presets in a repo-local `timelapse_presets/` folder are imported if they exist. The JSON format remains intentionally simple so settings can be inspected or copied by hand.

## Development

```bash
python -m compileall timelapse_maker
pytest
```

Useful docs:

- [User guide](docs/USER_GUIDE.md) and [troubleshooting](docs/TROUBLESHOOTING.md)
- [Architecture](docs/ARCHITECTURE.md), [contributing](CONTRIBUTING.md), and [packaging](docs/PACKAGING.md)
- [0.5.1 release notes](docs/RELEASE_NOTES_0.5.1.md) and [changelog](CHANGELOG.md)
- [Development handoff](docs/DEVELOPMENT_HANDOFF.md), [completion plan](docs/IMPLEMENTATION_PLAN.md), [workflow roadmap](docs/WORKFLOW_ROADMAP.md), and [historical development summary](docs/LLM_SUMMARY.md)

## Roadmap

The first native workflow covers folder import, sequence selection, visual cropping, Source/Output comparison, and saving and reopening projects. The [workflow roadmap](docs/WORKFLOW_ROADMAP.md) records the reviewed designs and the remaining work on framing, timing, export, CLI and MCP.

## Build A Flatpak

```bash
flatpak-builder --disable-rofiles-fuse --force-clean build-dir io.github.reelmesh.PyTimelapseMaker.yml
flatpak build-export /tmp/timelapse-maker-repo build-dir
flatpak build-bundle /tmp/timelapse-maker-repo TimelapseMaker-0.5.1.flatpak io.github.reelmesh.PyTimelapseMaker
```

See [packaging](docs/PACKAGING.md) for prerequisites and the release checklist.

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

MIT. See `LICENSE`.
