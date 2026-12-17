# Timelapse Maker 0.6.0 (pre-release)

Timelapse Maker 0.6.0 is a development pre-release. It is published as **source only**: no Flatpak bundle is attached. The bundled FFmpeg, x264 and x265 builds are GPL, and their complete corresponding source is not collected yet; see [release preparation](https://github.com/reelmesh/Timelapse-Maker/blob/v0.6.0/docs/M7_RELEASE_PREPARATION.md). Run it from source as described in the [README](https://github.com/reelmesh/Timelapse-Maker/blob/v0.6.0/README.md#run-from-source).

Linux with a Wayland session is required. The app has been tested on one machine: an Intel CPU with an Intel iGPU and an NVIDIA Quadro RTX 3000. AMD GPUs, Windows and macOS are untested.

![The Edit page](https://raw.githubusercontent.com/reelmesh/Timelapse-Maker/v0.6.0/docs/images/edit-framing.jpg)

## What's new

- **Media · Edit · Deliver.** The window is reorganised into three pages, with a tool rail, a stacked Inspector, viewer modes (Source, Side by side, Wipe, Result, Reference) and a timeline with markers and snapping.
- **Clean-up tools.** Exposure ramp for day-to-night ("holy grail") sequences, Colour drift, Spots (dust and hot pixels), Stabilize and temporal Denoise, next to Deflicker. See [clean-up tools](https://github.com/reelmesh/Timelapse-Maker/blob/v0.6.0/docs/CLEANUP_TOOLS.md).
- **Transform.** Position, zoom, rotation and flip, with per-piece overrides.
- **Editor-ready check.** The Deliver page reviews the output settings for handing the file to a video editor.
- **Finished preview.** The Output viewer shows frames with every correction applied, rendered in the background into a bounded cache.
- **Hardware roles.** The CPU always works; an Intel iGPU decodes previews with VA-API; an NVIDIA GPU runs effects and exports with CUDA. Budgets are computed per machine. `python -m timelapse_maker --diagnose` prints a sanitized hardware report.
- **Faster editing.** A long-lived preview worker, display-ready 8-bit stills (about 84 → 38 ms per still at 1/4 decode), and interactive decoding that takes priority over background work.

## Compatibility

- Projects save as format 21. Older versions cannot open them; older projects still open.
- The application ID is now `io.github.reelmesh.TimelapseMaker`. Settings saved by earlier development builds under `io.github.reelmesh.PyTimelapseMaker` are not carried over.
- The repository is now `reelmesh/Timelapse-Maker`; the old URL redirects.

## Known limits

- Human and release acceptance, a clean reproducible build and the complete dependency source set are still open; see [release preparation](https://github.com/reelmesh/Timelapse-Maker/blob/v0.6.0/docs/M7_RELEASE_PREPARATION.md).
- Real-photo detail tiles (`test_m3_formats`) fail a known check, and combined playback (`test_m5_gui`) is intermittent.

See the [changelog](https://github.com/reelmesh/Timelapse-Maker/blob/v0.6.0/CHANGELOG.md) and the [user guide](https://github.com/reelmesh/Timelapse-Maker/blob/v0.6.0/docs/USER_GUIDE.md).
