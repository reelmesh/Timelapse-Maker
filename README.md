# Timelapse Maker

**Continuing development in a new chat?** Start with the [development handoff](docs/DEVELOPMENT_HANDOFF.md) and [required agent workflow](AGENTS.md). They identify the committed source checkpoint, installed build, completed features, remaining work and safe validation process.

Current milestone: [UI consistency polish](docs/UI_POLISH_2026-11-30.md) and human testing take priority. M7 dependency-source collection is paused at [batch 7](docs/M7_GIT_HISTORY_BATCH_7.md); retain its evidence and unresolved gaps, and establish distribution requirements before resuming. The first focused GTK spacing/alignment pass is installed as `ui-polish`; six source checks and four installed GUI/CLI/MCP/save-protection checks pass. Previous builds and user settings are preserved; foundation remains default. Next: the user’s hands-on walkthrough of the polished candidate. Shared GUI/CLI/MCP operations, atomic/stale saves and [M3 limitations](docs/M3_FORMAT_STORAGE_SESSION.md) remain preserved; human and release acceptance are still open.

Latest audit follow-up: [Audit fixes installed in the development build](docs/AUDIT_INSTALLED_BUILD.md). Ten targeted GUI/CLI/MCP/native smoke checks pass. Foundation remains unchanged and default; launch `m6-qualification` explicitly to use the updated build.

Latest update: [M6 NVIDIA hardware encoding](docs/M6_HARDWARE_ENCODING.md) passes 48 distinct guarded checks on the local Quadro RTX 3000. Shared GUI/CLI/MCP profiles support NVIDIA H.264, HEVC Main and Main 10; measured tradeoffs and limitations are documented. The `m6-qualification` branch is updated; foundation remains unchanged/default. Broader hardware, human/release and [M3 limitations](docs/M3_FORMAT_STORAGE_SESSION.md) remain open.

The [local MCP automation](docs/MCP.md) adds scoped project sessions, atomic edits, cancellable renders and RGB48 frame inspection through the [shared operations](docs/SHARED_OPERATIONS.md). Try `python -m timelapse_maker mcp --help`. CLI `validate` and MCP `render_validate` now run shared native preflight and return planned outputs without rendering. The [schema-8 identity update](docs/SHARED_OPERATIONS.md#schema-8-identity-continuation--28-november-2026) preserves clip IDs across save/reopen and relinking, including offline/deselected clips. These operations are included in the installed `m6-qualification` development build. Current saves use schema 14; older builds cannot read them.

The [verified relink workflow](docs/VERIFIED_RELINK.md) now reviews complete, partial and ambiguous replacement candidates before applying them in GUI/CLI/MCP. New schema-9 saves retain source metadata and sampled hashes; older projects remain readable, but already-offline projects without a baseline cannot be verified. Schema-9 saves are not readable by older builds.

Export workflow: [Export is the final workflow step](docs/EXPORT_WORKFLOW.md). Export automatically pauses playback, releases preview resources and renders under the existing memory limits. Simultaneous playback/export is not planned.

<p align="center">
  <img src="icon.png" alt="Timelapse Maker’s lime camera with a clock in the lens" width="180" height="180">
</p>

Timelapse Maker is a Python GTK 4/libadwaita desktop app for turning full-resolution photo sequences into timelapse video files with FFmpeg.

It is built for artists, photographers, animators, and anyone who wants to keep the creative freedom of the original photographs. Instead of immediately shrinking a sequence to a standard video size, you can render from high-resolution stills, choose the timelapse speed, and preserve room for later crops, pans, zooms, and reframing in an editor.

Version marker: `0.5.1` (retained historical marker; development changes are unreleased)
Flatpak ID: `io.github.reelmesh.PyTimelapseMaker`

## Status

The maintained app lives in `timelapse_maker/`. The retired PyQt implementation was removed after the current GTK 4/libadwaita source passed its acceptance checks.

The checked-in `TimelapseMaker-0.5.1.flatpak` is a historical release bundle. The installed `m6-qualification` branch contains the current editor and audit fixes; foundation remains unchanged/default. Use the explicit branch command below. The development GUI requires Linux Wayland.

The [native renderer guide](docs/NATIVE_RENDERER.md) describes the C++ worker, managed 16-bit SDR processing and supported input limits. CPU is the default. NVIDIA processing/encoding has local qualification; AMD and other platforms remain unqualified. Native playback uses bounded disposable windows; the obsolete scaled-proxy API has been removed. See [M7 preparation](docs/M7_RELEASE_PREPARATION.md) for the release gates.

## Features

- Scan a folder and its direct child folders for numeric image sequences.
- Detect common image suffixes: JPG, JPEG, PNG, TIFF, and WebP.
- Split gaps into separate sequences.
- Select or deselect sequences before rendering.
- Use the full resolution of the source photographs when desired.
- Frame clips with ratio-locked crops and saved crop presets; animate Start/End Pan & Zoom using the native CPU renderer.
- Correct horizon/perspective and flip the corrected canvas with Straighten controls.
- Apply Warp, calibrated/manual Lens Correction, Deflicker and editable Retime curves; inspect per-clip and combined timelines.
- Render through FFmpeg with H.264, H.265, VP9, ProRes, DNxHR, and lossless 16-bit FFV1 presets.
- Control input FPS, output FPS, CRF quality, scale, and output base name.
- Scale to original, 6K, 4K, 1080p, 720p, or custom dimensions.
- Show render progress, log output, and cancellation.
- Show basic CPU, memory, and NVIDIA GPU monitoring when platform tools are available.
- Save JSON presets under the user config directory.
- Import old repo-local JSON presets from `timelapse_presets/` when found.
- Browse with bounded native preview/playback caches and recover missing sources through verified relinking.
- Automate shared project, delivery and GUI operations through CLI and scoped local MCP.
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

This local branch uses GNOME Platform 51 and includes the native worker and MCP SDK. Foundation stays the default. The checked-in 0.5.1 bundle predates this workflow; do not install it expecting current features. No new public release is available from this preparation.

## Run From Source

Install system dependencies from your distro:

- Python 3.11 or newer
- GTK 4.14 or newer (Warp display uses GSK path clips)
- libadwaita
- PyGObject
- FFmpeg with the `-display_rotation` input option and `sidedata` filter for fallback rendering (checked with 8.1.3). Photos retain stored-raster orientation; see the [orientation policy](docs/SHARED_OPERATIONS.md#stored-raster-orientation-parity--28-november-2026).
- `psutil`, optional, for CPU and memory monitoring
- `nvidia-smi`, optional, for NVIDIA GPU monitoring

Then run:

```bash
python -m timelapse_maker.app
```

On Fedora-like systems the dependencies are usually packages such as `python3-gobject`, `gtk4`, `libadwaita`, `ffmpeg`, and `python3-psutil`. Package names vary by distro.

## Basic Workflow

1. Import a photo folder, then review and check clips in **Sequences**.
2. Choose separate outputs or one combined file and arrange checked clips.
3. Adjust **Framing** and **Timing**, preview the result, and save a `.tlmaker` project.
4. In **Export**, select a delivery preset/profile and destination, review planned files, then export.
5. Follow progress/logs or cancel. Existing outputs require explicit replacement; failed/cancelled jobs preserve them.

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
- [0.5.1 release notes](docs/RELEASE_NOTES_0.5.1.md) and [changelog](CHANGELOG.md)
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
